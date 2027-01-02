"""역할별 실행 설정·지침·세션과 호출 기록."""
from __future__ import annotations

import configparser
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import time
from typing import Callable, Literal, TypedDict, NotRequired, get_args
import uuid

from loop_manager_internal.agents.context import context_input
from loop_manager_internal.agents.executors import PROFILES, ErrorKind, ExecutionTarget, Request, Role
from loop_manager_internal.execution.validation_feedback import redact_secrets


class Feedback(TypedDict):
    pr: int
    kind: Literal['CORRECTION','SUGGESTION','USER_DECISION']
    basis: str
    message: str


class Decision(TypedDict):
    evidence: str
    feedback: NotRequired[Feedback]


class PlannerDecision(Decision):
    reuses: NotRequired[list[str]]
    affected_requirements: NotRequired[list[str]]
    result: Literal['PLANNED','SATISFIED','UNRESOLVED']


class WorkerDecision(Decision):
    tests: NotRequired[str]
    result: Literal['CANDIDATE','CHECKPOINT','USER_DECISION','UNRESOLVABLE_CONFLICT']


class ReviewerDecision(Decision):
    result: Literal['PASS','FAIL','USER_DECISION','SATISFIED','UNSATISFIED','UNRESOLVED']
    ac: NotRequired[list[dict[str,str]]]


@dataclass(frozen=True)
class Recheck:
    invocation_id: str
    effort: str


@dataclass(frozen=True)
class AgentSuccess:
    decision: PlannerDecision | WorkerDecision | ReviewerDecision
    message: str = ''
    session_id: str | None = None
    worker_call: Recheck | None = None
    kind: Literal['SUCCESS'] = 'SUCCESS'


@dataclass(frozen=True)
class AgentFailure:
    kind: ErrorKind
    message: str


@dataclass(frozen=True)
class CallGuard:
    repo: str
    scope: str
    role: Role | Literal['final_review']
    generation: int | None
    fingerprint: str | None

    def current(self,db):
        if self.role=='final_review':
            return db.execute("SELECT 1 FROM requirement_reviews WHERE repo=? AND requirement_id=? "
                              "AND generation=? AND stage='final_review' AND input_fingerprint=?",
                              (self.repo,self.scope,self.generation,self.fingerprint)).fetchone() is not None
        if self.role=='planner' and self.fingerprint is not None:
            return db.execute("SELECT 1 FROM requirement_states WHERE repo=? AND requirement_id=? AND source_oid=? "
                              "AND coalesce(judgment,'') NOT IN ('WITHDRAWN','ARCHIVED') "
                              "AND NOT (judgment IS 'USER_DECISION' AND judgment_revision IS source_oid)",
                              (self.repo,self.scope,self.fingerprint)).fetchone() is not None
        if self.generation is None:
            return True
        status='WORKING' if self.role=='worker' else 'REVIEWING'
        return db.execute('SELECT 1 FROM task_runs JOIN tasks USING(repo,task_id) '
                          'WHERE repo=? AND task_id=? AND generation=? AND status=? '
                          'AND (? IS NULL OR input_fingerprint=?)',
                          (self.repo,self.scope,self.generation,status,self.fingerprint,self.fingerprint)).fetchone() is not None


@dataclass(frozen=True)
class Skill:
    id: str
    path: str
    roles: tuple[Role,...]


ROLES=get_args(Role)
SKILLS=(Skill('common','docs/AGENTS.common.md',ROLES),
        Skill('product-design-quality','skills/product-design/references/quality.md',ROLES),
        *(Skill(role,f'docs/AGENTS.{role}.md',(role,)) for role in ROLES),
        Skill('ponytail','docs/AGENTS.ponytail.md',('worker',)))


def selected_skills(root,role):
    if role not in ROLES:
        raise ValueError('지원하지 않는 역할입니다.')
    for skill in SKILLS:
        if role in skill.roles:
            text=(Path(root)/skill.path).read_text(encoding='utf-8')
            if not text.strip() or '\0' in text:
                raise ValueError(f'유효하지 않은 runtime 지침입니다: {skill.path}')
            yield skill,text,hashlib.sha256(text.encode()).hexdigest()


def instructions(root,role):
    content='\n\n'.join(text for _,text,_ in selected_skills(root,role))
    return content,hashlib.sha256(content.encode()).hexdigest()


def decision(message: str,role: Role | Literal['final_review']) -> PlannerDecision | WorkerDecision | ReviewerDecision:
    raw = message.strip()
    if raw.startswith('```') and raw.endswith('```'):
        raw = raw.partition('\n')[2].rsplit('```',1)[0]
    value = json.loads(raw)
    if not isinstance(value,dict) or value.get('result') not in {
            'final_review':('SATISFIED','UNSATISFIED','UNRESOLVED'),
            'planner':('PLANNED','SATISFIED','UNRESOLVED'),
            'worker':('CANDIDATE','CHECKPOINT','USER_DECISION','UNRESOLVABLE_CONFLICT'),
            'reviewer':('PASS','FAIL','USER_DECISION')}[role]:
        raise ValueError('역할의 구조화 결과가 올바르지 않습니다.')
    if not isinstance(value.get('evidence'),str) or not value['evidence'].strip():
        raise ValueError('판단 근거가 필요합니다.')
    if role=='worker' and value['result'] in ('CANDIDATE','CHECKPOINT'):
        if not isinstance(value.get('tests'),str) or not value['tests'].strip():
            raise ValueError('실제 관련 테스트 결과 또는 미실행 사유가 필요합니다.')
    if role=='planner':
        for key,prefix in (('reuses','G'),('affected_requirements','R')):
            ids=value.get(key,[])
            if not isinstance(ids,list) or any(not isinstance(i,str) or not re.fullmatch(prefix+r'-[0-9]{3,}',i) for i in ids):
                raise ValueError(f'{key} 목록이 올바르지 않습니다.')
    return value


class Agent:
    def __init__(self,store,state_dir,runtime_root,settings):
        self.store,self.state_dir,self.root,self.settings = store,Path(state_dir),Path(runtime_root),settings
        self.before_call = None

    def call(self,project,scope,role: Role | Literal['final_review'],worktree,prompt,*,generation=None,complexity='medium',risk='medium',
             documents=None,review=None,recheck: Recheck | None=None,guard=None,require_session=False,
             check_input: Callable[[],bool] | None=None) -> AgentSuccess | AgentFailure:
        execution_role='reviewer' if role=='final_review' else role
        provider=project['provider']
        profile=PROFILES.get(provider)
        if not profile:
            return AgentFailure('CONFIGURATION','지원하지 않는 실행 설정입니다.')
        executor=profile.executor
        settings=self.settings
        guard=guard or CallGuard(project['repo'],scope,role,generation,None)
        if self.store.provider_waiting(profile.quota_key):
            return AgentFailure('USAGE_LIMIT',f'{provider} 사용 한도 대기 중')
        try:
            model,effort=settings.profile(provider,execution_role,complexity,risk)
            if recheck:
                effort=executor.recheck_effort(model,recheck.effort)
            target=ExecutionTarget(executor.executable,profile.provider,profile.quota_key,model,effort,
                                   settings.fast(provider),settings.agent_timeout)
            caps=executor.capabilities(target)
            if (execution_role not in caps.roles or (execution_role=='reviewer' and not caps.read_only)
                    or ((require_session or recheck) and not caps.resume) or (effort and not caps.effort)):
                return AgentFailure('CONFIGURATION',f'{provider} 실행기가 {role}의 필수 기능을 제공하지 않습니다.')
            guidance,instruction_hash=instructions(self.root,execution_role)
        except (configparser.Error,ValueError,OSError) as error:
            return AgentFailure('CONFIGURATION',redact_secrets(str(error)))
        source_id=recheck.invocation_id if recheck else None
        previous = self.store.rows('SELECT session_id,invocation_id,instruction_hash,result FROM agent_calls WHERE repo=? AND scope=? AND role=? '
                                   'AND provider=? AND model=? AND (? IS NULL OR invocation_id=?) ORDER BY created_at DESC LIMIT 1',
                                   (project['repo'],scope,role,provider,model,source_id,source_id))
        session=None
        if caps.resume and previous and previous[0]['instruction_hash']==instruction_hash and previous[0]['result']!='STALE':
            session=previous[0]['session_id']
        if recheck and (not session or previous[0]['result']!='SUCCESS'):
            return AgentFailure('SESSION_LOST','최초 구현 세션을 재개할 수 없어 작업물을 다시 확인합니다.')
        context_key=f'context:{project["repo"]}:{scope}:{role}'
        context=None
        prior={}
        if documents is not None:
            if session and previous[0]['result']=='SUCCESS':
                saved=self.store.rows('SELECT remote_result FROM external_jobs WHERE job_key=? AND expected_input=?',
                                      (context_key,previous[0]['invocation_id']))
                if saved:
                    prior=json.loads(saved[0]['remote_result'])
            extra,context=context_input(documents,prior,review,worktree)
            prompt+='\n\n'+extra
        invocation = uuid.uuid4().hex
        request=Request(invocation,target,execution_role,Path(worktree),self.state_dir,guidance,prompt,session)
        if self.before_call:
            self.before_call()
        with self.store.transaction() as db:
            if not guard.current(db):
                return AgentFailure('STALE','호출 입력이 변경됐습니다.')
            if self.store.provider_waiting(target.quota_key,db):
                return AgentFailure('USAGE_LIMIT',f'{provider} 사용 한도 대기 중')
            db.execute('INSERT INTO agent_calls(invocation_id,repo,scope,role,provider,model,instruction_hash,generation,created_at,node) '
                       'VALUES(?,?,?,?,?,?,?,?,?,?)',
                       (invocation,project['repo'],scope,role,provider,model,instruction_hash,generation,time.time(),
                        getattr(settings,'node_name','local')))

        def started(pid,identity):
            with self.store.transaction() as db:
                db.execute('UPDATE agent_calls SET process_pid=?,process_identity=? WHERE invocation_id=?',
                           (pid,identity,invocation))
        def stopped():
            with self.store.transaction() as db:
                db.execute('UPDATE agent_calls SET process_pid=NULL,process_identity=NULL WHERE invocation_id=?',(invocation,))

        response=executor.execute(request,started,stopped)
        message,usage=response.message,response.usage
        kind=response.error
        parsed=None
        if not kind:
            if (recheck or prior) and response.session_id!=session:
                kind,message='SESSION_LOST','이전 호출과 같은 세션인지 확인할 수 없습니다.'
            else:
                try:
                    parsed=decision(message,role)
                    if require_session and parsed['result']=='CANDIDATE' and not response.session_id:
                        raise ValueError('최초 후보 세션을 확인할 수 없습니다.')
                except (ValueError,TypeError,RecursionError) as error:
                    kind,message='INVALID_OUTPUT',f'{error}\n{message}'
        # 원격 관측과 후보 비교는 SQLite 쓰기 잠금을 잡기 전에 끝낸다.
        if not kind and check_input:
            try:
                if not check_input():
                    kind='STALE'
            except (OSError,RuntimeError,ValueError) as error:
                kind,message='TRANSIENT',str(error)
        active_session=None if kind=='SESSION_LOST' else response.session_id or session
        with self.store.transaction() as db:
            current=kind!='STALE' and guard.current(db)
            if current and caps.resume and context and not kind and active_session:
                db.execute("INSERT OR REPLACE INTO external_jobs(job_key,repo,kind,target,expected_input,remote_result,state) "
                           "VALUES(?,?,'context',?,?,?,'OBSERVED')",
                           (context_key,project['repo'],scope,invocation,json.dumps(context)))
            if kind=='USAGE_LIMIT':
                db.execute("INSERT OR REPLACE INTO external_jobs(job_key,repo,kind,target,expected_input) "
                           "VALUES(?,?,'quota',?,?)",('quota:'+target.quota_key,project['repo'],target.quota_key,str(time.time()+900)))
            db.execute('UPDATE agent_calls SET session_id=?,input_tokens=?,cache_read_tokens=?,cache_write_tokens=?,'
                       'output_tokens=?,result=? WHERE invocation_id=?',
                       (active_session,usage.input_tokens if usage else None,
                        usage.cached_input_tokens if usage else None,usage.cache_write_input_tokens if usage else None,
                        usage.output_tokens if usage else None,(kind or 'SUCCESS') if current else 'STALE',invocation))
            if current and kind=='SESSION_LOST':
                db.execute('UPDATE agent_calls SET session_id=NULL WHERE repo=? AND scope=? AND role=? AND provider=? AND session_id=?',
                           (project['repo'],scope,role,provider,session))

        if not current:
            return AgentFailure('STALE','호출 입력이 변경됐습니다.')
        diagnostic=redact_secrets(message)[-6000:]
        if kind:
            return AgentFailure(kind,diagnostic)
        worker_call=None
        if role=='worker' and active_session and parsed['result']=='CANDIDATE':
            worker_call=Recheck(invocation,effort)
        return AgentSuccess(parsed,diagnostic,active_session,worker_call)
