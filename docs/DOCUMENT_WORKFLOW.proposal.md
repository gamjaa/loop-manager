# 현재 제품 문서와 변경 문서 운영 전환 로드맵

이 문서는 Loop Manager의 문서 체계 개편, Planner 제거, 실행 엔진 통합, 최우선 Provider(`codex`·`agy`)·사전 사용량 제어, 무클론 Master와 Node 캐시 고도화의 전체 방향과 단계별 구현 문서를 연결하는 상위 안내다. 현재 실행 규칙은 [Product](PRODUCT.md#설계-기준과-조회)와 [지원 경로](../README.md#현재-제품-문서와-변경-문서)를 따른다.

## 구현·전환 단계 구성

한 번에 너무 많은 변경을 처리하지 않기 위해 설계를 4개 구현 단계로 분리한다. **중간 단계의 단독 배포·실운영이나 이전 버전 DB·프로토콜 마이그레이션은 고려하지 않고, 신규 SQLite v4·Master/Node 프로토콜 v2를 새로 개발해 4단계까지 모두 완료·통합 검증한 뒤 일괄 전환한다.**

| 단계 | 문서 | 핵심 범위 | 단계 경계 |
|---|---|---|---|
| **1단계** | [문서 체계와 `product-design` 스킬 개편](proposals/phase-1-docs-and-skills.md) | 현재 제품 문서(`Product`·`Architecture`·`Domain`) 책임 분리, `docs/changes/[R-ID] 제목/` 구조, 스킬 내장 템플릿 6종과 누락 파일 생성, 번호·의존성·순환 검증 스크립트, `product-design` 내부 구조 | 전환 브랜치에서 `skills/product-design/`을 직접 개편·검증 |
| **2단계** | [Planner 제거, 실행 엔진 통합, 최종 검토와 운영 체계](proposals/phase-2-execution-engine-and-workflow.md) | Planner·중앙 계정 관리(`[accounts]`·`account_limits`)·`launcher.py` 단독 자가 부트스트랩 제거, `docs/changes/` 실행 흐름, Worker 제품 문서 갱신·영향 구분, Requirement 최종 검토·공유 Verify·`base` 보관, 단독(`run`)·Master(`--local`)·Node 공통 엔진, 신규 SQLite v4·프로토콜 v2, CLI(`--json`)·`loop-manager` 스킬·결정론적 `verify init`, 알림·수동 DB 백업/복원 | 신규 DB·프로토콜(v4/v2) 구축. Master 로컬 `projects.path` 비필수·`agy` 수용·3~4단계 확장 필드 선반영 |
| **3단계** | [최우선 Provider(`codex`·`agy`)·`claude` 지원과 사전 사용량 한도 제어](proposals/phase-3-providers-and-quota.md) | `codex`·`agy` 최우선 1급 + `claude` 지원, 전용 `automation-*` 홈/`reuse_auth`/`provider_home` 제거 및 기본 CLI 홈 공유·고정 플래그·세션 보관, `models [--refresh]` 탐색·예외·역할별 AI 시간 제한·`verify init` AI 분석 폴백, 사전 사용량 무료 조회·임계점·10분 재확인·미지원 15분 폴백 | 2단계 실행 엔진 위에 3 Provider 실행·세션·모델·한도 계층 완성 |
| **4단계** | [무클론 Master(GitHub API 관측)와 Node 저장소 캐시·Worktree 고도화](proposals/phase-4-mirrorless-master-and-repo-cache.md) | Master 로컬 mirror 제거(`docs/` 하위 트리 범위 한정 GitHub API 관측, Git Data API 소유권 CAS, 보관 커밋 트레일러·트리 API 검증), Node·프로젝트 단위 저장소 캐시 통일, `--repo-path`(`--reference-if-able --dissociate` 전용 격리)·`--worktree-root`, detached HEAD 보관·최종 검토, `cache list`/`cache clean` | Master 관측·소유권·Node 저장소 계층 교체 후 1~4단계 전체 통합 검증·일괄 전환 |

## 주요 확정 결정 요약

1. **문서 책임과 제품 문서 변경 영향 구분**: 개별 기능의 세부 동작·사용자 노출 요약은 `docs/domains/<영역>.md`에 두어 `PRODUCT.md` 갱신 빈도를 낮춘다. Task의 `specification_fingerprint`에는 `PRODUCT.md`, `ARCHITECTURE.md`와 해당 Task(Requirement·Spec·Task·후보)가 참조·수정한 Domain만 포함해 무관한 Domain 변경의 연쇄 무효화를 막는다. `PRODUCT.md`·`ARCHITECTURE.md` 변경 시 이미 열린 `PR_OPEN` Task는 즉시 Worker 재작업으로 돌리지 않고, 충돌이 없으면 `base` 통합 → `Verify`(코드 변경 동반 시) → `Reviewer` 경량 재확인으로 실제 위반·충돌 시에만 Worker를 호출한다.
2. **구현 브랜치의 변경 문서 편집 금지**: `docs/changes/**`의 원본은 원격 `base`로 고정한다. 구현 브랜치에서 `docs/changes/**` 변경이 감지되면(Worker·사용자 무관) 작업물을 보존하고 `BLOCKED`해 `base` 반영을 안내한다. Domain 파일의 분리·통합·삭제는 Spec·Task에 명시된 경우만 허용한다.
3. **Requirement 최종 검토 Verify의 프로젝트 공통 공유·최소화**: `PR_OPEN` PR은 충돌이나 관련 명세 변경 없는 무관한 `base` 전진만으로 재검증하지 않아 `O(N²)` 중복을 막는다. [최종 검토의 검증 근거 등록 조건](proposals/phase-2-execution-engine-and-workflow.md#최종-검토-대상과-verify-필요-여부-판정)을 만족한 병합 커밋이나 최종 검토에서 Verify를 통과한 `base`를 프로젝트 공통 `verified_commits`에 기록한다. 최종 검토 시 같은 `verify_command_fingerprint`의 `verified_commits` 중 `V == B_now`이거나 `V..B_now` 구간이 비코드·문서 변경(`docs/changes/**`, `docs/FUTURE_IDEAS.md`, `verify.json` `inputs` 밖)뿐이면 `base` Verify를 생략(0회)하고, 그 외에는 동일 `(repo, B_now)`에 대해 프로젝트 전체에서 1회만(Single-Flight, 상시 Master는 연속 병합 30초 합류 대기) 실행해 모든 최종 검토가 공유한다.
4. **`base` 직접 보관 유지와 완료 시점 통일**: 보관은 현행대로 `archive` 역할 Node가 `base`에 직접 보관 커밋(Git 트레일러 포함, detached HEAD Worktree)을 Push한다. `R-ID` 선행 조건은 원격 `base`에서 보관이 관측된 시점에 충족하며, 트레일러 유실 등으로 근거가 없는 보관 `R-ID`는 `requirement review <project> <R-ID>`로 이동 없이 재확인할 수 있게 한다.
5. **최우선 Provider(`codex`·`agy`)와 사전 사용량 폴백** — 호출 전에 Codex는 `account/rateLimits/read`, Antigravity는 `agy usage --json`으로 잔여 사용량을 조회한다. Claude의 stream-json `get_usage`는 지원이 확인된 환경에서 시도하고 미지원·빈 응답은 미확인으로 처리한다. 조회 미지원·일시 실패 환경에서 실제 `USAGE_LIMIT`가 발생하면 `retry-after` 또는 15분 대기 후 복구 여부를 확인한다.
6. **설정·토큰·수동 개발·이력 단순화**:
   - 정적 모델·레벨·Reviewer·`verify_timeout_seconds` 기본값은 `config.ini`에 유지하고, 프로젝트·Node·임계점·예외만 SQLite v4에서 관리한다.
   - `LOOP_STATUS_TOKEN`은 전체 읽기 전용 단일 토큰, `LOOP_MASTER_TOKEN`은 제어·관리용으로 두며 `nodes register`·토큰 발급은 관리 터미널 전용으로 제한한다.
   - `manual start`는 단독·Master 모두 예약과 브랜치명 반환으로 통일한다.
   - 세 Provider 모두 Node 실행 사용자의 기존 로그인과 기본 CLI 홈을 공유한다. Codex는 `--ignore-user-config`, Claude는 `--setting-sources project`, Antigravity는 `--no-server`·`--disable-slash-commands`·고정 `--settings`를 적용한다. 프로젝트 Hook과 MCP는 이 조건에서 각 CLI의 기본 동작을 따른다.
   - Reviewer의 읽기 전용 보호 범위는 프로젝트 코드와 Git 작업 공간이다. Manager가 변경 내역과 검증 자료를 준비하고 Reviewer는 매번 새 세션에서 검토한다.
   - Worker는 Task별 Worktree와 명시적 세션 ID로 구분한다. 종료한 작업의 대화는 지원 시 보관하며 자동 삭제하지 않는다. SQLite의 `agent_calls` 소형 행은 유지한다.
   - Worker는 6단계와 Task별 예외를 지원한다. Task 리뷰와 Requirement 최종 검토는 프로젝트별 Reviewer 한 조합을 사용한다.
   - [자동 교정](proposals/phase-2-execution-engine-and-workflow.md#자동-교정과-중단-기준)은 기본적으로 Verify·Task 리뷰 각각 연속 실패 3회, Worker 교정 합산 최대 5회로 제한한다. 동일 입력·동일 실패가 두 번이거나 교정 결과가 그대로면 조기에 중단한다.
   - [Telegram 알림](proposals/phase-2-execution-engine-and-workflow.md#알림-정책)은 단일 수신처에 발송한다. 전역 기본값과 프로젝트별 예외로 `all`·`important`·`off`를 선택한다. 상시 Master는 Task 시작을 30초간 묶고 일일 요약은 선택적으로 발송한다. 알림 수신과 무관하게 `status --attention`에서 조치 항목을 확인한다.
   - `skills/product-design/scripts/`의 순수 Python 파서·의존성 검증 로직을 Manager 런타임과 공유해 규칙 드리프트를 막는다.

## 구현 순서와 전환 기준

**구현은 1 → 2 → 3 → 4단계 순으로 진행하고, 중간 단계의 단독 배포·실운영 없이 4단계 완료와 전체 통합 검증을 마친 뒤 한 번에 전환·배포한다.** 각 상세 제안서를 구현 기준으로 사용하고 해당 문서의 완료 체크리스트에서 진척을 관리한다. 구현과 검증을 마친 항목만 체크한다.

| 단계별 완료 체크리스트 | 구현 순서 | 단계 완료 게이트 |
|---|---|---|
| [1. 문서와 스킬](proposals/phase-1-docs-and-skills.md#완료-체크리스트) | 문서 경로·템플릿 6종 → 파서·ID·의존성·순환 검사 → 작성·수정·정책 충돌·철회 및 기존 프로젝트 분석 | 전환 브랜치에서 `skills/product-design/`을 직접 개편하고 Manager 미설치 환경에서 단독 검증을 마친다. 별도 프로젝트 초기화 스크립트 없이 스킬만으로 동작한다. |
| [2. 실행 엔진과 운영](proposals/phase-2-execution-engine-and-workflow.md#완료-체크리스트) | 신규 저장·통신 계약·공통 엔진 골격 → 단독 실행 → 최종 검토·보관 → 분산 실행 → 운영·구 경로 정리 | 2-1~2-5 체크리스트를 완료하고 1단계 스킬로 작성한 변경 문서를 새 런타임에서 구현 PR부터 최종 검토·보관까지 검증한 뒤 3단계로 넘어간다. |
| [3. Provider와 한도](proposals/phase-3-providers-and-quota.md#완료-체크리스트) | 전용 홈 제거·실행기·세션 → `models` 탐색·역할 설정·AI 시간 제한 → 한도·장애 복구 → 사용량 집계 | 3단계 검증 시나리오와 `verify init` AI 폴백·역할별 시간 제한·세 Provider 실행 회귀를 확인한 뒤 4단계로 넘어간다. |
| [4. 저장소와 관측](proposals/phase-4-mirrorless-master-and-repo-cache.md#완료-체크리스트) | 원격 관측·소유권·보관 API 검증 → Node 캐시·`--repo-path` 격리 → Worktree 정리·복구 → Master mirror 제거 | Master mirror 완전 제거와 1~4단계 전체 통합 검증을 마치고 일괄 전환·배포한다. |

### 단계 간 전환 경계

- **1·2단계** — 4단계 완료 후 일괄 전환하므로 전환 브랜치에서 `skills/product-design/`을 바로 개편한다. `develop`의 `81318c94`에 포함된 AC별 검증 기준을 새 작성·실행 지침으로 통합하고 Planner 전용 지침과 `scripts/copy-project-files.{sh,ps1}`를 제거한다. 템플릿 6종은 스킬에 내장하며 `product-design`이 문서 작성 시 빠진 디렉터리·파일을 기존 문서 보존 하에 생성하고 Manager는 부재 폴더를 빈 집합으로 처리한다.
- **2·3단계** — 2단계에서 중앙 계정 관리(`[accounts]`·`account_limits`)와 `launcher.py` 단독 자가 부트스트랩을 제거하고, 신규 SQLite v4(`projects` 로컬 `path` 비필수·`agy` 수용·3~4단계 확장 필드 포함)·프로토콜 v2와 공통 엔진·`agent_calls` 행 유지를 완성한다. 전용 `automation-*` 홈·`reuse_auth`·`provider_home.py`·`windows_runtime.py` 제거, 기본 CLI 홈 공유·고정 플래그·세션 보관, `agy` 실행, `models` 탐색·예외, 역할별 AI 시간 제한, `verify init` AI 폴백과 사전 한도 제어는 3단계에서 일괄 전환한다.
- **2·4단계** — 2단계부터 Master 로컬 `projects.path` 강제를 없애고, 구현 PR 메타데이터(`R-ID`·`T-ID`·`validated_head`), 보관 트레일러, 병합 시 `merged_head_sha`, 작업 공간 생성 경로, `project_nodes`(`repo_path`·`worktree_root`)를 남긴다. 4단계에서는 같은 근거로 GitHub API 원격 관측·소유권 CAS·보관 트레일러 검증과 Node 캐시·Worktree 정리를 완성한다. 미병합 취소 시에는 병합 SHA 없이 보존 여부를 확인한다.

### 공통 완료 기준

**세션 인계** — 아래 프롬프트는 이 로드맵과 네 상세 제안서의 최신 수정본이 모두 있는 동일한 전환 브랜치에서 사용한다. 첫 세션은 현재 브랜치와 미커밋 변경을 확인하고 전환 브랜치가 없다면 수정본을 유지한 채 새 로컬 전환 브랜치를 만든다. 다음 세션에서는 마지막 구현 결과와 체크리스트가 보이는지 먼저 확인한다. 다른 작업 트리에는 미커밋 파일이 따라오지 않는다.

앞 단계의 체크가 비어 있으면 코드·테스트로 실제 누락인지 확인한다. 다음 단계에 필요한 계약이 빠져 있다면 그 지점과 미완료 항목을 먼저 보고한다. 각 세션은 요청한 범위까지만 구현하고 해당 체크리스트에서 검증한 항목만 체크한다. 부분 완료라면 해당 항목 아래에 남은 작업과 재현 방법을 적는다. 마지막에 브랜치·변경 범위·검증 결과·남은 위험·다음 시작점을 보고한다. 별도 요청 없이 커밋·푸시·병합·배포하지 않는다.

각 단계에서 대체된 코드·설정·명령 별칭·스크립트·테이블·테스트·Fixture를 정리한다. 이전 버전 DB·프로토콜과의 호환이나 자동 이관 경로는 추가하지 않고 신규 스키마·프로토콜로 깔끔하게 구현한다. 사용자 데이터는 보존한다. README·Product·Architecture·Domain·운영 문서는 최종 전환 시점의 실제 지원 경로와 계약에 맞춰 동기화한다.

변경 범위의 회귀 테스트와 단계별 대표 시나리오를 확인한다. 전체 검증은 저장소 지침에 따라 WSL 전체 검증과 Windows 핵심 회귀 결과를 구분한다. 실제 실행과 모의 검증의 범위를 명시한다. Loop Manager 자체는 일반 Git 작업으로 개발한다. 자체 실행용 변경 문서·계획 PR 생성과 `loop_manager.py run` 직접 실행은 금지한다.

## 세션별 구현 프롬프트

각 블록은 독립적으로 복사해 사용한다. 2단계가 길면 첫 줄의 `2단계 전체`를 `2-1`부터 `2-5`까지 한 번에 하나씩 바꿔 요청한다. 세부 순서와 완료 조건은 [2단계 체크리스트](proposals/phase-2-execution-engine-and-workflow.md#완료-체크리스트)를 따른다.

### 1단계

```text
Loop Manager 전환 1단계만 구현해줘.
AGENTS.md와 docs/DOCUMENT_WORKFLOW.proposal.md의 전환 경계·공통 완료 기준을 먼저 확인하고 docs/proposals/phase-1-docs-and-skills.md를 구현 기준으로 삼아줘.
기존 product-design을 직접 개편해. 템플릿 6종과 공용 순수 Python 검사부터 만들고 기존 프로젝트 분석, 기획 검토, 선택적 명세, 작업 분할·수정·철회 흐름을 연결해줘.
Manager가 없는 환경에서 검증하고 2단계에서 재사용할 입력과 기대 결과를 남겨줘. 런타임 전환과 기존 초기화 스크립트 삭제는 2단계로 남겨줘.
완료 체크리스트를 갱신하고 검증 결과와 다음 시작점을 보고해줘.
```

### 2단계

```text
Loop Manager 전환 2단계 전체를 구현해줘.
AGENTS.md와 docs/DOCUMENT_WORKFLOW.proposal.md의 전환 경계·공통 완료 기준을 확인하고 docs/proposals/phase-2-execution-engine-and-workflow.md를 구현 기준으로 삼아줘.
1단계 파서와 검증 예제를 직접 재사용해. 요청한 범위 안에서 2-1부터 순서대로 각 세부 단계의 테스트를 통과시킨 뒤 다음으로 넘어가줘. 세부 단계 하나만 요청했다면 그 범위에서 멈춰줘.
저장·통신 계약과 공통 조율 엔진을 먼저 고정해. 기존 실행기나 모의 실행기로 검증하고 Provider 교체와 무클론 관측은 각각 3·4단계로 남겨줘.
완료 체크리스트를 갱신하고 검증 결과와 다음 시작점을 보고해줘.
```

### 3단계

```text
Loop Manager 전환 3단계만 구현해줘.
AGENTS.md와 docs/DOCUMENT_WORKFLOW.proposal.md의 전환 경계·공통 완료 기준을 확인하고 docs/proposals/phase-3-providers-and-quota.md를 구현 기준으로 삼아줘.
2단계 v4/v2와 실행 흐름을 유지하며 전용 홈 제거, 세 Provider 호출·세션, 모델 탐색과 시간 제한, verify init AI 폴백, 한도 대기·복구·사용량 집계를 연결해줘.
Node의 기존 인증과 개인 기록을 보호하고 모의 시계로 조기 해제·조회 실패·실제 소진을 구분해 검증해줘. Claude는 공식 문서와 mock 기준으로 판정해줘.
완료 체크리스트를 갱신하고 실제 실행과 모의 결과, 다음 시작점을 보고해줘.
```

### 4단계

```text
Loop Manager 전환 4단계와 1~4단계 통합 검증을 진행해줘.
AGENTS.md와 docs/DOCUMENT_WORKFLOW.proposal.md의 전환 경계·공통 완료 기준을 확인하고 docs/proposals/phase-4-mirrorless-master-and-repo-cache.md를 구현 기준으로 삼아줘.
Master의 프로젝트 mirror를 제거하고 GitHub API 관측·소유권·보관 복구와 Node별 관리 캐시·Worktree 정리를 구현해줘. 사용자 저장소가 그대로인지 실제 임시 Git 저장소에서 확인해줘.
앞 단계의 판정 예제를 재사용해 단독·분산 시나리오를 검증하고 모든 체크리스트와 실제 지원 문서를 대조해줘. WSL 전체 검증과 Windows 핵심 회귀를 구분해 보고해줘.
완료 체크리스트를 갱신하고 일괄 전환 가능 여부와 남은 위험을 보고해줘. 병합·배포는 실행하지 마.
```
