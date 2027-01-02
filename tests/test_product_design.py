"""Standalone skill contracts, with no Manager import."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from tests.support import document_workflow as example


SKILL = Path(__file__).resolve().parents[1] / "skills/product-design"
spec = importlib.util.spec_from_file_location("rules", SKILL / "scripts/requirement_documents.py")
rules = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rules)


class DocumentTests(unittest.TestCase):
    def test_templates(self):
        templates = {p.name.split(".")[0]: p.read_text(encoding="utf-8")
                     for p in (SKILL / "templates").glob("*.template.md")}
        self.assertEqual(set(templates), set(rules.REQUIRED))
        for kind, required in rules.REQUIRED.items():
            self.assertIn("# ", templates[kind])
            for section in required:
                self.assertIn("## " + section + "\n", templates[kind])
        self.assertEqual(rules.task_fields(templates["TASK"])["priority"], "normal")
        for name in ("Progress", "Decision Log", "draft"):
            self.assertNotIn(name, templates["TASK"])

    def test_titles_ids_archive_and_owner(self):
        files = example.snapshot("merged")
        path = next(p for p in files if "[T-002]" in p)
        for bad in ("T-000", "T-0001", "R-001", "T-01"):
            with self.assertRaises(ValueError):
                rules.location(path.replace("T-002", bad))
        for bad in ("R-000", "R-0001", "R-01"):
            with self.assertRaises(ValueError):
                rules.location(path.replace("R-002", bad))
        renamed = path.replace("무시", "접기")
        with self.assertRaisesRegex(ValueError, "expected"):
            rules.parse_document(renamed, files[path])
        with self.assertRaisesRegex(ValueError, "duplicate"):
            rules.catalog(files | {renamed: files[path].replace("무시", "접기")})
        moved = {p.replace("changes/", "changes/archive/").replace("검색 옵션", "필터"):
                 text.replace("검색 옵션", "필터") for p, text in files.items()}
        self.assertTrue(rules.catalog(moved)["T-002"]["archived"])
        self.assertEqual(rules.check_history(moved, files, files), [])
        self.assertIn("T-002: changed owner", rules.check_history(
            [path.replace(example.FILTER, example.REPORT)], files, files))
        self.assertIn("T-002: retired ID", rules.check_history([path], files, files.keys() - {path}))
        self.assertEqual(rules.candidates(moved, []), {"R": "R-004", "T": "T-008"})
        with self.assertRaisesRegex(ValueError, "duplicate"):
            rules.catalog(files | moved)
        with self.assertRaisesRegex(ValueError, "missing requirement"):
            rules.catalog({path: files[path]})

    def test_format_and_coverage(self):
        files = example.snapshot("merged")
        path = next(p for p in files if "[T-002]" in p)
        text = files[path]
        for before, after in [("risk: medium", field) for field in (
                "risk: low\nrisk: high", "risk: low\ndraft: true", "risk: []", "risk: normal",
                "complexity: critical", "sources: []")] + [
                ("depends_on: []", "depends_on:"), ("[]", "[R-001]"), ("[]", "\n  - T-0001"),
                ("## Validation", "~~~\n## Validation"), ("AC-01", "AC-00")]:
            with self.subTest(after=after), self.assertRaises(ValueError):
                rules.parse_document(path, text.replace(before, after))
        req = example.EXPORT + "requirement.md"
        with self.assertRaisesRegex(ValueError, "duplicate AC"):
            rules.parse_document(req, files[req].replace("AC-02", "AC-01"))
        with self.assertRaisesRegex(ValueError, "missing AC"):
            rules.parse_document(req, files[req] + "\n- 누락")
        files[path] = text.replace("AC-01", "AC-99")
        gaps, errors = rules.coverage(rules.catalog(files), [("R-001", "AC-02")])
        self.assertEqual(gaps, ["R-002/AC-01"])
        self.assertEqual(errors, ["T-002: unknown R-002/AC-99"])

    def test_ac_examples_do_not_assign_work(self):
        files = example.snapshot("merged")
        path = next(p for p in files if "[T-001]" in p)
        example_block = "~~~text\n- AC-02 example\n~~~\n\n"
        files[path] = files[path].replace("## Implementation", example_block + "## Implementation")
        self.assertEqual(rules.coverage(rules.catalog(files)), (["R-001/AC-02"], []))
        for heading in ("Progress", "Decision Log"):
            with self.assertRaisesRegex(ValueError, heading):
                rules.parse_document(path, files[path] + f"\n## {heading}\nold")

    def test_summaries_and_dependency_errors(self):
        path = "docs/domains/x.md"
        text = "\ufeff# X\r\n~~~\r\n## Summary\r\n~~~\r\n<!-- ## Summary -->\r\n## Summary\r\nA\r\n## End"
        self.assertEqual(rules.parse_document(path, text)["summary"], "A")
        self.assertEqual(rules.parse_document(path, "", strict=False)["summary"], "")
        docs = rules.catalog(example.snapshot("merged"))
        docs["T-001"]["depends_on"] = ["T-001", "R-001", "T-099", "T-003"]
        _, errors = rules.dependency_graph(docs, cancelled=["T-003"])
        for expected in ("self dependency T-001", "self dependency R-001", "missing T-099", "cancelled T-003"):
            self.assertIn("T-001: " + expected, errors)

    def test_shared_workflow(self):
        docs = rules.catalog(example.snapshot("cycle"))
        graph, errors = rules.dependency_graph(docs)
        self.assertEqual(errors, [example.CYCLE])
        self.assertEqual(graph[example.EXPECTED["cycle"]["independent"]], [])
        self.assertEqual(rules.dependency_graph(docs, ["T-002", "R-002"])[0]["T-001"], [])
        self.assertFalse(rules.dependency_graph(docs, ["T-002"])[1])
        for stage in ("merged", "withdrawn"):
            expected = example.EXPECTED[stage]
            docs = rules.catalog(example.snapshot(stage))
            graph, errors = rules.dependency_graph(docs, expected["completed"], expected.get("cancelled", []))
            for key, deps in expected["waiting"].items():
                self.assertEqual(graph[key], deps)
            self.assertEqual(docs["T-004"]["depends_on"], ["T-002"])
            if stage == "merged":
                self.assertFalse(errors)
                impact = rules.impact(docs, "R-002", ["T-002"])
                for key, tasks in example.WITHDRAWAL.items():
                    self.assertEqual(impact[key], tasks)
                self.assertEqual(rules.impact(docs, "T-006")["prerequisites"], ["T-003", "T-005"])
                self.assertEqual(rules.candidates(example.snapshot(stage), [])["T"], "T-008")
            else:
                self.assertEqual(errors, ["T-001: cancelled R-002"])
                self.assertEqual(docs["T-008"]["owner"], "R-003")


class StandaloneTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "이름 검색"
        self.root.mkdir()
        self.skill = Path(temp.name) / "skills/product-design"
        shutil.copytree(SKILL, self.skill, ignore=shutil.ignore_patterns("__pycache__"))
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTHON", "LOOP_", "GIT_"))}

    def run_tool(self, *args, text="", status=0):
        result = subprocess.run([sys.executable, "-B", "-S", self.skill / "scripts/documents.py", *args],
                                input=text.encode(), cwd=self.root, env=self.env, capture_output=True)
        self.assertEqual(result.returncode, status, result.stderr + result.stdout)
        return result.stdout.decode()

    def put(self, files):
        for name, text in files.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")

    def test_single_file_and_project_template(self):
        self.assertEqual(json.loads(self.run_tool("list")), [])
        name = "docs/PRODUCT.md"
        self.run_tool("create", name, text=example.CURRENT[name])
        self.assertEqual(list((self.root / "docs").iterdir()), [self.root / name])
        self.put({"docs/PRODUCT.template.md": "# Custom\n"})
        self.assertEqual(self.run_tool("template", "PRODUCT"), "# Custom\n")
        self.assertIn("## Detailed Behavior", self.run_tool("template", "SPEC"))
        self.run_tool("create", name, text="overwrite")
        self.assertEqual((self.root / name).read_text(encoding="utf-8"), example.CURRENT[name])
        self.assertEqual((self.root / "docs/PRODUCT.template.md").read_text(), "# Custom\n")
        self.assertFalse(json.loads(self.run_tool("next"))["history_complete"])
        self.assertFalse(self.run_tool("create", "docs/domains/../PRODUCT.md", status=1))

    def test_existing_project_and_revision(self):
        self.put(example.SOURCE)
        subprocess.run([sys.executable, "-B", "-S", "-m", "unittest", "test_search"],
                       cwd=self.root, env=self.env, check=True, capture_output=True)
        product = self.root / "docs/PRODUCT.md"
        self.assertTrue(example.CURRENT["docs/PRODUCT.md"].startswith(product.read_text(encoding="utf-8")))
        product.write_text(example.CURRENT["docs/PRODUCT.md"], encoding="utf-8")
        for path, text in example.CURRENT.items():
            if path != "docs/PRODUCT.md":
                self.run_tool("create", path, text=text)
        files = example.snapshot("merged")
        req = example.EXPORT + "requirement.md"
        self.run_tool("create", req, text=files[req].replace(example.RESOLUTION, example.CONFLICT))
        self.assertIn(example.CONFLICT, self.run_tool("list"))
        self.put({example.FILTER + "requirement.md": files[example.FILTER + "requirement.md"]})
        self.assertIn("빈 입력 제외", self.run_tool("list"))
        self.put({req: files[req], "docs/domains/nested/ignore.md": "# bad"})
        for name, text in files.items():
            if name.endswith("spec.md") or "/tasks/" in name or name.startswith(example.REPORT):
                self.run_tool("create", name, text=text)
        self.assertFalse((self.root / (example.EXPORT + "spec.md")).exists())
        impact = json.loads(self.run_tool("impact", "R-002", "--completed", "T-002"))
        for key, expected in example.WITHDRAWAL.items():
            self.assertEqual(impact[key], expected)
        self.assertNotIn(example.CONFLICT, self.run_tool("list"))
        tasks = json.loads(self.run_tool("tasks", "R-001"))
        self.assertEqual(len(tasks), 1)
        self.assertNotIn("기존 호출자", tasks[0]["objective"])
        self.assertEqual(tasks[0]["depends_on"], ["R-002"])
        check = json.loads(self.run_tool("check", "--completed", "T-002"))
        self.assertEqual(check["uncovered"], ["R-001/AC-02"])
        self.assertEqual(json.loads(self.run_tool("check", "--satisfied", "R-001/AC-02"))["uncovered"], [])
        (self.root / req).write_bytes(b"\xff")
        self.assertEqual(self.run_tool("list", status=1), "")

    def test_real_deleted_history_untracked_and_base_collision(self):
        def git(*args):
            subprocess.run(["git", *args], cwd=self.root, env=self.env, check=True, capture_output=True)

        git("init", "-q")
        git("config", "user.name", "Test")
        git("config", "user.email", "test@example.invalid")
        old = "docs/changes/[R-999] 제거/tasks/[T-022] 제거.md"
        self.put({old: "deleted"})
        git("add", "docs")
        git("commit", "-qm", "old")
        (self.root / old).unlink()
        self.put(example.snapshot("merged"))
        git("add", "-A")
        git("commit", "-qm", "base")
        self.put(example.requirement("docs/changes/archive/[R-010] 보관/", "문제", "결과", "확인"))
        self.put(example.task(example.EXPORT, 25, "추가", [], 1, "추가 결과", "copy"))
        result = json.loads(self.run_tool("next"))
        self.assertTrue(result["history_complete"])
        self.assertEqual(result["candidates"], {"R": "R-1000", "T": "T-026"})
        self.assertEqual(json.loads(self.run_tool("check", "--new", "T-002", status=1))["errors"],
                         ["T-002: base collision"])
        self.put(example.task(example.REPORT, 25, "충돌", [], 1, "다른 결과", "report"))
        self.assertEqual(self.run_tool("check", status=1), "")
        self.assertEqual(json.loads(self.run_tool("next"))["candidates"]["T"], "T-026")
