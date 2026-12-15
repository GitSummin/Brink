"""OpenDART 국내 발행사 파이프라인 — 공시 조회 → 근거 추출·저장 → 기존
솔버(app.solver.milp) → 결과. 미국 LangGraph HITL 흐름과는 별개의 단순
선형 파이프라인(Phase 1 `case_pipeline.py`와 동일한 모양) — 국내 발행사
1곳 연동이 이번 범위이므로, 여러 미확인 변수를 우선순위 매겨 조사하는
루프(Phase 2 `graph.py`)는 여기서는 쓰지 않는다.

D(12개월 내 상환 의무)·현금은 OpenDART의 구조화 재무제표 API
(`fnlttSinglAcntAll`)에서 직접 가져온다 — EDGAR의 XBRL 개념 조회와 같은
역할로, LLM을 거치지 않는다. 가용 자원(신용한도 미사용액)만 공시 원문
주석에서 `extract_credit_facility`(기존 추출기 그대로 재사용 — 한국어
원문을 넣어도 동일 스키마로 추출)로 확인한다.

설계 차이(미국 파이프라인 대비, 의도적): `case_pipeline.py`는 초기 범위가
이미 확정(pre_verdict != "undetermined")되면 신용시설 조사를 건너뛴다 —
하지만 국내 1곳 연동 검증은 "공시 조회→근거 추출·저장→솔버→결과" 전체
체인이 실제로 연결되는지 보여주는 것이 1차 목적이므로, 이 파이프라인은
초기 판정과 무관하게 항상 신용한도 조사를 실행한다(`pre_g_min/pre_g_max`
→ `final_g_min/final_g_max`로 전후 비교 — 기존 LangGraph 엔진의 명명과
동일해 `desensitize_case_result`의 ±∞ 처리를 그대로 재사용).

단위 주의(실제 원문 확인 결과): 구조화 재무제표 API(`fnlttSinglAcntAll`)의
금액은 원(raw KRW) 단위이지만, 신용한도 주석은 원문에 "(원화단위 : 천원,
USD, EUR, CNY, INR)"로 별도 명시돼 있어 **천원** 단위다. LLM은 원문에
적힌 숫자를 그대로(천원 단위 그대로) 반환하므로 — EDGAR 8-K 재생 때와
같은 종류의 단위 불일치 — `_FACILITY_UNIT_DIVISOR`로 별도 정규화한다.

실제 원문으로 확인한 또 다른 문제: 국도화학의 약정사항 주석은 "약정사항의
종류"(원화대출한도/일반대출한도/당좌차월/외화대출한도/시설대출 등 5개)를
한 표에 나열하고, 그 아래 "약정한도"·"사 용 액" 행도 같은 순서로 5개씩
나열하는 **다열(多列) 표가 평문으로 평탄화**된 구조다. `extract_credit_facility`
스키마는 시설 1개만 추출하므로, 표 전체를 그대로 넘기면 LLM이 엉뚱한
시설(예: 외화대출한도, USD)을 집어서 틀린 통화·금액을 반환하는 걸 실제
호출로 확인했다. 좁힌 텍스트를 다시 LLM에 넘겨도(단위 안내 문구 포함)
숫자 포맷이 호출마다 일관되지 않는 걸(1,000배 차이) 실제로 확인했다 —
나누기 상수(`_FACILITY_UNIT_DIVISOR`)로 고정 정규화하는 값에 LLM의
비결정적 단위 변환을 또 얹으면 안 된다.

그래서 "원화대출한도" 행의 약정한도·사용액 숫자는 `_parse_won_facility_amounts`가
정규식으로 원문 그대로(쉼표 제거 외 가공 없음) 뽑고, **가용액=약정한도-사용액
계산은 코드가** 담당한다 — `draft_dd_questions`의 손익분기값을 항상 코드가
계산하고 LLM은 문구만 맡는 것과 같은 원칙(LLM이 숫자를 스스로 만들지
않음). 실제 Claude 호출로도 같은 좁힌 텍스트에서 독립적으로 같은 숫자
(90,700,000)를 재현함을 확인했다(docs/WALKTHROUGH.md 참고 — 교차검증 1회).
정규식이 맞지 않는 경우(다른 발행사·연도로 일반화 시)에는 기존
`extract_credit_facility`로 넓은 창 전체를 넘기는 경로로 자동 폴백한다 —
이번 1곳 큐레이션에 한정된 최적화이며 일반화하려면 재검증이 필요하다.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import date

from app.extraction.extractor import extract_credit_facility
from app.extraction.guard import facility_identity_plausible, value_is_evidenced_in_text
from app.extraction.schemas import FinancialObject
from app.ingestion.opendart_client import AccountFact, OpenDartClient, period_end_for_report
from app.ledger.repo import insert_evidence_span, insert_financial_object
from app.llm.client import get_llm_client
from app.orchestration.concept_resolver import propose_fallback_tag, record_inferred_tag, resolve_concept_tags
from app.orchestration.falsify import find_latest_subsequent_disclosure
from app.orchestration.investigation_policy import decide_continue_investigation
from app.retrieval.bm25_index import locate_sections
from app.solver.constraints import check_roll_forward
from app.solver.milp import UnknownVar, classify_verdict, solve_bounds

_WON_FACILITY_LABEL = "원화대출한도"
_LIMIT_RE = re.compile(r"약정한도\s*\n*\s*([\d][\d,]{5,})")
_USAGE_RE = re.compile(r"사\s*용\s*액\s*\n*\s*([\d][\d,]{5,})")
_FACILITY_NAME_KEYWORDS = ("원화대출", "대출한도")  # LLM이 추출한 facility_name이 추적 대상과 같은 시설인지 판단하는 느슨한 기준


def _is_tracked_won_facility(facility_name: str | None, currency: str | None) -> bool:
    """LLM 폴백이 돌려준 약정이 이 파이프라인이 추적하는 "원화대출한도"와
    같은 시설인지 — 통화(KRW)만 보면 안 된다는 걸 실제로 확인했다(실제
    버그: 한국무역보험공사와의 USD 단기수출보험계약을 잘못 집어 온 사례,
    그다음엔 같은 KRW인 매입채무 지급보증을 집어 온 사례). 공통 가드
    (`app.extraction.guard.facility_identity_plausible`)로 일반화됨 —
    같은 종류의 문제가 Tupperware·RRX에서도 발견돼 세 파이프라인 모두
    이 함수를 쓴다(각 모듈 docstring 참고)."""
    return facility_identity_plausible(
        facility_name, currency, expected_currency="KRW", name_keywords=_FACILITY_NAME_KEYWORDS,
    )


def _parse_won_facility_amounts(window_text: str) -> tuple[float, float] | None:
    """국도화학 FY2023 약정사항 표에 한정된 행 파싱(모듈 docstring 참고) —
    "원화대출한도" 뒤에 나오는 약정한도/사용액의 첫 순수 숫자(통화 접두사
    없는 것, 즉 KRW 행)를 쉼표만 제거하고 그대로 float로 변환한다. 단위
    (천원)는 그대로 유지 — 정규화는 호출부의 `_FACILITY_UNIT_DIVISOR`가
    전담."""
    if _WON_FACILITY_LABEL not in window_text:
        return None
    limit_match = _LIMIT_RE.search(window_text)
    usage_match = _USAGE_RE.search(window_text)
    if not limit_match or not usage_match:
        return None
    return float(limit_match.group(1).replace(",", "")), float(usage_match.group(1).replace(",", ""))


# D(d_current_debt)·현금 계정명은 고도화 1단계(2026-12-10)로
# concept_tag_candidates 테이블로 옮겼다 — resolve_concept_tags(..., "kr-dart")
# 참고(run_case_kr의 두 호출부). 기존 _D_ACCOUNT_NAMES=["유동성장기부채",
# "1년내상환예정장기차입금", "단기차입금"]·_CASH_ACCOUNT_NAMES=["현금및현금성자산"]는
# scripts/seed_concept_tags.py로 그대로 이전됨(값 변경 없음).
_SHORT_TERM_BORROWING_ACCOUNT_NAME = "단기차입금"  # D 계산에서 의도적으로 제외(범위 결정 — 아래 참고). 병행 시나리오 전용 조회라 concept 테이블과 별개로 유지.
_FACILITY_QUERY = "약정한도 대출한도 사용액 원화대출한도"
_FACILITY_UNKNOWN_NAME = "credit_line_availability"
_UNIT_LABEL = "백만원"  # 최종 보고 단위
_ACCOUNT_API_DIVISOR = 1_000_000  # 구조화 API는 원(raw KRW) 단위 -> /1e6 = 백만원
_FACILITY_UNIT_DIVISOR = 1_000  # 신용한도 주석은 원문이 천원 단위 -> /1e3 = 백만원
_FACILITY_WINDOW_CHARS = 1500  # BM25 최고점 위치부터 직접 슬라이스하는 창 크기(표 전체 포함 목적)

# 부채 증감 검증(roll-forward, 시장별 지원 확대 2026-12-09) — RRX·Tupperware의
# LongTermDebtNoncurrent/Current와 범위를 맞추기 위해 "장기차입금"(비유동)만
# 쓰고 사채(회사채)는 의도적으로 제외한다(미국 쪽도 BondsPayable 등은 별도
# 개념이라 LongTermDebt*에 섞지 않는 것과 동일한 경계). DART 응답은 기초(전기)
# 금액을 같은 행에 frmtrm_amount로 함께 내려주므로, EDGAR처럼 별도 시점
# 조회가 필요 없다 — LLM 호출도 전혀 없다(구조화 API만 사용). 계정명 자체는
# 고도화 1단계(2026-12-10)로 concept_tag_candidates 테이블로 옮겼다 —
# _build_roll_forward_scenario가 resolve_concept_tags("debt_noncurrent"/
# "debt_current"/"debt_issuances"/"debt_repayments", "kr-dart")로 조회한다
# (기존 값 "장기차입금"·"유동성장기부채"·증가/감소 4종은 변경 없이 그대로 이전됨).

_SCOPE_NOTE = (
    "범위 안내: 이 판정의 D(12개월 내 상환 의무)는 유동성장기부채(장기부채의 "
    "만기 스케줄)만 반영하며, 단기차입금(통상 롤오버되는 운영성 차입)은 "
    "제외합니다 — 미국 쪽 파이프라인이 상업어음/단기 운영자금을 제외하는 것과 "
    "같은 범위 설계입니다. 단기차입금을 포함했을 때의 결과는 아래 '단기차입금 "
    "포함 시' 시나리오에 별도로 표시합니다."
)

# --- 지급보증(계열사·종속기업 채무보증) 검토 — 단기차입금과는 서로 다른
# 항목이라 별도 섹션/별도 trace stage로 다룬다(섞지 않음, 사용자 요청).
# 2026-12-06 국도화학 FY2022 사업보고서 실제 원문으로 검증된 방법론을
# 일반화: ① "지급보증" 키워드로 위치를 찾고(locate_sections, 기존 방식과
# 동일) 그 뒤의 표를 코드로 직접 파싱(금액은 LLM이 아니라 코드가 집계 —
# 실제로 LLM 단독 집계가 400,000천원 오차를 낸 것을 확인했음, 아래 참고),
# ② 각 피보증 종속기업의 지분율을 "연결대상 종속기업 현황" 섹션에서 코드로
# 직접 파싱, ③ 지분율이 과반(통상적인 지배력 보유 기준, K-IFRS 1110)을
# 넘으면 "완전연결 대상이라 이미 연결 부채에 포함 — 중복 가산 방지"로
# 미반영 확정, 지분율을 못 찾거나 과반 이하면 '지급보증 확인 · D 반영
# 여부 미확인'으로 안전하게 유보한다(사용자 명시 요청).
_GUARANTEE_QUERY = "지급보증 채무보증 특수관계자 보증금액"
_GUARANTEE_ROW_RE = re.compile(
    r"지급보증\s*\n\s*([^\n]+?)\s*\n\s*([^\n]+?)\s*\n\s*((?:[A-Z]{3}\s*)?[\d][\d,]*)\s*\n\s*(\S*(?:은행|증권|금융|보험))"
)
_GUARANTEE_WINDOW_CHARS = 2500  # 국도화학 FY2022(10행) 실측 ~900자 — 여유 있게
_SUBSIDIARY_LIST_ANCHOR = "연결대상 종속기업 현황은 다음과 같습니다"  # OpenDART 사업보고서의 표준 문구(주석 1.2)
_OWNERSHIP_SEARCH_WINDOW = 2500
_FULL_CONSOLIDATION_PCT_THRESHOLD = 50.0  # 과반 — 지배력 보유로 간주해 완전연결(K-IFRS 1110)
_GUARANTEE_TRIGGER_PHRASE = "청구가 있을 경우"  # "피보증인의 청구가 있을 경우 지급" — 표준 조건부(claim-contingent) 문구


def _parse_guarantee_rows(window_text: str) -> list[tuple[str, str, float, str, str]]:
    """실제 OpenDART 사업보고서 표 구조(특수관계구분/구분/제공받은자/내용/
    보증금액/채권자가 평문 플래튼으로 6줄씩 반복)에서 (피보증인, 보증종류,
    금액, 통화, 채권자) 튜플을 코드로 직접 파싱한다 — 금액은 LLM에게
    맡기지 않는다(실제로 LLM 단독 호출이 7건 합계를 20,060,000천원이 아닌
    19,660,000천원으로 잘못 집계하는 것을 확인했음, 400,000천원 오차).
    국도화학 FY2022 실제 원문 10행 전부(KRW 7건+EUR/INR/USD 각 1건)를
    정확히 재현함을 테스트로 확인."""
    rows: list[tuple[str, str, float, str, str]] = []
    for debtor, gtype, amount_raw, creditor in _GUARANTEE_ROW_RE.findall(window_text):
        amount_raw = amount_raw.strip()
        fx_match = re.match(r"([A-Z]{3})\s*([\d,]+)", amount_raw)
        if fx_match:
            currency, amount_str = fx_match.group(1), fx_match.group(2)
        else:
            currency, amount_str = "KRW", amount_raw
        rows.append((debtor.strip(), gtype.strip(), float(amount_str.replace(",", "")), currency, creditor.strip()))
    return rows


def _ownership_pct(document_text: str, debtor_name: str) -> float | None:
    """피보증 종속기업의 지분율을 "연결대상 종속기업 현황" 섹션에서 찾는다
    — 전체 문서를 상대로 이름만으로 검색하면 무관한 섹션의 다른 숫자를
    잘못 집어 오는 걸 실제로 확인했다(예: Kukdo Chemical India를 전체
    문서에서 검색하면 지분율과 무관한 "22%"를 잘못 집음) — 그래서 반드시
    "연결대상 종속기업 현황" 표 바로 뒤의 창으로 검색 범위를 좁힌다."""
    core = re.sub(r"\(주\)|주식회사|Pvt\.?\s*Ltd\.?|㈜", "", debtor_name).strip()
    words = [w for w in re.split(r"\s+", core) if w]
    if not words:
        return None
    name_pattern = re.compile(r"\s*".join(re.escape(w) for w in words[:3]))
    for anchor_match in re.finditer(re.escape(_SUBSIDIARY_LIST_ANCHOR), document_text):
        region = document_text[anchor_match.start(): anchor_match.start() + _OWNERSHIP_SEARCH_WINDOW]
        name_match = name_pattern.search(region)
        if not name_match:
            continue
        tail = region[name_match.end(): name_match.end() + 200]
        pct_match = re.search(r"(\d{1,3})\s*%", tail)
        if pct_match:
            return float(pct_match.group(1))
    return None


def _build_roll_forward_scenario(
    dart: OpenDartClient, *, corp_code: str, bsns_year: str, reprt_code: str, fs_div: str, rcept_no: str,
) -> dict:
    """부채 증감 검증(장기차입금, 유동성 대체분 포함 — 사채 제외) — RRX·
    Tupperware와 같은 결과 모양(classification/epsilon/basis 등)을 반환해
    프런트가 같은 렌더러(renderRollForwardStatus)를 그대로 재사용한다. 근거
    로그 전용 — 이 함수의 결과는 final_verdict/g_min/g_max에 전혀 영향을
    주지 않는다."""
    reasons: list[str] = []
    basis: list[dict] = []

    # 고도화 1단계(2026-12-10) — concept_tag_candidates에서 조회. 비유동/
    # 유동은 이 시장에 후보가 하나씩만 시딩돼 있어 confidence 1순위를 그대로
    # 쓴다(resolve_concept_tags는 항상 confidence 내림차순으로 반환).
    noncurrent_name = resolve_concept_tags("debt_noncurrent", "kr-dart")[0]
    current_name = resolve_concept_tags("debt_current", "kr-dart")[0]
    issuance_names = resolve_concept_tags("debt_issuances", "kr-dart")
    repayment_names = resolve_concept_tags("debt_repayments", "kr-dart")

    facts = dart.get_account_facts(
        corp_code, bsns_year, reprt_code,
        [noncurrent_name, current_name, *issuance_names, *repayment_names],
        fs_div=fs_div,
    )
    by_name = {f.account_nm: f for f in facts}

    def _basis(label: str, fact) -> None:
        basis.append({"label": label, "value": fact.thstrm_amount / _ACCOUNT_API_DIVISOR if fact else None, "period_end": None})

    noncurrent = by_name.get(noncurrent_name)
    current = by_name.get(current_name)
    _basis(noncurrent_name, noncurrent)
    _basis(current_name, current)
    if noncurrent is None and current is None:
        reasons.append(f"기말 {noncurrent_name}·{current_name} 계정 둘 다 없음")
        return {
            "classification": "verification_impossible", "epsilon": None, "pct_of_beginning": None,
            "debt_scope": "장기차입금 합계(유동성 대체분 포함, 사채 제외)", "source": "account_fact",
            "reasons": reasons, "basis": basis, "tool_calls": 1, "llm_calls": 0, "cost_usd": 0.0,
        }
    ending = (noncurrent.thstrm_amount if noncurrent else 0.0) + (current.thstrm_amount if current else 0.0)

    if noncurrent is None or current is None or noncurrent.frmtrm_amount is None or current.frmtrm_amount is None:
        reasons.append("기초(전기) 비교 금액을 같은 응답에서 찾지 못함(frmtrm_amount 없음)")
        return {
            "classification": "verification_impossible", "epsilon": None, "pct_of_beginning": None,
            "debt_scope": "장기차입금 합계(유동성 대체분 포함, 사채 제외)", "source": "account_fact",
            "reasons": reasons, "basis": basis, "tool_calls": 1, "llm_calls": 0, "cost_usd": 0.0,
        }
    beginning = noncurrent.frmtrm_amount + current.frmtrm_amount
    basis.append({"label": f"{noncurrent_name}(기초)", "value": noncurrent.frmtrm_amount / _ACCOUNT_API_DIVISOR, "period_end": None})
    basis.append({"label": f"{current_name}(기초)", "value": current.frmtrm_amount / _ACCOUNT_API_DIVISOR, "period_end": None})

    issuance_facts = [by_name[n] for n in issuance_names if n in by_name]
    repayment_facts = [by_name[n] for n in repayment_names if n in by_name]
    if not issuance_facts or not repayment_facts:
        reasons.append("발행(증가)·상환(감소) 현금흐름 계정 중 하나 이상을 찾지 못함")
        return {
            "classification": "verification_impossible", "epsilon": None, "pct_of_beginning": None,
            "debt_scope": "장기차입금 합계(유동성 대체분 포함, 사채 제외)", "source": "account_fact",
            "reasons": reasons, "basis": basis, "tool_calls": 1, "llm_calls": 0, "cost_usd": 0.0,
        }
    issuances = sum(f.thstrm_amount for f in issuance_facts)
    # 현금흐름표의 상환(감소)은 음수로 공시된다 — check_roll_forward는 양의
    # 크기를 빼는 쪽이라 절댓값으로 바꾼다(부호 자체가 근거이므로 basis에는
    # 원래 부호 그대로 남긴다).
    repayments = sum(abs(f.thstrm_amount) for f in repayment_facts)
    for f in issuance_facts:
        basis.append({"label": f.account_nm, "value": f.thstrm_amount / _ACCOUNT_API_DIVISOR, "period_end": None})
    for f in repayment_facts:
        basis.append({"label": f.account_nm, "value": f.thstrm_amount / _ACCOUNT_API_DIVISOR, "period_end": None})

    epsilon, flag = check_roll_forward(beginning, issuances, repayments, ending, other_adjustments=0.0)
    pct = abs(epsilon) / max(abs(beginning), 1.0)
    return {
        "classification": "match" if flag is None else "mismatch",
        "epsilon": epsilon / _ACCOUNT_API_DIVISOR, "pct_of_beginning": pct,
        "debt_scope": "장기차입금 합계(유동성 대체분 포함, 사채 제외)", "source": "account_fact",
        "reasons": reasons, "basis": basis, "tool_calls": 1, "llm_calls": 0, "cost_usd": 0.0,
    }


def _build_guarantee_scenario(
    document_text: str, *, d_value: float, final_r_known: float, tau: float, period_end: str, rcept_no: str, rcept_dt: date,
) -> dict | None:
    """단기차입금 포함 시나리오와는 완전히 별도의 검토 — 지급보증은 단기
    차입금과 다른 항목(조건부 채무보증 vs 확정된 운영자금 차입)이므로
    설명도 섞지 않는다. 지분율 과반인 완전연결 종속기업 대상 보증은
    "이미 연결 차입금에 반영돼 있어 중복 가산"이라는 근거로 미반영
    확정하고, 지분율을 확인 못 하면 '지급보증 확인 · D 반영 여부
    미확인'으로 유보한다."""
    spans = locate_sections(document_text, _GUARANTEE_QUERY, top_k=1)
    if not spans:
        return None
    best_span = spans[0]
    window_end = min(best_span.char_offset_start + _GUARANTEE_WINDOW_CHARS, len(document_text))
    window_text = document_text[best_span.char_offset_start : window_end]
    rows = _parse_guarantee_rows(window_text)
    if not rows:
        return None

    trigger_confirmed = _GUARANTEE_TRIGGER_PHRASE in document_text

    row_dicts = []
    krw_excluded_total = 0.0
    krw_unconfirmed_total = 0.0
    fx_totals: dict[str, float] = {}
    for debtor, gtype, amount_raw, currency, creditor in rows:
        # 표 전체가 "(단위 : 천원)"로 명시된 KRW 행만 _FACILITY_UNIT_DIVISOR로
        # 백만원 정규화한다(신용한도 주석과 같은 원칙) — 외화 행은 원문이
        # 이미 실제 통화 단위 그대로(천 단위 아님)라 그대로 둔다(아래
        # fx_totals_by_currency 주석 참고, 실제 금액 자릿수로 교차검증함).
        amount = amount_raw / _FACILITY_UNIT_DIVISOR if currency == "KRW" else amount_raw
        pct = _ownership_pct(document_text, debtor)
        if pct is not None and pct > _FULL_CONSOLIDATION_PCT_THRESHOLD:
            status = "excluded_consolidated"
            status_label = f"완전연결(지분율 {pct:.0f}%) — 이미 연결부채에 반영, 미반영 확정"
            if currency == "KRW":
                krw_excluded_total += amount
        else:
            # 사용자 명시 요청 문구 — 지분율을 확인하지 못했거나(연결대상
            # 종속기업 현황 표에 없음) 과반 미달이라 "완전연결로 이미
            # 반영됨"을 근거로 쓸 수 없는 경우, 포함/미반영을 단정하지
            # 않고 이 라벨 그대로 남긴다.
            status = "unconfirmed"
            status_label = "지급보증 확인 · D 반영 여부 미확인"
            if currency == "KRW":
                krw_unconfirmed_total += amount
        if currency != "KRW":
            fx_totals[currency] = fx_totals.get(currency, 0.0) + amount
        row_dicts.append({
            "debtor": debtor, "guarantee_type": gtype, "amount": amount, "currency": currency,
            "creditor": creditor, "ownership_pct": pct, "status": status, "status_label": status_label,
        })

    krw_total = krw_excluded_total + krw_unconfirmed_total
    included_scenario = None
    if krw_total > 0:
        d_with_guarantee = d_value + krw_total
        scenario_result = solve_bounds(d_value=d_with_guarantee, r_known=final_r_known, unknowns=[])
        scenario_verdict = classify_verdict(scenario_result.g_min, scenario_result.g_max, tau)
        included_scenario = {
            "assumption": (
                f"KRW 지급보증 {krw_total:,.1f}{_UNIT_LABEL} 전액(완전연결 종속기업 대상분 포함)을 D에 "
                "포함했다고 가정했을 때의 결과 — 실제로는 완전연결 종속기업의 차입이라 이미 연결 "
                "재무상태표에 반영돼 있을 가능성이 높아 중복 가산입니다. 적용 조건: 종속기업이 상환 "
                "불능이 되어 채권자가 실제로 청구하는 경우에만 현실화되는 조건부 의무입니다."
            ),
            "d_value_with_guarantee": d_with_guarantee,
            "g_min": scenario_result.g_min, "g_max": scenario_result.g_max, "verdict": scenario_verdict,
        }

    return {
        "rows": row_dicts,
        "trigger_condition_confirmed": trigger_confirmed,
        "krw_excluded_total": krw_excluded_total,
        "krw_unconfirmed_total": krw_unconfirmed_total,
        "fx_totals_by_currency": fx_totals,  # 외화는 환산하지 않고 통화별로만 기록(사용자 요청)
        "included_scenario": included_scenario,
        "period_end": period_end, "rcept_no": rcept_no, "rcept_dt": rcept_dt.isoformat(), "unit": _UNIT_LABEL,
    }


@dataclass
class ProvenanceItemKR:
    span_id: str
    description: str
    rcept_no: str
    source: str  # "account_fact" | "full_text"


@dataclass
class TraceStepKR:
    step: int
    stage: str
    description: str
    g_min: float | None = None
    g_max: float | None = None
    verdict: str | None = None
    evidence_span_ids: list[str] = field(default_factory=list)


@dataclass
class CaseResultKR:
    issuer_id: str  # corp_code
    corp_name: str
    stock_code: str
    as_of: date
    tau: float
    rcept_no: str  # D/현금을 가져온 공시의 접수번호
    report_nm: str
    rcept_dt: date  # 공시 접수일
    period_end: str  # 수치 기준일(결산기준일, bsns_year/reprt_code로 역산)
    currency: str
    unit: str
    d_value: float
    cash_value: float
    pre_g_min: float | None
    pre_g_max: float | None
    pre_verdict: str
    final_g_min: float | None
    final_g_max: float | None
    final_verdict: str
    terminal_reason: str  # "verdict_stable" | "evidence_exhausted" | "data_missing"
    facility_available_amount: float | None = None  # 신용한도 미사용액(백만원) — 미확인이면 None
    scope_note: str = _SCOPE_NOTE
    short_term_included_scenario: dict | None = None  # 단기차입금 포함 시 병행 시나리오(아래 참고) — 공시 없으면 None
    guarantee_scenario: dict | None = None  # 지급보증 검토 결과(단기차입금과는 별도 항목 — 섞지 않음) — 공시 없으면 None
    roll_forward_verification: dict | None = None  # 부채 증감 검증(RRX·Tupperware와 같은 모양) — 근거 로그 전용
    provenance: list[ProvenanceItemKR] = field(default_factory=list)
    trace: list[TraceStepKR] = field(default_factory=list)
    cost_usd: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    model_id: str = ""


def _fact_hash(fact: AccountFact) -> str:
    raw = f"{fact.account_nm}|{fact.thstrm_amount}|{fact.rcept_no}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _find_fact(facts: list[AccountFact], names: list[str]) -> AccountFact | None:
    by_name = {f.account_nm: f for f in facts}
    for name in names:
        if name in by_name:
            return by_name[name]
    return None


def run_case_kr(
    stock_code: str, bsns_year: str, as_of: date, tau: float = 0.0, *,
    reprt_code: str = "11011", fs_div: str = "CFS", fixture_key: str | None = None,
    opendart_client: OpenDartClient | None = None,
) -> CaseResultKR:
    dart = opendart_client or OpenDartClient()
    if fixture_key is not None:
        from app.llm.fixture_client import FixtureLLMClient

        llm = FixtureLLMClient()
    else:
        llm = get_llm_client()

    provenance: list[ProvenanceItemKR] = []
    trace: list[TraceStepKR] = []
    llm_response = None

    def _trace(stage: str, description: str, **kw) -> None:
        trace.append(TraceStepKR(step=len(trace) + 1, stage=stage, description=description, **kw))

    # --- 1. 공시 조회 (ingest): point-in-time 사업보고서 + 구조화 재무제표 ---
    corp_code = dart.get_corp_code_for_stock_code(stock_code)
    bgn_de = date(int(bsns_year), 1, 1)
    disclosures = dart.get_disclosures(corp_code, as_of, bgn_de=bgn_de, report_type="A")
    if not disclosures:
        raise ValueError(f"OpenDART 공시를 찾지 못함: stock_code={stock_code}, bsns_year={bsns_year}, as_of={as_of}")
    disclosure = disclosures[0]

    d_names = resolve_concept_tags("d_current_debt", "kr-dart")
    cash_names = resolve_concept_tags("cash", "kr-dart")
    facts = dart.get_account_facts(
        corp_code, bsns_year, reprt_code, [*d_names, *cash_names, _SHORT_TERM_BORROWING_ACCOUNT_NAME], fs_div=fs_div,
    )
    d_fact = _find_fact(facts, d_names)
    cash_fact = _find_fact(facts, cash_names)
    # D 선택과 별개로 "단기차입금" 자체를 직접 조회 — D에서는 제외하지만
    # 병행 시나리오(아래)에서 "포함 시" 수치로 쓴다. 이미 d_fact가
    # "유동성장기부채"를 썼다면 이 조회는 D 계산에 전혀 영향을 주지 않는다.
    short_term_fact = _find_fact(facts, [_SHORT_TERM_BORROWING_ACCOUNT_NAME])
    if d_fact is None or cash_fact is None:
        # 알려진 계정명을 전부 시도해도 못 찾았다 — 이 재무제표가 실제로
        # 보고한 계정 전체(필터 없음, account_names=None)에서 LLM이
        # 찾아본다(graph.py의 ingest() 폴백과 동일 설계, 2026-12-10).
        pool_facts = dart.get_account_facts(corp_code, bsns_year, reprt_code, None, fs_div=fs_div)
        pool = [(f.account_nm, f.thstrm_amount, f.currency) for f in pool_facts]
        if pool:
            if d_fact is None:
                selected, _reason, _resp = propose_fallback_tag(
                    llm, concept_description="12개월 이내 상환해야 하는 부채 원금(유동성장기부채 또는 이에 준하는 유동성 분류 계정)",
                    candidates_pool=pool, fixture_key=fixture_key,
                )
                if selected:
                    d_fact = _find_fact(pool_facts, [selected])
                    if d_fact is not None:
                        record_inferred_tag("d_current_debt", "kr-dart", selected, origin=f"{stock_code}@{as_of}")
            if cash_fact is None:
                selected, _reason, _resp = propose_fallback_tag(
                    llm, concept_description="현금 및 현금성 자산(기말 잔액)",
                    candidates_pool=pool, fixture_key=fixture_key,
                )
                if selected:
                    cash_fact = _find_fact(pool_facts, [selected])
                    if cash_fact is not None:
                        record_inferred_tag("cash", "kr-dart", selected, origin=f"{stock_code}@{as_of}")
    if d_fact is None or cash_fact is None:
        raise ValueError(f"필요한 재무제표 계정을 찾지 못함(D 또는 현금): {stock_code} {bsns_year}/{reprt_code}")

    def _span_for_fact(fact: AccountFact, description: str) -> None:
        span_id = insert_evidence_span(
            issuer_id=corp_code, source_system="OPENDART", accession_number=fact.rcept_no,
            form_type=disclosure.report_nm, filed_at=disclosure.rcept_dt,
            period_of_report=date.fromisoformat(period_end_for_report(bsns_year, reprt_code)),
            document_path=dart.document_url(fact.rcept_no), content_hash=_fact_hash(fact),
            xbrl_tag=fact.account_nm, extraction_method="account_fact",
            text_snippet=f"{fact.account_nm}={fact.thstrm_amount:,.0f} {fact.currency}",
        )
        provenance.append(ProvenanceItemKR(span_id=span_id, description=description, rcept_no=fact.rcept_no, source="account_fact"))

    _span_for_fact(d_fact, "12개월 내 상환 의무 (유동성장기부채, 구조화 재무제표 — 원 단위)")
    _span_for_fact(cash_fact, "현금및현금성자산 (구조화 재무제표 — 원 단위)")

    d_value = d_fact.thstrm_amount / _ACCOUNT_API_DIVISOR
    cash_value = cash_fact.thstrm_amount / _ACCOUNT_API_DIVISOR
    period_end = period_end_for_report(bsns_year, reprt_code)
    _trace(
        "ingest",
        f"D(12개월 상환 의무)={d_value:,.1f}{_UNIT_LABEL}, 현금={cash_value:,.1f}{_UNIT_LABEL} "
        f"(접수 {disclosure.report_nm}, 접수일 {disclosure.rcept_dt}, 기준일 {period_end}) — 신용한도 미사용액 아직 미확인",
    )

    # --- 2. 초기 산출: 신용한도를 '진짜' 미확인(상한 없음)으로 ---
    facility_unknown = UnknownVar(name=_FACILITY_UNKNOWN_NAME, lower=0.0, upper=None)
    pre = solve_bounds(d_value=d_value, r_known=cash_value, unknowns=[facility_unknown])
    pre_verdict = classify_verdict(pre.g_min, pre.g_max, tau)
    _trace(
        "initial_solve", "신용한도 미사용액 미확인 상태로 범위 산출(상한 미설정, 조작 없음)",
        g_min=pre.g_min, g_max=pre.g_max, verdict=pre_verdict,
    )

    final_verdict, final_g_min, final_g_max = pre_verdict, pre.g_min, pre.g_max
    terminal_reason = "verdict_stable"

    # 미국 파이프라인과의 의도적 차이: 초기 판정이 이미 확정돼도(여기서는
    # 현금만으로 D를 덮는 경우가 많음) 조사를 건너뛰지 않는다 — 이번 1곳
    # 연동 검증의 1차 목적은 "공시 조회→근거 추출·저장→솔버" 체인이 실제로
    # 끝까지 연결되는지 보여주는 것이기 때문(모듈 docstring 참고).
    document_text = dart.get_filing_text(disclosure.rcept_no)
    content_hash = hashlib.sha256(document_text.encode("utf-8")).hexdigest()
    spans = locate_sections(document_text, _FACILITY_QUERY, top_k=1)
    available = None  # function-scope default — stays None on the "no spans" path too
    rejected_as_unevidenced = False  # prompt-injection guard rejection (LLM fallback path only)
    wrong_facility = False  # 추적 대상(원화대출한도)과 다른 시설(통화 또는 시설명 불일치)을 거부(LLM 폴백 경로만)

    if not spans:
        terminal_reason = "evidence_exhausted"
        _trace("terminal" if pre_verdict != "undetermined" else "investigate",
               "공개 근거 소진 — 원문에서 신용한도 미사용액을 찾지 못함"
               + ("" if pre_verdict == "undetermined" else " (초기 판정은 이미 확정됨, 미결 아님)"),
               verdict=pre_verdict)
    else:
        best_span = spans[0]
        # 실제 원문으로 확인된 점: 한국어 약정사항 표는 "약정한도" 행과
        # "사용액" 행이 컬럼 평탄화 과정에서 수백 자 떨어져 나타나는데,
        # chunker의 기본 청크 크기(~200자)로는 그 사이에서 끊겨 두 숫자가
        # 같은 조각에 들어오지 않는 경우가 실제로 발생함(처음 실호출에서
        # 확인 — 1,742.8백만원이라는 틀린 값이 나왔던 원인). BM25로 찾은
        # 위치부터 더 넓게(_FACILITY_WINDOW_CHARS) 원문을 직접 슬라이스해
        # 표 전체가 한 번에 들어가게 한다 — chunker/BM25 기본값 자체는
        # 영문 경로에 영향 없이 그대로 둠.
        window_end = min(best_span.char_offset_start + _FACILITY_WINDOW_CHARS, len(document_text))
        facility_window = document_text[best_span.char_offset_start : window_end]

        facility_span_id = insert_evidence_span(
            issuer_id=corp_code, source_system="OPENDART", accession_number=disclosure.rcept_no,
            form_type=disclosure.report_nm, filed_at=disclosure.rcept_dt,
            document_path=dart.document_url(disclosure.rcept_no), content_hash=content_hash,
            char_offset_start=best_span.char_offset_start, char_offset_end=window_end,
            text_snippet=facility_window, extraction_method="full_text",
        )
        provenance.append(ProvenanceItemKR(span_id=facility_span_id, description="신용한도 미사용액 (원문, 천원 단위)", rcept_no=disclosure.rcept_no, source="full_text"))

        parsed = _parse_won_facility_amounts(facility_window)
        calc_basis = ""
        confidence = 0.0

        if parsed is not None:
            # 큐레이션된 행 파싱 성공 — 코드가 직접 계산(LLM 비결정성 없음).
            committed_raw, drawn_raw = parsed
            available = (committed_raw - drawn_raw) / _FACILITY_UNIT_DIVISOR
            confidence = 0.95
            calc_basis = (
                f"{_WON_FACILITY_LABEL} 약정한도 {committed_raw:,.0f} - 사용액 {drawn_raw:,.0f} "
                f"(원문 표, 천원 단위, 코드 계산)"
            )
            facility_object = FinancialObject(
                object_type="credit_facility", issuer_id=corp_code, as_of=as_of.isoformat(),
                fields={"facility_name": _WON_FACILITY_LABEL, "committed_amount_raw_thousand_krw": committed_raw,
                        "drawn_amount_raw_thousand_krw": drawn_raw, "available_amount_millions_krw": available,
                        "calculation_basis": calc_basis},
                currency="KRW", period=period_end, value_status="disclosed", confidence=confidence,
                span_ids=[facility_span_id], extracted_by="code:regex_row_parse",
            )
            insert_financial_object(facility_object)
        else:
            # 정규식이 맞지 않는 경우(다른 레이아웃) — 기존 추출기로 폴백.
            extraction, llm_response = extract_credit_facility(llm, facility_window, fixture_key=fixture_key)
            rejected_as_unevidenced = (
                extraction.value_status != "unknown" and extraction.available_amount is not None
                and not value_is_evidenced_in_text(extraction.available_amount, facility_window)
            )
            # 실제로 발견한 버그: 이 파이프라인이 추적하는 "원화대출한도"가
            # 아예 없는 공시(예: 분기보고서의 "여신한도" 주석은 수출보험계약
            # 등 USD 약정만 나열)에서 LLM이 엉뚱한 약정을 집어 왔는데, 그
            # 숫자 자체는 원문에 실재해 가드를 통과했다 — 통화만 보는 것도
            # 충분치 않다(같은 KRW라도 다른 시설일 수 있음), 통화+시설명
            # 둘 다 "같은 시설"인지 확인해야 한다(_is_tracked_won_facility).
            wrong_facility = not _is_tracked_won_facility(extraction.facility_name, extraction.currency)
            if (
                extraction.value_status != "unknown" and extraction.available_amount is not None
                and not rejected_as_unevidenced and not wrong_facility
            ):
                available = extraction.available_amount / _FACILITY_UNIT_DIVISOR
                confidence = extraction.confidence
                calc_basis = f"'{extraction.facility_name}' 원문 추출(LLM, 신뢰도 {extraction.confidence})"
                facility_object = FinancialObject(
                    object_type="credit_facility", issuer_id=corp_code, as_of=as_of.isoformat(),
                    fields={**extraction.model_dump(exclude={"value_status", "confidence", "ambiguity", "currency"}),
                            "available_amount_millions_krw": available, "calculation_basis": calc_basis},
                    currency=extraction.currency, period=period_end,
                    value_status=extraction.value_status, confidence=extraction.confidence,
                    span_ids=[facility_span_id], extracted_by=llm_response.model_id,
                )
                insert_financial_object(facility_object)

        if available is None:
            terminal_reason = "evidence_exhausted" if pre_verdict == "undetermined" else "verdict_stable"
            if rejected_as_unevidenced:
                reason_text = "추출값이 원문 스팬에서 확인되지 않아 거부(프롬프트 주입 의심)"
            elif wrong_facility:
                reason_text = (
                    f"추출된 약정('{extraction.facility_name}', 통화 {extraction.currency})이 추적 대상"
                    f"({_WON_FACILITY_LABEL})과 다른 시설로 판단해 거부 — 통화·시설명 불일치"
                )
            else:
                reason_text = "조사했으나 미사용액을 특정하지 못함(value_status=unknown)"
            _trace(
                "investigate", reason_text + ("" if pre_verdict != "undetermined" else " — 미결 유지"),
                verdict=pre_verdict, evidence_span_ids=[facility_span_id],
            )
        else:
            _trace(
                "investigate",
                f"원문 근거로 미사용액 {available:,.1f}{_UNIT_LABEL} 확인(신뢰도 {confidence}) — 계산 근거: {calc_basis}",
                evidence_span_ids=[facility_span_id],
            )

            # RRX·Tupperware와 같은 공통 "조사를 더 해야 하는가" 규칙
            # (investigation_policy.py) 재사용 — 국도화학은 미확인 변수가
            # 원래 1개뿐이라 이 분기가 거의 항상 자명하게 끝나지만, 같은
            # 함수를 쓰는 것 자체가 세 파이프라인의 판단 기준이 일관됨을
            # 보여준다.
            decision = decide_continue_investigation(d_value, cash_value, {"credit_line_availability": available}, [], tau)
            final_verdict = decision.verdict
            final_g_min, final_g_max = decision.g_min, decision.g_max
            terminal_reason = "verdict_stable"
            _trace(
                "recompute", f"미사용액 반영 후 재계산 — {decision.reason}",
                g_min=decision.g_min, g_max=decision.g_max, verdict=final_verdict,
            )

    _trace("terminal", f"최종 판정: {final_verdict} (종료 사유: {terminal_reason})", g_min=final_g_min, g_max=final_g_max, verdict=final_verdict)

    # 두 병행 시나리오("포함 시") 모두 최종 판정과 동일한 r_known(현금+
    # 신용한도 미사용액, 미확인 변수 없음)을 쓴다 — 조사·근거·판정 로직
    # 전체를 재사용하지 않고 D만 바꿔 재계산.
    final_r_known = cash_value + (available if available is not None else 0.0)

    # 단기차입금 포함 시 병행 시나리오 — D가 이미 "단기차입금" 자체인 경우
    # (다른 필자의 폴백 계정명)는 중복 가산이 되므로 건너뛴다.
    short_term_included_scenario = None
    if short_term_fact is not None and d_fact.account_nm != _SHORT_TERM_BORROWING_ACCOUNT_NAME:
        short_term_value = short_term_fact.thstrm_amount / _ACCOUNT_API_DIVISOR
        d_with_short_term = d_value + short_term_value
        scenario_result = solve_bounds(d_value=d_with_short_term, r_known=final_r_known, unknowns=[])
        scenario_verdict = classify_verdict(scenario_result.g_min, scenario_result.g_max, tau)
        short_term_included_scenario = {
            "assumption": (
                f"단기차입금 {short_term_value:,.1f}{_UNIT_LABEL}을 D에 포함했을 때의 병행 시나리오 — "
                "기존 방법론을 바꾸는 것이 아니라, 포함 시 결과를 별도로 보여주기 위한 것입니다."
            ),
            "short_term_borrowings_value": short_term_value,
            "d_value_with_short_term": d_with_short_term,
            "g_min": scenario_result.g_min, "g_max": scenario_result.g_max, "verdict": scenario_verdict,
            "period_end": period_end, "rcept_no": disclosure.rcept_no, "rcept_dt": disclosure.rcept_dt.isoformat(),
            "account_nm": _SHORT_TERM_BORROWING_ACCOUNT_NAME, "unit": _UNIT_LABEL,
        }
        _trace(
            "short_term_included_scenario",
            f"단기차입금 {short_term_value:,.1f}{_UNIT_LABEL} 포함 시 D {d_value:,.1f} → {d_with_short_term:,.1f}, "
            f"G_max {final_g_max:,.1f} → {scenario_result.g_max:,.1f}, 판정 {final_verdict} → {scenario_verdict} "
            "(기존 방법론 변경 아님, 병행 시나리오)",
            g_min=scenario_result.g_min, g_max=scenario_result.g_max, verdict=scenario_verdict,
        )

    # 지급보증 검토 — 단기차입금과는 완전히 다른 항목이므로 별도 단계·별도
    # trace stage로 다룬다(설명을 섞지 않음, 사용자 요청). 같은 document_text
    # 안에서 지급보증 공시가 있는지 찾고, 있으면 지분율 기준으로 미반영/
    # 미확인을 코드가 직접 판단한다(아래 참고).
    guarantee_scenario = _build_guarantee_scenario(
        document_text, d_value=d_value, final_r_known=final_r_known, tau=tau,
        period_end=period_end, rcept_no=disclosure.rcept_no, rcept_dt=disclosure.rcept_dt,
    )
    # 부채 증감 검증 — RRX(graph.py)·Tupperware(case_pipeline_tup.py)와 같은
    # 보조 체크를 국도화학에도 연결한다(시장별 지원 확대, 2026-12-09).
    # 구조화 API만 쓰므로(LLM 없음) 실패는 네트워크/스키마 오류뿐이지만,
    # 같은 원칙으로 예외를 "검증 불가"로 흡수해 핵심 판정에 영향이 없게 한다.
    try:
        roll_forward_verification = _build_roll_forward_scenario(
            dart, corp_code=corp_code, bsns_year=bsns_year, reprt_code=reprt_code, fs_div=fs_div, rcept_no=disclosure.rcept_no,
        )
        rf_label = {"match": "일치", "mismatch": "불일치", "verification_impossible": "검증 불가"}[roll_forward_verification["classification"]]
        _trace("verify_roll_forward", f"부채 증감 검증[{rf_label}] 비교 범위: {roll_forward_verification['debt_scope']}")
    except Exception as exc:  # noqa: BLE001 — 근거 로그 전용 보조 체크, 케이스 전체를 실패시키지 않음
        roll_forward_verification = {
            "classification": "verification_impossible", "epsilon": None, "pct_of_beginning": None,
            "debt_scope": "확인 안 됨", "source": "error", "reasons": [f"조회 오류로 검증 미완료: {exc}"], "basis": [],
            "tool_calls": 1, "llm_calls": 0, "cost_usd": 0.0,
        }
        _trace("verify_roll_forward", f"부채 증감 검증 조회 오류: {exc}")

    if guarantee_scenario is not None:
        excluded = guarantee_scenario["krw_excluded_total"]
        unconfirmed = guarantee_scenario["krw_unconfirmed_total"]
        fx_desc = ", ".join(f"{cur} {amt:,.1f}" for cur, amt in guarantee_scenario["fx_totals_by_currency"].items())
        desc = (
            f"지급보증 {len(guarantee_scenario['rows'])}건 탐지 — KRW 미반영(완전연결, 중복 가산 방지) "
            f"{excluded:,.1f}{_UNIT_LABEL}"
            + (f", KRW 미확인(지분율 미확인) {unconfirmed:,.1f}{_UNIT_LABEL}" if unconfirmed else "")
            + (f", 외화 통화별 {fx_desc}(환산 없이 별도 기록)" if fx_desc else "")
            + (" — 발동조건: 피보증인의 청구가 있을 경우(조건부)" if guarantee_scenario["trigger_condition_confirmed"] else "")
            + " — D 변경 없음(기본 판정)"
        )
        _trace("guarantee_review", desc)

    return CaseResultKR(
        issuer_id=corp_code, corp_name=disclosure.corp_name, stock_code=stock_code, as_of=as_of, tau=tau,
        rcept_no=disclosure.rcept_no, report_nm=disclosure.report_nm, rcept_dt=disclosure.rcept_dt,
        period_end=period_end, currency=d_fact.currency, unit=_UNIT_LABEL,
        d_value=d_value, cash_value=cash_value,
        pre_g_min=pre.g_min, pre_g_max=pre.g_max, pre_verdict=pre_verdict,
        final_g_min=final_g_min, final_g_max=final_g_max, final_verdict=final_verdict,
        terminal_reason=terminal_reason, facility_available_amount=available,
        short_term_included_scenario=short_term_included_scenario,
        guarantee_scenario=guarantee_scenario,
        roll_forward_verification=roll_forward_verification,
        provenance=provenance, trace=trace,
        cost_usd=llm_response.cost_usd if llm_response else 0.0,
        input_tokens=llm_response.input_tokens if llm_response else 0,
        output_tokens=llm_response.output_tokens if llm_response else 0,
        model_id=llm_response.model_id if llm_response else "",
    )


_REPORT_NM_MONTH_TO_REPRT_CODE = {"12": "11011", "06": "11012", "03": "11013", "09": "11014"}
_REPORT_NM_PERIOD_RE = re.compile(r"\((\d{4})\.(\d{2})\)")


def _bsns_year_and_reprt_code_from_report_nm(report_nm: str) -> tuple[str, str]:
    """report_nm(예: "분기보고서 (2026.09)", "[기재정정]반기보고서
    (2024.06)")에서 bsns_year/reprt_code를 역산 — get_account_facts가
    요구하는 두 파라미터를 Disclosure 자체는 들고 있지 않기 때문."""
    m = _REPORT_NM_PERIOD_RE.search(report_nm)
    if not m:
        raise ValueError(f"report_nm에서 결산월을 찾지 못함: {report_nm!r}")
    year, month = m.groups()
    reprt_code = _REPORT_NM_MONTH_TO_REPRT_CODE.get(month)
    if reprt_code is None:
        raise ValueError(f"알 수 없는 결산월: {report_nm!r}")
    return year, reprt_code


@dataclass
class FalsifyResultKR:
    falsification_status: str  # "passed" | "incomplete_evidence_error" (RRX/Tupperware와 동일 어휘)
    subsequent_rcept_no: str | None
    subsequent_rcept_dt: str | None
    subsequent_report_nm: str | None
    subsequent_period_end: str | None
    d_value: float | None
    cash_value: float | None
    facility_available_amount: float | None
    g_min: float | None
    g_max: float | None
    verdict: str | None
    trace: list[TraceStepKR] = field(default_factory=list)
    cost_usd: float = 0.0


def run_case_kr_falsify(
    case_result: CaseResultKR, as_of: date, *, bgn_de: date = date(2024, 1, 1),
    fixture_key: str | None = None, opendart_client: OpenDartClient | None = None,
) -> FalsifyResultKR:
    """falsify_conclusion을 국도화학에 연결 — RRX/Tupperware가 쓰는
    find_latest_subsequent_filing과 같은 계약의 OpenDART 쪽 병렬 구현
    (find_latest_subsequent_disclosure, app/orchestration/falsify.py)으로
    후속 정기공시를 찾는다. 데이터소스가 달라 완전히 같은 함수는 못
    쓰지만, D·현금 재조회 + 신용한도 재조사(_parse_won_facility_amounts
    정규식 우선 → extract_credit_facility LLM 폴백, run_case_kr과 동일한
    기존 함수를 그대로 재사용)는 1:1로 같은 패턴이다.

    bgn_de는 get_disclosures가 요구하는 조회 시작일 — 기본값은 원 사례
    (FY2023 사업보고서, 2024-03-07 접수)보다 넉넉히 이른 날짜."""
    dart = opendart_client or OpenDartClient()
    if fixture_key is not None:
        from app.llm.fixture_client import FixtureLLMClient

        llm = FixtureLLMClient()
    else:
        llm = get_llm_client()

    trace: list[TraceStepKR] = []

    def _trace(stage: str, description: str, **kw) -> None:
        trace.append(TraceStepKR(step=len(trace) + 1, stage=stage, description=description, **kw))

    try:
        candidate = find_latest_subsequent_disclosure(
            dart, case_result.issuer_id, as_of, case_result.rcept_dt, bgn_de=bgn_de,
        )
    except Exception as exc:  # noqa: BLE001 — 조회 실패는 "미검증", 크래시 아님
        _trace("falsify_conclusion", f"조회 오류로 반증 탐색 미완료: {exc} (기존 잠정 판정 유지, 미검증 표시)")
        return FalsifyResultKR(
            falsification_status="incomplete_evidence_error",
            subsequent_rcept_no=None, subsequent_rcept_dt=None, subsequent_report_nm=None,
            subsequent_period_end=None, d_value=None, cash_value=None, facility_available_amount=None,
            g_min=None, g_max=None, verdict=None, trace=trace,
        )

    if candidate is None:
        _trace("falsify_conclusion", f"as_of({as_of}) 이전에 접수된 후속 정기공시 없음 — 반증 대상 없이 판정 유지")
        return FalsifyResultKR(
            falsification_status="passed",
            subsequent_rcept_no=None, subsequent_rcept_dt=None, subsequent_report_nm=None,
            subsequent_period_end=None, d_value=None, cash_value=None, facility_available_amount=None,
            g_min=None, g_max=None, verdict=None, trace=trace,
        )

    bsns_year, reprt_code = _bsns_year_and_reprt_code_from_report_nm(candidate.report_nm)
    d_names = resolve_concept_tags("d_current_debt", "kr-dart")
    cash_names = resolve_concept_tags("cash", "kr-dart")
    facts = dart.get_account_facts(case_result.issuer_id, bsns_year, reprt_code, [*d_names, *cash_names], fs_div="CFS")
    d_fact = _find_fact(facts, d_names)
    cash_fact = _find_fact(facts, cash_names)
    if d_fact is None or cash_fact is None:
        _trace("falsify_conclusion", f"'{candidate.report_nm}'({candidate.rcept_no}) 확인했으나 D/현금 계정을 찾지 못함 — 미검증 유지")
        return FalsifyResultKR(
            falsification_status="incomplete_evidence_error",
            subsequent_rcept_no=candidate.rcept_no, subsequent_rcept_dt=candidate.rcept_dt.isoformat(),
            subsequent_report_nm=candidate.report_nm, subsequent_period_end=None,
            d_value=None, cash_value=None, facility_available_amount=None,
            g_min=None, g_max=None, verdict=None, trace=trace,
        )

    d_value = d_fact.thstrm_amount / _ACCOUNT_API_DIVISOR
    cash_value = cash_fact.thstrm_amount / _ACCOUNT_API_DIVISOR
    period_end = period_end_for_report(bsns_year, reprt_code)
    _trace(
        "falsify_conclusion",
        f"'{candidate.report_nm}'({candidate.rcept_no}) 확인 — 기준일 {period_end}로 D={d_value:,.1f}, "
        f"현금={cash_value:,.1f}{_UNIT_LABEL} 재조회",
    )

    document_text = dart.get_filing_text(candidate.rcept_no)
    spans = locate_sections(document_text, _FACILITY_QUERY, top_k=1)
    available: float | None = None
    llm_response = None

    if spans:
        best_span = spans[0]
        window_end = min(best_span.char_offset_start + _FACILITY_WINDOW_CHARS, len(document_text))
        facility_window = document_text[best_span.char_offset_start : window_end]
        parsed = _parse_won_facility_amounts(facility_window)
        if parsed is not None:
            committed_raw, drawn_raw = parsed
            available = (committed_raw - drawn_raw) / _FACILITY_UNIT_DIVISOR
        else:
            extraction, llm_response = extract_credit_facility(llm, facility_window, fixture_key=fixture_key)
            injected = (
                extraction.value_status != "unknown" and extraction.available_amount is not None
                and not value_is_evidenced_in_text(extraction.available_amount, facility_window)
            )
            # run_case_kr과 동일한 시설 식별 거부(통화+시설명) — 실제로 발견한
            # 버그(이 공시엔 추적 대상 "원화대출한도"가 없는데 LLM이 USD
            # 수출보험 약정을 집어 온 것, 모듈 상단 참고) 재현 방지.
            wrong_facility = not _is_tracked_won_facility(extraction.facility_name, extraction.currency)
            if extraction.value_status != "unknown" and extraction.available_amount is not None and not injected and not wrong_facility:
                available = extraction.available_amount / _FACILITY_UNIT_DIVISOR

    # 중요: 신용한도를 확인하지 못하면(available is None) 원 사례의 값을
    # 절대 가져오지 않는다 — r_known에 0을 더해 "진짜 미확인"(상한 없는
    # UnknownVar)으로 둔다. 이전 수치를 쓰는 코드 경로는 이 파이프라인에
    # 없음(case_pipeline_tup.py의 run_tupperware_falsify도 동일) — 만약
    # 나중에 그런 경로를 추가한다면 출처(접수번호)·기준일을 결과에 반드시
    # 남겨야 한다.
    # RRX·Tupperware와 같은 공통 함수(investigation_policy.py)로 통일 —
    # "available이 None이면 상한 없는 미확인으로 둔다"는 이 세 줄짜리
    # 규칙이 세 파이프라인에 각자 따로 적혀 있던 걸 하나로 모았다.
    resolved = {} if available is None else {_FACILITY_UNKNOWN_NAME: available}
    remaining = [] if available is not None else [_FACILITY_UNKNOWN_NAME]
    decision = decide_continue_investigation(d_value, cash_value, resolved, remaining, case_result.tau)
    facility_desc = (
        f"미확인(이 공시에서 '{_WON_FACILITY_LABEL}'과 동일 시설을 확인하지 못함 — 원 사례 값 이어받지 않음)"
        if available is None else f"{available:,.1f}"
    )
    _trace(
        "falsify_conclusion",
        f"재계산: 미사용한도 {facility_desc} 반영 — "
        f"G_max {case_result.final_g_max:,.1f} → {decision.g_max:,.1f}, 판정 {case_result.final_verdict} → {decision.verdict}",
        g_min=decision.g_min, g_max=decision.g_max, verdict=decision.verdict,
    )

    return FalsifyResultKR(
        falsification_status="passed",
        subsequent_rcept_no=candidate.rcept_no, subsequent_rcept_dt=candidate.rcept_dt.isoformat(),
        subsequent_report_nm=candidate.report_nm, subsequent_period_end=period_end,
        d_value=d_value, cash_value=cash_value, facility_available_amount=available,
        g_min=decision.g_min, g_max=decision.g_max, verdict=decision.verdict, trace=trace,
        cost_usd=llm_response.cost_usd if llm_response else 0.0,
    )
