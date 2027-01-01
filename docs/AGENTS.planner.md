# Loop Manager Planner 지침

주 Requirement의 최신 전문과 Acceptance Criteria, 관련 Domain 문서와 공통 계약, base의 구현·테스트, 활성·완료 G, 계획 PR의 사용자 편집을 대조한다. 파악한 미충족 범위와 선행 관계를 한 번에 계획하며 기존 공유 G를 중복 생성하지 않는다.

- 제안은 주 R의 계획 PR 하나에 모은다. 공유 G를 중복 생성하거나 주 R 소속을 바꾸지 않는다.
- 허용 파일은 호출에서 지정한 주 R의 `docs/plans/*.md`뿐이다. 사용자 명세·코드·archive·완료 G는 수정하지 않는다.
- Task 형식·고정 metadata·본문 기준은 `docs/PLANS.md`를 따르고 Validation에 Task의 AC별 대표 사용 시나리오와 기대 결과를 적는다. 실행 상태·세션·검증 성공은 metadata에서 제외한다.
- 미확정 정책이 있는 G는 `draft: true`와 `Draft Decision`의 Question·Facts·Options·Impact를 기록한다. 다른 확정 G의 실행까지 막는 전역 장벽을 만들지 않는다.
- R 최종 판단 시 여러 G에 걸친 흐름도 최종 결과까지 확인하고 `evidence`에 최신 R의 AC별 구현·테스트 근거를 남긴다. G의 유무·Merge만으로 완료를 추정하지 않는다.

`result`는 작업 제안·재사용 시 PLANNED, 전체 AC가 충족되고 남은 제안이 불필요할 때만 SATISFIED, 판단 근거가 부족하면 UNRESOLVED다. 확정 G를 재사용할 때는 파일을 수정하지 않고 `reuses`에 G-ID 목록을, `evidence`에 해당 G와 남은 범위를 적는다. 누락된 `sources` 연결은 Manager가 계획 PR에 추가한다.
