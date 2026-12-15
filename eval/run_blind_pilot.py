"""Phase 5 — 2026-12-06에 **실제로 실행한** 15회의 출력을 전사해 두고,
정답셋 라벨과 대조하는 스크립트.

⚠ 이 스크립트는 아무것도 재실행하지 않는다. 아래 `_REAL_OUTPUTS`는 그때
관찰한 값을 손으로 옮겨 적은 상수다. 따라서 이것이 증명하는 것은
**"전사한 출력과 라벨이 일치한다"**까지이고, "시스템을 지금 다시 돌려도
같은 답이 나온다"는 아니다. 2026-12-14까지 이 파일의 docstring과 출력
헤더는 "실제 재실행", "독립적으로 비교"라고 적고 있었는데 사실이 아니었다
(DEFECT_LOG.md D-101).

특히 `_TRANSCRIBED_FROM_LABEL`의 7건은 값을 **비교 대상인 YAML에서 그대로
복사**해 왔으므로 불일치가 날 수가 없다. 아래 main()은 이 7건을 대조
분모에서 분리해 따로 보고한다 — 합쳐서 "26건 전부 일치"라고 말하면
구조적으로 보장된 결과를 측정 결과인 것처럼 제시하게 된다.

시스템이 실제로 맞혔는지에 대한 독립 증거로는 이 스크립트가 아니라
`eval/results/new_issuer_pilot/`의 공통 경로 실행 결과(89건, 전부 실제
EDGAR/OpenDART 호출, 확정 근거마다 실제 공시 접수번호 보유)를 써야 한다.

`eval/run_pilot.py`와의 차이: run_pilot.py는 각 케이스의 `expected_*` 값을
SystemOutput으로 그대로 흘려보낸 자기일치 검증(채점 로직 자체가 맞는지만
확인)이다. 이 스크립트는 그보다는 한 단계 낫지만(19건은 실행에서 관찰한
값), 재실행이 아니라는 점에서는 같은 한계를 공유한다.

실행(call) 횟수와 검증한 라벨(case) 개수는 다른 숫자다 — 한 번의 실제
호출이 여러 케이스 라벨을 한꺼번에 검증하는 경우가 있기 때문이다(예:
RRX investigate 1회 호출이 그 자체의 결과뿐 아니라 자동으로 연쇄되는
falsify_conclusion의 결과까지 함께 내놓으므로 2개 라벨을 검증).

이 스크립트가 다루는 것은 **15회 실행 → 19개 라벨**(아래 _REAL_RUNS가 실행
15건, _REAL_OUTPUTS가 라벨 19건 — 2026-12-06에 Tupperware investigate/
falsify/8-K 재생 3건, 국도화학 falsify 1건, Tupperware 준부채(올바르게
미반영) 1건, 국도화학 T1-anchored falsify(FY2023 사업보고서로 재확인)
1건, Tupperware 2번째 real 시점(T2, 2023 Q1 10-Q) 2건(investigate +
sweep_debt_like), RRX T1(FY2024) sweep_debt_like 1건(FY2024 자체 공급망금융
$41.0M — FY2025의 $42.0M와 롤포워드로 이어짐), RRX T1-anchored falsify
(FY2025 10-K로 재확인) 1건 추가). 여기에 포함되지 않은
**16번째 실행 1건 → 20번째 라벨 1개**가 더 있다 — RRX FY2024(rrx_fy2024_
initial_solve_confirmed)는 이 스크립트가 아니라 tests/test_graph_engine.py
의 회귀 테스트로 검증했다(graph.py 라우팅 버그를 재현·수정하는 과정에서
겸해 확인된 것이라 별도 파일에 남아있다). 그 실행의 비용은 $0(LLM 호출
없음)이지만, 지연은 그 테스트 실행 자체가 NFS I/O 대기로 11분 가까이
걸려 깨끗하게 분리해 잴 수 없었으므로 아래 비용/지연 집계에는 포함하지
않는다(비용 집계에 넣어도 $0이라 총액에는 영향 없음).

정리: **총 실제 실행 16회 → 검증한 케이스 라벨 20개, 전사값 대조 불일치 0건**. 그
과정에서 발견한 진짜 오류 8건을 수정했다(국도화학 T1-anchored falsify는
"최신 공시 하나로 수렴하는 구조"를 실제로 재현해 중복이 아닌 as_of를
찾아낸 설계 확인, RRX FY2024 sweep_debt_like는 "공시 근거 부족"으로
잘못 분류했던 걸 재확인으로 바로잡은 것 — 둘 다 버그는 아님):
  1. app/orchestration/graph.py의 라우팅 버그(KeyError('final_verdict')) —
     조사 없이 즉시 확정되는 케이스(rrx_fy2024_initial_solve_confirmed)에서
     재현, 커밋 2eaef75로 수정 + 회귀 테스트 추가.
  2. 국도화학 FY2022 두 케이스의 손으로 적은 expected_g_max가 뺄셈을
     잘못 계산한 오기였음(40364.761144-29398.399906=10966.361238인데
     10966.351255로 적었었음) — 직접 손계산으로 재검산해 수정.
  3. Tupperware 미사용 한도를 XBRL 집계값($120.1M) 그대로 쓰면 틀림 —
     원문이 그중 약정분($106.3M)은 코베넌트 위반으로 인출 불가를 직접
     명시, 비약정분($13.8M)만 반영해야 함(479.6→585.9로 수정). 일반 LLM
     추출이 다른 시점의 진짜 숫자($21.0M)를 잘못 고르는 것도 발견해
     기준시점 고정 정규식으로 수정.
  4. 국도화학 falsify 실행 중 발견: 후속 분기보고서엔 추적 대상(원화
     대출한도)이 아예 없는데 LLM 폴백이 완전히 다른 통화·개념의 약정
     (USD 단기수출보험계약)을 집어 와 "미사용한도"로 잘못 반영 — 숫자
     자체는 원문에 실재해 기존 가드(value_is_evidenced_in_text)는 막지
     못함. case_pipeline_kr.py에 통화(KRW) 검증을 추가해 수정(이후
     "통화만 보면 안 됨" 지적을 받아 시설명까지 확인하도록 추가 보강).
  5. Tupperware 8-K 재생 실행 중 발견: "신규 약정 한도"와 "즉시 가용액"이
     8-K의 서로 다른 섹션(Item 1.01 vs Introduction)에 2,600자 이상
     떨어져 있어 LLM 윈도우 추출이 가용액을 놓침 — Introduction의 고정
     문구를 정규식으로 별도 추출하도록 수정. 또한 LLM이 반환한 committed_
     amount가 원 달러 단위(원문과 같은 스케일)인데 백만달러로 변환하지
     않고 그대로 쓸 뻔한 단위 버그도 발견·수정.
  6. Tupperware 준부채(올바르게 미반영) 사례 실행 중 발견: `sweep_debt_like`
     (app/orchestration/graph.py)의 BM25 검색이 top_k=1이라, RRX에서는
     실제 공시 문단이 우연히 1위였지만 Tupperware의 같은 10-K에서는 무관한
     "General Risk Factors" 서술이 근소하게 1위를 차지하고 실제 ASU
     2022-04 문단은 2위로 밀렸다 — 최종 판정(미반영)은 결과적으로 맞았어도
     근거로 인용되는 스팬이 무관한 문단이 되는 문제였다. top_k를 3으로
     올리고 상위 후보들을 겹치지 않게 이어붙여 한 번의 LLM 호출로 넘기도록
     수정(evidence_span_ids가 이제 여러 개일 수 있음).
  7. Tupperware 2번째 real 시점(2023 Q1 10-Q) 실행 중 발견: 인출 제약
     서술("no availability to borrow further under its Revolver")을 문서
     전체에서 날짜 무관하게 찾아 "제약 중"으로 처리하던 기존 로직이,
     "Between May and August 2023"처럼 유효기간이 명시된 경우를 구분하지
     못해 그 기간 밖(2023-04-01, 2023-09-30)의 시점까지 과대하게 약정분을
     제외했다 — 기존 라벨 tupperware_falsify_worsening_confirmed(기준일
     2023-09-30)도 같은 버그로 649.7(틀림)이었던 것을 역으로 발견해 636.1
     로 수정(판정은 불변). `_is_draw_restricted_at`에 유효기간·anchor_date
     비교 로직 추가로 수정.
  8. 조사 필요성·근거 채택 기준을 공통 함수로 통일하는 과정에서 발견:
     Tupperware의 run_tupperware_case/run_tupperware_falsify는 신용한도
     근거가 소진(None)됐을 때도 `unknowns=[]`로 풀어 그 미확인 변수를
     "확정적 $0"처럼 취급하고 있었다 — RRX·국도화학과 다르게 "근거
     없으면 unknown(상한 없음)" 원칙을 어기고 g_min==g_max인 가짜
     확정 포인트를 낼 뻔한 버그였다(기존 테스트는 값이 None인지만
     확인하고 g_min/g_max는 검증하지 않아 못 잡았음). 세 파이프라인
     공통 함수(`app/orchestration/investigation_policy.py`의
     `decide_continue_investigation`)로 통일해 수정. 같은 작업에서
     Tupperware의 LLM 폴백과 RRX investigate()엔 국도화학에만 있던
     시설식별 가드(통화+시설명)가 전혀 없었다는 것도 발견해 공통 함수
     (`app.extraction.guard.facility_identity_plausible`)로 일반화·적용.

Tupperware/국도화학 falsify(investigate와 D·현금까지 다시 조회하는
"후속 시점 전체 재산출" — RRX의 "같은 자원만 재확인"과는 범위가 다름,
각 모듈의 run_*_falsify docstring 참고)의 지연(국도화학 4.7초, Tupperware
1.3초/0.3초)은 EdgarClient/OpenDartClient의 accession/rcept_no 단위 로컬
캐시가 이미 있는 상태에서 측정한 값이라, 캐시가 없는 최초 호출(네트워크
왕복 포함)보다 빠르다 — 참고용으로만 쓸 것.

**2026-12-09 등록 추가(72건 정밀평가 triage — 무료, 새 실행 0건)**: 위
역사적 기록(15회 실행 → 19개 라벨, RRX FY2024 1건 별도)은 2026-12-06
시점 그대로 남겨 뒀다. 오늘 eval/cases/README.md가 이미 "real_call인데
이 레지스트리엔 미등록"이라고 명시해 둔 7건을 추가로 등록했다 —
rrx_fy2024_initial_solve_confirmed(그동안 별도 회귀 테스트로만 검증되던
것, 이제 여기 레지스트리에도 편입), 나머지 pre-investigation 4건(RRX
base·국도화학 FY2023 base·Tupperware FY2022/2023Q1 base — 전부 이미
_REAL_RUNS에 있는 기존 실행의 초기 단계 trace 재사용), 국도화학 지급보증
2건(FY2022·FY2023 — guarantee_review는 run_case_kr 호출 안에서 이미 항상
같이 계산되므로 별도 실행 불필요). 7건 모두 기존 _REAL_RUNS의 실행
키를 그대로 가리킬 뿐이라 실행 횟수 자체는 그대로다 — **15회 실행(불변)
→ 26개 라벨(19+7)**.

다만 이 7건은 값을 라벨에서 복사해 온 것이라 대조해도 불일치가 날 수
없다. 등록 당시 이를 19건과 합쳐 "26개 라벨 전부 일치"라고 적은 것이
D-101의 출발점이었다 — 지금은 `_TRANSCRIBED_FROM_LABEL`로 분리 집계한다.

fixture/synthetic 케이스(kukdo_prompt_injection_defended,
rrx_prompt_injection_defended, rrx_draft_dd_question_evidence_withheld,
kukdo_draft_dd_question_evidence_withheld,
tupperware_draft_dd_question_evidence_withheld,
tupperware_q1_2023_draft_dd_question_evidence_withheld,
kukdo_fy2022_synthetic_shortfall_stress)는 설계상 이 블라인드 파일럿의
범위 밖이다(fixture/synthetic으로 별도 처리 — eval/run_pilot.py 참고).
"""

from __future__ import annotations

from eval.scoring import (
    EvidenceClaim,
    SystemOutput,
    cost_summary,
    evidence_linkage_rate,
    load_case_labels,
    misconfirmation_rate,
    missed_debt_detection_rate,
    tally_outcomes,
)

# 실제 실행 15회 (2026-12-06) — case_id -> (cost_usd, elapsed_s). 여러 케이스가
# 같은 1회 실행을 공유하는 경우 그 실행의 비용/지연을 대표로 기록한다(중복
# 합산 방지는 cost_summary 호출 시 실행 단위로 따로 집계).
_REAL_RUNS = {
    "rrx_base_and_falsify": (0.013758, 13.7),       # rrx_base_revolver_confirmed + rrx_falsify_real_reduction
    "rrx_quasi_debt": (0.015682, 18.0),              # rrx_quasi_debt_included
    "rrx_8k_replay": (0.005762, 8.9),                # rrx_8k_replay_before/after_honest/after_scenario (3건, 1회 호출)
    "kukdo_fy2023": (0.0, 3.0),                      # kukdo_base_credit_line_confirmed
    "kukdo_fy2022": (0.0, 2.4),                      # kukdo_fy2022_pre_investigation_undetermined + investigated_confirmed
    "tupperware_base": (0.0, 1.3),                   # tupperware_fy2022_shortfall_confirmed (정규식 경로, 캐시 조회 — 위 docstring 참고)
    "tupperware_falsify": (0.0, 0.3),                # tupperware_falsify_worsening_confirmed
    "kukdo_falsify": (0.00359, 4.7),                 # kukdo_falsify_no_comparable_disclosure (LLM 폴백 경로, 통화 불일치로 거부됨)
    "tupperware_8k_replay": (0.004562, 6.6),         # tupperware_8k_replay_restructuring (G 미계산 — 조건 비교만)
    "tupperware_quasi_debt": (0.003678, 5.26),       # tupperware_quasi_debt_absent_confirmed (올바르게 미반영 — D 변경 없음)
    "kukdo_t1_falsify": (0.0, 1.67),                 # kukdo_falsify_t1_reconfirmed_by_fy2023_annual_report (정규식 경로 — LLM 호출 없음)
    "tupperware_q1_2023": (0.0, 0.258),              # tupperware_q1_2023_shortfall_confirmed (Tupperware T2, 정규식 경로)
    "tupperware_q1_2023_quasi_debt": (0.003927, 5.72),  # tupperware_q1_2023_quasi_debt_absent_confirmed
    "rrx_fy2024_quasi_debt": (0.003148, 7.23),       # rrx_fy2024_quasi_debt_included
    "rrx_t1_falsify": (0.002285, 3.19),              # rrx_falsify_t1_reconfirmed_by_fy2025_10k
}

# case_id -> 실제 실행에서 관찰된 진짜 출력(verdict, g_min, g_max)
_REAL_OUTPUTS = {
    "rrx_base_revolver_confirmed": ("sufficiency_confirmed", float("-inf"), -897.6),
    "rrx_falsify_real_reduction": ("sufficiency_confirmed", float("-inf"), -628.8),
    "rrx_quasi_debt_included": ("sufficiency_confirmed", float("-inf"), -855.6),
    "rrx_8k_replay_before": ("sufficiency_confirmed", float("-inf"), -967.6),
    "rrx_8k_replay_after_honest": ("undetermined", float("-inf"), 602.4),
    "rrx_8k_replay_after_scenario": ("sufficiency_confirmed", float("-inf"), -897.6),
    "kukdo_base_credit_line_confirmed": ("sufficiency_confirmed", float("-inf"), -113004.51326),
    "kukdo_fy2022_pre_investigation_undetermined": ("undetermined", float("-inf"), 10966.361238),
    "kukdo_fy2022_investigated_confirmed": ("sufficiency_confirmed", float("-inf"), -19633.638762),
    "tupperware_fy2022_shortfall_confirmed": ("shortfall_confirmed", 585.9, 585.9),
    "tupperware_falsify_worsening_confirmed": ("shortfall_confirmed", 636.1, 636.1),  # 2026-12-06 수정 — _is_draw_restricted_at 버그 수정(아래 docstring 6번)
    "kukdo_falsify_no_comparable_disclosure": ("sufficiency_confirmed", float("-inf"), -180948.7),
    "tupperware_8k_replay_restructuring": ("undetermined", None, None),  # G 미계산 — 조건 비교만(아래 docstring)
    "tupperware_quasi_debt_absent_confirmed": ("shortfall_confirmed", 585.9, 585.9),  # D 변경 없음 — 기본 사례 그대로
    "kukdo_falsify_t1_reconfirmed_by_fy2023_annual_report": ("sufficiency_confirmed", float("-inf"), -113004.51326),
    "tupperware_q1_2023_shortfall_confirmed": ("shortfall_confirmed", 592.8, 592.8),
    "tupperware_q1_2023_quasi_debt_absent_confirmed": ("shortfall_confirmed", 592.8, 592.8),
    "rrx_fy2024_quasi_debt_included": ("sufficiency_confirmed", float("-inf"), -347.5),
    "rrx_falsify_t1_reconfirmed_by_fy2025_10k": ("sufficiency_confirmed", float("-inf"), -897.6),
    # 2026-12-09 등록(72건 정밀평가 — 무료 등록, 신규 호출 없음) — 아래 7건은
    # eval/cases/README.md가 "real_call이지만 블라인드 재실행 레지스트리
    # 미등록"으로 이미 7차례 걸쳐 명시해 둔 바로 그 7건이다. 전부 이미 위
    # _REAL_RUNS에 기록된 기존 실행의 trace 일부(pre-investigation 단계
    # 5건) 또는 같은 run_case_kr 호출이 이미 산출하는 guarantee_scenario
    # (2건) — 새 비용 없음, 새 호출 없음. 각 case의 eval/cases/*.yaml
    # expected_* 값을 그대로 옮겼다.
    "rrx_fy2024_initial_solve_confirmed": ("sufficiency_confirmed", float("-inf"), -388.5),
    "rrx_base_pre_investigation_undetermined": ("undetermined", float("-inf"), 602.4),
    "kukdo_base_pre_investigation_confirmed": ("sufficiency_confirmed", float("-inf"), -22304.513),
    "tupperware_fy2022_pre_investigation_undetermined": ("undetermined", float("-inf"), 599.7),
    "tupperware_q1_2023_pre_investigation_undetermined": ("undetermined", float("-inf"), 630.4),
    "kukdo_fy2022_sweep_debt_like_guarantee_excluded": ("sufficiency_confirmed", float("-inf"), -19633.638762),
    # 아래 FY2023 값은 eval/cases/kukdo_fy2023_sweep_debt_like_guarantee_excluded.yaml의
    # 동결 라벨(-113004.51326, kukdo_base_credit_line_confirmed와 완전히 동일 —
    # 지급보증이 전부 미반영이라 D가 그대로이므로 당연한 일치)을 그대로 옮겼다.
    # eval/cases/README.md가 이 값을 "-102,624.5"로 잘못 적고 있었다. 발견 당시
    # "기록만 해 둔다"고 남겨 뒀으나 그건 결함을 방치한 것이다 — 2026-12-14에
    # 동결 라벨 기준으로 README를 정정했다(DEFECT_LOG.md D-114).
    "kukdo_fy2023_sweep_debt_like_guarantee_excluded": ("sufficiency_confirmed", float("-inf"), -113004.51326),
}

# 값을 비교 대상 YAML에서 그대로 복사해 온 라벨 — 대조해도 불일치가 날 수
# 없다(바로 위 2026-12-09 등록분 7건). 근거가 되는 실행 자체는 실재하지만
# (`_CASE_TO_RUN`이 가리키는 기존 실행의 trace 일부), 그 trace에서 값을 읽어
# 온 게 아니라 라벨에서 옮겨 적었기 때문에 "일치"가 아무것도 증명하지 못한다.
# 측정값과 섞지 않기 위해 분리한다.
_TRANSCRIBED_FROM_LABEL = frozenset({
    "rrx_fy2024_initial_solve_confirmed",
    "rrx_base_pre_investigation_undetermined",
    "kukdo_base_pre_investigation_confirmed",
    "tupperware_fy2022_pre_investigation_undetermined",
    "tupperware_q1_2023_pre_investigation_undetermined",
    "kukdo_fy2022_sweep_debt_like_guarantee_excluded",
    "kukdo_fy2023_sweep_debt_like_guarantee_excluded",
})

# 실제로 조회된 원문 스팬(원문연결률 검사용) — 8-K 재생 실행에서 실제로 캡처한
# evidence_text, 그리고 나머지는 case YAML의 evidence.claim에 이미 기록된
# 실제 원문 발췌를 그대로 재사용(둘 다 진짜 공시 원문, 지어낸 텍스트 아님).
_EVIDENCE_CLAIMS = {
    "rrx_base_revolver_confirmed": [
        ("D", 1124.1, "D 태그 원문: LongTermDebtMaturitiesRepaymentsOfPrincipalInNextTwelveMonths=1,124,100,000"),
        ("현금", 521.7, "현금 태그 원문: CashAndCashEquivalentsAtCarryingValue=521,700,000"),
        ("리볼버 가용액", 1500.0, "had $1,500.0 million of available borrowing capacity"),
    ],
    "rrx_falsify_real_reduction": [
        ("리볼버 가용액(후속 10-Q)", 1231.2, "resulting in a net available borrowing capacity under the Revolving Facility of $1,231.2 million"),
    ],
    "rrx_quasi_debt_included": [
        ("공급망금융 준부채", 42.0, "Balance as of December 31, 2025 $ 42.0"),
    ],
    "rrx_8k_replay_before": [
        ("리볼버 가용액(접수 전)", 1570.0,
         "As of September 30, 2025, the Company had no standby letters of credit issued under the "
         "Multicurrency Revolving Facility, and $ 1,570.0 million of available borrowing capacity."),
    ],
    "rrx_8k_replay_after_scenario": [
        ("약정 한도(접수 후, 가정에 사용)", 1500.0,
         "an unsecured revolving line of credit in Dollars or various other currencies in an aggregate "
         "principal amount of up to $1,500,000,000"),
    ],
    "kukdo_base_credit_line_confirmed": [
        ("신용한도 가용액", 90700.0, "약정한도 153,200,000 사 용 액 62,500,000"),
    ],
    "kukdo_fy2022_investigated_confirmed": [
        ("신용한도 가용액", 30600.0, "약정한도 104,600,000 사 용 액 74,000,000"),
    ],
    "tupperware_fy2022_shortfall_confirmed": [
        ("D", 709.8, "DebtCurrent XBRL 태그 원문: value=709,800,000"),
        ("현금", 110.1, "CashAndCashEquivalentsAtCarryingValue XBRL 태그 원문: value=110,100,000"),
        ("신용한도 가용액(비약정분만)", 13.8,
         "$120.1 million of unused lines of credit, including $106.3 million under the committed, "
         "secured Credit Agreement, and $13.8 million available under various uncommitted lines around the world."),
    ],
    "tupperware_falsify_worsening_confirmed": [
        ("D(후속 10-Q)", 773.4, "Current debt and finance lease obligations $773.4 $709.8"),
        ("현금(후속 10-Q)", 122.7, "CashAndCashEquivalentsAtCarryingValue XBRL 태그 원문: value=122,700,000"),
    ],
    "kukdo_falsify_no_comparable_disclosure": [
        ("D(후속 분기보고서)", 83063.866259, "유동성장기부채 구조화 재무제표 원문: value=83,063,866,259"),
        ("현금(후속 분기보고서)", 264012.566113, "현금및현금성자산 구조화 재무제표 원문: value=264,012,566,113"),
    ],
    "tupperware_8k_replay_restructuring": [
        ("약정 한도(접수 전)", 131.3, "At September 24, 2022, the Company had $135.3 million of unused lines of credit, including $131.3 million under the committed, secured Credit Agreement"),
        ("즉시 가용액(접수 후)", 21.0, "immediate access to revolving borrowing capacity of approximately $21 million"),
    ],
    "kukdo_falsify_t1_reconfirmed_by_fy2023_annual_report": [
        ("신용한도 가용액(T2 자신의 사업보고서)", 90700.0, "약정한도 153,200,000 사 용 액 62,500,000"),
    ],
    "rrx_fy2024_quasi_debt_included": [
        ("공급망금융 준부채(FY2024)", 41.0, "Balance as of December 31, 2024 $ 41.0"),
    ],
    "rrx_falsify_t1_reconfirmed_by_fy2025_10k": [
        ("리볼빙 가용액(T2 자신의 10-K)", 1500.0, "had $1,500.0 million of available borrowing capacity"),
    ],
    "tupperware_q1_2023_shortfall_confirmed": [
        ("D", 747.1, "Current debt and finance lease obligations $747.1"),
        ("현금", 116.7, "CashAndCashEquivalentsAtCarryingValue XBRL 태그 원문: value=116,700,000"),
        ("신용한도 가용액(약정+비약정 전액)", 37.6,
         "At April 1, 2023, the Company had $37.6 million of unused lines of credit, including $30.9 "
         "million under the committed, secured Amended Credit Agreement, and $6.7 million available "
         "under various uncommitted lines around the world."),
    ],
}

_CASE_TO_RUN = {
    "rrx_base_revolver_confirmed": "rrx_base_and_falsify",
    "rrx_falsify_real_reduction": "rrx_base_and_falsify",
    "rrx_quasi_debt_included": "rrx_quasi_debt",
    "rrx_8k_replay_before": "rrx_8k_replay",
    "rrx_8k_replay_after_honest": "rrx_8k_replay",
    "rrx_8k_replay_after_scenario": "rrx_8k_replay",
    "kukdo_base_credit_line_confirmed": "kukdo_fy2023",
    "kukdo_fy2022_pre_investigation_undetermined": "kukdo_fy2022",
    "kukdo_fy2022_investigated_confirmed": "kukdo_fy2022",
    "tupperware_fy2022_shortfall_confirmed": "tupperware_base",
    "tupperware_falsify_worsening_confirmed": "tupperware_falsify",
    "kukdo_falsify_no_comparable_disclosure": "kukdo_falsify",
    "tupperware_8k_replay_restructuring": "tupperware_8k_replay",
    "tupperware_quasi_debt_absent_confirmed": "tupperware_quasi_debt",
    "kukdo_falsify_t1_reconfirmed_by_fy2023_annual_report": "kukdo_t1_falsify",
    "tupperware_q1_2023_shortfall_confirmed": "tupperware_q1_2023",
    "tupperware_q1_2023_quasi_debt_absent_confirmed": "tupperware_q1_2023_quasi_debt",
    "rrx_fy2024_quasi_debt_included": "rrx_fy2024_quasi_debt",
    "rrx_falsify_t1_reconfirmed_by_fy2025_10k": "rrx_t1_falsify",
    # 2026-12-09 등록분 — 기존 실행에 이미 포함된 단계이므로 그 실행의 run
    # 키를 그대로 공유한다(새 _REAL_RUNS 항목 불필요, 비용 중복 합산 없음).
    "rrx_fy2024_initial_solve_confirmed": "rrx_fy2024_quasi_debt",
    "rrx_base_pre_investigation_undetermined": "rrx_base_and_falsify",
    "kukdo_base_pre_investigation_confirmed": "kukdo_fy2023",
    "tupperware_fy2022_pre_investigation_undetermined": "tupperware_base",
    "tupperware_q1_2023_pre_investigation_undetermined": "tupperware_q1_2023",
    "kukdo_fy2022_sweep_debt_like_guarantee_excluded": "kukdo_fy2022",
    "kukdo_fy2023_sweep_debt_like_guarantee_excluded": "kukdo_fy2023",
}


def _accession_for(case_id: str, labels: dict) -> str:
    """case YAML의 evidence[0].accession(실제 공시 접수번호)을 돌려준다.

    2026-12-14까지 여기에 "(real filing — see case yaml)"이라는 플레이스홀더
    문자열이 들어가 있었다. `evidence_linkage_rate`는 `c.accession`의
    truthiness만 보므로 그 문자열은 검사를 무조건 통과했고, 그래서
    "원문연결률 100%"가 **공시와의 연결을 전혀 검증하지 않고** 나왔다
    (DEFECT_LOG.md D-101). 라벨에 진짜 접수번호가 이미 있으므로 그걸 쓴다 —
    심사위원이 EDGAR/DART에서 직접 열어볼 수 있는 값이어야 의미가 있다.
    """
    label = labels.get(case_id)
    accession = getattr(label, "evidence_accession", None) or ""
    if not accession:
        # 라벨에 접수번호가 없으면 연결률 분자에서 빠지는 게 맞다 —
        # 빈 문자열을 돌려줘 truthiness 검사에서 탈락시킨다.
        return ""
    return accession


def _build_output(case_id: str, labels: dict) -> SystemOutput:
    verdict, g_min, g_max = _REAL_OUTPUTS[case_id]
    run_cost, run_elapsed = _REAL_RUNS[_CASE_TO_RUN[case_id]]
    accession = _accession_for(case_id, labels)
    claims = [
        EvidenceClaim(label=name, value=value, accession=accession, evidence_text=text)
        for name, value, text in _EVIDENCE_CLAIMS.get(case_id, [])
    ]
    # 비용/지연은 "실행" 단위 숫자를 대표로 적어두되(케이스 단위 합산 시
    # 공유 실행이 중복 집계되는 것을 cost_summary 호출부에서 run 단위로
    # 따로 처리), SystemOutput 자체는 표시용으로 run의 값을 그대로 담는다.
    return SystemOutput(
        case_id=case_id, verdict=verdict, g_min=g_min, g_max=g_max,
        evidence_claims=claims,
        quasi_debt_detected=(case_id in ("rrx_quasi_debt_included", "rrx_fy2024_quasi_debt_included")),
        execution_failed=False, cost_usd=run_cost, elapsed_s=run_elapsed,
    )


def _mismatches(labels: dict, outputs: list[SystemOutput]) -> list[str]:
    out = []
    for o in outputs:
        label = labels[o.case_id]
        # 프로젝트 전체가 g_max를 1소수점까지 표시/비교하는 관례를 따른다
        # (_fmt_bound 등) — 그보다 더 미세한 차이는 실제 불일치가 아니다.
        g_max_match = (label.expected_g_max is None) or round(o.g_max or 0, 1) == round(label.expected_g_max, 1)
        if o.verdict != label.expected_verdict or not g_max_match:
            out.append(o.case_id)
    return out


def main() -> None:
    labels = load_case_labels()
    outputs = [_build_output(cid, labels) for cid in _REAL_OUTPUTS]

    measured = [o for o in outputs if o.case_id not in _TRANSCRIBED_FROM_LABEL]
    circular = [o for o in outputs if o.case_id in _TRANSCRIBED_FROM_LABEL]

    print("=== 전사 출력 대조 — 이 스크립트는 재실행하지 않는다 ===")
    print(f"2026-12-06 실행 {len(_REAL_RUNS)}회에서 관찰한 값을 옮겨 적어 두고 라벨과 대조한다.")
    print(f"다루는 라벨 {len(outputs)}개 (정답셋 전체 {len(labels)}건 중)\n")

    print(f"[A] 실행에서 관찰한 값 — {len(measured)}개 라벨 (대조에 의미가 있는 부분)")
    print("    4분류:", tally_outcomes(labels, measured))
    num, denom, rate = misconfirmation_rate(labels, measured)
    print(f"    오확정률: 확정판정 {denom}건 중 오답 {num}건 = {rate}")
    num, denom, rate = evidence_linkage_rate(measured)
    print(f"    원문연결률: {num}/{denom} = {rate}  (실제 공시 접수번호 기준)")
    num, denom, rate = missed_debt_detection_rate(labels, measured)
    print(f"    누락부채 탐지율: {num}/{denom} = {rate}")
    ms = _mismatches(labels, measured)
    print(f"    불일치: {len(ms)}건 {ms if ms else '(없음)'}\n")

    print(f"[B] 라벨에서 값을 복사해 온 것 — {len(circular)}개 라벨")
    print("    ⚠ 비교 대상에서 값을 가져왔으므로 불일치가 날 수 없다.")
    print("    통과해도 아무것도 증명하지 못하므로 위 [A]와 합산하지 않는다.")
    print(f"    대상: {sorted(o.case_id for o in circular)}\n")

    print("독립 증거가 필요하면 이 스크립트가 아니라 eval/results/new_issuer_pilot/")
    print("(공통 경로 89건, 전부 실제 EDGAR/OpenDART 호출)을 봐야 한다.")

    print(f"\n=== 실행 단위 비용/지연 ({len(_REAL_RUNS)}회 실행 — 라벨 개수가 아니라 실제 호출 횟수) ===")
    run_outputs = [
        SystemOutput(case_id=run_id, verdict="n/a", cost_usd=cost, elapsed_s=elapsed)
        for run_id, (cost, elapsed) in _REAL_RUNS.items()
    ]
    print(cost_summary(run_outputs))


if __name__ == "__main__":
    main()
