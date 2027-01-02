"""Local stage execution in a Manager-owned checkout."""
import hashlib
import json
from pathlib import Path
import platform
import re
from tempfile import TemporaryDirectory

from loop_manager_internal.agents.runner import Agent,CallGuard
from loop_manager_internal.application.final_review import validate
from loop_manager_internal.catalog.workflow import rules
from loop_manager_internal.execution.validation import verify_command,verify
from loop_manager_internal.execution.validation_feedback import redact_secrets
from loop_manager_internal.execution.verify_process import VerifyTerminationUncertain
from loop_manager_internal.git import implementation,completion
from loop_manager_internal.git.repository import Repository,GitHub,GitError,MergeConflict,command
from loop_manager_internal.storage.state import Store,packed


def capabilities(settings):
    def values(key,default):
        return settings.values.get('node',key,fallback=default).replace(',',' ').split()
    return dict(os=platform.system().lower(),tools=values('tools',''),slots=settings.max_ai,
                providers=values('providers','codex claude'),roles=values('roles','worker reviewer verify archive'))


ENTRY={'scripts/verify.json','scripts/verify.ps1','scripts/verify.sh'}


def permissions(changed,deleted,implementation_text,spec):
    if any(p in ('docs','docs/changes') or p.startswith('docs/changes/') for p in changed):
        raise GitError('변경 문서는 base에서만 수정하세요. docs/changes 작업물을 보존합니다.')
    if 'scripts' in changed:
        raise GitError('USER_DECISION: Verify 디렉터리 교체 금지')
    for path in ENTRY.intersection(changed):
        if not re.search(r'(?<![\w/.-])'+re.escape(path)+r'(?![\w/.-])',implementation_text):
            raise GitError('USER_DECISION: Task Implementation에 변경 근거 필요 '+path)
    for path in deleted:
        if path.startswith('docs/domains/'):
            if not any(path in source and re.search(r'분리|통합|삭제|split|merge|delete|remove',source,re.I)
                       for source in (implementation_text,spec)):
                raise GitError('USER_DECISION: Domain 구조 변경 근거 필요 '+path)


def review_files(folder,path,base,head,changes,evidence):
    root=Path(folder)
    index=[]
    for i,name in enumerate(sorted(changes)):
        index.append(f'{i} {name}')
        diff=command(['git','--literal-pathspecs','diff','--no-ext-diff','--no-renames',
                      base,head,'--',name],cwd=path,data=b'')
        (root/f'{i}.diff').write_bytes(diff.stdout)
        if command(['git','cat-file','-e',base+':'+name],cwd=path,check=False).returncode==0:
            (root/f'{i}.before').write_bytes(command(['git','show',base+':'+name],cwd=path,data=b'').stdout)
    (root/'files.txt').write_text('\n'.join(index),encoding='utf8')
    (root/'verify.txt').write_text(evidence,encoding='utf8')


def execute(task,state,root,settings,authorized):
    store=Store(Path(state)/'loop-manager.db')
    repo,target,stage=task['repo'],task['target_id'],task['stage']
    key=(repo,target)
    project=store.rows('SELECT * FROM projects WHERE repo=?',(repo,))[0]
    base=project['observed_base_sha']
    git=Repository(project,state,store)
    timeout=project['verify_timeout_seconds'] or settings.verify_timeout

    def check():
        if not authorized() or store.paused(repo):
            raise GitError('실행 권한 만료')
        if git.remote_head(git.base)!=base:
            raise GitError('base 변경 확인 필요')

    check()
    if target.startswith('R-'):
        review=store.rows("SELECT * FROM requirement_reviews JOIN requirements USING(repo,requirement_id) "
                          "WHERE repo=? AND requirement_id=?",key)[0]
        with completion.detached(git,base) as path:
            shared,_=completion.verification_input(git,base,timeout)
            if shared!=review['command'] or git.head(path)!=base or git.dirty(path):
                raise GitError('검토 입력 불일치')
            if stage=='archive':
                validate(json.loads(review['criteria']),review['verdict'],json.loads(review['ac_evidence']))
                if review['verdict']!='SATISFIED':
                    raise GitError('보관 판정 누락')
                commit=completion.publish(git,path,base,review,check)
                return dict(outcome='pass',evidence=commit)
            if stage=='base_verify':
                definition=verify_command(path,timeout)
                definition.environment.update(LOOP_VERIFY_HEAD_SHA=base)
                passed,evidence=verify(definition)
                check()
                if git.dirty(path) or git.head(path)!=base:
                    raise GitError('Verify 중 base 변경')
                return dict(outcome='pass' if passed else 'blocked',evidence=redact_secrets(evidence),
                            command=shared,tree=git.git('rev-parse',base+'^{tree}'))
            agent=Agent(store,state,root,settings)
            agent.before_call=check
            prompt=(f"Requirement 최종 검토 {review['source_path']} base {base} "
                    f"공통 Verify 통과 {review['verified_sha']} 명령 지문 {shared}\n"
                    f"AC 목록 {review['criteria']}과 Spec, 구현, 테스트, 현재 제품 문서를 대조하세요.")
            reply=agent.call(project,target,'final_review',path,prompt,generation=task['generation'],
                             guard=CallGuard(repo,target,stage,task['generation'],task['input_fingerprint']))
            if reply.kind!='SUCCESS':
                raise GitError(f'{reply.kind}: {reply.message}')
            check()
            if git.dirty(path) or git.head(path)!=base:
                raise GitError('최종 검토 중 변경')
            items=reply.decision.get('ac')
            validate(json.loads(review['criteria']),reply.decision['result'],items)
            items=[dict(id=i['id'],result=i['result'],evidence=redact_secrets(i['evidence'])) for i in items]
            return dict(outcome='pass',verdict=reply.decision['result'],ac=items,
                        archived='/archive/' in review['source_path'],evidence=redact_secrets(reply.decision['evidence']))
    row=store.task(*key)
    branch=row['branch']
    info=json.loads(row['worker_result'] or '{}')
    remote=git.remote_head(branch)
    if stage not in ('worker','verify','reviewer','publish'):
        raise GitError('지원하지 않는 단계')
    if row['manual_mode']=='SUBMITTED' and not remote:
        raise GitError('수동 제출 브랜치 Push 필요')
    if remote and not (row['manual_mode'] or row['published'] or row['pr_url'] or info.get('remote')):
        raise GitError('소유 미확인 원격 브랜치를 보존합니다.')
    git.register_roles('executor')
    def reserve(path):
        with store.transaction() as db:
            db.execute("UPDATE task_runs SET worktree=?,worktree_root=?,repo_path=?,cache_root=? "
                       "WHERE repo=? AND task_id=? AND generation=?",
                       (str(path),str(path.parent),str(git.mirror),str(git.mirror.parent),*key,task['generation']))
    path=git.prepare(branch,saved_path=row['worktree'],published=bool(row['published']),on_reserved=reserve)
    def run(*args):
        return git.git(*args,cwd=path)

    def clean(head):
        git.validate_workspace(path,branch)
        if git.dirty(path) or git.head(path)!=head or run('write-tree')!=run('rev-parse',head+'^{tree}'):
            raise GitError('후보 또는 작업 공간 변경. 작업물을 보존합니다.')

    source=row['source_path']
    text=git.git('show',base+':'+source)
    policy=rules.parse_document(source,text)['implementation']
    folder=source.rsplit('/tasks/',1)[0]
    spec_path=folder+'/spec.md'
    spec=git.git('show',base+':'+spec_path) if info['basis'][2] else ''
    requirement=git.git('show',base+':'+folder+'/requirement.md')
    prompt=f"{row['title']} ({source})\n{requirement}\n{spec}\n{text}"
    agent=Agent(store,state,root,settings)
    agent.before_call=check

    def call(role,message,recheck=None):
        reply=agent.call(project,target,role,path,message,generation=task['generation'],
                         complexity=row['complexity'],risk=row['risk'],recheck=recheck,require_session=role=='worker')
        if reply.kind!='SUCCESS':
            raise GitError(f'{reply.kind}: {reply.message}')
        verdict=reply.decision['result']
        if verdict not in ('CANDIDATE','PASS','FAIL'):
            raise GitError(verdict+': '+reply.decision['evidence'])
        return reply

    def changes(head):
        args=('diff','--name-only','--no-renames','-z')
        names=set(filter(None,run(*args,base+'...'+head).split('\0')))
        deleted=set(run(*args,'--diff-filter=D',base+'...'+head).split('\0'))
        permissions(names,deleted,policy,spec)
        if not names:
            raise GitError('USER_DECISION: 빈 PR은 게시하지 않습니다.')
        return names

    head=git.head(path)
    if stage in ('worker','verify'):
        if stage=='verify':
            clean(row['candidate_sha'] or head)
        if remote:
            git.synchronize_head(path,branch)
            if git.remote_head(branch)!=remote:
                raise GitError('원격 작업 브랜치 변경')
        run('fetch','origin','refs/heads/'+git.base+':refs/remotes/origin/'+git.base)
        try:
            if run('merge-base',base,'HEAD')!=base:
                git.merge(path,branch,base)
        except MergeConflict:
            if stage!='worker':
                raise
            prompt+='\n충돌 해결 시 양쪽 변경을 보존하세요.'
        head=git.head(path)
        info['remote']=remote
    else:
        if remote!=info.get('remote'):
            raise GitError('원격 작업 브랜치 변경')
        clean(row['candidate_sha'])

    if stage=='worker':
        if not any(p in policy for p in ENTRY):
            verify_command(path,timeout)
        notes=store.rows("SELECT * FROM external_jobs WHERE repo=? AND target=? AND kind='correction' "
                         "AND expected_input=? AND state='PENDING'",(*key,remote))
        prompt+='\n'+(row['last_error'] or '')+'\n'+'\n'.join(n['remote_result'] for n in notes)
        reply=call('worker',prompt)
        if not info.get('rechecked') and not row['manual_mode']:
            if not reply.worker_call:
                raise GitError('최초 후보 세션 누락')
            reply=call('worker','같은 Task의 최초 후보를 재점검하고 누락을 교정하세요.\n'+prompt,reply.worker_call)
            info['rechecked']=True
        check()
        head=git.commit(path,branch,row['title'])
        info['summary']=redact_secrets(reply.decision['evidence']+'\n'+reply.decision['tests'])
        if row['last_error'] and ' 교정:' in row['last_error'] and run('rev-parse','HEAD^{tree}')==row['candidate_tree_sha']:
            raise GitError('변경 없는 교정. Verify를 반복하지 않습니다.')

    clean(head)
    names=changes(head)
    tree=run('rev-parse',head+'^{tree}')
    if stage in ('worker','verify'):
        info['domains']={}
        for name in names:
            if name.startswith('docs/domains/') and name.endswith('.md'):
                prior=git.git('--literal-pathspecs','ls-tree','-z',base,'--',name)
                content=command(['git','show',base+':'+name],cwd=path).stdout if prior else None
                info['domains'][name]=hashlib.sha256(content.encode()).hexdigest() if prior else None
    if stage=='worker':
        return dict(outcome='pass',candidate_sha=head,evidence=info['summary'],tree=tree,context=info,
                    notes=[n['job_key'] for n in notes])

    if stage=='verify':
        definition=verify_command(path,timeout)
        definition.environment.update(LOOP_VERIFY_HEAD_SHA=head)
        previous=row['candidate_sha']
        light=False
        if row['last_error']=='공통 문서 변경' and previous and previous==remote and row['verified_base_sha']:
            delta=run('diff','--name-only','-z',previous,head).split('\0')
            light=all(not p or p in ('docs/PRODUCT.md','docs/ARCHITECTURE.md')
                      or p.startswith('docs/domains/') for p in delta)
        check()
        shared,relevant=completion.verification_input(git,head,timeout,cwd=path)
        if light and not any(relevant(p) for p in delta if p) and definition.fingerprint==info.get('verified_command'):
            evidence='공통 문서 경량 재확인. 이전 Verify 통과 '+previous
            passed=True
        else:
            passed,evidence=verify(definition)
        clean(head)
        check()
        if passed:
            info['verified_command']=definition.fingerprint
        defect=re.search(r'FAIL(?:ED|URE)?\b|AssertionError|error TS\d+|test[s]? failed|테스트 실패',evidence,re.I)
        outcome='pass' if passed else 'fail' if defect and 'timeout=True' not in evidence else 'blocked'
        return dict(outcome=outcome,evidence=evidence,tree=tree,command=definition.fingerprint,
                    verified_head=head,context=info,shared_command=shared)

    def receipt(role):
        return store.rows("SELECT evidence FROM validation_receipts WHERE repo=? AND target_id=? AND stage=? "
                          "AND success=1 ORDER BY generation DESC LIMIT 1",(*key,role))[0]['evidence']
    verified=receipt('verify')
    if stage=='reviewer':
        with TemporaryDirectory(dir=state) as folder:
            failures=store.rows("SELECT stage,evidence FROM validation_receipts WHERE repo=? AND target_id=? "
                                "AND success=0 ORDER BY generation DESC LIMIT 5",key)
            review_files(folder,path,base,head,names,verified)
            (Path(folder)/'failures.json').write_text(packed(failures),encoding='utf8')
            reply=call('reviewer',prompt+f'\nbase {base} 후보 {head}\n검토 자료 {folder}\n'+verified)
            clean(head)
            check()
            return dict(outcome=reply.decision['result'].lower(),tree=tree,
                        evidence=redact_secrets(reply.decision['evidence']))

    def authorize():
        git.check_owner()
        check()
        clean(head)
        if git.remote_head(branch)!=remote:
            raise GitError('Push 직전 원격 HEAD 변경')
    authorize()
    git.publish(path,branch,published=bool(row['published']),authorize=authorize)
    remote=head
    github=GitHub(repo)
    github.check_owner=authorize
    body='\n\n'.join([implementation.metadata(row['requirement_id'],target,head),
                     '## 변경 및 관련 테스트\n'+info.get('summary','수동 제출'),
                     '## 필수 Verify\n'+verified,'## 검토 및 한계\n'+receipt('reviewer'),
                     implementation.usage_body(store,repo,target)])
    authorize()
    pull=github.ensure_pull(branch,git.base,row['title'],body,expected_head=head)
    authorize()
    implementation.check_publication(pull,repo,git.base,row['requirement_id'],target,head)
    return dict(outcome='pass',evidence=pull['html_url'],pull=pull)


def invoke(executor,task,state,root,settings,authorized):
    try:
        return executor(task,state,root,settings,authorized)
    except VerifyTerminationUncertain:
        raise
    except Exception as exc:
        return dict(outcome='blocked',evidence=redact_secrets(str(exc)) or type(exc).__name__)
