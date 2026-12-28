import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock,patch

from loop_manager_internal.agents.executors import PROFILES,Response
from loop_manager_internal.agents.runner import Agent
from loop_manager_internal.catalog.observer import catalog,synchronize
from loop_manager_internal.config.settings import Settings
from loop_manager_internal.git.repository import GitError
from loop_manager_internal.planning.proposals import metadata,observe_pulls,proposal,record_pull
from loop_manager_internal.storage.state import Store
from tests.support.rewrite_fixtures import requirement,plan


def pull(number=1,*,draft=True,head='candidate',merged=False,primary='R-001',plan_ids=None):
    return {'number':number,'html_url':f'https://github.com/owner/repo/pull/{number}',
            'node_id':'node','state':'closed' if merged else 'open','merged_at':'time' if merged else None,
            'draft':draft,'mergeable':True,'head':{'ref':'loop-manager/plans/r-001-r1',
            'sha':head,'repo':{'full_name':'owner/repo'}},'base':{'sha':'base'},
            'body':metadata('planning',primary,plan_ids or ['G-001'])}


class ProposalTests(unittest.TestCase):
    def setUp(self):
        self.directory=tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root=Path(self.directory.name)
        self.store=Store(self.root/'state/loop-manager.db')
        self.store.initialize()
        self.store.register('owner/repo',self.root/'source','remote','main','codex')
        self.snapshot=catalog('base',[requirement()])
        synchronize(self.store,'owner/repo',self.snapshot)
        self.workspace=self.root/'work'
        for doc in (requirement(),plan(draft=True)):
            path=self.workspace/doc.path
            path.parent.mkdir(parents=True,exist_ok=True)
            path.write_text(doc.text,encoding='utf-8')
        self.repository=Mock()
        self.repository.repo='owner/repo'
        self.repository.base='main'
        self.repository.project={'repo':'owner/repo','provider':'codex'}
        self.repository.prepare.return_value=self.workspace
        self.repository.head.return_value='initial'
        self.repository.git.return_value=''
        self.repository.commit.return_value='candidate'
        self.repository.refresh.return_value='base'
        self.repository.snapshot.return_value=self.snapshot
        self.repository.plan_branches.return_value=[]
        self.github=Mock()
        self.github.ensure_pull.return_value=pull()
        self.agent=Mock()
        self.agent.call.return_value=Mock(kind='SUCCESS',decision={'result':'PLANNED','evidence':'전체 미충족 범위 평가'})

    def test_merged_validation_summary_requires_matching_head_and_no_shared_database(self):
        doc=plan(path='docs/plans/archive/[G-001] 작업.md')
        snapshot=catalog('base',[requirement(),doc])
        synchronize(self.store,'owner/repo',snapshot)
        item=pull(merged=True)
        item['head']['ref']='loop-manager/G-001'
        item['body']=metadata('implementation','R-001',['G-001'],validated_head='candidate')
        self.github.pulls.return_value=[item]
        observe_pulls(self.store,self.repository,self.github)
        self.assertEqual(self.store.plan('owner/repo','G-001')['status'],'MERGED')
        self.assertFalse(self.store.rows('SELECT * FROM validation_receipts'))
        self.agent.call.return_value.decision={'result':'UNRESOLVED','evidence':'사용자 판단 필요'}
        (self.workspace/plan().path).unlink()
        proposal(self.store,self.repository,self.github,self.agent,snapshot,'R-001','final_acceptance')
        self.assertIn('"verify":"PASS"',self.agent.call.call_args.args[4])
        item['head']['sha']='edited'
        observe_pulls(self.store,self.repository,self.github)
        self.assertEqual(self.store.rows('SELECT input_revision FROM managed_prs')[0]['input_revision'],'')

    def test_outgoing_note_is_scoped_deduplicated_and_does_not_authorize_a_decision(self):
        from loop_manager_internal.planning import feedback
        item=pull()
        item['base']['ref']='main'
        self.github.repo='owner/repo'
        self.github.pull.return_value=item
        record_pull(self.store,'owner/repo',item,{'kind':'planning','primary_requirement_id':'R-001','plan_ids':['G-001']})
        self.agent.call.return_value.decision={'result':'PASS','evidence':'ok','feedback':{
            'kind':'USER_DECISION','message':'정책을 확인하세요.','basis':'AC-1','pr':1}}
        notes=[]
        def api(path,method='GET',payload=None):
            if method=='POST':
                notes.append(dict(payload,author_association='OWNER'))
            return notes
        self.github.api.side_effect=api
        for _ in range(2):
            result=feedback.call(self.store,self.github,self.agent,self.repository.project,'G-001','reviewer',self.workspace,'prompt')
            self.assertEqual(result.decision['result'],'USER_DECISION')
        self.assertEqual(len(notes),1)
        self.assertIn('정책',notes[0]['body'])
        self.assertIsNotNone(feedback.receive(self.store,self.github,item,'R-001'))
        self.assertIsNone(feedback.receive(self.store,self.github,item,'R-001'))

    def test_incomplete_or_unrelated_feedback_cannot_override_pass(self):
        from loop_manager_internal.planning import feedback
        record_pull(self.store,'owner/repo',pull(),{'kind':'planning','primary_requirement_id':'R-001','plan_ids':['G-001']})
        for note in ({'kind':'USER_DECISION','pr':1},
                     {'kind':'USER_DECISION','pr':99,'basis':'AC','message':'질문'}):
            self.agent.call.return_value.decision={'result':'PASS','evidence':'ok','feedback':note}
            result=feedback.call(self.store,self.github,self.agent,self.repository.project,'G-001','reviewer',self.workspace,'prompt')
            self.assertEqual(result.decision['result'],'PASS')
        self.github.api.assert_not_called()

    def test_unconfirmed_target_cannot_override_review_but_post_failure_keeps_question(self):
        from loop_manager_internal.planning import feedback
        repo='owner/repo'
        self.github.repo=repo
        item=pull()
        item['base']['ref']='main'
        record_pull(self.store,repo,item,{'kind':'planning','primary_requirement_id':'R-001','plan_ids':['G-001']})
        self.agent.call.return_value.decision={'result':'PASS','evidence':'ok','feedback':{
            'pr':1,'kind':'USER_DECISION','basis':'AC','message':'질문'}}
        self.github.pull.side_effect=[GitError('대상 미확인'),item]
        self.github.api.side_effect=[[],GitError('게시 미확인')]
        for expected in ('PASS','USER_DECISION'):
            result=feedback.call(self.store,self.github,self.agent,self.repository.project,'G-001','reviewer',self.workspace,'prompt')
            self.assertEqual(result.decision['result'],expected)

    def test_stale_planner_cannot_record_context_or_unresolved_judgment(self):
        root=Path(__file__).resolve().parents[1]
        agent=Agent(self.store,self.root,root,Settings(root/'config/config.ini.example'))
        self.repository.refresh.return_value='newbase'
        self.repository.archive_only.return_value=False
        response=Response('{"result":"UNRESOLVED","evidence":"old"}','session')
        with patch.object(PROFILES['codex'].executor,'execute',return_value=response):
            with self.assertRaisesRegex(GitError,'STALE'):
                proposal(self.store,self.repository,self.github,agent,self.snapshot,'R-001','requirement_changed')
        self.assertFalse(self.store.rows("SELECT 1 FROM external_jobs WHERE kind='context'"))
        self.assertFalse(self.store.rows("SELECT 1 FROM requirement_states WHERE judgment='UNRESOLVED'"))

    def test_one_draft_pr_contains_questions_and_commits_planning_revision_after_observation(self):
        self.assertTrue(proposal(self.store,self.repository,self.github,self.agent,self.snapshot,'R-001','requirement_changed'))
        self.assertEqual(self.github.ensure_pull.call_count,1)
        args=self.github.ensure_pull.call_args
        self.assertTrue(args.kwargs['draft'])
        self.assertIn('질문',args.args[3])
        self.assertEqual(self.store.rows('SELECT last_planned_source_oid FROM requirement_states')[0]['last_planned_source_oid'],'r1')
        self.assertEqual(self.store.rows('SELECT kind,primary_requirement_id FROM managed_prs')[0],
                         {'kind':'planning','primary_requirement_id':'R-001'})
        self.assertEqual(len(self.store.rows('SELECT * FROM notification_outbox')),1)

    def test_user_closed_same_input_is_not_recreated(self):
        item=pull()
        item['state']='closed'
        record_pull(self.store,'owner/repo',item,{'kind':'planning','primary_requirement_id':'R-001','plan_ids':['G-001']},input_revision='r1')
        self.assertFalse(proposal(self.store,self.repository,self.github,self.agent,self.snapshot,'R-001','requirement_changed'))
        self.agent.call.assert_not_called()

    def test_comments_skip_unchanged_version_and_retry_failed_reads(self):
        from loop_manager_internal.planning import feedback
        self.github.repo='owner/repo'
        self.github.comment_versions={}
        self.github.api.side_effect=[GitError('temporary'),[],[],[]]
        item=dict(pull(),comments=1,updated_at='v1')
        for _ in range(5):
            feedback.receive(self.store,self.github,item,'R-001')
        self.assertEqual(self.github.api.call_count,2)
        feedback.receive(self.store,self.github,dict(item,updated_at='v2'),'R-001')
        feedback.receive(self.store,self.github,dict(item,comments=2,updated_at='v2'),'R-001')
        self.assertEqual(self.github.api.call_count,4)

    def test_merged_plan_question_survives_restart_without_calling_planner(self):
        item=pull(merged=True,draft=False)
        self.github.repo='owner/repo'
        self.github.api.return_value=[{'author_association':'OWNER',
            'body':'<!-- loop-manager:note '+'b'*32+' candidate USER_DECISION -->\npolicy'}]
        record_pull(self.store,'owner/repo',item,{'kind':'planning','primary_requirement_id':'R-001','plan_ids':['G-001']})
        self.agent.call.return_value.decision={'result':'SATISFIED','evidence':'ok'}
        for _ in range(2):
            self.assertFalse(proposal(self.store,self.repository,self.github,self.agent,self.snapshot,'R-001','final_acceptance'))
        self.agent.call.assert_not_called()
        self.repository.prepare.assert_not_called()
        self.assertEqual(self.store.rows('SELECT judgment FROM requirement_states')[0]['judgment'],'USER_DECISION')

    def test_shared_g_source_is_proposed_for_both_environments(self):
        other=requirement('R-002',oid='r2')
        snapshot=catalog('base',[requirement(),other,plan()])
        synchronize(self.store,'owner/repo',snapshot)
        self.repository.snapshot.return_value=snapshot
        path=self.workspace/plan().path
        path.write_text(plan().text,encoding='utf-8')
        self.agent.call.return_value.decision={'result':'PLANNED','evidence':'same work','reuses':['G-001']}
        self.github.ensure_pull.return_value=pull(primary='R-002',draft=False)
        self.assertTrue(proposal(self.store,self.repository,self.github,self.agent,snapshot,'R-002','requirement_changed'))
        self.github.ensure_pull.assert_called_once()
        self.assertIn('  - '+other.path,path.read_text(encoding='utf-8'))
        linked=pull(merged=True,primary='R-002',draft=False)
        linked['body']=self.github.ensure_pull.call_args.args[3]
        self.github.pulls.return_value=[linked]
        observe_pulls(self.store,self.repository,self.github)
        self.assertEqual(self.store.plan('owner/repo','G-001')['primary_requirement_id'],'R-001')
        from loop_manager_internal.catalog.observer import Document
        executor=Store(self.root/'executor.db')
        executor.initialize()
        executor.register('owner/repo',self.root/'source','remote','main','codex')
        synchronize(executor,'owner/repo',snapshot)
        for store in (executor,self.store):
            synchronize(store,'owner/repo',catalog('withdrawn',[other,plan()]),split=True)
            self.assertEqual(store.plan('owner/repo','G-001')['status'],'BLOCKED')
            merged=Document(plan().path,'updated',path.read_text(encoding='utf-8'))
            synchronize(store,'owner/repo',catalog('merged',[other,merged]),split=True)
            self.assertEqual(store.plan('owner/repo','G-001')['status'],'READY')

    def test_original_merged_plan_owner_precedes_first_source_and_later_revisions(self):
        from loop_manager_internal.catalog.observer import Document
        other=requirement('R-002')
        shared=Document(plan().path,'g2',plan().text.replace('depends_on:',f'  - {other.path}\ndepends_on:'))
        synchronize(self.store,'owner/repo',catalog('merged',[requirement(),other,shared]))
        self.github.pulls.return_value=[pull(1,merged=True,primary='R-002'),pull(2,merged=True,primary='R-001')]
        observe_pulls(self.store,self.repository,self.github)
        self.assertEqual(self.store.plan('owner/repo','G-001')['primary_requirement_id'],'R-002')

    def test_existing_shared_g_is_linked_without_empty_planning_pr(self):
        self.snapshot=catalog('base',[requirement(),plan()])
        synchronize(self.store,'owner/repo',self.snapshot)
        self.repository.snapshot.return_value=self.snapshot
        (self.workspace/plan().path).write_text(plan().text,encoding='utf-8')
        self.agent.call.return_value.decision={'result':'PLANNED','evidence':'기존 G가 목표를 모두 담당','reuses':['G-001']}
        self.assertTrue(proposal(self.store,self.repository,self.github,self.agent,self.snapshot,'R-001','requirement_changed'))
        self.github.ensure_pull.assert_not_called()
        row=self.store.rows('SELECT * FROM requirement_states')[0]
        self.assertEqual(json.loads(row['evidence'])['reuses'],['G-001'])
        self.assertEqual(row['last_planned_source_oid'],'r1')

    def test_remote_merged_implementation_releases_renamed_and_reused_requirements(self):
        snapshot=catalog('base',[requirement(),requirement('R-002'),plan()])
        synchronize(self.store,'owner/repo',snapshot)
        with self.store.transaction() as db:
            db.execute("UPDATE requirement_states SET judgment='UNRESOLVED'")
            db.execute('UPDATE requirement_states SET source_path=? WHERE requirement_id=?',('renamed','R-001'))
            db.execute('UPDATE requirement_states SET evidence=? WHERE requirement_id=?',('{"reuses":["G-001"]}','R-002'))
        item=pull(merged=True)
        item['head']['ref']='loop-manager/G-001'
        record_pull(self.store,'owner/repo',item,{'kind':'implementation','primary_requirement_id':'R-001','plan_ids':['G-001']})
        self.assertEqual(self.store.plan('owner/repo','G-001')['status'],'MERGED')
        self.assertTrue(all(row['judgment'] is None for row in self.store.rows('SELECT judgment FROM requirement_states')))

    def test_changed_requirement_does_not_confirm_old_planning_revision(self):
        self.repository.snapshot.return_value=catalog('newbase',[requirement(oid='new')])
        with self.assertRaises(GitError):
            proposal(self.store,self.repository,self.github,self.agent,self.snapshot,'R-001','requirement_changed')
        self.assertIsNone(self.store.rows('SELECT last_planned_source_oid FROM requirement_states')[0]['last_planned_source_oid'])

    def test_latest_user_pr_edit_prevents_close_and_requirement_archive_judgment(self):
        item=pull(head='initial')
        record_pull(self.store,'owner/repo',item,{'kind':'planning','primary_requirement_id':'R-001','plan_ids':['G-001']},input_revision='r1')
        self.agent.call.return_value.decision={'result':'SATISFIED','evidence':'최신 AC 충족 확인'}
        self.github.close.side_effect=GitError('사용자 head 변경')
        with self.assertRaisesRegex(GitError,'사용자'):
            proposal(self.store,self.repository,self.github,self.agent,self.snapshot,'R-001','final_acceptance')
        self.assertNotEqual(self.store.rows('SELECT judgment FROM requirement_states')[0]['judgment'],'SATISFIED')

    def test_close_response_loss_resumes_archive_judgment_without_another_agent(self):
        item=pull(head='initial')
        info={'kind':'planning','primary_requirement_id':'R-001','plan_ids':['G-001']}
        record_pull(self.store,'owner/repo',item,info,input_revision='r1')
        self.agent.call.return_value.decision={'result':'SATISFIED','evidence':'최신 base AC와 테스트 충족'}
        def lost(*args):
            item['state']='closed'
            record_pull(self.store,'owner/repo',item,info,input_revision='r1')
            raise OSError('Close 응답 전에 연결 중단')
        self.github.close.side_effect=lost
        with self.assertRaises(OSError):
            proposal(self.store,self.repository,self.github,self.agent,self.snapshot,'R-001','final_acceptance')
        self.assertEqual(self.store.rows('SELECT judgment FROM requirement_states')[0]['judgment'],'CLOSING')
        self.github.close.side_effect=None
        self.assertTrue(proposal(self.store,self.repository,self.github,self.agent,self.snapshot,'R-001','final_acceptance'))
        self.assertEqual(self.agent.call.call_count,1)
        self.assertEqual(self.store.rows('SELECT judgment FROM requirement_states')[0]['judgment'],'SATISFIED')

    def test_remote_branch_without_pr_reserves_previous_id_and_active_checkpoint_publication(self):
        synchronize(self.store,'owner/repo',catalog('base',[requirement(),plan()]))
        self.repository.plan_branches.return_value=['G-001','G-099']
        self.github.pulls.return_value=[]
        observe_pulls(self.store,self.repository,self.github)
        self.assertTrue(self.store.plan('owner/repo','G-001')['published'])
        self.assertEqual(self.store.rows('SELECT plan_id FROM exec_plan_tombstones'),[{'plan_id':'G-099'}])

    def test_followup_uses_new_branch_and_omits_completed_g_from_proposal(self):
        self.snapshot=catalog('base',[requirement(),plan()])
        synchronize(self.store,'owner/repo',self.snapshot)
        first=pull(merged=True)
        record_pull(self.store,'owner/repo',first,{'kind':'planning','primary_requirement_id':'R-001','plan_ids':['G-001']},input_revision='r1')
        with self.store.transaction() as db:
            db.execute("UPDATE exec_plans SET status='MERGED'")
        (self.workspace/plan().path).write_text(plan().text,encoding='utf-8')
        added=plan('G-002')
        (self.workspace/added.path).write_text(added.text,encoding='utf-8')
        self.repository.snapshot.return_value=self.snapshot
        self.github.ensure_pull.return_value=pull(number=2,plan_ids=['G-002'])
        self.github.ensure_pull.return_value['draft']=False
        self.assertTrue(proposal(self.store,self.repository,self.github,self.agent,self.snapshot,'R-001','final_acceptance'))
        self.assertIn('-after-1',self.repository.prepare.call_args.args[0])
        self.assertEqual(json.loads(self.store.rows('SELECT plan_ids FROM managed_prs WHERE pr_number=2')[0]['plan_ids']),['G-002'])

    def test_planning_conflict_is_a_trigger_once_per_observed_pair(self):
        item=pull()
        info={'kind':'planning','primary_requirement_id':'R-001','plan_ids':['G-001']}
        record_pull(self.store,'owner/repo',item,info)
        item['base']['sha']='advanced-base'
        item['mergeable']=False
        record_pull(self.store,'owner/repo',item,info)
        self.assertEqual(self.store.rows('SELECT judgment FROM requirement_states')[0]['judgment'],'REPLAN')
        with self.store.transaction() as db:
            db.execute("UPDATE requirement_states SET judgment='UNRESOLVED'")
        record_pull(self.store,'owner/repo',item,info)
        self.assertEqual(self.store.rows('SELECT judgment FROM requirement_states')[0]['judgment'],'UNRESOLVED')

    def test_other_base_merge_reserves_history_without_completing_current_g(self):
        synchronize(self.store,'owner/repo',catalog('base',[requirement(),plan()]))
        item=pull(merged=True)
        item['body']=metadata('implementation','R-001',['G-001'])
        item['head']['ref']='loop-manager/G-001'
        item['base']['ref']='another-base'
        self.github.pulls.return_value=[item]
        self.assertEqual(observe_pulls(self.store,self.repository,self.github),[])
        self.assertEqual(self.store.plan('owner/repo','G-001')['status'],'READY')
        self.assertTrue(self.store.rows('SELECT * FROM managed_prs'))

    def test_conflict_cache_reuses_pair_but_open_closed_state_keeps_observing(self):
        info={'kind':'planning','primary_requirement_id':'R-001','plan_ids':['G-001']}
        item=pull()
        record_pull(self.store,'owner/repo',item,info)
        listing=dict(item)
        listing.pop('mergeable')
        self.github.pulls.return_value=[listing]
        observe_pulls(self.store,self.repository,self.github)
        self.github.pull.assert_not_called()
        listing['state']='closed'
        observe_pulls(self.store,self.repository,self.github)
        self.assertEqual(self.store.rows('SELECT state FROM managed_prs')[0]['state'],'CLOSED')

    def test_planning_pr_head_edit_triggers_same_requirement_reassessment(self):
        info={'kind':'planning','primary_requirement_id':'R-001','plan_ids':['G-001']}
        record_pull(self.store,'owner/repo',pull(),info)
        record_pull(self.store,'owner/repo',pull(head='user-edit'),info)
        self.assertEqual(self.store.rows('SELECT judgment FROM requirement_states')[0]['judgment'],'REPLAN')
