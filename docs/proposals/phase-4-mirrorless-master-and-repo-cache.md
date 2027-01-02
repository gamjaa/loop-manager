# 4단계: 무클론 Master(GitHub API 관측)와 Node 저장소 캐시·Worktree 고도화

이전: [3단계: Provider(`codex`·`agy`·`claude`)와 사전 사용량 한도 제어](phase-3-providers-and-quota.md) | [전체 로드맵](../DOCUMENT_WORKFLOW.proposal.md)

이 문서는 Master에서 로컬 프로젝트 mirror를 제거해 **GitHub API만으로 저장소·문서·소유권·보관 근거를 관측**하고, 각 Node에서 **프로젝트 단위 관리 캐시 재사용과 Worktree 생명주기·캐시 정리(`cache list`/`cache clean`)**를 고도화하는 단계를 정의한다. [2단계](phase-2-execution-engine-and-workflow.md)의 실행 엔진 계약을 유지한 채 저장소·관측 계층을 교체하며, 이 단계의 1~4단계 전체 통합 검증을 마친 뒤 일괄 전환·배포한다.

## 무클론 Master와 GitHub API 관측

### 저장소 배치 원칙

- 프로젝트는 `owner/repo`와 `base`를 기준으로 등록한다. Master는 등록과 관측을 위해 프로젝트를 clone하지 않는다.
- 실제 구현·검증·최종 검토·보관에 필요한 Git 작업은 배정된 Node가 수행한다. Master 자신도 `--local` 로컬 Node로 참여할 수 있으며, 작업을 배정받은 Node에서 사용 가능한 저장소가 없을 때만 최초로 clone한다.
- 여러 Node가 같은 프로젝트를 허용해도 실제로 배정받기 전에는 저장소를 준비하지 않는다. Node가 없을 때도 Master는 등록·문서 변경·외부 PR 병합을 관측하고 실행 단계만 대기시킨다.

### GitHub API 관측 계약과 Rate Limit·잘림 방지

1. **`docs/` 하위 트리 범위 한정 조회**: Master는 매 주기 `base` 커밋 SHA를 확인한 뒤, 저장소 루트 전체에 `recursive=1`을 호출하지 않고 **루트 트리(비재귀)에서 `docs` 디렉터리의 트리 SHA만 먼저 조회**한다. `docs` 트리 SHA가 직전 관측과 같으면 문서 트리 조회를 생략한다. 변했을 때만 `docs` 하위 트리를 조회하고, 변경된 blob SHA만 조건부 요청(`ETag`/`If-None-Match`)과 SHA 캐시로 읽는다.
2. **트리 잘림 안전 처리**: `docs` 하위 트리조차 잘렸다면(`truncated: true`) `docs/domains`, `docs/changes` 등 하위 트리를 나눠 끝까지 조회한다. 전체 확인 전에는 삭제·철회나 관련 신규 배정을 확정하지 않는다. 조회 실패 시 해당 프로젝트의 마지막 정상 관측 시각과 대기 이유를 표시한다.
3. **PR·브랜치 별도 관측**: 문서에 변화가 없어도 구현 PR의 병합·종료·충돌 여부와 작업 브랜치 HEAD 변경은 별도로 관측한다.
4. **`archive_only`와 최종 검토 Verify 판별의 API 상한 처리**: GitHub `compare` API(최대 250커밋 / 300파일 제한)로 두 `base` 커밋 간 차이를 확인할 때 상한을 초과하거나 잘림이 발생하면 순수 보관 이동이나 코드 무변경으로 간주하지 않고 안전하게 재검토·Verify 실행 경로로 넘긴다.
5. **원격 소유권 CAS(무클론)**: `loop-manager/owners/<base-hash>` 브랜치 조회·등록·인수(`takeover --expect`)는 Master mirror 없이 GitHub Git Data API로 처리한다. 최초 생성은 `POST /git/refs`(동시 생성 시 422 실패), 갱신은 기존 `revision`을 parent로 둔 커밋 생성(`POST /git/commits`) 후 `PATCH /git/refs` with `force: false`(동시 전진 시 non-fast-forward로 422 실패)로 기존 `--force-with-lease`와 동일한 낙관적 잠금을 보장한다.
6. **신규 DB 복원 계약**: 철회된 Requirement 소속의 이미 병합된 `T-ID`는 `base` 문서 트리에서 사라지므로, Master는 병합된 구현 PR 본문의 기계 판독 메타데이터(`R-ID`, `T-ID`, `validated_head`)를 읽어 `requirements(WITHDRAWN)`와 `tasks(MERGED)`를 함께 복원해 복합 FK와 후속 Task 의존성 검증을 유지한다.
7. **무클론 보관 커밋 트레일러·트리 검증**: Master는 로컬 mirror 없이도 신규 DB 복구·원격 보관 관측 시 원격 `base` 이력에서 해당 경로로 이동한 보관 커밋과 부모를 찾아 GitHub Commits/Trees API로 [2단계 보관 근거](phase-2-execution-engine-and-workflow.md#완료-판정과-보관-복구)를 검증한다. `R-ID`·검토 `base`·`SATISFIED` 판정과 함께 부모의 `docs/changes/[R-ID] 제목/`, 이동 후 `docs/changes/archive/[R-ID] 제목/`, 트레일러에 기록한 **문서 묶음의 트리 SHA**를 대조한다. 현재 보관본도 같은 묶음인지 확인한다. 조회 실패는 다음 관측에서 재시도한다. 트레일러 부재·트리 불일치 등 근거가 유실된 경우 해당 의존 조건만 보류하고 `requirement review`로 이동 없이 재확정한다.

## Node 저장소 캐시와 Worktree 생명주기

### 프로젝트 단위 캐시 경로 통일

기존 Node의 작업별 `execution/<hash(repo, scope)>/repositories` 구조는 같은 프로젝트의 서로 다른 Task(`T-001`, `T-002`)가 저장소 캐시를 공유할 수 없으므로, **Node·프로젝트 단위의 단일 캐시 경로**로 통일한다.

| 용도 | 선택 순서 |
|---|---|
| 저장소 | 항상 Node의 관리 bare 캐시를 사용한다. `<cache_root>/<project-hash>.git` → `<Node 상태 경로>/repositories/<project-hash>.git` 순으로 선택한다. `--repo-path`는 최초 clone의 읽기 전용 참조다. |
| Worktree 상위 경로 | 프로젝트-Node 연결의 `--worktree-root` → Node의 `worktree_root` → `<Node 상태 경로>/workspaces/<project-hash>` |

- 단독 실행(`run`)은 Manager 상태 경로를 로컬 Node 상태 경로로 사용해 상시 실행(`master --local`)과 동일한 캐시·Worktree 배치를 공유한다.
- 같은 Node·프로젝트의 관리 캐시는 최초 생성 위치를 기록해 모든 Task·최종 검토·보관에서 재사용한다. 동시에 첫 배정이 들어와도 프로젝트 단위 잠금으로 중복 clone을 방지한다.
- 경로 설정을 변경해도 이미 생성된 작업 공간은 생성 당시 경로 기준으로 검증·복구·정리하고 새 작업 공간부터 바뀐 경로를 적용한다.

### `--repo-path` 안전 격리와 `base` 브랜치 충돌 방지

- **`add <로컬경로>`의 명시적 경계**: CLI에서 `add /path/to/repo`처럼 로컬 경로를 전달하면 해당 경로의 Git 원격을 읽어 `owner/repo` 식별자로 변환하는 용도로만 사용한다. 로컬 저장소 재사용은 `project node add owner/repo <node> --repo-path <경로>`로 명시했을 때만 활성화해 의도치 않은 사용자 checkout 결합을 막는다.
- **최종 검토·보관 Worktree의 `base` 브랜치 충돌 방지**: 사용자가 `--repo-path`에서 이미 `main`/`develop` 브랜치에 체크아웃해 있을 수 있으므로, 최종 검토와 보관용 임시 Worktree는 로컬 `<base>` 브랜치를 체크아웃하지 않고 **detached HEAD**로 생성한다. 보관 커밋은 `HEAD:refs/heads/<base>`로 Push한다.
- **사용자 Git 상태 비간섭(`--reference-if-able --dissociate` 전용 격리)**: `--repo-path` 지정 시 사용자 저장소에 `git worktree`나 관리 ref를 직접 기록하지 않는다. Node의 관리 bare 캐시(`<cache_root>` 또는 `<Node 상태 경로>/repositories/<project-hash>.git`)를 최초 생성할 때만 `--repo-path`를 읽기 전용 `--reference-if-able --dissociate` 원본으로 참조해 초기 객체 복사를 가속한다. 이로써 사용자 checkout의 워킹 트리·인덱스·미커밋 변경·로컬 브랜치·`refs/remotes/origin/*`·`.git/worktrees`에 일절 쓰지 않으며, 모든 프로젝트가 단일 관리 캐시와 Worktree 경로를 공유한다.
  - 지정한 `--repo-path`의 원격이 등록 `owner/repo`와 일치하지 않거나 Node 허용 경로 밖이면 연결 오류로 표시하고 임의로 덮어쓰지 않는다.

### Worktree 생명주기와 안전한 정리

| 시점 | Node의 처리 |
|---|---|
| 최초 배정 | 프로젝트 저장소를 준비하고 고정된 커밋에서 전용 Worktree를 생성한다. 병렬 Task, 최종 검토, 보관은 서로 다른 Worktree를 사용한다. |
| 실행·정지·한도 대기·오프라인·PR 검토 대기 | 같은 Task의 Worktree를 유지한다. 재개 전 경로·연결 저장소·브랜치·HEAD·로컬 변경을 확인한다. |
| 병합·취소 확정 | 병합 시 Master가 `merged_head_sha`와 결과를 전달한다. 미병합 취소 시 병합 SHA 없이 아래 삭제 전 안전 검사를 적용한다. 오프라인이면 재연결 시 처리하고 Requirement 보관까지 기다리지 않는다. |
| 최종 검토·보관 종료 | 결과 보고와 원격 반영 확인 뒤 전용 임시 Worktree(detached HEAD)를 정리한다. 복구에 필요한 공간은 유지한다. |
| 프로젝트 연결 해제 | 기존 저장소와 관리 캐시는 자동 삭제하지 않고 유지한다. |

- **Squash 병합·자동 브랜치 삭제 대응**: 원격 브랜치가 병합 직후 삭제되고 `base`에 새 Squash 커밋이 생기더라도, Node는 Master가 전달한 `merged_head_sha`와 Worktree의 `HEAD`가 일치하면 해당 커밋이 보존된 것으로 인정해 Worktree 누수를 막는다.
- **삭제 전 안전 검사**: 생성 당시 소유 기록과 Git Worktree 등록 정보를 대조하고, 실행 중 프로세스·미전송 결과·미게시 커밋·사용자 변경·출처 불명 미추적/ignored 파일·진행 중 병합·잠금 파일이 없을 때만 [Git Worktree](https://git-scm.com/docs/git-worktree)를 강제 옵션 없이 제거한다. 기존 독립 clone용 디렉터리 삭제 로직을 연결된 Worktree에 적용하지 않는다. 자동 생성한 관리 로컬 브랜치는 후보 보존과 추가 변경 부재를 확인한 뒤에만 정리한다.

### 캐시 조회와 정리 (`cache list` / `cache clean`)

- `cache list [<node>]`로 Node별 관리 캐시의 경로·용량·활성 사용 여부·정리 보류 이유를 조회한다.
- `cache clean <node> <project>`로 선택한 관리 캐시만 정리한다. Master는 원격 Node의 경로를 직접 삭제하지 않고 Node에 정리 작업을 요청한다.
- 활성 작업, 복구 필요 작업 공간, 미게시 변경, 소유 불확실 경로와 사용자가 제공한 `--repo-path` 원본 저장소는 삭제 대상에서 제외한다. Node가 직접 clone한 관리 캐시는 자동 만료시키지 않는다.

## 검증 시나리오

1. 대용량 모노레포에서 `docs/` 밖의 코드만 바뀐 커밋이 연속 발생해도 Master가 `docs` 트리 SHA 일치로 문서 트리 조회를 생략하는지 확인.
2. `base` 소유권 동시 등록·인수 경합 시 Git Data API의 `POST /git/refs` 및 `PATCH /git/refs (force: false)`가 덮어쓰기 없이 한쪽을 거부하는지 확인.
3. 같은 Node에 연결된 프로젝트의 독립 Task `T-001`·`T-002`가 단일 관리 캐시를 공유하고, 사용자가 `main`에 체크아웃한 `--repo-path` 환경에서도 `R-001` 보관(detached HEAD)과 Squash 병합 후 Worktree 정리가 오류·누수 없이 완료되는지 확인.
4. 정상 이동에서 상위 트리 SHA가 바뀌어도 묶음이 같으면 보관을 인정한다. 이동과 함께 본문 수정, 코드 변경, 다른 R-ID 트레일러, 수동 이동, API 중단을 각각 주입해 잘못된 완료나 Verify 생략이 없는지 확인한다.
5. 사용자 저장소를 재현한 테스트용 임시 저장소에 미커밋·미추적 파일과 로컬 브랜치를 둔다. 등록·최초 배정·정리 전후의 HEAD·인덱스·refs·Worktree 등록과 파일 내용을 비교한다. 참조 원본 없이도 캐시에서 필요한 객체를 읽을 수 있고 사용자 저장소를 가리키는 영구 alternates가 남지 않아야 한다.

## 완료 체크리스트

- [ ] Master가 프로젝트를 clone하지 않고 Node 없이도 등록·문서 관측·외부 PR 병합 확인·소유권 관리를 수행한다. 기존 Master mirror 관련 코드·설정과 테스트 의존을 제거했다.
- [ ] 문서 트리 재사용, 잘림·조회 실패·비교 상한 처리, 소유권 경합과 무클론 GitHub API 보관 커밋 트레일러·이동 전후 트리 SHA 검증을 확인했다. 불완전한 관측이나 근거 없는 보관으로 철회·완료·검증 생략을 확정하지 않는다.
- [ ] 실제 배정된 Node만 저장소를 준비한다. 같은 프로젝트의 동시 최초 배정은 관리 캐시 하나를 공유하고 여러 Node의 캐시와 각 작업의 Worktree는 서로 독립적이다.
- [ ] `add <로컬경로>`는 `owner/repo` 변환만 수행하며 `--repo-path`를 자동 결합하지 않는다. `project node add --repo-path`는 원격 불일치·허용 경로 외 지정 시 거부하며 `--reference-if-able --dissociate`로 사용자 `.git`에 일절 쓰지 않는다. 최종 검토와 보관은 detached HEAD에서 동작한다.
- [ ] Squash 병합·원격 브랜치 삭제·미병합 취소·오프라인 복귀 후 정리를 검증했다. `cache list`와 `cache clean`에서 활성 경로·사용자 저장소·미게시 변경·소유 불명 자료를 보호한다.
- [ ] [검증 시나리오](#검증-시나리오)와 신규 DB에서 철회된 Requirement의 병합 Task 복구 및 보관 근거 없는 `R-ID`의 `requirement review` 재확정을 확인했다. 관측·저장소 교체 이후에도 2단계의 의존성·완료 판정이 유지된다.
- [ ] 1단계 스킬로 만든 문서로 단독·분산 환경에서 배정, Provider 호출·한도 대기와 재개, Verify·리뷰, PR 병합, 최종 검토·보관, 후속 의존성 해제와 작업 공간 정리까지 1~4단계 전체 통합 검증을 마쳤다. README·Product·Architecture·Domain·운영 문서를 최종 계약과 동기화하고 [공통 완료 기준](../DOCUMENT_WORKFLOW.proposal.md#공통-완료-기준)을 충족해 일괄 전환·배포할 수 있다.

## 참고 사례

- [GitHub Git Trees API](https://docs.github.com/en/rest/git/trees), [GitHub REST Conditional Requests](https://docs.github.com/en/rest/using-the-rest-api/best-practices-for-using-the-rest-api#use-conditional-requests), [GitHub Git Data References API](https://docs.github.com/en/rest/git/refs), [Git Worktree](https://git-scm.com/docs/git-worktree), [GitLab Runner Builds Directory](https://docs.gitlab.com/runner/configuration/advanced-configuration/).
