# 운영 안내

## 전환 환경 준비

2-3 단독 실행은 개발 검증용이다. 등록 프로젝트의 원격 브랜치와 PR에 실제로 쓸 수 있다. 기존 DB·설정·작업물은 보존하고 [설정 예제](../config/config.ini.example)를 별도 파일로 복사한다. `[loop] max_ai_calls`는 1~128이고 `verify_timeout_seconds`는 양수다. `mode`·`max_workers`·`[accounts]`·Planner 역할·프로젝트별 INI 절·`[node:이름]`을 사용하면 시작 시 파일과 수정 방법을 안내한다.

새 `--state-dir`에서 `init`으로 SQLite v4를 준비한다. 이전 DB는 이관하지 않는다. `add https://github.com/owner/repo.git --base main`으로 프로젝트를 등록하면 Master의 로컬 checkout 경로가 필요 없다. 관측용 Git mirror는 사용한다. 단독 실행과 Master는 같은 상태 경로에서 동시에 실행할 수 없다. 관리 CLI는 `LOOP_MASTER_URL`이 있으면 원격 API를 사용한다.

### 단독 실행과 수동 제출

등록 프로젝트에서 `run [project ...]`은 배정 가능한 Task를 처리하고 대기 사유를 출력한다. 상시 실행의 Node는 아직 실제 역할을 광고하지 않는다.

- `manual start owner/repo T-007`은 관측된 실행 가능 Task를 예약하고 `loop-manager/T-007` 브랜치명만 반환한다. 사용자가 직접 해당 브랜치에 Push하고 `manual complete owner/repo T-007`을 접수하면 다음 관측 후 필수 Verify와 리뷰를 진행한다.
- `[execution]`의 기본 한도는 Verify 연속 실패 3회, 리뷰 연속 실패 3회, 합산 교정 5회다. 같은 입력과 실패의 반복 또는 변경 없는 교정은 먼저 중단한다. `status`에서 차단 사유와 횟수, 보존 경로를 확인한다.
- 원인을 해결한 후 `unblock owner/repo T-007`로 재평가를 요청한다. 다음 관측에서 횟수를 초기화하고 필수 검사를 다시 적용한다. 프로젝트 `resume`은 교정 횟수를 유지한다.

### 최종 검토와 보관 복구

- 이번 v4는 2-2 개발 DB와 구조가 다르다. 기존 파일을 보존하고 새 상태 경로에 초기화한다. 단독 실행은 구현 PR 병합 후 원격 base에 직접 보관 커밋을 Push할 수 있다. 로컬 역할을 제한한 경우 `verify reviewer archive`가 필요하다.
- `status owner/repo`의 `requirements`에서 검토 단계, 판정, AC별 근거와 요청 결과를 확인한다. `requirement review owner/repo R-001`은 다음 관측에서 자격을 다시 확인한다. Task가 없거나 모두 취소된 기획도 요청할 수 있다. 미완료 Task와 식별 오류를 먼저 해결한다.
- 미충족·보류는 기획이나 Spec을 수정하거나 후속 Task를 완료한 뒤 다시 검토한다. Verify 실패나 호출 장애, 보관 게시 실패 시 원인을 해결하고 재시도 대기 30초 이후 다시 실행한다. 게시 응답이 유실돼도 다음 관측에서 원격 이동을 먼저 확인한다.
- 이미 보관됐지만 트레일러나 트리 근거가 없으면 해당 R-ID 의존만 보류한다. 위 검토 명령으로 현재 base와 보관본을 대조해 DB에서만 재확정한다. 수동으로 닫은 미병합 PR은 GitHub에서 다시 열거나 `unblock`으로 기존 PR을 다시 열도록 요청한다. 브랜치가 사라졌다면 Task 취소 여부를 결정한다.

[검증 범위와 다음 단계](proposals/phase-2-execution-engine-and-workflow.md#완료-체크리스트)를 확인한다.

## 상시 실행과 Node 연결

> 아래는 전환 전 운영 절차다. 기존 설정과 명령을 v4 환경에 적용하지 않는다.

[멀티 노드 설계](design/multi-node.md)에 따라 자동 갱신을 지원하는 Loop Manager와 각 환경의 `config/config.ini`를 준비한다. 기존 스케줄러와 실행을 중지하고 미게시 변경을 보존한다. 스키마 3 전용 새 상태 경로를 사용한다. 이전 DB는 자동 이관하지 않는다. 아래 예시에서 Python은 설치한 실행 환경의 Python으로 바꾼다.

1. Master 프로세스에만 32자 이상의 임의 ASCII 문자열을 `LOOP_MASTER_TOKEN`으로 설정한다. 관리 CLI에서도 이 값을 사용한다. 토큰을 명령행이나 저장소에 기록하지 않는다. Master에 Git과 GitHub CLI를 인증한다. Master는 관리 PR과 원격 담당 기록을 갱신한다. 각 Node는 담당 브랜치에 Push할 수 있어야 하며 보관을 맡는 Node에는 base Push 권한도 필요하다.
2. `python loop_manager.py --state-dir ./master-state master`로 시작한다. 기본 주소는 `127.0.0.1:8766`이며 로컬 Node 이름은 `local`이다. 원격에서 연결하려면 `--listen <Master의 Tailscale IP>`를 사용한다. 평문 HTTP이므로 공용 인터페이스에 노출하지 않는다. `--no-local`은 로컬 Agent·Verify 배정을 끈다.
3. 별도 관리 터미널에서 `LOOP_MASTER_URL=http://<바인딩한 주소>:8766`과 관리 토큰을 설정한다. `python loop_manager.py add /path/to/project --base main --provider codex`로 등록한다. 경로는 **Master의 checkout**이다. 이후 조회·제어에는 `owner/repo`를 사용한다. 기존 원격 소유자가 있으면 이전 실행 중지를 확인하고 아래 [역할 인수](#역할-설정과-인수) 절차로 Master가 양쪽을 인수한다. 로컬 인수 명령은 URL을 설정하지 않은 터미널에서 Master 종료 후 동일 상태 경로로 실행한다.
4. 원격 실행이 필요하면 관리 CLI에서 `python loop_manager.py nodes register build`를 실행한다. 반환된 토큰은 해당 Node의 `LOOP_NODE_TOKEN`에만 보관한다. Node에는 관리 토큰을 전달하지 않는다. Node에서 Master URL, Git과 AI 인증, 빌드 환경을 준비한 뒤 `python loop_manager.py node build`를 실행한다. 같은 이름은 한 설치에서만 사용한다. 프로젝트별로 적어도 하나의 허용 Node가 보관 역할(`archive`)을 수행하도록 설정한다.
5. `python loop_manager.py nodes`와 `python loop_manager.py status`로 접속과 배정을 확인한다. 프로토콜이나 코드·지침 지문이 다르면 배정하지 않는다. 설정 파일만 변경했다면 서비스를 재시작한다.

### 자동 갱신

Master에서 추적할 **Loop Manager 저장소**의 브랜치를 지정한다. 예를 들어 다음 명령은 `origin/develop`을 추적한다.

```sh
python loop_manager.py --state-dir ./master-state master --update-branch develop
```

- 원격 Node를 사용할 때는 위 명령에 기존 `--listen`, `--port` 설정을 유지한다. `--update-branch` 생략 시 Master는 설치 버전으로 동작한다. 자동 실행할 코드를 결정하므로 쓰기 권한을 관리하는 신뢰할 수 있는 브랜치를 지정한다.
- 이 기능이 없는 기존 Master와 Node는 처음 한 번 직접 갱신하고 재시작한다. 이후 각 Node는 기존 `node build` 명령으로 연결하면 된다. 모든 호스트에서 자신의 Git `origin`으로 Master 커밋을 읽을 수 있어야 한다.
- Master는 시작 시와 약 60초마다 조회한다. 시작 시에는 로컬 HEAD가 같아도 격리 사본을 사용한다. 갱신 준비에 실패하면 기존 버전을 유지하고 재시도한다. 전환 시 신규 배정을 멈추고 로컬 호출이 반환된 뒤 API 연결이 잠시 끊길 수 있다. Node는 게시되지 않은 커밋이나 지문 불일치 등으로 준비에 실패하면 30초 뒤 재시도한다. 지속되면 실행 로그와 각 설치의 `git remote get-url origin`, Master의 미커밋 변경을 확인한다.
- 설치 폴더와 로컬 설정은 유지한다. Python·Git·AI CLI 등 외부 도구의 설치와 DB 스키마 이전은 자동 갱신 범위에 포함되지 않는다.

### 제어와 복구

- `nodes pause build`, `nodes resume build`, `nodes drain build`로 배정을 제어한다. Drain 후 남은 지정과 실행을 확인하고 `nodes remove build`로 해제한다. Heartbeat는 기본 3초 간격이며 권한은 30초 동안 유효하다. 기한이 지나도 기존 예약은 보존한다.
- `status`의 `assignments`에서 지정한 Node의 대기 사유(`wait_reason`)를 확인한다. Drain 중 최초 후보 재점검까지 마친 뒤에도 미게시 작업이 남으면 자동 인계를 보류한다. `logs`와 원격 브랜치를 확인하고 기존 Node에서 마무리하려면 `nodes resume build`를 실행한다.
- `assign owner/repo G-001 build`로 지정하거나 `assign owner/repo G-001 auto`로 지정을 해제한다. 기존 담당자가 있으면 먼저 Drain한다. 영구 장애 등으로 인계가 불가능할 때에만 기존 실행·Push 중지와 원격 보존을 직접 확인하고 `--confirmed-stopped`를 사용한다. R도 같은 방식으로 지정할 수 있다.
- `manual start owner/repo G-001`은 G를 예약하고 브랜치 이름을 반환한다. 사용자가 해당 브랜치에 직접 Push한 뒤 `manual complete owner/repo G-001`로 제출한다. Node 없이 개발할 수 있고 검증 시점에만 실행 환경이 필요하다.
- Master 호스트에서 `python loop_manager.py --state-dir ./master-state backup ./master-backup.db`를 실행한다. 복원은 기존 실행과 쓰기를 중지한 뒤 `python loop_manager.py --state-dir ./fresh-state restore ./master-backup.db --confirmed-stopped`로 진행한다. 기존 파일을 덮어쓰지 않는다. 새 상태 경로에서 Master를 시작하고 원격 소유권을 확인한다. Node를 다시 등록하고 이전 보고 파일·미게시 작업과 Git 상태를 대조한 뒤 `resume`한다. 복원된 DB는 전체 일시정지 상태다.

아래의 일회 실행·직접 DB 명령과 고정 역할 설정은 별도 상태 경로에서 사용하는 기존 방식이다.

## 인증과 실행 조건

Git·GitHub CLI·선택 Agent CLI를 같은 실행 계정에서 설치·인증한다. Manager는 Git Push와 PR 생성·본문 갱신·Draft/Ready·필요 없는 PR Close·완료 문서 Archive를 수행한다. 최종 PR Merge는 사용자가 맡는다. Archive 게시에는 base Push 권한이 필요하다.

Windows는 Python 3.13 이상과 PowerShell 7을 사용한다. Agent는 Provider의 sandbox·자동 실행 정책을 사용하고 권한 확대를 자동 허용하지 않는다. 조직 정책·실계정 호환성의 관측 한계는 [Claude 실환경 후속 점검](FUTURE_IDEAS.md#claude-실환경-후속-점검)에 구분한다.

## 명세 스킬 갱신과 기존 프로젝트 전환

1. [사용자 계정에 설치](../README.md#명세-스킬-설치)한 뒤 새 세션에서 `product-design`의 경로가 Codex는 `~/.agents/skills/`, Claude Code는 `~/.claude/skills/` 아래인지 확인한다. 프로젝트의 `AGENTS.md` 등에서 기존 고정 경로를 참조한다면 스킬 이름으로 바꾼다.
2. 이전 `specification-docs` 사용자는 `product-design`을 새로 설치한다. 프로젝트에 남은 기존 스킬 폴더와 `docs/*.template.md`는 직접 수정한 내용이 있는지 비교한다. 중복 스킬과 그대로 복사한 기본 템플릿만 검토 후 정리한다. 유지한 맞춤 템플릿은 전역 기본값보다 우선한다. 초기화 스크립트는 이 작업에 사용하지 않는다.
3. `gh skill update product-design --dry-run`으로 확인한 뒤 `gh skill update product-design`으로 갱신한다. 주기적으로 갱신하려면 사용자 계정의 cron·작업 스케줄러에서 해당 설치 디렉터리를 지정한다. 예를 들어 Codex만 대상으로 할 때는 홈 디렉터리에서 `gh skill update product-design --dir .agents/skills --all`을 실행한다. Claude Code는 `.claude/skills`를 사용한다.

자동 실행 서버에는 사용자 스킬의 설치나 갱신 작업이 필요 없다. 선택한 runtime의 `skills/product-design/references/quality.md`를 직접 읽으며, 읽을 수 없으면 해당 Agent 호출은 설정 오류로 처리한다. 선택한 revision에 스킬 파일이 포함됐는지 확인한다.

## Domain 문서 운영

현재 Manager는 원격 base의 `docs/design/<기능>.md`를 읽는다. 기존 프로젝트에 이 디렉터리가 없어도 된다. 초기화 도구는 새 프로젝트에 빈 폴더를 준비한다. 기존 문서를 일괄 이동하지 않는다.

[1단계 스킬](../skills/product-design/SKILL.md)을 단독 검증할 때는 `docs/domains/<기능>.md`를 사용한다. `docs/DOMAIN.template.md`가 있으면 우선하고 없으면 스킬의 `templates/DOMAIN.template.md`를 사용한다. 프로젝트 루트에서 `python "<skill-dir>/scripts/documents.py" list`로 미추적 문서까지 확인한다. `<skill-dir>`은 이 버전의 `product-design` 폴더 절대 경로다. 읽기 오류가 나면 일반 파일 여부·접근 권한·UTF-8 인코딩을 확인한다.

## 설정

`config/config.ini.example`을 `config/config.ini`로 복사한다. `--config <절대경로>`로 대체할 수 있다. 설정 파일은 안전한 배정 경계에서 다시 읽는다. 실행 중인 호출의 설정은 소급 변경하지 않는다.

기존 SQLite v2·등록 프로젝트·INI는 그대로 사용한다. `add --provider`는 `codex`(기본)와 `claude`만 받는다. 모델·effort·Fast·제한 시간은 한 배정의 설정을 함께 사용한다. 등록값이나 설정을 바꿔도 진행 중인 호출을 다른 하네스에서 이어 실행하지 않는다.

| 항목 | 의미 |
|---|---|
| `[loop] mode` | `all`(기본), `planner`, `executor` 중 하나. 해당 상태 경로의 전체 프로젝트에 적용 |
| `[loop] max_workers` | 이 환경의 전체 프로젝트 Planner·Worker·Reviewer 공통 AI 한도, 양수 |
| `verify_timeout_seconds` | 구현·통합 환경의 필수 Verify 실행 제한, 양수 초. 자원 대기 제외 |
| `[provider.models]` | 모델 별칭과 실제 모델 이름 |
| `[provider.roles] planner`, `reviewer` | `모델별칭,effort` |
| `[provider.worker] level1`–`level6` | complexity low/medium/high의 1/3/5에 critical risk일 때만 1을 더해 선택 |
| `[provider] fast_mode` | 선택 Provider Fast 요청. 생략·공란은 false |
| `[telegram] token`, `chat_id` | 둘 다 비우면 미사용. 하나만 설정하면 오류 |

최초 자동 구현 후보의 재점검은 같은 Worker 모델을 한 번 더 호출한다. 별도 설정 없이 해당 호출에만 `low → medium → high → xhigh` 순으로 한 단계 올린다. GPT-6 계열과 Claude는 `xhigh`에서 `max`를 요청하며, `max`는 유지한다. `none`·`minimal`은 `low`로 올린다. 실제 지원 수준은 모델·CLI·조직 정책에 따라 달라질 수 있다. 두 호출의 사용량은 모두 Worker에 집계한다.

프로젝트별 Worker와 전역 Verify는 각각 하나다. 별도 관리 대상 수·유지보수·부분 검증 설정은 없다. 잘못된 필수 모델 설정을 다른 모델로 조용히 대체하지 않는다. Linux CLI 설치 경로가 바뀌면 같은 계정의 정상 터미널에서 `scripts/setup.sh`를 다시 실행해 `config/execution-path.txt`를 갱신한다.

## 상태와 요청

상태 경로는 `--state-dir`, `LOOP_MANAGER_STATE_DIR`, 사용자별 기본 경로 순으로 선택한다. 정확한 DB 경로는 `init` 출력으로 확인한다. 모든 프로젝트와 CLI는 해당 경로의 `loop-manager.db` 하나를 WAL 모드로 사용한다.

```sh
python loop_manager.py --state-dir /path/to/new-state init
python loop_manager.py --state-dir /path/to/new-state add /path/to/project --base develop
python loop_manager.py --state-dir /path/to/new-state status
```

조회는 SELECT만 수행하며 설정·네트워크·runtime 잠금이 필요 없다. 쓰기 경합은 짧은 busy 제한 후 오류를 반환한다. runtime 중복 방지 잠금과 CLI 직접 DB 접근은 별개다.

| 명령 | 즉시 반환 | 후속 처리 |
|---|---|---|
| `pause`, `resume` | 최신 배정 의도 확정 | 신규 단계 직전 반영. 실행 중 호출은 안전한 반환 |
| `add`, `remove` | 요청 ID와 접수 결과 | 실제 준비/진행 호출 반환 확인 뒤 최종 결과 |
| `unblock` | 차단 재평가 접수 | Worker 재평가의 재개 성공·재개 불가 결과 |
| `manual start` | 실제 준비 경로·브랜치 또는 오류 | 응답 전 중단이면 같은 요청과 Git 상태 재관측 |
| `manual complete` | 게시 후보 인수 접수 | dependency·자원 충족 후 Verify·Reviewer·같은 G PR |

같은 미완료 요청은 같은 ID로 응답하고 상충하는 요청은 거부한다. 접수만 반환한 명령의 최종 결과는 DB와 Outbox에 원자적으로 남긴다. CLI에 최종 결과를 출력한 요청은 중복 Telegram을 억제한다. 출력·DB 기록 사이 중단에서는 누락보다 중복 가능성을 감수한다.

`status`는 G 상태·수동 소유·작업 경로·현재 오류·요청 결과를 표시한다. `logs`는 현재 오류와 남아 있는 호출의 작은 결과다. `usage`는 보존 중인 실제 호출만 역할·Provider·모델별로 집계한다. 종료 후 정리된 사용량은 원격 PR 본문에서 확인한다. 누락 토큰은 0으로 추정하지 않는다.

## 수동 구현

1. `manual start <project> G-001`로 base의 비 draft READY G를 준비한다. 선행 G는 실제 Merge돼 있어야 한다.
2. 반환된 격리 공간에서 구현·관련 테스트 후 `git commit`·`git push origin HEAD`로 게시한다.
3. `manual complete <project> G-001`로 접수한다. 필수 Verify·Reviewer는 생략하지 않는다.

준비 오류에도 작업물과 예약을 유지한다. 같은 `manual start` 재실행이나 runtime 재관측으로 이어간다. 미게시 변경이 남아 있으면 원격 제출 성공으로 취급하지 않는다. 다른 G는 독립적으로 진행한다.

## 차단과 재시작

재점검 또는 문서 차이분만 전달한 호출에서 응답의 세션 ID가 없거나 다르면 `SESSION_LOST`로 처리한다. 다음 호출은 초기 문맥으로 시작하고 재점검 중이던 Worker는 미게시 작업을 보존한 채 새 후보를 만든다. `STALE`은 호출 도중 입력이나 작업 상태가 달라져 판단을 적용하지 않은 경우다. 보고된 사용량은 남는다. 음수나 SQLite 정수 범위를 넘는 토큰 값은 해당 항목만 미확인으로 표시한다. 잘못된 선택적 PR 의견은 무시하고 진단에 의견 원문을 남기지 않는다.

정책 질문, 해결할 수 없는 충돌, 설정 오류 또는 진전 없는 반복 실패가 있으면 해당 G를 BLOCKED로 처리한다. 같은 입력에서 동일한 Verify 실패나 리뷰 지적이 두 번 발생하거나, 같은 잘못된 응답이나 진전 없는 Checkpoint가 반복되면 `status`에서 차단 사유를 확인한다. 원인을 해결한 뒤 `unblock <project> <G-ID>`로 재평가를 요청할 수 있다.

일시적 네트워크 오류·원격 전진·공간 경합은 작업물을 보존하며 재시도한다. Reviewer 호출 오류만으로 코드를 다시 수정하지 않는다. 사용 한도 오류가 발생하면 같은 상태 DB의 해당 Provider 호출을 15분간 보류하고 이후 스케줄러 실행에서 재시도한다. 잔여 사용량은 조회하지 않는다.

열린 PR에 추가 작업이 필요하면 같은 PR을 Draft로 바꾼다. 현재 후보의 Verify·Reviewer와 충돌 해소가 확인되면 Ready로 전환한다. Merge 없이 닫힌 구현 PR은 필요하면 같은 PR을 다시 연다. 삭제된 기존 관리 원격 브랜치는 자동 재생성하지 않는다.

다음 `run`은 요청·generation·실행 프로세스와 실제 Git·GitHub 효과를 대조한다. 게시 직후 중단해도 원격 결과부터 확인한다. 현재 검증 입력을 안전하게 비교할 수 없거나 성공 근거가 없으면 PASS로 가정하지 않는다.

## runtime과 스케줄러

`run.sh` 또는 `run.ps1`에 `--skip-if-running`을 전달해 cron·작업 스케줄러에서 호출한다. 내부 상시 스케줄러는 없다. 배정 가능한 작업을 처리하고 PR·pause·재시도 시각 등으로 할 일이 없으면 반환한다.

Bootstrap은 자신의 등록 원격 base, 등록이 없으면 origin 기본 브랜치의 SHA를 선택한다. `runtimes/<SHA>`의 저장소·HEAD·진입부 계약·Python 구문을 확인한 뒤 child를 실행한다. 초기 전환은 새 구현을 원격 base에 먼저 반영한다. 사용자 checkout의 미게시 수정은 실행 코드가 아니다.

새 단계 경계에서 실행 코드·스크립트·의존성·역할 지침·내장 스킬의 실질적 변경이 확인되면 신규 배정을 멈춘다. 진행 호출은 강제 종료하지 않고 반환·Checkpoint 저장 후 인계한다. 설계 문서만의 변경이나 SHA 전진, 사용자 PR Merge 대기를 갱신 조건으로 삼지 않는다.

## 역할 설정과 인수

각 서버에 같은 역할 분리 지원 버전을 설치하고 별도 설정·상태 경로로 같은 프로젝트와 base를 등록한다. 자동으로 선택되는 원격 Manager runtime에도 이 버전이 있어야 한다. 이전 버전의 스케줄러는 먼저 중지한다. 같은 서버의 CLI와 스케줄러에는 같은 `--config`와 `--state-dir`을 사용한다.

| 환경 | [loop] 설정 예시 | 준비 사항 |
|---|---|---|
| 계획 | `mode = planner`, `max_workers = 1` | Planner 모델. 프로젝트 빌드·Verify 도구 생략 가능 |
| 구현 | `mode = executor`, `max_workers = 2` | Worker·Reviewer 모델, 프로젝트 빌드·Verify 환경 |
| 통합 | `mode = all` 또는 생략 | 양쪽 준비 사항 모두 |

첫 실행에서 비어 있는 담당 역할을 등록한다. 전용 `loop-manager/owners/` 브랜치 생성·갱신 권한이 필요하다. 이 브랜치는 Merge하거나 삭제하지 않는다. 역할이 이미 등록돼 있으면 자동으로 빼앗지 않는다. `owners`는 원격 기록과 이 환경의 ID를 출력한다. 상태 디렉터리를 옮기거나 호스트를 변경할 때도 담당 환경을 확인한다.

1. 이전 담당 환경의 스케줄러와 실행을 중지하고 미게시 변경을 보존한다. 다른 역할만 맡은 서버는 계속 실행해도 된다.
2. 인수할 서버에서 원하는 모드를 설정하고 `python loop_manager.py owners owner/repo`로 현재 `revision`과 담당자를 확인한다.
3. `python loop_manager.py takeover owner/repo --expect <revision>`으로 설정한 역할만 인수한다. `all`은 두 역할을 함께 인수한다. 값이 바뀌면 다시 확인한다.
4. `owners`에서 담당자를 확인한 뒤 스케줄러를 시작한다. 통합에서 분리할 때 기존 서버가 한 역할을 계속 맡는다면 그 서버의 모드도 변경한다.

`status`는 모드와 로컬 관측 상태를 보여준다. 상대 환경의 실행 중 단계와 실패 원인은 해당 서버에서 조회한다. `pause`와 `resume`은 로컬 범위다. `manual start`, `manual complete`, `unblock`은 구현 담당 환경에서 사용한다. 일반 개발에는 이 명령이 필요 없다. 일반 브랜치에는 예약된 `loop-manager/` 접두어를 사용하지 않는다.

관리 PR의 `CORRECTION`은 근거를 확인해 교정하고 `SUGGESTION`은 선택적으로 검토한다. `USER_DECISION`은 사용자가 명세 또는 Draft Decision에 결정을 반영한다. 차단된 G에는 필요시 `unblock`을 사용한다. 일반 댓글이나 AI 합의로 승인하지 않는다.

이미 Merge된 계획 PR에 미해결 판단 요청이 있으면 base의 해당 Requirement에 결정을 반영한다. 분리 실행에서 원래 Requirement가 철회되어 공유 여부를 확인할 수 없는 경우에는 남은 Requirement 경로를 Task의 `sources`에 추가하거나 불필요한 Task를 철회한다. 변경을 base에 반영하면 두 서버가 다시 관측한다.

## 상태 보존과 환경 인수

기존 DB를 자동 초기화·마이그레이션하지 않는다. 전환은 이전 Writer 종료 → 기존 상태 디렉터리 별도 보관 → 새 상태 경로 `init` → 같은 원격/base로 `add` 순서다. 실행 중 WAL의 `-wal`·`-shm`을 임의 삭제하지 않는다. 백업은 Writer 종료 후 DB 복사 또는 SQLite 백업 도구를 사용한다.

새 DB에서는 base의 활성/보관 문서·관리 원격 브랜치·전체 PR 이력으로 ID와 실제 Merge를 복원한다. 과거 토큰·세션·PASS와 미게시 로컬 변경은 합성하지 않는다. 여러 호스트의 동시 WAL Writer는 지원하지 않는다.

완료·취소 뒤 최종 PR 집계·Archive·알림·R 최종 평가용 작은 근거를 먼저 보존한다. 이후 세션·토큰·임시 공간을 정리한다. 미게시 사용자 변경이나 삭제 불확실성이 있으면 보존하고 정리만 재시도한다. 원격 작업 브랜치는 삭제하지 않는다.

기존 작업 공간에 생성 기록이 없는 ignored 파일이 있으면 폴더를 보존한다. 자동 실행에서 생성한 빌드·캐시 파일도 이후 변경되면 보존한다. 작업 공간 정리가 보류돼도 불필요한 세션과 호출 기록은 정리한다. 정상 실행 종료 후 사용 중이지 않은 이전 runtime도 정리한다.

## 알림과 검증 진단

PR·Ready 재검토·차단·비동기 CLI 최종 결과를 공통 Outbox에서 전송한다. 신규 G 시작과 자율 재개는 별도 통지하지 않는다. 같은 후보의 충돌 복구·Ready는 한 사건으로 알린다. 여러 실제 Worker 시도 후 24시간 동안 후보 진전이 없을 때만 장기 무진전을 알리며 순번·PR·사용량 대기 자체는 경고하지 않는다.

전송 실패는 개발 작업을 막지 않으며 미전송 부분부터 재시도한다. Telegram을 끄면 보류 payload를 취소한다. 전송 직후 DB 확인 전 중단에는 중복 가능성이 있다. 이 저장소의 검증 명령·임시 폴더·보고서는 [VERIFY](VERIFY.md)를 따른다.
