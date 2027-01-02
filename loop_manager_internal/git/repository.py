"""격리 Git 공간과 GitHub PR. 공개 이력은 Merge로만 통합한다."""
from __future__ import annotations

import hashlib
import io
from dataclasses import replace
import json
import os
from contextlib import contextmanager
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile

from loop_manager_internal.catalog.observer import TOP_LEVEL_DESIGNS, Document, catalog
from loop_manager_internal.catalog.frontmatter import requirement_identity
from loop_manager_internal.runtime.process_lock import process_lock


DESIGN_PATHS = (*TOP_LEVEL_DESIGNS,':(glob)docs/design/*.md')


class GitError(RuntimeError):
    """작업물을 보존한 채 재관측할 Git 오류."""


class MergeConflict(GitError):
    """Git이 양쪽 변경을 자동 병합하지 못한 상태."""


class RemoteDeleted(GitError):
    """미완료 원격 브랜치 삭제. 사용자 복구 입력이 필요하다."""


def remove_checkout(path):
    def retry_readonly(function,name,error):
        if (function is not os.unlink or not isinstance(error,PermissionError)
                or not stat.S_ISREG(os.lstat(name).st_mode) or not Path(name).resolve().is_relative_to(path)):
            raise error
        os.chmod(name,stat.S_IWRITE)
        function(name)
    if os.name=='nt':
        shutil.rmtree(path,onexc=retry_readonly)
    else:
        shutil.rmtree(path)


def command(argv, cwd=None, *, data=None, timeout=120, check=True):
    environment = dict(os.environ, GIT_TERMINAL_PROMPT='0', GCM_INTERACTIVE='never', GH_PROMPT_DISABLED='1')
    binary=isinstance(data,bytes)
    try:
        result = subprocess.run(argv,cwd=cwd,input=data,capture_output=True,timeout=timeout,
                                env=environment,encoding=None if binary else 'utf-8')
    except subprocess.TimeoutExpired as error:
        raise GitError(f'{argv[0]} 명령 시간이 초과됐습니다. 실제 원격 결과를 재관측합니다.') from error
    if check and result.returncode:
        error=result.stderr.decode('utf-8','replace') if binary else result.stderr
        raise GitError(f'{argv[0]} 명령 실패 ({result.returncode}): {error.strip()}')
    return result


def github_repository(url):
    match = re.fullmatch(r'(?:git@github\.com:|https://github\.com/|ssh://git@github\.com/)([^/]+/[^/]+?)(?:\.git)?/?',url)
    if not match or any(part in ('.','..') for part in match.group(1).split('/')):
        raise ValueError('GitHub origin URL이 필요합니다.')
    return match.group(1).casefold()


class Repository:
    def __init__(self, project, state_dir, store):
        self.project = project
        self.repo = project['repo']
        self.remote = project['remote_url']
        self.base = project['base_branch']
        self.state_dir = Path(state_dir).resolve()
        self.store = store
        self.identity = hashlib.sha256(self.repo.encode()).hexdigest()[:20]
        self.mirror = self.state_dir/'repositories'/f'{self.identity}.git'
        self.ownership = None
        self._catalog = None

    def register_roles(self,mode):
        from loop_manager_internal.git.ownership import Ownership
        if self.ownership is None:
            self.ownership = Ownership(self,mode)
        self.ownership.check(register=True)

    def check_owner(self):
        if self.ownership:
            self.ownership.check()

    def git(self, *args, cwd=None, check=True):
        return command(['git','-c','core.quotepath=false',*args],cwd=cwd or self.mirror,check=check).stdout.strip()

    def observation(self):
        return process_lock(self.state_dir,name=f'catalog-{self.identity}.lock')

    def refresh(self):
        with process_lock(self.state_dir,name=f'git-{self.identity}.lock'):
            if not self.mirror.exists():
                self.mirror.parent.mkdir(parents=True,exist_ok=True)
                command(['git','clone','--bare','--no-hardlinks','--',self.remote,str(self.mirror)])
            observed_remote=self.git('remote','get-url','origin')
            if observed_remote != self.remote:
                if github_repository(observed_remote)!=self.repo or github_repository(self.remote)!=self.repo:
                    raise GitError('관측 저장소의 origin이 등록 저장소와 다릅니다.')
                self.git('remote','set-url','origin',self.remote)
            self.git('fetch','--prune','--no-tags','origin','+refs/heads/*:refs/remotes/origin/*')
            return self.git('rev-parse','--verify',f'refs/remotes/origin/{self.base}^{{commit}}')

    def read_documents(self, entries):
        documents=[]
        if entries:
            request=''.join(oid+'\n' for _,oid in entries).encode('ascii')
            stream=io.BytesIO(command(['git','cat-file','--batch'],cwd=self.mirror,data=request).stdout)
            for path,oid in entries:
                header=stream.readline().split()
                if len(header)!=3 or header[:2]!=[oid.encode('ascii'),b'blob'] or not header[2].isdigit():
                    raise GitError(f'문서 blob 조회 실패: {path}')
                content=stream.read(int(header[2]))
                if stream.read(1)!=b'\n':
                    raise GitError(f'불완전한 문서 blob: {path}')
                documents.append(Document(path,oid,content.decode('utf-8').replace('\r\n','\n').replace('\r','\n')))
        return documents

    def snapshot(self, revision):
        # synchronize가 추가하는 로컬 오류는 다음 관측에 전파하지 않는다.
        cached=self._catalog
        if cached is not None and cached.revision==revision:
            return replace(cached,errors=cached.errors.copy())
        raw = self.git('ls-tree','-rz','--full-tree',revision,'--','docs/requirements','docs/plans',*TOP_LEVEL_DESIGNS,'docs/design')
        entries=[]
        for record in raw.split('\0'):
            if not record:
                continue
            header,path = record.split('\t',1)
            mode,kind,oid = header.split()
            if path=='docs/design':
                raise GitError('docs/design 경로가 일반 디렉터리가 아닙니다.')
            regular_blob = kind=='blob' and mode in ('100644','100755')
            if path.startswith('docs/design/'):
                if not re.fullmatch(r'docs/design/[^/]+\.md',path):
                    continue
                if not regular_blob or any(c in path for c in '\r\n'):
                    raise GitError(f'Domain 문서를 확인할 수 없습니다: {path}')
            if regular_blob and path.endswith('.md'):
                entries.append((path,oid))
        documents=self.read_documents(entries)
        result=catalog(revision,documents)
        archived={value['document'].path.replace('/archive/','/'):value for value in result.archived_requirements.values()}
        paths={source for item in (*result.plans.values(),*result.archived_plans.values()) for source in item['sources']
               if source.startswith('docs/requirements/') and source not in result.document_oids}
        for path in paths:
            if path in archived:
                result.source_history[path]=archived[path]
                continue
            previous=self.git('log','-1','--format=%H','--diff-filter=AM',revision,'--',path)
            if not previous:
                continue
            content=command(['git','show',f'{previous}:{path}'],cwd=self.mirror).stdout
            try:
                identity,_=requirement_identity(content)
            except ValueError:
                continue
            oid=self.git('rev-parse',f'{previous}:{path}')
            result.source_history[path]={'id':identity,'document':Document(path,oid,content)}
        self._catalog=result
        return replace(result,errors=result.errors.copy())

    def remote_head(self, branch):
        lines = self.git('ls-remote','--heads','origin',f'refs/heads/{branch}').splitlines()
        return lines[0].split()[0] if lines else None

    def plan_branches(self):
        return [branch.rsplit('/',1)[-1] for branch in self.git('for-each-ref','--format=%(refname:strip=3)',
                'refs/remotes/origin/loop-manager/').splitlines() if re.fullmatch(r'loop-manager/G-[0-9]{3,}',branch)]

    def validate_workspace(self, path, branch):
        path = Path(path).resolve()
        root = self.state_dir/'workspaces'/self.identity
        if not path.is_relative_to(root.resolve()) or path.is_symlink():
            raise GitError('등록된 격리 공간 밖의 Git 쓰기를 거부합니다.')
        if self.git('rev-parse','--show-toplevel',cwd=path).replace('\\','/') != str(path).replace('\\','/'):
            raise GitError('Git 작업 디렉터리가 일치하지 않습니다.')
        if self.git('remote','get-url','origin',cwd=path) != self.remote:
            raise GitError('Git 게시 대상 origin이 다릅니다.')
        if self.git('symbolic-ref','--short','HEAD',cwd=path) != branch:
            raise GitError('작업 브랜치가 바뀌었습니다. 파일을 보존합니다.')
        return path

    def prepare(self, branch, *, saved_path=None, published=False, on_reserved=None):
        remote_head = self.remote_head(branch)
        if published and remote_head is None:
            raise RemoteDeleted('관리 원격 브랜치가 삭제됐습니다. 자동 재생성하지 않습니다.')
        if saved_path and Path(saved_path).is_dir():
            try:
                return self.validate_workspace(saved_path,branch)
            except GitError:
                if remote_head is None and any(Path(saved_path).iterdir()):
                    raise
        root = self.state_dir/'workspaces'/self.identity
        root.mkdir(parents=True,exist_ok=True)
        path = Path(tempfile.mkdtemp(prefix=branch.rsplit('/',1)[-1]+'-',dir=root))
        if on_reserved:
            on_reserved(path)
        command(['git','clone','--no-checkout','--no-hardlinks','--',self.remote,str(path)])
        if remote_head:
            # 새 clone에는 기본 브랜치가 이미 존재할 수 있다. 기존 작업 폴더는 위에서 반환한다.
            self.git('checkout','--no-overwrite-ignore','-B',branch,f'origin/{branch}',cwd=path)
        else:
            self.git('checkout','--no-overwrite-ignore','-b',branch,f'origin/{self.base}',cwd=path)
        for name,value in (('user.name','Loop Manager'),('user.email','loop-manager@users.noreply.github.com')):
            if not self.git('config','--get',name,cwd=path,check=False):
                self.git('config',name,value,cwd=path)
        return self.validate_workspace(path,branch)

    def head(self,path):
        return self.git('rev-parse','HEAD',cwd=path)

    def synchronize_head(self,path,branch):
        self.validate_workspace(path,branch)
        remote=self.remote_head(branch)
        if remote is None:
            raise RemoteDeleted('기존 원격 브랜치가 삭제됐습니다. 작업물을 보존합니다.')
        self.git('fetch','origin',f'refs/heads/{branch}:refs/remotes/origin/{branch}',cwd=path)
        if command(['git','merge-base','--is-ancestor',remote,self.head(path)],cwd=path,check=False).returncode:
            self.merge(path,branch,f'origin/{branch}')
        return self.head(path)

    def dirty(self,path):
        return bool(self.git('status','--porcelain','--untracked-files=all',cwd=path))

    def archive_only(self,old,new,*,cwd=None):
        changes=self.git('diff','--name-status','-z','--find-renames=100%',old,new,cwd=cwd)
        fields=iter(changes.rstrip('\0').split('\0') if changes else [])
        for operation in fields:
            if operation!='R100':
                return False
            before,after=next(fields),next(fields)
            if not re.fullmatch(r'docs/(plans|requirements)/[^/]+\.md',before):
                return False
            if after!=before.rsplit('/',1)[0]+'/archive/'+before.rsplit('/',1)[1]:
                return False
        return True

    def needs_base(self,path,revision):
        ref=f'origin/{self.base}'
        if self.git('rev-parse',ref,cwd=path)!=revision:
            self.git('fetch','origin',self.base,cwd=path)
            if self.git('rev-parse',ref,cwd=path)!=revision:
                raise GitError('base가 다시 변경되어 다음 관측에서 확인합니다.')
        ancestor=self.git('merge-base','HEAD',revision,cwd=path)
        if ancestor==revision or self.archive_only(ancestor,revision,cwd=path):
            return False
        # 명시된 검증 범위 밖이며 후보가 건드리지 않은 안내 문서만 제외한다.
        names=set(self.git('diff','--name-only','-z','--no-renames',ancestor,revision,cwd=path).strip('\0').split('\0'))
        if not names <= {'README.md','docs/FUTURE_IDEAS.md'}:
            return True
        manifest=Path(path)/'scripts/verify.json'
        try:
            values=json.loads(manifest.read_text(encoding='utf-8'))
        except (OSError,ValueError):
            return True
        inputs=values.get('inputs') if isinstance(values,dict) and values.get('version')==2 else None
        if not isinstance(inputs,list) or not inputs:
            return True
        for item in inputs:
            if not isinstance(item,str) or not re.fullmatch(r'[\w./-]+',item) or '..' in item or item.startswith('/'):
                return True
            if any(Path(name).is_relative_to(item) for name in names):
                return True
        return bool(self.git('diff','--name-only',ancestor,'HEAD','--',*sorted(names),cwd=path))

    def empty_candidate(self,path,revision):
        return self.archive_only('HEAD',revision,cwd=path)

    def merge(self,path,branch,target):
        self.validate_workspace(path,branch)
        if self.dirty(path):
            raise GitError('미커밋 변경을 보존합니다. Merge 전에 Checkpoint가 필요합니다.')
        result = command(['git','merge','--no-edit','--no-overwrite-ignore','--',target],cwd=path,check=False)
        if result.returncode:
            if self.git('diff','--name-only','--diff-filter=U',cwd=path):
                raise MergeConflict('양쪽 변경을 보존하며 충돌을 교정해야 합니다.')
            raise GitError(result.stderr.strip() or result.stdout.strip())
        return self.head(path)

    def commit(self,path,branch,message):
        self.validate_workspace(path,branch)
        unmerged=self.git('diff','--name-only','--diff-filter=U','-z',cwd=path).split('\0')
        unmerged=[item for item in unmerged if item]
        if unmerged and command(['git','diff','--check','--',*unmerged],cwd=path,check=False).returncode:
            raise MergeConflict('Merge 충돌 표식이나 Git 교정 지적이 남아 있습니다.')
        self.git('add','--all',cwd=path)
        merging = Path(self.git('rev-parse','--git-path','MERGE_HEAD',cwd=path))
        if not merging.is_absolute():
            merging = Path(path)/merging
        if self.git('diff','--cached','--name-only',cwd=path) or merging.exists():
            self.git('commit','-m',message,cwd=path)
        return self.head(path)

    def publish(self,path,branch,*,published=False,authorize=None):
        self.validate_workspace(path,branch)
        if self.dirty(path):
            raise GitError('미커밋 작업을 게시 성공으로 처리할 수 없습니다.')
        candidate = self.head(path)
        protected=('docs/changes',) if branch.startswith('loop-manager/T-') else DESIGN_PATHS
        if branch!=self.base and self.git('diff','--name-only',f'origin/{self.base}...{candidate}',
                                          '--',*protected,cwd=path):
            raise GitError('확정 설계 문서 변경을 발견했습니다. 작업물을 보존하고 게시를 중단합니다.')
        key = f'push:{self.repo}:{branch}:{candidate}'
        with self.store.transaction() as db:
            db.execute('INSERT INTO external_jobs(job_key,repo,kind,target,expected_input) VALUES(?,?,?,?,?) '
                       'ON CONFLICT DO NOTHING',(key,self.repo,'push',branch,candidate))
        remote = self.remote_head(branch)
        if published and remote is None:
            raise RemoteDeleted('기존 원격 브랜치가 삭제됐습니다. 작업물을 보존합니다.')
        if remote != candidate:
            if remote:
                self.git('fetch','origin',f'refs/heads/{branch}:refs/remotes/origin/{branch}',cwd=path)
                if command(['git','merge-base','--is-ancestor',remote,candidate],cwd=path,check=False).returncode:
                    if branch==self.base:
                        raise GitError('base가 전진했습니다. 보관 대상만 다시 확인합니다.')
                    self.merge(path,branch,f'origin/{branch}')
                    # Merge가 후보를 바꾸면 이전 Verify·Review를 재사용할 수 없다.
                    raise GitError('원격 사용자 변경을 Merge했습니다. 변경된 후보를 다시 검증합니다.')
            self.check_owner()
            if authorize:
                authorize()
            command(['git','push','origin',f'{candidate}:refs/heads/{branch}'],cwd=path)
        if self.remote_head(branch) != candidate:
            raise GitError('원격 게시 결과가 아직 일치하지 않습니다.')
        with self.store.transaction() as db:
            if re.fullmatch(r'loop-manager/T-[0-9]{3,}',branch):
                db.execute('UPDATE task_runs SET published=1 WHERE repo=? AND task_id=?',(self.repo,branch.rsplit('/',1)[-1]))
            db.execute("DELETE FROM external_jobs WHERE repo=? AND kind='push' AND target=?",(self.repo,branch))
        return candidate

    def ignored_fingerprint(self,path):
        names=self.git('ls-files','--others','--ignored','--exclude-standard','-z',cwd=path)
        if not names:
            return ''
        root=Path(path).resolve()
        digest=hashlib.sha256()
        for name in names.rstrip('\0').split('\0'):
            file=root/name
            info=file.lstat()
            if (not stat.S_ISREG(info.st_mode) or file.resolve()!=file
                    or not file.is_relative_to(root) or '..' in file.parts):
                return None
            # 생성 시점만으로 개인 설정·키 파일의 소유권을 추정하지 않는다.
            if not {'build','dist','target','out','bin','obj','cache','.cache','.gradle','node_modules',
                    '__pycache__','.pytest_cache','.mypy_cache','.ruff_cache'}.intersection(Path(name).parts[:-1]):
                return None
            digest.update(repr((name,info.st_ino,info.st_size,info.st_mtime_ns,info.st_ctime_ns)).encode())
        return digest.hexdigest()

    def generated_only(self,path,branch):
        actual=self.ignored_fingerprint(path)
        return actual=='' or bool(actual and self.store.rows(
            "SELECT 1 FROM external_jobs WHERE repo=? AND kind='generated' AND target=? AND expected_input=? AND remote_result=?",
            (self.repo,branch,str(path),actual)))

    @contextmanager
    def track_generated(self,plan):
        path,branch=plan['worktree'],plan['branch']
        try:
            track=not plan.get('manual_mode') and self.generated_only(path,branch)
        except (OSError,GitError):
            track=False
        yield
        if track:
            try:
                digest=self.ignored_fingerprint(path)
            except (OSError,GitError):
                return
            if digest:
                with self.store.transaction() as db:
                    db.execute("INSERT OR REPLACE INTO external_jobs(job_key,repo,kind,target,expected_input,remote_result,state) "
                               "VALUES(?,?,'generated',?,?,?,'OBSERVED')",
                               (f'generated:{self.repo}:{branch}',self.repo,branch,str(path),digest))

    def cleanup(self,path,branch,*,merged_head=None):
        if Path(path).is_symlink() or Path(path).resolve().parent!=(self.state_dir/'workspaces'/self.identity):
            return False
        path = self.validate_workspace(path,branch)
        if not (path/'.git').is_dir() or (path/'.git').resolve()!=path/'.git':
            return False
        if self.dirty(path) or self.git('diff','--name-only','--diff-filter=U',cwd=path):
            return False
        head=self.head(path)
        if head!=merged_head:
            remote = self.remote_head(branch)
            target=branch if remote else self.base
            if remote is None:
                remote=self.remote_head(self.base)
            if remote is None:
                return False
            self.git('fetch','origin',f'refs/heads/{target}:refs/remotes/origin/{target}',cwd=path)
            if command(['git','merge-base','--is-ancestor',head,remote],cwd=path,check=False).returncode:
                return False
        if self.git('rev-list','-1','--all','--not','--remotes',head,cwd=path):
            return False
        if not self.generated_only(path,branch) or self.head(path)!=head or self.dirty(path):
            return False
        if any((path/'.git'/name).exists() for name in ('MERGE_HEAD','rebase-merge','rebase-apply','index.lock','refs/stash','worktrees')):
            return False
        remove_checkout(path)
        return True

    def defer_cleanup(self,path,branch):
        key=f'cleanup:{self.repo}:'+hashlib.sha256(str(path).encode()).hexdigest()
        try:
            done=not Path(path).exists() or self.cleanup(path,branch)
        except (OSError,RuntimeError):
            done=False
        with self.store.transaction() as db:
            if done:
                db.execute('DELETE FROM external_jobs WHERE job_key=?',(key,))
            else:
                db.execute('INSERT INTO external_jobs(job_key,repo,kind,target,expected_input,remote_result) '
                           'VALUES(?,?,?,?,?,?) ON CONFLICT DO NOTHING',(key,self.repo,'cleanup',branch,branch,str(path)))
        return done


MANAGED_START = '<!-- loop-manager:start -->'
MANAGED_END = '<!-- loop-manager:end -->'


def managed_body(existing, content):
    block = f'{MANAGED_START}\n{content}\n{MANAGED_END}'
    if MANAGED_START in existing or MANAGED_END in existing:
        if existing.count(MANAGED_START)!=1 or existing.count(MANAGED_END)!=1:
            raise ValueError('PR 관리 영역 구분자가 모호합니다.')
        start,end = existing.index(MANAGED_START),existing.index(MANAGED_END)+len(MANAGED_END)
        if end < start+len(MANAGED_START)+len(MANAGED_END):
            raise ValueError('PR 관리 영역 순서가 잘못됐습니다.')
        return existing[:start]+block+existing[end:]
    return (existing.rstrip()+'\n\n' if existing.strip() else '')+block


class GitHub:
    def __init__(self, repo):
        self.repo = repo
        self.check_owner = None
        self.comment_versions = {}

    def api(self,path,*,method='GET',payload=None):
        if method!='GET' and self.check_owner:
            self.check_owner()
        argv = ['gh','api',path,'--method',method]
        if payload is not None:
            argv += ['--input','-']
        raw = command(argv,data=json.dumps(payload) if payload is not None else None).stdout
        return json.loads(raw) if raw.strip() else None

    def pulls(self):
        result,page = [],1
        while True:
            batch = self.api(f'repos/{self.repo}/pulls?state=all&per_page=100&page={page}')
            if not isinstance(batch,list) or any(not isinstance(pull,dict) for pull in batch):
                raise GitError('PR 목록 응답을 확인할 수 없습니다.')
            result.extend(batch)
            if len(batch)<100:
                return result
            page += 1

    def pull(self,number):
        return self.api(f'repos/{self.repo}/pulls/{number}')

    def ensure_pull(self,branch,base,title,body,*,draft=False,expected_head=None):
        from loop_manager_internal.execution.validation_feedback import redact_secrets
        body = redact_secrets(body)
        title = redact_secrets(title)
        existing = [item for item in self.pulls() if item['head']['ref']==branch
                    and item['head']['repo'] and item['head']['repo']['full_name'].casefold()==self.repo.casefold()]
        opened = [item for item in existing if item['state']=='open']
        if len(opened)>1:
            raise GitError('같은 작업 브랜치의 열린 PR이 여러 개입니다.')
        if not opened:
            if existing:
                raise GitError('기존에 닫힌 PR을 자동으로 재생성하지 않습니다.')
            return self.api(f'repos/{self.repo}/pulls',method='POST',
                            payload={'head':branch,'base':base,'title':title,'body':managed_body('',body),'draft':draft})
        current = self.pull(opened[0]['number'])
        if current.get('base',{}).get('ref',base)!=base:
            raise GitError('기존 PR의 base가 등록 base와 다릅니다. 사용자 PR을 보존합니다.')
        if expected_head and (current['head']['sha']!=expected_head or current['state']!='open'):
            raise GitError('PR 후보 변경. 사용자 편집을 보존합니다.')
        updated = managed_body(current.get('body') or '',body)
        if updated != (current.get('body') or ''):
            current = self.api(f'repos/{self.repo}/pulls/{current["number"]}',method='PATCH',payload={'body':updated})
        if current['draft'] != draft:
            self.set_draft(current,draft)
            current = self.pull(current['number'])
        return current

    def set_draft(self,pull,draft):
        operation = 'convertPullRequestToDraft' if draft else 'markPullRequestReadyForReview'
        return self.api('graphql',method='POST',payload={
            'query':f'mutation($id:ID!){{{operation}(input:{{pullRequestId:$id}}){{pullRequest{{id}}}}}}',
            'variables':{'id':pull['node_id']}})

    def update_usage(self,number,usage):
        from loop_manager_internal.execution.validation_feedback import redact_secrets
        usage=redact_secrets(usage)
        current=self.pull(number)
        body=current.get('body') or ''
        start,end='<!-- loop-manager:usage -->','<!-- loop-manager:usage-end -->'
        if MANAGED_START not in body or MANAGED_END not in body:
            raise GitError('사용량을 갱신할 Manager 본문 영역이 없습니다.')
        left,right=body.index(MANAGED_START)+len(MANAGED_START),body.index(MANAGED_END)
        managed=body[left:right]
        if managed.count(start)!=1 or managed.count(end)!=1:
            raise GitError('사용량 영역을 확인할 수 없어 호출 원본을 보존합니다.')
        updated=managed[:managed.index(start)]+usage+managed[managed.index(end)+len(end):]
        result=body[:left]+updated+body[right:]
        if result!=body:
            self.api(f'repos/{self.repo}/pulls/{number}',method='PATCH',payload={'body':result})

    def close(self,pull,expected_head,expected_base=None):
        current = self.pull(pull['number'])
        if current['head']['sha'] != expected_head:
            raise GitError('PR 사용자 변경이 있어 Close 판단을 다시 확인해야 합니다.')
        if expected_base and current['base']['sha']!=expected_base:
            raise GitError('PR base가 바뀌어 Close 판단을 다시 확인해야 합니다.')
        if current['merged_at']:
            raise GitError('이미 Merge된 PR을 Close하지 않습니다.')
        if current['state']=='closed':
            return current
        return self.api(f'repos/{self.repo}/pulls/{pull["number"]}',method='PATCH',payload={'state':'closed'})
