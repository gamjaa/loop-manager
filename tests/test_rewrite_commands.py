"""CLI는 실행 잠금·Agent·원격 게시 없이 DB에 직접 접근한다."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from loop_manager_internal.application.direct_commands import build_parser, execute, query
from loop_manager_internal.storage.state import Store, StateError
from loop_manager_internal.catalog.workflow import synchronize
from tests.support.document_workflow import snapshot


class CommandTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.store = Store(self.root/'loop-manager.db')
        self.store.initialize()
        self.store.register('owner/repo',self.root/'project','remote','main','codex')
        synchronize(self.store,'owner/repo','base',snapshot('merged'),[])

    def test_read_commands_do_not_mutate_or_call_external_tools(self):
        with self.store.connect() as db:
            before = '\n'.join(db.iterdump())
        with patch('loop_manager_internal.application.direct_commands.Repository',side_effect=AssertionError), \
                patch('loop_manager_internal.application.direct_commands.command',side_effect=AssertionError):
            for kind in ('list','status','usage','logs'):
                self.assertIsNotNone(query(self.store,kind,'owner/repo'))
        with self.store.connect() as db:
            self.assertEqual(before,'\n'.join(db.iterdump()))

    def test_no_validation_bypass_or_retired_commands(self):
        parser = build_parser()
        with patch('sys.stderr'):
            for argv in (['manual','submit','owner/repo'],['maintenance-review','owner/repo'],
                         ['recover','owner/repo'],['manual','complete','owner/repo','T-007','--skip-verify']):
                with self.assertRaises(SystemExit):
                    parser.parse_args(argv)

    def test_remote_registration_and_reservation_do_not_require_checkout(self):
        parser=build_parser()
        args=parser.parse_args(['add','https://github.com/other/repo.git','--base','main','--provider','agy'])
        with patch('loop_manager_internal.application.direct_commands.command') as command:
            execute(args,self.store,self.root)
            command.assert_called_once_with(['git','check-ref-format','--branch','main'])
        self.assertIsNone(query(self.store,'list','other/repo')[0]['path'])
        args=parser.parse_args(['manual','start','owner/repo','T-007'])
        self.store.pause('*',True)
        with self.assertRaises(StateError):
            execute(args,self.store,self.root)
        self.store.pause('*',False)
        self.assertEqual(execute(args,self.store,self.root),{'branch':'loop-manager/T-007'})
        self.assertIsNone(self.store.task('owner/repo','T-007')['worktree'])

    def test_unknown_usage_is_not_zero(self):
        with self.store.transaction() as db:
            db.execute('INSERT INTO agent_calls(invocation_id,repo,scope,role,provider,model,instruction_hash,created_at) '
                       'VALUES(?,?,?,?,?,?,?,?)',('call','owner/repo','T-007','worker','codex','model','hash',1))
        self.assertIsNone(query(self.store,'usage')[0]['input_tokens'])
