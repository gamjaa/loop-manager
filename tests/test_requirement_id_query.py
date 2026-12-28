from contextlib import ExitStack, redirect_stderr, redirect_stdout
import io
import json
import shutil
import os
import runpy
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock
import urllib.request

from loop_manager_internal.catalog import frontmatter as shared_frontmatter

ROOT = Path(__file__).resolve().parents[1]
TOOL = runpy.run_path(
    str(ROOT / ".agents/skills/product-design/scripts/next_requirement_id.py")
)


class RequirementIdQueryTest(unittest.TestCase):
    def _run(self, root: Path) -> tuple[int, str, str]:
        stdout = io.StringIO()
        stderr = io.StringIO()
        with (
            mock.patch.object(Path, "cwd", return_value=root),
            mock.patch.object(sys, "argv", ["next_requirement_id.py"]),
            redirect_stdout(stdout),
            redirect_stderr(stderr),
        ):
            status = TOOL["main"]()
        return status, stdout.getvalue(), stderr.getvalue()

    def _write(self, root: Path, relative: str, content: str | bytes) -> Path:
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content, encoding="utf-8")
        return path

    def test_empty_active_directory_and_absent_archive_return_r001(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "docs/requirements").mkdir(parents=True)

            status, stdout, stderr = self._run(root)

            self.assertEqual((status, stdout, stderr), (0, "R-001\n", ""))
            self.assertFalse((root / "docs/requirements/archive").exists())
            self.assertEqual(tuple((root / "docs/requirements").iterdir()), ())

    def test_source_ids_include_archive_and_untracked_files_without_mutation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self._write(root, "docs/requirements/one.md", "# [R-008] Duplicate\n")
            self._write(root, "docs/requirements/two.md", "# [R-008] Duplicate\n")
            self._write(root, "docs/requirements/legacy.md", "# [R-012] Legacy title\n")
            self._write(
                root,
                "docs/requirements/mismatch.md",
                "---\nid: R-100\ntitle: Frontmatter title\n---\n"
                "# [R-012] Body title\n",
            )
            self._write(
                root,
                "docs/requirements/archive/old.md",
                "# [R-015] Archived title\n",
            )
            before = {
                path.relative_to(root): path.read_bytes()
                for path in root.rglob("*")
                if path.is_file()
            }

            status, stdout, stderr = self._run(root)

            after = {
                path.relative_to(root): path.read_bytes()
                for path in root.rglob("*")
                if path.is_file()
            }
            self.assertEqual((status, stdout, stderr), (0, "R-101\n", ""))
            self.assertEqual(after, before)
            self.assertFalse((root / ".git").exists())
            self.assertEqual(
                TOOL["requirement_identity"](
                    (root / "docs/requirements/mismatch.md").read_text(encoding="utf-8")
                ),
                ("R-100", "Frontmatter title"),
            )
            self.assertEqual(
                TOOL["requirement_identity"]("# [R-012] Legacy title\n"),
                ("R-012", "Legacy title"),
            )

    def test_skill_and_manager_own_independent_compatible_identity_parsers(self):
        skill_parser = TOOL["parse_frontmatter"]
        self.assertNotEqual(
            Path(skill_parser.__code__.co_filename).resolve(),
            Path(shared_frontmatter.parse_frontmatter.__code__.co_filename).resolve(),
        )
        self.assertNotEqual(
            Path(TOOL["requirement_identity"].__code__.co_filename).resolve(),
            Path(shared_frontmatter.requirement_identity.__code__.co_filename).resolve(),
        )
        invalid_key = "---\nnot a key: value\n---\n"
        with self.assertRaisesRegex(TOOL["RequirementIdError"], "frontmatter key"):
            TOOL["requirement_identity"](invalid_key)
        with self.assertRaisesRegex(RuntimeError, "frontmatter key"):
            shared_frontmatter.parse_frontmatter(invalid_key)

    def test_deployed_skill_uses_colocated_parser_without_manager_package(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "대상 프로젝트"
            script_directory = Path(directory) / "user home/.agents/skills/product-design/scripts"
            script_directory.mkdir(parents=True)
            script = script_directory / "next_requirement_id.py"
            script.write_bytes(Path(TOOL["__file__"]).read_bytes())
            parser = script_directory / "requirement_documents.py"
            parser.write_bytes((Path(TOOL["__file__"]).parent / parser.name).read_bytes())
            self._write(root, "docs/requirements/one.md", "# [R-009] One\n")
            before = {
                path.relative_to(root): path.read_bytes()
                for path in root.rglob("*")
                if path.is_file()
            }

            original_import = __import__

            def reject_manager_import(name, *args, **kwargs):
                if name == "loop_manager_internal" or name.startswith("loop_manager_internal."):
                    raise AssertionError(f"unexpected Manager dependency: {name}")
                return original_import(name, *args, **kwargs)

            with (
                mock.patch("builtins.__import__", side_effect=reject_manager_import),
                mock.patch.object(Path, "cwd", return_value=root),
                mock.patch.object(sys, "argv", ["next_requirement_id.py"]),
                redirect_stdout(io.StringIO()) as stdout,
                redirect_stderr(io.StringIO()) as stderr,
            ):
                deployed_tool = runpy.run_path(str(script))
                status = deployed_tool["main"]()

            after = {
                path.relative_to(root): path.read_bytes()
                for path in root.rglob("*")
                if path.is_file()
            }
            self.assertEqual((status, stdout.getvalue(), stderr.getvalue()), (0, "R-010\n", ""))
            self.assertEqual(after, before)

    def test_standalone_design_inventory_reads_local_changes_and_fails_without_partial_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "대상 프로젝트"
            root.mkdir()
            skill = Path(directory) / "user home/.agents/skills/product-design"
            shutil.copytree(ROOT / ".agents/skills/product-design", skill)
            self.assertIn("name: product-design", (skill / "SKILL.md").read_text(encoding="utf-8"))
            for name in ("PRODUCT", "ARCHITECTURE", "DESIGN", "REQUIREMENT"):
                self.assertTrue((skill / "templates" / f"{name}.template.md").is_file())
            script = skill / "scripts/read_designs.py"
            tool = runpy.run_path(str(script))
            requirements = runpy.run_path(str(skill / "scripts/read_requirements.py"))
            self._write(root, "docs/requirements/change.md", "# [R-001] Change\n## Summary\n목표\n## Context\n배경")
            self.assertEqual(requirements["read_requirements"](root)["requirements"],
                             [{"path": "docs/requirements/change.md", "title": "Change", "summary": "목표"}])
            query = tool["read_designs"]
            self.assertEqual(query(root), {"designs": []})
            (root / "docs/design").mkdir(parents=True)
            self.assertEqual(query(root), {"designs": []})
            self._write(root, "docs/design/sub/ignored.md", "# Other")
            self._write(root, "docs/design/orders.md", "# Orders\n## States\nactive")
            name = "docs/design/payment.md"
            pay = self._write(root, name, "\ufeff~~~\n# Example\n## Summary\n~~~\n# Payment\n"
                              "## Summary\n승인\n취소\n## Rules\n상세")
            with mock.patch.object(Path, "cwd", return_value=root), mock.patch.object(sys, "argv", [str(script)]):
                with redirect_stdout(io.StringIO()) as output:
                    self.assertEqual(tool["main"](), 0)
                self.assertEqual(json.loads(output.getvalue()), {"designs": [
                    {"path": "docs/design/orders.md", "title": "Orders"},
                    {"path": name, "title": "Payment", "summary": "승인\n취소"}]})
                pay.write_text("# Payment\n## Summary\n수정", encoding="utf-8")
                self.assertEqual(query(root)["designs"][1]["summary"], "수정")
                pay.write_bytes(b"\xff")
                with redirect_stdout(io.StringIO()) as output, redirect_stderr(io.StringIO()) as errors:
                    self.assertEqual(tool["main"](), 1)
                self.assertEqual(output.getvalue(), "")
                self.assertIn("payment.md", errors.getvalue())

    def test_invalid_documents_fail_without_partial_stdout(self):
        invalid_documents = (
            ("unterminated frontmatter", b"---\nid: R-002\ntitle: Broken\n"),
            ("duplicate key", "---\nid: R-002\nid: R-003\ntitle: Broken\n---\n"),
            ("missing title", "---\nid: R-002\n---\n# [R-002] Body\n"),
            ("invalid ID", "---\nid: G-002\ntitle: Broken\n---\n"),
            ("malformed heading", "# Missing ID\n"),
            ("invalid encoding", b"\xff"),
        )
        for name, invalid in invalid_documents:
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                self._write(root, "docs/requirements/good.md", "# [R-010] Good\n")
                self._write(root, "docs/requirements/bad.md", invalid)

                status, stdout, stderr = self._run(root)

                self.assertEqual(status, 1)
                self.assertEqual(stdout, "")
                self.assertIn("Requirement ID 조회 오류:", stderr)

    def test_missing_active_directory_and_read_failure_return_errors(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            status, stdout, stderr = self._run(root)
            self.assertEqual(status, 1)
            self.assertEqual(stdout, "")
            self.assertIn("활성 Requirement 디렉터리가 없습니다", stderr)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = self._write(root, "docs/requirements/blocked.md", "# [R-009] Blocked\n")
            read_bytes = Path.read_bytes

            def deny_target(path: Path) -> bytes:
                if path == target:
                    raise PermissionError("denied")
                return read_bytes(path)

            with mock.patch.object(Path, "read_bytes", deny_target):
                status, stdout, stderr = self._run(root)

            self.assertEqual(status, 1)
            self.assertEqual(stdout, "")
            self.assertIn("Requirement 파일을 읽을 수 없습니다", stderr)

    def test_lookup_does_not_call_git_database_network_or_agent_process(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self._write(root, "docs/requirements/one.md", "# [R-001] One\n")
            with ExitStack() as guards:
                for target in (
                    "subprocess.run",
                    "subprocess.Popen",
                    "sqlite3.connect",
                    "urllib.request.urlopen",
                    "os.system",
                ):
                    guards.enter_context(
                        mock.patch(target, side_effect=AssertionError(f"unexpected call: {target}"))
                    )
                status, stdout, stderr = self._run(root)

            self.assertEqual((status, stdout, stderr), (0, "R-002\n", ""))


if __name__ == "__main__":
    unittest.main()
