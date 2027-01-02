# Loop Manager

이 전환 브랜치는 [2-3 병합과 Requirement 완료](docs/proposals/phase-2-execution-engine-and-workflow.md#2-3-병합과-requirement-완료)까지 구현했다. 설치본과 Master가 같은 SQLite v4와 조율 엔진을 사용한다. 단독 실행은 Task 배정부터 Worker 구현·재점검, 필수 Verify, Reviewer 판정과 구현 PR 게시까지 처리한다. 수동으로 Push한 Task도 Verify와 리뷰를 거친다.

구현 PR 병합으로 T-ID 의존이 풀린다. 해당 기획의 남은 Task가 모두 병합 또는 취소되면 최신 base에서 AC별 최종 검토를 진행한다. 모두 충족하면 기획 폴더를 보관하고 원격 base에서 이동을 확인한 뒤 R-ID 의존을 해제한다. [검토 요청과 보관 복구](docs/OPERATIONS.md#최종-검토와-보관-복구)를 참고한다.

**운영 전환은 4단계 완료 후에 진행한다.** 분산 배정과 결과 보고는 v2 모의 실행기로 검증했다. [전환 환경 준비](docs/OPERATIONS.md#전환-환경-준비)를 먼저 확인한다.

## 설치

Python 3.11 이상, Git, 인증된 GitHub CLI(`gh`), Codex 또는 Claude Code CLI가 필요하다. Windows는 Python 3.13 이상과 PowerShell 7, 이 저장소 자체 전체 검증에는 WSL이 필요하다. Python 외부 패키지는 사용하지 않는다.

```sh
bash scripts/setup.sh
cp config/config.ini.example config/config.ini
```

```powershell
pwsh -NoProfile -File scripts/setup.ps1
Copy-Item config/config.ini.example config/config.ini
```

선택 Provider의 모델·effort와 선택 사항인 Telegram을 설정한다. 실제 config는 커밋하지 않는다. Linux setup은 실행 PATH를 저장하므로 Git·gh·Agent CLI가 보이는 같은 계정의 터미널에서 실행한다.

## 현재 제품 문서와 변경 문서

| 구분 | 문서 | 담는 내용 | 현재 Manager가 읽는 경로 |
|---|---|---|---|
| 현재 제품 | Product · 제품 정의 | 제품 목표, 주요 기능, 공통 정책과 불변 조건 | `docs/PRODUCT.md` |
| 현재 제품 | Architecture · 아키텍처 | 시스템 구조, 기술 선택, 책임 경계와 공통 계약 | `docs/ARCHITECTURE.md` |
| 현재 제품 | Domain · 도메인 | 기능 영역별 현재 동작, 정책과 기술 계약 | `docs/domains/*.md` |
| 변경 | Requirement · 기획 | 무엇을 왜 바꾸며 어떤 결과로 완료를 판단할지 | `docs/changes/[R-ID] 제목/requirement.md` |
| 변경 | Spec · 명세 | 변경 후의 상세 동작, 예외 처리와 구현 설계 | 같은 폴더의 선택적 `spec.md` |
| 변경 | Task · 작업 | 독립적으로 구현하고 검증할 범위와 방법 | 같은 폴더의 `tasks/[T-ID] 제목.md` |

작은 프로젝트는 Product와 Architecture만으로 시작할 수 있다. 예를 들어 결제를 독립적으로 관리할 때는 Domain 문서인 `docs/domains/payment.md`에 현재 결제 정책과 연동 계약을 함께 둔다. 제목과 `## Summary`를 포함한다. [분리와 조회 기준](skills/product-design/references/quality.md#설계-문서)

[product-design](skills/product-design/SKILL.md)과 Manager가 동일한 파서를 사용한다. 직접 의존은 R-ID 또는 T-ID로 적는다. 보관 경로는 `docs/changes/archive/`다. 아직 확정하지 않은 아이디어는 `docs/FUTURE_IDEAS.md`에 둔다.

## 명세 스킬 설치


`product-design`으로 직접 명세를 작성·검토할 때는 사용하는 Agent에 맞춰 사용자 계정에 한 번 설치한다. 저장소의 `skills/product-design/SKILL.md`는 `gh skill`이 기본으로 탐색하는 배포 원본이다. Loop Manager는 선택한 runtime에서 품질 기준을 직접 읽으므로 자동 실행 서버에는 전역 설치가 필요 없다.

```sh
# Codex
gh skill install gamjaa/loop-manager product-design --agent codex --scope user
# Claude Code
gh skill install gamjaa/loop-manager product-design --agent claude-code --scope user
```

프로젝트 루트에서 Codex에 `$product-design 주문 취소 조건을 요구사항으로 정리해줘`처럼 요청한다. 갱신은 `gh skill update product-design`으로 한다. [주기적 갱신과 기존 프로젝트 전환](docs/OPERATIONS.md#명세-스킬-갱신과-기존-프로젝트-전환)

## 프로젝트 준비

> 여기부터는 전환 전 운영 절차다. v4에서 사용하지 않는다.

아래 절차는 Loop Manager로 개발을 자동화할 프로젝트에 적용한다. Loop Manager 자체는 [개발 지침](AGENTS.md#자체-개발)에 따라 일반 Git 작업으로 직접 개발한다.

새 프로젝트의 문서 구조는 `bash scripts/copy-project-files.sh /path/to/project` 또는 `pwsh -File scripts/copy-project-files.ps1 -TargetPath D:\repo\project`로 초기화한다. 프로젝트의 `docs/*.template.md`가 있으면 해당 템플릿을 우선하고 없으면 스킬에 포함된 기본값을 쓴다. 스킬과 템플릿 파일은 프로젝트에 복사하지 않는다.

**기존 프로젝트의 스킬 갱신에 초기화 스크립트를 사용하지 않는다.** 재실행하면 `PLANS.md`를 덮어쓰고 `PRODUCT.md`·`ARCHITECTURE.md`를 템플릿으로, `FUTURE_IDEAS.md`를 빈 문서로 초기화한다.

`docs/PRODUCT.md`, `docs/ARCHITECTURE.md`, 필요한 Domain 문서, 활성 `docs/requirements/*.md`를 작성해 원격 base에 commit·push한다. Planner의 `docs/plans/*.md`는 계획 PR을 검토·Merge한 뒤 실행한다. 사용자가 base에 직접 반영한 유효한 G도 실행하며 `draft: true`인 G는 제외한다. 필수 검증 명령은 프로젝트가 제공한다. [Verify 계약](docs/VERIFY.md)

## 상시 실행

[운영 안내](docs/OPERATIONS.md#상시-실행과-node-연결)에 따라 전용 상태 경로와 인증 토큰을 준비한다. `python loop_manager.py master`는 기본으로 로컬 Node를 포함한다. `master --update-branch develop`은 `origin/develop`의 최신 커밋을 추적하며 원격 Node는 Master 버전에 자동으로 맞춘다. 원격 실행기는 `python loop_manager.py node <이름>`으로 연결한다. 수동 예약은 작업 브랜치 이름을 반환한다.

## 기존 일회 실행 명령

아래 `python`은 `.venv`의 Python이다. Windows는 `.venv\Scripts\python.exe`, POSIX는 `.venv/bin/python`을 사용한다.

```sh
python loop_manager.py init
python loop_manager.py add /path/to/project --base develop --provider codex
python loop_manager.py list
python loop_manager.py status
python loop_manager.py run --skip-if-running
```

base 생략 시 등록 checkout의 `origin/HEAD`를 사용한다. 프로젝트 인자는 등록 경로나 `owner/repository`다. `--state-dir`, `--config`는 명령 앞에 둔다.

| 목적 | 명령 |
|---|---|
| 등록 해제 요청 | `remove <project>` |
| 전체 또는 프로젝트 신규 배정 중지 | `pause [project]` |
| 배정 재개 | `resume [project]` |
| 읽기 전용 조회 | `list`, `status [project]`, `logs [project]`, `usage [project]` |
| 차단 원인 실제 재평가 요청 | `unblock <project> G-001` |
| G별 수동 Git 준비 | `manual start <project> G-001` |
| 게시한 수동 구현 제출 | `manual complete <project> G-001` |
| 선택 프로젝트 실행 | `run <project> [project ...]` |

`manual start`가 반환한 경로에서 구현·commit·push한 뒤 `manual complete`를 접수하면 같은 G의 Verify·Reviewer·PR을 진행한다. 검증 생략 옵션은 없다. 접수만 반환한 명령은 상태 조회와 Telegram에서 최종 결과를 확인한다.

## 기존 일회 실행의 운영 경계

실행 코드는 자신의 등록 원격 base에서 선택한 정확한 SHA다. 자신의 등록이 없으면 origin 기본 브랜치를 사용한다. 사용자 checkout이나 G 작업 공간을 실행 코드 원본으로 사용하지 않는다. 최초 전환은 새 runtime을 해당 원격 base에 반영한 뒤 수행한다.

신규 DB 전용이며 이전 DB를 자동 마이그레이션하지 않는다. 기존 상태는 별도 보관하고 새 상태 경로에서 `init`·`add`한다. 새 환경 인수 전에는 이전 Writer를 종료하고 작업물을 원격에 게시한다. 과거 세션·토큰·검증 성공은 합성하지 않는다.

PR 생성은 완료가 아니다. 실제 Merge 후 G를 보관하고 R의 최신 Acceptance Criteria를 최종 재평가한다. 정리할 수 없는 사용자 변경은 보존하며 다른 작업은 계속한다. Force push·Rebase·Reset이나 원격 작업 브랜치 자동 삭제는 하지 않는다.

- [운영 안내](docs/OPERATIONS.md): 상태·설정·수동 작업·복구·runtime
- [검증](docs/VERIFY.md): 프로젝트 명령과 이 저장소의 WSL/Windows 검증
- [PRODUCT](docs/PRODUCT.md), [ARCHITECTURE](docs/ARCHITECTURE.md): 정책·설계 계약
- [PLANS](docs/PLANS.md), [product-design 스킬](skills/product-design/SKILL.md): 문서 작성

Worker 품질 지침에는 [Ponytail](https://github.com/DietrichGebert/ponytail)을 매 호출 한 번 적용한다.
