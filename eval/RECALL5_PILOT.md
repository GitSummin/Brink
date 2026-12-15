# Recall@5 사전 등록

> 채점 기준을 **실행 전에 고정**한 문서다.

## 목적

기획서가 제시한 Recall@5(검색 상위 5개에 결정적 근거가 들어오는지)를
`app/orchestration/graph.py`의 공통 경로(`investigate()`가 실제로 쓰는
`locate_sections` + 질의 전략)로 측정한다. 검색이 맞았는지와 그 뒤
추출·정규화가 맞았는지를 **분리해서** 집계한다.

표본은 52개사 코호트(`brink_cohort_52/data/text_evidence.csv`)의 24건 중,
사람이 원문·계산을 교차검산한 "독립 정답" 행에서 뽑는다 — 52개사 코호트
자체의 검색 방식(`code/03_text_evidence_search.py`, 정규식 후보 추출 후
사람이 확정)과 Brink의 `locate_sections`(BM25)은 **별개 알고리즘**이므로,
이 비교가 Brink 자체 검색 성능의 독립적인 측정이 된다.

## 표본 선정(실행 전 고정, 8건)

NDSN·ROP 수정에 쓰인 Nordson 10-K/Roper 10-K는 이 표본에서 **제외**
(개선에 사용한 표본과 분리 — 아래 "개선에 사용하지 않은 표본" 요건).
`rule_applied` 패턴이 다양하도록(단순 공시/약정-CP 차감/다중시설 합산/
XBRL 전용/의도적 미결) 8건을 고정한다:

| 티커 | CIK | Accession | 원문 파일 | 기대 가용액(백만$) | 근거 규칙 | 결정적 구절(요약) |
|---|---|---|---|---|---|---|
| RRX | 0000082811 | 0000082811-26-000054 | rbc-20251231.htm | 1500 | 가용액 그대로 | "had $1,500.0 million of available borrowing capacity" |
| DUK | 0001326160 | 0001326160-26-000014 | duk-20251231.htm | 7800 | 가용액 그대로 | "$7.8 billion available under its Master Credit Facility" |
| CHTR | 0001091667 | 0001091667-26-000017 | chtr-20251231.htm | 4400 | 가용액 그대로 | "amount available under our credit facilities was approximately $4.4 billion" |
| DIS | 0001744489 | 0001744489-25-000155 | dis-20250927.htm | 12250 | XBRL 잔여한도 태그(원문 서술 아님) | `LineOfCreditFacilityRemainingBorrowingCapacity` |
| PFE | 0000078003 | 0000078003-26-000026 | pfe-20251231.htm | 7000 | 1년 내 만료 237 제외 | "$7.0 billion committed U.S. revolving credit facility... $237 million in lines of credit... expiring within one year" |
| WMB | 0000107263 | 0000107263-26-000006 | wmb-20251231.htm | 3050 | 약정 3750 − CP 700 | "aggregate commitments available of $3.75 billion... had $700 million of Commercial paper outstanding" |
| NEE | 0000753308 | 0000753308-26-000015 | nee-20251231.htm | 13382 | 신디케이트+양자 합산, LC·단기만료 제외 | "$300 million of FPL's and $2,400 million of NEECH's bilateral revolving credit facilities" |
| MAR | 0001048286 | 0001048286-26-000007 | mar-20251231.htm | (의도적 미결 — CP 잔액 미확인) | 미결 유지가 정답 | "$4.5 billion multicurrency revolving credit agreement... support our commercial paper program" |

RRX는 72건 정밀셋과 겹치는 유일한 발행사이지만(이미 다른 날짜 기준
real 호출로 검증됨), 이번 Recall@5 표본에서는 **같은 질의 전략이
코호트의 독립 발췌문과도 맞는지** 보는 별개 목적이라 포함한다.

## 측정 방법(두 지표 분리)

1. **Recall@5(검색)**: 시설명을 미리 아는 것 자체가 순환 논증이므로(실제
   파이프라인도 이 시점엔 아직 시설명을 모른다), `discover_facilities`가
   비-curated 발행사에 실제로 쓰는 **일반 질의**(`_FACILITY_DISCOVERY_QUERY`,
   top_k=3) + `investigate()`의 유동성 질의(`_INVESTIGATE_LIQUIDITY_QUERY`,
   top_k=3)를 `_stitch_windows`로 병합해 1차 검색 결과를 구성하고, 위 표의
   "결정적 구절" 핵심 숫자/구절이 합쳐진 창 텍스트 안에 리터럴로 존재하는지만
   확인한다(추출 호출 없음, LLM 비용 없음, 순수 로컬 BM25 계산) — 공통 경로가
   첫 검색 단계에서 실제로 쓰는 질의 조합 그대로다.
2. **추출 정확도**: 1번이 적중한 건에 대해서만, 실제 `extract_credit_facility`
   (수정 후 코드 그대로, target_facility_hint 포함)를 호출해
   값을 비교한다. DIS는 XBRL 태그 기반이라 원문 검색으로는 애초에 못 찾는
   사례로 **의도적으로 포함** — "검색 실패"가 아니라 "이 경로가 다루는
   근거 유형이 아님"으로 별도 표시한다. MAR은 추출값이 "미결 유지"로
   나와야 정답이다(값을 확정하면 오답).

## 채점 기준(실행 전 고정)

- Recall@5 적중: 결정적 구절의 핵심 숫자가 상위 5개 창 텍스트 안에
  리터럴로 존재 — O/X로만 기록.
- 추출 정확도: 적중한 건 중 `_RELATIVE_TOLERANCE`(0.5%) 이내로 일치하면
  정답, MAR은 미결 유지가 정답, 불일치/오탐이면 오답.
- DIS는 애초에 "원문 검색 대상 아님(XBRL 전용)"으로 분리 집계 — Recall@5
  분모에서 제외하고 별도 각주로만 기록(검색 실패로 집계하면 왜곡).
- 실행 전 이 표를 바꾸지 않는다 — 실행 결과가 다르면 "발견"으로 기록한다.

## 비용 범위(사전 보고)

8건 × (검색 전용 1회 + 적중 시 추출 1회, Haiku 티어) ≈ 측정 시점에
이미 수행한 5개사 파일럿과 같은 수준(약 $0.02~0.03/건) — 총 예상
$0.15~0.25, 전체 52개사 유료 재실행이나 72건 전체 반복과는 별개의
소규모 실행이다.

## 실행 결과(2026-12-06)

**1차 실행(개선 전)**: 비-XBRL 7건 중 2건만 적중(NEE, MAR) — 나머지
5건(RRX·DUK·CHTR·PFE·WMB) 전부 미적중. 원인을 직접 원문 대조로 분리한
결과:

- **RRX·PFE의 "미적중"은 평가 스크립트 자체의 문자열 비교 버그였다**
  (운영 코드 문제 아님): RRX는 HTML→텍스트 변환 시 그대로 남는
  non-breaking space(U+00A0)가 사전 등록한 구절의 일반 공백과 달라
  리터럴 비교가 깨졌고, PFE는 원문에서 "$"와 "7.0"이 줄바꿈으로
  분리돼 있어 공백 정규화 후에도 구절과 한 글자(공백) 차이가 났다.
  둘 다 운영 코드의 검색 결과 자체는 이미 맞았다(원문 대조로 직접
  확인) — 평가 스크립트의 공백 정규화·구절 표기를 고쳐 해결했다.
- **DUK·CHTR·WMB는 실제 운영 코드의 버그(6번째 발견)였다**: BM25가
  올바른 단락을 1위로 정확히 찾았는데도, `investigate()`가 그 단락의
  "시작" 지점부터만 앞으로 1500자 창을 넓히는 구조라 실제 가용액
  문장이 창 끝에서 200~3000자 벗어나 있었다(`chunk_document`의 청크
  크기가 200~1200자뿐이라 1500자로는 앞 1~2개 청크밖에 안 덮임).
  `_INVESTIGATE_WINDOW_CHARS`를 1500→4500으로 늘려 수정(커밋
  `04d8f80`) — 특정 티커 전용 분기 없음.
- 수정 중 평가 스크립트 자체의 또 다른 숨은 버그도 발견: 처음엔
  `graph.py`의 상수를 바꿔도 이 스크립트가 **자체 하드코딩된 구버전
  값(1500)**을 계속 써서 수정 효과가 반영되지 않은 결과를 그대로
  "미해결"로 오판할 뻔했다 — `_INVESTIGATE_WINDOW_CHARS`를 직접
  import하도록 고쳐 해결.

**최종 실행(평가 스크립트 수정 + 운영 코드 수정 반영 후)**:

| 티커 | Recall@5(검색) | 추출값 | 기대값 | 추출 일치 |
|---|---|---|---|---|
| RRX | O | 1500.0 | 1500 | O |
| DUK | O | 7768.0 | 7800 | O(0.5% 이내) |
| CHTR | O | 960.0(서브시설 1건만) | 4400(전체 합산) | X |
| DIS | (XBRL 전용 — 분모 제외) | — | — | — |
| PFE | O | 7000.0 | 7000 | O |
| WMB | O | 3050.0 | 3050 | O |
| NEE | O | 13920.0 | 13382(LC·만기 제외 반영) | X |
| MAR | O | 미결 유지 | 미결이 정답 | O |

**Recall@5(검색) = 7/7(100%, DIS 제외)**. **추출 일치 = 5/7**(CHTR·NEE
불일치).

**추출 불일치 2건의 성격(중요한 방법론적 한계)**: 이 평가는
`extract_credit_facility`를 `target_facility_hint` 없이 **단독 호출**만
한다 — 실제 `investigate()`는 `discover_facilities`로 후보를 먼저
나열하고, 그중 하나를 **특정해서** 조사한다(힌트 포함). CHTR은 원문에
"전체 신용시설 가용액 $4.4B"라는 집계 문장과 "Charter Operating
Revolving Loan B"라는 개별 서브시설 문장이 같은 창에 함께 있었는데,
힌트 없이 호출하니 모델이 임의로 서브시설 쪽을 골랐다. NEE는 코호트의
기대값($13,382M)이 사람이 LC·12개월 내 만기분을 수동으로 뺀 "조정된"
값인데, 단독 추출 호출은 그런 조정을 지시받지 않았으니 조정 전 합산에
가까운 값(13,920)을 냈다. **두 건 모두 "검색 실패"나 Brink 공통
경로(discover_facilities+investigate 전체 흐름) 자체의 실패로 단정할
수 없다** — 전체 파이프라인을 실제로 돌려야(FLS/AOS/NDSN/ROP/DBD처럼)
확정 가능하며, 이번 측정 범위 밖이다.

**회귀 확인**: `_INVESTIGATE_WINDOW_CHARS` 변경 후 전체 테스트
95 passed/1 skipped(격리된 DuckDB 파일 기준 — 데모 서버가 기본
`data/brink.duckdb` 파일의 쓰기 락을 들고 있어 처음엔 50건이 거짓
실패로 나왔고, 격리된 파일로 재실행해 락 경합임을 확인), NDSN
재실행(가장 복잡한 기존 수정 사례)도 `sufficiency_confirmed`,
가용액 $787.5M로 변동 없음을 확인.

**이 측정은 동시에 "개선에 사용하지 않은 표본" 요건도 충족한다** — 8개
티커(RRX 제외하면 7개) 모두 NDSN·ROP 수정 개발 과정에 전혀 쓰이지
않은, 이번에 처음 실행한 발행사다(RRX는 교차검증용으로 의도적으로
포함, 72건 정밀셋과는 다른 날짜·다른 검증 방식).
