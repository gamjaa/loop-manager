"""공개 진입부의 직접 DB 접근과 설치본 실행을 분리해 검증한다."""
from contextlib import redirect_stdout,redirect_stderr
import io
from pathlib import Path
import tempfile
import unittest

from loop_manager_internal.application.entrypoint import main

class EntryTests(unittest.TestCase):
    def test_init_and_queries_need_no_config_runtime_or_network(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            for command in ('init','list','status','logs','usage','pause','resume'):
                with self.subTest(command=command),redirect_stdout(io.StringIO()):
                    self.assertEqual(main(['--state-dir',str(root/'state'),command],root=root),0)
            self.assertFalse((root/'config').exists())

    def test_missing_database_is_an_error_without_implicit_initialization(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            with redirect_stderr(io.StringIO()) as output:
                self.assertEqual(main(['--state-dir',str(root),'list'],root=root),1)
            self.assertIn('init',output.getvalue())
            self.assertFalse((root/'loop-manager.db').exists())
