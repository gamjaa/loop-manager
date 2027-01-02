"""Rebuild the scheduling cache from a complete base tree and PR evidence."""
import hashlib
import json
import importlib.util
from pathlib import Path
import time

from loop_manager_internal.git import implementation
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


def observe(store,repository,github):
    revision = repository.refresh()
    files,history = read_base(repository,revision)
    pulls = github.pulls()
    result = synchronize(store,repository.repo,revision,files,pulls,history=history)
    for pull,task in result['open']:
        implementation.receive(store,github,pull,task)
        current=store.task(repository.repo,task)
        if current['status'] in ('READY','VERIFYING','REVIEWING','BLOCKED') and not pull.get('draft'):
            github.set_draft(pull,True)
    return result


def synchronize(store,repo,revision,files,pulls,*,history=(),complete=True):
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
    opened = []
    with store.transaction() as db:
        project = db.execute('SELECT * FROM projects WHERE repo=?',(repo,)).fetchone()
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
            store.cancel(repo,key,revision,'base 문서 삭제',transaction=db)
        completed = {r[0] for r in db.execute("SELECT task_id FROM tasks WHERE repo=? AND status='MERGED'",(repo,))}
        cancelled = {r[0] for r in db.execute('SELECT task_id FROM task_tombstones WHERE repo=?',(repo,))}
        completed.update(recovered)
        cancelled.update(missing-completed)
        for row in db.execute('SELECT * FROM requirements WHERE repo=?',(repo,)).fetchall():
            key = row['requirement_id']
            if row['status']=='WITHDRAWN':
                cancelled.add(key)
            elif key in docs and docs[key]['archived']:
                if row['status']=='SATISFIED' and row['archive_commit'] and row['archive_tree']:
                    completed.add(key)
            elif key not in docs and row['status']=='ACTIVE':
                db.execute("UPDATE requirements SET status='WITHDRAWN' WHERE repo=? AND requirement_id=?",(repo,key))
                cancelled.add(key)
        for request in db.execute("SELECT r.*,t.status FROM task_runs r JOIN tasks t USING(repo,task_id) "
                                  "WHERE repo=? AND request_kind IS NOT NULL",(repo,)).fetchall():
            key=request['task_id']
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
    return dict(uncovered=uncovered,graph=graph,errors=errors,completed=completed,cancelled=cancelled,open=opened)
