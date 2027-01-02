"""Rebuild the scheduling cache from a complete base tree and PR evidence."""
import hashlib
import json
import importlib.util
from pathlib import Path
import time

from loop_manager_internal.git import implementation,completion
from loop_manager_internal.git.repository import GitError
from loop_manager_internal.storage.state import packed


_parser = Path(__file__).resolve().parents[2]/'skills/product-design/scripts/requirement_documents.py'
_spec = importlib.util.spec_from_file_location('requirement_documents',_parser)
rules = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rules)


def history_paths(raw,files):
    paths = []
    retired = set()
    if raw and (not raw.startswith('\0\0') or not raw.endswith('\0')):
        raise GitError('불완전한 문서 이력')
    for change in raw.split('\0\0')[1:]:
        fields = change.strip('\n\0').split('\0')
        added,deleted = set(),set()
        for status,path in zip(fields[::2],fields[1::2],strict=True):
            if status not in ('A','D') or not path:
                raise GitError('불완전한 문서 변경 이력')
            if path.endswith('.md'):
                paths.append(path)
                key = rules.location(path)[2]
                if key:
                    (added if status=='A' else deleted).add(key)
        # A rename or archive moves the same ID within one first-parent change.
        retired.update(deleted-added)
    reused = retired.intersection(dict(rules.path_ids(files)))
    if reused:
        raise ValueError('retired ID: '+', '.join(sorted(reused)))
    return paths


def read_base(repository,revision):
    if repository.git('rev-parse','--is-shallow-repository')!='false':
        raise GitError('불완전한 base 이력')
    raw = repository.git('ls-tree','-rz','--full-tree',revision,'--','docs')
    if raw and not raw.endswith('\0'):
        raise GitError('불완전한 문서 목록')
    entries = []
    for record in filter(None,raw.split('\0')):
        header,path = record.split('\t',1)
        mode,kind,oid = header.split()
        if path in ('docs','docs/domains','docs/changes'):
            raise GitError(f'디렉터리가 아닙니다: {path}')
        if not (path in ('docs/PRODUCT.md','docs/ARCHITECTURE.md') or path.startswith('docs/changes/')
                or (path.startswith('docs/domains/') and path.count('/')==2)):
            continue
        if mode not in ('100644','100755') or kind!='blob':
            raise GitError(f'일반 문서 경로가 아닙니다: {path}')
        if path.endswith('.md'):
            entries.append((path,oid))
    files = {d.path:d.text for d in repository.read_documents(entries)}
    if len(files)!=len(entries):
        raise GitError('문서 본문 누락')
    history = repository.git('log','--root','--first-parent','--diff-merges=first-parent','--no-renames',
                             '--diff-filter=AD','--name-status','--format=%x00','-z',revision,'--','docs/changes/')
    return files,history_paths(history,files)


def change_pull_state(store,repository,github,revision,pull,task,state):
    repo=repository.repo
    owner=store.task(repo,task)['requirement_id']
    number=pull['number']
    head=pull['head']['sha']
    repository.register_roles('executor')
    if repository.remote_head(repository.base)!=revision:
        raise GitError('PR 변경 직전 base 변경')
    current=github.pull(number)
    def matches(item):
        return (implementation.classify(item,repo,repository.base,{task:owner})==task
                and item['number']==number and item['head']['sha']==head and item['base']['sha']==revision)
    if not matches(current):
        raise GitError('구현 PR 소속 또는 HEAD 변경')
    if not current['merged_at'] and current['state']!=state:
        current=github.api(f"repos/{repo}/pulls/{number}",method='PATCH',payload={'state':state})
        if not matches(current) or current['state']!=state:
            raise GitError('구현 PR 상태 변경 확인 실패')
    with store.transaction() as db:
        implementation.record_pull(db,repo,current,task)
    return current


def observe(store,repository,github,*,timeout=1800):
    revision = repository.refresh()
    files,history = read_base(repository,revision)
    pulls = github.pulls()
    repo=repository.repo
    archives={}
    for path in files:
        if path.startswith('docs/changes/archive/') and path.endswith('/requirement.md'):
            folder=path.rsplit('/',1)[0]
            rid=rules.location(path)[1]
            oid=completion.tree(repository,revision,folder)
            archives[rid]=(completion.archive_proof(repository,revision,folder,rid,oid),oid)
    result = synchronize(store,repo,revision,files,pulls,history=history,archives=archives)
    for pull,task in result['reopen']:
        if repository.remote_head(pull['head']['ref'])!=pull['head']['sha']:
            message='원격 브랜치 확인 필요. 삭제했다면 Task를 취소하세요.'
        else:
            current=change_pull_state(store,repository,github,revision,pull,task,'open')
            message='이미 병합된 PR' if current['merged_at'] else 'PR 다시 열기 완료'
        with store.transaction() as db:
            store.finish_request_in(db,repo,task,store.task(repo,task)['request_id'],message)
    for pull,task in result['open']:
        if task in result['cancelled']:
            change_pull_state(store,repository,github,revision,pull,task,'closed')
            continue
        implementation.receive(store,github,pull,task)
        current=store.task(repository.repo,task)
        if current['status'] in ('READY','VERIFYING','REVIEWING','BLOCKED') and not pull.get('draft'):
            github.set_draft(pull,True)
    from loop_manager_internal.application import final_review
    final_review.prepare(store,repository,revision,result['docs'],result['merged'],result['invalid'],timeout)
    return result


def synchronize(store,repo,revision,files,pulls,*,history=(),complete=True,archives=None):
    if not complete or files is None or not isinstance(pulls,list) or not all(isinstance(p,dict) for p in pulls):
        raise GitError('불완전한 관측')
    invalid = {}
    try:
        docs = rules.catalog(files)
    except ValueError:
        # A malformed Task with a known identity is still present, never a deletion.
        valid = dict(files)
        for path,text in files.items():
            kind,_,key,_ = rules.location(path)
            if kind=='TASK':
                try:
                    rules.parse_document(path,text)
                except ValueError as exc:
                    invalid[key] = f'{key}: {path}: {exc}'
                    del valid[path]
        docs = rules.catalog(valid)
        if invalid.keys() & docs.keys():
            raise ValueError('duplicate Task ID')
    errors = rules.check_history(files,history,files)
    if errors:
        raise ValueError(', '.join(errors))
    versions = {path:hashlib.sha256(text.encode()).hexdigest() for path,text in files.items()}
    specs = {d['owner']:d['path'] for d in docs.values() if d['kind']=='SPEC'}
    owners = {key:d['owner'] for key,d in docs.items() if d['kind']=='TASK'}
    opened,merged,reopen = [],[],[]
    bad_owners={rules.location(p)[1] for p in files if rules.location(p)[2] in invalid}
    with store.transaction() as db:
        project = db.execute('SELECT * FROM projects WHERE repo=?',(repo,)).fetchone()
        unfinished={r[0] for r in db.execute("SELECT task_id FROM tasks WHERE repo=? AND status NOT IN ('CANCELLED','MERGED')",(repo,))}
        previous = {r['task_id']:r['requirement_id'] for r in db.execute('SELECT * FROM tasks WHERE repo=?',(repo,))}
        for key,d in docs.items():
            if d['kind']!='REQUIREMENT':
                continue
            db.execute("""INSERT INTO requirements(repo,requirement_id,source_path,source_oid,spec_oid)
                          VALUES(?,?,?,?,?) ON CONFLICT(repo,requirement_id) DO UPDATE SET
                          source_path=excluded.source_path,source_oid=excluded.source_oid,spec_oid=excluded.spec_oid""",
                       (repo,key,d['path'],versions[d['path']],versions.get(specs.get(key))))
        for key,owner in owners.items():
            d = docs[key]
            if previous.get(key,owner)!=owner:
                raise ValueError(f'{key}: changed owner')
            db.execute("""INSERT INTO tasks(repo,task_id,requirement_id,source_path,source_oid,title,depends_on,
                          complexity,risk,priority,branch) VALUES(?,?,?,?,?,?,?,?,?,?,?)
                          ON CONFLICT(repo,task_id) DO UPDATE SET source_path=excluded.source_path,
                          source_oid=excluded.source_oid,title=excluded.title,depends_on=excluded.depends_on,
                          complexity=excluded.complexity,risk=excluded.risk,priority=excluded.priority""",
                       (repo,key,owner,d['path'],versions[d['path']],d['title'],packed(d['depends_on']),
                        d['complexity'],d['risk'],d['priority'],'loop-manager/'+key))
            sources=[d['path'],docs[owner]['path'],specs.get(owner)]
            text='\n'.join(files[p] for p in sources if p)
            basis=[versions.get(p) for p in sources]
            common=[versions.get(p) for p in ('docs/PRODUCT.md','docs/ARCHITECTURE.md')]
            related={p:v for p,v in versions.items() if p.startswith('docs/domains/') and
                     (p in text or p.removeprefix('docs/') in text)}
            old=db.execute("SELECT t.status,r.* FROM tasks t JOIN task_runs r USING(repo,task_id) "
                           "WHERE repo=? AND task_id=?",(repo,key)).fetchone()
            info=json.loads(old['worker_result'] or '{}') if old else {}
            touched={p:versions.get(p) for p in info.get('domains',{})}
            recheck=old and old['status']=='PR_OPEN' and info.get('basis')==basis
            common_only=recheck and info.get('related')==related and info.get('domains')==touched
            info.update(basis=basis,common=common,related=related,domains=touched)
            fingerprint=store.specification(info)
            changed = db.execute("""INSERT INTO task_runs(repo,task_id,specification_fingerprint) VALUES(?,?,?)
                          ON CONFLICT(repo,task_id) DO UPDATE SET specification_fingerprint=excluded.specification_fingerprint,
                          generation=generation+1,input_fingerprint=NULL WHERE specification_fingerprint IS NOT
                          excluded.specification_fingerprint""",(repo,key,fingerprint))
            if changed.rowcount:
                if old and old['status'] not in ('MERGED','CANCELLED'):
                    verify=recheck or old['manual_mode']=='SUBMITTED'
                    store.restart(db,repo,key,'VERIFYING' if verify else 'READY',
                                  '공통 문서 변경' if common_only else '명세 변경')
                db.execute("UPDATE task_runs SET worker_result=? WHERE repo=? AND task_id=?",(packed(info),repo,key))
        for key,message in invalid.items():
            db.execute("UPDATE tasks SET wait_reason=?,ready_at=NULL WHERE repo=? AND task_id=?",(message,repo,key))
        retired = dict(rules.path_ids(history))
        missing = retired.keys()-docs.keys()-invalid.keys()-previous.keys()
        recovered = set()
        known = retired|previous|owners
        for pull in sorted(pulls,key=lambda item:item.get('state')=='open'):
            task = implementation.classify(pull,repo,project['base_branch'],known)
            if task in missing and pull.get('merged_at'):
                recovered.add(task)
            elif task in previous or task in owners:
                implementation.record_pull(db,repo,pull,task)
                if pull['merged_at']:
                    merged.append((pull,task))
                elif pull['state']=='closed' and task in owners:
                    row=db.execute("SELECT block_reason,request_kind,pr_url FROM tasks JOIN task_runs USING(repo,task_id) "
                                   "WHERE repo=? AND task_id=?",(repo,task)).fetchone()
                    if row[0]=='미병합 PR 닫힘' and row[1]=='unblock' and row[2]==pull['html_url']:
                        reopen.append((pull,task))
                if pull['state']=='open':
                    opened.append((pull,task))
                    head=pull['head']['sha']
                    row=db.execute("SELECT t.status,r.candidate_sha,r.worker_result FROM tasks t JOIN task_runs r USING(repo,task_id) "
                                   "WHERE repo=? AND task_id=?",(repo,task)).fetchone()
                    last=json.loads(row['worker_result'] or '{}').get('remote')
                    if row['status'] in ('BLOCKED','PR_OPEN') and row['candidate_sha'] and head not in (last,row['candidate_sha']):
                        store.restart(db,repo,task,'VERIFYING','사용자 변경')
                    elif row['status']=='PR_OPEN' and pull.get('mergeable') is False:
                        store.restart(db,repo,task,'READY','충돌 해결')
        for key in previous.keys()-owners.keys()-invalid.keys():
            if store.cancel(repo,key,revision,'base 문서 삭제',transaction=db):
                store.notify(db,f'cancel:{repo}:{key}',repo,key,f'{key} 취소. 브랜치와 작업물을 보존합니다.')
            elif key in unfinished and any(task==key for _,task in merged):
                store.notify(db,f'merged:{repo}:{key}',repo,key,f'{key} 문서 삭제와 병합이 겹쳤습니다.')
        completed = {r[0] for r in db.execute("SELECT task_id FROM tasks WHERE repo=? AND status='MERGED'",(repo,))}
        cancelled = {r[0] for r in db.execute('SELECT task_id FROM task_tombstones WHERE repo=?',(repo,))}
        completed.update(recovered)
        cancelled.update(missing-completed)
        cancelled.difference_update(completed)
        for row in db.execute('SELECT * FROM requirements WHERE repo=?',(repo,)).fetchall():
            key = row['requirement_id']
            if row['status']=='WITHDRAWN':
                cancelled.add(key)
            elif key in docs and docs[key]['archived']:
                if archives is None:
                    if row['status']=='SATISFIED' and row['archive_commit'] and row['archive_tree']:
                        completed.add(key)
                    continue
                commit,oid=archives[key]
                if not commit and row['archive_tree']==oid and row['status']=='SATISFIED':
                    proof=db.execute("SELECT 1 FROM requirement_reviews WHERE repo=? AND requirement_id=? "
                                     "AND verdict='SATISFIED' AND base_sha=? AND bundle_tree=?",
                                     (repo,key,row['archive_commit'],oid)).fetchone()
                    if proof:
                        commit=row['archive_commit']
                db.execute("UPDATE requirements SET status=?,archive_commit=?,archive_tree=? WHERE repo=? AND requirement_id=?",
                           ('SATISFIED' if commit else 'ACTIVE',commit,oid,repo,key))
                if commit:
                    completed.add(key)
                    db.execute("UPDATE requirement_reviews SET stage=NULL,request_result='보관 확인 완료',"
                               "generation=generation+1 WHERE repo=? AND requirement_id=? AND (stage IS NOT NULL OR request_result='원격 보관 확인 대기')",(repo,key))
            elif key not in docs and row['status']=='ACTIVE':
                store.notify(db,f'withdraw:{repo}:{key}',repo,key,f'{key} 기획 철회')
                db.execute("UPDATE requirements SET status='WITHDRAWN' WHERE repo=? AND requirement_id=?",(repo,key))
                cancelled.add(key)
        db.execute("UPDATE requirement_reviews SET stage=NULL,generation=generation+1 WHERE repo=? AND stage IS NOT NULL "
                   "AND requirement_id IN (SELECT requirement_id FROM requirements WHERE repo=? AND status='WITHDRAWN')",
                   (repo,repo))
        for request in db.execute("SELECT r.*,t.status FROM task_runs r JOIN tasks t USING(repo,task_id) "
                                  "WHERE repo=? AND request_kind IS NOT NULL",(repo,)).fetchall():
            key=request['task_id']
            if any(task==key for _,task in reopen):
                continue
            manual=request['request_kind']=='manual_complete'
            if key in owners and key not in completed|cancelled and (manual or request['status']=='BLOCKED'):
                verify=manual or request['manual_mode']=='SUBMITTED' or request['last_error']=='verify'
                store.restart(db,repo,key,'VERIFYING' if verify else 'READY')
                store.finish_request_in(db,repo,key,request['request_id'],'제출 검증 예약' if manual else '차단 재평가 예약',
                                        manual_mode='SUBMITTED' if manual else None)
            else:
                store.finish_request_in(db,repo,key,request['request_id'],'현재 Task 상태 확인 필요')
        graph,errors = rules.dependency_graph(docs,completed,cancelled)
        uncovered,ac_errors = rules.coverage(docs,cancelled=cancelled)
        errors.extend(invalid.values())
        errors.extend(ac_errors)
        bad_owners.update(owners[m.split(':',1)[0]] for m in ac_errors)
        blocked = {}
        for message in errors:
            for key in message.split(':',1)[0].split(' → '):
                if key in owners:
                    blocked[key] = message
        for key,owner in owners.items():
            if key in completed or key in cancelled:
                continue
            reason = blocked.get(key)
            if docs[key]['archived'] or owner in cancelled:
                reason = '비활성 Requirement'
            elif not reason and graph[key]:
                reason = packed(graph[key])
            db.execute("""UPDATE tasks SET wait_reason=?,ready_at=CASE WHEN ? IS NULL THEN COALESCE(ready_at,?) END
                          WHERE repo=? AND task_id=? AND (wait_reason IS NOT 'PUBLISH' OR ? IS NOT NULL)""",
                       (reason,reason,time.time(),repo,key,reason))
        # Loss of external prerequisite evidence can invalidate an unchanged Task.
        waiting = db.execute("""SELECT repo,task_id,manual_mode,status,input_fingerprint
                                FROM tasks JOIN task_runs USING(repo,task_id)
                                WHERE repo=? AND ready_at IS NULL AND status IN ('WORKING','VERIFYING','REVIEWING')""",
                             (repo,)).fetchall()
        for _,task,mode,status,fingerprint in waiting:
            resume='VERIFYING' if mode=='SUBMITTED' else 'READY'
            if status==resume and fingerprint is None:
                continue
            db.execute("UPDATE task_runs SET generation=generation+1,input_fingerprint=NULL "
                       "WHERE repo=? AND task_id=?",(repo,task))
            db.execute("UPDATE tasks SET status=? WHERE repo=? AND task_id=?",(resume,repo,task))
        db.execute("UPDATE projects SET observed_base_sha=?,last_error=NULL WHERE repo=?",(revision,repo))
    return dict(uncovered=uncovered,graph=graph,errors=errors,completed=completed,cancelled=cancelled,open=opened,
                docs=docs,merged=merged,reopen=reopen,invalid=bad_owners)
