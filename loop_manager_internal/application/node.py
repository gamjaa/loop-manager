"""Node-local checkout, session and process state. Only Git carries source changes."""
import hashlib
from pathlib import Path
import time

from loop_manager_internal.application.coordinator import Coordinator,overlap_message
from loop_manager_internal.application.completion import archive,running
from loop_manager_internal.git.repository import Repository, GitError, MergeConflict, DESIGN_PATHS, github_repository
from loop_manager_internal.planning.proposals import proposal
from loop_manager_internal.storage.state import Store, StateError, packed
from loop_manager_internal.execution.validation_feedback import bounded_diagnostic
from loop_manager_internal.execution.processes import VerifyTerminationUncertain


TABLES = ('projects','requirement_states','exec_plans','exec_plan_runs','managed_prs',
          'validation_receipts','exec_plan_tombstones')


def inputs(store,repo):
    rows={table:store.rows(f'SELECT * FROM {table} WHERE repo=?',(repo,)) for table in TABLES}
    rows['projects'][0]['path']='.'
    for row in rows['exec_plan_runs']:
        row.update(worktree=None,process_pid=None,process_identity=None,worker_result=None)
    return rows


def prepare_cache(store,task):
    # Keep sessions and unpublished work local across consecutive stages.
    repo,scope=task['repo'],task['scope']
    if running(store,repo,scope):
        raise StateError('이전 호출의 종료를 확인할 수 없습니다.')
    saved=store.rows('SELECT worktree,generation FROM exec_plan_runs WHERE repo=? AND plan_id=?',(repo,scope))
    with store.transaction() as db:
        if saved and saved[0]['generation']+1!=task['generation']:
            # A reassigned Node must never publish an abandoned workspace.
            saved=[]
            db.execute("DELETE FROM external_jobs WHERE repo=? AND target=? AND kind='recheck'",(repo,scope))
            db.execute('UPDATE agent_calls SET session_id=NULL WHERE repo=? AND scope=?',(repo,scope))
        for table in reversed(TABLES):
            if table!='projects':
                db.execute(f'DELETE FROM {table} WHERE repo=?',(repo,))
        for table in TABLES:
            columns=[r['name'] for r in db.execute(f'PRAGMA table_info({table})')]
            for row in task['inputs'][table]:
                if row['repo']!=repo:
                    raise ValueError('프로젝트 불일치')
                if table=='exec_plan_runs' and saved and row['plan_id']==scope:
                    row['worktree']=saved[0]['worktree']
                db.execute(f'INSERT OR REPLACE INTO {table} VALUES({",".join("?" for _ in columns)})',
                           [row[key] for key in columns])


def execute(task,state,root,settings,authorized):
    repo,scope,role=task['repo'],task['scope'],task['role']
    directory=state/'execution'/hashlib.sha256(packed([repo,scope]).encode()).hexdigest()
    store=Store(directory/'local.db')
    store.initialize()
    started=time.time()
    result={}
    try:
        prepare_cache(store,task)
        project=store.rows('SELECT * FROM projects')[0]
        if github_repository(project['remote_url'])!=repo:
            raise ValueError('등록 원격 확인 필요')
        repository=Repository(project,directory,store)
        def check():
            if not authorized():
                raise StateError('실행 권한 만료')
        repository.check_owner=check
        c=Coordinator(store,directory,root,settings)
        c.agent.before_call=check
        c.repositories[repo]=repository
        c.github[repo]=None
        snapshot=repository.snapshot(repository.refresh())
        if snapshot.revision!=task['base']:
            raise GitError('base 변경으로 재배정 대기')
        c.catalogs[repo]=snapshot
        check()
        generation=task['generation']
        if role=='archive':
            kind='plan' if scope.startswith('G-') else 'requirement'
            docs=snapshot.plans if kind=='plan' else snapshot.requirements
            archive(store,repository,kind,scope,docs[scope]['document'],task['reason'])
        elif role=='planner':
            outcome=proposal(store,repository,None,c.agent,snapshot,scope,task['reason'],node_only=True)
            result['proposal']=outcome
        else:
            plan=store.plan(repo,scope)
            if role!='worker' and plan['worktree'] and Path(plan['worktree']).is_dir():
                saved=repository.validate_workspace(plan['worktree'],plan['branch'])
                if repository.dirty(saved) or repository.head(saved)!=repository.remote_head(plan['branch']):
                    plan['worktree']=None
            plan['worktree']=str(c.prepare_worker(repo,plan))
            path=plan['worktree']
            check()
            if role=='worker':
                outcome,message,sha=c.worker(repo,plan,generation,plan['input_fingerprint'])
                if sha and repository.remote_head(plan['branch'])!=sha:
                    raise GitError('미게시 변경 보존 중. 최신 base 통합 후 재시도합니다.')
                result.update(worker=[outcome,message,sha],head=sha)
            else:
                if repository.dirty(path):
                    raise MergeConflict('미게시 변경을 보존하며 교정 대기')
                if repository.git('diff','--name-only',f'origin/{repository.base}...HEAD','--',*DESIGN_PATHS,cwd=path):
                    raise GitError('확정 설계 변경이 있는 후보는 게시하지 않습니다.')
                sha=repository.head(path)
                if repository.empty_candidate(path,snapshot.revision) is True:
                    result.update(blocked=overlap_message(plan),head=repository.remote_head(plan['branch']))
                else:
                    if sha!=repository.remote_head(plan['branch']):
                        repository.publish(path,plan['branch'],published=True)
                    spec,value=c.candidate(repo,plan)
                    result.update(head=sha,fingerprint=value)
                    check()
                    if role=='verify':
                        result['verify']=c.verify(repo,plan,generation,spec)
                    elif value==plan['input_fingerprint'] and sha==plan['candidate_sha']:
                        response=c.reviewer(repo,plan,generation,value)
                        result['reviewer']=dict(kind=response.kind,message=response.message)
                        if response.kind=='SUCCESS':
                            result['reviewer']['decision']=response.decision
                    if repository.head(path)!=sha or repository.dirty(path) or c.candidate(repo,plan)[1]!=value:
                        raise GitError('실행 중 후보나 검증 입력 변경')
    except VerifyTerminationUncertain as exc:
        result={'error':bounded_diagnostic(str(exc)),'uncertain':True}
    except MergeConflict as exc:
        result={'correction':bounded_diagnostic(str(exc))}
    except (OSError,RuntimeError,ValueError) as exc:
        result={'error':bounded_diagnostic(str(exc))}
    result['calls']=store.rows('SELECT invocation_id,role,provider,model,instruction_hash,input_tokens,'
        'cache_read_tokens,cache_write_tokens,output_tokens,result,created_at FROM agent_calls '
        'WHERE created_at>=? AND result IS NOT NULL',(started,))
    result['uncertain']=result.get('uncertain',False) or running(store,repo,scope)
    return result
