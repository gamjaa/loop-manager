"""신규 DB 계약: 운영 데이터 없이 짧은 트랜잭션·경합·재시작을 확인한다."""
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest

from loop_manager_internal.storage.state import Store, StateError, SCHEMA_VERSION


class StateTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'loop-manager.db'
        self.store = Store(self.path, busy_ms=60)
        self.store.initialize()
        self.store.register('owner/repo', '/project', 'git@github.com:owner/repo.git', 'develop', 'codex')
        task_id='T-001'
        with self.store.transaction() as db:
            db.execute("INSERT OR IGNORE INTO requirements(repo,requirement_id,source_path,source_oid) VALUES('owner/repo','R-001','path','oid')")
            db.execute('INSERT INTO tasks(repo,task_id,source_path,source_oid,title,requirement_id,depends_on,'
                       'complexity,risk,priority,branch,ready_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,1)',
                       ('owner/repo',task_id,'path','blob','계획','R-001','[]',
                        'low','low','normal',f'loop-manager/{task_id}'))
            db.execute('INSERT INTO task_runs(repo,task_id) VALUES(?,?)', ('owner/repo',task_id))

    def test_initialization_restart_and_exact_responsibility_tables(self):
        self.store.initialize()
        restarted = Store(self.path)
        self.assertEqual(restarted.task('owner/repo','T-001')['status'], 'READY')
        tables = {row['name'] for row in restarted.rows("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertEqual(tables, {'projects','pause_scopes','tasks','requirements','task_runs',
                                 'agent_calls','validation_receipts','managed_prs','external_jobs',
                                 'notification_outbox','task_tombstones','requirement_reviews','nodes',
                                 'project_nodes','assignments','verified_commits'})
        self.assertNotIn('phase', {row['name'] for row in restarted.rows('PRAGMA table_info(task_runs)')})
        self.assertEqual(restarted.rows('PRAGMA user_version')[0]['user_version'], SCHEMA_VERSION)
        self.assertEqual(restarted.rows('PRAGMA journal_mode')[0]['journal_mode'], 'wal')

    def test_missing_and_legacy_database_are_not_created_or_migrated(self):
        missing = Store(self.path.with_name('missing.db'))
        with self.assertRaises(StateError):
            missing.rows('SELECT 1')
        self.assertFalse(missing.path.exists())
        legacy_path = self.path.with_name('legacy.db')
        with closing(sqlite3.connect(legacy_path)) as db, db:
            db.execute('CREATE TABLE original(value TEXT)')
            db.execute("INSERT INTO original VALUES('보존')")
        legacy = Store(legacy_path)
        with self.assertRaises(StateError):
            legacy.initialize()
        with closing(sqlite3.connect(legacy_path)) as db:
            self.assertEqual(db.execute('SELECT * FROM original').fetchone()[0], '보존')

    def test_wal_reader_during_writer_and_bounded_busy_failure(self):
        with self.store.transaction() as writer:
            writer.execute("UPDATE tasks SET title='미확정' WHERE task_id='T-001'")
            self.assertEqual(Store(self.path).task('owner/repo','T-001')['title'], '계획')
            started = time.monotonic()
            with self.assertRaisesRegex(StateError, 'locked'):
                Store(self.path,busy_ms=60).pause('*',True)
            self.assertLess(time.monotonic()-started, 1)
        self.assertEqual(self.store.task('owner/repo','T-001')['title'], '미확정')
        self.store.pause('*',True)

    def test_exception_rolls_back_and_releases_writer(self):
        with self.assertRaisesRegex(RuntimeError, '중단'):
            with self.store.transaction() as db:
                db.execute("UPDATE tasks SET status='WORKING'")
                raise RuntimeError('중단')
        self.assertEqual(self.store.task('owner/repo','T-001')['status'], 'READY')
        self.store.pause('*',True)

    def test_competing_claims_have_one_winner_and_cancel_rejects_late_result(self):
        barrier = threading.Barrier(2)
        results = []
        def claim():
            barrier.wait()
            results.append(Store(self.path).claim('owner/repo','T-001','READY','WORKING','input'))
        threads = [threading.Thread(target=claim) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sorted(value for value in results if value is not None), [1])
        self.assertEqual(results.count(None), 1)
        self.store.cancel('owner/repo','T-001','revision','삭제 확인')
        self.assertFalse(self.store.apply('owner/repo','T-001',1,'input','WORKING','VERIFYING'))
        self.assertEqual(self.store.task('owner/repo','T-001')['status'], 'CANCELLED')
        self.assertEqual(len(self.store.rows('SELECT * FROM task_tombstones')), 1)

    def test_pause_resume_and_manual_reservation_are_seen_before_claim(self):
        self.store.pause('*',True)
        self.assertIsNone(self.store.claim('owner/repo','T-001','READY','WORKING','input'))
        self.store.pause('*',False)
        self.store.request('owner/repo','T-001','manual_start')
        self.assertIsNone(self.store.claim('owner/repo','T-001','READY','WORKING','input'))
        self.assertEqual(self.store.task('owner/repo','T-001')['manual_mode'],'MANUAL_WORKING')
        self.assertIsNone(self.store.task('owner/repo','T-001')['worktree'])
        self.assertFalse(self.store.rows('SELECT * FROM notification_outbox'))

    def test_pathless_project_extensions_and_one_open_pull(self):
        self.store.register('x/y',None,'remote','main','agy')
        with self.store.transaction() as db:
            self.assertIsNone(db.execute("SELECT path FROM projects WHERE repo='x/y'").fetchone()[0])
            db.execute("INSERT INTO nodes(name,models,availability,recheck_at) VALUES('n','[]','{}',10)")
            db.execute("INSERT INTO project_nodes(repo,node) VALUES('x/y','n')")
            for role in ('worker','reviewer','final_review','verify_init'):
                db.execute("INSERT INTO agent_calls(invocation_id,role,node,provider,repo,scope,model,created_at) "
                           "VALUES(?,?,'n','agy','x/y','T-001','model',1)",(role,role))
            insert = ("INSERT INTO managed_prs(repo,pr_number,task_id,branch,url,head_sha,state,draft) "
                      "VALUES('owner/repo',?,'T-001','branch','url','head',?,0)")
            db.execute(insert,(1,'CLOSED'))
            db.execute(insert,(2,'OPEN'))
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute(insert,(3,'OPEN'))
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("UPDATE tasks SET requirement_id='R-002'")

    def test_old_version_and_removed_settings_preserved(self):
        from loop_manager_internal.config.settings import Settings
        with self.store.transaction() as db:
            db.execute('PRAGMA user_version=3')
        original=self.path.read_bytes()
        with self.assertRaisesRegex(StateError,'loop-manager.db.*init'):
            self.store.initialize()
        self.assertEqual(original,self.path.read_bytes())
        path=self.path.with_name('old.ini')
        for content in ('[loop]\nmode=all','[loop]\nmax_workers=3','[accounts]','[agy.roles]\nplanner=x',
                        '[owner/repo]','[owner/repo/G-001]','[node:foo]','[node]\nroles=worker,planner'):
            with self.subTest(content=content):
                path.write_text(content,encoding='utf8')
                with self.assertRaisesRegex(ValueError,'old.ini.*폐기'):
                    Settings(path)
                self.assertEqual(path.read_text(encoding='utf8'),content)
        self.assertEqual(Settings(Path(__file__).parents[1]/'config/config.ini.example').max_ai,3)

    def test_async_result_and_outbox_are_atomic_and_request_scoped(self):
        with self.store.transaction() as db:
            db.execute("UPDATE tasks SET status='BLOCKED'")
        request = self.store.request('owner/repo','T-001','unblock')
        self.assertEqual(request,self.store.request('owner/repo','T-001','unblock'))
        with self.assertRaises(StateError):
            self.store.request('owner/repo','T-001','manual_start')
        original_notify = self.store.notify
        self.store.notify = lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError('전송 의도 중단'))
        with self.assertRaises(RuntimeError):
            self.store.finish_request('owner/repo','T-001',request,'재개 불가: 판단 필요')
        self.assertIsNone(self.store.task('owner/repo','T-001')['request_result'])
        self.store.notify = original_notify
        self.assertTrue(self.store.finish_request('owner/repo','T-001',request,'재개 불가: 판단 필요'))
        self.assertFalse(self.store.finish_request('owner/repo','T-001',request,'늦은 성공'))
        self.assertEqual(len(self.store.rows('SELECT * FROM notification_outbox')), 1)
        next_request = self.store.request('owner/repo','T-001','unblock')
        self.assertNotEqual(request,next_request)
        self.assertFalse(self.store.finish_request('owner/repo','T-001',request,'이전 결과'))
        self.assertTrue(self.store.finish_request('owner/repo','T-001',next_request,'새 결과'))
        self.assertEqual(len(self.store.rows('SELECT * FROM notification_outbox')), 2)

    def test_validation_receipt_only_written_with_current_result(self):
        generation = self.store.claim('owner/repo','T-001','READY','VERIFYING','candidate')
        self.assertFalse(self.store.apply('owner/repo','T-001',generation,'old','VERIFYING','REVIEWING',
                                         stage='verify',evidence='PASS'))
        self.assertFalse(self.store.rows('SELECT * FROM validation_receipts'))
        self.assertTrue(self.store.apply('owner/repo','T-001',generation,'candidate','VERIFYING','REVIEWING',
                                        stage='verify',evidence='정상 종료 확인'))
        self.assertEqual(self.store.rows('SELECT * FROM validation_receipts')[0]['success'], 1)


if __name__ == '__main__':
    unittest.main()
