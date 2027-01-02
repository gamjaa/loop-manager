# 1단계: 문서 체계와 `product-design` 스킬 개편

[전체 로드맵](../DOCUMENT_WORKFLOW.proposal.md) | 다음: [2단계: Planner 제거와 실행 엔진 통합](phase-2-execution-engine-and-workflow.md)

이 문서는 4단계 전환 작업의 첫 구현 단위인 **현재 제품 문서·변경 문서 체계, `product-design` 스킬 개편, 순수 Python 검증 스크립트**를 정의한다.

4단계까지 모두 구현·통합 검증한 뒤 일괄 전환하므로 중간 단계의 단독 배포나 구 런타임과의 공존은 전제하지 않는다. 전환 브랜치에서 `skills/product-design/`을 직접 개편하고, Loop Manager가 설치되지 않은 저장소 기준의 단독 검증을 마친 뒤 [2단계](phase-2-execution-engine-and-workflow.md)로 이어 간다.

## 목표와 전환 경계

- 현재 제품 문서(`Product`, `Architecture`, `Domain`)와 변경 문서(`Requirement`, `Spec`, `Task`)의 책임과 경로를 확정한다.
- 기획·명세·작업 분할과 검토 지침을 `product-design` 스킬로 통합한다. 독립 설계 검토는 `design-review`가 담당한다.
- `skills/product-design/scripts/`는 Loop Manager가 설치되지 않은 프로젝트에서도 단독 실행할 수 있는 순수 Python으로 구현하고, [2단계](phase-2-execution-engine-and-workflow.md)의 Manager 런타임이 같은 파서와 의존성 검사 함수를 직접 호출한다. 파일·Git 조회와 판정 로직을 분리해 Manager가 원격에서 읽은 문서도 같은 함수로 검사한다.
- 기존 `develop` 커밋(`81318c94`)의 사용 시나리오·AC별 검증 근거·반례 점검 기준을 유지하며 통합한다.

## 현재 제품 문서

### 책임 분리와 갱신 빈도 최소화

현재 제품 문서는 원격 `base`에 반영된 기능과 채택된 보장을 설명한다. 최초 개발 전에는 제품 목표와 채택한 구조를 구분해 적되 아직 제공하지 않는 기능을 사용 가능한 것처럼 쓰지 않는다. 기능별 Domain은 해당 기능을 처음 구현할 때 만드는 것을 기본으로 한다.

상위 문서(`Product`, `Architecture`)는 모든 Task의 공통 기준이므로 불필요한 연쇄 변경을 막기 위해 책임을 엄격히 구분한다.

- **Product (`docs/PRODUCT.md`)**: 제품 전체 목표, 대상 사용자와 제공 범위, 여러 기능에 걸친 핵심 사용자 여정, 공통 정책과 불변 조건만 둔다. 개별 기능의 세부 동작·예외·화면/API 계약은 Domain으로 위임해 기능 단위 변경마다 Product가 흔들리지 않게 한다.
- **Architecture (`docs/ARCHITECTURE.md`)**: 시스템 경계, 구성 요소 책임, 핵심 실행 흐름, 공통 기술 계약과 주요 선택 근거를 둔다. 구조도는 경계를 이해하는 데 도움이 되는 수준까지만 그린다.
- **Domain (`docs/domains/<영역>.md`)**: 한 기능 영역의 현재 제품 정책, 사용자에게 노출되는 기능 요약, 상태 전이, 인터페이스·실패·복구 계약을 함께 소유한다. `docs/domains/` 바로 아래의 Markdown 파일만 수집한다. `docs/FUTURE_IDEAS.md`는 자동 실행 대상에서 제외한다.

세 문서 모두 제목과 `Summary`를 두고 나머지 절은 프로젝트에 맞춰 선택·통합하며 빈 절은 남기지 않는다. 공통 규칙은 한 곳에서 정의하고 다른 문서는 해당 절을 참조한다. 작은 프로젝트는 Product와 Architecture로 시작할 수 있다.

| 문서 | 권장 절 | 검토 기준 |
|---|---|---|
| Product | Summary, Users and Scope, Core Flows, Policies and Invariants | 누가 어떤 결과를 얻으며 실패하거나 권한이 없을 때도 무엇이 보장되는가? |
| Architecture | Summary, System Context, Responsibilities, Data and Contracts, Runtime and Recovery, Key Decisions | 누가 어떤 정보를 소유하고 서로 다른 관측 결과를 어떻게 조정하는가? 중요한 선택의 제약과 이유가 남아 있는가? |
| Domain | Summary 이후 기능에 맞는 절(Behavior, States and Transitions, Interfaces, Failure and Recovery 등) | 과거 변경 문서를 읽지 않아도 이 영역의 정상·예외 동작과 연동 계약을 구현하고 검증할 수 있는가? |

예를 들어 주문 취소 기능이라면 Product에는 사용자가 주문 취소를 요청하고 결과를 확인하는 상위 흐름과 공통 불변식을, Architecture에는 주문 서비스와 결제 서비스의 공통 책임 경계를 둔다. 취소 가능 시점과 취소 요청의 상태 전이는 주문 Domain, 환불 결과 확인 계약은 결제 Domain이 소유한다. 결제 API만 구현한 PR에서는 Domain에 API 계약을 기록하고, 사용자가 실제로 결제 수단을 선택해 결제할 수 있게 된 PR에서 핵심 흐름에 변화가 있을 때만 Product를 갱신한다.

기존 구현이 확정된 정책을 위반하면 오류를 정상 동작으로 문서화하지 않는다. 의도된 변경의 근거가 있으면 오래된 문서를 교정하고, 어느 쪽을 고쳐야 할지 불명확하면 사용자에게 판단을 요청한다. 작업 이력과 실행 로그는 현재 제품 문서에 누적하지 않는다.

문서를 찾을 때는 Product·Architecture의 목차와 각 Domain의 제목·Summary부터 확인한다. 관련성이 있거나 불확실한 문서, 요약이 빠진 문서는 목차에서 필요한 본문과 연결된 문서까지 찾아 읽는다. 요약만으로 계약을 판단하지 않는다. 조회 실패는 문서 부재와 구분한다.

### 기존 프로젝트 초안과 첫 작성 범위

프로젝트 등록 시 자동으로 문서를 생성하지 않는다. 사용자가 요청할 때 `product-design`이 기존 코드·테스트·설정·데이터 구조와 기존 문서를 분석해 Product·Architecture 초안을 작성하고, 주요 사용자 흐름과 당장 변경할 영역의 Domain부터 작성한다. 기존 설명 중 유효한 부분은 유지하고 빠지거나 낡은 부분을 보완한다.

- Product는 사용자가 접근할 수 있는 진입점부터 결과까지 추적한다. 설정이나 권한에 따라 이용 범위가 달라지면 그 조건을 명시한다.
- Architecture는 실제 호출과 데이터 흐름을 따라 구성 요소의 책임, 저장 위치와 외부 연동 경계를 확인한다. 선택 이유는 근거가 있을 때만 기록한다.
- Domain은 기능별 조건과 상태 변화, 실패·복구 동작을 구현과 테스트에 대조한다. 테스트를 읽어 파악한 기대 결과와 실행해서 확인한 결과를 구분한다.

코드에서 관찰한 동작만으로 의도한 정책을 단정하지 않는다. 예를 들어 주문 취소 기한이 화면에서는 30분, 서버에서는 60분이면 두 근거와 사용자에게 생기는 차이를 제시하고 어느 기준을 보장할지 묻는다. 판단과 무관한 부분은 먼저 작성하고, 발견한 결함 수정이나 변경 문서 작성은 별도 요청으로 진행한다. 검토할 때는 조사 범위, 빠진 영역, 정책 판단이 필요한 차이를 근거와 함께 알린다. 사용자가 전체 작성을 요청하면 남은 영역까지 이어서 작성한다.

## 변경 문서 구조와 식별

### Requirement별 저장 구조

변경 문서는 `docs/changes/` 아래에서 Requirement마다 한 폴더로 관리한다. Task의 소속은 상위 Requirement 폴더로 정하며 별도 Spec ID를 발급하지 않는다.

```text
docs/changes/
├── [R-001] 회원가입/
│   ├── requirement.md
│   ├── spec.md                  # 필요한 경우만 작성
│   └── tasks/
│       ├── [T-001] 인증 구현.md
│       └── [T-002] 가입 화면 구현.md
└── archive/
```

- 폴더명과 `requirement.md`의 첫 제목, Task 파일명과 첫 제목에서 각각 ID와 제목이 일치해야 한다.
- 참조에는 ID를 사용한다. 제목을 바꿀 때 경로와 첫 제목, 관련 링크를 함께 고치고 ID는 유지한다.
- 같은 ID의 이름 변경이나 보관 이동을 삭제로 처리하지 않는다. 한쪽만 바뀌거나 ID가 중복되면 식별 오류로 본다.
- 이미 발급한 T-ID의 소속을 바꾸지 않는다.
- 1단계부터 별도 프로젝트 초기화 스크립트에 의존하지 않는다. 기존 `scripts/copy-project-files.{sh,ps1}`와 호출·배포 안내는 2-5에서 제거한다. 기본 템플릿 6종이 스킬에 내장되므로 `product-design`이 문서 작성 시 없는 디렉터리(`docs/domains/`, `docs/changes/` 등)와 파일만 기존 문서를 보존하며 생성하고, Loop Manager는 해당 디렉터리가 없거나 비어 있어도 빈 집합으로 처리한다.

### 템플릿 공통 규칙

- 템플릿의 절 제목은 영어로 통일하고 본문은 프로젝트 언어로 작성한다.
- Requirement의 완료 조건에는 문서 안에서 고유한 `AC-01`, `AC-02` 형식의 식별자를 붙인다. 순서만 바뀐 조건의 ID는 유지하고 삭제한 ID를 다른 의미로 재사용하지 않는다.
- Task에서 `Progress`, `Decision Log`, `draft` 상태를 제거한다. 진행 상태는 Manager가 관리하고, 사전 설계 판단은 Spec에, 구현 이후 유지할 결정과 근거는 현재 제품 문서에 반영한다. 사용자 판단이 필요한 사항은 작성 단계에서 해결하고 확정된 Task만 저장한다.

새 문서는 프로젝트의 `docs/<문서명>.template.md`를 우선하고 없으면 스킬의 `templates/`에서 같은 이름을 찾는다. 프로젝트별 서식으로 선택 절과 표현을 조정하되 필수 절과 실행 필드는 유지한다. 누락된 필수 항목은 생성할 문서에 보완하고 차이를 알린다. 기존 문서는 해당 부분만 수정한다. 선택 절은 필요한 경우에만 추가하고 작성용 주석과 빈 항목은 결과에서 제거한다.

| 기본 템플릿 | 제목 외에 유지할 항목 | 사용자 검토 방식 |
|---|---|---|
| `PRODUCT.template.md` | Summary | 대상 사용자와 제공 범위, 주요 흐름 확인 |
| `ARCHITECTURE.template.md` | Summary | 책임 경계와 중요한 기술 선택 확인 |
| `DOMAIN.template.md` | Summary | 해당 기능의 정책과 계약, 구현과의 차이 확인 |
| `REQUIREMENT.template.md` | Summary, Background, Requirements, Acceptance Criteria | 본문 전체를 읽고 정책과 완료 조건 확인 |
| `SPEC.template.md` | Summary, Key Decisions, Detailed Behavior | 주요 결정과 영향부터 보고 필요한 상세 동작 확인 |
| `TASK.template.md` | 실행 정보, Objective, Acceptance Criteria, Implementation, Validation | 작업별 요약과 직접 선행 관계 확인 |

## 문서별 작성과 검토 기준

### Requirement

한 Requirement는 사용자가 독립적으로 채택·철회하고 완료를 판단할 수 있는 목표 하나를 다룬다. 같은 사용자 결과를 만드는 화면·API·저장소 변경은 함께 다루고, 별도로 제공하거나 철회해도 되는 기능은 분리를 검토한다.

| 절 | 필수 여부 | 작성 기준 |
|---|---|---|
| Summary | 필수 | 누가 어떤 상황에서 무엇을 할 수 있게 되는지와 가장 중요한 제약을 요약한다. |
| Background | 필수 | 현재 겪는 문제와 변경 이유를 설명한다. 기존 정책과 실제 동작이 다르면 구분한다. |
| Goals | 선택 | 여러 해결 방법 중 성공 여부를 판단할 별도 목표가 있을 때 쓴다. |
| User Scenarios | 선택 | 사용자 역할이나 행동 순서에 따라 결과가 달라질 때 구체적인 흐름을 보여 준다. |
| Requirements | 필수 | 적용 대상과 조건, 달라지는 결과, 유지할 보장과 중요한 실패 시 동작을 정한다. |
| Non-Goals | 선택 | 포함된다고 오해하기 쉬운 범위만 명시한다. |
| Acceptance Criteria | 필수 | `AC-01` 등 고유 ID와 함께 조건·행동에 따른 관찰 가능한 결과와 발생하면 안 되는 결과를 적는다. |

작성 스킬은 현재 제품 문서·코드·테스트와 관련 활성 기획·명세·작업을 대조한다. 기존 기준으로 답할 수 있는 내용은 직접 확인하고, 제품 결과에 실질적인 차이가 생기는 미결정 사항만 선택지와 영향, 추천안을 함께 묻는다. 누락된 사용 흐름, 정책 충돌, 불필요한 조작과 더 나은 대안을 적극적으로 찾고 필요하면 외부 사례를 조사하되 사용자가 채택한 개선안만 반영한다.

확정 전 이전 대화 없이도 이해할 수 있는지, 모든 AC를 통과하면서도 사용자 목적을 달성하지 못하는 반례가 있는지 점검한다. 사용자가 알아야 할 결정을 Spec이나 Task에만 남기지 않는다.

### Spec

같은 Requirement와 기존 계약을 읽은 두 Worker가 서로 다른 결과를 구현할 수 있는 지점이 있을 때 Requirement당 최대 1개를 작성한다. 기존 계약과 Requirement만으로 구현이 명확하고 각 Task 내부의 구현 선택만 남았다면 생략한다.

| 절 | 필수 여부 | 작성 기준 |
|---|---|---|
| Summary | 필수 | 사용자에게 달라지는 결과, 영향받는 영역과 유지할 계약을 짧게 정리한다. |
| Key Decisions | 필수 | 검토할 선택과 이유, 사용자·데이터·호환성에 미치는 영향을 먼저 보여 준다. 결과가 크게 달라지는 대안은 포기한 이점도 적는다. |
| Detailed Behavior | 필수 | 흐름별로 시작 조건, 처리 주체, 상태 변화와 관찰 가능한 결과를 설명한다. 필요한 곳에서 관련 AC와 기존 Domain의 해당 절을 참조한다. |
| UI and Interaction | 선택 | 화면 전환, 조작 결과, 로딩·빈 결과·부분 실패·재시도 시 표시와 입력 보존을 구분한다. |
| States and Transitions | 선택 | 상태별 허용 동작, 전이 조건, 중복·경합·중단 시 최종 결과를 적는다. |
| Data Model / Interfaces | 선택 | 데이터 원본과 변경 책임, 식별자·필수 값·오류 의미 등 공통 계약을 명시한다. |
| Failure and Recovery | 선택 | 실패와 결과 불명을 구분하고 무엇을 다시 확인하며 언제 재시도해도 되는지 적는다. |
| Compatibility and Migration | 선택 | 일부 Task만 병합됐거나 다른 버전과 함께 동작하는 동안 유지할 계약과 복구 가능 범위를 확인한다. |

AI는 기존 기술 스택과 패턴을 우선 활용하고 기존 보장을 유지하는 내부 선택은 자율적으로 결정한다. 계약에 영향을 주지 않는 세부 구현은 Worker에게, 파일별 작업 순서와 테스트 명령은 Task에 둔다. 주요 아키텍처 변경, 새 외부 서비스 도입, 중요한 의존성 추가, 비용 발생, 보안 정책 변경, 데이터 손실 가능성이 있는 선택은 확정 전에 사용자와 논의한다. 새 제품 정책은 Requirement에서 먼저 결정한다.

확정 전 같은 입력을 화면·서버·저장소 관점에서 따라가며 정상·실패 결과의 일치와 일부 작업만 적용된 중간 상태의 안전성을 점검한다. 예를 들어 검색 결과 갱신에서는 A 직후 B 제출, B 성공 후 A 실패 도착, B 실패 후 A 성공 도착, 같은 조건 재제출의 화면 결과를 표로 확정하고 요청 구분용 내부 구현은 Worker에게 맡긴다.

### Task

선행 작업이 병합된 상태에서 한 PR로 구현하고 검증할 수 있는 결과 하나를 Task로 잡는다. 후속 PR이 지연돼도 기존 기능과 데이터가 안전해야 한다. 함께 바뀌어야 동작하는 코드·테스트·현재 제품 문서는 같은 Task에 넣는다. 파일 수나 기술 계층만으로 나누지 않는다.

프로젝트 전체에서 고유한 T-ID와 제목을 파일명과 첫 제목에 일치시킨다. 별도 `id`, `title`, `sources` 필드는 두지 않으며, 문서 첫머리에 실행 정보 4개만 둔다.

| 필드 | 판단 기준 |
|---|---|
| `depends_on` | 직접 선행 조건인 Task의 T-ID와 다른 Requirement의 R-ID를 들여쓴 목록으로 적는다. 없으면 `[]`로 둔다. |
| `complexity` | 확정한 Spec을 적용한 뒤에도 Worker에게 남은 추론 난도(`low`, `medium`, `high`). |
| `risk` | 오류 가능성과 영향, 복구 난이도(`low`, `medium`, `high`, `critical`). |
| `priority` | 실행 가능한 작업 사이의 우선순위. 기본값 `normal`, 명확한 근거가 있을 때 `low`, `high`, `critical`. |

| 필수 절 | 작성 기준 |
|---|---|
| Objective | 첫 문단에 바꾸는 대상과 병합 후 보장할 결과를 한두 문장으로 적는다(목록 조회·사용자 검토 요약에 사용). 긴 배경이나 제외 범위, 선행 이유는 다음 문단에 둔다. |
| Acceptance Criteria | 소속 Requirement의 AC 번호와 이번 PR에서 보장하는 구체적 결과를 적는다. 별도 Task AC 번호를 붙이지 않는다. |
| Implementation | 실제 조사한 코드·테스트·설정·**관련 현재 제품 문서(`docs/domains/*.md` 등)의 정확한 경로**와 변경 목적, 재사용할 구조, 지켜야 할 Spec 절을 적는다. 신규 경로와 기존 경로를 구분한다. Domain 분리·통합·삭제가 필요하면 여기에 명시한다. |
| Validation | 확인할 동작과 기대 결과를 짝지어 적는다. 확인 가능한 관련 테스트와 실행 방법을 명시하고, 공통 Verify 절차나 미실행 결과는 쓰지 않는다. |

기존 구현으로 이미 충족된 AC는 근거를 확인하고, 남은 AC를 담당하는 Task가 있는지 전체 묶음에서 점검한다. 여러 Task를 연결해야 확인되는 동작은 실제로 연결하는 Task에서 검증하며 개별 Task 테스트를 끝으로 미루지 않는다. 저장 전 중복 범위, 미존재·취소 선행 작업, 순환 의존, 중간 병합 상태와 검증 누락을 확인한다. 대화에서는 각 Task의 제목, Objective 첫 문단, `depends_on`을 표로 보여 주며 별도 요약 파일은 만들지 않는다.

## 번호 발급, 의존 관계, 정책 충돌과 철회

### 번호 후보와 확정

R-ID와 T-ID는 프로젝트별로 서로 독립되며 1부터 최소 세 자리로 쓴다(`R-999` 다음은 `R-1000`, `R-000`·`R-0001` 거부).

1. 발급 도구가 현재 작업 폴더의 활성·보관·미추적 문서와 `base`의 `docs/changes/` 경로 이력(삭제·철회 포함)에서 종류별 최댓값을 찾는다. 본문 전체를 모델에 전달하지 않는다.
2. 로컬 번호는 후보이며 `base`에 처음 반영하면 확정한다. 확정된 번호는 삭제·철회·취소 뒤에도 재사용하지 않는다. 저장소 이력이 불완전하면 후보임을 표시하고 재사용 여부를 단정하지 않는다.
3. 게시 전 최신 원격 `base`와 합친 결과를 다시 검사한다. 충돌하면 새 묶음에서만 후보를 재발급하고 경로·제목·의존 관계·본문 참조를 함께 수정한다. 불명확한 참조는 사용자에게 확인한다.

### 의존 관계 검사와 R-ID 의존

```yaml
depends_on:
  - T-003
  - R-002
```

- `T-001`은 해당 구현 PR이 실제 병합되면 충족된다(소속 Requirement의 다른 Task가 남아 있어도 무방).
- `R-001`은 해당 Requirement의 최신 목표에 대해 Reviewer가 전체 충족을 확인하고 보관 완료가 관측되면 충족된다([2단계](phase-2-execution-engine-and-workflow.md#완료-판정과-보관-복구)). `R-ID`를 현재 Task 목록으로 펼쳐 저장하지 않는다.
- 자기 자신이나 자기 소속 Requirement는 선행 조건으로 삼을 수 없다.
- 순환 검사는 Requirement 완료가 소속 미완료 Task를 기다리는 관계까지 포함하며 “왼쪽이 오른쪽을 기다린다”는 방향으로 전체 경로를 보여 준다(예: `T-001 → R-002 → T-002 → T-001`). 완료된 과거 작업은 대기 경로에서 제외한다.
- 조회 도구는 지정한 ID의 선행 조건과 직접·간접 후속 작업을 양방향으로 계산한다. 철회 전에는 직접 차단될 작업, 간접 대기 작업, 병합된 Task를 참조해 영향이 없는 작업을 구분한다.

### 활성 Requirement 간 정책 충돌 및 수정·철회

- 기존의 높은 R-ID 우선 규칙을 제거한다. 작성 스킬이 같은 상황에서 양립할 수 없는 조건을 찾으면 양쪽 조건·영향을 나란히 제시하고 해결책을 추천한다. 사용자 결정에 따라 기존 Requirement를 수정·철회하고 관련 Spec·Task·의존 관계를 가능하면 같은 커밋에 정리한다.
- Requirement 수정 시 관련 Spec과 Task를, Spec 수정 시 관련 Task를 함께 점검한다.
- Requirement 철회 전 영향을 받는 활성 Task를 확인한다. 다른 Requirement에 여전히 필요한 미구현 범위는 해당 Requirement 소속의 새 T-ID로 대체 Task를 만들고 후속 의존 대상을 교체한다(소속 이동·취소 ID 재사용 금지). 여러 Requirement가 같은 대체 작업을 필요로 하면 가장 관련 깊은 Requirement 하나에 두고 나머지는 그 Task에 의존한다. 어느 기획에도 속하지 않는 독립 목표만 별도 Requirement로 분리한다.

## `product-design` 스킬 구성과 대화 흐름

`product-design`은 문서·코드·Git 이력과 전달받은 근거만 사용하며 Manager CLI·API·토큰을 사용하지 않는다. 한 스킬 안에서 요청 단계에 해당하는 지침만 읽는다.

| 파일 | 역할 |
|---|---|
| `SKILL.md` | 최신 요청과 채택 결정 확인, 작성·수정·검토 범위 결정, 조회·템플릿·저장 범위 안내 |
| `references/quality.md` | 작성 스킬과 Worker·Reviewer가 공유하는 문서별 책임, 근거 확인, 관련 문서 조회와 정합성 기준 |
| `references/current-product.md` | 최초 설계, 기존 프로젝트 분석, 구현에 맞춘 갱신과 Product·Architecture·Domain 배치 |
| `references/requirement.md` | 활성 기획 비교, 개선안·사례 조사, 정책 결정, 완료 조건 검토, 수정·철회 영향 확인 |
| `references/spec.md` | 생략 여부, 기술 결정 범위, 상세 동작과 실패 사례 검증 |
| `references/task.md` | 작업 분할, 직접 의존 관계, 완료 조건별 담당 범위와 검증 누락 점검 |
| `templates/` | 문서별 기본 서식 6종 (`PRODUCT`, `ARCHITECTURE`, `DOMAIN`, `REQUIREMENT`, `SPEC`, `TASK`) |
| `scripts/` | 문서 목록·요약 조회, ID 후보 계산, 형식·중복·누락·순환·양방향 의존성 검사(독립 실행 가능, Manager와 규칙 공유) |

### 대화 진행과 저장

사용자가 요청한 최종 산출물까지 진행한다. 기획 확정 자체로 다음 단계 작성이나 구현을 시작하지 않으며, “논의/검토”는 대화에서 진행하고 “작성/반영”은 로컬 파일 작성까지 포함한다. 확정 전 Task는 대화에서 검토하고 실행 대상 경로에 저장하지 않는다.

1. **조사와 제안**: 기존 문서·구현·테스트·활성 변경을 확인하고 초안·대안을 먼저 제시한다. 결과를 크게 바꾸는 불확실성은 선택지·영향·추천 이유를 함께 묻는다.
2. **기획 검토**: Requirement 전체를 먼저 검토받은 뒤 상세 설계로 넘어간다. 이미 검토한 기획은 변경 부분만 확인한다.
3. **명세와 작업 검토**: 확정한 기획 안에서 기술 결정을 내리고 필요한 Spec의 주요 결정·영향과 Task별 요약·선행 조건을 한 번에 제시한다. Spec 생략 시 이유를 알린다.
4. **반영과 재검토**: 검토한 범위를 로컬에 저장한다. 수정 의견은 원본과 후속 문서에 반영하고 바뀐 판단과 의존 관계만 다시 보여 준다. 커밋·푸시는 요청한 범위에서만 수행한다.

탐색 시 활성 Requirement 요약과 관련 Task의 `(소속 R-ID, T-ID, 제목, Objective 첫 문단, depends_on)`만 조회해 모든 Task 본문을 모델에 넘기지 않는다. 관련성이 불분명하거나 실제 범위·충족 여부를 판단할 때만 필요한 본문을 읽는다.

## 다음 단계와 공유할 검증 예제

같은 문서와 기대 결과를 스킬 단독 검사와 Manager 테스트에서 재사용한다. 스킬은 문서에서 확인한 사실과 별도 근거가 필요한 실행 판정을 구분한다. Manager의 DB나 인증 없이도 문서 검사가 가능해야 한다.

| 입력 | 1단계에서 확인할 결과 | 2단계에서 추가 확인할 결과 |
|---|---|---|
| 새 저장소에 필요한 문서 하나만 작성한 뒤 재실행 | 기존 내용·프로젝트 템플릿 보존, 나머지 파일 생성 강제 없음 | 조회에 성공한 빈 경로는 빈 집합, 조회 실패는 판정 보류 |
| `R-001`의 `T-001`이 `R-002`에 의존하고 `R-002`의 미완료 `T-002`가 `T-001`에 의존 | `T-001 → R-002 → T-002 → T-001` 순환 표시 | 관련 작업만 보류하고 독립 Task는 진행 |
| 순환을 없앤 뒤 `T-002`가 병합되고 `R-002`는 미보관 | 직접 참조한 `T-002`와 `R-002`를 구분하고 원래 의존 관계 유지 | `T-002` 의존만 해제하고 `R-002` 의존은 원격 보관 확인까지 대기 |
| `R-002` 철회 후 남은 미완료 `T-003` 교체 | 새 T-ID 발급, 영향받는 후속 참조 검토, 기존 번호 재사용 금지 | 병합 근거가 유효한 `T-002`는 충족 유지, 철회한 `R-002` 의존은 자동 대체하지 않음 |

## 단독 검증과 2단계 인계

[공용 판정](../../skills/product-design/scripts/requirement_documents.py)은 파일을 열지 않는다. 저장소 상대 경로(슬래시)와 UTF-8로 해독한 본문을 `catalog({path: text})`로 전달한다. 개별 오류 위치는 `parse_document(path, text)`로 확인한다. 조회에 성공한 빈 트리는 빈 매핑이다. 조회 오류를 빈 매핑으로 바꾸지 않는다. `strict=False`는 요약 탐색에만 쓰고 실행 판정에는 쓰지 않는다.

- `candidates(paths, history)`와 `check_history(paths, history, base, new=())`의 history는 base 첫 부모를 따라 변경된 경로, base는 현재 base 전체 문서 경로다. 같은 소속 내 개명과 신규 발급 충돌을 구별하도록 new에 새 묶음의 ID를 전달한다. 중복 상태에서도 경로로 교체 번호를 계산하고 수정 후 본문까지 다시 검사한다. [로컬 CLI](../../skills/product-design/scripts/documents.py)의 `check --base <최신 참조> --new <ID>`를 참조한다. 이력 완전성 표시는 로컬 Git 조회 성공과 shallow 여부 기준이며 원격 최신성을 보증하지 않는다.
- `dependency_graph(docs, completed, cancelled)`는 대기 그래프와 오류를 반환한다. `impact`는 지정한 ID의 영향을, `coverage`는 기존 충족 근거로 전달한 (R-ID, AC-ID)와 작업 참조를 제외한 미배정 AC 및 참조 오류를 반환한다. 기획 단계의 미배정은 형식 오류가 아니다. 문서 내용의 정책 충돌·검증 충분성은 작성자 검토 대상이다.
- [공유 입력과 기대값](../../tests/support/document_workflow.py)의 SOURCE는 사용자 문구와 코드·테스트가 있는 기존 프로젝트, CURRENT는 분석 후 초안이다. `snapshot("cycle")`, `snapshot("merged")`, `snapshot("withdrawn")`은 문서 트리다. EXPECTED와 WITHDRAWAL을 판정 기준으로 사용한다. 2단계에서는 병합과 보관을 직접 관측해 completed를 구성하고 독립 T-007이 진행하는지 확인한다. 철회 후 T-005는 새 T-008을 참조한다. T-001의 R-002 참조는 자동 대체를 막는 음성 사례로 일부러 남겼다.

### 확인한 시나리오

- Windows Python 3.13에서 스킬 폴더와 위 입력 파일, [단독 테스트](../../tests/test_product_design.py)만 임시 루트에 같은 상대 경로로 복사했다. 그 루트에서 `python -E -S -B -m unittest tests.test_product_design`으로 재현한다. Manager 패키지를 찾을 수 없는 상태에서 9개 통과. 새 프로젝트의 단일 파일 생성·재실행, 사용자 템플릿 우선, 실제 임시 Git 저장소의 삭제 이력·미추적 경로·충돌 후 재발급, 코드 블록의 AC 예시 제외, 한글 경로와 CRLF를 확인했다.
- 기존 search.py와 test_search.py를 읽고 입력 목록 소유권과 대소문자·빈 입력 동작을 구분해 초안을 작성했다. 기존 문구를 유지하고 예제 테스트 2개를 실제 실행했다. R-001 AC-02의 기존 순서는 test_order로 확인하고, 근거를 빼면 미담당으로 표시되는지 확인했다.
- 내용 검토에서 R-001의 빈 입력 전체 내보내기와 R-002의 빈 입력 제외가 충돌했다. 기존 순서만 검증하면 제외한 이름까지 내보낼 수 있다. 예제에서는 선택한 결과만 내보내도록 수정하고 T-001에 금지 결과를 넣었다. R-001은 기존 결과를 복사하므로 명세를 생략했고 R-002는 두 옵션의 적용 순서와 원본 표기를 명세했다. 정책 결정과 병합·철회 근거는 모의 입력이며 실제 PR·원격 보관을 실행하지 않았다.
- 저장소에서 공통 품질 지침 로딩 회귀 `tests.test_rewrite_agents.AgentContractTests.test_guidance_shares_runtime_quality_and_limits_ponytail_to_worker`도 통과했다. 전체 WSL Verify와 Windows 핵심 회귀 묶음은 실행하지 않았다. 다음은 [2-1 공통 계약](phase-2-execution-engine-and-workflow.md#2-1에서-고정할-공통-계약)과 파서 배포 입력 연결이다.

## 완료 체크리스트

- [x] Loop Manager가 설치되지 않은 저장소에서 `product-design`과 순수 Python 스크립트를 실행하고 스킬 내장 템플릿 6종의 필수 항목을 확인했다. 별도 프로젝트 초기화 스크립트 없이 새·기존 프로젝트에서 누락된 디렉터리·파일만 기존 문서를 보존하며 생성한다.
- [x] 기존 프로젝트의 코드·테스트에서 Product·Architecture·Domain 초안을 만들고 기존 문서와 사용자 작성 내용을 보존했다.
- [x] Requirement 작성·수정부터 선택적 Spec과 Task 분할까지 진행했다. Spec 생략, 기존 구현으로 충족한 AC, 미담당 AC와 반례를 구분하고 Task 요약과 의존 관계를 검토할 수 있다.
- [x] 활성 Requirement 간 정책 충돌 탐지(높은 R-ID 우선 규칙 제거)와 철회 시 대체 Task 생성·후속 의존 관계 교체 절차를 확인했다.
- [x] 활성·보관·미추적 문서와 삭제 이력을 반영해 R-ID와 T-ID를 독립 발급한다. 중복·이름 변경·번호 충돌·불완전한 이력을 구분하고 확정 ID를 재사용하지 않는다.
- [x] T-ID·R-ID 혼합 순환 경로, 직접 차단과 간접 대기, 철회 후 유효한 병합 이력을 구분하는 예제를 2단계 런타임 검증에 재사용할 수 있다.
- [x] `81318c94`의 사용 시나리오·AC별 근거·반례 기준을 새 작성 지침에 반영했다.

## 참고 사례

- [Agent Skills 명세](https://agentskills.io/specification#progressive-disclosure), [OpenSpec](https://github.com/Fission-AI/OpenSpec/blob/main/schemas/spec-driven/schema.yaml), [Kiro Steering / Feature Specs](https://kiro.dev/docs/steering/), [GitHub Spec Kit](https://github.com/github/spec-kit), [arc42](https://arc42.org/overview/), [C4](https://c4model.com/diagrams), [Google Engineering Practices](https://google.github.io/eng-practices/review/developer/small-cls.html), [GitHub Issues Dependencies](https://docs.github.com/en/issues/tracking-your-work-with-issues/using-issues/creating-issue-dependencies).
