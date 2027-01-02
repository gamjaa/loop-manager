# 2단계: Planner 제거, 실행 엔진 통합, 최종 검토와 운영 체계 (스키마 v4)

이전: [1단계: 문서 체계와 `product-design` 스킬 개편](phase-1-docs-and-skills.md) | [전체 로드맵](../DOCUMENT_WORKFLOW.proposal.md) | 다음: [3단계: Provider(`codex`·`agy`·`claude`)와 사전 사용량 한도 제어](phase-3-providers-and-quota.md)

이 문서는 Planner를 제거하고 확정된 Task부터 실행하는 **핵심 런타임 전환(신규 SQLite v4, Master·Node 프로토콜 v2)**을 정의한다. 단독 실행(`run`)과 상시 실행(`master`·`node`)을 공통 실행 엔진으로 통합하고, Requirement 최종 검토·보관, Worker의 현재 제품 문서 갱신, 운영 CLI와 `loop-manager` 스킬을 포함한다.

## 전환 경계와 제거 대상

이전 버전 DB·프로토콜과의 호환이나 자동 이관은 고려하지 않고 신규 DB(v4)와 Master·Node 통신(v2)을 새로 개발한다. 4단계까지 모두 완료한 뒤 일괄 전환·사용하므로 중간 단계의 실운영 호환 경로는 두지 않는다. 단, 호환되지 않는 구 DB·폐기된 설정(`mode=planner` 등)을 만나면 원본을 자동 삭제·초기화하지 않고 위치와 조치 방법을 안내한다.

이 단계에서는 [1단계](phase-1-docs-and-skills.md)의 파서·지침 위에 공통 실행 엔진과 운영 체계를 먼저 완성한다. 중앙 계정 관리(`[accounts]`·`account_limits`)를 제거하고 기존 실행기/모의 실행기 경계로 구현부터 보관까지 검증한다. 전용 `automation-*` 홈·`reuse_auth` 제거, 기본 CLI 홈 공유·고정 플래그, `agy` 실행, `models` 탐색·예외, 역할별 AI 시간 제한, `verify init` AI 분석 폴백과 사전 사용량 한도 제어는 [3단계](phase-3-providers-and-quota.md)에서 일괄 전환한다.

| 영역 | 제거 | 유지·변경 |
|---|---|---|
| 실행 진입점·부트스트랩 | 단독 `run`의 원격 자가 부트스트랩(`launcher.py`·`HANDOFF_EXIT`), `manual start`의 로컬 Worktree 준비(`PREPARING`·`manual-*.lock`), `master --no-local` 플래그 | `run`은 설치본에서 공통 엔진 + 프로세스 내 로컬 Node로 직접 실행. `master`는 기본 조율 전용이며 `--local` 지정 시 로컬 Node 참여. 자동 갱신은 `master --update-branch`와 원격 Node 동기화로 일원화 |
| 실행 설정 | `[loop] mode`, `[loop] max_workers`, `[accounts]`, Provider의 `planner` 역할 설정, Planner 전용 검증 예외, Node `planner` 역할, `[owner/repo]`·`[owner/repo/G-*]`·`[node:*]` INI 프로젝트/계정 섹션(시작 시 위치·조치와 함께 거부) | 정적 기본값(`max_ai_calls`, 모델 별칭, `level1`~`level6`, 기본 Reviewer, `fast_mode`, `verify_timeout_seconds`, `[execution]`, `[telegram]`)과 Node 시작 설정은 `config.ini` 유지. 프로젝트·Node·임계점·예외는 SQLite v4 관리. Node의 `worker`·`verify`·`reviewer`·`archive` 역할과 `PAUSED`·`DRAINING` 유지 |
| 계정 관리 | Master의 `[accounts]`, Node별 계정 매핑, 중앙 계정 동시 실행 예약, `account_limits` 테이블과 관련 분기·테스트 | Node별 실행 슬롯은 유지하고 중앙 계정 한도 관리를 제거한다. 3단계에서 세 Provider를 Node 기본 CLI 홈 공유로 전환한다. |
| 실행 지침·문서·스크립트 | `docs/AGENTS.planner.md`, 계획 전용 결과 형식·세션·프롬프트, `docs/PLANS.md`, `scripts/copy-project-files.{sh,ps1}`, `docs/EXECUTION_ENVIRONMENTS.proposal.md` | 작성 규칙·템플릿 6종은 `product-design`으로 이전. 공통 품질 기준(`references/quality.md`)과 파싱·의존성 검증 스크립트(`skills/product-design/scripts/`)를 런타임과 직접 공유하며 `version(root)` 지문에 포함 |
| 계획 자동화 | 계획 대상 탐색·재계획, 계획 PR·브랜치·작업 공간·피드백·게시 재시도·알림, 개별 Task 보관 | `planning/proposals.py`와 `planning/feedback.py`에서 구현 PR 식별·관측·기록·의견 처리·사용량 집계를 먼저 분리. 구현 PR의 Draft·재검토 유지 |
| 작업 배정 | `R-ID`를 Planner로 해석하는 분기와 계획 결과 수신 | `T-ID`에는 구현·검증·리뷰, `R-ID`에는 최종 검토·보관을 배정한다. v4·v2에서 `codex`·`agy`·`claude`를 수용하되 해당 실행기를 지원하는 Node에만 배정한다. |
| 원격 소유권 | `planner`·`executor` 분리 인수 | 저장소·`base` 조합당 단일 소유자. `owners`와 `takeover --expect` 유지(조회 실패·시간 경과로 자동 인수 금지) |

## Manager 실행 흐름

단독 실행과 분산 실행 모두 관측한 원격 `base`를 기준으로 같은 절차를 반복한다.

1. 현재 제품 문서, 활성·보관 변경 문서(`docs/changes/`), 구현 PR과 저장된 진행 정보를 대조한다. 병합·철회·취소와 중단된 작업을 먼저 반영한다. 철회 처리가 끝나기 전에 재시작해도 해당 Task를 다시 배정하지 않는다.
2. [1단계](phase-1-docs-and-skills.md)와 동일한 규칙으로 문서와 의존 관계를 검사한다. 실행 가능한 Task와 최종 검토할 Requirement를 각각 찾는다. 한 Requirement의 최종 검토나 보관 실패가 독립적인 작업을 막지 않는다.
3. Worker가 구현·테스트와 필요한 현재 제품 문서를 갱신하고 최초 완료 후보를 같은 세션에서 effort를 한 단계 높여 재점검한다. Manager가 필수 Verify를 실행하고 Reviewer가 해당 Task 범위와 기존 보장을 확인한다. 수동 제출도 Verify와 리뷰를 거친다.
4. 검증과 리뷰를 통과한 구현 PR을 게시한다. 사용자가 병합하고 Manager가 대상 `base`에 실제 병합된 사실을 확인하면 `T-ID` 선행 조건이 충족된다. PR을 열거나 병합 없이 닫은 경우에는 충족되지 않는다.
5. 최종 검토 대상은 Manager가 최신 `base`의 Verify 필요 여부를 먼저 판정하고, 필요 시 Verify 1회를 선행한 뒤 Reviewer에게 읽기 전용으로 배정한다. `SATISFIED` 확정 후 Requirement 폴더 전체를 `base`에 직접 보관 커밋한다. 원격 `base`에서 보관이 관측되면 `R-ID` 선행 조건이 충족된다.

### 의존 관계 실행 판정

| 상황 | 처리 |
|---|---|
| 형식 오류, 목록 내 중복, 자기 자신·자기 소속 Requirement 참조, 순환 | 원인과 관련 ID(순환 경로 포함)를 알리고 영향받은 작업만 보류 |
| 참조 대상 문서가 보이지 않음 | 보관·철회·삭제 이력과 PR 병합·보관 완료 근거를 확인. 조회 실패는 재확인하고 미존재 ID는 오류로 보류 |
| 유효한 선행 Task 미병합 또는 선행 Requirement 보관 완료 전 | 정상 대기(선행 Requirement에 Task가 아직 없어도 유효) |
| 선행 Task 취소 또는 직접 참조한 Requirement 철회 | 직접 의존한 작업만 차단하고 원인과 관련 ID를 알림. 이미 병합한 Task의 `T-ID`는 계속 유효 |
| 모든 직접 선행 조건 충족 | 의존성 검사 통과(우선순위·실행 한도·일시정지는 별도 적용) |

## Worker·Reviewer 권한과 제품 문서 갱신

### 역할별 권한 경계

| 대상 | Worker | Reviewer |
|---|---|---|
| 선택한 Task의 코드·테스트·설정·운영 문서 | 구현에 필요한 범위 수정, 관련 테스트 실행 | 변경과 검증 근거를 읽고 판단 |
| `docs/PRODUCT.md`, `docs/ARCHITECTURE.md`, `docs/domains/*.md` | 이번 PR로 달라지는 보장·구조·계약 갱신, 필요한 Domain 추가 | 변경 전 `base` 기준, 실제 구현, 갱신된 문서를 대조 |
| `docs/changes/**` (Requirement·Spec·Task·보관) | 읽기 전용(수정 금지) | 읽기 전용 |
| 다른 작업 공간, 사용자 checkout, Manager 상태, 인증 설정 | 수정 금지 | 수정 금지 |
| Git 게시, PR 조작, 필수 Verify, 완료 기록과 보관 | Manager 담당 | Manager 담당 |

- **Reviewer 보호 범위** — Task 리뷰·재검토와 Requirement 최종 검토에서 Reviewer는 프로젝트 파일과 Git 작업 공간(작업 트리·인덱스·HEAD·작업 브랜치)을 변경하지 않는다. 프로젝트 Hook과 MCP는 각 CLI의 기본 동작을 유지한다. Manager가 이들의 외부 서비스 동작까지 통제하지는 않는다. 위 표의 역할별 작업 권한은 그대로 적용한다.
- **검토 자료** — Manager가 실행 Node에서 검토 기준과 대상 커밋·후보 트리에 맞춰 변경 파일 목록, 파일별 diff, Verify 결과와 관련 실패 로그를 준비한다. 삭제·이동 등 비교에 필요한 변경 전 원문도 제공한다. 자료는 프로젝트 밖의 호출별 임시 경로에 두고 Reviewer가 Git 명령 없이 필요한 부분을 읽을 수 있게 한다. 최종 검토에서는 해당 Requirement의 병합 결과와 최신 검증 근거를 AC별로 대조할 수 있게 한다.
- **판정 적용** — 검토 중 후보나 작업 공간이 변경됐다면 해당 판정을 적용하지 않는다. 로컬 변경은 보존하고 기존 변경·복구 절차에 따라 검토 기준과 자료를 갱신한다. 검토 자료 누락으로 판단할 수 없으면 자료를 다시 준비하며 코드 결함으로 간주해 Worker를 호출하지 않는다.
- **구현 브랜치의 변경 문서 편집 금지**: `docs/changes/**`의 원본은 원격 `base`다. 구현 브랜치(`loop-manager/T-xxx`)에서 `docs/changes/**`가 변경된 경우(Worker 편집이든 사용자 직접 편집이든) 작업물을 보존한 채 게시를 중단하고 `BLOCKED`로 전환해 변경 문서를 `base`에 반영하도록 안내한다. 게시·리뷰 직전 `git diff origin/{base}...HEAD -- docs/changes` 단일 검사로 권한 경계와 크래시 복구 시 출처 일관성을 보장한다.
- **Domain 구조 변경 제한**: Worker의 Domain 파일 분리·통합·삭제는 Spec 또는 Task의 `Implementation`에 명시된 경우에만 허용한다. 별도 지시 없이 Product·Architecture를 전면 재작성하거나 `docs/FUTURE_IDEAS.md`에 아이디어를 추가하지 않는다.
- **Worker 자율 결정과 중단**: 파일 위치 변경이나 더 단순한 내부 구현은 자율 적용한다. 확정한 설계 변경이 필요한 대안은 원안을 구현하고 선택 의견으로 남긴다. Requirement·Spec 모순, 필수 설계 불성립, 새 제품 정책·승인 없는 외부 서비스·비용·보안·데이터 손실 판단, 기존 구현이 Task 전체를 이미 충족한 경우에는 `USER_DECISION`으로 보류한다(빈 PR 금지). 양쪽 변경을 보존할 수 없는 실제 병합 충돌은 `UNRESOLVABLE_CONFLICT`로 보고한다.
- **Reviewer 판정** — `FAIL`은 같은 Task에서 교정할 조건 위반·회귀·테스트 또는 문서 누락에 사용한다. 상충 명세나 새 정책 결정은 `USER_DECISION`으로 즉시 차단한다. `PASS`에 포함된 선택 개선 의견만으로 교정을 시작하지 않는다.

### 자동 교정과 중단 기준

Task의 구현·테스트 결함으로 Verify가 실패하거나 Task Reviewer가 `FAIL`을 반환하면 같은 Worker 세션에 근거를 전달한다. PR 재검토에서 발견된 결함도 포함한다. 교정 후보는 Verify부터 다시 진행한다. 최초 후보 재점검을 반복하거나 실패를 이유로 모델·effort를 자동 변경하지 않는다.

단독 실행 또는 Master의 `config/config.ini`에서 설치별 기본값을 관리한다. 프로젝트·Task별 예외는 두지 않는다.

```ini
[execution]
max_consecutive_verify_failures = 3
max_consecutive_review_failures = 3
max_auto_corrections = 5
```

| 중단 조건 | 판정 시점과 기본값 |
|---|---|
| 변경 없는 교정 | Worker가 교정 완료를 보고해도 후보 트리와 관련 입력이 모두 그대로면 Verify 재실행 전에 즉시 차단 |
| 동일 입력·동일 실패 | 같은 단계에서 직전 실패와 입력·실패 근거가 모두 같은 두 번째 실패에 차단. 2회로 고정 |
| 연속 Verify 실패 | 후보가 달라져도 구현·테스트 실패 3회째 차단. Verify 통과 시 해당 연속 횟수와 직전 실패 근거만 초기화 |
| 연속 Task 리뷰 실패 | Reviewer의 유효한 `FAIL` 3회째 차단. 사이에 수행한 Verify로 초기화하지 않음. `PASS`로 교정 과정 종료 |
| 합산 자동 교정 | 두 단계가 요청한 Worker 교정을 합쳐 최대 5회 수행. 마지막 교정의 Verify·리뷰까지 허용하고 추가 교정이 필요하면 차단 |

가장 먼저 충족한 조건에서 멈춘다. 최초 후보부터 실패를 센다. 예를 들어 Verify가 세 번 연속 실패하면 Worker 교정은 두 번이다. 실패 비교는 후보 트리 SHA와 단계별 기준(Verify 설정 지문 또는 리뷰 명세 지문), 실패한 검사와 정규화한 진단 또는 리뷰 지적 위치·근거를 사용한다. 시각·임시 경로·실행 ID·로그 순서는 제외한다. 의미 유사성을 판단하는 추가 AI 호출은 하지 않는다.

- **집계** — 한 번의 Worker 교정에서 여러 지적을 처리해도 합산 1회다. 최초 구현·최초 후보 재점검, 새 사용자 변경 요청의 최초 반영, 명세 변경에 따른 최초 재작업, 단순 `base` 충돌 해결은 제외한다. Provider·네트워크·GitHub 장애, 한도 대기, Verify 환경 문제와 실행 오류 재시도는 실패·교정 횟수에 더하지 않는다. Requirement 최종 검토와 공유 Verify는 별도 절차를 따른다.
- **유지** — Worker의 코드 수정·커밋, 무관한 `base` 변경, Manager 재시작, Node 재연결·인계, 세션 유실·모델 변경, 프로젝트 `pause`·`resume`으로 횟수를 초기화하지 않는다. `task_runs`에 진행 상태를 보존하고 같은 단계 결과의 재전송이나 재관측을 중복 집계하지 않는다.
- **초기화** — 해당 Task의 Requirement·Spec·Task에서 구현 기준이 실질적으로 바뀌거나 사용자가 직접 코드를 수정해 재개할 때, 새로운 PR 변경 요청이 확인될 때, 사용자가 명시적으로 `unblock`할 때 연속 실패·합산 횟수와 직전 실패 근거를 초기화한다. 일반 댓글·선택 제안·같은 요청의 재관측은 제외한다. `unblock`은 여전히 남은 차단 원인이나 필수 검증을 건너뛰지 않는다.
- **차단** — 해당 Task만 `BLOCKED`로 전환한다. Worktree·작업 브랜치·Worker 세션과 근거를 보존하고 열린 구현 PR은 Draft로 유지한다. 종료가 확인된 실행의 슬롯을 반환하고 독립 Task는 계속 진행한다. 프로젝트·T-ID·중단 사유·단계별 실패 및 합산 교정 횟수·마지막 실패 요약을 일반 알림 한 번으로 전달한다. `status`에서 상세 근거와 재개 방법을 제공한다.

### 현재 제품 문서 변경의 영향 구분

Task마다 현재 제품 문서를 갱신하므로 무관한 변경이 다른 작업을 연쇄 무효화하지 않도록 영향 범위를 구분한다.

| 변경된 `base` 문서 | 진행 중 Task (`READY`·`WORKING`·`VERIFYING`·`REVIEWING`) | 이미 열린 PR (`PR_OPEN`) |
|---|---|---|
| `docs/domains/<영역>.md` — 해당 Task의 Requirement·Spec·Task에서 참조하거나 후보가 수정한 Domain | `specification_fingerprint` 무효화, 최신 기준 반영 | Draft 전환 후 `base` 통합 및 필요한 교정·재검증 |
| `docs/domains/<영역>.md` — 해당 Task와 무관한 Domain | `specification_fingerprint` 유지(영향 없음) | 유지(무관한 Domain 변경만으로 Draft 전환 금지) |
| `docs/PRODUCT.md`, `docs/ARCHITECTURE.md` (공통 기준) | `specification_fingerprint` 무효화, 최신 기준 반영 | 즉시 `WORKING`(Worker 재호출)으로 돌리지 않음. 충돌이 없으면 `base` 통합 → `Verify`(코드 변경 동반 시) → `Reviewer` 경량 재확인으로 실제 위반·충돌 시에만 Worker 교정 |

## Requirement 최종 검토와 보관

### 최종 검토 대상과 Verify 필요 여부 판정

활성 Requirement에 병합된 Task가 하나 이상 있고 나머지가 모두 병합 또는 취소됐을 때 자동 검토한다. 실행 중·차단·PR 대기 중인 Task나 식별 오류가 남아 있으면 먼저 해결한다. Task가 없거나 전부 취소된 경우 사용자가 `requirement review <project> <R-ID>`로 최종 검토만 요청할 수 있다(미완료 작업이나 AC 건너뛰기 불가).

최종 검토에서 프로젝트 필수 Verify를 실행할지 여부는 Reviewer 반환 이후가 아니라 **Manager가 최종 검토 배정 직전에 프로젝트 공통 검증 기록(`verified_commits`)으로 결정론적으로 판정**한다.

1. **프로젝트 공통 `verified_commits` 누적**:
   - 각 Task가 Verify를 통과하면 `(candidate_sha, candidate_tree_sha, verified_base_sha, verify_command_fingerprint)`를 기록한다.
   - 어느 Task든 PR 병합 커밋 `M`의 트리가 `candidate_tree_sha`와 일치(또는 `verified_base_sha..parent(M)` 구간에 코드·검증 입력 변경이 없고 `M`이 검증된 후보 diff만 적용)하며, 그 Verify가 **전체 검증(`LOOP_VERIFY_BASE_SHA` 미전달) 또는 이미 `verified_commits`에 등록된 기준 커밋 대비 통과**한 경우에만 `M`을 해당 프로젝트의 `verified_commits`에 등록한다.
   - 어느 Requirement의 최종 검토든 최신 `base`에서 Verify를 통과하면 그 `base` 커밋도 `verified_commits`에 등록해 다른 Requirement와 공유한다.
2. **비코드·문서 변경 구간 제외 및 생략 판정**:
   - 최종 검토 시점의 `base`를 `B_now`라 할 때, 동일 `verify_command_fingerprint`의 `verified_commits` 중 `V == B_now`이거나 `V..B_now` 구간에 코드·검증 입력 변경이 없는 커밋 `V`가 존재하면 **`base` Verify를 생략(0회)**하고 그 검증 근거를 재사용한다.
   - `docs/changes/**`(신규 기획·명세·Task 추가, 다른 Requirement의 보관 커밋), `docs/FUTURE_IDEAS.md`, 그리고 `verify.json` v2 `inputs`에 포함되지 않은 문서 변경만 있는 구간은 코드 변경으로 보지 않는다.
3. **공유 Single-Flight Verify와 짧은 합류 대기**:
   - 위 조건을 만족하는 `V`가 없으면 동일 `(repo, B_now)`에 대해 **프로젝트 전체에서 `base` Verify를 1회만 실행(Single-Flight)**하고 결과를 대기 중인 모든 최종 검토가 공유한다.
   - 상시 Master에서는 프로젝트에 PR 병합이 방금 관측된 직후 연속 병합을 묶기 위해 짧은 합류 대기(기본 30초 debounce) 후 `base` Verify를 시작한다(단독 `run`은 대기 없이 즉시 실행). Verify가 실패하면 보관을 보류하고 실패 근거를 알린다.

### Reviewer 판정과 후속 처리

Reviewer는 최신 Requirement의 각 `AC`를 Spec, 구현, 테스트, 현재 제품 문서와 Verify 근거에 대조해 AC별 근거 또는 반례와 전체 판정을 반환한다. Manager는 누락·중복·미존재 AC나 세부 결과와 모순되는 전체 판정을 거부한다.

| 결과 | 처리와 다음 검토 |
|---|---|
| `SATISFIED` | 모든 AC와 필수 계약 충족 및 현재 제품 문서 일치 확인. 완료 판정을 기록하고 `base` 보관 커밋을 게시한다. |
| `UNSATISFIED` | 반례·관련 AC·기대/실제 결과를 알린다. 병합한 Task는 완료 유지. 후속 Task를 추가해 완료하면 다시 검토한다. |
| `UNRESOLVED` | 부족한 증거나 정책 충돌을 알린다. 임의로 정책을 바꾸거나 Task를 생성하지 않는다. |
| 호출·통신 장애 | 판정을 확정하지 않고 기존 재시도 정책에 따라 재시도한다. |

미충족·판단 보류 뒤에는 같은 입력으로 검토와 알림을 반복하지 않는다. 해당 Requirement·Spec 수정, 후속 Task 완료 또는 `requirement review <project> <R-ID>` 요청이 있으면 자격을 다시 확인한다. 완료를 강제하는 기능은 두지 않는다.

### 완료 판정과 보관 복구

- **보관 방식(현행 유지)**: Manager가 선정한 보관 대상을 `archive` 역할의 Node가 최신 `base`의 임시 Worktree(detached HEAD)에서 `docs/changes/[R-ID] .../` 전체를 `docs/changes/archive/`로 이동해 `base`에 직접 Push한다. 같은 저장소·`base`에는 한 번에 하나만 보관한다.
- **보관 커밋 트레일러**: 환경 이전에 대비해 보관 커밋 메시지에 `R-ID`, 검토한 `base` 커밋, 검토한 문서 묶음의 Git 트리 ID, 판정 결과를 Git 트레일러로 남긴다.
- **완료·보관 일관성**: 완료 판정 적용 직전 최신 상태를 재확인해 기획·Spec 변경, 미완료 Task 추가, 철회, 구현 변경(다른 기획의 순수 보관 이동 제외)이 있으면 판정을 무효화한다. **`R-ID` 선행 조건은 원격 `base`에 보관 커밋이 관측돼 완료가 확정된 시점에 충족**한다. 게시만 실패했다면 입력이 유효한 동안 보관만 재시도한다.
- **순수 보관 이동의 근거** — 검토한 묶음의 트리 ID, 보관 커밋 부모의 활성 폴더 트리 ID, 보관 커밋의 같은 이름 보관 폴더 트리 ID가 일치해야 한다. 원래 경로가 사라지고 보관 경로가 새로 생겼으며 그 밖의 변경이 없는지 확인한다. 상위 `docs/changes` 트리 SHA는 경로가 바뀌면 달라진다. 검토한 `base`와 보관 직전 부모가 다르면 사이의 커밋도 다른 기획의 순수 보관 이동인지 확인한다. 이 조건은 [4단계 원격 관측](phase-4-mirrorless-master-and-repo-cache.md#github-api-관측-계약과-rate-limit잘림-방지)에도 적용한다.
- **보관 복구와 재확인**: 신규 DB 복구 시 보관 커밋 트레일러와 이동 전후 문서 묶음 트리 일치를 검증한다. 수동 이동이나 이력 변형 등으로 신뢰할 근거가 없는 이미 보관된 `R-ID`에 후속 Task가 의존하면 해당 의존 조건만 보류하고, 사용자가 `requirement review <project> <R-ID>`로 **보관 문서를 현재 `base`에 대조해 이동 없이 DB 완료 근거만 재확정**할 수 있게 한다.

## 실행 중 문서 변경, 취소·철회와 복구

### 연속성과 취소·철회

- **T-ID 유지 vs 대체**: 같은 Requirement에서 같은 결과를 제공하고 기존 PR을 그대로 검토할 수 있으면 T-ID를 유지한다(오탈자·경로·제목 정정, 같은 목표의 정책·계약 보완, 선행 조건 추가). 소속이나 제공 결과가 바뀌거나 여러 독립 PR로 분할해야 하면 기존 미완료 Task를 취소하고 새 T-ID로 대체한다.
- **취소·철회 판정**: 원격 `base`의 변경 문서 전체를 정상 확인한 뒤 활성 Task 파일의 확정 삭제는 Task 취소, 활성 Requirement 폴더 전체의 확정 삭제는 기획 철회로 처리한다. `requirement.md`만 사라지고 하위 문서가 남거나 이동·식별 오류가 의심되면 문서 오류로 보류한다. `spec.md`만 삭제되면 남은 기획과 현재 계약으로 구현 가능한지 재평가한다.
- **안전한 중단과 PR 처리**: 취소가 확인되면 새 배정·게시를 막고 진행 중 호출을 안전하게 종료·대기하며 늦은 결과는 폐기한다. 원격 PR의 실제 병합 여부와 최신 커밋을 재확인한 뒤 해당 작업 전용 미병합 PR만 닫는다. 원격 브랜치와 미게시 편집은 자동 삭제하지 않는다. 취소와 병합이 엇갈렸다면 실제 병합 사실을 기록하고 알린다.

### 중단·취소·PR 닫기·되돌리기 복구

| 상황 | 복구 기준 |
|---|---|
| Manager 중단, 일시정지, 작업 공간 유실 | 같은 T-ID 유지. 원격 `base`·PR·작업 브랜치와 로컬 변경을 대조해 손실 우려가 없으면 원격 후보로 복원 후 재검증 |
| 사용자가 미병합 PR만 수동 닫기 | 자동으로 다시 열거나 새 PR을 만들지 않고 Task를 `BLOCKED`로 전환해 계속 진행/취소 확인. **사용자가 GitHub에서 해당 PR을 Reopen하면 관측 시 자동 재평가하고, `unblock` 요청 시에도 원격 브랜치가 남아 있으면 기존 닫힌 PR Reopen을 시도**(브랜치 삭제 시 취소 안내) |
| 확정 취소·철회 후 문서 복원 | 이전 ID로 자동 실행하지 않음(Tombstone 유지). 새 ID로 작성하고 유효한 구현만 검토해 재사용 |
| 완료 후 구현 되돌리기(Revert) | 과거 병합·완료 이력 유지. 활성 기획의 미충족 범위는 새 Task, 보관 기획의 재도입은 새 Requirement로 처리 |

## 사용자 판단, 재개와 알림 정책

### 차단 원인과 재개

Task는 `BLOCKED` 상태에 원인과 재평가 조건을 남기고, Requirement 최종 검토는 `UNSATISFIED`/`UNRESOLVED`를 유지한다.

| 원인 | 해결 방법 | 재평가 계기 |
|---|---|---|
| 제품 정책·설계 결정 필요 | 직접 또는 `product-design`으로 `base`의 Requirement·Spec·Task 수정 | 원격 `base` 반영 관측 시 |
| 선행 조건 취소·철회 또는 문서 오류 | 대체 작업·의존 관계 정리 또는 문서 수정 | 원격 `base` 반영 관측 시 |
| 병합 충돌·자동 교정 중단 | 보존된 작업물과 근거를 확인하고 코드·문서나 구현 브랜치 수정 | 관련 변경·새 PR 변경 요청 관측 또는 `unblock` 요청 시 [교정 기준](#자동-교정과-중단-기준)에 따라 재평가 |
| 미병합 PR 수동 닫기 | PR Reopen 또는 Task 취소 | PR Reopen 관측 또는 `unblock` 요청 시 |
| 설정·인증 등 외부 조치 필요 | 환경 복구 | 설정 변경 확인 또는 `unblock` 요청 시 |
| Requirement 미충족·판단 보류 | 후속 Task 추가 또는 기획·명세·검증 보완 | 후속 Task 완료·문서 수정·`requirement review` 요청 시 |

로컬 저장, Telegram 답장, PR 댓글, 시간 경과나 프로젝트 `resume`만으로 제품 결정을 확정하지 않는다. 관련 입력이 바뀌면 형식·의존성은 기계적으로, 정책 충돌은 질문을 제기한 역할이 재판단한다. 원인이 해소되면 유효한 작업물과 검증 근거를 유지하고 필요한 단계부터 재개한다.

### 알림 정책

단독 실행 또는 Master가 설치별 Telegram 수신처 한 곳으로 발송한다. Node는 사건만 보고한다. 답장·버튼으로 작업을 변경하지 않으며 제어는 CLI와 `loop-manager` 운영 스킬에서 수행한다. 알림을 끄더라도 실행과 상태 조회에는 영향이 없다.

```ini
[telegram]
notification_level = all
daily_summary_time =
```

기존 Bot 인증과 Chat ID 설정을 사용한다. 수신처가 설정되지 않으면 발송하지 않는다. `notification_level`은 전역 기본값이며 `project set owner/repo --notifications important`처럼 프로젝트별로 재정의한다. `--notifications inherit`은 예외를 제거한다. `project show`에서 적용값과 출처를 확인한다. Node 장애·Provider 인증 실패 등 프로젝트 공통 사건은 전역 수준을 따른다.

| 수준 | 자동 발송 범위 |
|---|---|
| `all` (기본) | 일반과 무음 |
| `important` | 일반만 |
| `off` | 발송하지 않음 |

#### 사건 분류와 메시지

| 전달 방식 | 사건 |
|---|---|
| 일반 | 사용자 판단·조치 필요, 사용자 개입 후 차단 재개 실패, 최종 검토 미충족·판단 보류, 구현 PR 검토 요청·재요청, 비동기 CLI 요청 최종 결과, 사용자 조치가 필요한 장기 무진전(담당 Node 장애로 해당 프로젝트 전체가 10분 이상 막힌 경우 포함) |
| 무음 | 신규 Task 구현 시작, 구현 PR 충돌 자동 해결(검토 재요청과 동시면 일반 알림에 통합), 차단된 Task의 자동 재개, Requirement 완료, 사용 한도에 따른 대기 진입·해제 |
| 상태 조회만 | 정상적인 선행 조건 대기, 일시 오류와 자동 재시도, 중간 단계 전환, 개별 Task 병합과 정상 보관 |

- 사용자 판단·조치와 PR 검토 요청은 즉시 발송한다. 같은 원인으로 여러 작업이 멈추면 직접 영향받은 ID만 하나의 질문에 모은다. 간접 대기와 미해결 문제의 반복 리마인더는 보내지 않는다. 알림 수준을 먼저 적용해 제외된 프로젝트가 묶음에 섞이지 않게 한다.
- 상시 Master는 같은 프로젝트의 첫 Task 시작부터 30초 동안 추가로 시작한 Task를 묶어 무음으로 보낸다. 단독 실행은 별도 대기 없이 종료 전까지 모아 발송한다. 사용량 제한은 Node·Provider·제한 범위별로 묶고, 해제 시점까지 진입 알림이 미발송이면 둘 다 생략한다.
- 차단에는 프로젝트·대상 ID·제목·원인·필요한 판단과 관련 문서·브랜치·PR 링크를 제공한다. PR 검토 요청에는 Verify·리뷰 결과, 변경 파일 수, 자동 교정 횟수와 PR 링크를 담는다. 한도 알림에는 Node·Provider·제한 구간·대기 Task 수와 재확인 시점을 담는다. 계정 식별자·실제 잔여율·비밀값·원본 로그는 전송하지 않는다. 상세 근거는 `status`에서 조회한다.

#### 발송과 복구

상태 변경과 발송 대기를 같은 SQLite 트랜잭션에 기록한다. `notification_outbox`의 사건 키로 재관측·재시작·보고 재전송에 따른 중복 등록을 막는다. 해결 뒤 다시 발생한 문제와 사용자 개입 후 재개 실패는 별도 사건이다. CLI에 이미 최종 결과를 출력한 요청은 Telegram으로 중복 통지하지 않는다.

발송 직전에 적용 수준과 유효성을 재확인한다. 이미 해소된 차단, 비활성화로 제외된 대기 항목은 취소한다. 전송 실패로 개발을 중단하지 않는다. 일시 오류는 미전송 부분부터 지수 백오프로 재시도하며 단독 실행이 끝나면 다음 실행으로 이어 간다. 인증·설정 오류와 대기·실패 건수는 `notifications status`에 표시한다. Telegram 수신 직후 DB 기록 전에 중단되면 같은 메시지가 재전송될 수 있다.

#### 일일 운영 요약

`daily_summary_time`을 비우면 비활성화한다. 상시 Master에서만 로컬 시각 `HH:MM`(예시 `09:00`)에 하루 한 번 무음으로 발송한다. 전역 무음 발송을 허용하고 프로젝트도 무음 수신 대상일 때만 해당 프로젝트를 집계한다. 전날 활동도 현재 미해결 항목도 없으면 생략한다.

기존 SQLite 이력에서 전날의 Requirement 완료·Task 병합·자동 교정·AI 호출 건수를 집계하고 발송 시점의 검토 대기 PR·사용자 조치 건수와 주요 대기 사유를 함께 표시한다. 교정 횟수가 초기화돼도 이미 수행한 교정은 그날 실적에 포함한다. 별도 모델 호출은 하지 않는다. 사용량은 전체 합계만 보내며 프로젝트별 상세 사용량은 `usage`로 조회한다.

#### 알림 검증

세 수준과 프로젝트 예외·상속, 공통 사건, 30초 묶음과 단독 실행 종료, 충돌 해결·검토 재요청 통합, 해소·비활성화에 따른 취소를 확인한다. 모의 시계와 전송기로 실패 후 재시작, 중복 보고, 요약의 날짜 경계·무활동 생략을 검증한다. Telegram을 꺼도 `status --attention`에서 같은 조치 항목을 찾을 수 있어야 한다.

## 공통 실행 엔진, SQLite v4와 운영 체계

### 2-1에서 고정할 공통 계약

- **입력 판정** — [공유 예제](phase-1-docs-and-skills.md#다음-단계와-공유할-검증-예제)의 동일한 문서·병합·보관 근거를 사용한다. `docs/domains/`·`docs/changes/`가 없다는 사실을 확인한 경우만 빈 집합으로 읽는다. 조회 실패나 불완전한 목록으로 취소·철회를 확정하지 않는다.
- **배정과 보고** — 조율 엔진이 대상·단계·담당 Node·실행 세대·입력 지문과 실행 권한을 정한다. 로컬 호출과 원격 v2 모두 같은 기준으로 결과를 수용한다. 동일 보고는 한 번만 반영하고 이전 세대의 결과로 현재 후보를 게시하거나 완료하지 않는다. 같은 입력으로 두 경로의 다음 상태와 대기 사유를 비교한다.
- **버전과 갱신** — `application/cluster.py`의 `version(root)`와 `runtime/revision_runtime.py`의 배포 입력을 함께 점검한다. 공용 파서만 수정해도 버전이 바뀌며 격리 사본에서 같은 모듈을 읽어야 한다. `docs/PLANS.md` 의존은 이때 끊고 파일 정리는 2-5에서 마친다. 기존 `HANDOFF_EXIT`는 Master와 원격 Node 갱신도 참조한다. 상수를 제거할 때 두 갱신 경로의 전환 성공·실패 신호를 함께 교체하고, 일반 종료·실패를 갱신으로 처리하지 않는지 확인한다.
- **후속 단계 경계** — 2단계는 기존 저장소 관측으로도 작동해야 한다. 프로젝트 등록 정보에 Master 로컬 checkout을 요구하지 않는다. 3단계는 호출과 가용 상태를, 4단계는 관측과 작업 공간 준비를 교체한다. 두 단계 모두 배정·완료 규칙은 그대로 사용한다.

### 단독 실행과 Master·Node 통합

단독 실행의 `Coordinator.run()`과 상시 실행의 `Master.cycle()`이 분기하던 구조를 공통 실행 엔진으로 통합한다. 한 프로세스 안에서도 로컬 Node가 원격 Node와 동일한 배정·결과 판정 계약을 사용한다.

| 진입점 | 실행 대상과 통신 | 종료 조건 |
|---|---|---|
| `run [project ...]` | 선택한 프로젝트를 내장 조율 로직 + 로컬 Node 프로세스 내부 호출로 처리(HTTP 서버·토큰 불필요) | 실행 중 작업·미반영 결과와 당장 진행할 단계가 없으면 대기 사유를 남기고 종료 |
| `master` | 유일한 API 서버(`127.0.0.1` 기본). 기본적으로 조율만 하며 `--local` 활성화 시 로컬 Node 참여 | 처리할 작업이 없어도 관측·요청 처리 지속 |
| `node <name>` | 지정한 Master에 접속해 배정 수신·Heartbeat·결과 보고(수신 포트 불필요) | 연결·중지·인계 규칙에 따라 대기 |

- **Task 담당 고정과 인계**: 최초 배정된 Node가 Task 종료까지 Worker·재점검·Verify·Task 리뷰·PR 교정을 맡는다(단계 종료 시 슬롯 반환). Requirement 최종 검토는 최신 `base`에서 독립 실행하므로 마지막 Task Node에 고정하지 않는다. 담당 변경은 사용자 명시 요청 시 이전 실행·쓰기 종료와 원격 보존을 확인한 뒤에만 수행한다.
- **수동 개발(`manual start`/`complete`) 통일**: 단독 실행과 Master 모두 `manual start`는 Task를 예약하고 브랜치명(`loop-manager/T-xxx`)만 반환한다(로컬 Worktree 미생성, `PREPARING`·`manual-*.lock` 제거). 사용자가 직접 구현·Push 후 `manual complete`로 제출하면 Verify·Reviewer부터 진행한다.
- **단독↔상시 전환**: 같은 SQLite 스키마를 사용하므로 이전 실행 완전 종료와 원격 배정·미게시 작업물 정리 확인 후 같은 상태 경로로 전환할 수 있다(동시 접근·DB 자동 병합 금지).
- **Node 페이로드 단계적 축소**: 공통 실행 절차를 먼저 검증한 뒤, 프로젝트 테이블 전체 복사 대신 선택한 작업·관련 의존 근거·후보·검증 정보만 전달하도록 줄인다.

### Git 브랜치와 구현 PR

- Task별 원격 브랜치는 `loop-manager/T-034`, PR 제목은 `[T-034] 작업 제목`으로 한다. 본문에는 기계 판독 메타데이터(`R-ID`, `T-ID`, `validated_head` 등 — 환경 이전 복구 필수 근거), 변경 요약, 검증 결과와 한계, 검토 사항, 사용량 요약을 Manager 구분 영역에 기록해 사용자 편집을 보존한다.
- Node는 Push 직전 실행 권한과 원격 HEAD를 확인하며 강제 Push하지 않는다.
- 열린 PR에 교정·충돌 해결·재검증이 필요하면 Draft로 전환하고 최신 후보 통과 후 Ready로 복귀한다. 충돌이나 관련 명세 변경이 없는 무관한 `base` 전진만으로 `PR_OPEN` PR을 Draft로 전환·재검증하지 않으며, 병렬 병합으로 생기는 결합 검증은 최종 검토의 공유 `base` Verify로 통합한다. Squash 병합과 병합 직후 GitHub의 자동 브랜치 삭제를 처리하며 Manager가 원격 브랜치를 자동 삭제하지 않는다.
- Master는 병합된 PR의 `merged_head_sha`를 담당 Node에 전달한다. Squash 병합 후 원격 브랜치가 삭제돼도 보존 여부를 확인할 수 있어야 한다. 병합 없이 취소된 Task는 병합 SHA를 요구하지 않으며, 미게시 커밋과 사용자 변경이 있거나 보존 여부가 불명확하면 정리를 보류한다.

### 작업 배정 순서와 동시 실행 한도

1. 철회·병합·중단·반환 결과를 먼저 반영하고 배정 가능 후보를 구한다.
2. 프로젝트 전체에서 `critical → high → normal → low` 순위를 적용한다(실행 중 작업 선점 중단 없음).
3. 높은 우선순위 작업의 미완료 선행 Task(및 `R-ID` 선행 기획의 남은 작업·최종 검토)에 대기 중인 후속 작업의 우선순위를 배정 시에만 상속한다. **이미 `CANCELLED`·`BLOCKED`된 후속 Task는 우선순위 상속에서 제외**한다.
4. 동순위에서는 교정·재개·검증·리뷰를 신규 구현보다 우선한다. 같은 조건의 프로젝트는 번갈아 선택하고 프로젝트 안에서는 실행 가능해진 시각(`ready_at`)이 오래된 순으로 배정한다. 별도 기아 방지 카운터는 두지 않는다(교정·검증은 반복 실패 상한으로 자연 종료). 최종 검토 기본 우선순위는 `normal`이다.
5. 자동 Node 선택은 필수 조건(OS·역할·Provider)을 충족한 Node 중 프로젝트 선호도, 기존 저장소 재사용 가능 여부, 남은 슬롯을 고려하되 선호 Node를 기다리며 가용 Node를 비워 두지 않는다.

| 자원 | 적용 기준 |
|---|---|
| 같은 Task | 한 시점에 한 Node에서 한 단계만 실행 |
| 프로젝트별 Worker | 전체 Node 합산 기본 1개(`workers`로 확장 가능) |
| Node별 AI 호출 | `max_ai_calls`(기존 `max_workers` 개명). Worker·재점검·Task 리뷰·최종 검토가 Provider 무관하게 공유 |
| Node별 Verify | AI와 별개로 기본 1개 |
| 보관(`archive`) | 같은 저장소·`base`에 한 번에 하나 |
| PR 병합·사용자 판단 대기 | 실행 슬롯 반환, 작업 공간·담당 유지 |

### SQLite v4 구조와 설정 경계

Git의 변경 문서가 목표·소속·직접 선행 조건의 원본이고, 원격 PR이 병합의 원본이며, SQLite는 관측 버전·실행 상태·검증 근거·완료 판정을 저장한다. 의존 관계 테이블/그래프는 `base` 문서에서 재구성 가능한 캐시이며 DB나 CLI에서 직접 수정하지 않는다.

| 테이블 | v4 설계 |
|---|---|
| `requirements` | `(repo, requirement_id)` PK. 문서 경로·버전, 선택적 Spec 버전, 상태(`ACTIVE`/`SATISFIED`/`WITHDRAWN`), 보관 커밋·트리 근거 유지(`WITHDRAWN` 행 삭제 금지) |
| `requirement_reviews` | 최신 검토 입력·세대, 검토 `base`, 전체 판정(`SATISFIED`/`UNSATISFIED`/`UNRESOLVED`), AC별 근거, 재검토 요청 결과 |
| `tasks` | `(repo, task_id)` PK, `(repo, requirement_id)` 복합 FK. `depends_on`(`T-ID`·`R-ID`), `complexity`, `risk`, `priority`, `status`, `ready_at`, `branch`, `pr_url`, `block_reason`. `sources`·`draft` 제거 |
| `task_runs` | 실행 세대, 입력 지문, 후보 SHA·트리 SHA, `verified_base_sha`, `merged_head_sha`, 작업 공간과 생성 당시 상위 경로, 단계별 연속 실패 횟수·직전 실패 근거, 합산 자동 교정 횟수, 중단·재시도, 수동 예약·비동기 요청 |
| `managed_prs` | 구현 PR 하나당 `task_id` 하나 연결(계획 PR 종류·컬럼·인덱스 제거). 열린 구현 PR 최대 1개, 닫힌 기록 보존 |
| `task_tombstones` | 취소된 Task의 최소 기록(문서 복원·정리 후에도 ID 재사용 방지) |
| `agent_calls` | 호출 ID(`invocation_id`) PK. `provider`는 `codex`·`agy`·`claude`를, `role`은 `worker`·`reviewer`·`final_review`·`verify_init`을 수용한다. Task 종료 후 Manager 소유의 상세 로그와 임시 자료만 정리하고(`completion.py`의 `agent_calls` 행 삭제 제거), 공유 CLI의 대화는 [3단계 세션 정책](phase-3-providers-and-quota.md#세션의-생성재개유실)을 따른다. **소형 행(프로젝트·대상·역할·Node·Provider·모델·토큰·결과·시각)을 SQLite에 유지**해 별도 집계 테이블 없이 `usage` 조회·일일 요약·중복 제거를 동시에 보장 |
| `verified_commits` | 프로젝트 공통 검증 완료 `base` 커밋 기록(`repo`, `base_sha`, `tree_sha`, `verify_command_fingerprint`, `verified_at`). Task 병합 일치 또는 최종 검토 `base` Verify 통과 시 갱신해 모든 최종 검토가 공유 |
| 공통 운영 테이블 | `validation_receipts`(대상 ID·단계·입력 구분), `external_jobs`(게시·보관·`verify_init`·3~4단계 Node 유지보수 요청), `notification_outbox`, `projects`(Master 로컬 `path` 비필수, `repo`·`remote_url`·`base_branch` 중심), `nodes`(3단계 모델 탐색·한도 가용 상태·재확인 시각, 4단계 캐시·Worktree 기능과 경로 설정 반영 상태 수용), `project_nodes`(`repo_path`·`worktree_root` nullable 포함), `assignments`, `pause_scopes` |

| 설정 저장 위치 | 관리 대상 |
|---|---|
| 설치별 `config/config.ini` | 시작 설정(`[loop]` `max_ai_calls`·`verify_timeout_seconds`, `[node]` `name`·`worktree_root`·`cache_root`·`allowed_paths`·`roles`·`providers`) + **정적 기본값**(Provider별 모델 별칭, `level1`~`level6`, 기본 Reviewer 모델/effort, `fast_mode`, `[execution]`의 연속 실패·합산 교정 상한, `[telegram]`의 알림 수준과 요약 시각, 3단계 역할별 AI 호출 시간 제한) |
| 환경 변수·로컬 인증 저장소 | `LOOP_MASTER_URL`, `LOOP_MASTER_TOKEN`, `LOOP_STATUS_TOKEN`, `LOOP_NODE_TOKEN`, Git·AI CLI 로그인, Telegram 알림 인증 |
| SQLite v4 | 프로젝트·Node 등록, 프로젝트-Node 허용·선호·경로 연결, `workers`, `verify_timeout_seconds` 예외, 프로젝트별 알림 수준 예외 + 3단계 활성화 대상(사용량 임계점, 프로젝트·역할별 모델/effort·시간 제한 예외, Task별 Worker 예외) |

단독 실행과 Master가 동일한 SQLite v4 스키마를 사용하므로, 기존 `assignments` 테이블 유무로 Master DB를 판별하던 분기를 제거하고 `LOOP_MASTER_URL`과 프로세스 잠금으로 로컬·원격 모드를 구분한다.

### CLI, `loop-manager` 운영 스킬과 인증

프로젝트 식별자는 `owner/repo`를 사용한다. 운영 스킬(`skills/loop-manager/SKILL.md`)은 `product-design`과 독립적으로 설치·사용하며, CLI는 사람 친화적 기본 출력과 기계 판독용 `--json` 옵션을 지원한다(운영 스킬은 항상 `--json` 지정). 단독 실행에서는 로컬 CLI, 상시 실행에서는 `LOOP_MASTER_URL` Master API에 연결하며 연결 실패 시 다른 DB나 Master로 자동 전환하지 않는다.

| 명령 | 결과 |
|---|---|
| `list` | 등록 프로젝트, `base`, 활성 여부 |
| `status` | 프로젝트별 실행·대기·사용자 조치 건수, 마지막 관측 시각 |
| `status owner/repo` | 사용자 조치 항목 우선 표시, 활성 Requirement별 Task·검토·보관 요약 |
| `status [owner/repo] --attention` | 사용자 판단이나 조치가 필요한 대상·원인·재개 방법과 검토 요청 PR |
| `status [owner/repo] --waiting` | 의존성·사용량 한도·Node 등 대기 원인과 다음 확인 시점 |
| `status [owner/repo] --prs` | 검토·병합 대기 중인 구현 PR과 링크 |
| `usage --today` | 단독 실행 호스트 또는 Master의 로컬 날짜 기준 오늘의 사용량 |
| `notifications status` | 인증값을 제외한 전역 설정, 발송 대기·실패 현황과 조치 안내 |
| `notifications test` | 관리 권한으로 설정된 수신처에 테스트 메시지를 한 번 보내고 성공·실패 보고 |
| `status owner/repo R-012` / `T-034` | 상세 판정·AC별 근거·단계·차단 사유·문서·PR·선행/후속 영향·최근 요청 결과(완료·취소·철회 포함) |
| `requirement review owner/repo R-012` | 활성 Requirement 최종 검토 또는 근거 유실된 보관 Requirement 재확인 요청 |
| `project show/set`, `project node add/remove`, `add`, `remove` | 프로젝트·Node 연결 및 실행 설정 관리 |
| `verify init owner/repo [--node build]` | 기존 검증 절차 탐색, 누락된 Verify 파일 생성, 실제 검증 후 설정 전용 PR 요청(2단계는 결정론적 생성, 3단계에서 AI 분석 폴백 연결) |
| `models [--node <name>] [--provider <p>] [--refresh]` | *(3단계 활성화)* Node별 로그인 상태·지원 모델·effort 조회 및 즉시 재확인(`--refresh`) |
| `nodes [register/pause/resume/drain/remove]`, `assign` | Node 등록·제어 및 Task 담당 고정 |
| `logs`, `usage`, `pause`, `resume`, `manual start/complete`, `unblock` | 기존 운영 제어 유지 |
| `backup <파일>`, `restore <파일> --confirmed-stopped` | 운영 DB가 있는 호스트에서 백업 파일 생성과 새 상태 경로로의 복원 |

- **운영 스킬 조회** — 사용자가 처리할 일을 물으면 `status --attention`부터 조회한다. 대기 원인, 검토할 PR, 오늘의 사용량은 각각 `--waiting`, `--prs`, `usage --today`로 좁혀 보고 필요한 대상만 상세 조회한다. 읽기 전용 조회로 설정을 변경하거나 테스트 메시지를 보내지 않는다.
- **인증 범위**: Master만 HTTP/HTTPS API를 개방한다(HTTPS는 공인 인증서·호스트명 검증, 평문 HTTP는 로컬·Tailscale 권장, HTTPS→HTTP 자동 전환 금지).
  - `LOOP_STATUS_TOKEN`: 전체 프로젝트 읽기 전용 상태·사용량 조회(단일 토큰, 프로젝트별 토큰 관리 테이블 생략).
  - `LOOP_MASTER_TOKEN`: 관리자 조회·설정·제어·Node 등록과 토큰 폐기. 단, `nodes register`와 토큰 재발급은 관리 터미널 전용이며 `loop-manager` 스킬은 토큰을 발급·출력하거나 모델 입력·로그에 남기지 않는다.
  - `LOOP_NODE_TOKEN`: 등록된 Node 자신의 Heartbeat·작업 Pull·결과 보고(Master에는 해시만 저장, 폐기 시 즉시 거부).
- **연결 단절·복구**: Heartbeat 3초, 실행 권한 30초 유지. 단절·만료 시 신규 호출·Verify·Push·보관 시작 금지, 진행 중 로컬 호출은 제한 시간 내 완료·보존, Master는 종료 확인 전까지 예약 유지(시간 경과로 자동 인계 금지). 담당 Node 장애로 해당 프로젝트가 10분 이상 진전 불가할 때만 일반 알림 1회.
- **자동 업데이트**: Master `--update-branch` 지정 시 60초마다 `origin` 확인, 격리 사본 검증 후 신규 배정 중지·진행 단계 반환 대기 뒤 전환. 지문이 다른 Node는 같은 커밋으로 격리 전환, 호환 불가 DB·프로토콜 변경은 자동 전환 보류.
- **로그와 실행 이력** — 복구 필수 자료는 기한으로 삭제하지 않는다. Task 종료와 필요한 후속 반영이 확정되면 Node가 상세 호출·검증 로그와 임시 파일을 정리한다. 진행 중인 Requirement의 최종 검토에 필요한 검증 요약과 `agent_calls`의 소형 행은 유지한다. 운영 진단 로그는 설치별 최근 7일을 보존한다. Worktree 정리와 로그 정리는 독립적으로 재시도하며 정리 실패로 완료 판정을 되돌리지 않는다.
- **DB 백업 파일 생성** — 운영자가 외부에서 백업 주기·저장 위치·보존과 삭제를 관리한다. 단독 실행과 Master 모두 예약 백업이나 백업 파일 순환 삭제를 수행하지 않는다. 기존 `backup` 명령을 외부 스크립트에서 호출할 수 있게 유지한다. SQLite Online Backup API로 복사하고 `quick_check` 통과 후에만 지정한 새 파일로 확정한다. 기존 파일은 덮어쓰지 않는다. Node의 미게시 변경과 미전송 보고는 운영 DB 백업에 포함되지 않는다.
- **복원** — 운영자 요청 시 이전 실행 중단을 확인하고 새 상태 경로에 전체 일시정지로 복원한다. 이전 실행 권한과 Node 인증을 무효화하되 담당 이력은 대조용으로 남긴다. 원격 Git·PR과 재등록한 Node의 미게시 변경·미전송 보고를 대조하고 기존 담당을 복구하거나 사용자가 인계를 결정한 뒤 재개한다.

## 프로젝트별 Verify 정책

### 프로젝트별 Verify 명령과 실행 환경

프로젝트 Git에서 [기존 Verify 규약](../VERIFY.md#등록-프로젝트의-필수-verify)을 유지한다. Manager는 검증할 커밋과 실행 한도를 고정하고 담당 Node가 해당 Worktree에서 필수 명령 하나를 실행한다. 프로젝트가 빌드·정적 검사·테스트의 순서와 내부 병렬 실행을 정한다. Task의 Validation은 이번 변경에서 확인할 결과와 개별 테스트를 기술한다. Worker의 관련 테스트와 수동 제출도 필수 Verify를 대체하지 않는다.

| 프로젝트의 정의 | 실행 방법 |
|---|---|
| 별도 명령 설정 없음 | Windows는 `scripts/verify.ps1`, POSIX는 `scripts/verify.sh`를 사용한다. |
| `scripts/verify.json` v2 | 현재 OS의 `commands.windows` 또는 `commands.posix` 인자 배열을 사용한다. `cwd`는 Worktree 안으로 제한하고 `environment`에는 공개 가능한 테스트 설정만 둔다. |
| 정의 오류·대상 OS 명령 누락 | 다른 명령을 추측하거나 검증을 생략하지 않는다. 해당 프로젝트와 Node에 부족한 조건을 표시한다. 명시한 v2가 잘못돼도 기본 스크립트로 우회하지 않는다. |

Verify 설정이 없어도 프로젝트 등록과 관측을 허용한다. 등록 시 별도 clone을 요구하지 않는다. 최초 배정된 Node가 작업 공간 준비 시 기본 실행 조건을 확인하고 Verify 직전에 실제 후보의 명령을 확정한다. 정의가 없으면 `project show`에 미확인과 설정 필요를 구분해 표시한다. 설정이 필요한 경우 일반 구현은 대기시키고, 사용자가 Loop Manager 명령으로 검증 파일을 생성할 수 있게 한다. 단독 실행과 Master에서 선택한 Node 모두 지원한다. 검증 절차 자체를 고치는 Task는 수정한 후보로 확인할 수 있다. 기존 검사를 제거하거나 실패를 무시한 변경은 Reviewer가 검토한다.

모든 Task에 같은 프로젝트 검증 진입점을 사용한다. 변경 범위별로 어떤 테스트를 실행할지는 프로젝트가 정한다. Manager는 Task 검증과 최종 검토용 검증 모두 **이미 `verified_commits`(동일 `verify_command_fingerprint`)에 존재하는 기준 커밋이 있을 때만** 비교 기준을 `LOOP_VERIFY_BASE_SHA`로 전달하고, 대상 커밋을 `LOOP_VERIFY_HEAD_SHA`로 전달한다. 신뢰할 수 있는 비교 기준이 없거나 이력을 확인할 수 없으면 `LOOP_VERIFY_BASE_SHA`를 비워 범위를 축소하지 않고 전체 필수 검증을 실행한다. 두 SHA가 같다는 이유로 최초 검증을 빈 검사로 통과시키지 않는다.

Node에 설치된 도구를 기본으로 사용한다. 컨테이너·가상 환경·테스트 DB가 필요하면 프로젝트의 검증 절차에서 준비하고 정리한다. Loop Manager 자체의 WSL 검증 방식은 강제하지 않는다. Manager·Node 관리 토큰과 알림 인증 정보를 검증 프로세스에 넘기지 않는다. 공유 DB·포트·임시 경로는 동시 실행끼리 충돌하지 않게 프로젝트가 분리한다. Worktree만으로 실행 계정의 권한까지 격리되지는 않으므로 신뢰할 수 있는 프로젝트를 해당 Node에 연결한다.

### 시간 제한과 실패 처리

Master 또는 단독 실행의 `config.ini`에 있는 `verify_timeout_seconds`를 기본값으로 사용한다(기본 600초). 프로젝트별 예외는 `project set owner/repo --verify-timeout-seconds 1200`처럼 설정하고 `project show`에서 적용값과 출처를 확인한다. 다음 Verify부터 적용하며 실행 중인 제한을 바꾸지 않는다. Task마다 별도 설정은 두지 않는다.

Node의 Verify 슬롯은 Task와 최종 검토가 공유한다. 슬롯 대기와 최종 검토 합류 대기 30초는 실행 시간에서 뺀다. 명령 시작부터 프로젝트 내부의 환경 준비·빌드·테스트·정리까지 하나의 제한을 적용한다. 정상 종료 코드 0, 종료 확인, 동일 후보와 검증 입력 유지가 모두 확인돼야 통과한다. 시간 초과 후 종료 확인에 필요한 시간은 별도로 기록한다.

| 관측 결과 | 처리 |
|---|---|
| 구현·테스트 실패 | [자동 교정과 중단 기준](#자동-교정과-중단-기준)을 적용해 같은 Task의 Worker에게 실패한 검사와 진단을 전달하거나 해당 Task만 차단한다. |
| 도구·권한·설정 누락 | 실행에 필요한 조건을 알리고 영향받는 범위만 보류한다. 담당 Node를 유지하며 환경 수정 뒤 Verify부터 재개한다. |
| 일시적인 외부 장애가 확인됨 | 동일 후보로 한 번만 자동 재시도한다. 실패 원인이 불명확하면 진단을 보존하고 임의로 통과시키거나 반복 실행하지 않는다. |
| 시간 초과 | 하위 프로세스까지 종료를 확인한다. 제한과 경과 시간, 마지막 출력과 진행 단계를 제공한다. 자동 연장이나 같은 조건의 무조건 재실행은 하지 않는다. |
| 종료 여부 불명 | 해당 Node의 Verify 슬롯과 작업 공간을 보존한다. 실제 종료를 확인할 때까지 중복 실행·인계·정리를 금지한다. |
| 최종 검토용 공유 Verify 실패 | 같은 결과를 기다린 Requirement의 검토·보관을 보류하고 한 번만 알린다. 이미 병합한 Task를 다시 열지 않는다. 원인 해소 뒤 한 번의 재검증 결과를 공유한다. |

### 검증 근거 공유와 무효화

앞서 확정한 `verified_commits`와 동일 `(repo, B_now)`당 한 번 실행하는 원칙을 유지한다. 기존 후보 판정에 쓰는 로컬 지문에는 절대 경로와 전체 환경이 들어가므로 프로젝트 공통 비교에는 그대로 사용하지 않는다.

- 공통 `verify_command_fingerprint`는 프로젝트 상대 경로로 표현한 검증 명령·작업 위치, 검증 정의, 유효한 시간 제한, 검증에 영향을 주는 실행 환경과 선언한 입력을 비교한다. Task ID, 임시 Worktree 절대 경로, 무관한 환경 변수는 제외한다. 인증 원문은 기록하지 않는다. 입력의 동등성을 확인할 수 없으면 이전 성공을 재사용하지 않는다.
- 실행마다 달라지는 비교 기준과 대상 SHA는 검증 기록에 남기고 명령 자체의 지문에서는 제외한다. 변경 범위만 검증한 결과를 프로젝트 공통 근거로 쓰려면 비교 기준에서 이미 통과한 범위와 이번 검사로 최신 트리의 검증 범위가 충족됨을 확인해야 한다. 확인할 수 없으면 전체 검증을 수행한다.
- `inputs`가 비어 있거나 불완전할 때 임의의 코드·설정 변경을 검증 대상 밖으로 추정하지 않는다. 검증 명령·스크립트 변경 및 직접 검증 입력으로 선언한 문서 변경은 일반 문서 제외 규칙보다 우선한다. 변경 목록이 불완전하면 [4단계의 관측 정책](phase-4-mirrorless-master-and-repo-cache.md)에 따라 검증한다.
- 여러 최종 검토가 대기하면 한 Node에서 검증하고 결과를 공유한다. 대기 중이거나 실행 중에 `base`·검증 설정이 바뀌면 적용 직전에 최신 기준을 다시 확인한다. 이전 성공을 새 입력의 성공으로 기록하지 않는다. Reviewer 호출만 일시 실패하고 입력과 성공 근거가 유효하면 Reviewer만 재시도한다.

[GitLab의 실패 원인별 재시도](https://docs.gitlab.com/ci/yaml/#retrywhen), [프로젝트와 실행기의 시간 제한](https://docs.gitlab.com/ci/runners/configure_runners/#set-the-maximum-job-timeout), [GitHub의 자체 호스팅 실행 환경 주의사항](https://docs.github.com/en/actions/reference/security/secure-use#hardening-for-self-hosted-runners)을 참고했다.

### Verify 설정이 없는 프로젝트의 초기화

사용자가 `verify init owner/repo [--node build]`를 요청하면 검증 파일을 준비한다. 등록만으로 파일을 생성하지 않는다. 단독 실행은 로컬 Node에서 처리하고, 상시 실행은 관리 권한으로 Master에 요청한다. Node를 생략하면 프로젝트의 허용·선호 조건에 맞춰 하나를 선택한다. 지정한 Node가 오프라인이면 그 Node를 기다린다.

1. Master는 고정한 `base` 커밋과 요청 ID를 기록하고 기존 Pull·결과 보고 경로로 초기화 작업을 전달한다. 원격 셸 명령이나 임의 파일 경로를 받지 않는다. Task가 없어도 요청할 수 있으며 담당 Task의 인계나 완료로 처리하지 않는다.
2. Node는 전용 작업 공간에서 기존 Verify 정의, CI 설정과 빌드·테스트 명령을 확인한다. 유효한 정의가 있으면 변경 없이 종료한다. 잘못된 설정이나 일부 OS만 지원하는 기존 설정은 그대로 두고 부족한 항목을 알린다.
3. 기존 통합 검증 명령이 명확하면 AI 호출 없이 이를 호출하는 최소한의 `scripts/verify.json` v2를 생성한다. 복잡한 CI나 모노레포 등 분석이 필요하면 2단계에서는 발견한 후보와 판단이 필요한 이유를 반환하고 생성·게시를 보류한다. [3단계](phase-3-providers-and-quota.md#ai-호출-시간-제한)부터 이 경우에만 기존 Worker 실행기를 초기화 전용 권한으로 호출한다. 일반 Worker와 같은 AI 슬롯·사용량 정책을 적용한다. 여러 단계가 필요하면 대상 OS의 `scripts/verify.sh` 또는 `scripts/verify.ps1`에 절차를 담는다. 새 검증 파일만 만들고 제품 코드·문서·CI·빌드 설정·기존 테스트는 건드리지 않는다. 필수 검사 범위가 불분명하면 발견한 후보와 차이를 제시해 선택을 요청한다. 실행할 검사가 없을 때 성공만 반환하는 파일을 만들지 않는다.
4. Node는 **Verify 실행 직전에 변경 파일 범위를 검사**해 새 검증 파일(`scripts/verify.*`) 외 다른 파일이 수정되지 않았음을 확인한 뒤, 기존 Verify 슬롯과 제한으로 실제 실행한다. 범위 밖 수정이나 실행 실패가 있으면 진단과 초안을 보존하고 게시를 보류한다. 결과에 생성 파일, 실행 명령, 확인한 OS, 성공·실패와 미검증 범위를 남기며 다른 OS의 성공을 추정하지 않는다.
5. 성공하면 Node가 요청별 브랜치(`loop-manager/verify-init/<요청ID>`)에 게시하고 Manager가 설정 전용 PR을 연다(이전 병합·종료된 `verify-init` 브랜치와의 충돌 방지). 사용자가 병합하고 원격 `base`에 반영된 설정을 Node가 확인하면 해당 환경에서 대기한 작업을 재평가한다. 최초 실행 결과로 Task 검증을 대체하지 않는다.

초기화 요청은 기존 운영 요청 기록에 연결한다. 구현 PR 전용 `managed_prs`에 가짜 T-ID를 넣지 않는다. 같은 프로젝트·`base`의 중복 요청은 진행 중 요청이나 열린 기존 PR을 반환한다. 게시 직전 `base`에 설정이 추가됐거나 명령 근거가 바뀌면 다시 확인한다. 소유가 불분명한 브랜치와 사용자 편집은 덮어쓰지 않는다.

기존 테스트가 실패하면 초기화 요청에서 임의로 고치거나 제외하지 않는다. 일반 구현이 검증 준비를 기다리는 동안에도 원격 `base`의 Task `Implementation`에 `scripts/verify.json`·`scripts/verify.ps1`·`scripts/verify.sh` 경로가 명시된 Task는 검증 환경 구축·복구 작업으로 판단해 Worker 단계에 진입할 수 있다. 해당 구현 PR도 게시 전에 실제 필수 Verify와 독립 리뷰를 통과해야 한다. 별도 권한 필드는 추가하지 않는다.

### Worker의 검증 설정 수정 범위

| 변경 | 권한과 확인 방법 |
|---|---|
| Task에 필요한 테스트 추가, 결함 수정, 확정한 동작에 맞춘 기대값 갱신 | 일반 Worker가 수행한다. Reviewer는 변경 전후에 보장하는 동작을 대조한다. |
| 필수 Verify 진입점(`scripts/verify.json`, `scripts/verify.ps1`, `scripts/verify.sh`) 변경 | 원격 `base`의 Task `Implementation`에 해당 파일 경로가 명시된 경우에만 허용한다. 변경 전후의 검사 범위와 대체 근거를 PR에 남긴다. |
| 연결된 빌드 설정, 테스트 선택·제외 규칙, 통과 기준 변경 | 원격 `base`의 Spec 또는 Task에 변경 목적과 범위를 명시한 경우에만 허용하며 Reviewer가 변경 전후 검사 범위를 검토한다. |
| 실패를 숨기는 테스트 삭제·건너뛰기, 오류 무시, 성공 코드 강제 | 자동 교정으로 허용하지 않는다. 기존 보장을 폐기해야 한다면 사용자가 먼저 변경 문서에서 새 기준을 확정한다. |
| Manager의 실행 제한·인증·Node 설정 변경 | 운영 권한으로만 처리한다. Worker가 테스트 시간 초과를 피하려고 바꿀 수 없다. |

Manager는 필수 Verify 실행 전에 원격 `base`와 후보의 **필수 Verify 진입점 파일(`scripts/verify.json`, `scripts/verify.ps1`, `scripts/verify.sh`)**을 대조한다. Task의 `Implementation`에 해당 경로가 명시되지 않은 변경이 있으면 작업물을 보존하고 변경된 명령의 실행과 게시를 보류하며 `USER_DECISION`으로 근거를 요청한다. 승인된 변경은 이전 성공을 무효화하고 새 기준으로 검증한다. 연결된 빌드 설정(`package.json`, `pyproject.toml` 등) 변경에 따른 간접적인 검사 누락과 테스트 약화는 Reviewer가 확인한다.

기존 파일 보호는 [Gradle의 초기화 옵션](https://docs.gradle.org/current/userguide/build_init_plugin.html), 최소 설정 생성은 [pre-commit의 설정 예시 생성](https://pre-commit.com/#pre-commit-sample-config), 변경 권한 판단에 쓰는 기준 브랜치는 [GitHub의 CODEOWNERS 적용 방식](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/customizing-your-repository/about-code-owners)을 참고했다.

## 완료 체크리스트

아래 다섯 단위를 순서대로 구현·검증한다. 2-1에서 공통 조율 엔진 + 프로세스 내 로컬 Node 호출 계약을 먼저 고정해 2-2~2-3이 처음부터 공통 엔진 위에서 동작하도록 한다. 완료 후 3단계로 이어 간다.

### 2-1. 문서 판정, 신규 저장·통신 계약과 공통 엔진 골격

- [x] 1단계와 같은 예제에서 파싱·ID·의존성 판정이 일치하고 `skills/product-design/scripts/`를 직접 공유한다(`version(root)`·`revision_runtime`에 포함, 실행 버전 계산과 격리 사본에서 `docs/PLANS.md` 의존 제거). Git 원문으로 의존 관계 캐시를 재구성할 수 있다.
- [x] 구현 PR 관측·피드백·사용량 처리를 계획 PR 코드에서 분리했다. 중앙 계정 관리(`[accounts]`·`account_limits`)와 `launcher.py` 단독 자가 부트스트랩을 제거했다.
- [x] 신규 SQLite v4(`projects` 로컬 `path` 비필수, `project_nodes`·`task_runs`·`agent_calls`·`nodes`의 3·4단계 확장 필드 포함)와 프로토콜 v2를 구축하고, 단독·Master DB 구분을 `assignments` 테이블 유무가 아닌 `LOOP_MASTER_URL`·잠금 기준으로 전환했다. 호환되지 않는 구 DB와 폐기된 설정 키(`[loop] mode`, `max_workers`, `[accounts]`, `[*.roles] planner`, `[owner/repo]` INI 섹션)는 원본을 보존하고 조치를 안내한다.
- [x] [공통 계약](#2-1에서-고정할-공통-계약)에 따라 로컬 Node와 v2의 동일·중복·이전 세대 보고를 대조했다. 공용 파서만 변경해도 실행 버전이 달라지고 `HANDOFF_EXIT` 제거 뒤에도 Master 갱신과 원격 Node 동기화가 유지된다.

#### 2-1 검증과 인계

- `transition/document-workflow`에서 `./scripts/verify.ps1` 통과. WSL 전체 140개 통과, Windows 핵심 회귀 100개 통과·9개 건너뜀.
- 재점검에서 새 DB의 철회 전 병합 이력으로 실제 배정이 가능한지, 선행 근거가 사라지거나 실행 버전이 바뀌면 이전 권한을 회수하는지 확인했다. 개명과 삭제 후 ID 재사용을 구별하고 불완전한 PR 응답으로 취소를 확정하지 않는 회귀도 포함했다.
- [공유 예제 대조](../../tests/test_rewrite_catalog.py)와 [Git 원문 재관측](../../tests/test_rewrite_git.py)으로 순환·병합·철회·조회 실패와 캐시 재구성을 확인했다. [v4 저장소](../../tests/test_rewrite_state.py)에서 구 DB·설정 원본 보존과 경합을 확인했다.
- [단독 실행](../../tests/test_rewrite_coordinator.py)과 [v2](../../tests/test_cluster.py)는 모의 실행기를 사용했다. 루프백 HTTP와 임시 Git 원격의 Master·Node 격리 실행은 실제 프로세스로 확인했다. GitHub PR·의견·보관 근거는 모의 입력이다. 실계정 호출·게시·배포는 하지 않았다.
- 다음은 2-2다. `application/node.py`의 `execute`에 Worker·재점검·Verify·Reviewer를 연결하고 `Master.pull`의 우선순위 상속과 `PUBLISH` 대기 이후 구현 PR 게시를 구현한다. Provider 교체는 3단계, mirror 교체는 4단계에 둔다.

### 2-2. 단독 실행과 구현 PR

- [x] 공통 엔진 기반 단독 실행에서 Task 배정, 우선순위 상속(`CANCELLED`·`BLOCKED` 후속 제외), Worker 구현·제품 문서 갱신, 최초 후보 재점검, Verify, Reviewer, 구현 PR 생성까지 연결했다. 수동 제출(`manual start` 예약·브랜치 반환 → `manual complete`)도 필수 Verify와 리뷰를 통과해야 한다.
- [x] `docs/changes/**` 편집 차단, Domain 구조 변경 제한, `PRODUCT.md`/`ARCHITECTURE.md` 변경 시 `PR_OPEN` 경량 재확인 및 무관한 Domain 변경 비영향, Worker의 `scripts/verify.*` 무단 수정 차단(`USER_DECISION`)을 확인했다.
- [x] 검토 자료 제공, 변경 없는 교정 중단, 단계별 실패·합산 교정 상한, 차단·재개와 PR 피드백 중복 처리를 확인했다.

#### 2-2 검증과 인계

- `transition/document-workflow`에서 `./scripts/verify.ps1` 통과. WSL 전체 152개 통과, Windows 핵심 회귀 100개 통과·9개 건너뜀. WSL 임시 디렉터리 삭제도 확인했다.
- 재점검에서 선행 조건을 기다린 수동 제출이 Verify부터 재개되도록 교정했다. 관련 Domain 변경 시 필수 Verify를 다시 실행하고 공통 문서만 바뀐 경우와 구분하는 회귀를 추가했다.
- [단독 실행 회귀](../../tests/test_task_execution.py)는 1단계 공유 예제와 파서를 사용한다. 임시 Git 원격에서 격리 checkout·커밋·Push·base 통합을 실행하고 프로젝트 Verify 명령을 실제 프로세스로 확인했다. 기존 Agent의 Codex 응답과 GitHub API는 모의 처리했다.
- 자동 구현과 수동 제출, 같은 세션 재점검·교정, 리뷰 중 변경 보존, 무관한 Domain 변경과 공통 문서 경량 재확인, Draft 전환과 복귀를 확인했다. Domain 삭제는 경로와 명시적 근거를 검사하고 의미상 분리·통합과 간접적인 테스트 약화는 Reviewer가 대조한다.
- 다음은 2-3이다. `catalog/workflow.py`의 병합·보관 관측과 `Master.pull`·`report`를 연결해 Requirement 최종 검토, 공통 Verify 근거, 원격 보관 확인과 복구를 구현한다. Provider 교체와 무클론 관측은 각각 3·4단계에 둔다.

### 2-3. 병합과 Requirement 완료

- [x] 구현 PR 병합으로 T-ID가 충족되고 최종 검토 통과와 원격 보관 관측 후에만 R-ID가 충족된다. AC 누락·판정 모순·근거 유실을 구분한다. `agent_calls` 소형 행은 종료 후에도 유지한다.
- [x] 공통 Verify 근거(`verified_commits`) 재사용·동시 검증 합류, 검증 입력 변경에 따른 무효화, 실행 중 문서 변경·취소·철회·PR 닫기와 보관 게시 실패 후 복구를 확인했다.

#### 2-3 검증과 인계

- `develop`에서 재점검 후 `./scripts/verify.ps1` 통과. WSL 전체 160개 통과, Windows 핵심 회귀 100개 통과·9개 건너뜀. WSL 실행별 임시 디렉터리 삭제를 확인했다.
- PR 닫기·다시 열기 직전에 소속과 양쪽 HEAD를 확인한다. 후속 Task가 추가되면 보관 배정과 이전 충족 판정을 무효화하는 회귀를 추가했다.
- [공유 예제 기반 회귀](../../tests/test_task_execution.py)에서 임시 Git 원격과 실제 Verify 프로세스로 후보 검증 재사용, 검증 합류·무효화, 판정 오류, 미충족 후 재요청, PR 닫기·재개·취소와 병합 경합을 확인했다. [관측 회귀](../../tests/test_rewrite_catalog.py)에서 실행 중 명세 변경과 철회·선행 근거 유실을 확인했다.
- detached Worktree에서 보관 커밋을 만들어 임시 원격에 Push하고 연속 보관과 새 DB 복구, 보관본 변경, 수동 이동 후 재검토를 확인했다. 보관 게시 실패는 예외 주입으로 재현했다. GitHub API와 Codex 응답은 모의 처리했다. 운영 저장소 게시와 실계정 호출은 하지 않았다.
- 2-2의 개발 DB는 보존하고 새 상태 경로로 초기화한다. 다음은 2-4다. `application/cluster.py`의 Node 역할 비활성화와 로컬 참여 방식을 정리하고 `Master.pull`·`report`의 Task·Requirement 배정을 단독·상시 로컬·원격에서 대조한다. 인증 분리, 소유권·실행 한도와 연결 복구를 검증한다. Provider 교체와 무클론 관측은 각각 3·4단계에 둔다.

### 2-4. 분산 실행과 복구

- [ ] 단독 실행·`master --local` 로컬 Node·원격 Node의 배정과 판정이 같고 Master는 기본 조율 전용(`--no-local` 제거)이며 Master만 수신 포트를 연다. `LOOP_STATUS_TOKEN`(전체 읽기 전용)·`LOOP_MASTER_TOKEN`(관리)·`LOOP_NODE_TOKEN`과 `nodes register` 관리 터미널 제한을 지킨다.
- [ ] 단일 소유권과 프로젝트·Node별 동시 실행 한도를 지킨다. 연결 단절·재시작·중복 보고에서 담당과 작업물이 보존되며 자동 인계 없이 복구하고 명시적 인계 시 중복 실행·게시를 방지한다.

### 2-5. 운영과 구 경로 정리

- [ ] 프로젝트·Node 등록, 로컬·원격 CLI(`--json` 포함)와 `skills/loop-manager/SKILL.md` 운영 스킬, 결정론적 `verify init`, Telegram 수준·묶음·일일 요약, `master --update-branch` 자동 업데이트, 수동 DB 백업·복원(토큰·실행 권한 무효화, 담당 이력 보존)을 확인했다.
- [ ] Planner, 계획 PR, 기존 `docs/requirements/`·`docs/plans/` 및 G-ID 실행 경로, `scripts/copy-project-files.{sh,ps1}`, `docs/PLANS.md`, `docs/AGENTS.planner.md`, `docs/EXECUTION_ENVIRONMENTS.proposal.md`와 폐기된 설정·별칭·테스트·Fixture를 정리했다.
- [ ] `verify init`을 명확한 명령·판단 필요·기존 설정으로 나눠 검증했다. 명확한 경우에만 새 파일을 만들고 실제 검증 성공 후 전용 PR을 요청하며 어느 경우에도 AI를 호출하지 않는다.
- [ ] 1단계 스킬로 작성한 변경 문서를 새 런타임에서 구현 PR부터 최종 검토·보관까지 E2E 검증하고 [공통 완료 기준](../DOCUMENT_WORKFLOW.proposal.md#공통-완료-기준)의 회귀를 통과했다.
