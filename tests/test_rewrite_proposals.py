from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock

from loop_manager_internal.git import implementation as pr
from loop_manager_internal.storage.state import Store


def pull(task='T-002',owner='R-002',merged=True):
    return dict(number=2,head=dict(ref='loop-manager/'+task,sha='a'*40,repo=dict(full_name='owner/repo')),
                base=dict(ref='main',sha='b'*40),state='closed' if merged else 'open',
                merged_at='now' if merged else None,html_url='url',body=pr.metadata(owner,task,'a'*40))


class ImplementationTests(TestCase):
    def setUp(self):
        directory=TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store=Store(Path(directory.name)/'test.db')
        self.store.initialize()
        self.repo='owner/repo'
        self.store.register(self.repo,None,'remote','main','agy')
        with self.store.transaction() as db:
            db.execute("INSERT INTO requirements(repo,requirement_id,source_path,source_oid) VALUES(?,'R-002','path','oid')",(self.repo,))
            db.execute("INSERT INTO tasks(repo,task_id,requirement_id,source_path,source_oid,title,depends_on,"
                       "complexity,risk,priority,branch) VALUES(?,'T-002','R-002','path','oid','task','[]','low','low','normal','branch')",(self.repo,))
            db.execute("INSERT INTO task_runs(repo,task_id) VALUES(?,'T-002')",(self.repo,))

    def test_identity_and_merge_evidence(self):
        owners={'T-002':'R-002'}
        item=pull()
        self.assertEqual(pr.classify(item,self.repo,'main',owners),'T-002')
        self.assertIsNone(pr.classify(item,self.repo,'other',owners))
        self.assertIsNone(pr.classify(item,'fork/repo','main',owners))
        self.assertIsNone(pr.classify(pull(owner='R-003'),self.repo,'main',owners))
        self.assertIsNone(pr.classify(dict(item,body=item['body']*2),self.repo,'main',owners))
        item['head']['sha']='c'*40
        with self.store.transaction() as db:
            pr.record_pull(db,self.repo,dict(item,merged_at=None),'T-002')
            self.assertEqual(db.execute('SELECT status FROM tasks').fetchone()[0],'BLOCKED')
            pr.record_pull(db,self.repo,item,'T-002')
            self.assertIsNone(db.execute('SELECT validated_head FROM managed_prs').fetchone()[0])
            self.assertEqual(db.execute('SELECT merged_head_sha FROM task_runs').fetchone()[0],'c'*40)

    def test_feedback_retry_deduplication_and_usage(self):
        github=Mock(repo=self.repo,comment_versions={})
        item=dict(pull(merged=False),updated_at='now',comments=1)
        message='<!-- loop-manager:note '+'b'*32+' '+'a'*40+' USER_DECISION -->\nquestion'
        github.api.side_effect=[RuntimeError(),[dict(author_association='OWNER',body=message)]]
        for _ in range(3):
            pr.receive(self.store,github,item,'T-002')
        self.assertEqual(github.api.call_count,2)
        self.assertEqual(self.store.task(self.repo,'T-002')['status'],'BLOCKED')
        self.assertEqual(len(self.store.rows('SELECT * FROM notification_outbox')),1)
        with self.store.transaction() as db:
            db.execute("INSERT INTO agent_calls(invocation_id,repo,scope,role,provider,model,created_at,input_tokens) "
                       "VALUES('id',?,'T-002','worker','agy','model',1,42)",(self.repo,))
        self.assertIn('worker | agy | model | 1 | 42 | 확인 불가',pr.usage_body(self.store,self.repo,'T-002'))
