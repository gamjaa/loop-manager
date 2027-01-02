"""Reusable repo-relative snapshots. Only base observations may satisfy waits in phase 2."""

SOURCE = {
    "search.py": """def search(names, query):
    return [name for name in names if query in name]
""",
    "test_search.py": """import unittest
from search import search

class SearchTest(unittest.TestCase):
    def test_order(self):
        self.assertEqual(search(['Ba', 'a', 'A'], 'a'), ['Ba', 'a'])

    def test_empty(self):
        self.assertEqual(search(['a', 'A'], ''), ['a', 'A'])
""",
    "docs/PRODUCT.md": "# 이름 검색\n\n## Summary\n\n내 목록은 외부로 전송하지 않는다.\n",
}
CURRENT = {
    "docs/PRODUCT.md": SOURCE["docs/PRODUCT.md"] + "\n목록 소유자는 입력한 이름 중 검색어가 포함된 항목을 순서대로 받는다.\n",
    "docs/ARCHITECTURE.md": "# 구조\n\n## Summary\n\n호출자가 목록을 소유하고 search.py가 메모리에서 새 결과 목록을 반환한다.\n",
    "docs/domains/search.md": """# 이름 검색

## Summary

search(names, query)는 대소문자를 구별해 부분 문자열을 찾는다.

## Behavior

빈 검색어는 전체 목록을 반환한다. 일치 항목이 없으면 빈 목록을 반환한다.
순서와 중복을 보존하고 원본은 바꾸지 않는다.
""",
}

EXPORT = "docs/changes/[R-001] 내보내기/"
FILTER = "docs/changes/[R-002] 검색 옵션/"
REPORT = "docs/changes/[R-003] 요약/"
CONFLICT = "빈 검색어는 내보내기에서 항상 전체를 선택한다."
RESOLUTION = "내보내기는 선택한 검색 옵션의 결과만 사용한다."
# Even a correctly encoded export can leak excluded names if it reads the original list.
CYCLE = "T-001 → R-002 → T-002 → T-001"
WITHDRAWAL = dict(direct=["T-001", "T-005"], indirect=["T-006"], unaffected=["T-004"])
EXPECTED = {
    "cycle": {"blocked": ["T-001", "T-002"], "independent": "T-007"},
    "merged": {"completed": ["T-002"], "waiting": {"T-001": ["R-002"], "T-004": []}},
    "withdrawn": {"completed": ["T-002"], "cancelled": ["R-002", "T-003"],
                  "waiting": {"T-001": ["R-002"], "T-004": [], "T-005": ["T-008"]}},
}


def requirement(folder, background, policy, *criteria):
    title = folder.split("/")[-2]
    ac = "\n".join(f"- AC-{i:02d} {item}" for i, item in enumerate(criteria, 1))
    return {folder + "requirement.md": f"""# {title}

## Summary

{policy}

## Background

{background}

## Requirements

{policy}

## Acceptance Criteria

{ac}
"""}


def task(folder, number, title, deps, ac, result, method):
    heading = f"[T-{number:03d}] {title}"
    depends = "".join("\n  - " + dep for dep in deps) or " []"
    return {folder + "tasks/" + heading + ".md": f"""---
depends_on:{depends}
complexity: low
risk: medium
priority: normal
---

# {heading}

## Objective

{result}

기존 호출자의 기본 동작은 유지한다.

## Acceptance Criteria

- AC-{ac:02d} {result}

## Implementation

기존 search.py의 search 결과를 재사용해 {method} 동작을 구현한다.
기존 test_search.py에 해당 경계를 추가하고 docs/domains/search.md의 Behavior를 갱신한다.
{"spec.md의 Detailed Behavior를 따른다." if folder == FILTER else ""}

## Validation

python -m unittest test_search 실행 시 {result}
"""}


def snapshot(stage):
    """cycle -> merged (T-002 edge corrected) -> withdrawn (unresolved R-002 stays visible)."""
    files = dict(CURRENT)
    files.update(requirement(EXPORT, "검색 결과를 복사할 수 없다.", RESOLUTION,
                             "내보낸 목록에는 제외된 이름이 없고 순서가 같다.",
                             "기본 검색은 입력 순서를 유지한다."))
    files.update(task(EXPORT, 1, "결과 복사", ["R-002"], 1,
                      "빈 입력 제외 옵션으로 검색하면 export 결과에 원본 이름이 없다.", "export"))
    files.update(requirement(REPORT, "결과를 직접 세야 한다.", "호출자는 옵션별 개수와 요약을 받는다.",
                             "대소문자 무시 결과를 센다.", "빈 입력 제외 결과를 센다.",
                             "빈 입력 제외 요약을 문자열로 받는다.", "기본 검색 개수를 센다."))
    files.update(task(REPORT, 4, "대소문자 무시 개수", ["T-002"], 1,
                      "a와 A에서 a를 무시 옵션으로 세면 2다.", "count_folded"))
    files.update(task(REPORT, 5, "빈 입력 제외 개수", ["T-008" if stage == "withdrawn" else "T-003"], 2,
                      "이름 하나와 빈 검색어를 주면 제외 개수는 0이다.", "count_nonempty"))
    files.update(task(REPORT, 6, "요약 출력", ["T-005"], 3,
                      "빈 검색어에 대한 요약은 문자열 0이다.", "format_count"))
    files.update(task(REPORT, 7, "기본 개수", [], 4,
                      "a와 A에서 기본 검색으로 a를 세면 1이다.", "count"))
    empty = "빈 입력 제외 옵션에서 빈 검색어는 결과가 없다."
    if stage == "withdrawn":
        files.update(task(REPORT, 8, "빈 입력 제외", [], 2, empty, "search(skip_empty=True)"))
        return files
    files.update(requirement(FILTER, "영문 검색과 빈 입력을 제어할 수 없다.",
                             "호출자가 대소문자 무시와 빈 입력 제외를 독립 선택한다.",
                             "대소문자 무시로 a를 찾으면 A도 나온다.", empty))
    files[FILTER + "spec.md"] = """# 옵션 결합

## Summary

기본 검색은 유지하고 옵션을 조합한다.

## Key Decisions

원본 표기 손실을 막기 위해 비교에만 casefold를 쓴다.

## Detailed Behavior

AC-02의 빈 입력 제외를 먼저 적용한다. AC-01은 양쪽 문자열을 casefold로 비교한다.
각 옵션은 기본 꺼짐이며 하나만 제공해도 docs/domains/search.md의 Behavior를 유지한다.
"""
    files.update(task(FILTER, 2, "대소문자 무시", ["T-001"] if stage == "cycle" else [], 1,
                      "대소문자 무시로 a를 찾으면 A도 원래 표기로 나온다.", "search(fold=True)"))
    files.update(task(FILTER, 3, "빈 입력 제외", [], 2, empty, "search(skip_empty=True)"))
    return files
