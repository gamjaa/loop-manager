# 3단계: 최우선 Provider(`codex`·`agy`)·`claude` 지원과 사전 사용량 한도 제어

이전: [2단계: Planner 제거와 실행 엔진 통합](phase-2-execution-engine-and-workflow.md) | [전체 로드맵](../DOCUMENT_WORKFLOW.proposal.md) | 다음: [4단계: 무클론 Master와 Node 저장소 캐시](phase-4-mirrorless-master-and-repo-cache.md)

[2단계](phase-2-execution-engine-and-workflow.md#완료-체크리스트)에서 중앙 계정 관리(`[accounts]`·`account_limits`)를 제거하고 공통 실행 엔진을 구축했다는 전제에서 진행한다. 이 단계에서는 기존 전용 홈(`automation-*`·`reuse_auth`·`provider_home.py`·`windows_runtime.py`)과 세션 파일 자동 삭제 로직을 제거하고, `codex`·`agy`·`claude`의 기본 CLI 홈 공유·고정 플래그·세션 보관, `models` 탐색·역할/모델 예외, 역할별 AI 호출 시간 제한, `verify init` AI 분석 폴백과 사전 사용량 한도 제어를 완성한다. 4단계 완료 후 일괄 전환하므로 중간 배포 호환 경로는 두지 않는다.

## 최우선 지원 Provider와 Node의 기존 로그인 재사용

- **우선순위** — `codex`와 `agy`(Antigravity CLI)를 최우선으로 지원하고 `claude`는 공식 문서·모의 테스트 기준으로 계속 지원한다. 2단계에서 정의한 `provider` 값에 실제 `agy` 실행과 가용 상태 보고를 연결한다.
- **로컬 계정 단독 관리** — Node당 Provider별 활성 로그인 하나를 사용한다. 계정 식별자, 인증 정보, 계정별 한도 상태는 호출하는 Node에만 둔다. Master에는 배정에 필요한 가용 상태·사유·재확인 시각만 보고한다.
- **기본 환경 공유** — `codex`·`agy`·`claude` 모두 Node 실행 사용자의 기존 로그인과 기본 CLI 홈을 사용한다. 사용자가 지정한 CLI 홈을 존중하고 로그인 확인·모델 탐색·한도 조회·실제 호출에 같은 인증 환경을 쓴다. 로그인과 갱신은 CLI가 맡는다. Manager 전용 홈, 추가 로그인, 인증 파일 복사·링크, 토큰 직접 갱신은 사용하지 않는다. Master와 Node 간 통신 인증은 유지한다.
- **Provider별 사용자 설정 제외와 한계** — 기존 로그인과 기본 CLI 홈을 유지하면서 개인 설정 영향을 최소화하고 프로젝트 지침(`AGENTS.md`·`CLAUDE.md`·`GEMINI.md`)과 프로젝트 스킬은 역할별 도구 범위에서 유지한다. 모델·effort·권한·샌드박스 등 핵심 실행 조건은 세 Provider 모두 호출 시 CLI 플래그(및 `agy`는 고정 `--settings`)로 명시한다. 개인 설정을 다시 읽는 방식으로 자동 재시도하지 않으며, 역할에 필요한 권한 제약을 보장할 수 없으면 기존 배정 보류 규칙을 따른다.
  - **Codex**: 최초 실행·재개·재점검·리뷰 등 모든 `codex exec` 호출에 [`--ignore-user-config`](https://learn.chatgpt.com/docs/cli/reference)와 핵심 실행 플래그(모델·effort·권한·샌드박스)를 전달한다. `CODEX_HOME`은 유지하고 사용자 `config.toml`을 읽지 않는다. 인증 저장소나 모델 접근이 탐색 결과와 다르면 설정 문제로 표시한다. 한계: 별도 경로의 전역 `AGENTS.md`·`~/.agents/skills/`는 이 옵션만으로 차단되지 않으며, 버전에 따라 프로젝트 `.codex/` 설정(프로젝트 훅·MCP)이 함께 생략될 수 있다.
  - **Claude Code** — 최초 호출과 `--resume` 모두 [`--setting-sources project`](https://code.claude.com/docs/en/cli-reference)와 핵심 실행 플래그를 적용한다. 사용자·로컬 설정을 제외하고 프로젝트 설정과 `CLAUDE.md`를 유지한다. 프로젝트 스킬은 사용 가능한 도구에 따라 노출되며 프로젝트 MCP는 CLI의 승인·정책을 따른다.
  - **Antigravity (`agy`)**: 모든 비대화형 호출(`agy -p` 및 `--conversation` 재개)에 `--no-server`, [`--disable-slash-commands`](https://antigravity.google/docs/cli/reference.md), 고정 `--settings` JSON(`agentMode`, `toolPermission`, `enableTerminalSandbox`, `permissions`, `disableSlashCommands`, `sharedServer` 등 동작 핵심 키를 명시적으로 고정)과 `--model <모델 계열>`·`--effort <단계>`(고정 모델은 생략)·`--sandbox` 등 핵심 실행 플래그를 함께 전달한다(Reviewer는 `--mode plan`을 쓰지 않고 `permissions`로 쓰기·실행 도구를 차단한다). `--settings`는 `settings.json` 전체 무시가 아니라 지정 키의 세션 덮어쓰기이며, 한계: `~/.gemini/config/`의 전역 규칙·스킬·플러그인·훅·MCP와 `~/.gemini/antigravity-cli/mcp_config.json`은 이 조합만으로 차단되지 않는다.
- **프로젝트 Hook과 MCP** — Worker와 Reviewer 모두 위 호출 조건에서 Provider 기본 동작을 따른다. Manager는 별도 허용 목록, `--strict-mcp-config`, `disableAllHooks` 또는 MCP 일괄 차단 규칙을 추가하지 않는다. CLI가 기본으로 제외하는 확장을 다시 켜지 않는다.
- **공유 범위** — Manager는 개인 설정 파일을 수정하지 않는다. 역할·모델·effort·권한 등 실행 조건은 호출별로 전달한다. 조직 정책과 프로젝트 지침을 준수한다. CLI의 대화 저장소와 사용 한도는 공유되며 자동 작업이 개인 대화 목록에 나타날 수 있다.
- **실행 범위** — 같은 컴퓨터에서도 서비스 실행 사용자가 다르면 기존 로그인을 이용할 수 없을 수 있다. 다른 사용자의 인증 정보를 가져오지 않고 해당 Node에서 필요한 조치를 안내한다. 호출에는 필요한 환경 변수만 전달하며 Manager 관리 토큰, 다른 Provider의 인증 환경 변수는 제외한다. 계정 식별자와 인증 원문은 Master·로그·알림에 남기지 않는다.
- **도구 자동 점검**: Git·Python은 실행 전제이므로 프로젝트·Node의 `tools`에 나열하지 않는다. Node 시작 시 OS와 해당 역할의 필수 실행 파일만 확인하고, 실제 배정 뒤 프로젝트 Verify 명령과 모델 접근 가능 여부를 확인해 환경 문제와 일반 테스트 실패를 구분해 기록한다. Heartbeat를 위해 유료 AI 호출을 만들지 않는다.

<details>
<summary>검토 후 채택하지 않은 대안 — 인증만 공유하고 CLI 홈 분리</summary>

아래는 이전 조사 기록이다. 파일 링크 권한, CLI 버전별 인증 방식과 갱신 차이 때문에 실행 요건에서 제외했다. 실제 AI 대화 생성·재개와 OAuth 만료 후 동시 갱신은 시험하지 않았다.

#### Codex 파일 인증

- 전용 [`CODEX_HOME`](https://learn.chatgpt.com/docs/config-file/config-advanced)에서 `cli_auth_credentials_store = "file"`을 사용하고 `auth.json` 하나만 원래 파일로 심볼릭 링크한다. [개인 스킬](https://learn.chatgpt.com/docs/build-skills) 탐색용 사용자 홈도 분리하고 [SQLite·로그 경로](https://learn.chatgpt.com/docs/config-file/config-reference)가 개인 경로를 가리키지 않게 한다.
- Windows에 설치된 0.174.0의 [저장 구현](https://github.com/openai/codex/blob/rust-v0.174.0/codex-rs/login/src/auth/storage.rs#L275-L317)은 링크 대상을 찾아 원본을 교체하고 [저장 잠금](https://github.com/openai/codex/blob/rust-v0.174.0/codex-rs/login/src/auth/storage_commit.rs#L29-L43)도 대상 경로를 기준으로 잡는다. 네트워크 갱신 요청 전체를 직렬화하지는 않는다. 직접 keyring 방식은 홈 경로로 키를 계산하므로 이 방법을 적용하지 않는다.
- WSL 0.178.0에서 임시 원본 홈에 잘못된 설정과 가짜 API 키를 두었다. 전용 홈에서 링크 전에는 미로그인, 연결 후에는 로그인 상태였다. CLI로 테스트 키를 다시 저장해도 링크와 원본 설정이 유지됐고 원본 키 파일만 갱신됐다. Windows에서는 테스트 링크 생성이 [권한 오류 1314](https://docs.python.org/3/library/os.html#os.symlink)로 실패했다. 기존 `reuse_auth`의 복사 대체 방식과 하드 링크는 사용하지 않는다.

#### Antigravity 통합 로그인

- Windows `agy` 1.6.7에서 같은 OS 사용자로 `USERPROFILE`과 `HOME`을 전용 폴더로 지정한다. [OS 자격 증명 저장소](https://antigravity.google/docs/install/?tab=cli)는 유지하고 대화 실행은 `--no-server`로 개인 서버와 분리한다. [이전 버전 사례](https://github.com/google-antigravity/antigravity-cli/issues/1261)와 달리 이 환경에서는 홈 변경만으로는 로그인되지 않았다.
- 원래 홈에 [통합 로그인 표시 파일](https://github.com/stablyai/orca/issues/66131) `.gemini/antigravity-unified-session`이 0바이트로 존재하는 조건에서 전용 홈의 같은 위치에 빈 파일을 생성했다. 인증 정보 복사 없이 `agy login --status`의 계정이 일치했고 `models`와 `usage --json`도 성공했다. 임시 홈에만 넣은 테스트 에이전트와 모의 대화가 각각 `agents`와 `conversations list`에 나타났다. 대화 인덱스 DB와 로그도 전용 홈에 생성됐다.
- 빈 표시 파일은 문서화된 CLI 계약이 아니다. 다른 버전·OS나 파일 기반 로그인에서 같은 효과를 가정하지 않는다. `--settings`만으로는 저장 경로를 분리할 수 없다.

#### Claude Code

- [공식 인증 문서](https://code.claude.com/docs/en/authentication)에 따르면 `CLAUDE_CONFIG_DIR`을 바꾸면 설정·세션과 함께 Windows·Linux의 `.credentials.json` 경로와 macOS Keychain 항목도 바뀐다. 기존 구독 로그인을 자동 재사용하면서 기록까지 분리하는 공식 경로는 확인하지 못했다. [갱신 시 링크가 교체된 사례](https://github.com/anthropics/claude-code/issues/76561)가 있어 인증 파일 링크도 채택하지 않는다.
- [`--setting-sources`와 `--no-session-persistence`](https://code.claude.com/docs/en/cli-reference)는 각각 설정 출처와 대화 원문 저장을 제어한다. 후자는 일부 파일을 남기며 Worker 재개도 불가능하다. Node가 이미 [`ANTHROPIC_API_KEY` 등 환경 변수 인증](https://code.claude.com/docs/en/env-vars)을 사용한다면 같은 인증과 전용 `CLAUDE_CONFIG_DIR`을 조합할 수 있다. 별도 토큰 발급이나 과금 방식 전환은 자동으로 하지 않는다. Claude는 문서 조사 결과이며 실환경에서 실행하지 않았다.

</details>

<details>
<summary>검토 후 채택하지 않은 대안 — 프로젝트 확장까지 차단하거나 비문서 경로로 분리</summary>

아래 옵션은 프로젝트 지침·스킬 유지 원칙, 조직 정책 호환성 또는 기본 홈 공유 원칙과 어긋나 기본 호출 기준에서 제외했다.

#### Claude Code `--safe-mode`·`--strict-mcp-config`

- [`--safe-mode`](https://code.claude.com/docs/en/cli-reference)는 [공식 변경 이력](https://code.claude.com/docs/en/changelog)대로 인증·기본 도구·권한은 유지하지만, 개인 확장뿐 아니라 프로젝트 `CLAUDE.md`·스킬·Hook·MCP·플러그인까지 일괄 비활성화한다.
  - Windows에서 [공식 배포본](https://code.claude.com/docs/en/setup) 2.1.358의 체크섬과 게시자 서명을 확인하고 임시 설정과 로컬 모의 API로 `claude -p`를 실행했을 때, 일반 호출에서는 개인·프로젝트 스킬과 `CLAUDE.md`, 양쪽 `SessionStart`·`UserPromptSubmit` Hook 출력이 요청에 포함되고 테스트 MCP 프로세스가 시작됐으며, `--safe-mode` 최초 호출과 같은 ID 재개에서는 모두 관측되지 않았다. 실제 구독 인증·모델 응답 및 조직 정책 환경은 시험하지 않았다.
- `--strict-mcp-config`는 `--mcp-config`로 명시하지 않은 프로젝트 `.mcp.json`까지 모두 제외하며, 조직이 강제한 `managed-mcp.json`이 있는 환경에서는 정책 충돌로 시작 직후 종료될 수 있어 기본값에서 제외했다.
- 같은 모의 환경에서 `--setting-sources project`는 최초 호출과 재개 모두 프로젝트 스킬·지침·Hook과 승인된 프로젝트 MCP를 유지했다. `--strict-mcp-config`를 더하면 명시적으로 지정하지 않은 프로젝트 MCP가 빠졌다. `--tools Read,Glob,Grep`만 추가한 경우 프로젝트 지침·Hook·MCP는 남았고 테스트 스킬은 요청에 포함되지 않았다.

#### Antigravity `--gemini_dir`·전용 Agent·ACP 분리

- Windows `agy` 1.6.7의 `--no-server` 비대화형 실행에서 [전용 Agent](https://antigravity.google/docs/build-plugins/)의 `inheritCustomizations: false`·`inheritMcp: false`와 [`--disable-slash-commands`](https://antigravity.google/docs/cli/reference.md)를 함께 사용해도 사용자 [MCP](https://antigravity.google/docs/mcp/)의 테스트 프로세스가 시작됐다(인증 실패로 종료된 대조군에서도 동일). 서버를 모델에 노출하는 범위와 서버 시작 여부는 별개다.
- 같은 OS 로그인으로 임시 홈에서 프롬프트 없이 초기화한 결과 `--gemini_dir <경로>`를 주면 지정 경로의 테스트 MCP만 시작되고 빈 경로에서는 시작 흔적이 없었으며, 대화 DB·로그도 해당 경로 아래에 생성됐다. 다만 이 옵션은 기본 홈 공유 결정의 예외가 필요하고 해당 버전의 일반 CLI 도움말에 없는 비문서 옵션이므로 채택하지 않았다.
- `--include-default-customizations=false`는 일반 `-p`에서 인식되지 않았다. ACP의 `session/new`에서는 기본값·해당 옵션 모두 개인·프로젝트 테스트 스킬이 나타나고 개인 MCP가 시작됐으며, `--gemini-dir`과 전용 Agent를 함께 적용했을 때만 두 스킬과 개인 MCP 시작 흔적이 사라졌다.
- 위 시험은 실제 모델 프롬프트 없이 수행했으며, [SessionStart Hook](https://antigravity.google/docs/hooks/)과 프로젝트 MCP는 기본 대조군에서도 실행 흔적을 확인하지 못해 차단 여부와 재개 시점은 미확인이다.

</details>

## Provider·모델·effort 선택 규칙

프로젝트별 기본 Provider를 두고 Worker와 Reviewer를 각각 지정할 수 있다.

- Worker는 **Task 지정 → 프로젝트 Worker 지정 → 프로젝트 기본값** 순으로 선택한다. 최초 후보 재점검도 해당 Worker의 Provider와 모델을 유지한다.
- Reviewer는 프로젝트별로 **Provider·모델·effort 한 조합**을 사용한다. 별도 지정이 없으면 프로젝트 기본 Provider와 그 Reviewer 기본값을 따른다. Task 리뷰·재검토·Requirement 최종 검토에 동일하게 적용하며 검토 종류·Task·난도·위험에 따른 예외를 두지 않는다.
- 한 Task의 구현과 리뷰에 서로 다른 Provider가 필요하면 양쪽을 지원하는 Node에 배정한다.
- Master는 배정 시 해당 호출의 Provider·모델·effort·Fast 설정과 실행 제한을 확정해 전달하며, 이미 배정한 호출은 설정 변경의 영향을 받지 않는다.
- Task 문서에는 난도(`complexity`)와 위험(`risk`)만 적고 모델명은 실행 설정(`config.ini` 정적 기본값 및 SQLite 예외)에서 관리한다.

| 역할 | 선택 기준 |
|---|---|
| Worker | `complexity` `low`·`medium`·`high`를 각각 1·3·5단계에 매핑하고 `risk=critical`이면 한 단계 올린다. Provider별 `level1`~`level6` 설정에서 모델과 effort를 선택한다. |
| 최초 후보 재점검 | 같은 Node·세션·모델에서 지원하는 effort를 한 단계 높인다. 상한이면 유지한다. |
| Task 리뷰·Requirement 최종 검토 | 공통 Reviewer 설정을 사용하며 Worker 세션과 독립된 검토 세션을 사용한다. |
| Verify·보관 | AI 호출 한도에서 제외한다. |

지원하지 않는 모델·effort 조합이나 인증 오류를 발견하면 해당 환경의 배정을 보류하고 원인을 표시한다. 더 비싼 모델이나 다른 Provider·로그인으로 임의 전환하지 않는다. 신규 작업은 허용된 다른 적합한 Node에 배정할 수 있으며, 진행 중인 Task는 담당 Node와 기존 인계 조건을 유지한다.

## 사전 사용량 조회와 한도 제어

### Provider별 사전 조회 인터페이스

Node는 Worker·재점검·교정·Task 리뷰·최종 검토 등 각 AI 단계 호출 직전에 로컬 계정의 잔여 사용량을 유료 호출 없이 조회한다.

| Provider | 우선순위 | 사전 사용량 조회 수단 | 비고 |
|---|---|---|---|
| `codex` | 최우선 | `codex app-server`의 `account/rateLimits/read` 호출 | ChatGPT 구독 로그인의 5시간·주간 한도 등 반환. API 키 로그인 등 창 정보가 없으면 미확인 처리 |
| `agy` | 최우선 | `agy usage --json` 호출 | 모델 그룹별 5시간·주간 한도와 플랜별 잔여 수량을 구분한다. Gemini API 키 로그인에서는 이 명령을 지원하지 않는다. |
| `claude` | 지원 | 지원이 확인된 환경에서만 stream-json의 `get_usage` 시도 | 공개 연동 사례가 있으나 공식 CLI·SDK 문서에서 안정적인 사전 조회 계약은 확인되지 않았다. 미지원·빈 응답은 미확인으로 처리한다. |

### 잔여량 임계점 판단

Master는 Provider별로 **남겨 둘 잔여량 비율**(기본: 5시간 한도·주간 한도 잔여 비율, Provider가 추가 쿼터 버킷을 노출하면 해당 버킷 기준으로 확장 가능)을 선택해 배정과 함께 전달한다.

- 예: 5시간 10%, 주간 20%로 설정하면 5시간 잔여량이 10% 이하이거나 주간 잔여량이 20% 이하일 때 새 AI 호출을 보류한다.
- 한쪽만 설정하면 해당 구간만 비교하고, 모두 생략하면 Provider가 허용하는 한도까지 사용한다.
- 보류 시 호출을 시작하지 않고 예약한 실행 슬롯을 반환한다. Master에는 해당 Node·Provider에서 배정에 필요한 모델별 가용 상태, 대기 사유, 다음 확인 시각만 보고한다. 계정 식별자와 실제 잔여율은 Node에 둔다. 단독 실행도 같은 절차를 따른다.
- 여러 Node가 같은 계정을 공유해도 각자 확인한다. 임계점은 신규 호출 시작을 제어하며 진행 중 호출을 중단하거나 여러 Node 합산 사용량을 엄격히 보장하지 않는다.

### 관측 결과별 처리와 미지원·조회 실패 폴백

사전 조회가 불가능한 로그인 방식(API 키 등)이나 CLI 버전·일시 장애에서 영구 대기(데드락)가 발생하지 않도록 **사전 조회 기반 대기**와 **호출 오류 기반 쿨다운 폴백**을 명확히 구분한다.

| 관측 결과 | 처리 |
|---|---|
| 동시 실행 슬롯 소진 | 정상 대기. 호출 종료 시 슬롯 반환 |
| 일시적인 요청 제한(Rate limit) | 응답의 신뢰할 수 있는 재시도 시각(`retry-after`)을 우선하고, 없으면 짧은 간격부터 지수 백오프 |
| 사전 조회로 확인된 잔여량 임계점 도달·사용량 소진 | Node는 확인된 제한 범위의 신규 호출을 보류하고 Master에 즉시 보고. 예상 초기화 시각과 무관하게 **대기 중 10분마다 1회** 사전 조회 재확인. 제한이 일찍 풀리면 즉시 해제 보고(한 구간이 초기화돼도 다른 구간 제한이 남으면 대기). 진입·해제는 무음 알림 |
| 사전 조회 불가·일부 구간 누락(API 키, 미지원 버전, 일시 조회 오류) | 조회하지 못한 구간은 `미확인`으로 표시하고 그 사유만으로 호출을 사전 차단하지 않음(확인된 다른 구간 임계점은 준수). 다음 호출에서 다시 조회 시도 |
| 사전 조회 미지원/미확인 상태에서 실제 호출이 `USAGE_LIMIT` 반환 | **영구 대기 방지 폴백**: 응답에 신뢰할 수 있는 리셋 시각이 있으면 그 시각까지, 없으면 고정 쿨다운(기본 15분) 동안 해당 Node·Provider를 대기시킨 뒤 다음 배정에서 실제 호출로 복구 여부를 확인 |
| 인증·권한·결제·설정 문제 | 확인한 영향 범위의 호출을 보류하고 사용자 조치가 필요하면 일반 알림 발송 |
| 제한 여부가 불확실한 실패 | 진단을 보존하고 호출 오류로 처리. 일반 출력에 등장한 단어만으로 다른 호출을 정지하지 않음 |

- 재확인은 대기 Task 수와 무관하게 Node의 Provider별로 한 번만 수행하며, 실행 슬롯을 점유하거나 확인용 유료 AI 호출을 만들지 않는다.
- **조회 실패로 기존 제한을 임의 해제하지 않는 규칙은 사전 조회로 확인해 진입한 활성 제한 구간에만 적용**한다. 연속 조회 실패가 일정 횟수 이상 지속되면 `status`에 조회 실패 원인을 노출하고, 리셋 시각이 지났거나 쿨다운이 만료된 호출 오류 제한은 정상 복구한다.
- Master 연결이 끊기면 재연결 시 최신 한도 상태를 먼저 보고한다. 단독 실행은 다음 확인 시각을 DB에 저장하고 실행할 단계가 없으면 종료하며, 다음 실행에서 확인 시각이 지났으면 바로 점검한다.
- 한도 대기 중에도 다른 Node·Provider 작업, Verify, PR 관측·보관은 계속 진행한다.
- 사용량은 실제 `invocation_id`별로 한 번만 집계하고 `usage`에서 프로젝트·대상·역할·Node·Provider·모델별로 조회한다. 확인 불가 값과 `0`을 구분하며 토큰 합계로 구독 잔여량을 추정하지 않는다.

## 검증 시나리오

1. `codex`(`account/rateLimits/read`), `agy`(`agy usage --json`), `claude`(`get_usage`) 각각의 정상 응답에서 잔여량이 임계점 이하일 때 호출 전 보류·슬롯 반환·10분 재확인·조기 해제 보고가 동작하는지 확인.
2. 사전 조회를 지원하지 않는 환경(API 키 로그인 또는 조회 실패)에서 실제 호출이 `USAGE_LIMIT`를 반환했을 때 영구 정지하지 않고 `retry-after` 또는 15분 쿨다운 후 자동 복구하는지 확인.
3. `codex` 한도 대기 중에 같은 Node의 `agy` 작업, Verify, PR 관측·보관이 지연 없이 계속 진행되는지 확인.
4. 같은 기본 홈에서 개인 대화와 두 Task를 번갈아 실행한다. Node 재시작 후 Worker가 자신의 세션만 재개하는지, 차단 시 보존하고 완료·취소·철회 시 지원되는 대화만 보관하는지 확인한다. 다른 대화와 개인 설정에 영향이 없고 보관 미지원·실패가 삭제로 이어지지 않는지 확인한다.
5. Worker의 Task별 Provider와 난도·위험을 바꿔도 모든 리뷰가 프로젝트의 단일 Reviewer 조합으로 새 세션에서 시작하는지 확인한다.
6. 최초 호출과 재개에서 각 Provider의 고정 옵션, 기존 로그인과 역할별 프로젝트 지침·스킬 노출을 확인한다. 프로젝트 Hook과 MCP가 동일한 CLI 옵션의 기본 동작을 따르는지 비교한다.
7. Reviewer에 역할별 권한 옵션이 전달되고 Git 명령 없이 파일별 diff·변경 전 원문·검증 근거를 읽을 수 있는지 확인한다. 검토 중 별도 변경이 생기면 로컬 변경을 보존하고 기존 판정을 적용하지 않는지 확인한다.
8. [자동 교정](phase-2-execution-engine-and-workflow.md#자동-교정과-중단-기준) 중 Provider 오류·한도 대기·Node 재연결·보고 재전송으로 교정 횟수가 늘거나 초기화되지 않는지 확인한다. 실제 재호출의 사용량은 호출별로 기록한다. 다섯 번째 교정 뒤 통과한 후보는 게시하고 추가 교정이 필요한 후보는 차단하는 기본값 경계를 확인한다.
9. [2단계 초기화](phase-2-execution-engine-and-workflow.md#verify-설정이-없는-프로젝트의-초기화)에서 사용한 세 가지 예제(명확한 명령, 추가 판단 필요, 기존 설정 존재)를 다시 실행한다. 판단 필요 사례만 `verify_init` 호출로 이어진다. 한도에 걸리면 슬롯을 반환하고 같은 요청으로 재개한다. AI 분석 뒤에도 범위 밖 편집·검증 실패·판단 불가는 게시하지 않는다.

## 공통 실행과 세션 관리

### 실행 인터페이스와 권한

기존 `Executor`와 `Request`·`Response`를 확장한다. 공통 실행기는 실행 권한·슬롯·시한, 세션 선택, 사용량 기록과 역할별 판정을 담당한다. Provider별 실행기는 지원 기능 확인, 한도 조회, CLI 인자 구성, 이벤트와 오류 해석을 담당한다. CLI 호출마다 프로세스를 시작하고 종료한다. Node에서 별도 수신 포트를 열지 않는다.

| Provider | 비대화형 실행과 재개 | 성공·사용량 근거 |
|---|---|---|
| Codex | `codex exec --ignore-user-config --json`(+ 모델·effort·권한·샌드박스 명시), 재개 시 동일한 옵션에 `resume <thread_id>` 추가. 필요 시 `--output-schema` | 마지막 응답과 `turn.completed`를 함께 확인한다. `thread.started`에서 ID, 완료 이벤트에서 사용량을 읽는다. |
| Antigravity | `agy --no-server --settings <고정 JSON> --disable-slash-commands --model <모델 계열> --effort <단계> -p … --output-format stream-json`(+ 샌드박스 명시; 고정 모델은 `--effort` 생략), 재개 시 `--conversation <conversation_id>`. 필요 시 `--json-schema` | 최종 `result`의 상태·응답과 대화 ID를 읽는다. `--conversation` 재개 시 `result.usage`는 대화 전체 누적값이므로, 직전 누적값과의 차분(또는 이번 호출의 완료된 `step_update` 합계)으로 이번 호출 사용량만 기록해 중복 합산을 막는다. |
| Claude Code | `claude --setting-sources project -p --output-format stream-json --verbose`(+ 모델·권한 명시), 재개 시 `--resume <session_id>` | 최종 `result`의 오류 여부, 결과, 세션 ID와 사용량을 확인한다. 재개 시 누적 비용과 이번 호출의 사용량을 구분한다. |

세 CLI 모두 종료 코드, 최종 이벤트, 역할별 응답 형식과 실제 근거를 확인한다. 모델이 반환하는 `PASS`·`FAIL`·`USER_DECISION`은 실행 자체의 성공·실패와 분리한다. 도구 사용이 거부돼 필수 작업을 못 한 경우 정상 종료했어도 완료로 처리하지 않는다. 중간 출력이나 인용된 오류 문자열만으로 판정하지 않는다.

Worker는 지정된 작업 공간에서 구현과 관련 테스트를 수행한다. Reviewer는 [2단계의 권한과 검토 자료 기준](phase-2-execution-engine-and-workflow.md#역할별-권한-경계)에 따라 프로젝트 코드와 Git 작업 공간을 변경하지 않는다. Manager는 검토 자료를 읽을 수 있게 제공하고 프로젝트 Hook과 MCP의 외부 동작까지 차단한다고 보장하지 않는다.

| Provider | Reviewer 호출에 추가하는 제한 |
|---|---|
| Codex | `--sandbox read-only`를 적용한다. |
| Claude Code | `--setting-sources project`를 유지하고 [`--tools Read,Glob,Grep`](https://code.claude.com/docs/en/cli-reference)으로 기본 도구를 제한한다. 이 옵션은 Hook과 MCP에 적용되지 않는다. |
| Antigravity | `--settings`의 `permissions.deny`에 `write_file(*)`, `command(*)`, `unsandboxed(*)`를 지정한다. [CLI 권한 규칙](https://antigravity.google/docs/permissions/)의 동작 이름과 대상을 함께 쓰고 `--mode plan`에 의존하지 않는다. |

세 Provider가 지원하는 옵션은 공식 명세대로 동작한다고 전제한다. Manager는 역할별 옵션의 구성과 전달, CLI가 실제 반환한 오류 처리를 검증한다. 옵션의 효과를 재확인하기 위한 별도 모델 호출이나 쓰기 시험은 하지 않는다.

### 세션의 생성·재개·유실

- Task별 Worktree에서 Worker 대화 하나를 시작하고 재점검·교정에 재사용한다. 최초 호출에는 재개 옵션을 전달하지 않는다. Node는 CLI가 반환한 세션 ID를 해당 작업에 연결한다. 이름을 지원하면 `LM · 프로젝트 · T-ID` 형식으로 표시하되 이름·최근 순서·`--last`·`--continue`로 대화를 선택하지 않는다. 임시 디렉터리와 결과 파일은 호출별로 분리한다.
- 동일 프로젝트·T-ID·역할·Provider·모델·작업 공간·지침과 유효한 실행 이력이 확인된 Worker만 명시적 ID로 재개한다. Antigravity도 `--model <모델 계열>`을 고정한 채 `--effort`만 변경해 세션을 이어 간다. 변경된 문서와 검증 결과를 전달하며 같은 코드에서 재시작해도 근거가 유효하면 이어 간다.
- 최초 후보 재점검은 후보를 만든 호출 ID에 연결한다. 별도 재점검 모델·effort 설정을 받지 않고 최초 호출과 같은 모델을 유지한 채 지원하는 다음 effort(최대 한 단계, 상한 `xhigh`)로 자동 상승시킨다. 세션이 유실됐거나 다른 ID가 반환되면 재점검 성공으로 기록하지 않는다. 변경을 보존하고 새 Worker가 기존 후보를 다시 확인한 뒤 그 세션에서 재점검한다. 같은 문제가 반복되면 해당 작업을 보류한다.
- 일반 교정 중 세션 유실, 명시적 인계, 모델·Provider·권한 변경 시 새 세션에 문서·Git 차이·검증 근거를 전달한다. 이전 대화 원문을 다른 Node나 Provider로 복사하지 않는다. Task 리뷰와 Requirement 최종 검토는 각 판정마다 새 세션에서 시행한다. `verify init`의 AI 분석도 별도 세션이다.
- Reviewer는 지원 시 Codex `--ephemeral`, Claude Code `--no-session-persistence`로 대화 원문 저장을 줄인다. 모든 로그나 임시 파일까지 사라진다고 가정하지 않는다.
- 차단·한도 대기·일시 정지 중에는 세션과 연결 정보를 유지한다. 완료·취소·철회가 확정되고 호출이 끝나면 Manager가 생성한 것으로 확인되는 대화만 명시적 ID로 자동 보관한다. 보관 명령이 없거나 실패하면 대화를 유지한다. 보관 결과는 Task 완료 판정에 영향을 주지 않는다. Manager는 CLI 대화를 자동 삭제하지 않으며 공유 홈 파일·DB를 직접 정리하지 않는다. Manager가 생성한 호출별 임시 검토 자료와 상세 로그는 기존 정리 정책을 따른다.

| Provider | 공유 환경의 세션 목록 |
|---|---|
| Codex | [기본 재개 목록](https://learn.chatgpt.com/docs/cli/reference)은 비대화형 호출을 제외한다. [App Server](https://learn.chatgpt.com/docs/app-server)의 `thread/name/set`과 `thread/archive`는 해당 세션에 지원될 때 사용한다. 보관 시 하위 세션도 영향을 받을 수 있다. |
| Antigravity | [일반 재개 목록](https://antigravity.google/docs/cli/conversations/)은 작업 경로를 기준으로 한다. [Agent View](https://antigravity.google/docs/cli/agent-view/)에는 비대화형 세션도 표시된다. 수동 보관은 가능하나 `conversations clean`은 삭제이므로 자동 보관에 사용하지 않는다. |
| Claude Code | [기본 재개 목록](https://code.claude.com/docs/en/how-claude-code-works)은 현재 Worktree 기준이다. [`--name`](https://code.claude.com/docs/en/cli-reference)으로 표시 이름을 지정하고 재개에는 ID를 사용한다. |

### 모델과 effort 매핑

Worker는 여섯 단계를 사용한다. 아래는 신규 설정 기본값이며 각 Provider의 명시 설정이 우선한다.

| 단계 | 1 | 2 | 3 | 4 | 5 | 6 |
|---|---|---|---|---|---|---|
| Codex Worker (Sol) | low | medium | medium | high | xhigh | max |
| Codex 최초 후보 재점검 (Sol) | medium | high | high | xhigh | xhigh | max |
| Antigravity·Claude 모델 별칭 | balanced | balanced | balanced | strong | strong | strong |
| Antigravity·Claude effort | low | medium | high | medium | high | xhigh |

Reviewer는 Codex에서 `strong,medium`(Astra medium), Antigravity·Claude에서 각각 `strong,high`를 기본값으로 사용한다. 모델 이름에 effort가 포함된 경우 상충하는 별도 값을 보내지 않는다. 고정 effort 모델은 명시적으로 고정값을 선택할 수 있게 한다.

재점검은 같은 모델이 지원하는 다음 단계까지만 올린다. 지원 단계가 하나면 유지한다. 지원하지 않는 명시 설정은 오류로 표시한다. Fast는 별도 기능으로 두고 기본은 끈다. 지원 여부가 불명확하면 임의로 대체하거나 적용됐다고 표시하지 않는다. `project show`는 적용될 설정과 Node별 확인 상태를 구분한다.

### 사용량과 장애 처리 보완

- **사용 한도 범위** — Codex의 `rateLimitsByLimitId`와 `windowDurationMins`, Antigravity의 모델 그룹과 구간을 확인한다. 필드 순서로 5시간·주간을 추정하지 않는다. 특정 그룹만 제한된 근거가 있으면 그 그룹의 호출만 보류한다. 계정 전체 제한은 해당 Node의 Provider 전체에 적용한다. Master에는 배정에 필요한 모델별 가용 상태·사유·재확인 시각만 전달한다. 그룹을 구별해도 자동 모델 변경은 하지 않는다.
- **미확인과 소진** — 분모가 없는 잔여 수량·크레딧을 비율로 추정하지 않는다. 조회 중 오류가 나거나 값이 비어 있으면 미확인이다. 사전 조회로 확인한 제한은 10분 재확인, 사전 조회 불가 상태에서 실제 사용량 소진 오류가 발생한 경우에는 앞서 정한 명시 시각 또는 15분 정책을 적용한다. 여러 Task가 기다리더라도 복구 시 실제 작업 한 건으로 먼저 확인한다.
- **장애 분류** — 구조화된 오류 코드와 재시도 정보를 우선한다. 일시적 요청 제한과 구독량 소진을 구분한다. 세션 유실은 세션만 복구하고 인증·결제·권한·모델 오류는 영향 범위를 보류한다. 결과 파싱 실패나 일시 장애는 프로세스 종료와 작업 변경을 확인한 후 한 번만 자동 재시도한다. 종료가 불명확하면 재호출하지 않는다. 반복 실패는 근거와 사용자 조치를 표시한다.
- **집계** — 네트워크 보고 재전송은 원래 `invocation_id`를 유지하고 실제 CLI를 다시 호출하면 새 ID를 발급한다. 중간 이벤트와 최종 집계, 입력에 포함된 캐시 사용량, 출력에 포함된 추론 토큰을 이중 합산하지 않는다. 실패·취소된 호출도 확인된 사용량은 기록한다.

검증에는 정상·중단·잘린 이벤트, 세션 ID 불일치, 도구 거부 후 정상 종료, 미지원 effort, 일부 한도 누락, 재개 후 누적 사용량, 중복 보고를 포함한다. Claude는 공식 문서·mock 기준을 유지하고 실제 CLI와 계정에서 확인한 결과를 구분한다.

## 초기 설정과 실행 비용 관리

### Provider별 초기 모델과 effort

아래는 신규 설정의 출발점이다. 기존에 지정한 모델과 프로젝트 예외를 유지한다. 모델 목록에 새 버전이 나타나도 별칭을 자동으로 바꾸지 않는다.

| Provider | `balanced` | `strong` | 선택 근거 |
|---|---|---|---|
| Codex | `gpt-6.2-sol` | `gpt-6.3-astra` | Requirement·Spec·Task에서 주요 결정을 마친 뒤 여섯 단계 모두 Sol로 구현하고 독립 검토는 Astra에 맡긴다. |
| Antigravity | `gemini-helium` | `gemini-4-neon` | 반복 구현은 Helium, 복잡한 판단과 검토는 Neon으로 시작한다. 두 값은 모델 계열이며 호출 시 `--model <계열> --effort <단계>`로 전달한다. |
| Claude Code | `claude-sonnet-5-6` | `claude-opus-5-6` | 공식 문서 기준 예시다. 독립 Claude Code 로그인에서 사용할 수 있는지 따로 확인한다. |

여섯 단계는 앞의 공통 표를 기본으로 하고 Provider별로 조정할 수 있다. Antigravity의 3단계는 `--model gemini-helium --effort high`, 재점검은 같은 모델에 `--effort xhigh`로 호출한다. Orchestrator는 내부 모델 선택과 역할 분리를 별도로 수행하므로 기본값에서 제외한다. `verify init`에 AI가 필요한 경우 `balanced,medium`을 사용한다.

자동 재점검의 effort 상승 상한은 `xhigh`다. 더 높은 단계는 명시적으로 선택할 수 있고 이미 높은 값을 지정한 경우 낮추지 않는다. 해당 모델이 더 낮은 단계까지만 지원하면 실제 상한에서 멈춘다. 명시한 모델이나 effort가 적용되지 않으면 요청값과 관측값을 구분하고 설정 문제로 알린다.

### AI 호출 시간 제한

| 호출 | 기본 상한 |
|---|---|
| Worker 최초 구현·이어서 구현·교정 | 60분 |
| 최초 후보 재점검 | 30분 |
| Task 리뷰·Requirement 최종 검토 | 30분 |
| `verify init`의 AI 분석 | 15분 |

Provider 공통으로 역할·단계별 초 단위 기본값을 `config.ini`에 두고 프로젝트 예외는 `project set`으로 관리한다. 단일 호출의 실제 CLI 실행 시간에만 적용한다. 배정·슬롯·한도 대기, 사전 조회와 별도 Verify는 제외한다. 내부 도구 실행은 호출 시간에 포함한다. 한도 조회는 짧은 별도 제한을 적용하고 응답 지연만으로 유료 작업을 소진 처리하지 않는다.

출력이 조용하다는 이유만으로 긴 테스트나 추론을 중단하지 않는다. 마지막 이벤트 시각과 경과 시간을 표시한다. 시한을 넘기면 프로세스와 하위 작업 종료를 확인하고 변경·진단·관측된 사용량을 보존한다. 종료가 불명확하면 슬롯과 담당을 유지한다. 단순 시간 초과로 자동 연장하거나 새 호출을 반복하지 않는다. 종료와 저장 상태를 확인한 뒤 관련 설정 변경이나 `unblock`으로 재개한다.

### 문맥 전달과 토큰 사용량

1. 최초 Worker에는 해당 Task와 소속 Requirement의 목표·AC, 관련 Spec과 선행 결과를 전달한다. Product·Architecture는 목차와 관련 절, Domain은 관련 문서의 Summary와 경로부터 제공한다. 최신 원문을 작업 공간에서 읽을 수 없으면 고정된 원문을 제공한다. 무관한 Requirement의 요약을 매번 일괄 전송하지 않는다.
2. 같은 Worker 세션을 재개할 때는 마지막으로 유효하게 반영한 문서의 경로와 버전을 비교한다. 변경·제외된 기준, 현재 후보, 미해결 지적과 실패 부분만 추가한다. 세션 유실·압축으로 기존 근거를 확인할 수 없으면 현재 Task와 필수 근거를 다시 읽는다. 세션 ID만 보고 모든 내용이 유지됐다고 가정하지 않는다.
3. 새 Reviewer에게 검토 기준, 전체 변경 파일 목록과 검증 요약을 제공한다. 작은 변경은 전체 diff를 전달한다. 큰 변경은 파일별 변경량과 위험한 부분을 먼저 보여 주고 Manager가 준비한 파일별 diff·변경 전 원문·관련 실패 로그를 필요한 만큼 읽게 한다. 잘린 앞부분만으로 승인하지 않는다. 최종 검토는 AC별로 병합 결과와 공통 Verify 근거를 대조한다.
4. 공통 지침과 고정 내용은 같은 순서로 유지하고 시각·실행 ID·변경 근거는 필요한 경우 뒤에 붙인다. 요약 전용 AI 호출은 기본으로 만들지 않는다. 긴 도구 출력은 실패 위치·원인과 원문 조회 경로를 남긴다. 원문 접근이 불가능하면 검증 범위를 명시하고 필요한 판단을 보류한다.
5. 호출 수·입력·캐시 읽기·출력 토큰과 경과 시간, 교정 횟수·첫 Verify 및 리뷰 통과율을 역할과 난도별로 비교한다. 캐시 적중·과금량은 Provider가 실제로 보고한 범위에서만 표시한다. 적은 입력으로 재작업이 늘었다면 완료된 Task 단위로 다시 평가한다.

## 모델 설정과 Node 관리

### 모델 설정과 조회

- 단독 실행 또는 Master의 `config.ini`에 Provider별 모델 별칭·6단계·역할 기본값을 둔다. Node는 배정받은 실제 모델 ID와 effort를 확인한다. 같은 별칭을 Node마다 다르게 해석하지 않는다.
- `project show owner/repo --models`는 Worker 여섯 단계와 Reviewer 한 조합의 최종 모델·effort, 적용 출처, 허용 Node별 지원 상태와 마지막 확인 시각을 표시한다. `status owner/repo T-034`에서는 해당 Task의 다음 호출 설정과 직전 실제 호출을 구분한다.
- 프로젝트·Task 예외는 기존 `project set`과 운영 스킬로 지정·해제한다. Provider를 먼저 결정한 후 Worker는 Task 예외 → 프로젝트 단계별 예외 → 정적 기본값 순으로, Reviewer는 프로젝트 지정 → 정적 기본값 순으로 적용한다. 다른 Provider의 모델 예외를 새 Provider에 적용하지 않는다.
- 설정 변경 시 적용 전후 값과 실행 가능한 Node를 표시한다. 확인된 미지원 조합은 원인을 안내하고, 오프라인 등으로 확인하지 못한 조합은 미확인으로 저장한다. 이미 배정된 호출과 그 최초 후보 재점검은 같은 모델을 유지한다. 이후 모델이 달라지는 호출은 새 세션으로 시작한다.

### Node별 지원 모델 탐색

Node가 실제 실행 환경에서 활성 Provider만 확인한다. 시작·CLI 버전 변경·재인증·명시적 새로고침 때 갱신한다. 모델 변경이 필요하거나 실행 시 모델 오류가 발생하면 관련 Provider를 다시 확인한다. Heartbeat마다 탐색하거나 모델별 시험 프롬프트를 보내지 않는다.

| Provider | 로그인 상태 | 모델과 effort |
|---|---|---|
| Codex | `codex login status` | 로컬 App Server의 `model/list` 전체 페이지에서 선택 가능한 ID와 지원 effort를 읽는다. |
| Antigravity | `agy login --status` | `agy models`의 각 ID에서 마지막 `-<토큰>`이 effort(`none`, `low`, `medium`, `high`, `xhigh`, `max`)이면 앞부분을 모델 계열, 마지막 토큰을 지원 effort로 묶어 파싱한다(예: `gemini-4-carbon-{low,medium,high}` → `xhigh` 미지원 판별). 마지막 토큰이 effort가 아닌 모델(Orchestrator 등)은 effort 변형이 없는 고정 모델로 유지한다. |
| Claude Code | `claude auth status` | CLI만 사용하는 초기 구현에서는 공식 지원 정보와 해당 설치에서 관측한 호출 결과를 구분한다. 목록 조회 하나를 위해 SDK를 추가하지 않는다. |

`models [--node desktop] [--provider codex]`는 마지막 관측을 즉시 반환한다. `--refresh`는 관리 권한으로 Node에 로그인 상태와 지원 모델의 즉시 재조회 요청을 보낸다. 조회 실패 시 마지막 정상 목록과 시각을 보존하되 현재 유효성을 미확인으로 표시한다. 목록에 표시된 사실과 실제 호출 성공을 구분한다. 목록 갱신은 모델 설정 변경이나 Task 인계를 유발하지 않는다.

### 인증 실패와 재확인

- 명시적인 인증 실패가 확인되면 해당 Node·Provider의 신규 호출만 보류하고 일반 알림을 한 번 보낸다. 일시적 조회 장애나 특정 모델 권한 부족으로 전체 로그인을 무효화하지 않는다.
- 운영자가 해당 Node의 기본 CLI 환경에서 다시 로그인하면 `models --refresh`로 로그인 상태를 즉시 재확인할 수 있다. 인증 대기 중에는 상시 실행에서 10분마다 로그인 상태를 확인한다(단독 `run`은 다음 실행 시 확인). 인증 복구 후 모델·한도·배정 유효성을 확인하고 원래 담당 Node에서 재개한다. 계정이 바뀌었거나 기존 세션의 접근 연속성을 확인할 수 없으면 작업물을 보존하고 새 세션으로 시작한다. 재점검은 앞의 세션 유실 규칙을 따른다.

## 완료 체크리스트

- [ ] 기존 전용 홈(`automation-*`·`reuse_auth`·`provider_home.py`·`windows_runtime.py`)과 세션 파일 자동 삭제 로직을 제거했다. Codex·Antigravity·Claude의 Worker와 Reviewer가 기본 CLI 홈 공유, 역할별 고정 옵션, 결과 형식과 오류 분류 기준을 따른다. Claude는 공식 문서·모의 테스트로 판정하고 실환경 결과와 구분했다.
- [ ] 임시 CLI 홈에 기존 개인 설정·대화를 둔 상태에서 Manager가 생성한 세션만 보관 대상으로 선택하고, 보관 미지원·실패 시 원문을 유지한다. 로그인·모델·한도 조회와 실제 호출에 같은 홈을 전달하며 개인 파일을 복사·삭제하지 않는다.
- [ ] Worker는 같은 Task의 유효한 세션만 재개하고, Reviewer는 매번 새 세션을 사용한다. 세션 유실·재점검·시간 초과·중단 후 작업물을 보존하고 개인 대화를 삭제하지 않는다.
- [ ] `models [--refresh]` 탐색과 갱신, `project show --models`, Worker 6단계 및 프로젝트·Task 예외, 단일 Reviewer 설정, 재점검 effort 상한(`xhigh`), 미지원 조합 보류를 확인했다.
- [ ] 역할별 AI 호출 시간 제한(Worker 60분·재점검 30분·리뷰 30분·`verify init` 15분) 설정·프로젝트 예외와 `verify init` AI 분석 폴백(`balanced,medium`), 시간 초과 시 하위 프로세스 종료·변경 보존을 확인했다.
- [ ] 5시간·주간 잔여량 기준을 각각 또는 함께 적용할 수 있다. 제한 시 해당 호출만 슬롯을 반환하고 10분 간격 재확인으로 조기 해제된다. 사전 조회 실패·미지원만으로 차단하지 않는다. 이때 실제 `USAGE_LIMIT`가 발생하면 신뢰 가능한 재시도 시각을 우선하며 없으면 15분 뒤 다음 실제 호출로 복구를 확인한다.
- [ ] 누적 사용량·보고 재전송·호출 재시도에서 실제 호출별 사용량과 자동 교정 횟수를 중복 집계하지 않는다. 계정 식별자와 실제 잔여율이 Master·로그·알림으로 전달되지 않는다.
- [ ] [검증 시나리오](#검증-시나리오)와 기존 Codex·Claude의 실행 회귀를 확인하고 [공통 완료 기준](../DOCUMENT_WORKFLOW.proposal.md#공통-완료-기준)을 통과해 4단계로 넘길 준비를 마쳤다.

## 참고 사례

- [Antigravity 작업 경로별 대화 관리](https://antigravity.google/docs/cli/conversations/)와 [CLI 설정 덮어쓰기](https://antigravity.google/docs/cli/reference.md).
- [Codex 비대화형 실행](https://learn.chatgpt.com/docs/non-interactive-mode), [Codex App Server](https://learn.chatgpt.com/docs/app-server), [Codex 사용량 안내](https://learn.chatgpt.com/docs/pricing), [Claude Code CLI Reference](https://code.claude.com/docs/en/cli-reference), [Antigravity CLI Reference](https://antigravity.google/docs/cli/reference.md).
- [Antigravity 비대화형 실행과 권한](https://antigravity.google/docs/cli/headless.md), [모델별 effort](https://antigravity.google/docs/cli/commands/effort.md), [모델 그룹별 한도](https://antigravity.google/docs/cli/commands/usage.md).
- [Claude Code 비대화형 실행](https://code.claude.com/docs/en/headless), [상태 표시줄 한도 필드](https://code.claude.com/docs/en/statusline), [외부 연동에서 관측된 get_usage 빈 응답](https://github.com/pingdotgg/t3code/issues/15364).
- [OpenAI 모델 선택 가이드](https://developers.openai.com/api/docs/guides/model-selection), [Antigravity 모델 선택](https://antigravity.google/docs/models/), [Claude 모델 ID](https://platform.claude.com/docs/en/models/overview), [Claude Code 모델별 effort](https://code.claude.com/docs/en/model-config).
- [Codex 인증 저장소와 갱신](https://learn.chatgpt.com/docs/auth), [Codex 로그인 상태](https://learn.chatgpt.com/docs/cli/reference), [Claude Code 로그인 환경 분리](https://code.claude.com/docs/en/authentication), [Claude Agent SDK의 모델 조회](https://code.claude.com/docs/en/agent-sdk/typescript).
