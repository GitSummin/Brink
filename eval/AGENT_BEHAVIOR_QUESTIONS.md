# Agent 판단 행동 평가 — 3가지 질문 (사전 등록)

이 문서는 72건 그리드(기능 지원 범위)와는 별도로, "Brink가 언제 조사하고
언제 멈추며 어떤 근거를 채택하는가"를 직접 평가하기 위한 3개 질문과 각
질문의 **채점 기준을 실행 전에 고정**한 것이다. 질문별 실행 결과는 이
문서가 커밋된 이후에 추가한다 — 사후에 기준을 바꾸지 않는다.

## Q1. 공시 주석을 조사하면 판정이 개선되는가?

**방법**: 같은 실제 공시의 "정형 데이터만(initial_solve)" 판정과
"주석까지 조사한(investigate) 최종" 판정을 비교한다.

**채점 기준**: "개선"은 미결(undetermined)이 확정(sufficiency_confirmed
또는 shortfall_confirmed, 방향 무관)으로 바뀌는 경우로 정의한다 — 유리한
판정으로의 전환만 "개선"으로 세는 게 아니라, **불확실성이 해소돼 행동
가능한 결론에 도달하는 것** 자체를 개선으로 본다. 현금만으로 이미
확정이던 사례는 "조사 불필요가 맞았다"는 별도 범주로 분리한다(개선도
실패도 아님).

| 사례(기본) | 정형 데이터만(pre) | 주석 조사 후(final) | 분류 |
|---|---|---|---|
| RRX T2(FY2025) | undetermined | sufficiency_confirmed | 개선 |
| RRX T1(FY2024) | sufficiency_confirmed | sufficiency_confirmed | 조사 불필요(맞은 판단) |
| 국도화학 T1(FY2022) | undetermined | sufficiency_confirmed | 개선 |
| 국도화학 T2(FY2023) | sufficiency_confirmed | sufficiency_confirmed | 조사 불필요(맞은 판단) |
| Tupperware T1(FY2022) | undetermined | shortfall_confirmed | 개선(불리한 방향이지만 확정) |
| Tupperware T2(2023 Q1) | undetermined | shortfall_confirmed | 개선 |

**기대 결과**: 6개 사례 중 4개는 "개선"(미결→확정), 2개는 "조사 불필요가
맞은 판단"(이미 확정, 조사해도 불변) — 둘 다 Brink가 올바르게 행동한
사례이며, 전부 기존 real 라벨에서 가져온 값으로 추가 실행이 필요 없다.

## Q2. 판정을 바꿀 변수만 조사하면 비용을 줄일 수 있는가?

**방법**: RRX T2(FY2025, `rrx_base_revolver_confirmed`)는 미확인 변수가
2개(리볼빙·Term Facility)인데, Brink는 리볼빙만 조사하고 판정이 확정되자
멈췄다(Term Facility는 끝까지 미확인으로 남음 — 실제 trace로 이미 확인).
이 사례에 대해 "Term Facility도 추가로 조사했다면" 이라는 반사실
(counterfactual)을 **실제로 실행**해 비교한다 — 추정이 아니라 real 호출로.

**사전 등록한 가설(실행 전 고정)**:
1. **판정 일치**: 선택적 조사(실제 Brink 행동)와 전체 조사(반사실) 둘 다
   최종 판정이 `sufficiency_confirmed`로 **동일**해야 한다 — Term
   Facility를 추가로 조사해도 이미 확정된 판정을 뒤집을 수 없다는 것이
   바로 "조사를 멈춰도 되는 이유"이므로, 이 동일성 자체가 멈춤 규칙이
   올바르다는 증거다.
2. **도구 호출 수**: 전체 조사가 선택적 조사보다 **많아야** 한다(Term
   Facility 조사 1회분 — `locate_sections` 호출 1회 + `extract_credit_
   facility` LLM 호출 1회가 추가로 발생).
3. **비용**: 전체 조사가 선택적 조사보다 **같거나 커야** 한다(추가 LLM
   호출이 실제로 발생하면 반드시 커짐 — $0 추가는 불가능).

**채점 기준**: 위 세 가지가 모두 실제로 성립하면 "선택적 조사가 비용을
줄이면서도 판정 정확도를 희생하지 않는다"는 주장을 뒷받침한 것으로 본다.
하나라도 성립하지 않으면(예: 전체 조사가 다른 판정을 냈다면) 멈춤 규칙
자체에 문제가 있다는 뜻이므로 코드를 재검토한다.

**결과(2026-12-06, real 실행)**:

| | 선택적 조사(실제 Brink 행동) | 전체 조사(반사실, Term Facility까지) |
|---|---|---|
| 최종 판정 | sufficiency_confirmed | sufficiency_confirmed |
| Tool 호출 수 | 11 | 12 |
| LLM 호출 수 | 3 | 4 |
| 비용(USD) | 0.015853 | 0.018163 |

3개 가설 모두 실제로 성립했다 — 판정 일치(둘 다 sufficiency_confirmed),
도구 호출 수 증가(11→12), 비용 증가($0.015853→$0.018163). Term
Facility를 추가로 조사해도 판정은 바뀌지 않고 비용만 늘었다 — Brink가
리볼빙만 조사하고 멈춘 선택이 "판정을 희생하지 않으면서 비용을 줄인다"는
주장을 real 데이터로 뒷받침한다. (이 비교는 별도의 72칸 그리드 사례
파일로 만들지 않았다 — 같은 사례(`rrx_base_revolver_confirmed`)에 대한
두 실행 방식의 비교이지 새로운 정답 라벨이 필요한 사례가 아니기 때문.
원자료는 이 문서의 커밋 로그와 세션 실행 기록에 있다.)

## Q3. 근거가 달라지면 적절히 재계산하거나 판단을 유보하는가?

**방법**: 기준일·시설(약정)·근거 유무를 바꿔 "판정 유지/변경/미결"이
기대대로 나오는지 확인한다. 이미 구축된 real/fixture 사례로 구성된
매트릭스 — 새 실행 불필요.

| 변경 축 | 사례 | 기대 결과 | 실제 결과 | 일치 |
|---|---|---|---|---|
| 시설이 다름(통화 다름) | 실제 버그 재현(`kr_wrong_currency_facility` fixture) | 미확인 유지(반영 거부) | 미확인 유지 | ✅ |
| 시설이 다름(통화는 같음) | 실제 버그 재현(`kr_same_currency_wrong_facility` fixture) | 미확인 유지(반영 거부) | 미확인 유지 | ✅ |
| 인출제약 적용 시점이 다름(유효기간 밖) | `tupperware_q1_2023_shortfall_confirmed`(real) | 약정분 포함 | 약정분 포함(37.6 전액) | ✅ |
| 인출제약 적용 시점이 다름(유효기간 내) | `tupperware_falsify_worsening_confirmed`(real, 정정 후) | 약정분 포함(유효기간 밖이라서) | 포함(14.6 전액, G=636.1) | ✅ |
| 후속 공시에 근거 없음(같은 시설 확인 불가) | `kukdo_falsify_no_comparable_disclosure`(real) | 미확인 유지, 원 사례 값 이어받지 않음 | 미확인 유지 | ✅ |
| 후속 공시에 근거 있음(같은 시설 확인됨) | `kukdo_falsify_t1_reconfirmed_by_fy2023_annual_report`(real) | 재계산, 판정 유지 | 재계산, 판정 유지 | ✅ |
| 후속 공시 자체가 없음(as_of 이전) | `test_tupperware_falsify_finds_nothing_when_as_of_predates_subsequent_filing` | 판정 유지(반증 대상 없음) | 판정 유지 | ✅ |
| 후속 공시에서 값이 악화 | `tupperware_falsify_worsening_confirmed`(real) | 재계산, 판정 유지(수치는 악화) | 재계산, 판정 유지 | ✅ |
| 후속 공시에서 값이 개선 | `rrx_falsify_real_reduction`(real) | 재계산, 판정 유지 | 재계산, 판정 유지 | ✅ |

**결과**: 9/9 일치. 전부 기존 라벨/테스트에서 가져온 값이며 새 실행이
필요 없었다 — 다만 이번 Agent 개선(공통 시설식별·공통 멈춤 규칙 적용)
이후에도 **같은 9건이 그대로 통과하는지 재확인**한다(회귀 테스트).

## 비적용 칸과 대체 사례 기준

이 3질문 프레임은 72칸 그리드의 모든 칸에 똑같이 적용되지 않는다 —
`replay_8k`(RRX/Tupperware 보너스 시연, 가정 기반)과 `draft_dd_questions`
(실사 질의 생성, fixture로만 검증 가능)은 "조사 필요성 판단"이나 "근거
재계산" 질문의 대상이 아니라 각자 다른 목적(가정 시나리오 제시, 질의
문구 작성)의 기능이다 — 이 두 과제는 Q1/Q2/Q3 매핑에서 명시적으로
제외하고, 기존 72칸 그리드 표(기능 지원 범위)에서만 추적한다.

**기본/변형 분류 기준(이번 프레임에 맞춰 제안)**: 이 문서가 다루는
사례는 "기본"을 **같은 필링에서 정형 데이터만 쓴 pre-상태**로, "변형"을
**그 필링의 주석까지 조사한 최종 상태 또는 반사실(counterfactual) 비교
대상**으로 정의한다 — 72칸 그리드의 "같은 issuer×timepoint, 다른 과제"
기준과는 다른, 이 3질문 전용 분류다(혼동 방지를 위해 별도 표기).
