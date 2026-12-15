# 직접 확인하기

README가 "무엇을 하는가"를 적었다면, 이 문서는 **그게 실제로 그렇게 도는지
직접 눌러 보는 방법**입니다. 화면과 API 양쪽으로 적었습니다.

API 키 없이 확인할 수 있는 것과, 키가 필요한 것을 구분해 두었습니다.

| | 키 필요 | 비용 |
|---|---|---|
| 저장된 판정·근거·PDF 열람 (§1~§4) | 없음 | 0 |
| 범위 승인 화면까지 (§5) | 없음 | 0 |
| 새 발행사 실제 분석 (§6) | `ANTHROPIC_API_KEY` | 건당 중앙값 $0.01 |

아래 명령은 **배포본에 그대로 붙여넣어** 확인할 수 있습니다.

```bash
# 배포본 — 인증 없이 바로 됩니다
export B=https://brink.up.railway.app
export A=""

# 직접 띄운 서버로 확인한다면(기본값은 Basic Auth가 켜져 있습니다)
# export B=http://localhost:8000
# export A="-u $DEMO_BASIC_AUTH_USER:$DEMO_BASIC_AUTH_PASS"
```

---

## 1. 판정과 근거 — 숫자에 출처가 붙어 있는가

가장 강한 사례부터 엽니다. 삼성중공업(010140)은 **부족액이 범위가 아니라
한 점으로** 떨어진 건입니다 — 미확인 변수가 하나도 없다는 뜻입니다.

**화면** `/analysis?view=010140`

| 보이는 것 | 값 |
|---|---|
| 판정 | 부족확정 |
| 부족액 | 681,875 백만원 (하한 = 상한) |
| 12개월 상환 의무 D | 1,454,489.7 |
| 현금성 자산 | 772,614.6 |

근거 표의 각 줄에 **원문 보기** 링크가 있습니다. 눌러서 금융감독원 공시
원문이 열리는지 확인하세요 — 수치 기준일과 공시 접수일이 **다른 날짜로**
따로 표시됩니다.

**API**

```bash
curl $A "$B/api/cases/catalog/010140/saved-result" | jq '.state | {
  final_verdict, final_g_min, final_g_max, d_value, cash_value, filing_accession
}'
```

저장된 결과를 그대로 읽습니다 — **재호출이 없어 비용이 들지 않습니다.**

---

## 2. 스스로 뒤집은 판정 — 결론을 내고 끝내지 않는가

파트론(091700)은 사업보고서 기준으로는 충족확정이었습니다. 그 뒤에 나온
분기보고서를 **같은 XBRL 태그로** 다시 읽어 단기차입금이 늘어난 것을 확인하고
스스로 판정을 뒤집었습니다.

**화면** `/analysis?view=091700` → **후속 공시 재검토** 항목

```
'분기보고서 (2026.09) 2026-11-16'의 동일 태그(단기차입금)로 D 재대조 —
43,126.8 → 79,562.1 (증가 36,435.2) 반영해 재계산,
판정 반전: sufficiency_confirmed → shortfall_confirmed
```

같은 패턴으로 판정이 뒤집힌 건이 **4건**(091700 · 014820 · RCL · TAP)
있습니다. 뒤집히지 않고 재확인된 건은 48건입니다.

> 왜 "같은 태그로"인가 — 처음에는 후속 공시를 원문 검색으로 훑었는데,
> 132개 공시 중 88.6%에서 오탐이 났습니다. 지금은 원래 판정이 쓴 태그를
> 후속 공시에서 그대로 찾아 **수치만** 대조하고, 태그가 없으면 다른 값으로
> 대체하지 않고 "대조 불가"로 남깁니다.

---

## 3. 확정하지 못했을 때 — 빈손으로 끝나는가

**화면** `/questions`

미결 20건 중 17건에 실사 질의가 붙어 있습니다. 각 항목은 "**무엇을 얼마 이상
확인하면 판정이 확정되는가**"를 손익분기 금액과 함께 제시합니다 —
담당자가 발행사에 그대로 보낼 수 있는 형태입니다.

결정 항목 17종이 **전부 다릅니다**. 발행사마다 공시에서 읽어낸 자원이 다르기
때문이고, 템플릿이 아니라는 뜻입니다.

```bash
curl $A "$B/api/cases/open-questions" \
  | jq '{undetermined_total, with_question: (.with_question|length)}'
# → { "undetermined_total": 20, "with_question": 17 }
```

종료 사유도 구분해서 봅니다 — `evidence_exhausted`(공개 근거를 다 봤으나
확정 불가)와 `budget_exhausted`(조사 예산 소진)는 같은 미결이라도 뜻이
다릅니다.

---

## 4. 판정이 아직 유효한가

**화면** `/coverage`

저장된 모든 발행사에 대해 **분석 기준일 이후 접수된 공시가 있는지**를 전수
대조합니다. 공시 목록만 조회하므로 **비용이 들지 않습니다.**

```bash
curl $A "$B/api/cases/filing-coverage" \
  | jq '{checked, covered: (.covered|length), needs_review: (.needs_review|length)}'
# → { "checked": 91, "covered": 89, "needs_review": 0 }
```

직접 돌리려면:

```bash
python -m scripts.watchlist_check --out eval/results/watchlist.json   # 약 60초, 비용 0
```

---

## 5. 사람이 멈추는 지점 — 승인 전에는 호출하지 않는가

**이 절이 "단순 LLM 호출이 아니다"를 가장 직접적으로 보여줍니다.**

화면에서 발행사를 넣고 실행하면 **승인 화면이 떠서 멈춥니다.** 발행사·조회
기준일·판정 기준(τ)·준부채 포함 여부를 보여주고, 사람이 승인할 때까지
LLM을 한 번도 호출하지 않습니다. 거절하면 비용 0으로 끝납니다.

API로 그 흐름을 직접 확인할 수 있습니다.

```bash
# 1) 시작 — scope_approval에서 즉시 멈춘다 (비용 0)
curl $A -X POST "$B/api/cases" \
  -H "Content-Type: application/json" \
  -d '{"ticker":"RRX","as_of":"2026-12-03","tau":0.0}'
# → {"case_id": "...", "status": "pending_approval", "interrupt": {...}}

# 2) 재개 전 상태 — tool_calls_used 가 0이어야 한다
curl $A "$B/api/cases/<case_id>" | jq '{status, tool_calls_used, llm_calls_used}'

# 3) 승인 — 실제 호출은 여기서부터 시작된다
curl $A -X POST "$B/api/cases/<case_id>/approve" \
  -H "Content-Type: application/json" -d '{"approved":true}'
```

**2번에서 `llm_calls_used`가 0인 것**이 요점입니다.

하한이 확정되지 않았을 때는 `-∞` 같은 raw 값이 아니라
`final_g_min: null`, `final_g_min_unbounded: true`,
`final_g_min_label: "하한 미확정"` 형태로 내려옵니다 — 화면·PDF·API가
같은 표현을 씁니다.

---

## 6. 조사 루프를 단계별로 — `trace`

응답의 `trace` 배열이 각 단계의 범위·판정·근거를 그대로 담습니다.
RRX를 실제로 돌렸을 때의 기록입니다.

| step | stage | 내용 |
|---|---|---|
| 1 | `ingest` | D = 1,124.1 · 현금 = 521.7 — 신용시설은 아직 미확인 |
| 2 | `check_constraints` | 만기 태그(1,124.1)와 대차대조표 태그(24.1)가 97.9% 불일치 → 플래그 |
| 3 | `initial_solve` | **G_min 미확정, G_max = 602.4 → 미결.** 상한을 지어내지 않고 "모른다"를 그대로 반영 |
| 4 | `rank_unknowns` | 신용시설 가용액을 조사 대상으로 선택 — τ가 현재 범위 안에 있어 판정이 뒤집힐 수 있음 |
| 5 | `investigate` | 원문에서 `$1,500.0 million of available borrowing capacity` 확인 → 근거 스팬 저장 |
| 6 | `recompute` | **G_min = G_max = −897.6 → 충족확정** |
| 7 | `terminal` | 최종 판정 + 종료 사유 |

`tool_calls_used` · `llm_calls_used` · `cost_usd_used`도 함께 내려와
예산 소모 내역을 그대로 볼 수 있습니다. 이 실행은 LLM 호출 **1회**였습니다.

### 새 발행사를 직접 분석

`/analysis` → **새 발행사 분석** 탭 → 시장 선택 → 티커(또는 종목코드) 입력.
**준부채 점검**을 켜면 재무제표에 부채로 계상되지 않은 공급망금융 약정까지
찾아 상환 의무에 반영할지 판단합니다 — 세 관문(근거가 있는가 / 이미 보고된
부채와 겹치지 않는가 / 12개월 안에 지급 의무인가)을 각각 기록하고 전부
통과한 것만 반영합니다.

실측 예(Flowserve):

```
확인 금액 8.097 백만 달러  (SEC XBRL SupplierFinanceProgramObligation 8,097,000과 일치)
D       49.631 → 57.728
상한   −710.552 → −702.455
판정    충족확정 → 충족확정  (반영해도 뒤집히지 않음)
```

화면에 **반영 전후가 나란히** 뜨므로 "이 항목을 넣으면 판정이 어떻게
달라지는가"가 그대로 읽힙니다.

---

## 7. 결과물 — 신용 메모 PDF

결과 화면의 **신용 메모 PDF 다운로드**를 누르면 그대로 결재선에 올릴 수 있는
문서가 나옵니다.

- 명조 본문(한글 폰트 번들, 외부 CDN 요청 없음)
- 항목별 근거표 — 금액 · **수치 기준일** · **공시 접수일** · 접수번호 링크
- 검증 결과 — 반증 탐색 · 부채 증감 검증 · 종료 사유
- 조사 범위 — 조사 완료 / 미확인으로 남음 / 제외

파일명은 `삼성중공업(010140) 신용 메모 2026-12-11.pdf` 형태입니다.

> 출처가 **없는** 건은 빈칸으로 두고 "없는 출처를 지어내지 않고 비워 둡니다"
> 라고 화면·PDF 양쪽에 적습니다. 빈 열은 결핍을 드러내지만, 삭제된 열은
> 결핍조차 숨깁니다.

---

## 8. 키 없이 띄웠을 때 — 조용히 가짜로 가지 않는가

API 키 없이 서버를 띄우면 범위 승인 화면까지는 뜹니다(여기까진 LLM을 쓰지
않으므로). 승인하는 순간 **503으로 실패합니다.**

```
HTTP 503  서버에 Claude API 키가 설정되지 않았습니다:
          FixtureLLMClient requires an explicit fixture_key —
          no ANTHROPIC_API_KEY is set, so there is no live model to fall back to.
```

고정 응답으로 **조용히 대체되지 않는 것**이 요점입니다. 공개 API는 요청
스키마에서 `fixture_key`를 받지 않도록 막혀 있어 외부 호출자가 고정 응답을
요청할 방법도 없습니다.

---

## 9. 더 볼 것

| 문서 | 내용 |
|---|---|
| [README](../README.md) | 판정 파이프라인 · 신뢰성 장치 · 시장별 차이 |
| [VERIFICATION](../VERIFICATION.md) | 무엇이 어떤 분모로 검증됐는지 |
| [QUALITY](QUALITY.md) | 반복 결함의 다섯 축과 자동 점검 |
