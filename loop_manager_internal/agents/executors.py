"""하네스별 CLI 경계. 호출 이력과 역할 판단은 Manager가 소유한다."""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import tempfile
from typing import Callable, Literal, Protocol

from loop_manager_internal.agents.agent_profiles import agent_environment
from loop_manager_internal.agents.agent_provider_usage import Usage, codex_usage, claude_usage
from loop_manager_internal.execution.processes import run


Role = Literal['planner','worker','reviewer']
ErrorKind = Literal['SESSION_LOST','USAGE_LIMIT','CONFIGURATION','TIMEOUT','TRANSIENT','INVALID_OUTPUT','STALE']


@dataclass(frozen=True)
class ExecutionTarget:
    harness: str
    provider: str
    quota_key: str
    model: str
    effort: str
    fast: bool
    timeout: int


@dataclass(frozen=True)
class Request:
    invocation_id: str
    target: ExecutionTarget
    role: Role
    worktree: Path
    state_dir: Path
    guidance: str
    prompt: str
    session_id: str | None


@dataclass(frozen=True)
class Response:
    message: str
    session_id: str | None = None
    usage: Usage | None = None
    error: ErrorKind | None = None


@dataclass(frozen=True)
class Capabilities:
    roles: frozenset[Role]
    read_only: bool
    resume: bool
    effort: bool


class Executor(Protocol):
    executable: str

    def capabilities(self,target: ExecutionTarget) -> Capabilities: ...
    def recheck_effort(self,model: str,original: str) -> str: ...
    def execute(self,request: Request,on_started: Callable,on_stopped: Callable) -> Response: ...
    def session_files(self,home: Path,session_id: str): ...


@dataclass(frozen=True)
class Profile:
    executor: Executor
    provider: str
    quota_key: str


def failure_kind(code,message) -> ErrorKind:
    lower = message.lower()
    if 'session' in lower and any(word in lower for word in ('not found','does not exist','missing')):
        return 'SESSION_LOST'
    if any(word in lower for word in ('usage limit','rate limit','quota','rate_limit')):
        return 'USAGE_LIMIT'
    if any(word in lower for word in ('authentication','unauthorized','api key','login','permission','sandbox unavailable',
                                     'filenotfounderror','command not found','not recognized')):
        return 'CONFIGURATION'
    return 'TRANSIENT' if code else 'INVALID_OUTPUT'


class CLI:
    def capabilities(self,target):
        return Capabilities(frozenset({'planner','worker','reviewer'}),True,True,True)

    def recheck_effort(self,model,original):
        return {'none':'low','minimal':'low','low':'medium','medium':'high','high':'xhigh','xhigh':'max'}.get(original,original)

    def session_files(self,home,session_id):
        for folder in self.session_dirs:
            directory = home/folder
            if directory.is_dir() and not directory.is_symlink():
                for path in directory.rglob(f'*{session_id}*'):
                    if path.stem==session_id or path.stem.endswith('-'+session_id):
                        yield path

    def execute(self,request,on_started,on_stopped):
        target=request.target
        argv=self.arguments(request.role,target.model,target.effort,request.guidance,
                            session_id=request.session_id,fast=target.fast)
        home=request.state_dir/f'automation-{self.executable}'
        try:
            environment=agent_environment(home,*self.auth)
        except (OSError,RuntimeError) as error:
            return Response(str(error),error='CONFIGURATION')
        with tempfile.TemporaryDirectory(prefix=f'agent-{request.invocation_id}-',dir=request.state_dir) as directory:
            environment['TMPDIR']=environment['TMP']=environment['TEMP']=directory
            path=Path(directory)/'provider.jsonl'
            result=run(argv,request.worktree,target.timeout,input_text=request.prompt,
                       environment=environment,output_path=path,on_started=on_started,on_stopped=on_stopped)
            message,session,usage,errored=self.decode_events(path)
            error=None
            if result.timed_out:
                error='TIMEOUT'
            elif result.code or errored:
                error=failure_kind(result.code,message or result.output)
            return Response(message or (result.output if error else ''),session,usage,error)

    def decode_events(self,path):
        message,session,usage,error='',None,None,False
        with Path(path).open(encoding='utf-8',errors='replace') as stream:
            for line in stream:
                try:
                    event=json.loads(line)
                except (ValueError,RecursionError):
                    continue
                if not isinstance(event,dict):
                    continue
                text,identity,counters,failed=self.event(event)
                if isinstance(identity,str) and identity.strip():
                    session=identity
                if counters is not None:
                    usage=counters
                if text is not None and (failed or not error):
                    message=text if isinstance(text,str) else ''
                error |= failed
        return message,session,usage,error


class Codex(CLI):
    executable='codex'
    auth=('CODEX_HOME','.codex','auth.json',('CODEX_ACCESS_TOKEN','CODEX_CA_CERTIFICATE','OPENAI_API_KEY'))
    session_dirs=('sessions','archived_sessions')

    def recheck_effort(self,model,original):
        if original=='xhigh' and not model.startswith('gpt-6'):
            return original
        return super().recheck_effort(model,original)

    def arguments(self,role,model,effort,guidance,*,session_id=None,fast=False):
        read_only=role=='reviewer'
        settings = ['-c',f'model_reasoning_effort={json.dumps(effort)}',
                    '-c',f'developer_instructions={json.dumps(guidance,ensure_ascii=False)}',
                    '-c','features.plugins=false','-c','features.apps=false',
                    '-c',f'service_tier={json.dumps("fast" if fast else "default")}']
        return ['codex','--ask-for-approval','never','exec','--json',
                '--sandbox','read-only' if read_only else 'workspace-write','-m',model,*settings,
                *(['resume',session_id] if session_id else []),'-']

    def event(self,event):
        kind=event.get('type')
        if kind=='thread.started':
            return None,event.get('thread_id'),None,False
        if kind=='item.completed' and isinstance(event.get('item'),dict) and event['item'].get('type')=='agent_message':
            return event['item'].get('text',''),None,None,False
        if kind in ('error','turn.failed'):
            detail=event.get('error') or event
            return str(detail.get('message') or detail) if isinstance(detail,dict) else str(detail),None,None,True
        return None,None,codex_usage(event) if kind=='turn.completed' else None,False


class Claude(CLI):
    executable='claude'
    auth=('CLAUDE_CONFIG_DIR','.claude','.credentials.json',('ANTHROPIC_API_KEY','ANTHROPIC_AUTH_TOKEN','CLAUDE_CODE_OAUTH_TOKEN'))
    session_dirs=('projects',)

    def arguments(self,role,model,effort,guidance,*,session_id=None,fast=False):
        read_only=role=='reviewer'
        settings = {'disableAllHooks':True,'fastMode':fast,
                    'sandbox':{'enabled':True,'failIfUnavailable':True,'allowUnsandboxedCommands':False}}
        return ['claude','--print','--output-format','stream-json','--verbose','--model',model,
                '--effort',effort,'--permission-mode','auto','--permission-prompts','none',
                '--setting-sources','','--strict-mcp-config','--mcp-config','{"mcpServers":{}}',
                '--settings',json.dumps(settings),'--append-system-prompt',guidance,
                *(['--tools','Read,Glob,Grep'] if read_only else []),
                *(['--resume',session_id] if session_id else [])]

    def event(self,event):
        if event.get('type')=='result':
            return event.get('result',''),event.get('session_id'),claude_usage(event),bool(event.get('is_error'))
        return None,event.get('session_id'),None,False


PROFILES = {
    'codex': Profile(Codex(),'openai','codex'),
    'claude': Profile(Claude(),'anthropic','claude'),
}
