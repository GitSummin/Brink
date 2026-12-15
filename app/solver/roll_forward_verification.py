"""check_roll_forward(Tool #5의 2번째 체크, constraints.py) 실제 연결 —
부채 증감 항등식(기초+발행-상환±기타=기말)의 입력 4개를 실제 공시에서
만든다. 이전까지 check_roll_forward는 테스트용 수치가 아니면 호출하는
곳이 전혀 없었고, 그 입력을 만드는 추출 경로 자체도 없었다(단일 시점
잔액만 있는 QuasiDebtExtraction도, 약정·인출·가용액만 있는
CreditFacilityExtraction도 roll-forward 4요소를 만들지 않음).

설계(사용자 지침, 2026-12-06):
1. XBRL 우선 — 기초·기말 잔액과 발행·상환이 "같은 보고기간·연결범위·
   채무범위·통화·단위"를 설명하는 경우에만 함께 쓴다. 범위가 안 맞거나
   태그가 없으면 결과를 "검증 불가"로 분류하고 사유를 남긴다(추측해서
   0으로 채우거나 잔차를 맞추기 위한 역산 금지).
2. XBRL이 "검증 불가"로 끝나면 같은 공시의 채무 주석/현금흐름표 원문을
   본다(`verify_debt_rollforward_from_text`) — LLM은 표·행·열·단위의
   "위치"만 찾고(`locate_debt_rollforward`, 리터럴 구절 인용), 그 구절이
   실제로 원문에 있는지 재검증한 뒤 숫자 추출·단위 적용·ε 계산은 전부
   코드가 한다. `verify_debt_rollforward`가 XBRL→텍스트 순서로 시도한다.
3. 결과는 일치/불일치/검증불가 3분류 + ε(잔차) + 적용한 5% 기준을
   항상 같이 보여준다. 이 결과만으로 솔버 입력이나 최종 판정을 자동
   변경하지 않는다 — 호출하는 쪽(orchestration)이 근거 로그에만
   남긴다.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta

from app.extraction.extractor import locate_debt_rollforward
from app.extraction.schemas import DebtRollforwardLocation
from app.ingestion.adapter import FilingRef, IngestionAdapter
from app.ingestion.edgar_client import EdgarClient, Filing, XbrlFact
from app.ingestion.opendart_client import OpenDartClient, bsns_year_and_reprt_code_from_report_nm, period_end_for_report
from app.llm.client import LLMClient
from app.orchestration.concept_resolver import resolve_concept_tags
from app.retrieval.bm25_index import locate_sections
from app.solver.constraints import ConstraintFlag, check_roll_forward

# 총 부채(장부금액) = 비유동 + 유동. 계약상 원금(facial amount)이 아니라
# GAAP 장부금액 기준 — check_measurement_basis가 이미 구분하는 것과 같은
# "계약상 원금 vs 장부금액" 경계를 여기서도 그대로 지킨다(사용자 지침:
# 혼동하지 말 것). 유동·비유동 재분류 자체는 같은 회계기준 안에서 재분류일
# 뿐 부채 자체가 사라지는 게 아니므로, 총액(합)을 비교 대상으로 쓴다.
#
# 태그 자체는 고도화 1단계(2026-12-10)로 concept_tag_candidates
# 테이블로 옮겼다(debt_noncurrent/debt_current/debt_issuances/
# debt_repayments, resolve_concept_tags 참고, verify_debt_rollforward_from_xbrl이
# 호출 시점에 조회) — 모듈 임포트 시점에 조회하지 않는 이유: DB 시딩 전에
# 이 모듈을 import하면 빈 리스트에서 바로 크래시하는 것을 피하기 위함.
#
# 발행·상환이 여러 태그의 합산인 이유: 단일 태그가 아니라 US-GAAP
# 택소노미의 흔한 변형 전체를 합산 대상으로 둔다. RRX 실제 공시
# (2026-12-06)로 발견: 리볼빙 시설 인출/상환은
# ProceedsFromIssuanceOfLongTermDebt/RepaymentsOfLongTermDebt가 아니라
# ProceedsFromLongTermLinesOfCredit/RepaymentsOfLongTermLinesOfCredit로,
# 그 외 장기부채 상환은 RepaymentsOfOtherLongTermDebt로 따로 태깅돼 있었다
# — 단일 태그만 보면 "검증 불가"로 잘못 분류될 뻔했다(실제로는 XBRL
# 데이터가 있었음). 같은 기말일·~1년 구간을 만족하는 태그만 골라 합산—
# 어느 세부 태그를 더했는지는 basis에 각각 그대로 남긴다(사용자 지침:
# 코드가 계산, 역산 금지 — 이것도 '합산'이지 '역산으로 맞추기'가 아니다).
#
# ProceedsFromShortTermDebt/RepaymentsOfShortTermDebt·ProceedsFromNotesPayable/
# RepaymentsOfNotesPayable는 의도적으로 제외했다(seed 목록에 없음) —
# PFE 실제 공시로 직접 확인한 범위 오류(2026-12-06): PFE의
# RepaymentsOfShortTermDebt(상업어음성 단기부채 추정) 2,199M을 더하자
# 잔차가 0.92%→4.52%로 악화됐다. 이 흐름은 기말·기초 잔액으로 쓰는
# LongTermDebtCurrent/Noncurrent(장기부채로 분류된 금액만)의 범위 밖이다
# — "장기부채의 당기 유동성 분류분"과 "진짜 단기 차입금"은 다른 범위이므로,
# 장기부채로 명시된 태그만 합산 대상으로 둔다(새 폴백 태그를 함부로
# 추가하면 안 되는 이유 — 누군가 이 concept에 inferred 태그를 기록하려면
# 이 경계를 반드시 알아야 한다).

_DURATION_TOLERANCE_DAYS = 10  # 회계 캘린더(52/53주 등) 오차 허용
_TARGET_DURATION_DAYS = 365


@dataclass
class RollForwardBasis:
    """비교에 쓴 각 숫자의 출처 — 근거 로그에 그대로 남긴다."""

    label: str
    value: float | None
    tag: str
    accession: str | None
    period_end: date | None
    period_start: date | None = None


@dataclass
class RollForwardResult:
    classification: str  # "match" | "mismatch" | "verification_impossible"
    epsilon: float | None
    pct_of_beginning: float | None
    materiality_applied: bool
    flag: ConstraintFlag | None
    reasons: list[str] = field(default_factory=list)
    basis: list[RollForwardBasis] = field(default_factory=list)
    debt_scope: str = "장기부채 합계(유동성 대체분 포함)"
    source: str = "xbrl"  # "xbrl" | "filing_text"
    llm_calls: int = 0  # XBRL 경로는 항상 0 — 예산 계정에 그대로 더하기 위해 추적
    cost_usd: float = 0.0


def _total_debt_at(
    edgar: EdgarClient, cik: str, as_of: date, accession: str, noncurrent_tag: str, current_tag: str,
) -> tuple[float | None, frozenset[str], list[RollForwardBasis]]:
    """해당 accession이 보고한(비유동+유동) 총액과, 실제로 값을 찾은 태그의
    집합을 함께 반환한다 — 기초·기말 중 한쪽만 두 태그 모두 있고 다른 쪽은
    하나뿐이면(예: HCA — LongTermDebtCurrent가 두 해 모두 없음) "총부채"의
    정의 자체가 두 시점에서 달라지는 범위 불일치이므로, 호출부가 이 집합을
    비교해 명시적으로 걸러낼 수 있어야 한다(사용자 지침: 유동·비유동 재분류
    때문에 범위가 달라지는 경우를 구분할 것)."""
    basis: list[RollForwardBasis] = []
    total = None
    found_tags: set[str] = set()
    for tag in (noncurrent_tag, current_tag):
        facts = [f for f in edgar.get_xbrl_concept(cik, tag, as_of) if f.accession == accession]
        fact = max(facts, key=lambda f: f.period_end) if facts else None
        if fact is not None:
            total = (total or 0.0) + fact.value
            found_tags.add(tag)
            basis.append(RollForwardBasis(label=tag, value=fact.value, tag=tag, accession=fact.accession, period_end=fact.period_end))
        else:
            basis.append(RollForwardBasis(label=tag, value=None, tag=tag, accession=None, period_end=None))
    return (total if found_tags else None), frozenset(found_tags), basis


def _duration_fact_matching(
    edgar: EdgarClient, cik: str, as_of: date, accession: str, tag: str, period_end: date,
) -> XbrlFact | None:
    """같은 accession이 보고한, period_end가 일치하고 기간이 정확히
    ~1년(기초~기말)인 duration 사실만 인정한다 — 분기 수치나 다년 누적치가
    섞여 들어오는 것을 막는다(사용자 지침: 같은 보고기간인지 확인)."""
    facts = [f for f in edgar.get_xbrl_concept(cik, tag, as_of) if f.accession == accession]
    candidates = [f for f in facts if f.period_end == period_end and f.period_start is not None]
    for f in candidates:
        duration_days = (f.period_end - f.period_start).days
        if abs(duration_days - _TARGET_DURATION_DAYS) <= _DURATION_TOLERANCE_DAYS:
            return f
    return None


def _sum_duration_facts(
    edgar: EdgarClient, cik: str, as_of: date, accession: str, tags: tuple[str, ...], period_end: date,
) -> tuple[float | None, list[XbrlFact]]:
    """여러 태그 변형 중 같은 기말일·~1년 구간을 만족하는 것만 전부 합산
    한다(RRX처럼 리볼빙 인출/상환과 기타 장기부채 상환이 서로 다른 태그로
    나뉘어 있는 경우를 커버) — 발견한 태그가 하나도 없으면 None(합계 0을
    "발행·상환이 없었다"는 확정적 사실처럼 돌려주지 않는다. 사용자 지침:
    근거 없으면 0으로 채우지 말 것)."""
    matched: list[XbrlFact] = []
    for tag in tags:
        fact = _duration_fact_matching(edgar, cik, as_of, accession, tag, period_end)
        if fact is not None:
            matched.append(fact)
    if not matched:
        return None, []
    return sum(f.value for f in matched), matched


def _xbrl_scope_label(tags: frozenset[str], noncurrent_tag: str, current_tag: str) -> str:
    """사용자 지침: HCA처럼 비유동만 비교한 경우를 "총부채"로 뭉개지 말고
    결과 표시 자체에 범위를 명시한다(reasons 안의 참고 문구와는 별개로,
    debt_scope 필드 자체가 이미 범위를 드러내야 함)."""
    if tags == {noncurrent_tag, current_tag}:
        return "장기부채 합계(유동성 대체분 포함)"
    if tags == {noncurrent_tag}:
        return "비유동 장기부채만(유동성 대체분 미보고 — 장기부채 합계 중 일부만 비교)"
    if tags == {current_tag}:
        return "유동성 대체분만(비유동 장기부채 미보고 — 장기부채 합계 중 일부만 비교)"
    return "장기부채 합계(유동성 대체분 포함)"


def verify_debt_rollforward_from_xbrl(edgar: EdgarClient, cik: str, filing: Filing) -> RollForwardResult:
    reasons: list[str] = []
    basis: list[RollForwardBasis] = []

    # 고도화 1단계(2026-12-10) — concept_tag_candidates에서 조회(호출
    # 시점에 조회해 모듈 import 시점 크래시를 피한다). 비유동/유동은 이
    # 시장에 후보가 하나씩만 시딩돼 있어 confidence 1순위를 그대로 쓴다.
    noncurrent_tag = resolve_concept_tags("debt_noncurrent", "us-gaap")[0]
    current_tag = resolve_concept_tags("debt_current", "us-gaap")[0]
    issuances_tags = tuple(resolve_concept_tags("debt_issuances", "us-gaap"))
    repayments_tags = tuple(resolve_concept_tags("debt_repayments", "us-gaap"))

    ending_balance, ending_tags, ending_basis = _total_debt_at(edgar, cik, filing.filed_at, filing.accession, noncurrent_tag, current_tag)
    basis.extend(ending_basis)
    if ending_balance is None:
        reasons.append(f"기말 총부채(= {noncurrent_tag} + {current_tag}) 태그 둘 다 없음")

    ending_period_end = next((b.period_end for b in ending_basis if b.period_end is not None), None)
    if ending_period_end is None:
        reasons.append("기말 기준일을 확정할 수 없어 기초 잔액 조회 불가")
        return RollForwardResult(
            classification="verification_impossible", epsilon=None, pct_of_beginning=None,
            materiality_applied=False, flag=None, reasons=reasons, basis=basis,
        )

    # 기초 잔액: 같은 filing이 비교 재무제표로 함께 보고한 "1년 전" 기말 —
    # 다른 accession(복원·재작성 위험)이 아니라 이 filing 자체가 보고한
    # 비교 수치만 쓴다(사용자 지침과 동일한 "이 filing이 보고한 그대로" 원칙,
    # get_xbrl_concept_for_filing의 기존 설계와 일관).
    beginning_period_end = None
    beginning_balance = 0.0
    beginning_tags: set[str] = set()
    for tag in (noncurrent_tag, current_tag):
        facts = [f for f in edgar.get_xbrl_concept(cik, tag, filing.filed_at) if f.accession == filing.accession]
        prior = [f for f in facts if f.period_end < ending_period_end]
        fact = max(prior, key=lambda f: f.period_end) if prior else None
        if fact is not None:
            beginning_balance += fact.value
            beginning_tags.add(tag)
            if beginning_period_end is None:
                beginning_period_end = fact.period_end
            elif beginning_period_end != fact.period_end:
                reasons.append(f"{tag}의 비교 기말일이 다른 태그와 불일치({fact.period_end} vs {beginning_period_end})")
            basis.append(RollForwardBasis(label=f"{tag}(기초)", value=fact.value, tag=tag, accession=fact.accession, period_end=fact.period_end))
        else:
            basis.append(RollForwardBasis(label=f"{tag}(기초)", value=None, tag=tag, accession=None, period_end=None))
    if not beginning_tags:
        reasons.append("같은 공시의 비교 재무제표에서 기초 총부채를 찾지 못함")

    # 범위 일치 확인 — 기초·기말이 "같은 채무 범위"(유동+비유동 둘 다,
    # 또는 둘 다 비유동만)를 설명하는지. 한쪽은 두 태그 모두 있고 다른
    # 쪽은 하나뿐이면, 유동·비유동 재분류 때문에 "총부채" 정의 자체가
    # 두 시점에서 달라진 것일 수 있어 역산 없이 검증 불가로 분류한다
    # (사용자 지침: 유동·비유동 재분류를 구분할 것).
    if ending_tags and beginning_tags and ending_tags != beginning_tags:
        reasons.append(
            f"채무 범위 불일치 — 기말은 {sorted(ending_tags)}, 기초는 {sorted(beginning_tags)}만 "
            "보고(유동·비유동 재분류로 비교 범위 자체가 달라졌을 수 있음)"
        )
        return RollForwardResult(
            classification="verification_impossible", epsilon=None, pct_of_beginning=None,
            materiality_applied=False, flag=None, reasons=reasons, basis=basis,
        )
    if ending_tags and ending_tags != {noncurrent_tag, current_tag}:
        reasons.append(
            f"참고: {sorted(ending_tags)}만으로 비교(두 해 모두 동일) — "
            f"{sorted({noncurrent_tag, current_tag} - ending_tags)} 미보고, 총부채 중 일부만 포함할 수 있음"
        )

    issuances_total, issuances_facts = (
        _sum_duration_facts(edgar, cik, filing.filed_at, filing.accession, issuances_tags, ending_period_end)
        if beginning_period_end else (None, [])
    )
    repayments_total, repayments_facts = (
        _sum_duration_facts(edgar, cik, filing.filed_at, filing.accession, repayments_tags, ending_period_end)
        if beginning_period_end else (None, [])
    )

    if beginning_period_end is not None:
        if issuances_total is None and repayments_total is None:
            # 2026-12-14 — 사용자 요청에 따라 "왜 검증이 안 되는지"를 기술적
            # 태그 이름이 아니라 사실로 먼저 적는다. 발행·상환이 둘 다 없는
            # 것은 거의 항상 "이 발행사가 부채 증감 구성요소를 집계해 공시하지
            # 않는다"는 뜻이고(ROP 등 실측), 데이터 오류가 아니다.
            reasons.append(
                "이 발행사는 부채 증감 구성요소(기간 중 발행액·상환액)를 집계해 공시하지 않습니다 "
                "— 공시되지 않은 항목은 추정하지 않으므로 증감 검증을 수행할 수 없습니다"
            )
        if issuances_total is None:
            reasons.append(f"발행 태그({', '.join(issuances_tags)}) 중 같은 기말일({ending_period_end})·~1년 구간의 사실 없음")
        else:
            for f in issuances_facts:
                basis.append(RollForwardBasis(label=f.tag, value=f.value, tag=f.tag, accession=f.accession, period_end=f.period_end, period_start=f.period_start))
        if repayments_total is None:
            reasons.append(f"상환 태그({', '.join(repayments_tags)}) 중 같은 기말일({ending_period_end})·~1년 구간의 사실 없음")
        else:
            for f in repayments_facts:
                basis.append(RollForwardBasis(label=f.tag, value=f.value, tag=f.tag, accession=f.accession, period_end=f.period_end, period_start=f.period_start))

    if ending_balance is None or not beginning_tags or issuances_total is None or repayments_total is None:
        return RollForwardResult(
            classification="verification_impossible", epsilon=None, pct_of_beginning=None,
            materiality_applied=False, flag=None, reasons=reasons, basis=basis,
        )

    # other_adjustments: 확인된 근거가 없으면 0으로 "채우지" 않는다는 말은
    # 틀린 값을 만들어 끼워 넣지 않는다는 뜻이다 — 여기서는 FX/인수/비현금
    # 변동을 공시에서 아직 교차검증하지 않았으므로 0.0으로 두고, 그 결과
    # 생기는 ε 전체를 "미설명 잔차"로 그대로 보여준다(역산으로 맞추지 않음).
    epsilon, flag = check_roll_forward(beginning_balance, issuances_total, repayments_total, ending_balance, other_adjustments=0.0)
    pct = abs(epsilon) / max(abs(beginning_balance), 1.0)
    classification = "match" if flag is None else "mismatch"
    return RollForwardResult(
        classification=classification, epsilon=epsilon, pct_of_beginning=pct,
        materiality_applied=True, flag=flag, reasons=reasons, basis=basis,
        debt_scope=_xbrl_scope_label(ending_tags, noncurrent_tag, current_tag), source="xbrl",
    )


# --- 공시 주석/현금흐름표 텍스트 보완(사용자 지침, 2026-12-06) ---------
# XBRL 경로가 "검증 불가"로 끝났을 때만 쓴다. LLM은 locate_debt_rollforward
# 로 위치(리터럴 구절)만 찾고, 그 구절이 실제로 원문에 있는지 재검증 →
# 숫자 추출(regex) → 단위 적용 → ε 계산까지 전부 이 함수(코드)가 한다.

# 2000 -> 4500(2026-12-14). graph.py의 _INVESTIGATE_WINDOW_CHARS가 정확히
# 같은 이유로 1500 -> 4500으로 올라가 있었다(graph.py:291-299의 실측 근거:
# BM25가 올바른 청크를 1위로 찾아도 _stitch_windows가 그 청크의 "시작"부터
# 앞으로만 창을 넓히기 때문에, 같은 단락 몇 문장 뒤의 실제 수치가 창 끝을
# 최대 ~3000자 차이로 벗어나는 일이 4건 중 4건에서 재현). 이쪽 창은 그
# 교정을 반영하지 않은 채 2000으로 남아 있었다 — 같은 청커·같은 창 확장
# 방식을 쓰므로 같은 값을 쓰는 게 맞다.
_ROLLFORWARD_TEXT_WINDOW_CHARS = 4500
_NUMBER_RE = re.compile(r"\(?-?[\d][\d,]*\.?\d*\)?")
_UNIT_DIVISOR_TO_MILLIONS = {"millions": 1.0, "thousands": 1_000.0, "actual": 1_000_000.0}


def _normalize_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text)


def _quoted_value(quote: str | None, window_text_norm: str, label: str) -> tuple[float | None, str | None]:
    """LLM이 인용한 구절이 실제로 원문(공백 종류 무관 비교)에 있는지부터
    확인한다 — 없으면 환각으로 보고 거부(사용자 지침과 이 프로젝트의 기존
    프롬프트 주입 방어 원칙, value_is_evidenced_in_text와 동일한 발상을
    "구절" 단위로 적용). 있으면 그 구절 안에서 숫자를 코드가 직접 뽑는다
    (음수는 괄호 표기 관례를 그대로 인정: "(1,234)" → -1234)."""
    if quote is None:
        return None, f"{label}: 위치를 찾지 못함"
    if _normalize_ws(quote) not in window_text_norm:
        return None, f"{label}: LLM이 인용한 구절이 원문에서 확인되지 않아 거부(환각 의심)"
    numbers = _NUMBER_RE.findall(quote)
    if not numbers:
        return None, f"{label}: 인용 구절에서 숫자를 찾지 못함"
    raw = numbers[0]
    negative = raw.startswith("(") or raw.startswith("-")
    value = float(raw.strip("()-").replace(",", ""))
    return (-value if negative else value), None


_ROLLFORWARD_BALANCE_QUERY = "long-term debt balance sheet noncurrent portion current portion carrying amount total debt"
_ROLLFORWARD_FLOW_QUERY = "proceeds from long-term debt repayments of long-term debt financing activities cash flow"

# locate_debt_rollforward의 프롬프트는 debt_scope_description에 "어느
# 실체(entity)의 숫자를 썼는지" 명시하라고 지시한다(app/extraction/
# extractor.py:188-194). 아래 단어들은 그 서술에서 "모회사/연결 기준"을
# 뜻하는 표현 — 이 중 하나라도 들어 있으면 모회사 쪽으로 본다.
_PARENT_ENTITY_HINTS = (
    "consolidated", "parent", "registrant", "the company", "연결", "모회사", "지배기업",
)
# 반대로 자회사를 특정하는 표현. "subsidiary"/"guarantor"가 들어 있으면
# 자회사 쪽으로 본다 — 단 "non-guarantor subsidiaries 제외" 같은 부정
# 문맥까지 구분하려면 자연어 이해가 필요하므로, 여기서는 **판단이 갈리는
# 경우에만** 불일치로 보고(아래 _same_reporting_entity) 애매하면 통과시킨다
# ("근거 없이 거부하지 않는다"는 이 저장소의 기존 가드 설계 원칙과 동일).
_SUBSIDIARY_ENTITY_HINTS = ("subsidiary", "subsidiaries", "guarantor", "자회사", "종속기업")


def _entity_kind(scope_description: str) -> str | None:
    """'parent' | 'subsidiary' | None(판단 불가)."""
    text = scope_description.lower()
    parent = any(h in text for h in _PARENT_ENTITY_HINTS)
    subsidiary = any(h in text for h in _SUBSIDIARY_ENTITY_HINTS)
    if parent and not subsidiary:
        return "parent"
    if subsidiary and not parent:
        return "subsidiary"
    return None  # 둘 다거나 둘 다 아니면 모름


def _same_reporting_entity(balance_scope: str, flow_scope: str) -> bool:
    """두 구간이 같은 보고 실체를 말하는지 — 한쪽은 모회사, 다른 쪽은
    자회사로 **분명히** 갈릴 때만 False. 하나라도 판단 불가면 True(기존
    동작 유지) — 근거가 약할 때 거부로 기울면 지금까지 정상 검증되던
    케이스(DUK 등)를 깨뜨릴 위험이 있어 보수적으로 둔다."""
    kinds = {_entity_kind(balance_scope), _entity_kind(flow_scope)}
    return not (kinds == {"parent", "subsidiary"})


def _stitched_window(document_text: str, query: str, top_k: int, window_chars: int) -> str | None:
    """2026-12-14 교정 — 스팬을 **문서 위치순으로 정렬**한 뒤 이어붙인다.
    locate_sections(BM25)는 관련도 점수 내림차순으로 돌려주는데
    (app/retrieval/bm25_index.py::BM25Index.search), 아래 병합 조건
    (`start <= windows[-1][1]`)은 스팬이 위치순으로 온다고 가정한다 —
    점수순으로 들어오면 병합이 어긋나고, 이어붙인 발췌문이 문서 순서와
    다르게 배열된다.

    이게 바로 모회사·자회사 혼재 문제를 악화시키던 지점이다: 지주회사
    10-K는 보증 자회사(예: Transco/NWP)의 현금흐름표를 같은 문서에 따로
    싣는데, 자회사 구간이 BM25 점수가 더 높으면 **모회사 구간보다 앞에**
    붙어 LLM에게 "먼저 보이는 숫자"가 자회사 것이 된다.

    graph.py의 쌍둥이 함수 _stitch_windows는 같은 로직인데, 호출부가
    `sorted(..., key=lambda s: s.char_offset_start)`로 미리 정렬해서
    이 문제가 없다(graph.py:1621) — 이쪽만 그 정렬이 빠져 있었다."""
    spans = locate_sections(document_text, query, top_k=top_k)
    if not spans:
        return None
    windows: list[tuple[int, int]] = []
    for span in sorted(spans, key=lambda s: s.char_offset_start):
        start = span.char_offset_start
        end = min(start + window_chars, len(document_text))
        if windows and start <= windows[-1][1]:
            windows[-1] = (windows[-1][0], max(windows[-1][1], end))
        else:
            windows.append((start, end))
    return "\n...\n".join(document_text[s:e] for s, e in windows)


def verify_debt_rollforward_from_text(
    edgar: EdgarClient, llm: LLMClient, cik: str, filing: Filing, *, fixture_key: str | None = None,
) -> RollForwardResult:
    """기초·기말 잔액은 대차대조표, 발행·상환은 현금흐름표에 있고 10-K
    안에서 서로 멀리 떨어진 경우가 실제로 많다(WMB로 확인, 2026-12-06) —
    창 하나에 넷을 다 넣으려 하면 못 찾는다. 두 구간을 따로 검색해 따로
    위치를 찾고, 코드가 합친다(같은 locate_debt_rollforward 스키마를
    재사용, 각 호출은 자기 쪽 필드만 채우면 됨)."""
    document_text = edgar.get_filing_text(filing)
    # top_k=4 — WMB 실제 공시로 확인(2026-12-06): 지주회사 10-K는 모회사
    # 외에 보증 자회사(예: Transco/NWP)의 현금흐름표도 같은 문서에 따로
    # 실어, top_k=2로는 BM25가 자회사 쪽(숫자가 다름)을 먼저 집어올 수
    # 있다 — 창을 넓혀 모회사·자회사 구간이 함께 들어올 여지를 늘리고,
    # 어느 실체(entity)인지는 locate_debt_rollforward의 프롬프트가 명시적
    # 으로 모회사/연결 기준만 고르도록 지시한다(특정 발행사 분기 아님).
    balance_window = _stitched_window(document_text, _ROLLFORWARD_BALANCE_QUERY, 4, _ROLLFORWARD_TEXT_WINDOW_CHARS)
    flow_window = _stitched_window(document_text, _ROLLFORWARD_FLOW_QUERY, 4, _ROLLFORWARD_TEXT_WINDOW_CHARS)
    if balance_window is None and flow_window is None:
        return RollForwardResult(
            classification="verification_impossible", epsilon=None, pct_of_beginning=None,
            materiality_applied=False, flag=None,
            reasons=["원문에서 부채 증감(발행·상환·기초·기말) 관련 구간을 찾지 못함"],
            source="filing_text",
        )

    llm_calls = 0
    cost_usd = 0.0
    balance_loc = None
    if balance_window:
        balance_loc, _resp = locate_debt_rollforward(llm, balance_window, fixture_key=fixture_key and f"{fixture_key}_balance")
        llm_calls += 1
        cost_usd += _resp.cost_usd
    flow_loc = None
    if flow_window:
        flow_loc, _resp = locate_debt_rollforward(llm, flow_window, fixture_key=fixture_key and f"{fixture_key}_flow")
        llm_calls += 1
        cost_usd += _resp.cost_usd

    reasons: list[str] = []
    basis: list[RollForwardBasis] = []
    balance_scope = balance_loc.debt_scope_description if balance_loc and balance_loc.found else None
    flow_scope = flow_loc.debt_scope_description if flow_loc and flow_loc.found else None

    # 2026-12-14 — 실체(entity) 일치 검증. 이전까지는 두 구간의
    # debt_scope_description을 비교하지 않고 대차대조표 쪽을 우선 채택했다
    # (`balance_scope or flow_scope`). 그 결과 **대차대조표는 모회사,
    # 현금흐름표는 보증 자회사**를 집어온 경우에도 화면에는 "모회사 기준"
    # 이라고 표시되면서 발행·상환 숫자만 자회사 것이 섞여 들어갈 수 있었다
    # — 지주회사 10-K가 자회사 재무제표를 같이 싣는 실제 구조(WMB로 확인)
    # 에서 생기는 문제이고, 지금까지 코드 쪽 방어는 전혀 없었다(프롬프트
    # 지시만 있었고 그 결과를 검증하지 않았다).
    #
    # 두 구간이 서로 다른 실체를 말하면 ε을 계산하지 않는다 — 다른 실체의
    # 기초·기말과 발행·상환을 더하는 것은 의미가 없고, 그렇게 얻은 ε이
    # "일치"로 나오면 틀린 확정이 된다. 단위 불일치를 이미 같은 방식으로
    # 다루고 있어(아래) 그 관례를 실체에도 적용한 것이다.
    entity_mismatch_reason: str | None = None
    if balance_scope and flow_scope and not _same_reporting_entity(balance_scope, flow_scope):
        entity_mismatch_reason = (
            f"보고 실체 불일치 — 대차대조표 쪽은 '{balance_scope}', 현금흐름표 쪽은 '{flow_scope}'로 "
            "서로 다른 실체(모회사/연결 vs 자회사)를 가리켜 합산 검증 불가"
        )
        reasons.append(entity_mismatch_reason)

    debt_scope = balance_scope or flow_scope or "확인 안 됨"
    if balance_scope and flow_scope and balance_scope != flow_scope and entity_mismatch_reason is None:
        # 실체는 같다고 판단했지만 표현이 다른 경우 — 어느 쪽을 썼는지
        # 숨기지 않고 둘 다 보여준다(이전엔 대차대조표 쪽만 표시됐다).
        debt_scope = f"{balance_scope} / 현금흐름표 쪽: {flow_scope}"

    def _side(loc: DebtRollforwardLocation | None, window_text: str | None, fields: list[tuple[str, str]]) -> dict[str, float | None]:
        out: dict[str, float | None] = {name: None for name, _ in fields}
        if loc is None or not loc.found or window_text is None:
            for name, label in fields:
                reasons.append(f"{label}: 해당 구간에서 위치를 찾지 못함")
            return out
        norm = _normalize_ws(window_text)
        for name, label in fields:
            quote = getattr(loc, f"{name}_text")
            if name == "other_adjustments" and quote is None:
                out[name] = 0.0
                continue
            value, err = _quoted_value(quote, norm, label)
            out[name] = value
            if err:
                reasons.append(err)
        return out

    balance_vals = _side(balance_loc, balance_window, [("beginning_balance", "기초 잔액"), ("ending_balance", "기말 잔액")])
    flow_vals = _side(flow_loc, flow_window, [("issuances", "발행"), ("repayments", "상환"), ("other_adjustments", "기타 조정")])

    unit_balance = balance_loc.unit_declared if balance_loc and balance_loc.found else None
    unit_flow = flow_loc.unit_declared if flow_loc and flow_loc.found else None
    if unit_balance and unit_flow and unit_balance != unit_flow:
        reasons.append(f"단위 불일치 — 대차대조표 쪽({unit_balance}) vs 현금흐름표 쪽({unit_flow})")

    beginning, ending = balance_vals["beginning_balance"], balance_vals["ending_balance"]
    issuances, repayments, other = flow_vals["issuances"], flow_vals["repayments"], flow_vals["other_adjustments"]

    basis.extend(RollForwardBasis(label=lbl, value=val, tag="filing_text", accession=filing.accession, period_end=None)
                 for lbl, val in [("기초 잔액", beginning), ("발행", issuances), ("상환", repayments), ("기타 조정", other), ("기말 잔액", ending)])

    if unit_balance is None:
        reasons.append("대차대조표 쪽 단위 선언 없음 — 금액 크기로 단위를 추정하지 않음(사용자 지침)")
    if unit_flow is None:
        reasons.append("현금흐름표 쪽 단위 선언 없음 — 금액 크기로 단위를 추정하지 않음(사용자 지침)")

    incomplete = (
        beginning is None or issuances is None or repayments is None or ending is None
        # 2026-12-14 — other를 빼먹고 있었다. flow_loc.found가 True이고
        # other_adjustments_text가 있는데 리터럴 인용 검증에 실패하면
        # (_quoted_value가 (None, err) 반환) other만 None이 되는데, 나머지
        # 넷이 다 있으면 incomplete가 False가 되어 아래 나눗셈에서
        # `None / divisor` TypeError가 났다 — graph.py가 그 예외를 삼켜
        # source="error"로 바꾸므로 원인이 전혀 드러나지 않는다. RCL 실측
        # 기록(eval/results/roll_forward/filing_text_fallback_7issuers.txt)이
        # "기타 조정: value=None + 환각 의심" 상태로 한 필드 차이까지
        # 와 있었다.
        or other is None
        or unit_balance is None or unit_flow is None or (unit_balance != unit_flow)
        # 실체가 다르면 합산 자체가 무의미하므로 ε을 내지 않는다(위 참고).
        or entity_mismatch_reason is not None
    )
    if incomplete:
        return RollForwardResult(
            classification="verification_impossible", epsilon=None, pct_of_beginning=None,
            materiality_applied=False, flag=None, reasons=reasons, basis=basis,
            debt_scope=debt_scope, source="filing_text", llm_calls=llm_calls, cost_usd=cost_usd,
        )

    divisor = _UNIT_DIVISOR_TO_MILLIONS[unit_balance]
    beginning_m, issuances_m, repayments_m, ending_m, other_m = (v / divisor for v in (beginning, issuances, repayments, ending, other))
    epsilon, flag = check_roll_forward(beginning_m, issuances_m, repayments_m, ending_m, other_adjustments=other_m)
    pct = abs(epsilon) / max(abs(beginning_m), 1.0)
    classification = "match" if flag is None else "mismatch"
    return RollForwardResult(
        classification=classification, epsilon=epsilon, pct_of_beginning=pct,
        materiality_applied=True, flag=flag, reasons=reasons, basis=basis,
        debt_scope=debt_scope, source="filing_text", llm_calls=llm_calls, cost_usd=cost_usd,
    )


def verify_debt_rollforward(
    edgar: EdgarClient, llm: LLMClient, cik: str, filing: Filing, *, fixture_key: str | None = None,
) -> RollForwardResult:
    """XBRL 우선, 실패 시에만 공시 주석 텍스트로 보완(사용자 지침 순서)."""
    xbrl_result = verify_debt_rollforward_from_xbrl(edgar, cik, filing)
    if xbrl_result.classification != "verification_impossible":
        return xbrl_result
    text_result = verify_debt_rollforward_from_text(edgar, llm, cik, filing, fixture_key=fixture_key)
    # 2026-12-14 — 원문 경로가 "성공"했을 때도 XBRL이 왜 실패했는지 남긴다.
    # 이전에는 text_result.classification이 match/mismatch면 xbrl_result의
    # 이유를 전부 버려서, 사용자는 "왜 구조화 수치가 아니라 원문 추출로
    # 검증됐는지"를 알 수 없었다 — 같은 ε이라도 XBRL 대조와 원문 추출은
    # 신뢰도가 다르므로 그 사실이 보여야 한다.
    text_result.reasons = (
        [f"[XBRL] {r}" for r in xbrl_result.reasons] + [f"[원문] {r}" for r in text_result.reasons]
    )
    return text_result


def _filing_from_ref(ref: FilingRef) -> Filing:
    return Filing(
        accession=ref.id, form=ref.form_label, filed_at=ref.filed_at,
        primary_document=ref.raw.get("primary_document", ""), cik=ref.raw.get("cik", ""),
        report_date=ref.report_date,
    )


# DART 구조화 재무제표 API는 원(raw KRW) 단위 -> /1e6 = 백만원. 이 모듈
# 전용(case_pipeline_kr.py의 동일 상수와 값은 같지만 이 파일 자체가
# 독립적이어야 해서 — Context 참고, 신규 경로 2개가 구 모듈에 의존하지
# 않도록 함) 복제.
_ACCOUNT_API_DIVISOR = 1_000_000

_ROLLFORWARD_DEBT_SCOPE_KR = "장기차입금 합계(유동성 대체분 포함, 사채 제외)"


def verify_debt_rollforward_from_account_facts(
    dart: OpenDartClient, issuer_id: str, filing_ref: FilingRef,
) -> RollForwardResult:
    """OpenDART 쪽 roll-forward 검증 — case_pipeline_kr.py의
    _build_roll_forward_scenario(2026-12-09)와 동일한 계산(값 변경 없음)을
    RollForwardResult/RollForwardBasis 공통 타입으로 반환한다. DART는
    frmtrm_amount(전기 비교 금액)를 같은 응답에서 공짜로 주므로, EDGAR 쪽의
    _total_debt_at/_duration_fact_matching 같은 2차 시점 조회가 전혀
    필요 없다 — LLM 호출도 없다(source="account_fact", llm_calls=0 고정)."""
    reasons: list[str] = []
    basis: list[RollForwardBasis] = []
    bsns_year, reprt_code = bsns_year_and_reprt_code_from_report_nm(filing_ref.form_label)

    noncurrent_tag = resolve_concept_tags("debt_noncurrent", "kr-dart")[0]
    current_tag = resolve_concept_tags("debt_current", "kr-dart")[0]
    issuance_tags = tuple(resolve_concept_tags("debt_issuances", "kr-dart"))
    repayment_tags = tuple(resolve_concept_tags("debt_repayments", "kr-dart"))

    facts = dart.get_account_facts(
        issuer_id, bsns_year, reprt_code, [noncurrent_tag, current_tag, *issuance_tags, *repayment_tags], fs_div="CFS",
    )
    by_name = {f.account_nm: f for f in facts}

    def _impossible() -> RollForwardResult:
        return RollForwardResult(
            classification="verification_impossible", epsilon=None, pct_of_beginning=None,
            materiality_applied=False, flag=None, reasons=reasons, basis=basis,
            debt_scope=_ROLLFORWARD_DEBT_SCOPE_KR, source="account_fact",
        )

    noncurrent, current = by_name.get(noncurrent_tag), by_name.get(current_tag)
    for tag, fact in ((noncurrent_tag, noncurrent), (current_tag, current)):
        basis.append(RollForwardBasis(
            label=tag, value=fact.thstrm_amount / _ACCOUNT_API_DIVISOR if fact else None, tag=tag,
            accession=fact.rcept_no if fact else None,
            period_end=date.fromisoformat(period_end_for_report(bsns_year, reprt_code)) if fact else None,
        ))
    if noncurrent is None and current is None:
        reasons.append(f"기말 {noncurrent_tag}·{current_tag} 계정 둘 다 없음")
        return _impossible()
    ending = (noncurrent.thstrm_amount if noncurrent else 0.0) + (current.thstrm_amount if current else 0.0)

    if noncurrent is None or current is None or noncurrent.frmtrm_amount is None or current.frmtrm_amount is None:
        reasons.append("기초(전기) 비교 금액을 같은 응답에서 찾지 못함(frmtrm_amount 없음)")
        return _impossible()
    beginning = noncurrent.frmtrm_amount + current.frmtrm_amount
    basis.append(RollForwardBasis(label=f"{noncurrent_tag}(기초)", value=noncurrent.frmtrm_amount / _ACCOUNT_API_DIVISOR, tag=noncurrent_tag, accession=noncurrent.rcept_no, period_end=None))
    basis.append(RollForwardBasis(label=f"{current_tag}(기초)", value=current.frmtrm_amount / _ACCOUNT_API_DIVISOR, tag=current_tag, accession=current.rcept_no, period_end=None))

    issuance_facts = [by_name[t] for t in issuance_tags if t in by_name]
    repayment_facts = [by_name[t] for t in repayment_tags if t in by_name]
    if not issuance_facts or not repayment_facts:
        reasons.append("발행(증가)·상환(감소) 현금흐름 계정 중 하나 이상을 찾지 못함")
        return _impossible()
    issuances = sum(f.thstrm_amount for f in issuance_facts)
    # 현금흐름표의 상환(감소)은 음수로 공시된다 — check_roll_forward는 양의
    # 크기를 빼는 쪽이라 절댓값으로 바꾼다(부호 자체가 근거이므로 basis에는
    # 원래 부호 그대로 남긴다).
    repayments = sum(abs(f.thstrm_amount) for f in repayment_facts)
    ending_period_end = date.fromisoformat(period_end_for_report(bsns_year, reprt_code))
    for f in issuance_facts + repayment_facts:
        basis.append(RollForwardBasis(label=f.account_nm, value=f.thstrm_amount / _ACCOUNT_API_DIVISOR, tag=f.account_nm, accession=f.rcept_no, period_end=ending_period_end))

    beginning_m, issuances_m, repayments_m, ending_m = (v / _ACCOUNT_API_DIVISOR for v in (beginning, issuances, repayments, ending))
    epsilon, flag = check_roll_forward(beginning_m, issuances_m, repayments_m, ending_m, other_adjustments=0.0)
    pct = abs(epsilon) / max(abs(beginning_m), 1.0)
    return RollForwardResult(
        classification="match" if flag is None else "mismatch", epsilon=epsilon, pct_of_beginning=pct,
        materiality_applied=True, flag=flag, reasons=reasons, basis=basis,
        debt_scope=_ROLLFORWARD_DEBT_SCOPE_KR, source="account_fact",
    )


def verify_debt_rollforward_for_market(
    adapter: IngestionAdapter, llm: LLMClient, issuer_id: str, filing_ref: FilingRef, *, fixture_key: str | None = None,
) -> RollForwardResult:
    """고도화 4단계(2026-12-11) — graph.py의 verify_roll_forward 노드가
    시장과 무관하게 호출하는 유일한 진입점. frmtrm_amount 비대칭(Context
    참고 — DART는 전년도 비교값을 공짜로 주고 EDGAR는 2차 조회가
    필요하다)이 구조적이라, 기존 verify_debt_rollforward(EDGAR 전용,
    Tupperware가 직접 호출 중)의 시그니처는 그대로 두고 여기서 시장별로
    분기한다 — 억지로 하나의 "풍부한 타입"으로 합치면 한쪽이 이미 가진
    걸 또 찾게 하거나 다른 쪽이 못 주는 걸 공짜로 주는 척하게 된다."""
    if adapter.market == "kr-dart":
        return verify_debt_rollforward_from_account_facts(adapter.raw_client, issuer_id, filing_ref)
    return verify_debt_rollforward(adapter.raw_client, llm, issuer_id, _filing_from_ref(filing_ref), fixture_key=fixture_key)
