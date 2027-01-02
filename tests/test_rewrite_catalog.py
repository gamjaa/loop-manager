from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock

from loop_manager_internal.catalog.workflow import rules,synchronize,observe,history_paths
from loop_manager_internal.git.repository import GitError,GitHub
from loop_manager_internal.storage.state import StateError,Store
from tests.support import document_workflow as example
from tests.test_rewrite_proposals import pull


class WorkflowTests(TestCase):
    def setUp(self):
        directory=TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store=Store(Path(directory.name)/'test.db')
        self.store.initialize()
        self.repo='owner/repo'
        self.store.register(self.repo,None,'remote','main','codex')

    def sync(self,stage,pulls=None,**kw):
        files=example.snapshot(stage) if isinstance(stage,str) else stage
        return synchronize(self.store,self.repo,'base',files,[] if pulls is None else pulls,**kw)

    def test_shared_examples(self):
        result=self.sync('cycle')
        expected=example.EXPECTED['cycle']
        self.assertEqual(result['errors'],[example.CYCLE])
        for key in expected['blocked']:
            self.assertIsNone(self.store.claim(self.repo,key,'READY','WORKING','input'))
        self.assertTrue(self.store.claim(self.repo,expected['independent'],'READY','WORKING','input'))
        for stage in ('merged','withdrawn'):
            result=self.sync(stage,[pull()])
            expected=example.EXPECTED[stage]
            self.assertEqual(sorted(result['completed']),expected['completed'])
            self.assertEqual(sorted(result['cancelled']),expected.get('cancelled',[]))
            for key,deps in expected['waiting'].items():
                self.assertEqual(result['graph'][key],deps)
            if stage=='merged':
                impact=rules.impact(rules.catalog(example.snapshot(stage)),'R-002',result['completed'])
                for key,tasks in example.WITHDRAWAL.items():
                    self.assertEqual(impact[key],tasks)
        self.assertTrue(self.store.claim(self.repo,'T-004','READY','WORKING','input'))
        self.assertIsNone(self.store.claim(self.repo,'T-006','READY','WORKING','input'))
        self.assertEqual(self.store.task(self.repo,'T-003')['status'],'CANCELLED')

    def test_manual_dependency_must_be_merged(self):
        self.sync('merged',[pull(merged=False)])
        with self.assertRaisesRegex(StateError,'선행'):
            self.store.request(self.repo,'T-004','manual_start')
        self.sync('merged',[pull()])
        self.assertTrue(self.store.request(self.repo,'T-004','manual_start'))

    def test_incomplete_pull_observation_keeps_tasks(self):
        self.sync('merged')
        for bad in (dict(pull(),head=None),dict(pull(),state='open'),dict(pull(),head=dict(pull()['head'],sha=''))):
            with self.subTest(bad=bad),self.assertRaises(ValueError):
                self.sync({},[bad])
        github=GitHub(self.repo)
        github.api=Mock(return_value={})
        with self.assertRaises(GitError):
            github.pulls()
        self.assertEqual(self.store.task(self.repo,'T-002')['status'],'READY')

    def test_archive_requires_base_and_evidence(self):
        self.sync('merged',[pull()])
        files={k.replace(example.FILTER,example.FILTER.replace('changes/','changes/archive/')):v
               for k,v in example.snapshot('merged').items()}
        self.assertNotIn('R-002',self.sync(files)['completed'])
        with self.store.transaction() as db:
            db.execute("UPDATE requirements SET status='SATISFIED',archive_commit='commit',archive_tree='tree' "
                       "WHERE requirement_id='R-002'")
        self.assertEqual(self.sync('merged')['graph']['T-001'],['R-002'])
        self.assertEqual(self.sync(files)['graph']['T-001'],[])

    def test_rename_and_retired_id_are_distinct(self):
        files=example.snapshot('merged')
        path=next(path for path in files if '[T-002]' in path)
        old=path.replace('무시','접기')
        rename=f'\0\0\nA\0{path}\0D\0{old}\0'
        self.assertEqual(history_paths(rename,files),[path,old])
        restored=f'\0\0\nA\0{path}\0\0\0\nD\0{old}\0'
        with self.assertRaisesRegex(ValueError,'retired ID: T-002'):
            history_paths(restored,files)
        with self.assertRaises(GitError):
            history_paths(rename[:-1],files)

    def test_cache_rebuild_and_changed_input(self):
        files=example.snapshot('merged')
        self.sync(files)
        self.store.claim(self.repo,'T-003','READY','WORKING','old')
        with self.store.transaction() as db:
            db.execute("UPDATE tasks SET depends_on='[]'")
        files[example.FILTER+'spec.md']+='changed'
        self.sync(files)
        self.assertFalse(self.store.apply(self.repo,'T-003',1,'old','WORKING','VERIFYING'))
        self.assertEqual(self.store.task(self.repo,'T-004')['depends_on'],'["T-002"]')

    def test_incomplete_and_invalid_do_not_cancel(self):
        self.sync('merged')
        with self.assertRaises(GitError):
            self.sync({},complete=False)
        repository=Mock(repo=self.repo)
        for tree in ('truncated','120000 blob a\tdocs\0','100644 blob b\tdocs/changes\0'):
            repository.git.side_effect=['false',tree]
            with self.assertRaises(GitError):
                observe(self.store,repository,Mock())
        files=example.snapshot('merged')
        files[example.FILTER+'requirement.md']='invalid'
        with self.assertRaisesRegex(ValueError,'expected'):
            self.sync(files)
        self.assertEqual(self.store.task(self.repo,'T-003')['status'],'READY')
        self.assertEqual(self.sync({})['graph'],{})
        self.assertEqual(self.store.task(self.repo,'T-003')['status'],'CANCELLED')

    def test_fresh_withdrawal_from_history_and_merge(self):
        result=self.sync('withdrawn',[pull()],history=list(example.snapshot('merged')))
        self.assertEqual(result['completed'],{'T-002'})
        self.assertEqual(result['cancelled'],{'T-003','R-002'})
        self.assertEqual(result['graph']['T-004'],[])
        self.assertTrue(self.store.claim(self.repo,'T-004','READY','WORKING','input'))

    def test_previous_authority_expires_when_prerequisite_is_no_longer_observed(self):
        files=example.snapshot('withdrawn')
        history=list(example.snapshot('merged'))
        self.sync(files,[pull()],history=history)
        generation=self.store.claim(self.repo,'T-004','READY','WORKING','input')
        self.assertIsNotNone(generation)
        self.sync(files,history=history)
        self.assertFalse(self.store.apply(self.repo,'T-004',generation,'input','WORKING','VERIFYING'))

    def test_malformed_task_is_not_deleted_and_independent_task_is_ready(self):
        files=example.snapshot('merged')
        self.sync(files)
        path=next(path for path in files if '[T-003]' in path)
        files[path]='broken'
        result=self.sync(files)
        self.assertTrue(any('T-003' in error for error in result['errors']))
        self.assertNotIn('T-003',result['cancelled'])
        self.assertIsNone(self.store.claim(self.repo,'T-003','READY','WORKING','input'))
        self.assertTrue(self.store.claim(self.repo,'T-007','READY','WORKING','input'))
