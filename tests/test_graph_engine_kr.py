"""공통 LangGraph 엔진(graph.py)에 한국(kr-dart/OpenDART)을 연결한
통합 테스트(고도화 4단계 Phase B, 2026-12-12). 전부 fixture 기반(무과금,
FixtureLLMClient + fake OpenDartClient) — 실비용 검증은 별도(사용자 승인
후 1회 real Kukdo 실행, 이 파일 대상 아님).

국도화학(007690, corp_code 00104388) 실측값은 tests/test_case_pipeline_kr.py
와 동일 — 구 선형 파이프라인과 신규 공통 그래프가 같은 입력에서 같은 D·
현금·신용한도 수치를 내는지 교차검증한다. 두 경로의 '최종' 판정은 다를
수 있다(의도된 설계 차이, 아래 테스트 1 docstring 참고) — graph.py는 이미
확정된 판정이면 조사를 건너뛰는 최적화가 있고, 구 선형 파이프라인은 체인
증명 목적상 항상 조사한다(case_pipeline_kr.py 모듈 docstring 참고)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from app.ingestion.opendart_adapter import OpenDartAdapter
from app.ingestion.opendart_client import AccountFact, Disclosure
from app.orchestration.graph import resume_case, start_case

_KUKDO_CORP_CODE = "00104388"
_KUKDO_STOCK_CODE = "007690"
_KUKDO_AS_OF = date(2024, 4, 1)
_KUKDO_DISCLOSURE = Disclosure(
    rcept_no="20240307000864", corp_code=_KUKDO_CORP_CODE, corp_name="국도화학",
    stock_code=_KUKDO_STOCK_CODE, report_nm="사업보고서 (2023.12)", rcept_dt=date(2024, 3, 7),
)

# tests/test_case_pipeline_kr.py의 _REAL_LAYOUT_FACILITY_TEXT와 동일한 실제
# 문서 레이아웃 — 국도화학 FY2023 실제 원문(다열 표가 평문으로 평탄화됨).
# 두 문단이 필요하다 — locate_sections/BM25는 청크가 1개뿐인 "코퍼스"에서는
# 모든 용어의 IDF가 비양수가 돼 점수를 못 내므로(실측 확인, 2026-12-12),
# 문단 하나만 쓰면 이 질의가 spans=[]로 조용히 실패한다.
_DISTRACTOR_TEXT = (
    "회사의 개요\n당사는 에폭시 수지 및 도료 등을 생산하는 특수화학 제조기업으로, "
    "국내외 주요 생산기지를 통해 안정적인 공급망을 유지하고 있습니다. 주요 매출처는 "
    "조선, 건설, 자동차 산업 등 다양한 전방산업에 걸쳐 분산되어 있습니다.\n\n"
    "영업의 현황\n당기 매출액은 전기 대비 소폭 증가하였으며, 원재료 가격 안정화에 따라 "
    "매출원가율이 개선되었습니다. 해외 법인의 생산 효율화 노력도 지속되고 있습니다.\n\n"
)
_REAL_LAYOUT_FACILITY_TEXT = (
    _DISTRACTOR_TEXT
    + "우발상황 및 약정사항\n"
    "(2) 당기말 현재 연결회사의 주요 약정사항은 다음과 같습니다.\n"
    "(원화단위 : 천원, USD, EUR, CNY, INR)\n"
    "약정사항의종류\n원화대출한도\n일반대출한도\n"
    "금융기관\n신한은행 외\n신한은행 외\n"
    "약정한도\n153,200,000\nCNY 108,000,000\n"
    "사 용 액\n62,500,000\nCNY 108,000,000\n"
    "내     용\n무역금융 외\n운영자금 외\n"
    + _DISTRACTOR_TEXT
)


@dataclass
class _FakeOpenDartClient:
    disclosures: list
    facts: list
    filing_text: str = ""
    corp_code: str = _KUKDO_CORP_CODE  # 고도화 5단계 — 다른 발행사(비큐레이션) 테스트용으로 오버라이드 가능

    def get_corp_code_for_stock_code(self, stock_code):
        return self.corp_code

    def get_disclosures(self, corp_code, as_of, *, bgn_de, report_type="A"):
        matching = [d for d in self.disclosures if d.rcept_dt <= as_of]
        return sorted(matching, key=lambda d: d.rcept_dt, reverse=True)

    def get_account_facts(self, corp_code, bsns_year, reprt_code, account_names, *, fs_div="CFS"):
        if account_names is None:
            return list(self.facts)
        return [f for f in self.facts if f.account_nm in account_names]

    def get_filing_text(self, rcept_no):
        return self.filing_text

    def document_url(self, rcept_no):
        return f"https://dart.fss.or.kr/dsaf001/main.do?rcpNo={rcept_no}"


def _patch_adapter(monkeypatch, *, facts, filing_text=_REAL_LAYOUT_FACILITY_TEXT, disclosures=None, corp_code=_KUKDO_CORP_CODE):
    """_get_ingestion_adapter(_get_llm과 동일한 팩토리 모양)를 가짜
    OpenDartAdapter로 교체 — 실제 OpenDartClient/네트워크 없음. 반증 탐색이
    항상 '후속 공시 없음'으로 자명하게 끝나도록 disclosures는 기본적으로
    원 사례 1건뿐으로 둔다(falsify_conclusion도 무과금으로 끝남). corp_code를
    국도화학이 아닌 값으로 주면 _CURATED_CANDIDATES_BY_ISSUER에 없는 "새
    발행사"가 되어 비큐레이션 공통 경로를 타게 된다(고도화 5단계)."""
    client = _FakeOpenDartClient(
        disclosures=disclosures if disclosures is not None else [_KUKDO_DISCLOSURE],
        facts=facts, filing_text=filing_text, corp_code=corp_code,
    )
    adapter = OpenDartAdapter(client)
    monkeypatch.setattr("app.orchestration.graph._get_ingestion_adapter", lambda state: adapter)


def test_kukdo_real_numbers_confirmed_by_cash_alone_skips_investigation(monkeypatch):
    """국도화학 FY2023 실측값(D=22,360.2, 현금=44,664.7, 전부 백만원) —
    현금 단독으로 D를 이미 덮어 initial_solve에서 바로 확정된다. 공통
    그래프는 이미 확정된 판정이면 investigate를 건너뛰므로(route_after_
    initial_solve) 신용한도(90,700.0)는 이 경로에서 반영되지 않는다 —
    구 선형 파이프라인(case_pipeline_kr.py, final_g_max=-113004.5)과는
    의도적으로 다른 숫자가 나온다(모듈 docstring 참고). ingest/roll_forward
    는 두 경로가 완전히 같은 D·현금·부채증감 수치를 내는지 교차검증한다."""
    facts = [
        AccountFact(account_nm="유동성장기부채", thstrm_amount=22_360_188_829.0, frmtrm_amount=40_364_761_144.0,
                    currency="KRW", rcept_no="20240307000864", bsns_year="2023", reprt_code="11011", sj_div="BS"),
        AccountFact(account_nm="현금및현금성자산", thstrm_amount=44_664_702_089.0, currency="KRW",
                    rcept_no="20240307000864", bsns_year="2023", reprt_code="11011", sj_div="BS"),
    ]
    _patch_adapter(monkeypatch, facts=facts)

    r1 = start_case(ticker=_KUKDO_STOCK_CODE, as_of=_KUKDO_AS_OF, tau=0.0, market="kr-dart", fixture_plan={})
    assert r1.status == "pending_approval"
    assert r1.interrupt["ticker"] == _KUKDO_STOCK_CODE

    r2 = resume_case(r1.case_id, approved=True)
    assert r2.status == "done"
    s = r2.state

    assert s["market"] == "kr-dart"
    assert s["issuer_id"] == _KUKDO_CORP_CODE
    assert round(s["d_value"], 1) == 22360.2
    assert round(s["cash_value"], 1) == 44664.7
    assert round(s["pre_g_max"], 1) == -22304.5
    assert s["pre_verdict"] == "sufficiency_confirmed"

    # investigate를 건너뛰었으므로 facility가 반영되지 않은 pre_g_max와 같다.
    assert round(s["final_g_max"], 1) == -22304.5
    assert s["final_verdict"] == "sufficiency_confirmed"
    assert "investigate" not in [t["stage"] for t in s["trace"]]

    rf = s["roll_forward_verification"]
    assert rf["source"] == "account_fact" and rf["llm_calls"] == 0 and rf["cost_usd"] == 0.0

    assert s["falsification_status"] == "passed"
    assert s["cost_usd_used"] == 0.0  # LLM 호출 전혀 없음(큐레이션 후보 + 구조화 API만)

    # evidence_spans에 OPENDART/kr-dart가 정확히 기록되는지(US 리터럴 재사용 아님).
    from app.ledger.repo import get_connection

    rows = get_connection().execute(
        "SELECT source_system FROM evidence_spans WHERE issuer_id = ? ORDER BY received_at DESC LIMIT 5", [_KUKDO_CORP_CODE],
    ).fetchall()
    assert rows and all(r[0] == "OPENDART" for r in rows)


def test_kukdo_investigate_resolves_facility_via_structured_table_parse(monkeypatch):
    """합성 D/현금(현금 단독으로는 D를 못 덮음)으로 pre_verdict를 의도적으로
    undetermined로 만들어 investigate()가 실제로 돌게 한다 — 코드 regex
    경로(try_structured_table_parse)가 LLM 호출 없이 가용액 90,700.0을
    확정하는지 확인하는 것이 이 테스트의 목적(고도화 4단계 Phase B의
    핵심 신규 분기). rank_unknowns만 LLM(fixture)을 1회 호출 — 후보가
    1개뿐이라도 '어느 후보를 조사할지' 선택 자체는 기존처럼 호출한다."""
    facts = [
        AccountFact(account_nm="유동성장기부채", thstrm_amount=100_000_000_000.0,
                    currency="KRW", rcept_no="20240307000864", bsns_year="2023", reprt_code="11011", sj_div="BS"),
        AccountFact(account_nm="현금및현금성자산", thstrm_amount=5_000_000_000.0,
                    currency="KRW", rcept_no="20240307000864", bsns_year="2023", reprt_code="11011", sj_div="BS"),
    ]
    _patch_adapter(monkeypatch, facts=facts)

    r1 = start_case(
        ticker=_KUKDO_STOCK_CODE, as_of=_KUKDO_AS_OF, tau=0.0, market="kr-dart",
        fixture_plan={"rank_1": "kukdo_rank_unknowns_round1"},
    )
    r2 = resume_case(r1.case_id, approved=True)
    assert r2.status == "done"
    s = r2.state

    assert round(s["d_value"], 1) == 100000.0
    assert round(s["cash_value"], 1) == 5000.0
    assert s["pre_verdict"] == "undetermined"  # 현금만으론 미확정 — investigate 진입 확인

    stages = [t["stage"] for t in s["trace"]]
    assert "rank_unknowns" in stages and "investigate" in stages

    investigate_step = next(t for t in s["trace"] if t["stage"] == "investigate")
    assert "코드 계산" in investigate_step["description"]
    assert "90,700.0" in investigate_step["description"]

    assert s["resolved_resources"] == {"credit_line_availability": 90700.0}
    # D 100000 - 현금 5000 - 신용한도 90700 = 4300(완전 확정, shortfall).
    assert round(s["final_g_min"], 1) == 4300.0
    assert round(s["final_g_max"], 1) == 4300.0
    assert s["final_verdict"] == "shortfall_confirmed"
    assert s["cost_usd_used"] == 0.0  # rank_unknowns도 fixture라 $0 — 신용한도 추출 자체는 LLM 호출 0건

    # FinancialObject가 code:regex_row_parse로 기록됐는지(LLM 추출 아님 — investigate()의 바이패스 설계 확인).
    from app.ledger.repo import get_connection

    row = get_connection().execute(
        "SELECT extracted_by, confidence FROM financial_objects WHERE issuer_id = ? ORDER BY created_at DESC LIMIT 1",
        [_KUKDO_CORP_CODE],
    ).fetchone()
    assert row == ("code:regex_row_parse", 0.95)


# LLM 폴백 경로(try_structured_table_parse가 None을 돌려줄 때) 자체는
# 의도적으로 테스트하지 않는다 — investigate()의 is_curated 분기는
# unit_divisor를 강제로 None으로 두는데(RRX 큐레이션 경로의 기존 보장,
# "같은 비용·trace" — 건드리면 안 됨), 이는 "LLM이 이미 D·현금과 같은
# 단위(백만 단위)로 값을 돌려준다"는 RRX 쪽 가정에 맞춘 것이다. 국도화학
# 신용한도 주석은 LLM이 원문 그대로(천원 단위) 돌려주므로, 이 분기를 타면
# 1000배 큰 값이 그대로 쓰인다 — case_pipeline_kr.py 모듈 docstring이
# 이미 명시한 "이번 1곳 큐레이션에 한정된 최적화이며 일반화하려면 재검증이
# 필요하다"는 한계가 공통 그래프에도 그대로 적용된다(Phase C 대상). 실제
# 국도화학 문서는 늘 regex가 성공하므로(그러라고 큐레이션한 것) 이 경로가
# 실제로 도달하지는 않는다.
#
# 반면 아래 테스트는 "국도화학이 아닌 새 한국 발행사"(비큐레이션, is_curated
# =False)의 LLM 폴백 경로다 — 이 경로는 고도화 5단계(2026-12-13)로 실제
# 일반화됐으므로 지금은 테스트 대상이다. 위 "의도적으로 테스트하지 않는다"
# 는 is_curated=True(큐레이션된 발행사)의 LLM 폴백에만 해당한다.

_NEW_ISSUER_CORP_CODE = "00999999"  # 합성 — 실제 존재하지 않는 corp_code, 큐레이션 안 됨
_NEW_ISSUER_STOCK_CODE = "999999"
_NEW_ISSUER_DISCLOSURE = Disclosure(
    rcept_no="20261001000111", corp_code=_NEW_ISSUER_CORP_CODE, corp_name="합성전자",
    stock_code=_NEW_ISSUER_STOCK_CODE, report_nm="사업보고서 (2025.12)", rcept_dt=date(2026, 3, 10),
)
_NEW_ISSUER_DISTRACTOR = (
    "회사의 개요\n당사는 전자부품을 생산하는 제조기업으로, 국내외 주요 생산기지를 통해 "
    "안정적인 공급망을 유지하고 있습니다. 주요 매출처는 가전, 통신 산업 등 다양한 "
    "전방산업에 걸쳐 분산되어 있습니다.\n\n"
    "영업의 현황\n당기 매출액은 전기 대비 소폭 증가하였으며, 원재료 가격 안정화에 따라 "
    "매출원가율이 개선되었습니다. 해외 법인의 생산 효율화 노력도 지속되고 있습니다.\n\n"
)
# 국도화학과 의도적으로 다른 레이아웃(문장형, 컬럼 평탄화 아님) — 국도화학
# 전용 regex(_parse_won_facility_amounts, "원화대출한도" 앵커 필요)가 매칭
# 되지 않아 LLM 폴백 경로를 강제로 타게 한다(try_structured_table_parse가
# None을 돌려줌을 실측 확인). 새 한국어 질의(discovery/liquidity)가 실제로
# 찾아내는지도 실측 확인(아래 테스트 작성 전 별도 스크립트로 검증).
_NEW_ISSUER_FACILITY_TEXT = (
    "차입금 및 약정사항\n"
    "당사는 유동성 확보를 위해 주거래은행과 신용공여 한도대출 약정을 체결하고 있습니다. "
    "(원화단위 : 천원)\n"
    "당사는 OO은행과 일반대출한도 약정을 체결하고 있으며, 약정한도는 50,000,000천원이고 "
    "이 중 30,000,000천원을 사용하여 가용(미사용)금액은 20,000,000천원입니다. "
    "이 여신약정은 자금조달 차입능력 확충을 위한 것입니다.\n"
)


def test_new_noncurated_korean_issuer_resolves_facility_via_llm_fallback(monkeypatch):
    """고도화 5단계(2026-12-13) 핵심 실증 — 국도화학이 아닌 '합성전자'(전혀
    다른 corp_code, _CURATED_CANDIDATES_BY_ISSUER에 없음)가 공통 그래프의
    비큐레이션 경로(discover_facilities의 LLM 발견 → investigate()의 LLM
    폴백 추출)로 실제 동작하는지 확인한다 — 3개 수정 전부를 한 번에 검증:
    (1) 한국어 탐색·유동성 질의가 합성 원문에서 실제로 시설을 찾아내는지,
    (2) "원화단위 : 천원" 선언을 보고 천원->백만원(/1000) 정규화가 적용되는지
    (3) currency="KRW"인 추출 결과가 facility_identity_plausible에서 더
    이상 "USD 아님"으로 거부되지 않는지."""
    facts = [
        AccountFact(account_nm="유동성장기부채", thstrm_amount=100_000_000_000.0,
                    currency="KRW", rcept_no="20261001000111", bsns_year="2025", reprt_code="11011", sj_div="BS"),
        AccountFact(account_nm="현금및현금성자산", thstrm_amount=5_000_000_000.0,
                    currency="KRW", rcept_no="20261001000111", bsns_year="2025", reprt_code="11011", sj_div="BS"),
    ]
    filing_text = _NEW_ISSUER_DISTRACTOR + _NEW_ISSUER_FACILITY_TEXT + _NEW_ISSUER_DISTRACTOR
    _patch_adapter(
        monkeypatch, facts=facts, filing_text=filing_text,
        disclosures=[_NEW_ISSUER_DISCLOSURE], corp_code=_NEW_ISSUER_CORP_CODE,
    )

    r1 = start_case(
        ticker=_NEW_ISSUER_STOCK_CODE, as_of=date(2026, 4, 1), tau=0.0, market="kr-dart",
        fixture_plan={
            "discover_facilities": "kr_new_issuer_discover_facilities",
            "rank_1": "kr_new_issuer_rank_1",
            "extract_facility_0": "kr_new_issuer_extract_facility",
        },
    )
    r2 = resume_case(r1.case_id, approved=True)
    assert r2.status == "done"
    s = r2.state

    assert s["issuer_id"] == _NEW_ISSUER_CORP_CODE
    assert s["issuer_id"] != _KUKDO_CORP_CODE  # 큐레이션 대상이 전혀 아님을 재확인
    assert round(s["d_value"], 1) == 100000.0
    assert round(s["cash_value"], 1) == 5000.0
    assert s["pre_verdict"] == "undetermined"

    stages = [t["stage"] for t in s["trace"]]
    assert "discover_facilities" in stages  # 큐레이션 스킵이 아니라 실제 LLM 발견 경로를 탔음
    assert "investigate" in stages

    discover_step = next(t for t in s["trace"] if t["stage"] == "discover_facilities")
    assert "일반대출한도" in discover_step["description"]

    investigate_step = next(t for t in s["trace"] if t["stage"] == "investigate")
    assert "근거검증 통과" in investigate_step["description"]
    assert "코드 계산" not in investigate_step["description"]  # regex 아니라 LLM 폴백 경로 확인

    # 단위 정규화 확인 — 20,000,000(원문 그대로, 천원) / 1000 = 20,000.0(백만원).
    # 이게 안 됐으면(버그 재현) 20,000,000.0 그대로 쓰여 아래 단언이 실패한다.
    assert s["resolved_resources"] == {"facility_0": 20000.0}

    # D 100,000 - 현금 5,000 - 신용한도 20,000 = 75,000(완전 확정, shortfall).
    assert round(s["final_g_min"], 1) == 75000.0
    assert round(s["final_g_max"], 1) == 75000.0
    assert s["final_verdict"] == "shortfall_confirmed"

    # FinancialObject에 KRW로 올바르게 기록됐는지(USD로 거부되지 않았음을 재확인).
    from app.ledger.repo import get_connection

    row = get_connection().execute(
        "SELECT currency, extracted_by FROM financial_objects WHERE issuer_id = ? ORDER BY created_at DESC LIMIT 1",
        [_NEW_ISSUER_CORP_CODE],
    ).fetchone()
    assert row[0] == "KRW"
    assert row[1] != "code:regex_row_parse"  # LLM 추출(fixture) 경로 확인
