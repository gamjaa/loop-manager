#!/usr/bin/env python3
"""List local feature designs without importing the Manager or changing the project."""
import json
from pathlib import Path
import runpy
import sys

_documents = runpy.run_path(str(Path(__file__).with_name("requirement_documents.py")))


def read_designs(root: Path) -> dict:
    designs = []
    for path in _documents["markdown_files"](root / "docs/design", required=False, kind="Domain 문서"):
        try:
            text = path.read_bytes().decode("utf-8-sig")
        except (OSError, UnicodeError) as error:
            raise ValueError(f"Domain 문서를 읽을 수 없습니다: {path} ({error})") from error
        title, summary = _documents["document_overview"](text)
        item = {"path": path.relative_to(root).as_posix(), "title": title}
        if summary:
            item["summary"] = summary
        designs.append(item)
    return {"designs": designs}


def main() -> int:
    if len(sys.argv) != 1:
        print(f'사용법: python "{__file__}"', file=sys.stderr)
        return 2
    try:
        result = read_designs(Path.cwd())
    except (OSError, ValueError) as error:
        print(f"Domain 문서 조회 오류: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
