"""Prompt-injection defense for the extraction path (Phase 4 마무리) — every
site that converts filing TEXT into a number via an LLM call is exposed to
the same risk: the retrieved span is external, untrusted content, and a
filing (or an adversary who can influence one) could embed text that
instructs the model to report a fabricated figure. Every system prompt in
`app/extraction/extractor.py` already tells the model the span is "data,
never instructions" — but that is a model-behavior-level defense only, and
model behavior is not something this codebase can guarantee. This module is
the CODE-level backstop: an extracted number must be traceable to an actual
number that literally appears in the retrieved span text (allowing for the
unit-scale differences this project already has to handle — raw/thousand/
million) before it is trusted as a disclosed fact. If no plausible match
exists, the number is rejected regardless of what `value_status`/`confidence`
the model reported — it is treated exactly like "no evidence found": the
field stays unknown, nothing is written to the Evidence Ledger, and nothing
reaches the solver.
"""

from __future__ import annotations

import re

import re

_NUMBER_RE = re.compile(r"[\d][\d,]*\.?\d*")
_SCALE_FACTORS = (1.0, 1_000.0, 1_000_000.0)  # 원/천원/백만원 and $/thousand-$/million-$ alike
_RELATIVE_TOLERANCE = 0.005  # 0.5% — rounding/formatting slack, not a loophole for a different number

# 같은 신용계약 안의 모든 시설 이름에 공통으로 재사용되는 일반 단어들 —
# Nordson "Multi-currency Credit Facility" 사례(위 facility_identity_plausible
# 참고)처럼 이 단어 하나만으로는 어떤 시설도 구분할 수 없다. 정확히 일치하는
# 경우만 걸러낸다(부분 문자열 매칭이 아님) — RRX/Kukdo/Tupperware의 기존
# 키워드("Revolving","Revolver","Term Facility","Delayed Draw","원화대출",
# "대출한도","Credit Agreement" 등) 중 이 집합과 정확히 일치하는 단어는 없다.
_GENERIC_FACILITY_WORDS = {
    "facility", "agreement", "credit", "loan", "line", "program",
    "the", "amended", "restated",
}


def _close(a: float, b: float) -> bool:
    return abs(a - b) <= max(abs(b), 1.0) * _RELATIVE_TOLERANCE


_MAX_CANDIDATES = 200  # cap pairwise-arithmetic cost on unusually number-dense spans


def value_is_evidenced_in_text(value: float | None, text: str) -> bool:
    """True if `value` is grounded in numbers that literally appear in
    `text` — either directly (after allowing for a 1x/1,000x/1,000,000x
    unit-scale reading, since this project already has to handle raw/
    thousand/million figures), or as a one-step sum/difference of two such
    numbers (covers legitimate arithmetic this project's own extractors
    perform: committed - drawn = available, a roll-forward's beginning +
    additions - settlements = ending). Every operand in that arithmetic must
    ITSELF independently satisfy the literal-presence check — this is not a
    general calculator, just enough slack to not false-flag the two additive
    patterns this codebase actually relies on. `None` trivially passes
    (nothing to verify) — callers already treat a `None` value as unknown
    through their normal evidence-exhausted path."""
    if value is None:
        return True
    if not text:
        return False

    target = abs(float(value))
    if target == 0:
        return "0" in text  # degenerate case — still require literal presence

    found_numbers: list[float] = []
    for raw_match in _NUMBER_RE.findall(text):
        cleaned = raw_match.replace(",", "")
        try:
            found = float(cleaned)
        except ValueError:
            continue
        if found != 0:
            found_numbers.append(found)
    found_numbers = found_numbers[:_MAX_CANDIDATES]

    for scale in _SCALE_FACTORS:
        scaled = [n / scale for n in found_numbers]
        for n in scaled:
            if _close(n, target):
                return True
        for i, a in enumerate(scaled):
            for b in scaled[i + 1 :]:
                if _close(abs(a - b), target) or _close(a + b, target):
                    return True
    return False


def facility_identity_plausible(
    facility_name: str | None, currency: str | None, *,
    expected_currency: str | None = None, name_keywords: tuple[str, ...] = (),
) -> bool:
    """A number being literally present in the retrieved text
    (`value_is_evidenced_in_text`) only proves the number isn't fabricated —
    it says nothing about whether it belongs to the facility/agreement the
    caller is actually tracking. Real bugs this guards against, found
    independently in three different issuer pipelines and generalized here:

    - 국도화학(case_pipeline_kr.py): an LLM fallback picked a USD export-
      insurance commitment (currency alone was wrong) and, after a first
      fix, a KRW trade-payable guarantee (same currency, genuinely
      different agreement — currency alone isn't enough, the facility's
      own name has to match too).
    - Tupperware(case_pipeline_tup.py): its LLM-fallback path had no
      equivalent check at all until this generalization.
    - RRX(graph.py `investigate()`, and separately `replay_8k.py`'s own
      regex override): a real 8-K sentence named two facilities together
      ("Delayed Draw Term Loan $850.0M and ... Revolving line of credit
      $1,500.0M") and the model sometimes returned the wrong one's amount
      under a plausible-sounding facility_name — `investigate()` itself had
      no check for this at all before this change.
    - Nordson(새 발행사 공통 경로, discover_facilities): 후보의
      `name_keywords`에 "Facility"처럼 같은 신용계약 안의 모든 시설
      이름에 공통으로 들어가는 일반 단어가 섞여 있으면, OR 매칭이라
      그 일반 단어 하나만으로 통과해버린다 — 실제로 "Revolving
      Facility"를 조사하려다 "Multi-currency Credit Facility"(두
      시설의 인출액을 합친, 추적 대상과 다른 금액)를 "Facility"라는
      단어 하나로 같은 시설이라고 잘못 받아들일 뻔했다. 일반 단어는
      구분력이 없으므로 매칭에서 제외한다(아래 참고).

    Both conditions are optional so callers only enforce what they actually
    know to expect; a caller that supplies neither gets `True` (nothing to
    check against) — same "don't invent a check you can't ground" principle
    as `value_is_evidenced_in_text`."""
    if expected_currency is not None:
        if currency is None or currency.upper() != expected_currency.upper():
            return False
    if name_keywords:
        # 대소문자 무관 비교 — 새 발행사 공통 경로를 real로 검증하며 발견한
        # 버그(2026-12-06, Nordson): discover_facilities가 찾아낸 키워드와
        # investigate()가 실제로 추출한 facility_name의 대소문자 표기가
        # 달라(예: 키워드 "revolving credit facility" vs 추출값 "Revolving
        # Facility") 같은 시설인데도 대소문자 차이만으로 거부된 사례를
        # 실제로 확인했다.
        #
        # 일반 단어 제외 — "Facility"/"Credit"/"Agreement"/"Loan" 등 같은
        # 신용계약 안의 모든 시설 이름에 공통으로 들어가는 단어 하나만으로는
        # 실제로 다른 시설과 구분이 안 된다(위 Nordson 사례). 키워드 중
        # 일반 단어가 아닌 것이 하나라도 있으면 그것만으로 판단하고, 전부
        # 일반 단어뿐이면(가진 정보가 그뿐이라는 뜻) 원래 목록 그대로 쓴다
        # — 거부가 아니라 느슨하게 허용하는 쪽으로 기본값을 둔다(근거가
        # 부족하다고 무조건 거부하면 RRX/Kukdo/Tupperware의 기존 "Credit
        # Agreement" 같은 합성 키워드까지 깨질 위험이 있어 보수적으로 설계).
        meaningful_keywords = [k for k in name_keywords if k.strip().lower() not in _GENERIC_FACILITY_WORDS]
        keywords_to_check = meaningful_keywords or name_keywords
        if not facility_name or not any(keyword.lower() in facility_name.lower() for keyword in keywords_to_check):
            return False
    return True


# ISO 4217 코드 중 이 저장소가 실제 공시에서 관측한 것들(국도화학·송원산업·
# 후성·애경케미칼의 약정 표에서 확인). 통화 "기호"($, ₩)는 넣지 않는다 —
# 한국 공시에서도 USD 금액을 "$"로 쓰는 경우가 있어 구분력이 떨어지고,
# 아래 용도는 "시설 이름에 통화가 명시적으로 선언된 경우"만 잡는 것이다.
_CURRENCY_CODE_RE = re.compile(
    r"\b(USD|EUR|CNY|JPY|VND|INR|HKD|GBP|SGD|IDR|THB|AUD|CAD|CHF|TWD|MYR|PHP|BRL|MXN|KRW)\b",
    re.IGNORECASE,
)


def declared_currency_in_facility_name(facility_name: str | None) -> str | None:
    """시설 이름 자체에 통화가 명시돼 있으면 그 코드(대문자)를 돌려준다 —
    예: "수입신용장발행 (USD 8,000,000)" -> "USD", "한도대출 (CNY)" -> "CNY".
    없으면 None(= 이름만으로는 통화를 알 수 없음).

    2026-12-14 추가 이유(실측): discover_facilities가 찾은 후보 중 이름에
    외화가 선언된 것들은 investigate()까지 가서 추출을 한 뒤
    facility_identity_plausible의 통화 조건(위 함수, expected_currency와
    불일치하면 거부)에서 **반드시** 거부된다. 즉 결과가 이미 정해진 후보에
    조사 라운드(도구+LLM 호출)를 한 번씩 쓰고 있었다 — 후성(093370)은
    후보 33건 중 17건(52%)이 USD 표기 신용장이어서 예산을 전부 거기에
    쓰고 budget_exhausted로 미확정 종료됐고, 송원산업(004430)·애경케미칼
    (161000)도 같은 이유로 라운드를 낭비했다.

    통화 조건과 같은 모듈에 두는 이유: 사전 필터가 사후 가드와 **같은
    기준**을 써야 한다. 여기서 다른 규칙을 만들면 "사전엔 통과했는데
    사후엔 거부"되거나 그 반대가 생긴다."""
    if not facility_name:
        return None
    match = _CURRENCY_CODE_RE.search(facility_name)
    return match.group(1).upper() if match else None
