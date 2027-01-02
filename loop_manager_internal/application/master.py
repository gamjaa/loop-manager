"""공통 조율 엔진. 실행기는 배정된 단계의 결과만 보고한다."""
import hashlib
import json
import re
import secrets
import sqlite3
import time

from loop_manager_internal.application import direct_commands
from loop_manager_internal.storage.state import packed, StateError

TTL = 30
STAGES = {'READY': ('worker','WORKING','VERIFYING'),
          'VERIFYING': ('verify','VERIFYING','REVIEWING'),
          'REVIEWING': ('reviewer','REVIEWING','REVIEWING')}
KEY = ('repo','target_id','generation','stage','input_fingerprint','authority')


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def execution_key(task):
    return tuple(task[k] for k in KEY)


class Master:
    def __init__(self,store,state,root,settings,runtime):
        self.runtime = runtime
        self.store,self.state,self.root,self.settings = store,state,root,settings
        self.ready = set()
        with store.transaction() as db:
            db.execute("UPDATE nodes SET seen=0")
            # A report queued by the old runtime must not renew its grant after a restart.
            pending=db.execute("SELECT repo,target_id FROM assignments WHERE runtime!=? AND result IS NULL",
                               (runtime,)).fetchall()
            db.executemany("UPDATE tasks SET status='BLOCKED',block_reason='실행 버전 변경 후 작업물 확인 필요' "
                           "WHERE repo=? AND task_id=? AND status IN ('WORKING','VERIFYING','REVIEWING')",pending)
            db.executemany("UPDATE task_runs SET generation=generation+1,input_fingerprint=NULL "
                           "WHERE repo=? AND task_id=?",pending)

    def admin(self,args):
        if args.command=='nodes':
            action,name=args.action,args.name
            if action=='list':
                return self.store.rows("SELECT name,mode,seen,seen>? AS online,capabilities,error FROM nodes",(time.time()-TTL,))
            if not name or not re.fullmatch(r'[\w.-]{1,64}',name) or name=='auto' or (name=='local' and action in ('remove','register')):
                raise ValueError('원격 Node 이름이 필요합니다.')
            with self.store.transaction() as db:
                if action=='register':
                    token=secrets.token_urlsafe(32)
                    db.execute('INSERT INTO nodes(name,secret) VALUES(?,?)',(name,digest(token)))
                    return dict(name=name,token=token)
                if action=='remove':
                    if db.execute('SELECT 1 FROM assignments WHERE node=?',(name,)).fetchone():
                        raise StateError('먼저 Drain과 지정 해제를 완료하세요.')
                    changed=db.execute('DELETE FROM nodes WHERE name=?',(name,))
                else:
                    mode={'pause':'PAUSED','resume':'ACTIVE','drain':'DRAINING'}[action]
                    if action=='resume' and not db.execute('SELECT 1 FROM assignments WHERE node=? AND result IS NULL',(name,)).fetchone():
                        db.execute("UPDATE nodes SET error=NULL WHERE name=? AND error='프로세스 종료 확인 필요'",(name,))
                    changed=db.execute('UPDATE nodes SET mode=? WHERE name=?',(mode,name))
                if not changed.rowcount:
                    raise StateError('등록되지 않은 Node')
                return dict(name=name,result=action)

        if args.command not in ('list','logs','usage','status','pause','resume','add','remove'):
            raise StateError('아직 지원하지 않는 v2 명령입니다.')
        return direct_commands.execute(args,self.store,self.state)

    def active(self,name):
        return [list(execution_key(row)) for row in self.store.rows(
            "SELECT a.* FROM assignments a JOIN projects p USING(repo) "
            "JOIN task_runs r ON r.repo=a.repo AND r.task_id=a.target_id "
            "WHERE a.node=? AND a.result IS NULL AND p.enabled=1 AND r.generation=a.generation "
            "AND r.input_fingerprint=a.input_fingerprint",(name,))]

    def pull(self,name,request):
        with self.store.transaction() as db:
            node = db.execute("SELECT * FROM nodes WHERE name=? AND seen>? AND mode='ACTIVE' AND error IS NULL",
                              (name,time.time()-TTL)).fetchone()
            if not node:
                return None
            prior = db.execute("SELECT a.*,p.enabled FROM assignments a JOIN projects p USING(repo) "
                               "WHERE node=? AND request=?",(name,request)).fetchone()
            if prior:
                if prior['result'] is not None or not prior['enabled']:
                    return None
                return {k:prior[k] for k in (*KEY,'node','request','runtime')}
            cap = json.loads(node['capabilities'])
            active = db.execute("SELECT stage FROM assignments WHERE node=? AND result IS NULL",(name,)).fetchall()
            verifies = sum(row[0]=='verify' for row in active)
            candidates = db.execute("""
                SELECT t.repo,t.task_id,t.status,t.source_oid,p.provider,p.required_os,p.observed_base_sha,
                       p.revision,r.candidate_sha,r.specification_fingerprint
                FROM tasks t JOIN task_runs r USING(repo,task_id) JOIN projects p USING(repo)
                JOIN requirements q USING(repo,requirement_id)
                LEFT JOIN assignments a ON a.repo=t.repo AND a.target_id=t.task_id
                WHERE p.enabled=1 AND q.status='ACTIVE' AND t.wait_reason IS NULL AND t.ready_at IS NOT NULL
                  AND (a.node IS NULL OR (a.node=? AND a.result IS NOT NULL))
                  AND NOT EXISTS (SELECT 1 FROM project_nodes n WHERE n.repo=t.repo AND n.node=? AND n.allowed=0)
                ORDER BY t.ready_at,t.repo,t.task_id""",(name,name)).fetchall()
            for row in candidates:
                repo,target = row['repo'],row['task_id']
                if repo not in self.ready or row['status'] not in STAGES:
                    continue
                stage,status,_ = STAGES[row['status']]
                if stage not in cap['roles'] or row['required_os'] not in (None,cap['os']):
                    continue
                if stage=='verify':
                    if verifies:
                        continue
                elif row['provider'] not in cap['providers'] or len(active)-verifies>=cap['slots']:
                    continue
                fingerprint = digest(packed([self.runtime,stage,row['revision'],row['observed_base_sha'],
                                             row['specification_fingerprint'],row['source_oid'],row['candidate_sha']]))
                generation = self.store.claim(repo,target,row['status'],status,fingerprint,transaction=db)
                if generation is None:
                    continue
                task = dict(repo=repo,target_id=target,node=name,generation=generation,stage=stage,
                            input_fingerprint=fingerprint,authority=secrets.token_hex(32),request=request,runtime=self.runtime)
                db.execute("INSERT OR REPLACE INTO assignments(repo,target_id,node,generation,stage,input_fingerprint,"
                           "authority,request,runtime) VALUES(:repo,:target_id,:node,:generation,:stage,:input_fingerprint,"
                           ":authority,:request,:runtime)",task)
                return task

    def report(self,name,key,result):
        if (not isinstance(key,(list,tuple)) or len(key)!=len(KEY) or type(key[2]) is not int
                or any(not isinstance(v,str) or not v for i,v in enumerate(key) if i!=2)):
            raise ValueError('실행 식별 오류')
        repo,target,generation,stage,fingerprint,_ = key
        with self.store.transaction() as db:
            job = db.execute("SELECT a.* FROM assignments a JOIN projects p USING(repo) "
                             "JOIN task_runs r ON r.repo=a.repo AND r.task_id=a.target_id "
                             "WHERE a.repo=? AND a.target_id=? AND a.node=? AND p.enabled=1 "
                             "AND r.generation=a.generation AND r.input_fingerprint=a.input_fingerprint",
                             (repo,target,name)).fetchone()
            if not job or execution_key(job)!=tuple(key):
                return 'stale'
            if job['result'] is not None:
                return 'duplicate' if job['result']==packed(result) else 'conflict'
            if (not isinstance(result,dict) or result.get('runtime')!=self.runtime
                    or result.get('outcome') not in ('pass','blocked')
                    or not isinstance(result.get('evidence'),str) or not result['evidence'].strip()):
                raise ValueError('단계 결과 또는 실행 버전 오류')
            passed = result['outcome']=='pass'
            _,status,next_status = next(item for item in STAGES.values() if item[0]==stage)
            candidate = result.get('candidate_sha')
            if stage=='worker' and passed:
                if not isinstance(candidate,str) or not re.fullmatch('[a-f0-9]{40}|[a-f0-9]{64}',candidate):
                    raise ValueError('후보 SHA 오류')
            elif candidate is not None:
                raise ValueError('Worker만 후보를 변경할 수 있습니다.')
            if not self.store.apply(repo,target,generation,fingerprint,status,next_status if passed else 'BLOCKED',
                                    stage=stage,success=passed,evidence=result['evidence'],candidate_sha=candidate,
                                    reason=None if passed else result['evidence'],transaction=db):
                return 'stale'
            if passed and stage=='reviewer':
                db.execute("UPDATE tasks SET wait_reason='PUBLISH' WHERE repo=? AND task_id=?",(repo,target))
            db.execute("UPDATE assignments SET result=? WHERE authority=?",(packed(result),job['authority']))
            return 'accepted'

    def local(self,execute):
        task = self.pull('local',secrets.token_hex(16))
        if task is None:
            return None
        key = execution_key(task)
        from loop_manager_internal.application.node import invoke
        result = invoke(execute,task,self.state,self.root,self.settings,lambda:list(key) in self.active('local'))
        return self.report('local',key,dict(result,runtime=self.runtime))

    def cycle(self,repositories=None):
        from loop_manager_internal.catalog.workflow import observe
        from loop_manager_internal.execution.validation_feedback import redact_secrets
        from loop_manager_internal.git.repository import Repository,GitHub
        self.ready.clear()
        for project in self.store.rows("SELECT * FROM projects WHERE enabled=1 OR request_kind='remove'"):
            repo=project['repo']
            if (repositories is not None and repo not in repositories) or self.store.paused(repo):
                continue
            if project['request_kind']=='remove':
                self.store.finish_project_request(repo,project['request_id'],'등록 해제 완료')
                continue
            repository=Repository(project,self.state,self.store)
            try:
                with repository.observation():
                    observe(self.store,repository,GitHub(repo))
                if project['request_kind']=='register':
                    self.store.finish_project_request(repo,project['request_id'],'등록 완료')
                self.ready.add(repo)
            except (RuntimeError,ValueError,OSError,sqlite3.Error) as exc:
                with self.store.transaction() as db:
                    db.execute("UPDATE projects SET last_error=? WHERE repo=?",(redact_secrets(str(exc)),repo))
