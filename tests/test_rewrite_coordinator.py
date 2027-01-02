import argparse
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from loop_manager_internal.application import coordinator
from loop_manager_internal.application.entrypoint import main
from loop_manager_internal.catalog.workflow import synchronize
from loop_manager_internal.runtime.process_lock import process_lock,ProcessLockBusyError
from loop_manager_internal.storage.state import Store
from tests.support.document_workflow import snapshot


class CoordinatorTests(TestCase):
    def setUp(self):
        directory=TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root=Path(__file__).resolve().parents[1]
        self.state=Path(directory.name)
        self.store=Store(self.state/'loop-manager.db')
        self.store.initialize()
        self.store.register('owner/repo',None,'remote','main','codex')
        self.args=argparse.Namespace(repositories=['owner/repo'],skip_if_running=False)

    def standalone(self):
        return coordinator.run(self.args,self.store,self.state,self.root,self.root/'config/config.ini.example')

    def test_installed_local_node_and_pause(self):
        def observe(store,repository,github,*,timeout):
            synchronize(store,repository.repo,'base',snapshot('cycle'),[])
        def execute(task,state,root,settings,authorized):
            self.assertTrue(authorized())
            self.assertEqual(root,self.root)
            return dict(outcome='blocked',evidence='mock')
        with patch('loop_manager_internal.catalog.workflow.observe',side_effect=observe) as observation, \
             patch.object(coordinator.node,'execute',side_effect=execute) as worker, \
             patch.object(coordinator.direct_commands,'output'):
            self.store.pause('*',True)
            self.assertEqual(self.standalone(),0)
            observation.assert_not_called()
            self.store.pause('*',False)
            self.assertEqual(self.standalone(),0)
            self.assertTrue(worker.called)
            self.assertEqual(self.store.task('owner/repo','T-007')['status'],'BLOCKED')
            self.assertEqual(self.store.task('owner/repo','T-001')['status'],'READY')

    def test_lock_and_url_choose_mode(self):
        with process_lock(self.state):
            with self.assertRaises(ProcessLockBusyError):
                self.standalone()
            self.args.skip_if_running=True
            self.assertEqual(self.standalone(),0)
        args=['--state-dir',str(self.state),'status']
        with patch.dict('os.environ',LOOP_MASTER_URL=''),patch.object(coordinator.direct_commands,'output'):
            self.assertEqual(main(args,root=self.root),0)
        with patch.dict('os.environ',LOOP_MASTER_URL='https://master'), \
             patch('loop_manager_internal.application.cluster.dispatch',return_value=0) as dispatch:
            self.assertEqual(main(args,root=self.root),0)
            dispatch.assert_called_once()
