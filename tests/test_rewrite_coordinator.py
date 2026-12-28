"""실제 Agent/Git 없이 단계 겹침·중단 결과·요청 최종 확정을 검증한다."""
from concurrent.futures import Future
from contextlib import nullcontext
from pathlib import Path
import json
from types import SimpleNamespace
import tempfile
import threading
import unittest
from unittest.mock import Mock,patch

from loop_manager_internal.agents.runner import Agent,AgentSuccess,AgentFailure,Recheck
from loop_manager_internal.agents.executors import PROFILES,Response
from loop_manager_internal.agents.agent_provider_usage import Usage
from loop_manager_internal.application.coordinator import Coordinator
from loop_manager_internal.catalog.observer import catalog,synchronize
from loop_manager_internal.storage.state import Store
from loop_manager_internal.planning.proposals import metadata
from loop_manager_internal.application.direct_commands import execute,build_parser
from loop_manager_internal.config.settings import Settings
from tests.support.rewrite_fixtures import requirement,plan


class CoordinatorTests(unittest.TestCase):
    def setUp(self):
        self.directory=tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root=Path(self.directory.name)
        self.store=Store(self.root/'loop-manager.db')
        self.store.initialize()
        self.store.register('owner/repo',self.root/'project','remote','main','codex')
        self.snapshot=catalog('base',[requirement(),plan(),plan('G-002')])
        synchronize(self.store,'owner/repo',self.snapshot)
        with self.store.transaction() as db:
            db.execute("UPDATE requirement_states SET last_planned_source_oid=source_oid,last_planned_base_sha='base'")
        self.settings=SimpleNamespace(max_ai=2,verify_timeout=10,telegram_token='',telegram_chat='')
        self.repository=Mock()
        self.repository.repo='owner/repo'
        self.repository.state_dir=self.root
        self.repository.project=self.store.rows('SELECT * FROM projects')[0]
        self.repository.refresh.return_value='base'
        self.repository.snapshot.return_value=self.snapshot
        self.repository.plan_branches.return_value=[]
        self.repository.observation.side_effect=nullcontext
        self.repository.track_generated.side_effect=lambda plan:nullcontext()
        self.repository.head.side_effect=lambda path:'sha:'+Path(path).name
        self.github=Mock()
        self.github.repo='owner/repo'
        self.github.api.return_value=[]
        self.github.pulls.return_value=[]
        self.coordinator=Coordinator(self.store,self.root,self.root,self.settings,
            repository_factory=lambda *args:self.repository,github_factory=lambda *args:self.github,agent=Mock())
        self.coordinator.candidate=lambda repo,item:(SimpleNamespace(reusable=False),'candidate:'+item['plan_id'])
        def prepare(repo,item):
            work=self.root/item['plan_id']
            with self.store.transaction() as db:
                db.execute('UPDATE exec_plan_runs SET worktree=? WHERE repo=? AND plan_id=?',(str(work),repo,item['plan_id']))
            return work
        self.coordinator.prepare_worker=prepare
        self.coordinator.reviewer=lambda *args:SimpleNamespace(kind='SUCCESS',decision={'result':'PASS','evidence':'검토 완료'})
        self.published=[]
        def publish(repo,item,value):
            self.published.append(item['plan_id'])
            with self.store.transaction() as db:
                db.execute("UPDATE exec_plans SET status='PR_OPEN' WHERE repo=? AND plan_id=?",(repo,item['plan_id']))
            return True
        self.coordinator.publish=publish

    def test_modes_use_existing_ai_limit_and_planner_does_not_require_verify(self):
        file=self.root/'config.ini'
        file.write_text('[loop]\nmode=planner\nmax_workers=2\n',encoding='utf-8')
        settings=Settings(file)
        self.assertEqual((settings.mode,settings.max_ai),('planner',2))
        file.write_text('[loop]\nmode=unknown\nmax_workers=2\n',encoding='utf-8')
        with self.assertRaisesRegex(ValueError,'mode'):
            Settings(file)
        for verb in ('start','complete'):
            args=build_parser().parse_args(['manual',verb,'owner/repo','G-001'])
            args.mode='planner'
            with self.assertRaisesRegex(RuntimeError,'구현 담당'):
                execute(args,self.store,self.root)

    def test_personal_code_only_does_not_schedule_agents(self):
        self.repository.snapshot.return_value=catalog('personal',[])
        self.github.pulls.return_value=[{'number':81,'state':'open','body':'R-001 G-001',
            'head':{'ref':'custom','repo':{'full_name':'owner/repo'}}}]
        for mode in ('planner','executor'):
            self.coordinator.mode=mode
            self.assertEqual(self.coordinator.run(),[])
        self.coordinator.agent.call.assert_not_called()
        self.github.pull.assert_not_called()
        self.github.ensure_pull.assert_not_called()
        self.repository.publish.assert_not_called()

    def test_empty_candidate_after_base_update_blocks_without_marking_merged(self):
        self.coordinator.mode='executor'
        self.repository.snapshot.return_value=catalog('base',[requirement(),plan()])
        with self.store.transaction() as db:
            db.execute("UPDATE exec_plans SET status='VERIFYING' WHERE plan_id='G-001'")
            db.execute("UPDATE exec_plan_runs SET worktree='work',candidate_sha='old' WHERE plan_id='G-001'")
        self.repository.needs_base.return_value=True
        self.repository.empty_candidate.return_value=True
        self.assertEqual(self.coordinator.run(),[])
        self.repository.merge.assert_called_once()
        row=self.store.plan('owner/repo','G-001')
        self.assertEqual(row['status'],'BLOCKED')
        self.assertIn('철회',row['block_reason'])
        self.assertFalse(self.published)

    def test_planner_reads_implementation_without_adopting_or_editing_it(self):
        self.coordinator.mode='planner'
        item={'number':2,'html_url':'url','state':'open','merged_at':None,'draft':False,'mergeable':True,
              'head':{'ref':'loop-manager/G-001','sha':'candidate','repo':{'full_name':'owner/repo'}},
              'base':{'sha':'base'},'body':metadata('implementation','R-001',['G-001'])}
        self.github.pulls.return_value=[item]
        self.github.pull.return_value=item
        self.assertEqual(self.coordinator.run(),[])
        self.github.set_draft.assert_not_called()
        self.repository.prepare.assert_not_called()
        self.coordinator.agent.call.assert_not_called()
        self.assertEqual(self.store.plan('owner/repo','G-001')['pr_url'],'url')
        self.assertIsNone(self.store.plan('owner/repo','G-001')['worktree'])

    def test_executor_waits_for_base_and_ignores_personal_pr_and_unmerged_plan(self):
        self.coordinator.mode='executor'
        self.repository.snapshot.return_value=catalog('base',[requirement(oid='changed')])
        item={'number':1,'html_url':'url','state':'open','merged_at':None,'draft':False,'mergeable':True,
              'head':{'ref':'loop-manager/plans/r-001-new','sha':'proposal','repo':{'full_name':'owner/repo'}},
              'base':{'sha':'base'},'body':metadata('planning','R-001',['G-003'])}
        personal=dict(item,number=2,head=dict(item['head'],ref='feature/G-003'))
        self.github.pulls.return_value=[item,personal]
        self.github.pull.return_value=item
        self.assertEqual(self.coordinator.run(),[])
        self.coordinator.agent.call.assert_not_called()
        self.github.ensure_pull.assert_not_called()
        self.github.set_draft.assert_not_called()
        self.assertEqual(self.store.rows('SELECT pr_number FROM managed_prs'),[{'pr_number':1}])
        self.assertFalse(self.store.rows("SELECT 1 FROM exec_plans WHERE plan_id='G-003'"))

    def test_decision_comment_blocks_only_target_and_drafts_it_once(self):
        self.coordinator.mode='executor'
        self.repository.snapshot.return_value=catalog('base',[requirement(),plan()])
        item={'number':2,'html_url':'url','state':'open','merged_at':None,'draft':False,'mergeable':True,
              'head':{'ref':'loop-manager/G-001','sha':'candidate','repo':{'full_name':'owner/repo'}},
              'base':{'sha':'base'},'body':metadata('implementation','R-001',['G-001'])}
        self.github.pulls.return_value=[item]
        self.github.pull.return_value=item
        self.github.api.return_value=[{'author_association':'OWNER',
            'body':'<!-- loop-manager:note '+'a'*32+' candidate USER_DECISION -->\n사용자 선택 필요'}]
        from loop_manager_internal.planning import feedback
        feedback.receive(self.store,self.github,item,'G-001')
        # 수신 직후 중단돼도 다음 관측 전에 이미 차단된 상태여야 한다.
        self.assertEqual(self.store.plan('owner/repo','G-001')['status'],'BLOCKED')
        self.assertEqual(self.coordinator.run(),[])
        self.github.set_draft.assert_called_once_with(item,True)
        self.assertEqual(self.store.plan('owner/repo','G-001')['status'],'BLOCKED')
        self.coordinator.agent.call.assert_not_called()
        self.repository.prepare.assert_not_called()

    def test_repeated_agent_errors_require_matching_stage_and_input(self):
        for role,error in [('worker','NO_PROGRESS'),('worker','INVALID_OUTPUT'),('reviewer','INVALID_OUTPUT')]:
            state='WORKING' if role=='worker' else 'REVIEWING'
            for index,value in enumerate(('one','two','two')):
                with self.store.transaction() as db:
                    if not index:
                        db.execute("UPDATE exec_plans SET status=? WHERE plan_id='G-001'",(state,))
                    db.execute('UPDATE exec_plan_runs SET retry_after=NULL')
                generation=self.store.claim('owner/repo','G-001',state,state,value)
                self.assertIsNotNone(generation)
                self.coordinator.candidate=lambda *args:(None,value)
                future=Future()
                future.set_result((error,'same',None) if role=='worker' else SimpleNamespace(kind=error,message='same'))
                self.coordinator.finish((role,'owner/repo','G-001',generation,value),future)
                self.assertEqual(self.store.plan('owner/repo','G-001')['status'],'BLOCKED' if index==2 else state)

    def test_reviewer_outage_keeps_verified_candidate_then_retries_review_only(self):
        self.repository.snapshot.return_value=catalog('base',[requirement(),plan(),plan('G-002',draft=True)])
        self.coordinator.worker=Mock(return_value=('CANDIDATE','ok','sha:G-001'))
        self.coordinator.verify=Mock(return_value=(True,'ok'))
        self.coordinator.reviewer=Mock(side_effect=[
            SimpleNamespace(kind='TRANSIENT',message='network'),
            SimpleNamespace(kind='SUCCESS',decision={'result':'PASS','evidence':'ok'})])
        self.coordinator.run()
        self.assertEqual(self.store.plan('owner/repo','G-001')['status'],'REVIEWING')
        self.assertEqual([r['stage'] for r in self.store.rows('SELECT stage FROM validation_receipts')],['verify'])
        with self.store.transaction() as db:
            db.execute('UPDATE exec_plan_runs SET retry_after=NULL')
        self.coordinator.run()
        self.coordinator.worker.assert_called_once()
        self.coordinator.verify.assert_called_once()
        self.assertEqual(self.coordinator.reviewer.call_count,2)
        self.assertEqual(self.published,['G-001'])

    def test_repeat_failure_blocks_only_unchanged_input_and_evidence(self):
        repo,identity='owner/repo','G-001'
        for value,reason,expected in [('a','fail','WORKING'),('b','fail','WORKING'),
                                      ('b','another','WORKING'),('b','another','BLOCKED')]:
            with self.store.transaction() as db:
                db.execute("UPDATE exec_plans SET status='VERIFYING' WHERE plan_id=?",(identity,))
                db.execute('UPDATE exec_plan_runs SET retry_after=NULL WHERE plan_id=?',(identity,))
            generation=self.store.claim(repo,identity,'VERIFYING','VERIFYING',value)
            self.coordinator.candidate=Mock(return_value=(None,value))
            result=Future()
            result.set_result((False,reason))
            self.coordinator.finish(('verify',repo,identity,generation,value),result)
            self.assertEqual(self.store.plan(repo,identity)['status'],expected)
        self.assertEqual(self.store.plan(repo,'G-002')['status'],'READY')
        self.assertEqual(len(self.store.rows("SELECT 1 FROM notification_outbox WHERE event_key LIKE 'blocked:%'")),1)

    def test_provider_wait_allows_verify_but_no_ai_dispatch(self):
        with self.store.transaction() as db:
            db.execute("INSERT INTO external_jobs(job_key,repo,kind,target,expected_input) "
                       "VALUES('quota:codex','owner/repo','quota','codex','9999999999')")
            db.execute("UPDATE requirement_states SET judgment='REPLAN'")
            db.execute("UPDATE exec_plans SET status='VERIFYING' WHERE plan_id='G-001'")
            db.execute("UPDATE exec_plan_runs SET worktree=?,candidate_sha='sha:G-001' WHERE plan_id='G-001'",
                       (str(self.root/'G-001'),))
        self.coordinator.worker=Mock()
        self.coordinator.verify=Mock(return_value=(True,'ok'))
        self.coordinator.reviewer=Mock()
        with patch('loop_manager_internal.application.coordinator.proposal') as planner:
            self.coordinator.run()
            planner.assert_not_called()
        self.coordinator.verify.assert_called_once()
        self.coordinator.worker.assert_not_called()
        self.coordinator.reviewer.assert_not_called()
        self.assertEqual(self.store.plan('owner/repo','G-001')['status'],'REVIEWING')

    def test_invalid_verify_configuration_blocks_without_worker_correction(self):
        self.repository.snapshot.return_value=catalog('base',[requirement(),plan(),plan('G-002',draft=True)])
        self.coordinator.worker=Mock(return_value=('CANDIDATE','ok','sha:G-001'))
        self.coordinator.candidate=Mock(side_effect=ValueError('필수 검증 경로 누락'))
        self.coordinator.run()
        self.coordinator.worker.assert_called_once()
        current=self.store.plan('owner/repo','G-001')
        self.assertEqual(current['status'],'BLOCKED')
        self.assertIn('필수 검증 경로 누락',current['block_reason'])

    def test_worker_verify_reviewer_overlap_with_independent_limits(self):
        verified=threading.Event()
        next_worker=threading.Event()
        events=[]
        def worker(repo,item,*args):
            events.append('worker:'+item['plan_id'])
            if item['plan_id']=='G-002':
                next_worker.set()
            return ('CANDIDATE','관련 테스트 통과','sha:'+item['plan_id'])
        def verify(repo,item,*args):
            events.append('verify:'+item['plan_id'])
            if item['plan_id']=='G-001':
                self.assertTrue(next_worker.wait(5),'Verify 중 독립 Worker가 시작되지 않았습니다.')
                verified.set()
            else:
                self.assertTrue(verified.is_set())
            return True,'검증 완료'
        self.coordinator.worker=worker
        self.coordinator.verify=verify
        self.assertEqual(self.coordinator.run(),[])
        self.assertEqual(set(self.published),{'G-001','G-002'})
        self.assertIn('verify:G-001',events)
        self.assertLess(events.index('worker:G-001'),events.index('verify:G-001'))
        self.assertEqual(self.store.rows("SELECT COUNT(*) AS n FROM exec_plans WHERE status='PR_OPEN'")[0]['n'],2)

    def test_connected_worker_verify_review_and_publication_use_current_receipts(self):
        self.snapshot=catalog('base',[requirement(),plan(),plan('G-002',draft=True)])
        self.repository.snapshot.return_value=self.snapshot
        work=self.root/'G-001'
        for document in (requirement(),plan()):
            target=work/document.path
            target.parent.mkdir(parents=True,exist_ok=True)
            target.write_text(document.text,encoding='utf-8')
        (work/'scripts').mkdir()
        (work/'scripts/verify.json').write_text(json.dumps({'version':2,
            'commands':{'windows':['tool','test'],'posix':['tool','test']},'inputs':['docs','source.py']}),encoding='utf-8')
        self.coordinator.root=Path(__file__).resolve().parents[1]
        self.repository.git.return_value=''
        self.repository.dirty.return_value=False
        self.repository.remote_head.return_value=None
        self.repository.base='main'
        self.repository.head.side_effect=None
        self.repository.head.return_value='candidate'
        self.repository.commit.return_value='candidate'
        self.repository.prepare.side_effect=lambda *args,**kwargs:work
        called=[]
        def agent(project,scope,role,workspace,prompt,**kwargs):
            called.append(role)
            if role=='worker':
                self.repository.commit.assert_not_called()
                self.repository.publish.assert_not_called()
                if len(called)==1:
                    self.assertIsNone(kwargs['recheck'])
                    (work/'source.py').write_text('수정된 코드',encoding='utf-8')
                else:
                    self.assertEqual(kwargs['recheck'],Recheck('first','medium'))
                    self.assertIn('과설계·과구현',prompt)
                    (work/'source.py').write_text('단순화한 코드',encoding='utf-8')
                return AgentSuccess({'result':'CANDIDATE','evidence':'전체 G 구현','tests':'관련 회귀 통과'},
                                   worker_call=Recheck('first','medium'))
            self.assertIn('필수 Verify 통과',prompt)
            return SimpleNamespace(kind='SUCCESS',decision={'result':'PASS','evidence':'독립 검토 통과'})
        self.coordinator.agent.call.side_effect=agent
        for name in ('candidate','prepare_worker','reviewer','publish'):
            setattr(self.coordinator,name,getattr(Coordinator,name).__get__(self.coordinator))
        self.coordinator.verify=Mock(return_value=(True,'필수 Verify 통과'))
        item={'number':1,'html_url':'https://github.com/owner/repo/pull/1','state':'open','merged_at':None,
              'draft':True,'mergeable':True,'head':{'ref':'loop-manager/G-001','sha':'candidate',
              'repo':{'full_name':'owner/repo'}},'base':{'sha':'base'},'body':metadata('implementation','R-001',['G-001'])}
        self.github.ensure_pull.return_value=item
        self.github.pull.side_effect=lambda number:{**item,'draft':self.github.set_draft.call_count==0}
        self.assertEqual(self.coordinator.run(),[])
        self.assertEqual(called,['worker','worker','reviewer'])
        self.repository.commit.assert_called_once()
        checks=[c for c in self.repository.git.call_args_list if c.args[0]=='status']
        self.assertTrue(any(':(glob)docs/design/*.md' in c.args for c in checks))
        self.assertEqual((work/'source.py').read_text(encoding='utf-8'),'단순화한 코드')
        self.coordinator.verify.assert_called_once()
        self.assertEqual(self.store.plan('owner/repo','G-001')['status'],'PR_OPEN')
        self.assertEqual({row['stage'] for row in self.store.rows('SELECT * FROM validation_receipts WHERE success=1')},{'verify','review'})
        self.github.set_draft.assert_called_once()
        self.assertEqual(self.store.rows('SELECT kind,state FROM external_jobs'),[{'kind':'recheck','state':'OBSERVED'}])

    def test_recheck_survives_restart_and_does_not_repeat_for_corrections(self):
        repo='owner/repo'
        self.repository.git.return_value=''
        self.repository.commit.side_effect=['checkpoint','checked','corrected']
        agent=self.coordinator.agent
        def step(decision,expected,*,recheck=None):
            coordinator=Coordinator(self.store,self.root,self.root,self.settings,agent=agent)
            coordinator.repositories[repo]=self.repository
            coordinator.github[repo]=self.github
            coordinator.workspace_definition=Mock(return_value={'complexity':'medium','risk':'low'})
            item=self.store.plan(repo,'G-001')
            item['worktree']=str(self.root)
            generation=self.store.claim(repo,'G-001',item['status'],'WORKING','input')
            agent.call.return_value=decision
            self.assertEqual(coordinator.worker(repo,item,generation,'input')[0],expected)
            self.assertEqual(agent.call.call_args.kwargs['recheck'],recheck)
        initial=Recheck('initial','medium')
        candidate=AgentSuccess({'result':'CANDIDATE','evidence':'구현','tests':'통과'},worker_call=initial)
        step(AgentSuccess({'result':'CHECKPOINT','evidence':'중간','tests':'통과'}),'CHECKPOINT')
        step(AgentSuccess(decision=candidate.decision),'INVALID_OUTPUT')
        step(candidate,'RECHECK')
        step(AgentFailure('USAGE_LIMIT','한도'),'USAGE_LIMIT',recheck=initial)
        step(AgentFailure('SESSION_LOST','소실'),'SESSION_LOST',recheck=initial)
        self.repository.commit.assert_called_once()
        step(candidate,'RECHECK')
        step(AgentSuccess({'result':'CANDIDATE','evidence':'교정'}),'INVALID_OUTPUT',recheck=initial)
        step(candidate,'CANDIDATE',recheck=initial)
        step(candidate,'CANDIDATE')

    def test_changed_inputs_before_worker_or_review_acceptance_do_not_consume_feedback(self):
        repo='owner/repo'
        root=Path(__file__).resolve().parents[1]
        agent=Agent(self.store,self.root,root,Settings(root/'config/config.ini.example'))
        self.coordinator.repositories[repo]=self.repository
        self.coordinator.github[repo]=self.github
        self.coordinator.catalogs[repo]=self.snapshot
        self.coordinator.workspace_definition=Mock(return_value={'complexity':'medium','risk':'low'})
        self.repository.git.return_value=''
        self.repository.base='main'
        for scope,role in [('G-001','worker'),('G-002','reviewer')]:
            with self.subTest(role=role):
                item=self.store.plan(repo,scope)
                item['worktree']=str(self.root)
                generation=self.store.claim(repo,scope,'READY','WORKING' if role=='worker' else 'REVIEWING','input')
                with self.store.transaction() as db:
                    db.execute("INSERT OR REPLACE INTO managed_prs(repo,pr_number,kind,plan_ids,branch,url,head_sha,base_sha,state,draft) "
                               "VALUES(?,1,'implementation',?,'b','url','head','base','OPEN',0)",(repo,json.dumps([scope])))
                    db.execute("INSERT INTO external_jobs(job_key,repo,kind,target,expected_input,remote_result) "
                               "VALUES(?,?,'note',?,'head','hello')",('note:'+scope,repo,scope))
                    if role=='reviewer':
                        db.execute("INSERT INTO validation_receipts VALUES(?,?,'verify','input',?,1,'ok')",(repo,scope,generation))
                def change(*args):
                    if role=='worker':
                        self.repository.snapshot.return_value=catalog('next',[requirement(),plan(oid='updated'),plan('G-002')])
                    else:
                        self.coordinator.candidate=lambda *_:(None,'changed')
                    message={'result':'CANDIDATE' if role=='worker' else 'PASS','evidence':'ok','tests':'ok'}
                    return Response(json.dumps(message),'s',Usage(input_tokens=9))
                with patch.object(PROFILES['codex'].executor,'execute',side_effect=change):
                    result=getattr(Coordinator,role)(self.coordinator,repo,item,generation,'input',agent)
                self.assertEqual(self.store.rows("SELECT state FROM external_jobs WHERE kind='note' AND target=?",(scope,)),
                                 [{'state':'PENDING'}])
                self.assertFalse(self.store.rows("SELECT 1 FROM external_jobs WHERE kind='context' AND target=?",(scope,)))
                self.assertEqual(self.store.rows('SELECT result,input_tokens FROM agent_calls WHERE scope=?',(scope,)),
                                 [{'result':'STALE','input_tokens':9}])
                self.assertEqual(result[0] if role=='worker' else result.kind,'STALE')

    def test_cancelled_call_cannot_consume_note_or_publish_feedback(self):
        from loop_manager_internal.planning import feedback
        repo='owner/repo'
        for scope,pending in [('G-001',True),('G-002',False)]:
            with self.store.transaction() as db:
                db.execute("INSERT OR REPLACE INTO managed_prs(repo,pr_number,kind,plan_ids,branch,url,head_sha,base_sha,state,draft) "
                           "VALUES(?,1,?,?,'b','url','head','base','OPEN',0)",
                           (repo,'implementation' if pending else 'planning',json.dumps([scope])))
                if pending:
                    db.execute("INSERT INTO external_jobs(job_key,repo,kind,target,expected_input,remote_result) "
                               "VALUES('test-note',?,'note',?,'head','hello')",(repo,scope))
            self.github.pull.return_value={'head':{'sha':'head','ref':'b','repo':{'full_name':repo}},
                                           'base':{'ref':'main'},'state':'open'}
            def late(*args,**kwargs):
                self.store.cancel(repo,scope,'revision','철회')
                return SimpleNamespace(kind='SUCCESS',decision={'result':'PASS','evidence':'late',
                    'feedback':{'kind':'SUGGESTION','pr':1,'basis':'AC','message':'검토'}})
            generation=self.store.claim(repo,scope,'READY','REVIEWING','candidate')
            self.coordinator.agent.call.side_effect=late
            feedback.call(self.store,self.github,self.coordinator.agent,self.repository.project,scope,
                          'reviewer',self.root,'review',generation=generation)
        self.assertEqual(self.store.rows("SELECT state,remote_result FROM external_jobs WHERE job_key='test-note'"),
                         [{'state':'PENDING','remote_result':'hello'}])
        self.assertFalse(any(c.kwargs.get('method')=='POST' for c in self.github.api.call_args_list))

    def test_cancelled_generation_cannot_publish_late_worker_result(self):
        def worker(repo,item,*args):
            self.store.cancel(repo,item['plan_id'],'withdrawal','사용자 철회')
            return 'CANDIDATE','늦은 반환','sha'
        self.coordinator.worker=worker
        self.coordinator.verify=Mock(side_effect=AssertionError('취소 후 Verify 금지'))
        with patch('loop_manager_internal.application.coordinator.proposal',return_value=True):
            self.coordinator.run()
        self.assertFalse(self.published)
        self.assertEqual(self.store.plan('owner/repo','G-001')['status'],'CANCELLED')

    def test_unblock_keeps_feedback_pending_until_real_worker_result(self):
        with self.store.transaction() as db:
            db.execute("UPDATE exec_plans SET status='BLOCKED' WHERE plan_id='G-001'")
            db.execute("UPDATE exec_plans SET draft=1 WHERE plan_id='G-002'")
        request=self.store.request('owner/repo','G-001','unblock')
        def worker(repo,item,*args):
            self.assertIsNone(self.store.plan(repo,item['plan_id'])['request_result'])
            return 'BLOCKED','정책 질문이 아직 미해결',None
        self.coordinator.worker=worker
        self.coordinator.run()
        current=self.store.plan('owner/repo','G-001')
        self.assertEqual(current['status'],'BLOCKED')
        self.assertIn('재개 불가',current['request_result'])
        self.assertEqual(len(self.store.rows('SELECT * FROM notification_outbox WHERE event_key=?',
            (f'cli:owner/repo:G-001:{request}',))),1)

    def test_live_interrupted_process_prevents_duplicate_execution(self):
        with self.store.transaction() as db:
            db.execute("UPDATE exec_plan_runs SET process_pid=123,process_identity='identity'")
        self.coordinator.worker=Mock(side_effect=AssertionError('기존 프로세스가 실행 중입니다.'))
        with patch('loop_manager_internal.application.completion.still_running',return_value=True):
            self.coordinator.run()
        self.coordinator.worker.assert_not_called()

    def test_pause_prevents_dispatch_without_touching_active_work(self):
        self.store.pause('*',True)
        self.coordinator.worker=Mock(side_effect=AssertionError)
        self.coordinator.run()
        self.coordinator.worker.assert_not_called()
        self.assertEqual(self.store.plan('owner/repo','G-001')['status'],'READY')

    def test_remote_implementation_is_adopted_without_synthesizing_success(self):
        item={'number':1,'html_url':'https://github.com/owner/repo/pull/1','state':'open','merged_at':None,
              'draft':False,'mergeable':True,'head':{'ref':'loop-manager/G-001','sha':'remote-candidate',
              'repo':{'full_name':'owner/repo'}},'base':{'sha':'base'},
              'body':metadata('implementation','R-001',['G-001'])}
        self.github.pulls.return_value=[item]
        self.github.pull.return_value=item
        self.repository.prepare.return_value=self.root/'adopted'
        self.coordinator.observe(self.store.rows('SELECT * FROM projects')[0])
        current=self.store.plan('owner/repo','G-001')
        self.assertEqual((current['status'],current['candidate_sha']),('VERIFYING','remote-candidate'))
        self.assertFalse(self.store.rows('SELECT * FROM validation_receipts'))
        self.assertFalse(self.store.rows('SELECT * FROM agent_calls'))
        self.github.set_draft.assert_called_once_with(item,True)

    def test_live_orphan_calls_reserve_global_and_project_resources(self):
        with self.store.transaction() as db:
            db.execute('INSERT INTO agent_calls(invocation_id,repo,scope,role,provider,model,instruction_hash,created_at,process_pid,process_identity) '
                       'VALUES(?,?,?,?,?,?,?,?,?,?)',('orphan','owner/repo','G-099','worker','codex','model','hash',0,123,'live'))
            db.execute("UPDATE exec_plan_runs SET process_pid=456,process_identity='live' WHERE plan_id='G-001'")
        self.coordinator.worker=Mock(side_effect=AssertionError('살아 있는 Worker 자원을 초과했습니다.'))
        with patch('loop_manager_internal.application.coordinator.still_running',return_value=True), \
             patch('loop_manager_internal.application.completion.still_running',return_value=True):
            self.assertEqual(self.coordinator.external_resources(),(1,{'owner/repo'},True,set()))
            self.coordinator.run()
        self.coordinator.worker.assert_not_called()

    def test_orphan_planner_reserves_project_id_allocation_even_for_another_r(self):
        self.snapshot=catalog('base',[requirement(),requirement('R-002'),plan(draft=True),plan('G-002',draft=True)])
        self.repository.snapshot.return_value=self.snapshot
        with self.store.transaction() as db:
            db.execute('INSERT INTO agent_calls(invocation_id,repo,scope,role,provider,model,instruction_hash,created_at,process_pid,process_identity) '
                       'VALUES(?,?,?,?,?,?,?,?,?,?)',('orphan','owner/repo','R-099','planner','codex','model','hash',0,123,'live'))
        with patch('loop_manager_internal.application.coordinator.still_running',return_value=True), \
             patch('loop_manager_internal.application.completion.still_running',return_value=True):
            self.assertEqual(self.coordinator.run(),[])
        self.coordinator.agent.call.assert_not_called()

    def test_remove_finalizes_pending_g_request_and_rejects_later_requests(self):
        self.coordinator.observe(self.store.rows('SELECT * FROM projects')[0])
        request=self.store.request('owner/repo','G-001','manual_start')
        execute(build_parser().parse_args(['remove','owner/repo']),self.store,self.root)
        self.assertEqual(self.coordinator.run(),[])
        current=self.store.plan('owner/repo','G-001')
        self.assertIn('등록 해제',current['request_result'])
        self.assertIsNone(current['manual_mode'])
        self.assertEqual(len(self.store.rows('SELECT * FROM notification_outbox WHERE event_key=?',
            (f'cli:owner/repo:G-001:{request}',))),1)
        with self.assertRaisesRegex(RuntimeError,'활성화'):
            self.store.request('owner/repo','G-001','manual_start')

    def test_remove_during_worker_drains_without_new_verify_or_remote_observation(self):
        self.snapshot=catalog('base',[requirement(),plan(),plan('G-002',draft=True)])
        self.repository.snapshot.return_value=self.snapshot
        def worker(*args):
            execute(build_parser().parse_args(['remove','owner/repo']),self.store,self.root)
            return 'CANDIDATE','보존된 진행 작업','candidate'
        self.coordinator.worker=worker
        self.coordinator.verify=Mock(side_effect=AssertionError('등록 해제 뒤 신규 Verify 금지'))
        self.assertEqual(self.coordinator.run(),[])
        self.coordinator.verify.assert_not_called()
        self.assertEqual(self.github.pulls.call_count,1)
        current=self.store.rows('SELECT * FROM projects')[0]
        self.assertFalse(current['enabled'])
        self.assertIn('등록 해제 완료',current['request_result'])
        self.assertEqual(self.store.plan('owner/repo','G-001')['status'],'VERIFYING')

    def test_settings_change_is_used_at_next_stage_boundary(self):
        configuration=self.root/'config.ini'
        configuration.write_text('[loop]\nmax_workers=1\nverify_timeout_seconds=10\n',encoding='utf-8')
        self.coordinator.settings=Settings(configuration)
        def worker(repo,item,*args):
            configuration.write_text('[loop]\nmax_workers=2\nverify_timeout_seconds=90\n',encoding='utf-8')
            return 'CANDIDATE','구현','sha:'+item['plan_id']
        timeouts=[]
        def verify(*args):
            timeouts.append(self.coordinator.settings.verify_timeout)
            return True,'검증 완료'
        self.coordinator.worker=worker
        self.coordinator.verify=verify
        self.assertEqual(self.coordinator.run(),[])
        self.assertEqual(timeouts,[90,90])
        self.assertEqual(self.coordinator.settings.max_ai,2)

    def test_equal_priority_new_g_gets_a_turn_after_interrupted_worker(self):
        with self.store.transaction() as db:
            db.execute("UPDATE exec_plans SET status='WORKING' WHERE plan_id='G-001'")
            db.execute('INSERT INTO agent_calls(invocation_id,repo,scope,role,provider,model,instruction_hash,created_at,result) '
                       'VALUES(?,?,?,?,?,?,?,?,?)',('previous','owner/repo','G-001','worker','codex','model','hash',0,'SUCCESS'))
        started=[]
        def worker(repo,item,*args):
            started.append(item['plan_id'])
            return 'BLOCKED','사용자 판단 필요',None
        self.coordinator.worker=worker
        self.coordinator.run()
        self.assertEqual(started,['G-002','G-001'])

    def test_stall_warning_requires_actual_attempts_and_cancels_after_progress(self):
        with self.store.transaction() as db:
            db.execute("UPDATE exec_plans SET status='WORKING' WHERE plan_id='G-001'")
            db.execute("UPDATE exec_plan_runs SET progress_at=1 WHERE plan_id='G-001'")
            for invocation in ('one','two'):
                db.execute('INSERT INTO agent_calls(invocation_id,repo,scope,role,provider,model,instruction_hash,created_at,result) '
                           'VALUES(?,?,?,?,?,?,?,?,?)',(invocation,'owner/repo','G-001','worker','codex','model','hash',2,'USAGE_LIMIT'))
        self.coordinator.stalled()
        self.assertFalse(self.store.rows('SELECT * FROM notification_outbox'))
        with self.store.transaction() as db:
            db.execute("UPDATE agent_calls SET result='TRANSIENT'")
        self.coordinator.stalled()
        self.coordinator.stalled()
        self.assertEqual(len(self.store.rows('SELECT * FROM notification_outbox')),1)
        generation=self.store.claim('owner/repo','G-001','WORKING','WORKING','current')
        self.store.apply('owner/repo','G-001',generation,'current','WORKING','WORKING',candidate_sha='new')
        self.assertEqual(self.store.rows('SELECT state FROM notification_outbox')[0]['state'],'CANCELLED')

    def test_runtime_change_drains_worker_and_defers_new_verify(self):
        with self.store.transaction() as db:
            db.execute("UPDATE exec_plans SET draft=1 WHERE plan_id='G-002'")
        returned=threading.Event()
        def worker(*args):
            returned.set()
            return 'CANDIDATE','작업물 보존 완료','candidate'
        self.coordinator.worker=worker
        self.coordinator.verify=Mock(side_effect=AssertionError('인계 대기 중 새 Verify를 시작했습니다.'))
        self.coordinator.runtime_boundary=lambda:'new-runtime' if returned.is_set() else None
        self.coordinator.run()
        self.assertEqual(self.coordinator.handoff_target,'new-runtime')
        self.coordinator.verify.assert_not_called()
        self.assertEqual(self.store.plan('owner/repo','G-001')['status'],'VERIFYING')

    def test_new_base_after_worker_commit_reuses_work_for_verify_without_stale_push(self):
        self.coordinator.mode='executor'
        self.repository.snapshot.return_value=catalog('base',[requirement(),plan(),plan('G-002',draft=True)])
        with self.store.transaction() as db:
            db.execute("UPDATE exec_plans SET status='WORKING' WHERE plan_id='G-001'")
            db.execute("UPDATE exec_plan_runs SET worktree='work',candidate_sha='old',worker_result=? WHERE plan_id='G-001'",
                       ('{"result":"CANDIDATE","generation":0}',))
        self.repository.needs_base.side_effect=lambda *_: not self.repository.merge.called
        self.repository.head.side_effect=lambda *_: 'merged' if self.repository.merge.called else 'old'
        self.coordinator.worker=Mock(side_effect=AssertionError('Worker 재호출'))
        self.coordinator.verify=Mock(return_value=(True,'ok'))
        self.assertEqual(self.coordinator.run(),[])
        self.repository.merge.assert_called_once_with('work','loop-manager/G-001','base')
        self.repository.publish.assert_not_called()
        self.coordinator.verify.assert_called_once()
        self.assertEqual(self.coordinator.verify.call_args.args[1]['candidate_sha'],'merged')
        self.assertEqual(self.published,['G-001'])

    def test_restart_after_worker_commit_resumes_publication_without_agent(self):
        with self.store.transaction() as db:
            db.execute("UPDATE exec_plans SET status='WORKING' WHERE plan_id='G-001'")
            db.execute("UPDATE exec_plans SET draft=1 WHERE plan_id='G-002'")
            db.execute('UPDATE exec_plan_runs SET generation=1,input_fingerprint=?,candidate_sha=?,worktree=?,worker_result=? '
                       'WHERE plan_id=?',('worker-input','candidate',str(self.root/'G-001'),
                       '{"result":"CANDIDATE","evidence":"구현 완료","generation":1}','G-001'))
        self.coordinator.repositories['owner/repo']=self.repository
        self.repository.head.side_effect=None
        self.repository.head.return_value='candidate'
        row=self.store.rows('SELECT p.*,r.* FROM exec_plans p JOIN exec_plan_runs r USING(repo,plan_id) WHERE plan_id=?',('G-001',))[0]
        self.assertTrue(self.coordinator.resume_worker_publication('owner/repo',row))
        self.coordinator.agent.call.assert_not_called()
        self.repository.publish.assert_called_once()
        self.assertEqual(self.store.plan('owner/repo','G-001')['status'],'VERIFYING')
        self.assertIsNone(self.store.rows('SELECT worker_result FROM exec_plan_runs WHERE plan_id=?',('G-001',))[0]['worker_result'])
