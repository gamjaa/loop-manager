"""Local I/O for product-design. Run from the project root."""
import argparse
import json
from pathlib import Path
import re
import stat
import subprocess
import sys

import requirement_documents as rules


def mode(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return 0
    if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT or stat.S_ISLNK(info.st_mode):
        raise ValueError(f"linked path: {path}")
    return info.st_mode


def entries(directory):
    if not mode(directory):
        return []
    return sorted(directory.iterdir())


def read(path):
    if not stat.S_ISREG(mode(path)):
        raise ValueError(f"not a regular file: {path}")
    return path.read_text(encoding="utf-8-sig")


def document_paths():
    docs = Path("docs")
    mode(docs)
    paths = [docs / name for name in ("PRODUCT.md", "ARCHITECTURE.md") if mode(docs / name)]
    paths.extend(p for p in entries(docs / "domains") if p.suffix == ".md")
    changes = docs / "changes"
    for directory in (changes, changes / "archive"):
        for folder in entries(directory):
            if folder == changes / "archive":
                continue
            if not stat.S_ISDIR(mode(folder)):
                if folder.suffix == ".md":
                    raise ValueError(f"unexpected document: {folder}")
                continue
            for item in entries(folder):
                if item.name == "tasks":
                    paths.extend(p for p in entries(item) if p.suffix == ".md")
                elif item.suffix == ".md":
                    paths.append(item)
    return paths


def snapshot():
    return {path.as_posix(): read(path) for path in document_paths()}


def git(*args):
    return subprocess.run(["git", *args], check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE).stdout.decode("utf-8")


def history(base):
    current = []
    paths = []
    try:
        sha = git("rev-parse", "--verify", "--end-of-options", base + "^{commit}").strip()
        current = git("ls-tree", "-rz", "--name-only", sha, "--", "docs/changes/").split("\0")
        paths = git("log", "--root", "--first-parent", "--diff-merges=first-parent", "--no-renames",
                    "--name-only", "--format=", "-z", sha, "--", "docs/changes/").split("\0")
        return paths, current, git("rev-parse", "--is-shallow-repository").strip() == "false"
    except (FileNotFoundError, subprocess.CalledProcessError) as exc:
        print(f"base history unavailable: {exc}", file=sys.stderr)
        return paths + current, current, False


def create(path):
    # Input is the reviewed final document, never an unfinished template.
    if "\\" in path or ":" in path or path.startswith("docs/changes/archive/"):
        raise ValueError(path)
    rules.location(path)
    target = Path(path)
    for parent in reversed(target.parents):
        mode(parent)
    existing = mode(target)
    if existing:
        if not stat.S_ISREG(existing):
            raise ValueError(f"not a regular file: {path}")
        return {"preserved": path}
    text = sys.stdin.buffer.read().decode("utf-8-sig")
    files = snapshot()
    files[path] = text
    rules.catalog(files, strict=False)
    rules.parse_document(path, text)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("x", encoding="utf-8", newline="") as output:
        output.write(text)
    return {"created": path}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("list", "tasks", "next", "check", "impact", "template", "create"))
    parser.add_argument("target", nargs="?")
    parser.add_argument("--base", default="HEAD")
    parser.add_argument("--completed", action="append", default=[])
    parser.add_argument("--cancelled", action="append", default=[])
    parser.add_argument("--satisfied", action="append", default=[], metavar="R-001/AC-01")
    parser.add_argument("--new", action="append", default=[], metavar="ID")
    args = parser.parse_args()
    command, target = args.command, args.target
    if (command in ("tasks", "impact", "template", "create")) != bool(target):
        parser.error("target required only for tasks, impact, template and create")
    if command == "template":
        if target not in rules.REQUIRED:
            parser.error("unknown template")
        mode(Path("docs"))
        path = Path("docs") / (target + ".template.md")
        if not mode(path):
            path = Path(__file__).resolve().parents[1] / "templates" / path.name
        print(read(path), end="")
        return 0
    if command == "create":
        print(json.dumps(create(target)))
        return 0

    if command == "next":
        files = [path.as_posix() for path in document_paths()]
    else:
        files = snapshot()
        docs = rules.catalog(files, strict=command == "check")
    errors = []
    for key in args.completed + args.cancelled + args.new:
        if not re.fullmatch(rules.ID, key):
            parser.error(f"invalid ID: {key}")
    if command in ("next", "check"):
        past, current, complete = history(args.base)
        result = dict(candidates=rules.candidates(files, past), base=args.base, history_complete=complete)
        if command == "check":
            errors.extend(rules.check_history(files, past, current, args.new))
            graph, problems = rules.dependency_graph(docs, args.completed, args.cancelled)
            errors.extend(problems)
            evidence = []
            for item in args.satisfied:
                owner, _, ac = item.partition("/")
                if not owner.startswith("R-") or ac not in docs.get(owner, {}).get("ac", []):
                    parser.error(f"unknown AC: {item}")
                evidence.append((owner, ac))
            gaps, problems = rules.coverage(docs, evidence, args.cancelled)
            errors.extend(problems)
            result.update(waiting=graph, uncovered=gaps, errors=errors)
    elif command == "impact":
        result = rules.impact(docs, target, args.completed, args.cancelled)
    elif command == "tasks":
        if target not in docs or docs[target]["kind"] != "REQUIREMENT":
            parser.error("expected a known R-ID")
        result = [{k: doc[k] for k in ("owner", "id", "title", "objective", "depends_on")}
                  for doc in docs.values() if doc["kind"] == "TASK" and doc["owner"] == target]
    else:
        result = [doc for doc in docs.values() if not doc["archived"] and doc["kind"] != "TASK"]
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(bool(errors))


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", newline="\n")
        sys.stderr.reconfigure(encoding="utf-8")
        sys.exit(main())
    except (OSError, ValueError) as error:
        sys.exit(str(error))
