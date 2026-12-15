# 정답셋(eval/cases/) 현황

## 등록 현황과 목표 분모

기획서가 예정한 "기본 36건(3사×2시점×6과제) + 변형 36건 = 72건" 중
**정식 그리드로 완성된 건수는 33건**입니다(1차 9건 + 2차 확장 6건 + 3차
2건 + 4차 1건(Tupperware falsify) + 5차 1건(국도화학 falsify) + 6차 1건
(Tupperware 8-K 재생) + 7차 1건(Tupperware 준부채 — 올바르게 미반영) +
8차 2건(국도화학·Tupperware의 draft_dd_questions fixture 변형) + 9차 1건
(국도화학 T1-anchored falsify_conclusion) + 10차 1건(Tupperware 2번째
real 시점, 2023 Q1 10-Q) + 11차 3건(Tupperware T1 initial_solve·
Tupperware T2 sweep_debt_like·RRX T1(FY2024) sweep_debt_like) + 12차
2건(RRX T1 falsify_conclusion·Tupperware T2 draft_dd_questions) + 13차
1건(국도화학 FY2022 지급보증 사례) + 이번 14차 1건(**국도화학 FY2023
지급보증 사례** — 같은 `sweep_debt_like`/`guarantee_review` 로직을
다른 실제 공시로 2차 검증, 아래 참고). 실행 가능(`verified_via:
real_call`) 건수는 **26건**입니다. 사례 ID 전체 목록과 검산완료/
실행가능/블라인드대조 3분류는 아래 "사례 ID 전체 목록" 절 참고.

**이번 14차에서 추가로 완료한 것**: 13차에서 "국도화학용 sweep_debt_
like 파이프라인 함수 없음"이라 기록했던 한계를 실제로 해소했다 —
`app/orchestration/case_pipeline_kr.py`에 `guarantee_review` 단계를
구현해(지분율을 코드로 직접 파싱, LLM 호출 없음) 13차의 FY2022 사례와
완전히 같은 수치(G_max=-19,633.638762)를 코드로 재현했고, FY2023의
**다른** 실제 지급보증 공시(7건, 금액도 다름)에도 같은 로직을 real
OpenDART 호출로 적용해 올바르게 처리함을 확인했다. 이제 국도화학
T1·T2의 sweep_debt_like 칸 둘 다 ✅다 — 더 이상 "기능 개발 필요" 칸이
없다.

`eval/cases/`는 Phase 0 스캐폴딩 이후 비어 있었고, 이번 Phase 5에서 처음
채웠습니다. 전부 가짜 라벨이 아니라 실제 SEC EDGAR/OpenDART 호출(또는
명시적으로 라벨된 fixture/합성 시나리오)로 검증한 숫자입니다.

| 구분 | 목표 | 라벨 확정(`confirmed`) | 추가 검토 필요 |
|---|---|---|---|
| 기본(`variant_of: null`) | 36 | **7** | 29 |
| 변형(`variant_of` 있음) | 36 | **26** | 10 |
| **합계** | **72** | **33** | **39** |

**"남은 39건"을 사유별로 그대로 읽으면 안 되는 이유(중요)**: 기본
29건 부족 중 **24건은 실제 공백이 아니다** — `falsify_conclusion`/
`sweep_debt_like`/`draft_dd_questions`/`replay_8k`는 과제 자체가
"어떤 issuer×시점의 이미 확정된 기본 사실(D·현금·가용액)을 다시
조사·반증·점검하는 후속 과제"라서, 독립된 `variant_of: null` 기본이
**있을 필요가 없다**(6개 issuer×시점 × 4개 후속과제=24칸). 또 4건은
"기본"이 `initial_solve`/`investigate` 중 어느 한쪽에 몰려 있을 뿐 —
반대쪽은 같은 실행의 trace를 재사용한 변형으로 처리됐을 뿐 데이터
자체는 똑같이 real이다(국도화학 T1 investigate, 국도화학 T2
initial_solve, Tupperware T1·T2 initial_solve). 진짜 공백은
**1건**(RRX T1 investigate, 아래 36칸 그리드의 🔴)뿐이다. 변형 10건
부족도 비슷하게 대부분 "⬜ 비적용 칸(4칸×최대 2슬롯)"과 "🔴 real
데이터 영구 부족 칸(3칸×최대 2슬롯)"에서 나온다. **결론: "40 (또는
39)건 부족"이라는 숫자를 그대로 발표자료에 쓰면 실제보다 훨씬 큰
공백으로 보인다 — 실제 공백은 아래 36칸 그리드의 4칸(🔴)뿐이고,
나머지는 집계 방식(기본/변형 각 36건 목표)의 산물이다.** 36칸 그리드
자체(기능 지원 범위 표)와 그 아래 "사례 ID 전체 목록"·"72건 그리드
공백 재분류" 절이 실제 공백의 정확한 근거다.

**발행사**: 기획서는 3개사를 전제했고, 이번 확장으로 **3개사 모두 확보**
했습니다 — RRX(미국), 국도화학(국내), **Tupperware Brands(미국, 신규)**.
Tupperware는 실제 회계상 부도 위험(2022 10-K에서 "substantial doubt about
its ability to continue as a going concern" 명시, 2024년 9월 실제 Chapter 11
신청)이 있던 발행사로, **정답셋 최초의 real 부족확정(shortfall_confirmed)
사례**를 제공합니다.

## 재검산 결과 (기존 9건)

기존 9건을 D=현금-Σ자원 공식으로 전부 재계산하고, 핵심 사례의 원문도
다시 열어 대조했습니다 — **9건 모두 숫자·판정 불일치 없음**. 재검산 중
발견한 설계 메모(버그 아님, 명시적 범위 결정): 국도화학의 "단기차입금"
(운영성 단기차입, 통상 롤오버되는 성격)은 D에 포함하지 않습니다 —
미국 쪽이 `LongTermDebtMaturitiesRepaymentsOfPrincipalInNextTwelveMonths`
(장기부채의 만기 스케줄만 포착하고 상업어음·단기 운영자금은 제외)를 쓰는
것과 동일한 범위 설계입니다. FY2023/FY2022 모두 단기차입금이 D보다 훨씬
커서(FY2023: 329,645.7백만원) 이 경계가 실제로 영향을 주는 수치임을
확인했습니다 — 신용분석 관점에서 재논의 여지가 있는 지점으로 기록합니다.

## 신규 6건

| case_id | 발행사 | task | 기대 판정 | 검증 |
|---|---|---|---|---|
| `kukdo_fy2022_pre_investigation_undetermined` | 국도화학 | initial_solve | **undetermined** | 실제 OpenDART |
| `kukdo_fy2022_investigated_confirmed` | 국도화학 | investigate | sufficiency_confirmed | 실제 OpenDART |
| `kukdo_fy2022_synthetic_shortfall_stress` | 국도화학 | investigate | shortfall_confirmed | **synthetic**(⚠ 실제 공시 아님) |
| `tupperware_fy2022_shortfall_confirmed` | **Tupperware(신규 3번째 발행사)** | investigate | **shortfall_confirmed** | 실제 EDGAR, 실제 파이프라인 재현(2026-12-05 수정, 아래 참고) |
| `rrx_fy2024_initial_solve_confirmed` | RRX | initial_solve | sufficiency_confirmed | 실제 EDGAR |
| `rrx_draft_dd_question_evidence_withheld` | RRX | draft_dd_questions | undetermined | fixture(근거 인위적 차단) |

이번 확장으로 **부족확정 1건(real), 미결 2건(real 1 + fixture 1) 추가** —
"현재 대표 사례가 모두 충족확정"이던 문제를 보강했습니다. 2분류
(real/synthetic) 전체 분포는 `eval/run_pilot.py` 출력 참고.

## Tupperware 온보딩의 아키텍처 한계 — 이 케이스는 해소, 일반 한계는 남음

Tupperware는 RRX가 쓰는 XBRL 태그(`LongTermDebtMaturitiesRepaymentsOfPrincipalInNextTwelveMonths`/
`LongTermDebtCurrent`)가 아예 없고 `DebtCurrent`라는 다른 태그를 씁니다 —
발행사마다 태그명이 다를 수 있다는 실증(국도화학의 계정명 우선순위
리스트와 같은 종류의 문제). `app/orchestration/graph.py`/
`case_pipeline_kr.py`는 발행사별로 하드코딩된 미확인 자원 목록을 쓰고
있어, 이 발행사를 그 두 모듈로 그대로 흘려보낼 수는 없습니다.

**이번에 해소한 것**: 국도화학·8-K 재생과 같은 "발행사별 curated 전용
모듈" 패턴으로 `app/orchestration/case_pipeline_tup.py`를 새로 만들어, 이
케이스 하나는 **실제 코드 파이프라인으로 재현**합니다(XBRL 태그 조회 +
원문 정규식 조사 + solve_bounds, LLM 호출 없음). 이 과정에서 원문 재검산
으로 기존 라벨의 오류도 발견·수정했습니다 — XBRL
`LineOfCreditFacilityRemainingBorrowingCapacity`=$120.1M 전액을 가용자원으로
썼던 게 틀렸고, 원문이 그중 $106.3M(약정)은 코베넌트 위반으로 인출 불가라고
직접 명시해 비약정 $13.8M만 반영해야 함(G=479.6 → **585.9**로 수정,
판정은 부족확정 그대로). 상세는 해당 케이스 YAML의 notes 참고.

**아직 남은 일반 한계**: graph.py/case_pipeline_kr.py 자체가 여러 발행사를
공통으로 처리하도록 일반화되지는 않았습니다 — 발행사가 늘어날 때마다
전용 모듈을 새로 만드는 현재 방식은 1~3곳 규모에서는 작동하지만, 본격적인
다중발행사 확장(52개사 등)에는 하드코딩 일반화가 선행돼야 합니다.

## 파일럿 실행

`PYTHONPATH=. .venv/bin/python -m eval.run_pilot` — 정답셋 전체(현재
23건)에 채점 로직을 실제로 돌려 4분류·오확정률·원문연결률·누락부채
탐지율을 계산하고, real/synthetic(`_SYNTHETIC_CASE_IDS`, 현재 4건)을
분리해서 보고합니다. `eval/run_blind_pilot.py`는 그중 `verified_via:
real_call`인 사례만 실제로 재실행(블라인드)해 독립 검증합니다. 대조
결과의 성격과 분모는 [VERIFICATION.md](../../VERIFICATION.md) §4 참고.

## 스키마

각 파일 필드: `case_id`, `issuer`, `market`, `as_of`, `tau`, `task`,
`variant_of`(원본 케이스 ID 또는 null), `label_status`(confirmed |
needs_review), `verified_via`(real_call | fixture | synthetic_stress_test |
both), `expected_verdict`, `expected_g_min`/`expected_g_max`,
`inputs`(d_value, cash_value, resolved/unresolved 자원), `evidence`(공시
접수번호·형식·접수일·**기준일**·근거 요약 리스트), `notes`.

## 기본 36건 그리드(3사 × 2시점 × 6과제) 매핑 — 2026-12-05

6과제는 이 프로젝트가 실제로 구현한 단위다: `initial_solve`·`investigate`·
`falsify_conclusion`·`sweep_debt_like`·`draft_dd_questions`·`replay_8k`.
기존 15건을 이 그리드에 매핑하면 **"과제별 커버리지는 넓지만 엄밀한
그리드는 아니다"보다 더 근본적인 사실**이 드러난다 — 6과제 전부를
구현한 발행사는 **RRX뿐**이다. `app/orchestration/case_pipeline_kr.py`·
`case_pipeline_tup.py`는 `investigate` 동치 경로 하나만 있고,
`falsify_conclusion`/`sweep_debt_like`/`draft_dd_questions`/`replay_8k`에
해당하는 함수가 **코드 자체에 없다**. 따라서 이 셀들은 "라벨만 쓰면 되는
빈칸"이 아니라 "먼저 기능을 만들어야 하는 빈칸"이다 — 아래 표에서 구분.

| 발행사×시점 | initial_solve | investigate | falsify_conclusion | sweep_debt_like | draft_dd_questions | replay_8k |
|---|---|---|---|---|---|---|
| RRX T1(FY2024) | ✅ `rrx_fy2024_initial_solve_confirmed` | 🔴 real 데이터 영구 부족(현금이 D를 이미 압도해 조사 자체가 트리거되지 않음 — 아래 참고) | ✅ `rrx_falsify_t1_reconfirmed_by_fy2025_10k`(기존 공통 함수 직접 재호출 — 아래 참고) | ✅ `rrx_fy2024_quasi_debt_included`($41.0M, FY2025의 $42.0M와 롤포워드로 연결 — 아래 참고) | ⬜ N/A(현금만으로 이미 D 압도 — breakeven이 음수라 fixture로도 구조적으로 불가, 아래 참고) | ⬜ N/A(이 시점엔 적용 안 됨) |
| RRX T2(FY2025) | ✅ `rrx_base_pre_investigation_undetermined` | ✅ `rrx_base_revolver_confirmed` | ✅ `rrx_falsify_real_reduction` | ✅ `rrx_quasi_debt_included` | 🟨 변형만 있음(fixture로 증거 인위 차단) | ✅ `rrx_8k_replay_before`(+변형 2건) |
| 국도화학 T1(FY2022) | ✅ `kukdo_fy2022_pre_investigation_undetermined` | 🟨 변형만 있음(`investigated_confirmed`가 variant_of) | ✅ `kukdo_falsify_t1_reconfirmed_by_fy2023_annual_report`(기존 함수를 T1 anchor로 재호출 — 아래 참고) | ✅ `kukdo_fy2022_sweep_debt_like_guarantee_excluded`(지급보증 10건 탐지, 전액 미반영 확정 — 아래 참고) | 🟨 변형만 있음(`kukdo_draft_dd_question_evidence_withheld`, fixture — 범용 함수 직접 재사용) | 🔴 real 데이터 영구 부족(수시공시 자체가 없음 — 아래 참고) |
| 국도화학 T2(FY2023) | ✅ `kukdo_base_pre_investigation_confirmed` | ✅ `kukdo_base_credit_line_confirmed` | ✅ `kukdo_falsify_no_comparable_disclosure`(OpenDART 쪽 병렬 공통 함수) | ✅ `kukdo_fy2023_sweep_debt_like_guarantee_excluded`(지급보증 7건 탐지, 전액 미반영 확정 — FY2022와 다른 실제 공시, 아래 참고) | ⬜ N/A(현금만으로 이미 D 압도 — breakeven이 음수라 fixture로도 구조적으로 불가, 아래 참고) | 🔴 real 데이터 영구 부족(수시공시 자체가 없음 — 아래 참고) |
| Tupperware T1(FY2022) | ✅ `tupperware_fy2022_pre_investigation_undetermined`(최저비용, 같은 실행 재사용) | ✅ `tupperware_fy2022_shortfall_confirmed` | ✅ `tupperware_falsify_worsening_confirmed`(공통 함수 재사용, G=636.1로 정정 — 아래 참고) | ✅ `tupperware_quasi_debt_absent_confirmed`(공통 함수 재사용, 올바르게 미반영) | 🟨 변형만 있음(`tupperware_draft_dd_question_evidence_withheld`, fixture — 범용 함수 직접 재사용) | ✅ `tupperware_8k_replay_restructuring`(공통 함수 재사용, G 미계산) |
| Tupperware T2(2023 Q1) | ✅ `tupperware_q1_2023_pre_investigation_undetermined`(최저비용, 같은 실행 재사용) | ✅ `tupperware_q1_2023_shortfall_confirmed`(아래 "FY2022 vs Q1 비교" 참고) | 🔴 real 데이터 없음(2024-03-29 이후 10-Q·10-K 자체가 없음 — 실제 조회로 확인, 2024-09 Chapter 11로 정기보고 종료) | ✅ `tupperware_q1_2023_quasi_debt_absent_confirmed`(T1과 동일 결론, 다른 real 시점으로 재확인) | ✅ `tupperware_q1_2023_draft_dd_question_evidence_withheld`(fixture — D>현금이라 breakeven이 양수, 아래 참고) | ⬜ N/A(8-K가 이 시점 뒤에 있음, 이미 별도 재생으로 다룸) |

범례(위 표를 셀 단위로 직접 센 값, 6행×6열=36칸): ✅ 실제 base/변형
케이스 있음(24칸, 그중 3칸은 trace 재사용 최저비용) · 🟨 변형으로만
채워짐, 독립 base 없음(4칸) · 🔴 해당 발행사 파이프라인에 그 기능
자체가 없거나 real 데이터가 영구적으로 없음(4칸 — RRX T1 investigate 1칸
+ 국도화학 T1·T2 replay_8k 2칸 + Tupperware T2 falsify_conclusion 1칸,
아래 "72건 그리드 공백 재분류" 절 참고) · ⬜ 비적용(4칸 — RRX T1·
Tupperware T2의 replay_8k 2칸 + RRX T1·국도화학 T2의 draft_dd_questions
2칸 — 후자는 현금만으로 이미 D를 압도해 손익분기가 음수라 fixture로도
구조적으로 성립하지 않음, 아래 참고). 24+4+4+4=36.
남은 4칸은 전부 real 데이터가 영구적으로 없는 칸이다(RRX T1 investigate,
Tupperware T2 falsify_conclusion, 국도화학 T1·T2 replay_8k — 2026-12-06
실제 OpenDART 조회로 수시공시 자체가 없음을 확인). 국도화학의 지급보증
(sweep_debt_like)은 T1(FY2022)·T2(FY2023) **둘 다 실제로 착수해
완료**했다 — 서로 다른 실제 공시(지급보증 건수·금액이 전부 다름)를
같은 코드(`guarantee_review` 단계)가 둘 다 지분율 기준으로 올바르게
미반영 확정함을 real OpenDART 호출로 확인했다 — 아래 참고.

**우선순위(요청하신 대로 부족·미결·판정전환 사례부터)**:
1. ~~(최저비용) 🟢 2건~~ — **완료**: `rrx_base_pre_investigation_undetermined`,
   `kukdo_base_pre_investigation_confirmed` 추가(기존 실행의 trace 값만
   재사용, 신규 실행 없음).
2. ~~Tupperware falsify_conclusion~~ — **완료**: RRX의 graph.py와 **완전히
   같은 공통 함수**(`find_latest_subsequent_filing`)를 그대로 재사용해
   `tupperware_falsify_worsening_confirmed` 추가(real, 실제 Q3 2023 10-Q —
   D 709.8→773.4 악화, G 585.9→649.7, 판정은 shortfall_confirmed 유지 —
   "반증=악화 재확인" 패턴). 위 표에 반영됨 — 18/72건.
3. ~~국도화학 falsify_conclusion~~ — **완료**: EDGAR용
   `find_latest_subsequent_filing`과 같은 계약의 OpenDART 쪽 병렬 구현
   `find_latest_subsequent_disclosure`를 신설(`app/orchestration/
   falsify.py`, 같은 파일)해 연결. 실제 후속 분기보고서(2026.09)로 실행한
   결과 D·현금은 갱신되지만 그 공시엔 추적 대상(원화대출한도)이 아예
   없어 미확인으로 남는 real 사례(`kukdo_falsify_no_comparable_disclosure`)
   — 이 과정에서 LLM 폴백이 통화가 다른 약정(USD 수출보험계약)을 잘못
   집어 오는 실제 버그를 발견해 통화 검증을 추가로 수정했다. 위 표에
   반영됨 — 19/72건.
4. ~~Tupperware replay_8k~~ — **완료**: 실제 Debt Restructuring Agreement
   8-K(2023-08-03 접수)를 재생. 접수 전 마지막 정기공시(2022 Q3 10-Q)
   대비 약정 한도 $131.3M→$38.4M(약 70% 축소), 즉시 가용액 $135.3M(제약
   없음)→$21.0M(원문이 직접 명시). 다만 이 8-K 시점의 D·현금은 재구성할
   수 없어(2023 Q1·Q2 10-Q 지연 접수) **G는 계산하지 않고** 조건 변화만
   비교, 부족한 입력을 라벨에 명시(`tupperware_8k_replay_restructuring`,
   expected_verdict=undetermined). 이 과정에서 "신규 약정 한도"와 "즉시
   가용액"이 이 8-K의 서로 다른 섹션(Item 1.01 vs Introduction)에 2,600자
   이상 떨어져 있어 LLM 윈도우 추출이 가용액을 놓치는 실제 버그를 발견 —
   Introduction의 고정 문구를 정규식으로 별도 추출하도록 수정. 위 표에
   반영됨 — 20/72건.
5. ~~Tupperware sweep_debt_like~~ — **완료**: RRX와 **완전히 같은 공통
   함수**(`sweep_debt_like`, app/orchestration/graph.py — 발행사 비특정
   generic 함수)를 실제 Tupperware FY2022 10-K에 그대로 재사용해
   `tupperware_quasi_debt_absent_confirmed` 추가(real). RRX(실제 공급망금융
   프로그램 있음, $42.0M 반영)와 짝을 이루는 "근거를 검토한 뒤 올바르게
   미반영"(ASU 2022-04 소개 문단만 있고 실제 프로그램·금액 없음) 사례다.
   이 과정에서 실제 버그 발견: 기존 top_k=1 BM25 검색이 RRX에서는 우연히
   실제 공시 문단을 1위로 찾았지만, Tupperware의 같은 10-K에서는 무관한
   "General Risk Factors" 서술이 근소하게 1위를 차지하고 실제 ASU 2022-04
   문단은 2위로 밀렸다 — 최종 판정(미반영)은 결과적으로 맞았어도 근거로
   인용되는 스팬이 무관한 문단이 되는 문제였다. top_k를 3으로 올리고 상위
   후보들을 겹치지 않게 이어붙여 한 번의 LLM 호출로 넘기도록 수정(기존
   RRX 테스트 26건 전부 통과 확인). 위 표에 반영됨 — 21/72건.
6. ~~국도화학·Tupperware draft_dd_questions~~ — **완료**:
   `draft_dd_question_node`(app/orchestration/graph.py) 자체는
   `_UNKNOWN_BY_NAME`(RRX 전용 2-자원 딕셔너리)을 조회해 그대로 재사용할 수
   없지만, 그 노드가 내부에서 쓰는 두 범용 함수(`compute_breakeven`,
   `app/orchestration/dd_questions.py`의 `draft_dd_question`)는 발행사
   비특정이다 — `sweep_debt_like` 직접 재사용과 같은 패턴으로 두 함수를
   국도화학·Tupperware 실제 D·현금에 직접 호출해 각각 real Claude(sonnet-5)
   호출로 문구를 검증(`kukdo_draft_dd_question_evidence_withheld`,
   `tupperware_draft_dd_question_evidence_withheld`, 둘 다 RRX와 같은
   "근거 인위적 차단" fixture 원칙). 두 발행사 모두 미확인 자원이 1개뿐이라
   "아니오"가 바로 부족확정으로 귀결되는 분기(RRX의 2-자원 사례와 반대
   분기)를 이번 정답셋에 처음 real 조합으로 추가했다. 위 표에 반영됨 —
   23/72건.
7. ~~국도화학 T1 falsify_conclusion~~ — **완료, 다만 경로는 좁다**:
   `run_case_kr_falsify`는 `case_result`만 받는 범용 함수라 T1(FY2022)
   base case에도 새 코드 없이 그대로 재호출할 수 있다. 실제로 재현해보니
   as_of="오늘"로 두면 T1 anchor든 T2 anchor든 `find_latest_subsequent_
   disclosure`가 "as_of 이전 가장 최근 공시" **단 하나**로 수렴해 T2의
   기존 falsify(`kukdo_falsify_no_comparable_disclosure`)와 완전히 같은
   결과가 나온다(중복, 별도 케이스로 추가하지 않음). as_of를 T2 자신의
   사업보고서 접수 직후(2024-04-01)로 좁히자 비로소 T1 anchor가 T2의
   사업보고서 자체를 "후속 공시"로 찾는, 진짜로 별개인 real 결과가 나왔다
   — "T1의 결론이 1년 뒤 다음 연차보고서로도 재확인되는가"를 검증하는
   사례(`kukdo_falsify_t1_reconfirmed_by_fy2023_annual_report`). 결과
   수치는 `kukdo_base_credit_line_confirmed`(처음부터 새로 실행한 같은
   공시)와 완전히 일치해 두 코드 경로의 교차검증도 겸한다. 위 표에
   반영됨 — 24/72건.
8. ~~Tupperware T1 initial_solve / Tupperware T2 sweep_debt_like / RRX T1
   sweep_debt_like~~ — **완료**: 평가 보고서 작성 중 그리드를 셀 단위로
   다시 훑어보며 뒤늦게 채웠다.
   - `tupperware_fy2022_pre_investigation_undetermined`(최저비용, 같은
     실행의 ingest 단계 trace 재사용 — 기존에 "라벨만 필요"로 방치돼
     있던 걸 발견).
   - `tupperware_q1_2023_quasi_debt_absent_confirmed`(T1과 같은 결론을
     다른 real 시점에서 재확인 — Q1 2023 10-Q에도 같은 ASU 2022-04
     보일러플레이트만 있고 실제 프로그램 없음).
   - `rrx_fy2024_quasi_debt_included` — **이전 보고의 오류 수정**: RRX
     T1(FY2024) 10-K도 실제 공급망금융 프로그램을 공시한다(기말
     $41.0M) — FY2025 10-K의 기초($41.0M)와 정확히 이어진다(두 케이스를
     독립적으로 만들었는데 롤포워드가 우연히 맞아 교차검증이 됨). "RRX의
     남은 4칸은 공시 근거 부족"이라고 뭉뚱그렸던 이전 보고가 틀렸다 —
     sweep_debt_like는 real 데이터로 채워졌다. 위 표에 반영됨 —
     29/72건.
9. 남은 10칸의 재분류는 아래 "72건 그리드 공백 재분류" 절 참고.
10. draft_dd_questions는 **구조적으로 real 사례를 찾기 어렵다** —
    연차보고서는 법적으로 신용시설 조건을 공시해야 해서 "공개 근거가
    실제로 없는" 상황이 드물다. 이제 RRX·국도화학·Tupperware **세
    발행사 모두**에서 fixture 변형으로 검증했고(위 6번 항목), real 공시
    결과와는 분리해서 보고한다(`eval/run_pilot.py`의 `_SYNTHETIC_CASE_IDS`
    — 아래 "준부채/실사질의 과제의 구조적 제약" 절 참고).
11. ~~Tupperware T2(2번째 시점)~~ — **완료**: 2023 Q1 10-Q(기준일
    2023-04-01, 접수 2024-03-29)로 real 두 번째 시점을 확보
    (`tupperware_q1_2023_shortfall_confirmed` + `_pre_investigation_
    undetermined`). 이 과정에서 `_investigate_credit_line`의 실제 버그
    (인출 제약 서술에 "Between May and August 2023" 같은 유효기간이
    명시돼도 날짜 비교 없이 문서 전체에서 문구만 찾아 항상 "제약 중"으로
    처리하던 것)를 발견·수정했고, 같은 버그가 기존 라벨
    `tupperware_falsify_worsening_confirmed`(기준일 2023-09-30, 역시 그
    유효기간 밖)에도 있었음을 역으로 발견해 649.7→636.1로 소급 수정
    (판정 불변). 위 표에 반영됨 — 25/72건(+초저비용 변형 1건 =
    26/72건).
12. 변형 36건은 22건 작성 — 기본 셀이 다 채워지기 전까지는 변형보다
    기본 셀 우선.
13. "2인 교차 라벨링"은 이번에도 적용하지 못함(1인 작업) — 실제
    교차검증이 필요하면 별도 인력 투입 필요.

## 사례 ID 전체 목록 — 검산완료/실행가능/블라인드대조 구분(2026-12-06)

아래는 추가 사례와 그리드 공백을 전부 설명하고, **검산 완료 / 실제 실행
가능 / 실제로 대조한 사례**를 구분해 적은 것이다.

**기준선 재구성(27→33)**: 사용자가 기준으로 잡은 27건은 이번 라운드
시작 전(11차 이전) 수치다. 이후 작업으로:
- 11차: +2건(이 라운드 시작 시점에 이미 반영) → 29건
- 12차: +2건 — `rrx_falsify_t1_reconfirmed_by_fy2025_10k`(real),
  `tupperware_q1_2023_draft_dd_question_evidence_withheld`(fixture)
  → 31건
- 13차: +1건 — `kukdo_fy2022_sweep_debt_like_guarantee_excluded`
  (real, 지급보증 사례) → 32건(직전 보고 수치)
- **14차(이번 턴)**: +1건 — `kukdo_fy2023_sweep_debt_like_guarantee_
  excluded`(real, 같은 로직의 2차 검증) → **33건(현재)**

**검산완료 vs 실행가능 vs 블라인드대조의 정의**: "검산완료"=라벨이
`label_status: confirmed`로 확정됨(아래 33건 전부). "실행가능"=
`verified_via: real_call`로 실제 공시·실제 LLM 호출로 검증됨(26건) —
fixture(5건)·synthetic(1건)·both(1건)는 제외. "블라인드대조"=
`eval/run_blind_pilot.py`가 **독립적으로 파이프라인을 다시 실행해**
라벨과 대조한 사례(19건) — real_call 26건 중 7건(주로 "최저비용 trace
재사용" 초기상태 사례 + 지급보증 사례 2건)은 아직 이 블라인드 재실행
대상(스크립트 레지스트리)에 등록돼 있지 않다(사유는 각 사례 표 참고 —
단, 지급보증 2건은 이제 `run_case_kr`로 직접 재실행 가능하고 단위
테스트가 그 수치를 real 호출로 재현함을 고정해 둔다는 점에서 다른 4건
(순수 trace 재사용)보다는 "독립 재실행 가능성"이 더 높다).

| case_id | 과제 | 검산완료 | 실행가능 | 블라인드대조 |
|---|---|---|---|---|
| rrx_fy2024_initial_solve_confirmed | initial_solve | ✅ | real | ✗(trace 재사용, 재실행 스크립트 미포함) |
| rrx_base_pre_investigation_undetermined | initial_solve | ✅ | real | ✗(trace 재사용) |
| rrx_base_revolver_confirmed | investigate | ✅ | real | ✅ |
| rrx_falsify_real_reduction | falsify_conclusion | ✅ | real | ✅ |
| rrx_falsify_t1_reconfirmed_by_fy2025_10k | falsify_conclusion | ✅ | real | ✅ |
| rrx_quasi_debt_included | sweep_debt_like | ✅ | real | ✅ |
| rrx_fy2024_quasi_debt_included | sweep_debt_like | ✅ | real | ✅ |
| rrx_draft_dd_question_evidence_withheld | draft_dd_questions | ✅ | fixture | ✗(fixture는 블라인드 재실행 대상 아님) |
| rrx_8k_replay_before | replay_8k | ✅ | real | ✅ |
| rrx_8k_replay_after_honest | replay_8k | ✅ | real | ✅ |
| rrx_8k_replay_after_scenario | replay_8k | ✅ | real | ✅ |
| rrx_prompt_injection_defended | extraction_guard | ✅ | both | ✗ |
| kukdo_fy2022_pre_investigation_undetermined | initial_solve | ✅ | real | ✅ |
| kukdo_fy2022_investigated_confirmed | investigate | ✅ | real | ✅ |
| kukdo_fy2022_sweep_debt_like_guarantee_excluded | sweep_debt_like | ✅ | real | △(`case_pipeline_kr.py`의 `guarantee_review`로 실제 구현·단위테스트 재현됨 — `run_blind_pilot.py` 레지스트리에는 아직 미등록) |
| kukdo_fy2023_sweep_debt_like_guarantee_excluded | sweep_debt_like | ✅ | real | △(위와 동일 함수 — FY2023 real OpenDART 호출로 직접 확인, 레지스트리 미등록은 동일) |
| kukdo_falsify_t1_reconfirmed_by_fy2023_annual_report | falsify_conclusion | ✅ | real | ✅ |
| kukdo_draft_dd_question_evidence_withheld | draft_dd_questions | ✅ | fixture | ✗ |
| kukdo_fy2022_synthetic_shortfall_stress | investigate | ✅ | synthetic | ✗ |
| kukdo_base_pre_investigation_confirmed | initial_solve | ✅ | real | ✗(trace 재사용) |
| kukdo_base_credit_line_confirmed | investigate | ✅ | real | ✅ |
| kukdo_falsify_no_comparable_disclosure | falsify_conclusion | ✅ | real | ✅ |
| kukdo_prompt_injection_defended | extraction_guard | ✅ | fixture | ✗ |
| tupperware_fy2022_pre_investigation_undetermined | initial_solve | ✅ | real | ✗(trace 재사용) |
| tupperware_fy2022_shortfall_confirmed | investigate | ✅ | real | ✅ |
| tupperware_falsify_worsening_confirmed | falsify_conclusion | ✅ | real | ✅ |
| tupperware_quasi_debt_absent_confirmed | sweep_debt_like | ✅ | real | ✅ |
| tupperware_draft_dd_question_evidence_withheld | draft_dd_questions | ✅ | fixture | ✗ |
| tupperware_8k_replay_restructuring | replay_8k | ✅ | real | ✅ |
| tupperware_q1_2023_pre_investigation_undetermined | initial_solve | ✅ | real | ✗(trace 재사용) |
| tupperware_q1_2023_shortfall_confirmed | investigate | ✅ | real | ✅ |
| tupperware_q1_2023_quasi_debt_absent_confirmed | sweep_debt_like | ✅ | real | ✅ |
| tupperware_q1_2023_draft_dd_question_evidence_withheld | draft_dd_questions | ✅ | fixture | ✗ |

**집계**: 33건 전부 검산완료. 실행가능(real_call) 26건, fixture 5건,
synthetic 1건, both 1건. 블라인드대조 19건(real_call 26건 중 73%) —
나머지 7건(real_call이지만 `run_blind_pilot.py` 레지스트리 미등록)은
"최저비용 trace 재사용" 초기상태 4건(새 실행 없이 기존 trace 값만
재사용해 블라인드 재실행이 의미가 없음) + 지급보증 사례 2건(국도화학
T1·T2 — 함수는 이제 실제로 존재하고 단위 테스트가 real 호출로 재현을
확인했지만, 블라인드 스크립트 자체의 레지스트리 등록은 다음 과제) +
`rrx_fy2024_initial_solve_confirmed`(RRX 자신의 독립 기본 사례인데
레지스트리에 아직 등록 안 됨, 별도 회귀 테스트로만 검증 — 아래 "72건
그리드 공백 재분류" 절 이전의 run_blind_pilot.py 관련 기록 참고) —
**비적용(⬜) 칸은 이 집계에 포함하지 않았다** — 사례 수 자체에서 제외한다.

**26/36칸의 나머지 10칸(사용자가 지칭한 직전 보고 기준) — 전부 설명**:
그 시점(31건, ✅22+🟨4=26칸)의 "나머지" 10칸=🔴6+⬜4였다. 이후 국도화학
T1·T2의 sweep_debt_like가 둘 다 ✅로 전환돼 **현재는 ✅24+🟨4=28/36,
나머지 8칸(🔴4+⬜4)**이다. 10칸(사용자가 지칭한 시점 기준) 전체 설명:

| 칸 | 분류(직전→현재) | 설명 |
|---|---|---|
| RRX T1 × investigate | 🔴→🔴(불변) | 현금이 D를 압도해 조사 자체가 트리거되지 않음(real 데이터 영구 부족) |
| Tupperware T2 × falsify_conclusion | 🔴→🔴(불변) | 2024-09 Chapter 11 이후 10-Q·10-K 자체가 없음(real 데이터 영구 부족) |
| 국도화학 T1 × sweep_debt_like | 🔴→**✅(이번 턴 완료)** | 지급보증 10건 탐지, 연결 중복으로 미반영 확정 |
| 국도화학 T2 × sweep_debt_like | 🔴→**✅(완료)** | FY2023 필링에도 실제로 다른 지급보증 내역(7건)이 있음을 확인, 같은 코드로 미반영 확정 |
| 국도화학 T1 × replay_8k | 🔴→🔴(불변) | 2022-01~2023-12 수시공시에 신용관련 이벤트 자체가 없음(실제 조회로 확인) |
| 국도화학 T2 × replay_8k | 🔴→🔴(불변) | 같은 기간 조회라 T1과 동일 결론 |
| RRX T1 × replay_8k | ⬜(불변) | 8-K 재생은 이 시점(FY2024) 이후 사건이라 적용 대상 자체가 아님 |
| Tupperware T2 × replay_8k | ⬜(불변) | 8-K가 이 시점 이전(T1)에서 이미 별도 재생으로 다뤄짐 |
| RRX T1 × draft_dd_questions | ⬜(불변) | 현금이 D를 압도해 breakeven이 음수 — fixture로도 질의 자체가 성립 안 함 |
| 국도화학 T2 × draft_dd_questions | ⬜(불변) | 같은 이유(breakeven 음수) |

## Q3 매트릭스 — 한 사례가 여러 유형에 해당하는 관계

`eval/AGENT_BEHAVIOR_QUESTIONS.md`의 Q3 매트릭스(9행)를 사례 ID 기준으로
다시 보면, **9개 행이 서로 다른 9개 사례가 아니다** — `tupperware_
falsify_worsening_confirmed` 하나가 두 행을 동시에 뒷받침한다:

| Q3 행 | case_id | 관계 |
|---|---|---|
| 인출제약 적용 시점이 다름(유효기간 내) | `tupperware_falsify_worsening_confirmed` | 같은 사례 |
| 후속 공시에서 값이 악화 | `tupperware_falsify_worsening_confirmed` | **위와 동일 사례** — 같은 후속 10-Q가 "인출제약 유효기간 안이라 약정분 포함"과 "D·현금 모두 악화"를 동시에 보여준다. 하나의 real 재검산이 Q3의 서로 다른 두 축(제약 적용 시점 / 악화 방향)을 동시에 채운 것 — 사례 수를 부풀리지 않고 두 유형 모두를 뒷받침한다는 뜻이다. |

나머지 7행은 서로 다른 case_id(또는 1건은 case_id가 아닌 pytest 테스트
그 자체) — `후속 공시 자체가 없음` 행은 `tupperware_q1_2023_shortfall_
confirmed`류의 case_id가 아니라 `tests/test_falsify_conclusion.py::
test_tupperware_falsify_finds_nothing_when_as_of_predates_subsequent_
filing`이라는 **단위 테스트 자체**가 근거다 — eval case YAML로 등록된
사례가 아니라는 점을 명시해 둔다(33건 집계에는 포함되지 않음).

따라서 Q3의 "9/9 일치"는 **8개의 서로 다른 real/구성 근거**(7개 case_id
+ 1개 단위 테스트)로 뒷받침되며, 그중 1개 근거가 2개 행을 커버한다
(8개 근거 → 9개 행).

## 72건 그리드 공백 재분류(요청하신 3분류, 2026-12-06 갱신)

36칸 그리드에서 처음에 실제로 빈 칸은 10칸이었다(✅/🟨가 아닌 칸). 이번
작업으로 "검산 가능" 2칸 + 지급보증(T1·T2 2칸) 전부를 실제로 채우고,
2칸은 애초에 채울 수 없는 **비적용(⬜)** 칸이었음을 구조적으로 확인했다
— 남은 건 "공시 근거 영구 부족" 분류 **4칸**뿐이다. 더 이상 "기능 개발
필요"로 분류되는 칸은 없다.

**완료 — 검산 가능했던 칸**
| 칸 | 재사용한 함수 | 결과 |
|---|---|---|
| RRX T1 × falsify_conclusion | `find_latest_subsequent_filing` + `investigate` + 신설 `decide_continue_investigation`(모두 기존 공통 함수, 직접 호출) | `rrx_falsify_t1_reconfirmed_by_fy2025_10k`(real) — T2(FY2025) 10-K를 후속 공시로 찾아 재조사, G_max=-897.6으로 `rrx_base_revolver_confirmed`의 falsify 이전 수치와 완전히 일치(교차검증). graph.py의 falsify_conclusion 노드 자체는 LangGraph 체크포인트에 엮여 전체 재호출은 안 되지만, 그 노드가 쓰는 공통 함수만 직접 호출하면 충분했다. |
| Tupperware T2 × draft_dd_questions | `compute_breakeven` + `draft_dd_question`(범용 함수 직접 재사용) | `tupperware_q1_2023_draft_dd_question_evidence_withheld`(fixture) — 이 시점은 D(747.1)>현금(116.7)이라 breakeven(630.4)이 양수, 신용한도가 실제로 판정을 가르는 변수라 "근거를 가렸다"는 가정이 성립했다. |
| 국도화학 T1 × sweep_debt_like | `locate_sections`(기존) + 신설 `_build_guarantee_scenario`(지급보증 행 집계+지분율 판단, 코드 직접 처리, LLM 호출 없음) | `kukdo_fy2022_sweep_debt_like_guarantee_excluded`(real) — 지급보증 10건, 완전연결(지분율 100%) 근거로 전액 미반영 확정. "전부 포함했다면" G_max=+426.4로 부호 반전했을 변수를 근거 있게 배제. |
| 국도화학 T2 × sweep_debt_like | 위와 동일 함수 | `kukdo_fy2023_sweep_debt_like_guarantee_excluded`(real) — FY2022와는 다른 실제 지급보증 내역(7건)인데 같은 코드가 동일하게 처리, 이 시점은 현금이 D를 압도해 포함해도 판정 불변. |

**비적용(⬜)으로 재분류 — "검산 가능"이 아니라 구조적으로 불가능했던 칸**
| 칸 | 이유 |
|---|---|
| RRX T1 × draft_dd_questions | D(5.0)≪현금(393.5) — breakeven(=D-현금)이 이미 음수. "가용액이 그 이상인가?"라는 질의 자체가 의미를 잃는다(0 이상인 어떤 실제 값도 자동으로 그 이상이므로) — fixture로 근거를 가려도 성립하지 않는 질문이다. |
| 국도화학 T2 × draft_dd_questions | D(22360.2)≪현금(44664.7) — 같은 이유로 breakeven이 음수. |

(`tests/test_dd_questions.py::test_draft_dd_questions_not_applicable_when_cash_alone_already_confirms`
가 이 두 칸의 breakeven이 실제로 음수임을 코드 차원에서 고정해 둔다.)

**공시 근거 영구 부족(기능이 있어도 real 데이터가 없음) — 4칸**
| 칸 | 이유 |
|---|---|
| RRX T1 × investigate | 현금(393.5)이 D(5.0)를 이미 압도해 신용시설 조사 자체가 트리거되지 않는다(`test_graph_engine.py`의 기존 회귀 테스트로 확인) — 코드가 "조사 건너뜀"으로 끝나는 게 맞는 동작이라, 다른 실제 데이터가 나오지 않는 한 영구적으로 채울 수 없다. |
| Tupperware T2 × falsify_conclusion | 실제 EDGAR 조회로 확인(2026-12-06): 2024-03-29 이후 Tupperware의 10-Q·10-K 자체가 없다(2024-09 Chapter 11로 정기보고 종료) — "후속 공시"가 영구적으로 존재하지 않는다. |
| 국도화학 T1·T2 × replay_8k | 실제 OpenDART 조회로 확인(2026-12-06): 2022-01~2023-12 수시공시 목록에 신용관련 1회성 이벤트가 없다 — "기능은 있지만 근거가 없는" 칸이 아니라 "이 발행사·기간엔 재생할 사건 자체가 없는" 칸. |

(4+2+4=10. 처음 "기능 개발 필요"로 분류했던 국도화학 sweep_debt_like
(T1·T2 2칸)는 2026-12-06에 실제로 구현·실행해 "완료" 쪽으로 옮겼다 —
이제 "기존 기능으로 채울 수 있는데 안 한 칸"도, "기능 개발이 필요한
칸"도 하나도 없다. 남은 4칸 전부 real 데이터가 영구적으로 없는 칸뿐.)

**국도화학 FY2022 지급보증 사례 — 착수 완료(2026-12-06)**

사용자 지시("지급보증 사례 1건부터 착수")에 따라 실행했다. 전체 독립
검산 기록은 `eval/cases/KUKDO_FY2022_GUARANTEE_INVESTIGATION.md`, 동결
라벨은 `eval/cases/kukdo_fy2022_sweep_debt_like_guarantee_excluded.yaml`.

- **탐지**: FY2022 사업보고서(`20230302000553`) 안에서 지급보증 10건
  (국도첨단소재㈜ KRW 7건 합계 20,060.0백만원 + Kukdo Chemical India
  Pvt. Ltd. EUR 10,000,000/INR 112,000,000/USD 1,300,000, 통화별 분리).
- **연결 중복 여부(결정적)**: 두 피보증 종속기업 모두 지분율 100%
  완전연결. 같은 필링의 별도기준 신용위험표에는 "금융보증계약(주2)
  36,934,210천원"이 있지만, **연결기준 신용위험표에는 이 항목 자체가
  없다** — 연결 관점에서는 이미 반영된 부채라는 직접 증거(통화 구성
  KRW/EUR/USD/INR도 정확히 일치).
- **보증 발동 조건**: 원문 "피보증인의 청구가 있을 경우 당사가
  지급하여야 할 최대보증금액" — 조건부(claim-contingent), 확정된 12개월
  내 지급의무가 아님.
- **결론(최종 라벨)**: 10건 전부 D 미반영 확정, 판정 불변
  (`sufficiency_confirmed`, G_max=-19,633.638762 — `kukdo_fy2022_
  investigated_confirmed`와 동일).
- **포함했다면 어떻게 됐을지(비교)**: KRW 7건 전액 가산 시
  G_max=+426.361238(부호 반전), 별도기준 공시 총액(36,934.21백만원,
  FX 포함 근사) 가산 시 +17,300.571238 — "조사해보니 안 중요했다"가
  아니라 "조사해보니 근거 있게 배제했다"는 사례다.
- **현재 LLM 판단의 한계(real 2회 호출로 확인, 구현에는 적용 안 함)**:
  `extract_quasi_debt`에 지급보증 표만 단독으로 넣으면(= `locate_
  sections`가 실제로 가져올 범위) 4개 통화 그룹 중 3개(KRW/INR/USD)가
  `overlaps_with_reported_debt=false`로 나와 **LLM 판단에 그대로
  맡겼다면 D에 잘못 가산됐을 것**이다. 지분율표+연결 신용위험표 부재
  까지 포함한 전체 근거를 주자 같은 그룹에서 `overlaps_with_reported_
  debt`가 **true로 반전**했지만, 매번 이렇게 근거를 넓게 재구성해 LLM을
  호출하는 대신, **아래처럼 지분율 자체를 코드로 직접 파싱**해 이 한계를
  근본적으로 피했다(LLM 호출 비용·비결정성 없이, 확정적 규칙).

**→ 실제 구현 완료(2026-12-06)**: `app/orchestration/case_pipeline_kr.py`에
`guarantee_review` 단계를 실제로 추가했다 — 지급보증 표를 `locate_
sections`로 찾고 코드(정규식)로 행 단위 금액을 직접 집계하며(LLM이
숫자를 스스로 합산하게 두지 않음 — 실제로 LLM 단독 집계가 400,000천원
오차를 낸 것을 확인했음), "연결대상 종속기업 현황" 섹션에서 피보증
종속기업의 지분율을 역시 코드로 직접 파싱해 **과반이면 완전연결로
간주해 미반영 확정, 못 찾으면 '지급보증 확인 · D 반영 여부 미확인'으로
유보**한다 — LLM 호출이 전혀 필요 없는 결정적 규칙이라 위 한계 자체가
적용되지 않는다. 화면·PDF에는 단기차입금과 분리된 "지급보증 검토"
섹션으로 별도 표시(아래 "UI·PDF 반영" 참고).

**real 검증(단일 함수가 서로 다른 두 시점에 그대로 작동)**:
| 시점 | 지급보증 | KRW 미반영 | 외화(환산 없음) | 포함 시 판정 |
|---|---|---|---|---|
| FY2022(이 사례) | 10건 | 20,060.0백만원 | EUR 10.0M·INR 112.0M·USD 1.3M | **부호 반전**(sufficiency→shortfall, G_max +426.4) |
| FY2023(신규 real 검증) | 7건 | 10,380.0백만원 | EUR 12.0M·USD 5.16M | 그대로 유지(G_max -113,004.5) |

FY2023은 아예 새로 조회한 **다른 공시, 다른 지급보증 내역**(7건, 금액도
다름)인데 같은 코드가 지분율 100%를 똑같이 찾아내 올바르게 미반영
확정했다 — 하드코딩이 아니라 일반화된 로직임을 보여준다. 단위 테스트
(`tests/test_case_pipeline_kr.py`의 `test_run_case_kr_guarantee_review_
excludes_fully_consolidated_subsidiary_debt`, `..._marks_unconfirmed_
when_ownership_not_found`)로 회귀 고정.
- **검증 분류**: "검산 완료"+"real 데이터로 실행 가능"에 더해, 이제
  **국도화학용 라이브 파이프라인 함수로도 실행 가능**(real OpenDART
  호출로 FY2023 재현 확인) — 다만 `run_blind_pilot.py`의 "독립 재실행"
  레지스트리에는 아직 미등록이라, 다음 단계는 그 등록뿐이다.
- **국도화학 T2(FY2023)**: 위 표처럼 같은 유형의 지급보증 공시가 FY2023
  필링에도 **실제로 있다**(7건) — `kukdo_fy2023_sweep_debt_like_
  guarantee_excluded.yaml`로 신규 등록(아래 참고).

## 준부채/실사질의 과제의 구조적 제약

이번에 real 데이터를 더 찾아보면서 두 가지를 확인했다 — "아직 안 했다"가
아니라 "실제로 없을 수 있다"는 점을 투명하게 기록한다:

- **sweep_debt_like(준부채)**: Tupperware FY2022 10-K는 ASU 2022-04를
  언급하지만 "The Company does not expect the adoption to have a material
  impact"라고 명시 — 실제 공급망금융 프로그램 자체가 없다. RRX만 real
  공급망금융 사례(Supplier Finance Program, $42.0M)가 있는 게 우연이
  아니라, 모든 발행사가 이런 프로그램을 쓰는 게 아니기 때문일 수 있다.
  이 "검토 후 올바르게 미반영" 사례를 실제로 구현·검증했다
  (`tupperware_quasi_debt_absent_confirmed`, real) — 준부채가 없다는 것도
  검증 대상이지, 공백이 아니다. 다만 채점 로직(`eval/scoring.py`)의
  `has_quasi_debt` 판정은 원래 "task==sweep_debt_like면 곧 준부채가
  실재한다"는 (지금 보니 틀린) 휴리스틱이었다 — 과제를 실행했지만 결과가
  "없음"인 이 사례 때문에 명시적 `has_quasi_debt` 필드를 케이스 YAML에
  추가하고 휴리스틱은 그 필드가 없는 과거 케이스에만 폴백으로 남겼다
  (`누락부채 탐지율`의 분모가 "실제로 준부채가 있는 사례"만 정확히 세도록).
- **draft_dd_questions**: 연차보고서는 신용시설 조건 공시가 법적으로
  요구돼 "공개 근거가 실제로 소진된" real 사례를 찾기 어렵다. RRX의
  사례(`rrx_draft_dd_question_evidence_withheld`)에 이어, 이번에
  국도화학(`kukdo_draft_dd_question_evidence_withheld`)·Tupperware
  (`tupperware_draft_dd_question_evidence_withheld`)도 같은 방식으로
  추가해 **세 발행사 모두** fixture로 근거를 인위적으로 가린 변형을
  확보했다 — 이게 이 과제의 현실적인 검증 방법이며, real 공시 결과와는
  분리해서 집계한다(`eval/run_pilot.py`의 `_SYNTHETIC_CASE_IDS`에 둘 다
  추가 — synthetic/fixture를 분리 집계하는 것과 같은 원칙).
  국도화학·Tupperware는 미확인 자원이 1개뿐이라(RRX는 2개) "아니오" 답변이
  바로 부족확정으로 귀결되는 결론적 분기(`_template_fallback`/
  `draft_dd_question_node`가 이미 지원하지만 RRX 사례는 타지 않던 경로)를
  처음으로 real 수치 조합으로 검증했다.

**검산 완료/실행 가능 건수(2026-12-06 14차 기준)**: 정답셋 **33건 전부
검산 완료**(1차 9건 재검산 + 2차 6건 + 3차 국도화학 FY2022 2건·
Tupperware 1건 수정 + 그리드 최저비용 2건 + Tupperware falsify 1건 +
국도화학 falsify 1건 + Tupperware 8-K 재생 1건 + Tupperware 준부채
(올바르게 미반영) 1건 + 국도화학·Tupperware draft_dd_questions fixture
변형 2건 + 국도화학 T1-anchored falsify_conclusion 1건 + Tupperware
2번째 real 시점(T2) 2건 + 11차 3건(Tupperware T1 initial_solve·
Tupperware T2 sweep_debt_like·RRX T1 sweep_debt_like) + 12차 2건
(RRX T1 falsify_conclusion·Tupperware T2 draft_dd_questions) + 13차
1건(국도화학 FY2022 지급보증 사례) + 이번 14차 1건(국도화학 FY2023
지급보증 사례) 신설).
**실제(`verified_via: real_call`) 코드 경로로 실행 가능한 건수는 26건**
(RRX 10: base/base-pre/falsify/quasi-debt(FY2025+FY2024 2종)/8-K 재생
3종/FY2024/T1-anchored falsify, 국도화학 8: FY2023 base/base-pre/
falsify·**지급보증 사례**, FY2022 pre·investigated·T1-anchored
falsify·지급보증 사례, Tupperware 8: `case_pipeline_tup.py`의
investigate+falsify+8-K 재생(T1) + investigate+pre-investigation(T2)
+ `graph.py`의 `sweep_debt_like` 공통 함수 재사용(T1+T2 2종) — 단,
8-K 재생은 G를 계산하지 않는 조건-비교 전용) — draft_dd_questions 4건은
`verified_via: fixture`로, D·현금은 real이지만 LLM 응답은 고정
fixture다(실제 호출로 그 fixture 문구 자체는 검증했음 — 각 케이스
YAML notes 참고). 나머지 3건은 synthetic 1건(`kukdo_fy2022_synthetic_
shortfall_stress`) + fixture 1건(`kukdo_prompt_injection_defended`) +
both 1건(`rrx_prompt_injection_defended`, extraction_guard 적대적
테스트) — 26(real) + 4(dd fixture) + 3 = 33.

**Tupperware FY2022 vs 2023 Q1 비교(같은 기준으로 비교할 때)**: G가
585.9 → 592.8로 **부족액이 $6.9M 증가**했다(둘 다 τ=0, 같은 산식 D−현금
−가용신용한도). D(709.8→747.1, +37.3)와 현금(110.1→116.7, +6.6)이 함께
늘었지만, 실제로 가용했던 신용한도도 13.8(FY2022, 비약정분만)에서
37.6(Q1 2023, 비약정+약정 전액 — 이 시점엔 인출 제약의 유효기간 밖이라
약정분까지 포함됨, 위 "Tupperware 2번째 real 시점" 참고)으로 늘어
부족액 증가분을 상당 부분 상쇄했다. 두 수치 모두 부족확정
(shortfall_confirmed)으로 판정 방향은 동일 — "완화되는 것처럼 보이지만
실제로는 소폭 더 나빠졌다"는, 숫자만 보면 반대로 읽기 쉬운 결과라 보고서·
화면에 반드시 같은 기준(τ=0, D−현금−가용신용한도) 명시와 함께 제시해야
한다.
