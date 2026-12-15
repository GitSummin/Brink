# 평가 결과 저장소 — 재호출 없이 확인하는 위치

이 디렉터리는 **실제로 실행 완료한** 결과를 그대로 저장한 것이다 — 재실행하지 않고도 그대로 열어 볼 수 있다. 각 결과가 어떤
사전 등록 문서의 결과인지는 아래에 함께 표시한다.

## new_issuer_pilot/ — 5개사 블라인드 파일럿 (사전 등록: `eval/NEW_ISSUER_PILOT.md`)

FLS.json·AOS.json·NDSN.json·ROP.json·DBD.json — 공통 경로(graph.py)의
`start_case`/`resume_case`를 실제로 호출한 전체 결과(trace, resolved_resources,
credit_facility_candidates, cost_usd_used 등 원본 그대로). 각 평가의
5개 버그 수정을 **모두 반영한 최종 재실행 결과**다(NDSN/ROP는 각각
$787.5M/$2,644.0M로 원문과 정확히 일치, FLS/AOS/DBD는 수정 전후 동일).

## recall5/recall5_final.json — Recall@5 측정 (사전 등록: `eval/RECALL5_PILOT.md`)

8개 티커(RRX/DUK/CHTR/DIS/PFE/WMB/NEE/MAR)에 대한 검색 적중(Recall@5)·
추출 정확도 최종 결과 — 6번째 버그(검색창 폭) 수정 반영 후.

## roll_forward/ — 부채 증감 검증(check_roll_forward 실제 연결)

- **xbrl_13_issuers.txt**: 13개사(RRX/DUK/CHTR/PFE/WMB/NEE/NDSN/ROP/HCA/
  CCL/RCL/NCLH/AAL)에 대해 `verify_debt_rollforward_from_xbrl`(XBRL 경로,
  태그 확장 후 최종본)만으로 얻은 결과 — **일치 6**(RRX·DUK·CHTR·PFE·NEE·
  NDSN) · **불일치 1**(HCA, 5.70% — "비유동 장기부채만 비교"라는 범위
  제한이 debt_scope 필드 자체에 명시됨, 전체 부채에 대한 결론으로 표시
  되지 않음) · **검증 불가 6**(WMB·ROP·CCL·RCL·NCLH·AAL).
- **filing_text_fallback_7issuers.txt**: 위 검증 불가 6개사 + VZ(XBRL로도
  검증 불가인 추가 사례) 총 7개사에 대해 공시 주석/현금흐름표 텍스트
  보완(`verify_debt_rollforward_from_text`, LLM은 표·행·열·단위 위치만
  찾고 코드가 리터럴 재검증·숫자 추출·단위 적용·ε 계산)을 real로 시도한
  결과 — **7개사 전부 여전히 검증 불가**. 솔직한 결과다: XBRL에 없는
  데이터가 자유 텍스트에 깨끗하게, 네 요소(기초·발행·상환·기말)를 모두
  갖춘 "증감표" 형태로 다시 나타나는 경우를 이번에 테스트한 범위에서는
  찾지 못했다(비교 대상 수치는 있지만 "증감표"로 연결되어 서술되지
  않거나, 개별 채권 단위로만 나열돼 있어 집계 합계가 따로 없는 경우가
  대부분). 사유는 발행사별로 다르게 기록돼 있다(예: WMB는 모회사와
  보증 자회사의 현금흐름표가 같은 공시에 섞여 있어 검색이 자회사 쪽을
  집어오는 문제가 재현됨).

## 52개사 코호트 — 실행 완료분과 미실행분 구분

**52개사 "전체 실행"은 이 평가 단계에서 하지 않았다.** 평가별로 실제
수행한 건수:

| 평가 종류 | 52개사 코호트 내 건수 | 비고 |
|---|---|---|
| 결정론적 라벨 재현(`labels.csv`) | 52/52 | 코호트 자체 XBRL 수치로 재계산, 52행 전부 일치(`eval/COHORT_52_AUDIT.md` §1) |
| Recall@5 검색 측정 | 8/52 | RRX·DUK·CHTR·DIS·PFE·WMB·NEE·MAR |
| 부채 증감 검증(XBRL+주석) | 12/52 | RRX·DUK·CHTR·PFE·WMB·NEE·HCA·CCL·RCL·NCLH·AAL·VZ |
| 공통 경로 전체 분석(`discover_facilities`+`investigate`) | 0/52 | NDSN·ROP·FLS·AOS·DBD는 52개사 코호트에 **포함되지 않음**(별도 5개사 블라인드 파일럿) |
| 위 어느 것도 실행 안 함(자료만 확보) | 38/52 | — |

Recall@5·부채 증감 검증을 합쳐 실제로 Brink 경로를 **최소 1회 real로
거친 코호트 발행사는 14개사**(RRX·DUK·CHTR·PFE·WMB·NEE 6개사는 두
평가 모두 거침, HCA·CCL·RCL·NCLH·AAL·VZ 6개사는 부채 증감 검증만,
DIS·MAR 2개사는 Recall@5만). 나머지 38개사는 CSV 원자료 확보 단계
그대로다 — 52개사 전체 유료 실행은 예상 호출 수·비용·중단 기준을
먼저 보고한 뒤 별도 승인을 받아야 진행한다.

### Recall@5 분자·분모(사전 등록: `eval/RECALL5_PILOT.md`)

8개 티커 사전 등록, DIS는 XBRL 전용 공시라 **분모에서 제외**(원문 검색
대상 자체가 아님) → **분모 7, 분자 7(100%)** — 윈도우 폭 확장(6번째
버그 수정, 1500→4500자) 이후 7개 전부 적중. 수정 전에는 분자 2(NEE·MAR)
였다 — 나머지 5건의 "미적중" 중 실제로는 2건(RRX·PFE)이 평가 스크립트
자체의 공백 처리 버그였고, 진짜 운영 코드 버그는 3건(DUK·CHTR·WMB)뿐
이었다(상세: `eval/RECALL5_PILOT.md` "실행 결과" 절).

### RRX: 부채 증감 "검증 불가" → "일치"로 바뀐 근거

XBRL 1차 시도(단일 태그 `ProceedsFromIssuanceOfLongTermDebt`/
`RepaymentsOfLongTermDebt`만 확인)에서는 RRX가 이 두 태그에 매칭되는
duration 사실이 없어 검증 불가로 분류됐다. 실제 원문을 대조한 결과
RRX는 **같은 정보를 다른 태그로 나눠 보고**하고 있었다 — 리볼빙 시설
인출·상환은 `ProceedsFromLongTermLinesOfCredit`/
`RepaymentsOfLongTermLinesOfCredit`로, 그 외 장기부채 상환은
`RepaymentsOfOtherLongTermDebt`로 별도 태깅. 이 세 태그 변형을 발행·
상환 합산 대상에 포함(장기부채로 명시된 태그만, PFE 사례로 확인된
"진짜 단기부채"와의 범위 혼동은 배제)하자 RRX는 **일치**(ε=40.4M,
기초 대비 0.74%)로 재분류됐다 — 데이터가 없던 게 아니라 태그 변형을
놓쳤던 것이다. 상세: `app/solver/roll_forward_verification.py`의
`_ISSUANCES_TAGS`/`_REPAYMENTS_TAGS` 주석과 커밋 `f1ab802`.

### 개선에 사용한 회귀 사례 vs 개선에 사용하지 않은 표본

| 구분 | 발행사 | 역할 |
|---|---|---|
| **개선에 사용한 회귀 사례** | NDSN, ROP | 6개 버그(검색 창 폭·일반 단어 과매칭·단위 정규화 등)를 실제로 발견·수정하는 데 쓰인 발행사 — 수정 후 "같은 입력에서 같은 버그가 재현되지 않는지" 확인하는 용도 |
| **개선에 사용하지 않은 표본(out-of-sample)** | FLS, AOS, DBD, 그리고 Recall@5·부채 증감 검증의 나머지 모든 티커(DUK·CHTR·DIS·PFE·WMB·NEE·MAR·HCA·CCL·RCL·NCLH·AAL·VZ) | 수정 작업에 전혀 쓰이지 않은, 처음부터 독립적으로 검증한 발행사 — 이 표본에서 나온 결과(Recall@5 7/7, 부채 증감 검증 일치 6·불일치 1)가 수정의 일반화 여부를 보여준다 |
| **교차검증 앵커** | RRX | 72건 정밀셋과 겹치는 유일한 발행사 — 수정에는 쓰이지 않았지만 이미 독립적으로 검증된 발행사라는 점에서 두 표본군 사이의 다리 역할 |

### 부채 증감 검증 호출의 비용·시간 — 전체 사용량 포함 여부

- **비용**: `verify_roll_forward` 노드는 핵심 조사 루프가 읽는
  `cost_usd_used`(건당 예산 게이트, $3 한도)에는 **포함시키지 않는다**
  (의도적 — 포함시켰다가 기존 다단계 조사 테스트 2건이 budget_exhausted로
  조기 종료되는 회귀를 실제로 겪었다). 대신 `roll_forward_verification.cost_usd`
  로 따로 기록하고, API 레이어(`approve_case_endpoint`)가 서버 전역 일일
  예산 집계(`record_cost`)에는 이 값을 **합산해서** 반영한다 — 전역
  과금 안전장치는 실제 지출을 빠뜨리지 않는다. XBRL 경로만 타면 비용은
  $0(LLM 호출 없음), 공시 주석 보완까지 가면 건당 약 $0.01 수준.
- **시간**: 공통 경로(graph.py, LangGraph)는 **애초에 어떤 노드에도
  벽시계(wall-clock) 시간 상한이 없다** — `app/orchestration/budget.py`의
  240초 상한은 구 선형 파이프라인(`case_pipeline.run_case`, `/api/cases/run`
  전용)에만 적용되고 graph.py 자신의 docstring에 이미 "wall-clock 게이팅은
  이 그래프에서 하지 않는다"고 명시돼 있다(새로 생긴 제약이
  아니라 설계 초기부터의 범위). `verify_roll_forward`도 다른 모든 노드와
  마찬가지로 이 공백의 적용을 똑같이 받는다 — 새로 만든 공백이 아니다.
