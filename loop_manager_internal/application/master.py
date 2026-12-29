"""Single-writer scheduling for the resident Master."""
import hashlib
import json
import re
import secrets
import time

from loop_manager_internal.agents.runner import AgentFailure, AgentSuccess, decision
from loop_manager_internal.application import direct_commands, node
from loop_manager_internal.application.coordinator import Coordinator
from loop_manager_internal.application.completion import complete
from loop_manager_internal.catalog.observer import planning_targets, related_plans
from loop_manager_internal.notifications.outbox import deliver
from loop_manager_internal.planning.proposals import metadata,record_pull,usage_body
from loop_manager_internal.storage.state import packed, StateError, TERMINAL

TTL=30
SCHEMA="""
CREATE TABLE IF NOT EXISTS nodes (
 name TEXT PRIMARY KEY, secret TEXT UNIQUE NOT NULL, mode TEXT NOT NULL DEFAULT 'ACTIVE',
 seen REAL DEFAULT 0, capabilities TEXT, error TEXT);
CREATE TABLE IF NOT EXISTS assignments (
 repo TEXT, scope TEXT, generation INTEGER DEFAULT 0, node TEXT, pinned TEXT,
 role TEXT, request TEXT, base TEXT, reason TEXT, feedback TEXT, account TEXT, result TEXT, retry REAL DEFAULT 0,
 PRIMARY KEY(repo,scope));
CREATE TABLE IF NOT EXISTS account_limits (account TEXT PRIMARY KEY, retry REAL);
"""
STAGES={'READY':'worker','WORKING':'worker','VERIFYING':'verify','REVIEWING':'reviewer'}


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def execution_key(task):
    return task['repo'],task['scope'],task['generation'],task['request']


class Master:
    def __init__(self,store,state,root,settings,runtime):
        self.runtime=runtime
        self.store,self.state,self.settings=store,state,settings
        self.c=Coordinator(store,state,root,settings)
        self.c.distributed=True
        self.c.mode='all'
        with store.connect(write=True) as db:
            db.executescript(SCHEMA)
        self.ready=set()
        self.archives={}
        with store.transaction() as db:
            db.execute("UPDATE nodes SET seen=0")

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
                    if db.execute('SELECT 1 FROM assignments WHERE node=? OR pinned=?',(name,name)).fetchone():
                        raise StateError('먼저 Drain과 지정 해제를 완료하세요.')
                    changed=db.execute('DELETE FROM nodes WHERE name=?',(name,))
                else:
                    mode={'pause':'PAUSED','resume':'ACTIVE','drain':'DRAINING'}[action]
                    if action=='resume' and not db.execute('SELECT 1 FROM assignments WHERE node=? AND role IS NOT NULL',(name,)).fetchone():
                        db.execute("UPDATE nodes SET error=NULL WHERE name=? AND error='프로세스 종료 확인 필요'",(name,))
                    changed=db.execute('UPDATE nodes SET mode=? WHERE name=?',(mode,name))
                if not changed.rowcount:
                    raise StateError('등록되지 않은 Node')
                return dict(name=name,result=action)
        if args.command=='assign':
            repo=direct_commands.project(self.store,args.repository)['repo']
            scope=args.plan_id
            target=None if args.name=='auto' else args.name
            planner=scope.startswith('R-')
            if planner and not self.store.rows('SELECT 1 FROM requirement_states WHERE repo=? AND requirement_id=?',(repo,scope)):
                raise StateError('등록되지 않은 R')
            plan=None if planner else self.store.plan(repo,scope)
            if plan and target and (plan['status'] in TERMINAL or plan['manual_mode']=='MANUAL_WORKING'):
                raise StateError('재배정할 수 없는 작업')
            with self.store.transaction() as db:
                if target and not db.execute('SELECT 1 FROM nodes WHERE name=?',(target,)).fetchone():
                    raise StateError('등록되지 않은 Node')
                row=db.execute('SELECT * FROM assignments WHERE repo=? AND scope=?',(repo,scope)).fetchone()
                if row and row['role'] and not args.confirmed_stopped:
                    raise StateError('실행 중입니다. Drain 후 재시도하세요.')
                if row and row['result']:
                    raise StateError('결과 확인 중입니다.')
                if row and row['node'] and not args.confirmed_stopped:
                    raise StateError('기존 배정이 있습니다. Drain 후 지정하세요.')
                if row and row['node']:
                    if row['role'] and row['account']:
                        db.execute("INSERT OR REPLACE INTO external_jobs(job_key,repo,kind,target,expected_input) VALUES(?,?,'late_usage',?,?)",
                                   ('late:'+packed(execution_key(row)),repo,scope,packed([row['node'],row['role']])))
                    self.release(db,repo,scope)
                db.execute('INSERT INTO assignments(repo,scope,pinned) VALUES(?,?,?) ON CONFLICT(repo,scope) '
                           'DO UPDATE SET pinned=excluded.pinned,retry=0',(repo,scope,target))
            return dict(repo=repo,scope=scope,node=target)
        if args.command=='manual' and args.manual_command=='start':
            repo=direct_commands.project(self.store,args.repository)['repo']
            if repo not in self.ready or self.store.paused(repo):
                raise StateError('프로젝트 관측 또는 재개 대기')
            plan=self.store.plan(repo,args.plan_id)
            if plan['manual_mode']!='MANUAL_WORKING':
                self.store.request(repo,args.plan_id,'manual_start',reserve_only=True)
            return dict(branch=plan['branch'],result='수동 예약 완료')
        if args.command not in ('list','logs','status','usage','pause','resume','manual','unblock','remove','add'):
            raise ValueError('지원하지 않는 중앙 명령')
        if args.command=='add':
            from pathlib import Path
            path=Path(args.repository).expanduser().resolve()
            if self.store.rows('SELECT 1 FROM projects p JOIN assignments a USING(repo) WHERE p.path=? AND a.role IS NOT NULL',(str(path),)):
                raise StateError('진행 중인 배정이 있습니다.')
        data=direct_commands.execute(args,self.store,self.state)
        if args.command=='add':
            self.ready.clear()
        if args.command=='status':
            data['assignments']=self.store.rows('SELECT repo,scope,node,pinned,role,generation,retry FROM assignments')
            projects={r['repo']:r for r in data['projects']}
            data['assignments']=[a for a in data['assignments'] if a['repo'] in projects]
            stages={(p['repo'],p['plan_id']):STAGES.get(p['status']) for p in data['plans']}
            for item in data['assignments']:
                repo,scope=item['repo'],item['scope']
                binding=item['pinned'] or item['node']
                role=stages.get((repo,scope),'planner' if scope.startswith('R-') else None)
                if binding and role and not item['role']:
                    selected,reason=self.eligible(projects[repo],scope,role,binding)
                    if not selected:
                        item['wait_reason']=reason
        return data

    def release(self,db,repo,scope):
        db.execute('UPDATE assignments SET node=NULL,role=NULL,result=NULL,generation=generation+1 WHERE repo=? AND scope=?',(repo,scope))
        db.execute('UPDATE exec_plan_runs SET generation=generation+1,input_fingerprint=NULL WHERE repo=? AND plan_id=?',(repo,scope))
        db.execute("UPDATE exec_plans SET status='VERIFYING' WHERE repo=? AND plan_id=? AND status='REVIEWING'",(repo,scope))

    def eligible(self,project,scope,role,binding,*,recheck=False):
        config=self.settings.values
        repo,provider=project['repo'],project['provider']
        def values(key,section=repo):
            return config.get(section,key,fallback='').replace(',',' ').split()
        allowed,preferred=values('nodes'),values('prefer')
        required=set(values('tools')+values('tools',repo+'/'+scope))
        os_name=config.get(repo+'/'+scope,'os',fallback=config.get(repo,'os',fallback=''))
        jobs=self.store.rows('SELECT * FROM assignments WHERE role IS NOT NULL')
        if role=='archive' and any(j['repo']==repo and j['role']=='archive' for j in jobs):
            return None,'보관 진행 중'
        ai=role not in ('verify','archive')
        limit=config.getint(repo,'workers',fallback=1) if role=='worker' else 1
        if role in ('planner','worker') and sum(j['role']==role and j['repo']==repo for j in jobs)>=limit:
            return None,'프로젝트 실행 한도'
        choices=[]
        waiting='Node 미등록'
        for item in self.store.rows('SELECT * FROM nodes WHERE ? IS NULL OR name=?',(binding,binding)):
            name=item['name']
            if item['error'] or item['seen']<=time.time()-TTL:
                waiting=item['error'] or 'Node 오프라인'
                continue
            if item['mode']!='ACTIVE' and not (recheck and item['mode']=='DRAINING'):
                waiting=item['mode']
                continue
            waiting='Node 실행 조건 불일치'
            if allowed and name not in allowed:
                continue
            cap=json.loads(item['capabilities'])
            roles={'planner'} if role=='planner' else {'worker','verify','reviewer'}
            if role=='archive':
                roles={'archive'}
            if not roles.issubset(cap['roles']) or not required.issubset(cap['tools']) or (os_name and cap['os']!=os_name):
                continue
            if role!='archive' and provider not in cap['providers']:
                continue
            account=provider+'/'+config.get('node:'+name,provider,fallback='default')
            if ai:
                waiting='AI 계정 한도'
                if self.store.rows('SELECT 1 FROM account_limits WHERE account=? AND retry>?',(account,time.time())):
                    continue
                if sum(j['account']==account for j in jobs)>=config.getint('accounts',account,fallback=self.settings.max_ai):
                    continue
            waiting='Node 실행 한도'
            free=(cap['slots'] if ai else 1)-sum(j['node']==name and (j['role'] not in ('verify','archive'))==ai for j in jobs)
            if free>0:
                choices.append((preferred.index(name) if name in preferred else len(preferred),-free,name,account if ai else None))
        return min(choices)[2:] if choices else (None,waiting)

    def reviewed(self,repo,scope,run):
        return self.store.rows("SELECT 1 FROM validation_receipts WHERE repo=? AND plan_id=? AND stage='review' "
                               "AND success=1 AND generation=? AND input_fingerprint=?",
                               (repo,scope,run['generation'],run['input_fingerprint']))

    def task(self,job):
        inputs=node.inputs(self.store,job['repo'])
        if job['feedback']:
            for run in inputs['exec_plan_runs']:
                if run['plan_id']==job['scope']:
                    run['last_error']=job['feedback']
        return dict(repo=job['repo'],scope=job['scope'],generation=job['generation'],role=job['role'],
                    request=job['request'],base=job['base'],reason=job['reason'],inputs=inputs)

    def pull(self,name,request=None):
        if request:
            existing=self.store.rows("SELECT * FROM assignments WHERE node=? AND request=? AND role IS NOT NULL AND result IS NULL",(name,request))
            if existing:
                job=existing[0]
                if (job['repo'] in self.ready and not self.store.paused(job['repo'])
                        and self.store.rows("SELECT 1 FROM nodes WHERE name=? AND mode!='PAUSED' AND seen>? AND error IS NULL",(name,time.time()-TTL))
                        and (job['role'] in ('planner','archive') or self.store.plan(job['repo'],job['scope'])['generation']==job['generation'])):
                    return self.task(job)
                raise StateError('배정 재확인 대기')
        else:
            request=secrets.token_hex(16)
        for project in self.store.rows('SELECT * FROM projects WHERE enabled=1 ORDER BY repo'):
            repo=project['repo']
            if repo not in self.ready or self.store.paused(repo):
                continue
            snapshot=self.c.catalogs[repo]
            work=[(key,'planner',reason) for key,reason in planning_targets(self.store,repo,snapshot)]
            for row in self.store.rows("SELECT * FROM exec_plans WHERE repo=? AND draft=0 AND status IN "
                    "('READY','WORKING','VERIFYING','REVIEWING') ORDER BY status='READY',"
                    "CASE priority WHEN 'critical' THEN 0 WHEN 'high' THEN 1 WHEN 'normal' THEN 2 ELSE 3 END,plan_id",(repo,)):
                if row['plan_id'] in snapshot.plans and not any(p in snapshot.errors for p in [row['source_path'],*json.loads(row['sources'])]):
                    work.append((row['plan_id'],STAGES[row['status']],row['status']))
            work.extend(self.archives.get(repo,[]))
            for scope,role,reason in work:
                rows=self.store.rows('SELECT * FROM assignments WHERE repo=? AND scope=?',(repo,scope))
                old=rows[0] if rows else {}
                if old.get('role') or old.get('retry',0)>time.time():
                    continue
                if role=='reviewer' and self.reviewed(repo,scope,self.store.plan(repo,scope)):
                    continue
                selected,account=self.eligible(project,scope,role,old.get('pinned') or old.get('node'),
                                       recheck=role=='worker' and old.get('node') and old['reason']=='RECHECK')
                if selected!=name:
                    continue
                with self.store.transaction() as db:
                    if db.execute("SELECT 1 FROM pause_scopes WHERE repo IN ('*',?) AND paused=1",(repo,)).fetchone():
                        continue
                    generation=old.get('generation',0)+1
                    feedback=None
                    if role not in ('planner','archive'):
                        run=db.execute('SELECT * FROM exec_plan_runs WHERE repo=? AND plan_id=?',(repo,scope)).fetchone()
                        if role=='worker':
                            feedback=run['last_error']
                        value=run['input_fingerprint'] if role=='reviewer' else digest(packed([snapshot.revision,scope,role,run['candidate_sha']]))
                        generation=self.store.claim(repo,scope,reason,'WORKING' if role=='worker' else reason,value,transaction=db)
                        if generation is None:
                            continue
                    db.execute('INSERT INTO assignments(repo,scope,node,generation,role,base,reason,account,request,feedback) VALUES(?,?,?,?,?,?,?,?,?,?) '
                        'ON CONFLICT(repo,scope) DO UPDATE SET node=excluded.node,generation=excluded.generation,role=excluded.role,'
                        'base=excluded.base,reason=excluded.reason,account=excluded.account,request=excluded.request,feedback=excluded.feedback',
                        (repo,scope,name,generation,role,snapshot.revision,reason,account,request,feedback))
                    job=db.execute('SELECT * FROM assignments WHERE repo=? AND scope=?',(repo,scope)).fetchone()
                return self.task(job)

    def report(self,name,key,result):
        repo,scope,generation,request=key
        with self.store.transaction() as db:
            current=db.execute('SELECT * FROM assignments WHERE repo=? AND scope=? AND node=? AND generation=? '
                'AND request=? AND role IS NOT NULL',(repo,scope,name,generation,request)).fetchone()
            late_key='late:'+packed(key)
            if not current:
                late=db.execute("SELECT expected_input FROM external_jobs WHERE kind='late_usage' AND job_key=?",(late_key,)).fetchone()
                if not late or json.loads(late[0])[0]!=name:
                    return False
                role=json.loads(late[0])[1]
            elif current['result']:
                return False
            else:
                role=current['role']
            if not isinstance(result,dict):
                raise ValueError('결과 형식 오류')
            for call in result.get('calls',[]):
                fields='invocation_id,role,provider,model,instruction_hash,input_tokens,cache_read_tokens,cache_write_tokens,output_tokens,result,created_at'
                if not re.fullmatch('[a-f0-9]{32}',call['invocation_id']) or call['role']!=role:
                    raise StateError('호출 역할 불일치')
                db.execute(f'INSERT OR IGNORE INTO agent_calls(repo,scope,generation,{fields}) VALUES({",".join("?" for _ in range(14))})',
                           (repo,scope,generation,*(call[k] for k in fields.split(','))))
                if current and call['result']=='USAGE_LIMIT':
                    db.execute('INSERT OR REPLACE INTO account_limits VALUES(?,?)',(current['account'],time.time()+900))
            if not current:
                db.execute('DELETE FROM external_jobs WHERE job_key=?',(late_key,))
                return False
            if result.get('uncertain'):
                db.execute("UPDATE nodes SET mode='PAUSED',error='프로세스 종료 확인 필요' WHERE name=?",(name,))
            else:
                db.execute('UPDATE assignments SET result=? WHERE repo=? AND scope=?',(packed(result),repo,scope))
        return True

    def finish_plan(self,job,outcome,snapshot):
        repo,scope=job['repo'],job['scope']
        source=snapshot.requirements[scope]['document']
        github,repository=self.c.github[repo],self.c.repositories[repo]
        if not isinstance(outcome,dict):
            raise StateError('Planner 결과 대기')
        kind=outcome['result']
        if kind!='WAITING':
            decision(packed(outcome),'planner')
        evidence=outcome['evidence']
        revision=source.oid
        message=None
        opened=self.store.rows("SELECT * FROM managed_prs WHERE repo=? AND kind='planning' AND state='OPEN' "
                               "AND primary_requirement_id=?",(repo,scope))
        if kind=='PLANNED':
            branch=outcome['branch']
            expected=opened[0]['branch'] if opened else 'loop-manager/plans/'+scope.lower()+'-'+source.oid[:10]
            if not opened:
                last=self.store.rows("SELECT MAX(pr_number) AS number FROM managed_prs WHERE repo=? AND kind='planning' "
                                     "AND primary_requirement_id=?",(repo,scope))[0]['number']
                if last:
                    expected+=f'-after-{last}'
            if branch!=expected or not outcome['head'] or repository.remote_head(branch)!=outcome['head']:
                raise StateError('계획 브랜치 확인 실패')
            candidate=repository.snapshot(outcome['head'])
            ids=outcome['plan_ids']
            if not ids or candidate.errors or len(ids)!=len(set(ids)):
                raise StateError('계획 문서 확인 실패')
            plans=[candidate.plans[key] for key in ids]
            if any(source.path not in p['sources'] and not (opened and p['id'] in json.loads(opened[0]['plan_ids'])) for p in plans):
                raise StateError('계획 소속 확인 실패')
            changes=repository.git('diff','--name-only','--no-renames','-z',f"{snapshot.revision}...{outcome['head']}")
            if set(changes.rstrip('\0').split('\0'))!={p['document'].path for p in plans}:
                raise StateError('계획 PR 변경 범위 불일치')
            draft=any(p['draft'] for p in plans)
            body=metadata('planning',scope,ids,source.oid,source_links=outcome['source_links'])+'\n\n'+evidence
            for p in plans:
                body+=f"\n- {p['id']}: {p['title']}"
                if p['draft']:
                    body+='\n'+p['document'].text.split('## Draft Decision',1)[-1]
            pull=github.ensure_pull(branch,repository.base,f"{scope} 계획: {snapshot.requirements[scope]['title']}",
                                    body+'\n\n'+usage_body(self.store,repo,scope),draft=draft)
            if pull['head']['sha']!=outcome['head'] or bool(pull['draft'])!=draft:
                raise StateError('계획 PR 확인 실패')
            record_pull(self.store,repo,pull,dict(kind='planning',primary_requirement_id=scope,plan_ids=ids),input_revision=source.oid)
            message=(f"pr:{repo}:{pull['number']}:created",f"계획 PR: {pull['html_url']}\n"+(body if draft else '계획을 검토하고 Merge하세요.'))
            kind=None
        elif kind=='SATISFIED':
            requirement=self.store.rows('SELECT * FROM requirement_states WHERE repo=? AND requirement_id=?',(repo,scope))[0]
            if any(p['status'] not in TERMINAL for p in related_plans(requirement,self.store.rows('SELECT * FROM exec_plans WHERE repo=?',(repo,)))):
                raise StateError('미완료 G가 남아 있습니다.')
            revision=packed([source.oid,snapshot.revision])
            if opened:
                github.close({'number':opened[0]['pr_number']},outcome['head'],snapshot.revision)
        elif kind=='WAITING':
            evidence=packed(dict(summary=evidence,reuses=outcome['reuses']))
        elif kind=='UNRESOLVED':
            message=(f'unresolved:{repo}:{scope}:{source.oid}',f'{scope} 사용자 판단 필요: {evidence}')
            if opened:
                github.set_draft(github.pull(opened[0]['pr_number']),True)
        else:
            raise ValueError('계획 판단 오류')
        with self.store.transaction() as db:
            db.execute('UPDATE requirement_states SET last_planned_source_oid=?,last_planned_base_sha=?,judgment=?,'
                       'judgment_revision=?,evidence=? WHERE repo=? AND requirement_id=? AND source_oid=?',
                       (source.oid,snapshot.revision,kind,revision,evidence,repo,scope,source.oid))
            for key in set(outcome.get('affected_requirements',[]))-{scope}:
                db.execute("UPDATE requirement_states SET judgment='REPLAN' WHERE repo=? AND requirement_id=? AND judgment IS NOT 'USER_DECISION'",(repo,key))
            if message:
                self.store.notify(db,message[0],repo,scope,message[1])

    def finish(self,job,snapshot):
        repo,scope,role=job['repo'],job['scope'],job['role']
        result=json.loads(job['result'])
        if role=='archive':
            archived=snapshot.archived_plans if scope.startswith('G-') else snapshot.archived_requirements
            if scope not in archived:
                raise StateError(result.get('error','보관 결과 확인 대기'))
            return
        if role!='planner':
            plan=self.store.plan(repo,scope)
            if plan['generation']!=job['generation'] or STAGES.get(plan['status'])!=role:
                return
            if role in ('verify','reviewer') and result.get('runtime')!=self.runtime:
                # Usage is already recorded. Revalidate pending evidence under the new runtime.
                self.store.apply(repo,scope,job['generation'],plan['input_fingerprint'],plan['status'],'VERIFYING')
                return
        if result.get('error'):
            raise StateError(result['error'])
        if job['base']!=snapshot.revision and not self.c.repositories[repo].archive_only(job['base'],snapshot.revision):
            raise StateError('base 변경 후 재관측')
        if role=='planner':
            if (scope,job['reason']) in planning_targets(self.store,repo,snapshot):
                self.finish_plan(job,result['proposal'],snapshot)
            return
        if result.get('correction'):
            if self.store.apply(repo,scope,job['generation'],plan['input_fingerprint'],plan['status'],'WORKING'):
                self.c.retry(repo,scope,result['correction'])
            return
        head=result['head']
        if head and self.c.repositories[repo].remote_head(plan['branch'])!=head:
            raise StateError('원격 후보 재확인 필요')
        if role=='worker':
            outcome,evidence,sha=result['worker']
            if outcome in ('CANDIDATE','CHECKPOINT') and (not head or head!=sha):
                raise StateError('Worker 후보 불일치')
            value=outcome,evidence,sha
        elif result.get('blocked') and head:
            self.c.block(plan,result['blocked'])
            return
        else:
            if not head or not isinstance(result['fingerprint'],str) or not result['fingerprint']:
                raise StateError('검증 후보 누락')
            if role=='reviewer' and (result['fingerprint']!=plan['input_fingerprint'] or head!=plan['candidate_sha']):
                with self.store.transaction() as db:
                    db.execute("UPDATE exec_plans SET status='VERIFYING' WHERE repo=? AND plan_id=?",(repo,scope))
                return
            if role=='verify':
                passed,evidence=result['verify']
                if type(passed) is not bool or not isinstance(evidence,str) or not evidence.strip():
                    raise ValueError('Verify 결과 형식 오류')
                plan['input_fingerprint']=result['fingerprint']
                with self.store.transaction() as db:
                    db.execute('UPDATE exec_plan_runs SET input_fingerprint=?,candidate_sha=?,published=1 WHERE repo=? AND plan_id=? '
                               'AND generation=?',(result['fingerprint'],head,repo,scope,plan['generation']))
                value=passed,evidence
            else:
                review=result['reviewer']
                if review['kind']=='SUCCESS':
                    value=AgentSuccess(decision(packed(review['decision']),'reviewer'),review['message'])
                else:
                    value=AgentFailure(review['kind'],review['message'])
        self.c.apply_result(plan,role,value)
        if role=='worker' and outcome in ('CANDIDATE','CHECKPOINT','RECHECK'):
            with self.store.transaction() as db:
                db.execute('UPDATE assignments SET reason=? WHERE repo=? AND scope=? AND generation=?',
                           (outcome,repo,scope,job['generation']))

    def cycle(self):
        self.ready.clear()
        self.c.active={(r['repo'],r['scope']):r for r in self.store.rows('SELECT * FROM assignments WHERE role IS NOT NULL')}
        for project in self.store.rows('SELECT * FROM projects'):
            repo=project['repo']
            try:
                if not project['enabled']:
                    with self.store.transaction() as db:
                        db.execute("UPDATE assignments SET role=NULL,result=NULL,node=NULL WHERE repo=? AND result IS NOT NULL",(repo,))
                    if not any(r==repo for r,_ in self.c.active) and project['request_kind']=='remove':
                        with self.store.transaction() as db:
                            db.execute('DELETE FROM assignments WHERE repo=?',(repo,))
                        self.store.finish_project_request(repo,project['request_id'],'등록 해제 완료')
                    continue
                previous=self.c.repositories.get(repo)
                if previous and previous.project['revision']!=project['revision']:
                    self.c.repositories.pop(repo)
                snapshot=self.c.observe(project)
                self.c.repositories[repo].check_owner()
                for job in self.store.rows('SELECT * FROM assignments WHERE repo=? AND result IS NOT NULL',(repo,)):
                    scope=job['scope']
                    delay=0
                    try:
                        self.finish(job,snapshot)
                    except (ValueError,RuntimeError,OSError,KeyError,TypeError,IndexError) as exc:
                        self.c.retry(repo,scope,exc)
                        delay=time.time()+30
                    with self.store.transaction() as db:
                        db.execute('UPDATE assignments SET role=NULL,result=NULL,retry=? WHERE repo=? AND scope=?',(delay,repo,scope))
                    self.c.active.pop((repo,scope),None)
                self.c.requests(repo)
                self.maintain(repo,snapshot)
                self.archives[repo]=[]
                errors=complete(self.store,self.c.repositories[repo],self.c.github[repo],snapshot,archives=self.archives[repo])
                if errors:
                    self.c.retry(repo,'project','\n'.join(errors))
                self.ready.add(repo)
            except (OSError,ValueError,RuntimeError) as exc:
                self.c.retry(repo,'project',exc)
        self.c.stalled()
        deliver(self.store,self.settings)

    def maintain(self,repo,snapshot):
        repository=self.c.repositories[repo]
        for pull in self.store.rows("SELECT * FROM managed_prs WHERE repo=? AND kind='implementation' AND state='OPEN'",(repo,)):
            for scope in json.loads(pull['plan_ids']):
                if (repo,scope) in self.c.active or scope not in snapshot.plans:
                    continue
                plan=self.store.plan(repo,scope)
                if plan['status']=='PR_OPEN':
                    if pull['mergeability']=='CONFLICT':
                        status='WORKING'
                    else:
                        rows=self.store.rows('SELECT base FROM assignments WHERE repo=? AND scope=?',(repo,scope))
                        base=rows[0]['base'] if rows else None
                        if not base or base==snapshot.revision or repository.archive_only(base,snapshot.revision):
                            continue
                        status='VERIFYING'
                    with self.store.transaction() as db:
                        db.execute("UPDATE exec_plans SET status=? WHERE repo=? AND plan_id=? AND status='PR_OPEN'",(status,repo,scope))
                if not pull['draft'] and plan['status'] not in TERMINAL:
                    github=self.c.github[repo]
                    github.set_draft(github.pull(pull['pr_number']),True)
        for row in self.store.rows("SELECT a.*,n.mode FROM assignments a JOIN nodes n ON a.node=n.name "
                                   "WHERE a.repo=? AND a.role IS NULL",(repo,)):
            scope=row['scope']
            if scope.startswith('R-'):
                with self.store.transaction() as db:
                    db.execute('UPDATE assignments SET node=NULL WHERE repo=? AND scope=?',(repo,scope))
                continue
            plan=self.store.plan(repo,scope)
            if row['mode']=='DRAINING' or plan['status'] in TERMINAL:
                # A previous checkpoint cannot prove the latest Worker finished pushing.
                if plan['status'] not in TERMINAL and (row['reason'] in ('READY','WORKING','RECHECK')
                        or row['retry']>time.time() or not plan['candidate_sha']
                        or repository.remote_head(plan['branch'])!=plan['candidate_sha']):
                    continue
                with self.store.transaction() as db:
                    self.release(db,repo,scope)
                continue
            if plan['status']=='REVIEWING' and not self.store.paused(repo):
                if repository.remote_head(plan['branch'])!=plan['candidate_sha']:
                    with self.store.transaction() as db:
                        db.execute("UPDATE exec_plans SET status='VERIFYING' WHERE repo=? AND plan_id=?",(repo,scope))
                    continue
                if (plan['retry_after'] or 0)<=time.time() and self.reviewed(repo,scope,plan):
                    if row['base']!=snapshot.revision and not repository.archive_only(row['base'],snapshot.revision):
                        with self.store.transaction() as db:
                            db.execute("UPDATE exec_plans SET status='VERIFYING' WHERE repo=? AND plan_id=?",(repo,scope))
                    else:
                        try:
                            self.c.publish(repo,plan,plan['input_fingerprint'])
                        except (RuntimeError,OSError,ValueError) as exc:
                            self.c.retry(repo,scope,exc)
