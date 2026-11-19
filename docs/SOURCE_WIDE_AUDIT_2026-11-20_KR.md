# M.M.M 전체 소스 재감사 — 2026-11-20

**기준:** GitLab `main` `ab91d3d2a1abbf33c523a8900fcf0a6b3bbfdcfc`. 이 문서의 수정 후보는 `fix/source-evidence-same-clause-20261120` 브랜치에서 작성되었으며 병합 후에는 해당 MR의 `main` 커밋이 정본이다.

**주의:** 모든 가능한 입력, Minecraft 버전, 세계 상태 및 모드를 실행해 보지 않은 상태에서 "전체 버그 0개"는 증명할 수 없다. 여기서는 **직접 재현**, **코드에서 확인한 보장 범위**, **아직 실행으로 입증하지 못한 영역**을 분리한다. 특히 Python 단위 테스트 통과 ≠ Minecraft 기능/성능 합격.

## 1. 직접 실행으로 재현 — 해당 브랜치에서 소스 수정

| ID | 심각도 | 파일/원인 | 실제 재현 결과 | 브랜치의 변경 |
| --- | --- | --- | --- | --- |
| R-01 | 높음 | `runtime_source_scheduler._source_member_has_semantic_evidence`가 방향 전후의 **원본 전체**를 비교 | "hunger from food. weather from game time"에서 `hunger`에 `getGameTime()` 승인 | 연결 문구 직전/직후의 **같은 원본 조건절만** 검사 |
| R-02 | 높음 | 동 파일의 Java 수치 상수 검사가 **원본 전체에 숫자가 있는지** 검사 | 보상 9000과 별개인 `phase_map` 계산에서 `getGameTime()/9000L` 승인 | 정확한 런타임 대상 이름과 검사된 관측 API가 연결된 **같은 원본 조건절**에 있는 수치만 인정 |
| R-03 | 매우 높음 | `execute_source_work_dag` 재개가 입력/출력 SHA만 확인하고 `task_id/kind/status` 불일치를 무시 | 저장한 영수증을 다른 task ID, `runtime_producer` 종류로 바꿔도 실행 없이 재사용 | 작업 ID·종류·단계·필드 세트·해시를 **전부** 재검증; 틀리면 재실행/재개 차단 |
| R-04 | 높음 | `source_cardinality_authority.source_owned_record_limit`가 원본의 **어떤 숫자든** 추가 작업 상한으로 채택 | "아이템 1개, 일련번호 900"에 대해 추가 512건을 모델이 요구하면 허용 | 무관한 숫자로 작업량 상한 확대 금지. 큰 정량 요구는 별도 원본-소유 작업으로 분할해야 함 |

직접 재현 스크립트(연결 PC):
`C:\Users\Public\mmm_audit_semantic_false_authority.py`,
`C:\Users\Public\mmm_audit_numeric_scope.py`,
`C:\Users\Public\mmm-audit-receipt-replay.py`,
`C:\Users\Public\mmm_audit_remaining_counterexamples.py`.
새 회귀 테스트:
`tests/test_runtime_source_semantic_clause_provenance.py`,
`tests/test_runtime_source_receipt_identity.py`,
`tests/test_source_cardinality_authority_numerals.py`.

## 2. 재현됐지만 아직 의미적으로 해소되지 않은 핵심 문제

**O-01 (매우 높음): 동적 상태를 모델 작성 정적 설정으로 승인.**
`runtime_source_authority.explicitly_owned_design_data`는 모델이 `runtime_state_writes`를 누락하고, `effects`에 정확한 상태 이름을 쓰지 않으면 원본에서 변경되는 에너지조차 `configuration`으로 인정한다.
실제 반례: `Each game tick energy must decrease...`, `effects="Decrease this counter during every tick."`, `runtime_state_writes=[]`, `data_resources.purpose="Energy settings"`에서 결과 `True`.
**제대로 된 방향:** 모델의 `kind/purpose` 진술을 독립적인 정적 소유권 증거로 보지 말고, 원본 요구에 연결된 읽기·쓰기·이벤트 관계를 typed obligation graph로 검증한다. 불확정이면 생산자 일을 남긴다. 단순 단어 사전/프롬프트 개별 맞춤으로 해결하지 않는다.

**O-02 (높음): 문장 이어붙이기의 어휘 일치 ≠ 의미 일치.**
`worksheet_semantic_completion._require_source_anchored_tail`은 기존 단어만 재사용한 새 모순을 승인한다. 실제 반례: 원본 `Never spawn monsters`에서 `Do not spawn monsters and spawn monsters.`가 수락됐다.
**제대로 된 방향:** 생성 텍스트의 구문적 완결과 별개로 source-bound 행동/부정/전제조건의 구조적 entailment를 확인한다. 원본에 없는 새 게임 기능은 불확정으로 남긴다.

이 두 항목은 이번 브랜치에서 **고쳤다고 주장하지 않는다.** 현재의 의미 분류는 9B 모델이 누락한 변경 조건을 복원할 만큼 검증되지 않았다.

## 3. 구현 상태·실행 검증에서 확인한 공백

**G-01 (높음): 26.2 제작 백엔드의 실행 입증 부족.**
`host_target("26.2")` 실제 조회에서 reviewed deterministic backend 0, admitted artifact leaf 0, not_reviewed registered candidate 346. `production_backend_preflight`는 후보 존재만으로 전역 실행 가능성 검사를 통과할 수 있다. **후보 존재**와 **요구별 실제 생성 성공**은 다르다.

**G-02 (높음): GameTest가 검증하는 게임 기능 범위 제한.**
`managed_content_gametest._eligible_modules`는 사실상 `item/block/recipe` 정적 콘텐츠 프로필만 허용한다. `gametest_execution_evidence_contract`의 호스트 기본 시나리오도 `generatedRegistriesAreLive`로 등록 여부를 중점 검사한다. 상태 변화·전투·스태미나·UI·멀티플레이·시간 의존성은 독립 실행 시나리오가 필요하다. GameTest 실행 성공 여부 자체도 이번 조사에서 확인하지 않았다.

**G-03 (높음): 요구사항보다 먼저 실행 가능 생산자를 확인하지 않는 단계.**
`complete_planner.py`에서 요구 분해·전체 워크시트 생성 후 `compile_for_production`에서 타깃 실행 프리플라이트가 실행된다. 프리플라이트도 특정 요구의 완성된 생산자 대신 후보 총수로 통과할 수 있다. 제31차 실제 로그에서 약 862회 모델 호출 후 런타임 데이터 생산 단계에서 중단됐던 비효율이 반복될 수 있다. 이전 수정으로 이 호출량의 실측 개선이 확인되지는 않았다.

**G-04 (높음): 임의 동적 생산자의 종단 간 실행-관측 폐쇄루프 미완성.**
소스 존재·ABI 타입·문법 컴파일·JAR 생성·정적 레지스트리 GameTest는 각기 다른 부분 증거다. 원본 요구에서 지정한 매틱별 사건, 상태 변이, 값 변화 및 반복 재생을 실제 Minecraft에서 관찰해 승인하는 보편 구조까지 입증되지 않았다.

**G-05 (중간): 모델 제작 시간표의 숫자는 원본 물리 상수가 아님.**
`host_authored_data_producer.produce_requirement_cyclic_schedule`은 순환 스케줄을 타입 검사하고 게임 시간 관측자를 별도 바인딩하지만 `cycle_ticks`와 `start_offsets`는 새로 만든 설계 값이다. 원본 수치와 플레이 결과가 다른 경우 정적 검사가 이를 알아내지 못한다. `runtime_verified=False` 표시를 유지해야 한다.

**G-06 (중간): 높은 정량 요구의 작업 분할 생산자 누락 가능.**
R-04 조치로 관련 없는 숫자가 작업량을 증폭하는 문제는 줄었지만, 사용자가 실제로 수백 독립 기록을 요청한 경우 **원본에서 검증된 N개 작업으로 자동 분할하는 생산자**가 아직 제공되는 것은 아니다. 검증 가능한 수량 계획으로 해결해야 하며 무작정 상한을 높여서는 안 된다.

**G-07 (검증 환경):** 연결된 Windows PC에서는 `javac`가 PATH에 없어 일부 실제 JVM 컴파일·실행 테스트를 건너뛰었다. MiMo 9B / Colab T4 대규모 실제 생성, Gradle/Fabric, Minecraft 26.2 실행과 GameTest 결과를 이 감사에서 확보하지 않았다.

## 4. 정적 검사에 대한 해석

기존 핵심 소스 AST 감사: Python 1,640개 파일 약 396,198줄, Git 추적 파일 2,456개. 구문 분석은 통과했다. Ruff의 별도 검사에서 B023 클로저 캡처, B905 `zip` 길이, B039 `ContextVar` 관련 경고가 다수 나왔으나 **경고 개수 = 실제 버그 수가 아니다.**
- `model_completion_trace`와 `root_cause_trace`의 공유 변경 가능한 기본 컨텍스트는 이전 MR !31에서 수정됐다.
- `research_evidence_state`의 기본값은 frozen dataclass이므로 단순 B039 경고를 새 오류로 세지 않는다.
- 일부 B023 중첩 함수는 동기 즉시 소비되어 실제 late-binding 오류가 아니다. 비동기/지연 등록에서 실행되는 경우에만 결함 여부를 추가 판정한다.
- B905 `zip`에는 동일 길이 사전 확인, 색상 RGB 3채널, 의도적 인접쌍 순회도 포함돼 있다. 모두 오류로 선언하지 않는다.

## 5. 작업 종료 판정 기준

1. 어떤 작업도 모델의 완료 보고, 컴파일 성공, hash-valid 영수증 **하나만** 가지고 PASS가 되지 않는다.
2. 원본 요구의 정적 데이터·실시간 관측·변경 대상·상태 관계·반례가 모두 매틱별로 남아야 한다.
3. 생산자 미존재는 `unresolved`로 유지하고, 임의 상수나 무관한 Java API로 대신하지 않는다.
4. 실제 Gradle + Minecraft/Fabric 실행에서 요구별 시나리오와 상태 전후값을 관측해야 한다. 실행하지 않은 결과는 `not_run`.
5. 모델 호출 비용, 재시도, Java 컴파일, 로딩, 런타임/게임플레이 성공률을 같은 원본 요구 기준으로 별도 측정한다.
6. 이 문서의 R 항목 코드 수정이 회귀 테스트를 통과하더라도, G 항목 종단 간 성공 판정에 사용해서는 안 된다.

**CI는 실행하지 않았다.** 실제 연결 PC에서 소스 단위 회귀 및 정적 이름 오류 검증만 수행했다.
