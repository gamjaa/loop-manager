"""Requirement readiness, shared verification and final decisions."""
import hashlib
import json
import re
import time

from loop_manager_internal.git import completion
from loop_manager_internal.storage.state import Store,packed


def validate(criteria,verdict,items):
    if not isinstance(items,list):
        raise ValueError('AC 목록 누락')
    seen=set()
    results=set()
    for item in items:
        if not isinstance(item,dict) or item.get('id') not in criteria:
            raise ValueError('미존재 AC')
        if item['id'] in seen:
            raise ValueError('중복 AC')
        seen.add(item['id'])
        if not isinstance(item.get('evidence'),str) or not item['evidence'].strip():
            raise ValueError('AC 근거 누락')
        if item.get('result') not in ('SATISFIED','UNSATISFIED','UNRESOLVED'):
            raise ValueError('AC 판정 오류')
        results.add(item['result'])
    if not criteria or seen!=set(criteria):
        raise ValueError('AC 누락')
    expected=next(v for v in ('UNSATISFIED','UNRESOLVED','SATISFIED') if v in results)
    if verdict!=expected:
        raise ValueError('전체 판정 모순')


def record(db,repo,base,tree,command):
    db.execute("INSERT OR IGNORE INTO verified_commits VALUES(?,?,?,?,?)",(repo,base,tree,command,time.time()))


def prepare(store,git,base,docs,pulls,invalid,timeout):
    repo=git.repo
    if not pulls and not store.rows("SELECT 1 FROM requirement_reviews WHERE repo=? AND (stage IS NOT NULL OR "
                                    "(request_id IS NOT NULL AND request_result IS NULL))",(repo,)) and not store.rows(
            "SELECT 1 FROM tasks WHERE repo=? AND status='MERGED'",(repo,)):
        return
    command,relevant=completion.verification_input(git,base,timeout)
    root=git.git('rev-parse',base+'^{tree}')
    for pull,task in pulls:
        merged=pull.get('merge_commit_sha')
        if not isinstance(merged,str) or not re.fullmatch(completion.SHA,merged):
            continue
        run=store.task(repo,task)
        if store.rows("SELECT 1 FROM verified_commits WHERE repo=? AND base_sha=? AND verify_command_fingerprint=?",
                      (repo,merged,command)):
            continue
        if (run['verified_candidate']!=pull['head']['sha'] or run['verify_command_fingerprint']!=command
                or not run['verified_tree'] or git.git('merge-base',merged,base,check=False)!=merged):
            continue
        tree=git.git('rev-parse',merged+'^{tree}')
        if completion.verified_merge(git,run,merged,tree,relevant):
            with store.transaction() as db:
                record(db,repo,merged,tree,command)
    verified=next((v['base_sha'] for v in store.rows(
        "SELECT * FROM verified_commits WHERE repo=? AND verify_command_fingerprint=? ORDER BY verified_at DESC",
        (repo,command)) if completion.reusable(git,v['base_sha'],base,relevant)),None)
    for q in store.rows("SELECT * FROM requirements WHERE repo=? AND status='ACTIVE'",(repo,)):
        rid=q['requirement_id']
        key=(repo,rid)
        doc=docs[rid]
        folder=q['source_path'].rsplit('/',1)[0]
        tasks=store.rows("SELECT task_id,status FROM tasks WHERE repo=? AND requirement_id=? ORDER BY task_id",key)
        finished=[t['task_id'] for t in tasks if t['status']=='MERGED']
        basis=packed([q['source_oid'],q['spec_oid'],finished,doc['archived']])
        pending=rid in invalid or any(t['status'] not in ('MERGED','CANCELLED') for t in tasks)
        prior=store.rows("SELECT * FROM requirement_reviews WHERE repo=? AND requirement_id=?",key)
        old=prior[0] if prior else {}
        requested=old.get('request_id') and old.get('request_result') is None
        continuing=old.get('stage') and old.get('basis')==basis
        if pending or (doc['archived'] or not finished) and not (requested or continuing):
            if old:
                with store.transaction() as db:
                    db.execute("UPDATE requirement_reviews SET stage=NULL,generation=generation+1,"
                               "verdict=NULL,ac_evidence=NULL,input_fingerprint=NULL,"
                               "request_result='미완료 Task 또는 식별 오류' WHERE repo=? AND requirement_id=? "
                               "AND (stage IS NOT NULL OR (request_id IS NOT NULL AND request_result IS NULL))",key)
            continue
        oid=completion.tree(git,base,folder)
        if not oid:
            raise ValueError('검토 문서 트리 누락')
        same=old.get('basis')==basis and not requested
        if same and old['verdict'] in ('UNSATISFIED','UNRESOLVED'):
            continue
        intact=old.get('verified_sha') and store.rows(
            "SELECT 1 FROM verified_commits WHERE repo=? AND base_sha=? AND verify_command_fingerprint=?",
            (repo,old['verified_sha'],command))
        if same and old['bundle_tree']==oid and old['command']==command and (intact or old['stage']=='base_verify'):
            if old['base_sha']==base and old['stage'] and (old['stage']!='base_verify' or not verified):
                continue
            if verified and old['verdict']=='SATISFIED' and completion.archive_interval(git,old['base_sha'],base,folder):
                with store.transaction() as db:
                    db.execute("UPDATE requirement_reviews SET stage='archive',retry_after=NULL WHERE repo=? AND requirement_id=?",key)
                continue
        with store.transaction() as db:
            db.execute("INSERT OR IGNORE INTO requirement_reviews(repo,requirement_id) VALUES(?,?)",key)
            db.execute("""UPDATE requirement_reviews SET generation=generation+1,input_fingerprint=NULL,
                       stage=?,base_sha=?,base_tree=?,bundle_tree=?,command=?,verified_sha=?,criteria=?,basis=?,
                       verdict=NULL,ac_evidence=NULL,retry_after=NULL,request_result='검토 대기'
                       WHERE repo=? AND requirement_id=?""",
                       ('final_review' if verified else 'base_verify',base,root,oid,command,verified,packed(doc['ac']),basis,*key))


def claim(db,name,cap,ready,resident,verifies,ai_busy,runtime):
    rows=db.execute("""SELECT r.*,p.observed_base_sha,p.provider,p.required_os,p.merged_at,p.revision
        FROM requirement_reviews r JOIN requirements q USING(repo,requirement_id) JOIN projects p USING(repo)
        WHERE p.enabled=1 AND q.status='ACTIVE' AND r.stage IS NOT NULL AND coalesce(r.retry_after,0)<=?
        AND (r.base_sha=p.observed_base_sha OR r.stage='archive')
        AND NOT EXISTS(SELECT 1 FROM pause_scopes WHERE repo IN ('*',r.repo) AND paused=1)
        AND NOT EXISTS(SELECT 1 FROM project_nodes n WHERE n.repo=r.repo AND n.node=? AND n.allowed=0)
        AND NOT EXISTS(SELECT 1 FROM assignments a WHERE a.repo=r.repo AND a.result IS NULL
          AND (a.target_id=r.requirement_id OR (r.stage IN ('base_verify','archive') AND a.stage=r.stage)))
        ORDER BY r.stage='archive',r.repo,r.requirement_id""",(time.time(),name))
    for row in rows:
        repo,rid,stage=row['repo'],row['requirement_id'],row['stage']
        if repo not in ready or row['required_os'] not in (None,cap['os']):
            continue
        role={'base_verify':'verify','final_review':'reviewer','archive':'archive'}[stage]
        if stage!='base_verify' and not db.execute(
                "SELECT 1 FROM verified_commits WHERE repo=? AND base_sha=? AND verify_command_fingerprint=?",
                (repo,row['verified_sha'],row['command'])).fetchone():
            db.execute("UPDATE requirement_reviews SET stage='base_verify',verdict=NULL,ac_evidence=NULL,verified_sha=NULL,request_result='Verify 근거 유실' "
                       "WHERE repo=? AND requirement_id=?",(repo,rid))
            continue
        if role not in cap['roles']:
            continue
        if role=='verify' and (verifies or resident and time.time()<(row['merged_at'] or 0)+30):
            continue
        if role=='reviewer' and (ai_busy or row['provider'] not in cap['providers']):
            continue
        fingerprint=hashlib.sha256(packed([runtime,stage,row['revision'],row['observed_base_sha'],
                    row['base_sha'],row['bundle_tree'],row['command'],row['verified_sha']]).encode()).hexdigest()
        db.execute("UPDATE requirement_reviews SET generation=generation+1,input_fingerprint=? "
                   "WHERE repo=? AND requirement_id=?",(fingerprint,repo,rid))
        return repo,rid,row['generation']+1,stage,fingerprint


def report(db,job,result):
    repo,rid,stage=job['repo'],job['target_id'],job['stage']
    key=(repo,rid)
    row=db.execute("SELECT * FROM requirement_reviews JOIN requirements USING(repo,requirement_id) "
                   "WHERE repo=? AND requirement_id=?",key).fetchone()
    if row['stage']!=stage or row['status']!='ACTIVE':
        return 'stale'
    evidence=result['evidence']
    passed=result['outcome']=='pass'
    if not passed:
        retry=time.time()+30
        if stage=='base_verify':
            db.execute("UPDATE requirement_reviews SET retry_after=?,request_result=? WHERE repo=? AND base_sha=? "
                       "AND stage='base_verify'",(retry,evidence,repo,row['base_sha']))
        else:
            db.execute("UPDATE requirement_reviews SET retry_after=?,request_result=? WHERE repo=? AND requirement_id=?",
                       (retry,evidence,*key))
        Store.notify(db,f'{stage}:{repo}:{rid}:{job["input_fingerprint"]}',repo,rid,evidence)
    elif stage=='base_verify':
        if result.get('command')!=row['command'] or result.get('tree')!=row['base_tree']:
            raise ValueError('Verify 입력 불일치')
        record(db,repo,row['base_sha'],row['base_tree'],row['command'])
        db.execute("UPDATE requirement_reviews SET stage='final_review',verified_sha=base_sha,retry_after=NULL,"
                   "request_result=? WHERE repo=? AND base_sha=? AND command=? AND stage='base_verify'",
                   (evidence,repo,row['base_sha'],row['command']))
    elif stage=='final_review':
        verdict=result.get('verdict')
        items=result.get('ac')
        validate(json.loads(row['criteria']),verdict,items)
        if not db.execute("SELECT 1 FROM verified_commits WHERE repo=? AND base_sha=? AND verify_command_fingerprint=?",
                          (repo,row['verified_sha'],row['command'])).fetchone():
            raise ValueError('Verify 근거 유실')
        satisfied=verdict=='SATISFIED'
        archived=row['source_path'].startswith('docs/changes/archive/')
        db.execute("UPDATE requirement_reviews SET stage=?,verdict=?,ac_evidence=?,request_result=?,retry_after=NULL "
                   "WHERE repo=? AND requirement_id=?",('archive' if satisfied and not archived else None,
                                                         verdict,packed(items),evidence,*key))
        if satisfied and archived:
            db.execute("UPDATE requirements SET status='SATISFIED',archive_commit=?,archive_tree=? "
                       "WHERE repo=? AND requirement_id=?",(row['base_sha'],row['bundle_tree'],*key))
        elif not satisfied:
            Store.notify(db,f'review:{repo}:{rid}:{job["generation"]}',repo,rid,verdict+' '+evidence+' '+packed(items))
    else:
        db.execute("UPDATE requirement_reviews SET stage=NULL,request_result='원격 보관 확인 대기' "
                   "WHERE repo=? AND requirement_id=?",key)
    db.execute('UPDATE assignments SET result=? WHERE authority=?',(packed(result),job['authority']))
    return 'accepted'
