"""원격 실행 코드의 실제 변화만 감지하고 안전한 반환 뒤 runtime을 인계한다."""
import hashlib
import importlib.util
import json
from pathlib import Path,PurePosixPath
import re
import sys
import tempfile

from loop_manager_internal.git.repository import command,GitError,remove_checkout
from loop_manager_internal.runtime.process_lock import process_lock


HANDOFF_EXIT=75
RUNTIME_MARKER='REWRITE_RUNTIME_VERSION = 1'


def execution_input(path):
    parsed=PurePosixPath(path)
    return (path in ('loop_manager.py','requirements.txt','run.sh','run.ps1')
            or parsed.parts[0] in ('loop_manager_internal','scripts','.agents')
            or path.startswith('docs/AGENTS.') and path.endswith('.md')
            or path.startswith('docs/') and path.endswith('.template.md')
            or path=='docs/PLANS.md')


def revision_fingerprint(repository,revision):
    records=repository.git('ls-tree','-rz','--full-tree',revision)
    digest=hashlib.sha256()
    for record in records.split('\0'):
        if not record:
            continue
        _,path=record.split('\t',1)
        if execution_input(path):
            digest.update(record.encode())
            digest.update(b'\0')
    return digest.hexdigest()


def prepare(repository,state_dir,revision):
    if not re.fullmatch(r'[0-9a-f]{40,64}',revision):
        raise ValueError('runtime commit SHA가 올바르지 않습니다.')
    root=Path(state_dir).resolve()/'runtimes'
    root.mkdir(parents=True,exist_ok=True)
    path=root/revision
    if path.is_symlink():
        raise GitError('runtime 경로는 심볼릭 링크일 수 없습니다.')
    if not path.exists():
        with tempfile.TemporaryDirectory(prefix=f'.prepare-{revision}-',dir=root) as directory:
            candidate=Path(directory)/'checkout'
            command(['git','clone','--no-checkout','--no-hardlinks','--',repository.remote,str(candidate)])
            repository.git('checkout','--detach',revision,cwd=candidate)
            candidate.rename(path)
    if (repository.git('remote','get-url','origin',cwd=path)!=repository.remote
            or repository.head(path)!=revision or repository.dirty(path)):
        raise GitError('선택 runtime의 저장소·HEAD·작업 내용이 일치하지 않습니다.')
    entry=path/'loop_manager.py'
    if RUNTIME_MARKER not in entry.read_text(encoding='utf-8'):
        raise GitError('선택 원격 runtime은 신규 DB 실행 계약을 지원하지 않습니다.')
    for file in [entry,*(path/'loop_manager_internal').rglob('*.py')]:
        compile(file.read_bytes(),str(file),'exec')
    return path


def _only_bytecode(repository,path):
    # -B 적용 이전 runtime의 Python 캐시만 원본과 대조해 허용한다.
    ignored=repository.git('ls-files','--others','--ignored','--exclude-standard','-z',cwd=path)
    for name in filter(None,ignored.split('\0')):
        cache=path/name
        if cache.parent.name!='__pycache__' or cache.resolve()!=cache:
            return False
        source=Path(importlib.util.source_from_cache(str(cache)))
        if not source.is_file() or cache!=Path(importlib.util.cache_from_source(str(source))):
            return False
        with cache.open('rb') as stream:
            if stream.read(4)!=importlib.util.MAGIC_NUMBER:
                return False
    return True


def prune(repository,state_dir,current):
    root=Path(state_dir).resolve()/'runtimes'
    if not root.is_dir() or root.resolve()!=root:
        return
    for path in root.iterdir():
        revision=path.name
        if revision==current or not re.fullmatch('[0-9a-f]{40,64}',revision):
            continue
        lock=f'runtime-{revision}.lock'
        if not (root.parent/lock).is_file():
            continue
        try:
            with process_lock(root.parent,name=lock):
                if (path.resolve()!=path or not (path/'.git').is_dir() or (path/'.git').resolve()!=path/'.git'
                        or any(root.parent.glob(f'using-{revision}-*'))):
                    continue
                if (repository.git('remote','get-url','origin',cwd=path)!=repository.remote
                        or repository.head(path)!=revision or repository.git('branch','--show-current',cwd=path)
                        or repository.dirty(path) or not _only_bytecode(repository,path)
                        or repository.git('rev-list','-1','--all','--not','--remotes',cwd=path)
                        or any((path/'.git'/name).exists() for name in ('worktrees','index.lock','MERGE_HEAD','rebase-merge','rebase-apply'))):
                    continue
                remove_checkout(path)
        except (OSError,RuntimeError,ValueError) as error:
            print(f'이전 runtime 정리 보류 {revision}: {error}',file=sys.stderr)


class Refresh:
    def __init__(self,repository,running_revision):
        self.repository=repository
        self.running_revision=running_revision
        self.fingerprint=revision_fingerprint(repository,running_revision)
        self.last_observed=running_revision
        self.target=None

    def boundary(self):
        revision=self.repository.refresh()
        if revision==self.last_observed:
            return self.target
        self.last_observed=revision
        if revision_fingerprint(self.repository,revision)!=self.fingerprint:
            self.target=revision
        return self.target


def write_handoff(path,token,running,target):
    path=Path(path)
    temporary=path.with_suffix('.tmp')
    temporary.write_text(json.dumps({'token':token,'running':running,'target':target}),encoding='utf-8')
    temporary.replace(path)


def consume_handoff(path,token,running):
    path=Path(path)
    value=json.loads(path.read_text(encoding='utf-8'))
    if value.get('token')!=token or value.get('running')!=running or not re.fullmatch(r'[0-9a-f]{40,64}',value.get('target','')):
        raise GitError('runtime 인계 영수증이 현재 실행과 일치하지 않습니다.')
    path.unlink()
    return value['target']
