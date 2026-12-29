"""단계별 자원 배정과 generation에 결합된 결과 적용."""
from concurrent.futures import ThreadPoolExecutor,wait,FIRST_COMPLETED
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import time

from loop_manager_internal.agents.executors import PROFILES
from loop_manager_internal.agents.runner import Agent,Recheck,instructions
from loop_manager_internal.agents.context import documents
from loop_manager_internal.catalog.observer import synchronize,planning_targets,parse_plan,Document
from loop_manager_internal.execution.processes import still_running,VerifyTerminationUncertain
from loop_manager_internal.execution.validation import verify_command,verify,fingerprint
from loop_manager_internal.execution.validation_feedback import bounded_diagnostic
from loop_manager_internal.git.repository import DESIGN_PATHS,Repository,GitHub,GitError,MergeConflict
from loop_manager_internal.notifications.outbox import deliver
from loop_manager_internal.planning.proposals import proposal,observe_pulls,record_pull,metadata,usage_body,classification
from loop_manager_internal.storage.state import packed,TERMINAL,StateError
from loop_manager_internal.application.completion import complete,running
from loop_manager_internal.config.settings import Settings
from loop_manager_internal.runtime.process_lock import process_lock
from loop_manager_internal.planning import feedback


def overlap_message(plan):
    return f'{plan["plan_id"]} {plan["title"]}의 후보와 base에 차이가 없습니다. 개인 구현과 겹치는지 확인 후 base의 작업을 수정하거나 철회하세요.'


class Coordinator:
    def __init__(self,store,state_dir,runtime_root,settings,*,repository_factory=Repository,github_factory=GitHub,agent=None,
                 runtime_boundary=None):
        self.store,self.state_dir,self.root,self.settings = store,Path(state_dir),Path(runtime_root),settings
        self.repository_factory,self.github_factory = repository_factory,github_factory
        self.agent = agent or Agent(store,state_dir,runtime_root,settings)
        self.repositories,self.github,self.catalogs = {},{},{}
        self.active,self.completed_verifies,self.completed_reviews = {},set(),set()
        self.planned_inputs = set()
        self.distributed = False
        self.runtime_boundary = runtime_boundary
        self.handoff_target = None
        self.configuration_hash=None
        self.mode=getattr(settings,'mode','all')

    def settings_boundary(self):
        if isinstance(self.settings,Settings):
            content=self.settings.path.read_bytes()
            current=hashlib.sha256(content).hexdigest()
            if current!=self.configuration_hash:
                self.settings=Settings(self.settings.path)
                if self.settings.mode!=self.mode:
                    raise StateError('역할 설정이 바뀌었습니다. 실행을 종료한 뒤 인수하세요.')
                if isinstance(self.agent,Agent):
                    self.agent=Agent(self.store,self.state_dir,self.root,self.settings)
            self.configuration_hash=current

    def boundary(self):
        if self.runtime_boundary and self.handoff_target is None:
            self.handoff_target = self.runtime_boundary()
        return self.handoff_target is None

    def observe(self,project):
        repository=self.repositories.setdefault(project['repo'],self.repository_factory(project,self.state_dir,self.store))
        try:
            with repository.observation():
                return self._observe(project)
        except (OSError,RuntimeError,ValueError):
            self.catalogs.pop(project['repo'],None)
            raise

    def _observe(self,project):
        repo = project['repo']
        repository = self.repositories.setdefault(repo,self.repository_factory(project,self.state_dir,self.store))
        github = self.github.setdefault(repo,self.github_factory(repo))
        revision = repository.refresh()
        repository.register_roles(self.mode)
        github.check_owner=repository.check_owner
        snapshot = repository.snapshot(revision)
        previous={row['plan_id']:row for row in self.store.rows('SELECT p.plan_id,p.source_oid,p.status,r.specification_fingerprint '
                  'FROM exec_plans p JOIN exec_plan_runs r USING(repo,plan_id) WHERE repo=?',(repo,))}
        changed,_=synchronize(self.store,repo,snapshot,split=self.mode!='all')
        prior_heads={row['pr_number']:row['head_sha'] for row in self.store.rows(
            "SELECT pr_number,head_sha FROM managed_prs WHERE repo=? AND state='OPEN'",(repo,))}
        pulls=observe_pulls(self.store,repository,github)
        for pull in pulls:
            info=classification(pull)
            if not info or pull['state']!='open' or pull.get('merged_at'):
                continue
            if info['kind']=='planning':
                primary=info['primary_requirement_id']
                if self.mode!='executor' and primary in snapshot.requirements:
                    feedback.receive(self.store,github,pull,primary)
                    if not pull['draft'] and self.store.rows(
                            "SELECT 1 FROM requirement_states WHERE repo=? AND requirement_id=? "
                            "AND judgment IN ('UNRESOLVED','USER_DECISION') AND judgment_revision=source_oid",(repo,primary)):
                        github.set_draft(pull,True)
                continue
            if self.mode=='planner':
                continue
            for identity in info['plan_ids']:
                if (identity not in snapshot.plans or snapshot.plans[identity]['document'].path in snapshot.errors
                        or (repo,identity) in self.active or self.live_process(repo,identity)):
                    continue
                plan=self.store.plan(repo,identity)
                if (plan['status'] not in TERMINAL and plan['status']!='BLOCKED'
                        and not plan['manual_mode']):
                    if feedback.receive(self.store,github,pull,identity):
                        plan=self.store.plan(repo,identity)
                if plan['status']=='BLOCKED' and not pull['draft']:
                    github.set_draft(pull,True)
                if plan['status'] in TERMINAL or plan['status']=='BLOCKED' or plan['manual_mode'] in ('PREPARING','MANUAL_WORKING'):
                    continue
                current_sources=set(json.loads(plan['sources']))
                changed_sources={snapshot.requirements[key]['document'].path for key in changed if key in snapshot.requirements}
                rework=identity in previous and (previous[identity]['specification_fingerprint']!=plan['specification_fingerprint']
                                                 or bool(current_sources & changed_sources))
                if (plan['status']=='PR_OPEN' and plan['candidate_sha']==pull['head']['sha']
                        and plan['worktree'] and Path(plan['worktree']).is_dir()
                        and repository.needs_base(plan['worktree'],revision) is True):
                    if not pull['draft']:
                        github.set_draft(pull,True)
                    with self.store.transaction() as db:
                        db.execute("UPDATE exec_plans SET status='VERIFYING' WHERE repo=? AND plan_id=?",(repo,identity))
                elif (not rework and plan['candidate_sha']!=pull['head']['sha']
                      and (plan['status']=='PR_OPEN' or not plan['worktree'] or
                           prior_heads.get(pull['number'])!=pull['head']['sha'])):
                    if not pull['draft']:
                        github.set_draft(pull,True)
                    path=None if self.distributed else repository.prepare(plan['branch'],published=True)
                    with self.store.transaction() as db:
                        db.execute("UPDATE exec_plans SET status='VERIFYING' WHERE repo=? AND plan_id=?",(repo,identity))
                        db.execute('UPDATE exec_plan_runs SET generation=generation+1,input_fingerprint=NULL,worktree=?,candidate_sha=?,retry_after=NULL '
                                   'WHERE repo=? AND plan_id=?',(str(path) if path else None,pull['head']['sha'],repo,identity))
        self.catalogs[repo] = snapshot
        if project['request_kind']=='register':
            self.store.finish_project_request(repo,project['request_id'],f'{repo} 등록 확인 완료')
        if snapshot.errors:
            self.retry(repo,'project','문서 오류: '+packed(snapshot.errors))
        elif (project.get('last_error') or '').startswith('문서 오류:'):
            with self.store.transaction() as db:
                db.execute('UPDATE projects SET last_error=NULL WHERE repo=? AND last_error=?',(repo,project['last_error']))
        return snapshot

    def retry(self,repo,identity,error):
        message = bounded_diagnostic(str(error))
        with self.store.transaction() as db:
            if identity.startswith('G-'):
                db.execute('UPDATE exec_plan_runs SET retry_after=?,last_error=? WHERE repo=? AND plan_id=?',
                           (time.time()+30,message,repo,identity))
            else:
                db.execute('UPDATE projects SET last_error=? WHERE repo=?',(message,repo))

    def block(self,plan,reason):
        repo,identity=plan['repo'],plan['plan_id']
        if not self.store.apply(repo,identity,plan['generation'],plan['input_fingerprint'],
                                plan['status'],'BLOCKED',reason=reason):
            return
        if plan['request_kind'] in ('manual_complete','unblock'):
            action='재개 불가' if plan['request_kind']=='unblock' else '수동 제출에 사용자 조치가 필요합니다'
            self.store.finish_request(repo,identity,plan['request_id'],f'{action}: {reason}')
        else:
            with self.store.transaction() as db:
                self.store.notify(db,f'blocked:{repo}:{identity}:{plan["generation"]}',repo,identity,
                                  f'{identity} 사용자 조치 필요: {reason}')
        for row in self.store.rows("SELECT * FROM managed_prs WHERE repo=? AND kind='implementation' AND state='OPEN' AND draft=0",(repo,)):
            if identity in json.loads(row['plan_ids']):
                github=self.github[repo]
                github.set_draft(github.pull(row['pr_number']),True)

    def live_process(self,repo,identity):
        return running(self.store,repo,identity)

    def stalled(self):
        for row in self.store.rows("SELECT p.repo,p.plan_id,r.progress_at FROM exec_plans p JOIN exec_plan_runs r USING(repo,plan_id) "
                                   "WHERE p.status='WORKING' AND r.manual_mode IS NULL AND r.progress_at<? "
                                   "AND (SELECT COUNT(*) FROM agent_calls a WHERE a.repo=p.repo AND a.scope=p.plan_id "
                                   "AND a.role='worker' AND a.created_at>=r.progress_at AND a.result IS NOT NULL "
                                   "AND a.result NOT IN ('USAGE_LIMIT','SESSION_LOST'))>=2",(time.time()-86400,)):
            with self.store.transaction() as db:
                self.store.notify(db,f'stalled:{row["repo"]}:{row["plan_id"]}:{row["progress_at"]}',row['repo'],row['plan_id'],
                                  f'{row["plan_id"]}: 여러 실제 Worker 시도 후 24시간 동안 후보 진전이 확인되지 않았습니다. logs를 확인하세요.')

    def external_resources(self):
        calls=[row for row in self.store.rows('SELECT repo,scope,role,process_pid,process_identity FROM agent_calls WHERE process_pid IS NOT NULL')
               if (row['repo'],row['scope']) not in self.active and still_running(row['process_pid'],row['process_identity'])]
        verifies=any((row['repo'],row['plan_id']) not in self.active and still_running(row['process_pid'],row['process_identity'])
                     for row in self.store.rows('SELECT repo,plan_id,process_pid,process_identity FROM exec_plan_runs WHERE process_pid IS NOT NULL'))
        return (len(calls),{row['repo'] for row in calls if row['role']=='worker'},verifies,
                {row['repo'] for row in calls if row['role']=='planner'})

    def preparing_manual(self,repo):
        for row in self.store.rows("SELECT plan_id FROM exec_plan_runs WHERE repo=? AND manual_mode='PREPARING'",(repo,)):
            key=hashlib.sha256((repo+'\0'+row['plan_id']).encode()).hexdigest()[:24]
            try:
                with process_lock(self.state_dir,name=f'manual-{key}.lock'):
                    pass
            except (OSError,RuntimeError):
                return True
        return False

    def may_notify(self,repo,scope):
        if scope=='project':
            return True
        if repo not in self.catalogs or (self.mode=='planner' and scope.startswith('G-')) or (
                self.mode=='executor' and scope.startswith('R-')):
            return False
        try:
            self.repositories[repo].check_owner()
            return True
        except (OSError,RuntimeError,ValueError):
            return False

    def requests(self,repo):
        for row in self.store.rows('SELECT p.status,p.block_reason,r.* FROM exec_plans p JOIN exec_plan_runs r '
                                   'USING(repo,plan_id) WHERE repo=? AND r.request_kind IS NOT NULL',(repo,)):
            identity = row['plan_id']
            if (repo,identity) in self.active or self.live_process(repo,identity):
                continue
            if self.store.paused(repo):
                continue
            kind = row['request_kind']
            if kind=='manual_start':
                # CLI가 반환하지 못한 준비 결과만 기존 Git에서 재관측한다.
                plan = self.store.plan(repo,identity)
                snapshot=self.catalogs[repo]
                valid=(identity in snapshot.plans and not plan['draft'] and plan['source_path'] not in snapshot.errors
                       and all(self.store.plan(repo,key)['status']=='MERGED' for key in json.loads(plan['depends_on'])))
                if not valid:
                    with self.store.transaction() as db:
                        if self.store.finish_request_in(db,repo,identity,row['request_id'],'수동 준비 거부: 최신 확정 G·문서·선행 Merge 조건을 확인하세요.'):
                            db.execute('UPDATE exec_plan_runs SET manual_mode=NULL WHERE repo=? AND plan_id=?',(repo,identity))
                    continue
                key=hashlib.sha256((repo+'\0'+identity).encode()).hexdigest()[:24]
                try:
                    with process_lock(self.state_dir,name=f'manual-{key}.lock'):
                        def reserved(path):
                            with self.store.transaction() as db:
                                updated=db.execute("UPDATE exec_plan_runs SET worktree=? WHERE repo=? AND plan_id=? AND request_id=? "
                                           "AND request_kind='manual_start' AND request_result IS NULL",
                                           (str(path),repo,identity,row['request_id']))
                                if not updated.rowcount:
                                    raise StateError('수동 준비 예약이 종료됐습니다.')
                        path=self.repositories[repo].prepare(plan['branch'],saved_path=row['worktree'],
                                                            published=bool(plan['published'] or plan['pr_url']),on_reserved=reserved)
                        self.store.finish_request(repo,identity,row['request_id'],'수동 준비 복구 완료',
                                                  manual_mode='MANUAL_WORKING',worktree=str(path))
                except (OSError,RuntimeError) as error:
                    self.retry(repo,identity,error)
                continue
            if kind=='unblock':
                snapshot = self.catalogs[repo]
                if identity not in snapshot.plans or snapshot.plans[identity]['draft']:
                    self.store.finish_request(repo,identity,row['request_id'],'재개 거부: 확정된 비 draft G가 필요합니다.')
                    continue
                if snapshot.plans[identity]['document'].path in snapshot.errors:
                    self.store.finish_request(repo,identity,row['request_id'],'재개 거부: 문서 유효성 오류를 수정하세요.')
                    continue
                completed=self.store.rows("SELECT 1 FROM agent_calls WHERE repo=? AND scope=? AND role='worker' "
                                          "AND generation=? AND result IN ('SUCCESS','CONFIGURATION') LIMIT 1",
                                          (repo,identity,row['generation']))
                if completed and row['request_generation'] is not None and row['generation']>row['request_generation']:
                    if row['status']=='BLOCKED':
                        self.store.finish_request(repo,identity,row['request_id'],'재개 불가: '+str(row['block_reason']))
                        continue
                    if row['status'] in ('VERIFYING','REVIEWING','PR_OPEN','MERGED'):
                        self.store.finish_request(repo,identity,row['request_id'],'차단 재평가 후 재개가 확인됐습니다.')
                        continue
                if row['status']!='BLOCKED':
                    continue
                with self.store.transaction() as db:
                    updated = db.execute("UPDATE exec_plans SET status='READY',block_reason=NULL WHERE repo=? AND plan_id=? "
                                         "AND status='BLOCKED'",(repo,identity)).rowcount
                    if updated:
                        db.execute('DELETE FROM validation_receipts WHERE repo=? AND plan_id=? AND success=0',(repo,identity))
                        db.execute('UPDATE exec_plan_runs SET retry_after=NULL,last_error=NULL WHERE repo=? AND plan_id=?',(repo,identity))
                if not updated:
                    self.store.finish_request(repo,identity,row['request_id'],'재개 거부: 현재 상태가 변경됐습니다.')
            elif kind=='manual_complete':
                if row['manual_mode']=='SUBMITTED':
                    continue
                repository = self.repositories[repo]
                plan = self.store.plan(repo,identity)
                remote = repository.remote_head(plan['branch'])
                if not remote:
                    self.retry(repo,identity,'수동 제출 원격 브랜치를 확인할 수 없습니다.')
                    continue
                path = None
                if not self.distributed:
                    path = repository.prepare(plan['branch'],saved_path=plan['worktree'],published=True)
                    repository.synchronize_head(path,plan['branch'])
                    if repository.head(path)!=remote or repository.dirty(path):
                        self.retry(repo,identity,'수동 공간에 제출 원격과 다른 미게시 작업이 있어 보존합니다.')
                        continue
                with self.store.transaction() as db:
                    db.execute("UPDATE exec_plans SET status='VERIFYING' WHERE repo=? AND plan_id=? AND status NOT IN ('MERGED','CANCELLED')",
                               (repo,identity))
                    db.execute("UPDATE exec_plan_runs SET manual_mode='SUBMITTED',published=1,generation=generation+1,worktree=?,candidate_sha=?,"
                               'input_fingerprint=NULL,retry_after=NULL WHERE repo=? AND plan_id=? AND request_id=?',
                               (str(path) if path else None,remote,repo,identity,row['request_id']))

    def candidate(self,repo,plan):
        repository=self.repositories[repo]
        if repository.needs_base(plan['worktree'],self.catalogs[repo].revision) is True:
            raise GitError('검증 중 base가 변경됐습니다. 최신 후보로 다시 검증합니다.')
        self.workspace_definition(repo,plan)
        if self.repositories[repo].dirty(plan['worktree']):
            with self.store.transaction() as db:
                db.execute("UPDATE exec_plans SET status='WORKING' WHERE repo=? AND plan_id=? AND status IN ('VERIFYING','REVIEWING')",
                           (repo,plan['plan_id']))
            raise GitError('후보에 미커밋 변경이 있습니다. 작업물을 보존하고 같은 G에서 교정합니다.')
        specification = verify_command(plan['worktree'],self.settings.verify_timeout)
        hashes = [instructions(self.root,role)[1] for role in ('worker','reviewer')]
        related=set(json.loads(plan['source_requirements']).values())
        requirements=[(key,item['document'].oid) for key,item in sorted(self.catalogs[repo].requirements.items()) if key in related]
        requirements.extend((path,item.oid) for path,item in sorted(self.catalogs[repo].specifications.items()))
        value = fingerprint(self.repositories[repo],plan,specification,packed(hashes),requirements)
        return specification,value

    def workspace_definition(self,repo,plan):
        path=Path(plan['worktree'])/plan['source_path']
        if not path.is_file() or path.is_symlink():
            raise GitError('현재 작업 브랜치의 선택 G 문서를 확인할 수 없습니다.')
        item=parse_plan(Document(plan['source_path'],'workspace',path.read_text(encoding='utf-8')))
        if item['id']!=plan['plan_id'] or item['draft']:
            raise GitError('작업 브랜치 G의 ID·draft가 바뀌었습니다. 사용자 문서를 보존합니다.')
        for dependency in item['depends_on']:
            if self.store.plan(repo,dependency)['status']!='MERGED':
                raise GitError(f'작업 브랜치 G의 선행 Merge가 필요합니다: {dependency}')
        return item

    def latest_inputs(self,repo):
        repository=self.repositories[repo]
        with repository.observation():
            snapshot=repository.snapshot(repository.refresh())
            synchronize(self.store,repo,snapshot,split=self.mode!='all')
        return snapshot

    def prepare_worker(self,repo,plan):
        repository,github = self.repositories[repo],self.github[repo]
        prs = self.store.rows("SELECT * FROM managed_prs WHERE repo=? AND kind='implementation' AND state='OPEN'",(repo,))
        current_pr = next((row for row in prs if plan['plan_id'] in json.loads(row['plan_ids'])),None)
        if github is not None and current_pr and not current_pr['draft']:
            github.set_draft(github.pull(current_pr['pr_number']),True)
        def reserved(path):
            with self.store.transaction() as db:
                db.execute('UPDATE exec_plan_runs SET worktree=? WHERE repo=? AND plan_id=?',(str(path),repo,plan['plan_id']))
        path = repository.prepare(plan['branch'],saved_path=plan['worktree'],published=bool(plan['published'] or plan['pr_url']),on_reserved=reserved)
        unmerged=bool(repository.git('diff','--name-only','--diff-filter=U',cwd=path))
        if repository.remote_head(plan['branch']) and not unmerged:
            try:
                repository.synchronize_head(path,plan['branch'])
            except MergeConflict:
                unmerged=True
        with self.store.transaction() as db:
            db.execute('UPDATE exec_plan_runs SET worktree=? WHERE repo=? AND plan_id=?',(str(path),repo,plan['plan_id']))
        if not unmerged and ((current_pr and current_pr['mergeability']=='CONFLICT')
                             or repository.needs_base(path,self.catalogs[repo].revision) is True):
            if repository.dirty(path):
                repository.commit(path,plan['branch'],f'{plan["plan_id"]} 충돌 복구 전 작업 보존')
            try:
                repository.merge(path,plan['branch'],self.catalogs[repo].revision)
            except MergeConflict:
                pass
        self.workspace_definition(repo,{**plan,'worktree':str(path)})
        return path

    def worker(self,repo,plan,generation,input_fingerprint,agent=None):
        repository = self.repositories[repo]
        snapshot=self.latest_inputs(repo)
        current=self.store.plan(repo,plan['plan_id'])
        if current['generation']!=generation or current['status']!='WORKING':
            return ('STALE',None,None)
        effective=self.workspace_definition(repo,plan)
        base_plan=snapshot.plans[plan['plan_id']]
        key=f'recheck:{repo}:{plan["plan_id"]}'
        jobs=self.store.rows('SELECT state,expected_input,remote_result FROM external_jobs WHERE job_key=?',(key,))
        job=jobs[0] if jobs else None
        binding=packed([current['specification_fingerprint'],plan['worktree']])
        # 재점검 도입 전에 이미 Verify에 진입한 G의 교정은 제외한다.
        needs_recheck=not (current['manual_mode'] or current['pr_url'] or (job and job['state']=='OBSERVED')
                           or self.store.rows('SELECT 1 FROM validation_receipts WHERE repo=? AND plan_id=? LIMIT 1',
                                              (repo,plan['plan_id'])))
        recheck=None
        if needs_recheck and job and job['expected_input']==binding:
            recheck=Recheck(**json.loads(job['remote_result']))
        prompt = f'선택 G: {plan["plan_id"]}\n현재 base: {snapshot.revision}\n'
        if recheck:
            prompt+=('최초 구현 후보를 재점검하세요. 실제 변경과 호출부를 기준으로 AC 누락, 오류·경계 조건과 회귀를 확인하세요. '
                     '이번 구현에서 생긴 과설계·과구현(불필요한 추상화·분기·중복·범위 밖 기능)을 정리하세요. '
                     '사용자 변경과 필요한 동작·검증을 보존하고 구체적인 근거가 없으면 수정하지 마세요. '
                     '교정한 범위의 관련 테스트를 실행하고 최초 결과를 포함한 최종 근거와 테스트 결과를 보고하세요.')
        else:
            prompt+=('최신 base와 현재 브랜치의 사용자 변경을 보존하며 선택 G의 남은 구현과 관련 테스트를 완료하세요. '
                     'base에서 이미 모두 충족되면 USER_DECISION으로 겹친 범위와 G 수정·철회 방법을 보고하세요.')
        prompt+='\nWorker 지침의 JSON 형식으로 반환하세요.'
        if plan.get('last_error'):
            prompt+=f'\n이전 교정 근거:\n{plan["last_error"]}'
        latest=None
        def check_input():
            nonlocal latest
            latest=self.latest_inputs(repo)
            return (plan['plan_id'] in latest.plans and plan['source_path'] not in latest.errors
                    and not any(source in latest.errors for source in json.loads(plan['sources'])))
        with repository.track_generated(plan):
            result = feedback.call(self.store,self.github[repo],agent or self.agent,repository.project,plan['plan_id'],'worker',plan['worktree'],prompt,
                                     fingerprint=input_fingerprint,require_session=needs_recheck,check_input=check_input,
                                     documents=documents(snapshot,base_plan,worktree=plan['worktree']),recheck=recheck,
                                     generation=generation,complexity=effective['complexity'],risk=effective['risk'])
        if latest is None and not check_input():
            return ('STALE',None,None)
        current = self.store.plan(repo,plan['plan_id'])
        if (current['generation']!=generation or current['input_fingerprint']!=input_fingerprint
                or current['status']!='WORKING'):
            return ('STALE',None,None)
        if result.kind!='SUCCESS':
            if recheck and result.kind=='SESSION_LOST':
                with self.store.transaction() as db:
                    db.execute('DELETE FROM external_jobs WHERE job_key=? AND remote_result=?',(key,job['remote_result']))
            return (result.kind,result.message,None)
        outcome = result.decision
        if outcome['result'] in ('USER_DECISION','UNRESOLVABLE_CONFLICT'):
            if outcome['result']=='UNRESOLVABLE_CONFLICT' and not repository.git(
                    'diff','--name-only','--diff-filter=U',cwd=plan['worktree']):
                return ('TRANSIENT','확인된 Merge 충돌 근거가 없어 재관측합니다.',None)
            return ('BLOCKED',outcome['evidence'],None)
        if not isinstance(outcome.get('tests'),str) or not outcome['tests'].strip():
            return ('INVALID_OUTPUT','실제 관련 테스트 결과 또는 미실행 사유가 필요합니다.',None)
        protected=('docs/requirements','docs/plans',*DESIGN_PATHS)
        if repository.git('status','--porcelain','--untracked-files=all','--',*protected,cwd=plan['worktree']):
            return ('BLOCKED','작업 공간에서 확정 명세 변경을 발견했습니다. 게시하지 않고 사용자 확인을 기다립니다.',None)
        if needs_recheck and not recheck and outcome['result']=='CANDIDATE':
            if not result.worker_call:
                return ('INVALID_OUTPUT','최초 구현 후보의 재점검에 필요한 세션 정보가 없습니다.',None)
            with self.store.transaction() as db:
                saved=db.execute("INSERT OR REPLACE INTO external_jobs(job_key,repo,kind,target,expected_input,remote_result) "
                                 "SELECT ?,repo,'recheck',plan_id,?,? FROM exec_plan_runs "
                                 "WHERE repo=? AND plan_id=? AND generation=? AND input_fingerprint=?",
                                 (key,binding,packed(asdict(result.worker_call)),repo,plan['plan_id'],generation,input_fingerprint))
            return ('RECHECK' if saved.rowcount else 'STALE',None,None)
        sha = repository.commit(plan['worktree'],plan['branch'],f'{plan["plan_id"]}: {plan["title"]}')
        evidence = outcome['evidence']+'\n'+outcome['tests']
        if outcome['result']=='CHECKPOINT' and sha==current['candidate_sha'] and current['published']:
            return ('NO_PROGRESS',evidence,None)
        with self.store.transaction() as db:
            saved = db.execute('UPDATE exec_plan_runs SET candidate_sha=?,worker_result=? WHERE repo=? AND plan_id=? '
                               'AND generation=? AND input_fingerprint=?',
                               (sha,packed({'result':outcome['result'],'evidence':evidence,'generation':generation}),
                                repo,plan['plan_id'],generation,input_fingerprint)).rowcount
            if not saved:
                return ('STALE',None,None)
            if recheck and outcome['result']=='CANDIDATE':
                db.execute("UPDATE external_jobs SET state='OBSERVED',remote_result=NULL WHERE job_key=?",(key,))
        if not self.publish_checkpoint(repository,plan,latest.revision):
            return ('BLOCKED',overlap_message(plan),None)
        return (outcome['result'],evidence,sha)

    @staticmethod
    def publish_checkpoint(repository,plan,revision):
        # base가 전진하면 이전 후보 Push를 생략하고 Verify 직전 최신 base를 통합한다.
        if repository.needs_base(plan['worktree'],revision) is True:
            return True
        if repository.empty_candidate(plan['worktree'],revision) is True:
            return False
        repository.publish(plan['worktree'],plan['branch'],published=bool(plan['published'] or plan['pr_url']))
        return True

    def resume_worker_publication(self,repo,plan):
        self.catalogs[repo]=self.latest_inputs(repo)
        if self.store.plan(repo,plan['plan_id'])['generation']!=plan['generation']:
            return False
        result = json.loads(plan['worker_result'])
        if result['generation']!=plan['generation']:
            return False
        repository=self.repositories[repo]
        if not plan['worktree'] or repository.head(plan['worktree'])!=plan['candidate_sha']:
            with self.store.transaction() as db:
                db.execute('UPDATE exec_plan_runs SET worker_result=NULL WHERE repo=? AND plan_id=?',(repo,plan['plan_id']))
            return False
        if not self.publish_checkpoint(repository,plan,self.catalogs[repo].revision):
            self.block(plan,overlap_message(plan))
            return True
        updated=self.store.apply(repo,plan['plan_id'],plan['generation'],plan['input_fingerprint'],'WORKING',
                                 'VERIFYING' if result['result']=='CANDIDATE' else 'WORKING',candidate_sha=plan['candidate_sha'])
        if updated:
            with self.store.transaction() as db:
                db.execute('UPDATE exec_plan_runs SET worker_result=NULL WHERE repo=? AND plan_id=? AND generation=?',
                           (repo,plan['plan_id'],plan['generation']))
        return updated

    def verify(self,repo,plan,generation,specification):
        def started(pid,identity):
            with self.store.transaction() as db:
                db.execute('UPDATE exec_plan_runs SET process_pid=?,process_identity=? WHERE repo=? AND plan_id=? AND generation=?',
                           (pid,identity,repo,plan['plan_id'],generation))
        def stopped():
            with self.store.transaction() as db:
                db.execute('UPDATE exec_plan_runs SET process_pid=NULL,process_identity=NULL WHERE repo=? AND plan_id=? AND generation=?',
                           (repo,plan['plan_id'],generation))
        with self.repositories[repo].track_generated(plan):
            return verify(specification,on_started=started,on_stopped=stopped)

    def reviewer(self,repo,plan,generation,input_fingerprint,agent=None):
        receipts = self.store.rows("SELECT evidence FROM validation_receipts WHERE repo=? AND plan_id=? AND stage='verify' AND success=1",
                                   (repo,plan['plan_id']))
        if not receipts:
            raise StateError('현재 후보의 Verify 성공 근거가 없습니다.')
        repository = self.repositories[repo]
        changed = repository.git('diff','--name-only',f'origin/{repository.base}...HEAD',cwd=plan['worktree'])
        snapshot=self.catalogs.get(repo)
        if snapshot is None:
            raise GitError('최신 관측이 실패해 Reviewer 실행을 보류합니다.')
        prompt = (f'{plan["plan_id"]} 현재 후보 {plan["candidate_sha"]}를 독립 검토하세요. '
                  '변경·명세·관련 테스트·아래 실제 Verify 근거를 확인하고 전체 Verify를 반복하지 마세요. '
                  '파일을 수정하지 않습니다. 최종 응답은 result(PASS/FAIL/USER_DECISION), evidence의 JSON입니다.\n'
                  f'Verify 근거:\n{receipts[0]["evidence"]}\n변경 파일:\n{changed}\n')
        def check_input():
            latest=self.latest_inputs(repo)
            if latest.revision!=snapshot.revision and not repository.archive_only(snapshot.revision,latest.revision):
                return False
            return self.candidate(repo,plan)[1]==input_fingerprint
        return feedback.call(self.store,self.github[repo],agent or self.agent,repository.project,plan['plan_id'],'reviewer',plan['worktree'],prompt,
                               fingerprint=input_fingerprint,check_input=check_input,
                               documents=documents(snapshot,snapshot.plans[plan['plan_id']],worktree=plan['worktree']),
                               review=(repository,snapshot.revision,plan['candidate_sha']),
                               generation=generation)

    def publish(self,repo,plan,input_fingerprint):
        repository,github = self.repositories[repo],self.github[repo]
        expected_base=self.catalogs[repo].revision if self.distributed else None
        self.catalogs[repo]=self.latest_inputs(repo)
        if self.distributed and self.catalogs[repo].revision!=expected_base:
            raise GitError('게시 중 base가 변경됐습니다.')
        current_plan=self.store.plan(repo,plan['plan_id'])
        if current_plan['generation']!=plan['generation'] or current_plan['status']!='REVIEWING':
            raise GitError('게시 전 최신 확정 G가 바뀌었습니다.')
        if self.store.paused(repo):
            return False
        if self.distributed:
            current = current_plan['input_fingerprint'] if repository.remote_head(plan['branch'])==plan['candidate_sha'] else None
        else:
            _,current = self.candidate(repo,plan)
        if current!=input_fingerprint:
            raise GitError('게시 전 후보·검증 입력이 바뀌었습니다.')
        if not self.distributed:
            repository.publish(plan['worktree'],plan['branch'],published=bool(plan['published'] or plan['pr_url']))
        primary = plan['primary_requirement_id']
        receipts=self.store.rows('SELECT stage,evidence FROM validation_receipts WHERE repo=? AND plan_id=? AND success=1 AND input_fingerprint=?',
                                 (repo,plan['plan_id'],input_fingerprint))
        if {row['stage'] for row in receipts}!={'verify','review'}:
            raise StateError('동일 후보의 Verify·Review 통과 근거가 필요합니다.')
        body = metadata('implementation',primary,[plan['plan_id']],validated_head=plan['candidate_sha'])+f'\n\n{plan["title"]}\n\n'
        for receipt in receipts:
            body += f'{receipt["stage"]}: {receipt["evidence"]}\n\n'
        planning = self.store.rows("SELECT url FROM managed_prs WHERE repo=? AND kind='planning' AND primary_requirement_id=? "
                                   'ORDER BY pr_number DESC LIMIT 1',(repo,primary))
        if planning:
            body += f'공유 Planner 계획 PR: {planning[0]["url"]}\n\n'
        body += usage_body(self.store,repo,plan['plan_id'])
        key = f'pr:{repo}:{plan["plan_id"]}:{plan["candidate_sha"]}'
        with self.store.transaction() as db:
            db.execute('INSERT INTO external_jobs(job_key,repo,kind,target,expected_input) VALUES(?,?,?,?,?) ON CONFLICT DO NOTHING',
                       (key,repo,'implementation_pr',plan['plan_id'],plan['candidate_sha']))
        pull = github.ensure_pull(plan['branch'],repository.base,f'{plan["plan_id"]}: {plan["title"]}',body,draft=True)
        pull = github.pull(pull['number'])
        if pull['head']['sha']!=plan['candidate_sha']:
            raise GitError('구현 PR의 실제 후보가 달라졌습니다.')
        info = {'kind':'implementation','primary_requirement_id':primary,'plan_ids':[plan['plan_id']]}
        if pull.get('mergeable') is False:
            record_pull(self.store,repo,pull,info)
            with self.store.transaction() as db:
                db.execute("UPDATE exec_plans SET status='WORKING' WHERE repo=? AND plan_id=? AND status='REVIEWING'",(repo,plan['plan_id']))
            raise MergeConflict('구현 PR의 Merge 충돌을 복구해야 합니다.')
        if pull.get('mergeable') is None:
            raise GitError('구현 PR 충돌 여부를 아직 확인할 수 없습니다.')
        expected_base=self.catalogs[repo].revision if self.distributed else None
        self.catalogs[repo]=self.latest_inputs(repo)
        if self.distributed and self.catalogs[repo].revision!=expected_base:
            raise GitError('게시 중 base가 변경됐습니다.')
        current_plan=self.store.plan(repo,plan['plan_id'])
        if (current_plan['generation']!=plan['generation'] or current_plan['status']!='REVIEWING'
                or (current_plan['input_fingerprint']!=input_fingerprint or repository.remote_head(plan['branch'])!=plan['candidate_sha']
                    if self.distributed else self.candidate(repo,current_plan)[1]!=input_fingerprint)):
            raise GitError('Ready 전환 전 현재 후보·확정 명세가 바뀌었습니다.')
        if pull['draft']:
            github.set_draft(pull,False)
            pull = github.pull(pull['number'])
            if pull['head']['sha']!=plan['candidate_sha']:
                github.set_draft(pull,True)
                raise GitError('Ready 전환 중 원격 후보가 바뀌어 다시 Draft로 보존합니다.')
        record_pull(self.store,repo,pull,info)
        with self.store.transaction() as db:
            updated = db.execute("UPDATE exec_plans SET status='PR_OPEN',pr_url=? WHERE repo=? AND plan_id=? AND status='REVIEWING' "
                                 'AND EXISTS(SELECT 1 FROM exec_plan_runs WHERE repo=? AND plan_id=? AND generation=? AND input_fingerprint=?)',
                                 (pull['html_url'],repo,plan['plan_id'],repo,plan['plan_id'],plan['generation'],input_fingerprint)).rowcount
            if updated:
                message = f'구현 PR: {pull["html_url"]}\n검토하고 Merge하세요.'
                event = f'pr:{repo}:{pull["number"]}:created' if not plan['pr_url'] else f'pr:{repo}:{pull["number"]}:ready:{plan["candidate_sha"]}'
                if plan['request_kind']=='manual_complete':
                    self.store.finish_request_in(db,repo,plan['plan_id'],plan['request_id'],'수동 제출 완료. '+message)
                else:
                    self.store.notify(db,event,repo,plan['plan_id'],message)
                db.execute('DELETE FROM external_jobs WHERE job_key=?',(key,))
        return bool(updated)

    def finish(self,job,future):
        kind,repo,identity,generation,input_fingerprint = job
        if kind=='planner':
            future.result()
            return
        plan = self.store.plan(repo,identity)
        expected={'worker':'WORKING','verify':'VERIFYING','reviewer':'REVIEWING'}[kind]
        if plan['generation']!=generation or plan['input_fingerprint']!=input_fingerprint or plan['status']!=expected:
            return
        result = future.result()
        if kind in ('verify','reviewer') and not self.distributed and self.candidate(repo,plan)[1]!=input_fingerprint:
            self.retry(repo,identity,'호출 후 후보가 바뀌었습니다. 검증을 다시 실행합니다.')
            return
        self.apply_result(plan,kind,result)

    def apply_result(self,plan,kind,result):
        repo,identity=plan['repo'],plan['plan_id']
        generation,input_fingerprint=plan['generation'],plan['input_fingerprint']
        if kind=='worker':
            outcome,evidence,sha = result
            if outcome in ('STALE','RECHECK'):
                return
            if outcome in ('BLOCKED','CONFIGURATION'):
                self.block(plan,evidence)
            elif outcome in ('CANDIDATE','CHECKPOINT'):
                updated=self.store.apply(repo,identity,generation,input_fingerprint,'WORKING',
                                         'VERIFYING' if outcome=='CANDIDATE' else 'WORKING',candidate_sha=sha)
                if updated:
                    with self.store.transaction() as db:
                        db.execute('UPDATE exec_plan_runs SET worker_result=NULL,published=MAX(published,?) '
                                   'WHERE repo=? AND plan_id=? AND generation=?',(self.distributed,repo,identity,generation))
                if plan['request_kind']=='unblock':
                    self.store.finish_request(repo,identity,plan['request_id'],'차단 재평가 후 재개가 확인됐습니다.')
            else:
                reason=bounded_diagnostic(f'{outcome}: {evidence}')
                if outcome in ('NO_PROGRESS','INVALID_OUTPUT') and plan['last_error']==reason:
                    return self.block(plan,reason)
                self.retry(repo,identity,reason)
            return
        if kind=='verify':
            passed,evidence = result
            stage,completed='verify',self.completed_verifies
        else:
            if result.kind=='CONFIGURATION':
                return self.block(plan,result.message)
            if result.kind!='SUCCESS':
                reason=bounded_diagnostic(f'{result.kind}: {result.message}')
                if result.kind=='INVALID_OUTPUT' and plan['last_error']==reason:
                    return self.block(plan,reason)
                return self.retry(repo,identity,reason)
            evidence=result.decision['evidence']
            if result.decision['result']=='USER_DECISION':
                return self.block(plan,evidence)
            passed=result.decision['result']=='PASS'
            stage,completed='review',self.completed_reviews
        if not passed and self.store.rows(
                'SELECT 1 FROM validation_receipts WHERE repo=? AND plan_id=? AND stage=? '
                'AND input_fingerprint=? AND success=0 AND evidence=?',(repo,identity,stage,input_fingerprint,evidence)):
            return self.block(plan,f'동일 후보와 입력에서 {stage} 실패 반복: {evidence}')
        if self.store.apply(repo,identity,generation,input_fingerprint,plan['status'],'REVIEWING' if passed else 'WORKING',
                            stage=stage,success=passed,evidence=evidence):
            if not passed:
                self.retry(repo,identity,evidence)
            elif not self.distributed:
                completed.add((repo,identity,input_fingerprint))

    def run(self,selected=None):
        self.planned_inputs.clear()
        projects = self.store.rows('SELECT * FROM projects WHERE enabled=1 ORDER BY repo')
        if selected:
            projects = [project for project in projects if project['repo'] in selected]
        errors = []
        for project in projects:
            try:
                self.observe(project)
            except (OSError,RuntimeError,ValueError) as error:
                errors.append(str(error))
                self.retry(project['repo'],'project',error)
        from contextlib import ExitStack
        with ExitStack() as resources:
            capacity=self.settings.max_ai
            pool=resources.enter_context(ThreadPoolExecutor(max_workers=capacity+1))
            futures = {}
            while True:
                self.settings_boundary()
                if self.settings.max_ai>capacity:
                    capacity=self.settings.max_ai
                    pool=resources.enter_context(ThreadPoolExecutor(max_workers=capacity+1))
                current_projects=self.store.rows('SELECT * FROM projects ORDER BY repo')
                if selected:
                    current_projects=[project for project in current_projects if project['repo'] in selected]
                for project in current_projects:
                    repo=project['repo']
                    if not project['enabled'] and project['request_kind']=='remove' and not any(job[1]==repo for job in futures.values()):
                        scopes=self.store.rows('SELECT scope FROM agent_calls WHERE repo=? AND process_pid IS NOT NULL '
                                               'UNION SELECT plan_id AS scope FROM exec_plan_runs WHERE repo=? AND process_pid IS NOT NULL',(repo,repo))
                        if not any(self.live_process(repo,row['scope']) for row in scopes) and not self.preparing_manual(repo):
                            self.store.finish_project_request(repo,project['request_id'],f'{repo} 등록 해제 완료. 작업물은 보존합니다.')
                    elif project['enabled']:
                        previous=self.repositories.get(repo)
                        changed=previous is None or any(previous.project.get(key)!=project.get(key) for key in ('remote_url','base_branch','provider','revision'))
                        if changed and not any(job[1]==repo for job in futures.values()):
                            self.repositories.pop(repo,None)
                            self.catalogs.pop(repo,None)
                            try:
                                self.observe(project)
                            except (OSError,RuntimeError,ValueError) as error:
                                self.retry(repo,'project',error)
                projects=[project for project in current_projects if project['enabled']]
                can_dispatch = self.boundary()
                for project in projects:
                    repo = project['repo']
                    if repo in self.catalogs and self.mode!='planner':
                        try:
                            self.requests(repo)
                        except (OSError,RuntimeError,ValueError) as error:
                            self.retry(repo,'project',error)
                external_ai,external_workers,external_verify,external_planners=self.external_resources()
                busy_ai = external_ai+sum(job[0] in ('planner','worker','reviewer') for job in futures.values())
                busy_verify = external_verify or any(job[0]=='verify' for job in futures.values())
                dispatched = False
                for project in projects:
                    repo = project['repo']
                    if not can_dispatch or repo not in self.catalogs or self.store.paused(repo):
                        continue
                    snapshot = self.catalogs[repo]
                    if self.repositories[repo].project.get('revision')!=project.get('revision'):
                        continue
                    profile=PROFILES[project['provider']]
                    ai_available = busy_ai<self.settings.max_ai and not self.store.provider_waiting(profile.quota_key)
                    if (self.mode!='executor' and ai_available and repo not in external_planners
                            and not any(job[0]=='planner' and job[1]==repo for job in futures.values())):
                        for identity,reason in planning_targets(self.store,repo,snapshot):
                            key = (repo,identity,snapshot.requirements[identity]['document'].oid,reason)
                            if key in self.planned_inputs or (repo,identity) in self.active or self.live_process(repo,identity):
                                continue
                            self.planned_inputs.add(key)
                            if not self.boundary():
                                break
                            try:
                                self.repositories[repo].check_owner()
                            except (OSError,RuntimeError,ValueError) as error:
                                self.retry(repo,'project',error)
                                errors.append(str(error))
                                break
                            future = pool.submit(proposal,self.store,self.repositories[repo],self.github[repo],self.agent,snapshot,identity,reason)
                            job = ('planner',repo,identity,None,None)
                            futures[future]=job
                            self.active[(repo,identity)]=job
                            busy_ai+=1
                            dispatched=True
                            break
                    if self.mode=='planner':
                        continue
                    plans = self.store.rows('SELECT p.*,r.generation,r.input_fingerprint,r.worktree,r.candidate_sha,r.worker_result,r.manual_mode,'
                                            'r.retry_after,r.last_error,r.published,r.progress_at,r.request_id,r.request_kind FROM exec_plans p JOIN exec_plan_runs r '
                                            'USING(repo,plan_id) WHERE repo=? AND status NOT IN (?,?,?) '
                                            "ORDER BY CASE WHEN status!='READY' THEN 0 ELSE 1 END,"
                                            "CASE priority WHEN 'critical' THEN 0 WHEN 'high' THEN 1 WHEN 'normal' THEN 2 ELSE 3 END,plan_id",
                                            (repo,'MERGED','CANCELLED','BLOCKED'))
                    latest=self.store.rows("SELECT scope FROM agent_calls WHERE repo=? AND role='worker' ORDER BY created_at DESC LIMIT 1",(repo,))
                    last=next((item for item in plans if latest and item['plan_id']==latest[0]['scope'] and item['status']=='WORKING'),None)
                    if last:
                        newcomer=next((item for item in plans if item['status']=='READY' and item['priority']==last['priority']
                                      and not item['draft'] and item['manual_mode'] is None),None)
                        if newcomer:
                            plans.remove(newcomer)
                            plans.insert(plans.index(last),newcomer)
                    for plan in plans:
                        identity = plan['plan_id']
                        if ((repo,identity) in self.active or identity not in snapshot.plans or plan['draft']
                                or plan['source_path'] in snapshot.errors or any(source in snapshot.errors for source in json.loads(plan['sources']))
                                or plan['manual_mode'] in ('PREPARING','MANUAL_WORKING')
                                or (plan['retry_after'] and plan['retry_after']>time.time()) or self.live_process(repo,identity)):
                            continue
                        try:
                            if not self.boundary():
                                break
                            status = plan['status']
                            if status=='PR_OPEN':
                                conflicts = self.store.rows("SELECT plan_ids FROM managed_prs WHERE repo=? AND kind='implementation' AND state='OPEN' AND mergeability='CONFLICT'",(repo,))
                                if not any(identity in json.loads(row['plan_ids']) for row in conflicts):
                                    continue
                                with self.store.transaction() as db:
                                    db.execute("UPDATE exec_plans SET status='WORKING' WHERE repo=? AND plan_id=? AND status='PR_OPEN'",(repo,identity))
                                status = 'WORKING'
                            if status in ('READY','WORKING'):
                                if status=='WORKING' and plan['worker_result']:
                                    if self.resume_worker_publication(repo,plan):
                                        dispatched=True
                                        continue
                                project_worker = repo in external_workers or any(job[0]=='worker' and job[1]==repo for job in futures.values())
                                if not ai_available or busy_ai>=self.settings.max_ai or project_worker:
                                    continue
                                value = hashlib.sha256(packed([snapshot.revision,plan['source_oid'],plan['sources']]).encode()).hexdigest()
                                self.repositories[repo].check_owner()
                                generation = self.store.claim(repo,identity,status,'WORKING',value)
                                if generation is None:
                                    continue
                                path = self.prepare_worker(repo,plan)
                                plan['worktree']=str(path)
                                future = pool.submit(self.worker,repo,plan,generation,value,self.agent)
                                kind='worker'
                                busy_ai+=1
                            else:
                                repository=self.repositories[repo]
                                if repository.needs_base(plan['worktree'],snapshot.revision) is True:
                                    try:
                                        repository.merge(plan['worktree'],plan['branch'],snapshot.revision)
                                    except MergeConflict:
                                        self.store.apply(repo,identity,plan['generation'],plan['input_fingerprint'],status,'WORKING')
                                        dispatched=True
                                        continue
                                if repository.empty_candidate(plan['worktree'],snapshot.revision) is True:
                                    self.block(plan,overlap_message(plan))
                                    continue
                                actual=repository.head(plan['worktree'])
                                if actual!=plan['candidate_sha']:
                                    with self.store.transaction() as db:
                                        db.execute("UPDATE exec_plans SET status='VERIFYING' WHERE repo=? AND plan_id=?",(repo,identity))
                                        db.execute('UPDATE exec_plan_runs SET candidate_sha=? WHERE repo=? AND plan_id=?',(actual,repo,identity))
                                    plan['candidate_sha']=actual
                                    plan['status']='VERIFYING'
                                    status='VERIFYING'
                                try:
                                    specification,value = self.candidate(repo,plan)
                                except ValueError as error:
                                    self.block(plan,bounded_diagnostic(f'검증 설정 확인 필요: {error}'))
                                    continue
                                receipts = {row['stage']:row for row in self.store.rows('SELECT * FROM validation_receipts WHERE repo=? AND plan_id=?',(repo,identity))}
                                if status=='REVIEWING':
                                    evidence = receipts.get('verify')
                                    valid = evidence and evidence['success'] and evidence['input_fingerprint']==value
                                    if not valid or (not specification.reusable and (repo,identity,value) not in self.completed_verifies):
                                        with self.store.transaction() as db:
                                            db.execute("UPDATE exec_plans SET status='VERIFYING' WHERE repo=? AND plan_id=?",(repo,identity))
                                        status='VERIFYING'
                                if status=='VERIFYING':
                                    if busy_verify:
                                        continue
                                    generation = self.store.claim(repo,identity,status,status,value)
                                    if generation is None:
                                        continue
                                    self.repositories[repo].check_owner()
                                    future = pool.submit(self.verify,repo,plan,generation,specification)
                                    kind='verify'
                                    busy_verify=True
                                else:
                                    evidence = receipts.get('review')
                                    if (evidence and evidence['success'] and evidence['input_fingerprint']==value
                                            and (specification.reusable or (repo,identity,value) in self.completed_reviews)):
                                        self.publish(repo,plan,value)
                                        dispatched=True
                                        continue
                                    if not ai_available or busy_ai>=self.settings.max_ai:
                                        continue
                                    generation = self.store.claim(repo,identity,status,status,value)
                                    if generation is None:
                                        continue
                                    self.repositories[repo].check_owner()
                                    future=pool.submit(self.reviewer,repo,plan,generation,value,self.agent)
                                    kind='reviewer'
                                    busy_ai+=1
                            job=(kind,repo,identity,generation,value)
                            futures[future]=job
                            self.active[(repo,identity)]=job
                            dispatched=True
                        except (OSError,RuntimeError,ValueError) as error:
                            self.retry(repo,identity,error)
                deliver(self.store,self.settings,allowed=self.may_notify)
                if not futures:
                    if dispatched:
                        continue
                    break
                completed,_=wait(futures,return_when=FIRST_COMPLETED)
                for future in completed:
                    job=futures.pop(future)
                    _,repo,identity,_,_=job
                    self.active.pop((repo,identity),None)
                    try:
                        current = self.store.rows('SELECT * FROM projects WHERE repo=?',(repo,))[0]
                        if current['enabled']:
                            self.observe(current)
                        self.finish(job,future)
                    except VerifyTerminationUncertain:
                        raise
                    except (OSError,RuntimeError,ValueError) as error:
                        errors.append(str(error))
                        self.retry(repo,identity,error)
        if self.mode!='planner':
            self.stalled()
        deliver(self.store,self.settings,allowed=self.may_notify)
        if self.handoff_target is None:
            for repo,snapshot in self.catalogs.items():
                if any(project['repo']==repo for project in projects):
                    errors.extend(complete(self.store,self.repositories[repo],self.github[repo],snapshot,mode=self.mode))
        return errors
