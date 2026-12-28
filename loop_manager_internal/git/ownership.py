"""역할 인수는 이전 실행을 중지한 뒤 명시적으로 수행한다."""
import hashlib
import json
import re
import socket
import uuid

from loop_manager_internal.git.repository import GitError,command


def environment_id(state):
    path = state/'environment-id'
    if not path.exists():
        try:
            with path.open('x',encoding='ascii') as file:
                file.write(uuid.uuid4().hex)
        except FileExistsError:
            pass
    value = uuid.UUID(path.read_text(encoding='ascii'))
    return hashlib.sha256(f'{value}:{socket.gethostname()}:{state.resolve()}'.encode()).hexdigest()[:24]


class Ownership:
    def __init__(self,repository,mode):
        self.repository = repository
        self.owner = environment_id(repository.state_dir)
        self.roles = ('planner','executor') if mode=='all' else (mode,)
        self.branch = 'loop-manager/owners/'+hashlib.sha256(repository.base.encode()).hexdigest()
        self.revision = None

    def read(self):
        repo = self.repository
        revision = repo.remote_head(self.branch)
        if not revision:
            return None,{}
        repo.git('fetch','--no-tags','origin','refs/heads/'+self.branch)
        record = json.loads(repo.git('show','-s','--format=%B',revision))
        if not isinstance(record,dict) or record.pop('base',None)!=repo.base or any(
                key not in ('planner','executor') or not isinstance(value,str) or not re.fullmatch('[a-f0-9]{24}',value)
                for key,value in record.items()):
            raise GitError('담당 환경 기록이 올바르지 않습니다.')
        return revision,record

    def check(self,*,register=False,takeover=None):
        repo = self.repository
        if self.revision and not takeover and repo.remote_head(self.branch)==self.revision:
            return
        revision,owners = self.read()
        if takeover and revision!=takeover:
            raise GitError('인수할 대상이 변경됐습니다. owners로 다시 확인하세요.')
        if any(owners.get(role)!=self.owner for role in self.roles):
            if not takeover and (not register or self.revision or any(
                    owners.get(role) not in (None,self.owner) for role in self.roles)):
                raise GitError('담당 환경이 아닙니다. owners로 확인하고 기존 실행 중지 후 takeover 하세요.')
            owners.update(dict.fromkeys(self.roles,self.owner))
            tree = command(['git','mktree'],cwd=repo.mirror,data='').stdout.strip()
            message = json.dumps(dict(base=repo.base,**owners),sort_keys=True)
            commit = repo.git('-c','user.name=Loop Manager','-c','user.email=loop-manager@users.noreply.github.com',
                              'commit-tree',tree,*(['-p',revision] if revision else []),'-m',message)
            ref = 'refs/heads/'+self.branch
            repo.git('push',f'--force-with-lease={ref}:{revision or ""}','origin',f'{commit}:{ref}')
            if repo.remote_head(self.branch)!=commit:
                raise GitError('담당 환경 등록 결과가 변경됐습니다.')
            revision = commit
        self.revision = revision
