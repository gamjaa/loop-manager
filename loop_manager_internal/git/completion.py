"""First-parent evidence from the existing bare repository."""
from contextlib import contextmanager
import fnmatch
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory

from loop_manager_internal.git.repository import GitError
from loop_manager_internal.storage.state import packed


SHA=r'(?:[0-9a-f]{40}|[0-9a-f]{64})'


def verification_input(git,revision,timeout,*,cwd=None):
    entries={}
    for entry in git.git('ls-tree','-rz',revision,'--','scripts',cwd=cwd).split('\0'):
        if entry:
            header,path=entry.split('\t',1)
            entries[path]=header
    manifest='scripts/verify.json'
    values=json.loads(git.git('show',revision+':'+manifest,cwd=cwd)) if manifest in entries else {}
    if not isinstance(values,dict):
        raise ValueError('Verify manifest 오류')
    patterns=values.get('inputs',[]) if values.get('version')==2 else []
    if not isinstance(patterns,list) or any(not isinstance(p,str) or not p or Path(p).is_absolute()
                                            or '..' in Path(p).parts for p in patterns):
        raise ValueError('Verify inputs 목록 오류')
    commands=values.get('commands',{}) if values.get('version')==2 else {}
    args=commands.get('windows' if os.name=='nt' else 'posix',[]) if isinstance(commands,dict) else None
    if not isinstance(args,list) or not all(isinstance(a,str) for a in args):
        raise ValueError('Verify command 오류')
    patterns=[Path(p).as_posix() for p in patterns]

    def relevant(path):
        if (not path.endswith('.md') and not path.startswith('docs/changes/')) or path.startswith('scripts/'):
            return True
        if any(path in arg or path.rsplit('/',1)[-1] in arg for arg in args):
            return True
        parts=path.split('/')
        return any(pattern in ('.','./') or fnmatch.fnmatchcase('/'.join(parts[:i]),pattern)
                   or fnmatch.fnmatchcase('/'.join(parts[:i]),pattern.replace('**/',''))
                   for pattern in patterns for i in range(1,len(parts)+1))
    env={k:os.environ.get(k) for k in ('PATH','PYTHONPATH','JAVA_HOME','NODE_OPTIONS','LANG','TZ','CI')}
    fingerprint=hashlib.sha256(packed([os.name,sys.executable,sys.version,timeout,env,values,
        {p:v for p,v in entries.items() if p.startswith('scripts/verify')}]).encode()).hexdigest()
    return fingerprint,relevant


def reusable(git,old,base,relevant):
    if old==base:
        return True
    if git.git('merge-base',old,base,check=False)!=old:
        return False
    paths=git.git('diff','--no-renames','--name-only','-z',old,base)
    return not any(relevant(p) for p in paths.split('\0') if p)


def verified_merge(git,run,merged,tree_sha,relevant):
    if tree_sha==run['verified_tree']:
        return True
    base,head=run['verified_base_sha'],run['verified_candidate']
    if not base or git.git('rev-parse','--verify',head+'^{tree}',check=False)!=run['verified_tree']:
        return False
    parent=git.git('rev-parse',merged+'^1',check=False)
    if not parent or not reusable(git,base,parent,relevant):
        return False
    args=('diff','--raw','--no-abbrev','--no-renames','-z')
    return git.git(*args,base,head)==git.git(*args,parent,merged)


def tree(git,revision,folder):
    return git.git('rev-parse','--verify',revision+':'+folder,check=False)


def move(git,commit):
    parents=git.git('show','-s','--format=%P',commit).split()
    if len(parents)!=1:
        return None
    parent=parents[0]
    changes=git.git('diff','--no-renames','--name-status','-z',parent,commit).split('\0')[:-1]
    if not changes:
        return None
    path=changes[1].removeprefix('docs/changes/archive/').removeprefix('docs/changes/')
    folder=path.split('/')[0]
    if not re.fullmatch(r'\[R-\d{3,}\] .+',folder):
        return None
    before='docs/changes/'+folder
    after='docs/changes/archive/'+folder
    if any(status not in ('A','D') or not p.startswith((before if status=='D' else after)+'/')
           for status,p in zip(changes[::2],changes[1::2],strict=True)):
        return None
    oid=tree(git,parent,before)
    if (not oid or oid!=tree(git,commit,after) or tree(git,parent,after) or tree(git,commit,before)):
        return None
    return parent,before,oid


def archive_interval(git,old,new,folder):
    while new!=old:
        step=move(git,new)
        if not step or step[1]==folder:
            return False
        new=step[0]
    return True


def archive_proof(git,base,folder,rid,oid):
    commit=git.git('--literal-pathspecs','log','--first-parent','-1','--format=%H',base,'--',folder)
    if not commit:
        return None
    message=git.git('show','-s','--format=%(trailers:only)',commit)
    match=re.fullmatch(rf'R-ID: {rid}\nReviewed-Base: ({SHA})\nRequirement-Tree: {oid}\nVerdict: SATISFIED',message)
    if not match:
        return None
    original=folder.replace('/archive/','/',1)
    step=move(git,commit)
    if (step and step[1:]==(original,oid) and archive_interval(git,match[1],step[0],original)
            and tree(git,match[1],original)==oid):
        return commit


@contextmanager
def detached(git,base):
    with TemporaryDirectory(dir=git.state_dir) as temp:
        path=Path(temp)/'checkout'
        git.git('worktree','add','--detach',str(path),base)
        try:
            yield path
        finally:
            git.git('worktree','remove','--force',str(path))


def publish(git,path,base,review,check):
    folder=review['source_path'].rsplit('/',1)[0]
    rid=review['requirement_id']
    oid=review['bundle_tree']
    reviewed=review['base_sha']
    if tree(git,base,folder)!=oid or not archive_interval(git,reviewed,base,folder):
        raise GitError('검토 입력 변경')
    git.register_roles('executor')
    (path/'docs/changes/archive').mkdir(exist_ok=True)
    git.git('--literal-pathspecs','mv','--',folder,'docs/changes/archive/',cwd=path)
    message=(f'Archive {rid}\n\nR-ID: {rid}\nReviewed-Base: {reviewed}\n'
             f'Requirement-Tree: {oid}\nVerdict: SATISFIED')
    git.git('-c','user.name=Loop Manager','-c','user.email=loop-manager@users.noreply.github.com',
            'commit','-m',message,cwd=path)
    commit=git.head(path)
    if archive_proof(git,commit,folder.replace('changes/','changes/archive/',1),rid,oid)!=commit:
        raise GitError('순수 보관 이동 불일치')
    git.check_owner()
    check()
    git.git('push','origin',commit+':refs/heads/'+git.base,cwd=path)
    return commit
