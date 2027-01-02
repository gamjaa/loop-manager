---
name: product-design
description: Analyze an existing project or design a new product. Write, revise or review Product, Architecture, Domain, Requirement, optional Spec and PR-sized Task documents. Check acceptance criteria, dependencies, policy conflicts and withdrawals.
---

# Product Design

최신 요청·정정과 채택한 결정, 제약, 제외 범위부터 확인한다. 예시·제안·침묵은 합의로 보지 않는다. 새 근거가 없는 결정을 다시 묻지 않는다. 독립 설계 평가는 design-review의 범위다. Manager CLI·API·토큰 없이 프로젝트 문서·코드·Git 이력과 전달받은 근거로 진행한다.

## 진행 범위

[공통 품질](references/quality.md)을 읽고 요청한 단계에 필요한 지침만 추가로 읽는다.

1. 현재 기준 수립, 기존 프로젝트 분석이나 구현에 맞춘 교정은 [현재 제품](references/current-product.md)을 따른다. 미구현 변경을 현재 계약으로 선반영하지 않는다.
2. 변경을 요청하면 [기획](references/requirement.md)에 따라 활성 변경과 비교하고 초안·대안을 제시한다. 기획 전체를 먼저 검토받고, 이미 검토한 기획은 달라진 부분만 확인한다. 기획 확정만으로 다음 단계나 구현에 착수하지 않는다.
3. 요청 범위에 따라 [명세](references/spec.md)의 주요 결정·영향 또는 생략 이유와 [작업](references/task.md) 요약 표를 함께 제시한다. 미확정 작업은 대화에서만 다룬다.
4. 논의·검토는 대화로 마친다. 작성·반영은 검토한 범위까지 로컬에 저장하고 수정 의견은 원본과 후속 문서에 반영한다. 재검토에는 바뀐 판단과 의존 관계만 보여 준다. 커밋·푸시는 요청이 있을 때만 한다.

## 조회와 저장

대상 프로젝트 루트에서 Python 3.11 이상으로 실행한다. 아래 D는 `python "<이 SKILL.md가 있는 절대 경로>/scripts/documents.py"`를 뜻한다.

- `D list`로 현재 제품·활성 기획·명세의 제목과 Summary를, `D tasks R-001`로 관련 작업의 소속·ID·제목·Objective 첫 문단·직접 의존만 조회한다. 관련성이나 실제 범위·충족 여부를 판단할 때 필요한 본문만 더 읽는다. 오류는 해결 후 다시 확인한다.
- 새 문서는 `D template TASK`처럼 PRODUCT, ARCHITECTURE, DOMAIN, REQUIREMENT, SPEC, TASK 중 하나를 지정한다. 프로젝트의 `docs/<종류>.template.md` 우선, 없으면 [내장 서식](templates/)을 사용한다. 필수 절·필드가 빠지면 생성할 본문에 보완하고 차이를 알린다. 절 제목은 영어, 본문은 프로젝트 언어다. 선택 절은 필요한 것만 남기고 주석·빈 항목을 제거한다.
- `D create "docs/changes/[R-001] 가입/requirement.md"`처럼 검토한 **완성 본문**을 UTF-8 표준 입력으로 전달한다. 없는 부모와 해당 파일만 만들고 기존 파일은 보존한다. 기존 문서 수정은 원문을 다시 읽고 해당 부분만 편집한다. 별도 초기화나 등록은 필요 없다.
- 편집 범위는 현재 제품 세 종류와 `docs/changes/[R-001] 제목/{requirement.md,spec.md,tasks/[T-001] 제목.md}`의 활성 문서, 요청한 후속 아이디어(`docs/FUTURE_IDEAS.md`, 실행 제외)뿐이다. 변경 기획 단계에서는 현재 제품 문서는 읽기 전용이다. 코드·테스트·설정·템플릿·archive를 수정하거나 직접 완료 보관하지 않는다.

## 식별과 최종 확인

- 발급 직전 `D next --base origin/main`에서 실제 base 참조를 지정한다. R과 T는 각각 001부터 999 다음은 1000이다. 활성·보관·미추적 경로와 base 첫 부모 이력의 삭제된 번호까지 포함한다. 중복을 해소할 때도 후보를 받을 수 있도록 경로만 보므로 본문과 ID 일치는 반드시 check로 확인한다. 기본 HEAD는 로컬 참고용이다. history_complete가 false면 이력이 불완전하다. 재사용 안전성을 단정하지 않는다. 로컬 번호는 후보이고 base 최초 반영으로 확정된다.
- 폴더와 기획 첫 제목, Task 파일명(.md 제외)과 첫 제목을 각각 일치시킨다. 참조는 ID로 한다. 개명할 때는 ID와 소속을 유지하고 경로·제목·링크를 함께 바꾼다. 확정 ID는 철회·취소 뒤에도 재사용하지 않는다.
- 저장 후와 게시 전 `D check --base origin/main --new R-001 --new T-001`로 검사한다. --new는 이번 묶음에서 신규 발급한 ID마다 반복한다. 최신 원격 base를 확인하고 합친 결과에서 목록·링크·정책·검증 근거까지 다시 점검한다. 충돌하면 새 묶음만 재발급해 경로·첫 제목·의존·본문 참조를 함께 고친다. 불분명한 참조는 묻는다. 이력·조회 실패나 충돌이 남으면 게시 가능으로 판단하지 않는다.
- errors는 형식·식별·의존 오류, uncovered는 작업 배정 검토 대상이다. 기획만 작성할 때 미배정은 허용한다. 실제 근거를 확인한 경우에만 `--satisfied R-001/AC-01`, `--completed T-002`, `--cancelled T-003`을 반복 지정한다. 실행 상태를 문서에서 추측하지 않는다.
