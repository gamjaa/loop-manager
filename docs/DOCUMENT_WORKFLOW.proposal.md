# 현재 제품 문서와 변경 문서 운영 전환 로드맵

이 문서는 Loop Manager의 문서 체계 개편, Planner 제거, 실행 엔진 통합, 최우선 Provider(`codex`·`agy`)·사전 사용량 제어, 무클론 Master와 Node 캐시 고도화의 전체 방향과 단계별 구현 문서를 연결하는 상위 안내다. 현재 실행 규칙은 [Product](PRODUCT.md#설계-기준과-조회)와 [지원 경로](../README.md#현재-제품-문서와-변경-문서)를 따른다.

## 구현·전환 단계 구성

한 번의 대규모 전환으로 인한 회귀 위험을 줄이기 위해 설계를 4개 구현 단계로 분리한다. 스키마·프로토콜 비호환 전환(SQLite v4, Master·Node 프로토콜 v2)은 **2단계** 한 번으로 모으고, 3~4단계가 2단계 스키마 위에서 추가 이관 없이 확장되도록 경계를 잡는다.

| 단계 | 문서 | 핵심 범위 | 호환성·전환 경계 |
|---|---|---|---|
| **1단계** | [문서 체계와 `product-design` 스킬 개편](proposals/phase-1-docs-and-skills.md) | 현재 제품 문서(`Product`·`Architecture`·`Domain`) 책임 분리, `docs/changes/[R-ID]/` 구조, 템플릿 6종, 번호·의존성·순환 검증 스크립트, `product-design` 내부 구조 | 기존 런타임과 독립적으로 구현·검증하고 2단계와 함께 배포 |
| **2단계** | [Planner 제거, 실행 엔진 통합, 최종 검토와 운영 체계](proposals/phase-2-execution-engine-and-workflow.md) | Planner·중앙 계정 관리(`[accounts]`·`account_limits`) 제거, `docs/changes/` 기반 실행 흐름, Worker의 제품 문서 갱신과 영향 구분, Requirement 최종 검토·Verify 판정·`base` 보관, 단독(`run`)·Master·Node 공통 엔진, SQLite v4, CLI·`loop-manager` 운영 스킬, 알림·수동 DB 백업과 복원 | **비호환 전환(스키마 v4 / 프로토콜 v2)**. 자동 이관 생략, 새 상태 경로에서 전환. `provider` 값에 `agy` 수용 등 3~4단계 확장 지점 선반영 |
| **3단계** | [최우선 Provider(`codex`·`agy`)·`claude` 지원과 사전 사용량 한도 제어](proposals/phase-3-providers-and-quota.md) | `codex`·`agy` 최우선 1급 지원 + `claude` 지원, Provider별 사전 사용량 무료 조회(`account/rateLimits/read`, `agy usage --json`, `get_usage`), 잔여량 임계점과 10분 재확인, 미지원·장애 쿨다운 폴백 | 2단계 DB·프로토콜을 유지해 별도 배포 |
| **4단계** | [무클론 Master(GitHub API 관측)와 Node 저장소 캐시·Worktree 고도화](proposals/phase-4-mirrorless-master-and-repo-cache.md) | Master 로컬 mirror 제거(`docs/` 하위 트리 범위 한정 GitHub API 관측, Git Data API 소유권 CAS), Node·프로젝트 단위 저장소 캐시 통일, `--repo-path`/`--worktree-root`, detached HEAD 보관·최종 검토, `cache list`/`cache clean` | 2단계 실행 엔진 계약을 유지한 채 관측·저장소 계층 교체 |

## 주요 확정 결정 요약

1. **문서 책임과 제품 문서 변경 영향 구분**: 개별 기능의 세부 동작·사용자 노출 요약은 `docs/domains/<영역>.md`에 두어 `PRODUCT.md` 갱신 빈도를 낮춘다. Task의 `specification_fingerprint`에는 `PRODUCT.md`, `ARCHITECTURE.md`와 해당 Task(Requirement·Spec·Task·후보)가 참조·수정한 Domain만 포함해 무관한 Domain 변경의 연쇄 무효화를 막는다. `PRODUCT.md`·`ARCHITECTURE.md` 변경 시 이미 열린 `PR_OPEN` Task는 즉시 Worker 재작업으로 돌리지 않고, 충돌이 없으면 `base` 통합 → `Verify`(코드 변경 동반 시) → `Reviewer` 경량 재확인으로 실제 위반·충돌 시에만 Worker를 호출한다.
2. **구현 브랜치의 변경 문서 편집 금지**: `docs/changes/**`의 원본은 원격 `base`로 고정한다. 구현 브랜치에서 `docs/changes/**` 변경이 감지되면(Worker·사용자 무관) 작업물을 보존하고 `BLOCKED`해 `base` 반영을 안내한다. Domain 파일의 분리·통합·삭제는 Spec·Task에 명시된 경우만 허용한다.
3. **Requirement 최종 검토 Verify의 프로젝트 공통 공유·최소화**: `PR_OPEN` PR은 충돌이나 관련 명세 변경 없는 무관한 `base` 전진만으로 재검증하지 않아 `O(N²)` 중복을 막는다. Task 병합 커밋이 검증 통과 트리(`candidate_tree_sha`)와 일치하거나 어떤 최종 검토든 `base` Verify를 통과하면 프로젝트 공통 `verified_commits`에 기록한다. 최종 검토 시 `verified_commits` 중 `V == B_now`이거나 `V..B_now` 구간이 비코드·문서 변경(`docs/changes/**`, `docs/FUTURE_IDEAS.md`, `verify.json` `inputs` 밖)뿐이면 `base` Verify를 생략(0회)하고, 그 외에는 동일 `(repo, B_now)`에 대해 프로젝트 전체에서 1회만(Single-Flight, 상시 Master는 연속 병합 30초 합류 대기) 실행해 모든 최종 검토가 공유한다.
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

## 구현 순서와 배포 기준

**구현은 1 → 2 → 3 → 4단계, 배포는 1·2단계 통합 → 3단계 → 4단계 순으로 진행한다.** 각 상세 제안서를 구현 기준으로 사용하고 해당 문서의 완료 체크리스트에서 진척을 관리한다. 구현과 검증을 마친 항목만 체크한다.

| 단계별 완료 체크리스트 | 구현 순서 | 배포 조건 |
|---|---|---|
| [1. 문서와 스킬](proposals/phase-1-docs-and-skills.md#완료-체크리스트) | 문서 경로·템플릿 → 파서·ID·의존성 검사 → 작성·수정·철회 및 기존 프로젝트 분석 | 독립 설치본으로 검증한다. 기존 Planner가 사용하는 공통 지침과 기본 배포 스킬은 2단계 전환까지 유지한다. |
| [2. 실행 엔진과 운영](proposals/phase-2-execution-engine-and-workflow.md#완료-체크리스트) | 저장·통신 계약 → 단독 실행 → 최종 검토·보관 → 분산 실행 → 운영·정리 | 1·2단계 체크리스트를 모두 완료하고 새 스킬로 작성한 문서를 새 런타임에서 검증한 뒤 함께 배포한다. |
| [3. Provider와 한도](proposals/phase-3-providers-and-quota.md#완료-체크리스트) | 실행기·세션 → 모델 탐색·역할 설정 → 한도·장애 복구 → 사용량 집계 | 2단계의 DB·통신 계약을 유지하고 기존 실행 경로의 회귀를 확인한 뒤 별도 배포한다. |
| [4. 저장소와 관측](proposals/phase-4-mirrorless-master-and-repo-cache.md#완료-체크리스트) | 원격 관측·소유권 → Node 캐시·경로 격리 → Worktree 정리·복구 → Master mirror 의존 제거 | 저장소 계층 교체 후 1~4단계 전체 통합 검증을 마치고 별도 배포한다. |

### 단계 간 전환 경계

- **1·2단계** — 기존 실행기가 `skills/product-design/references/quality.md`를 직접 읽으므로 새 경로 전용 지침을 먼저 배포하지 않는다. `develop`의 `81318c94`에 포함된 AC별 검증 기준을 새 작성·실행 지침으로 옮긴 뒤 Planner 전용 지침을 제거한다.
- **2·3단계** — 2단계에서 중앙 계정 관리를 제거하고 Codex·Claude를 Node 기본 인증으로 실행한다. SQLite v4와 프로토콜 v2는 `agy`를 포함한 Provider 값, 가용 상태·재확인 시각, 호출별 사용량과 알림 집계 이력을 수용한다. `agy` 실행과 사전 한도 제어는 3단계에서 활성화한다.
- **2·4단계** — 2단계부터 구현 PR의 `R-ID`·`T-ID`·`validated_head`, 보관 트레일러, 병합 시 `merged_head_sha`와 작업 공간 생성 당시 경로를 남긴다. 4단계에서는 같은 근거로 원격 관측과 정리를 재현한다. 미병합 취소 시에는 병합 SHA 없이 보존 여부를 확인한다.

### 공통 완료 기준

각 단계에서 대체된 코드·설정·명령 별칭·테이블·테스트·Fixture를 정리한다. 기존 DB와 백업의 자동 이관이나 구버전 호환 경로는 추가하지 않는다. 사용자 데이터는 보존한다. README·Product·Architecture·Domain·운영 문서는 실제 지원 경로와 배포 시점에 맞춰 동기화한다.

변경 범위의 회귀 테스트와 단계별 대표 시나리오를 확인한다. 전체 검증은 저장소 지침에 따라 WSL 전체 검증과 Windows 핵심 회귀 결과를 구분한다. 실제 실행과 모의 검증의 범위를 명시한다.
