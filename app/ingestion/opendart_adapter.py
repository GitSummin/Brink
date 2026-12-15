"""OpenDartAdapter — IngestionAdapter(app/ingestion/adapter.py)를 기존
OpenDartClient에 위임으로 구현한다(고도화 4단계 Phase B, 2026-12-12).
EdgarAdapter와 달리 순수 위임만은 아니다 — DART의 report_type="A"가
사업·반기·분기보고서를 한데 묶어 반환하므로(EDGAR의 form 파라미터처럼
서버가 걸러주지 않음), list_filings가 report_nm 접두어로 "사업보고서"만
직접 걸러낸다(아래 참고).

국도화학(007690, corp_code 00104388) 1곳 큐레이션 검증 — case_pipeline_kr.py
의 run_case_kr과 동일한 계산(값 변경 없음), 새 조회 로직은 없다. 신용한도
regex 빠른경로(_parse_won_facility_amounts)·질의 상수(_FACILITY_QUERY)는
case_pipeline_kr.py가 유일한 검증된 출처라 그대로 import해서 쓴다(복제
아님) — graph.py의 큐레이션 후보 등록도 같은 상수를 그대로 재사용한다."""

from __future__ import annotations

from datetime import date

from app.ingestion.adapter import ConceptValue, FilingRef
from app.ingestion.opendart_client import (
    Disclosure,
    OpenDartClient,
    bsns_year_and_reprt_code_from_report_nm,
    period_end_for_report,
)
from app.orchestration.case_pipeline_kr import _FACILITY_UNIT_DIVISOR, _parse_won_facility_amounts


def _to_filing_ref(disclosure: Disclosure) -> FilingRef:
    return FilingRef(
        id=disclosure.rcept_no, form_label=disclosure.report_nm, filed_at=disclosure.rcept_dt,
        report_date=None,  # DART list.json은 결산기준일을 안 줌 — get_concept_value_for_tag가 report_nm에서 역산
        raw={"corp_code": disclosure.corp_code, "corp_name": disclosure.corp_name, "stock_code": disclosure.stock_code},
    )


class OpenDartAdapter:
    source_system = "OPENDART"
    market = "kr-dart"
    # DART report_type 코드 — find_latest_subsequent_filing이 "후속 정기공시"를
    # 찾을 때 쓴다("A" = 사업·반기·분기보고서 전체, EDGAR의 "10-Q"처럼 특정
    # 서식 하나만 고르지 않는다 — DART 쪽엔 그렇게 좁은 서식 코드가 없다).
    default_subsequent_filing_form = "A"

    def __init__(self, client: OpenDartClient | None = None, *, fs_div: str = "CFS"):
        self.raw_client = client or OpenDartClient()
        # CFS(연결)/OFS(별도) — 이 1곳 큐레이션은 항상 연결 기준(저장소 전체에
        # fs_div="OFS"를 실제로 쓰는 호출이 0건, adapter.py 모듈 docstring 참고).
        self.fs_div = fs_div

    def resolve_issuer(self, identifier: str) -> str:
        return self.raw_client.get_corp_code_for_stock_code(identifier)

    def list_filings(
        self, issuer_id: str, as_of: date, *, form_or_report_type: str, lookback_start: date | None = None,
    ) -> list[FilingRef]:
        # form_or_report_type(예: ingest()가 넘기는 "10-K")은 EDGAR 어휘라
        # 여기선 쓰지 않는다 — DART의 report_type="A"는 사업·반기·분기보고서를
        # 전부 묶어서 반환하므로(서버가 서식별로 안 걸러줌), "가장 최근 사업
        # (연간)보고서"를 원하는 공통 ingest()의 의도를 report_nm 접두어로
        # 클라이언트에서 직접 걸러 맞춘다 — EDGAR의 get_filings(form=...)가
        # 서버 쪽에서 하는 필터링을 DART 쪽은 이 자리에서 대신하는 것.
        bgn_de = lookback_start or date(as_of.year - 2, 1, 1)
        disclosures = self.raw_client.get_disclosures(issuer_id, as_of, bgn_de=bgn_de, report_type="A")
        annual = [
            d for d in disclosures
            if (d.report_nm.startswith("사업보고서") or "]사업보고서" in d.report_nm)
            # 2026-12-14 — [첨부정정]은 "첨부서류만 고친 정정본"이라 본문
            # 문서가 아예 없다(document.xml이 status 014 "파일이 존재하지
            # 않습니다"를 돌려준다). 목록은 접수일 내림차순이라 이게 맨 앞에
            # 오면 ingest()가 그걸 집어 분석이 불가능했다 — 현대제철(004020)이
            # 신규 발행사 확장 배치에서 2회 연속 실패한 원인이다.
            # [기재정정](본문을 고친 정정본)은 본문이 있으므로 제외하지 않는다.
            #
            # 안전성 실측 확인(2026-12-14): 이미 실행된 한국 18개사의 최신
            # 사업보고서를 전수 조회한 결과 10건이 '사업보고서', 8건이
            # '[기재정정]사업보고서'였고 '[첨부정정]'을 집는 발행사는
            # 현대제철 단 1곳뿐이었다 — 즉 이 필터는 기존 18개사의 판정을
            # 바꿀 수 없다("어느 공시에 앵커링하는가"를 건드리지 않는다).
            and "[첨부정정]" not in d.report_nm
        ]
        return [_to_filing_ref(d) for d in annual]

    def get_concept_value_for_tag(self, issuer_id: str, tag_or_account: str, filing: FilingRef) -> ConceptValue | None:
        bsns_year, reprt_code = bsns_year_and_reprt_code_from_report_nm(filing.form_label)
        facts = self.raw_client.get_account_facts(issuer_id, bsns_year, reprt_code, [tag_or_account], fs_div=self.fs_div)
        if not facts:
            return None
        fact = facts[0]
        return ConceptValue(
            value=fact.thstrm_amount, unit=fact.currency, tag_or_account=fact.account_nm,
            period_end=date.fromisoformat(period_end_for_report(bsns_year, reprt_code)),
            source_filing_id=fact.rcept_no,
            # DART는 frmtrm_amount(전기 비교 금액)를 같은 행에서 공짜로 준다
            # (EDGAR와의 비대칭, adapter.py 모듈 docstring 참고).
            prior_period_value=fact.frmtrm_amount, prior_period_end=None,
        )

    def get_concept_candidates_pool(self, issuer_id: str, filing: FilingRef) -> list[tuple[str, float, str]]:
        bsns_year, reprt_code = bsns_year_and_reprt_code_from_report_nm(filing.form_label)
        facts = self.raw_client.get_account_facts(issuer_id, bsns_year, reprt_code, None, fs_div=self.fs_div)
        return [(f.account_nm, f.thstrm_amount, f.currency) for f in facts]

    def get_filing_text(self, filing: FilingRef) -> str:
        return self.raw_client.get_filing_text(filing.id)

    def document_url(self, filing: FilingRef) -> str:
        return self.raw_client.document_url(filing.id)

    def find_latest_subsequent_filing(
        self, issuer_id: str, as_of: date, after_filed_at: date, *, lookback_start: date | None = None,
    ) -> FilingRef | None:
        # 지연 import — EdgarAdapter.find_latest_subsequent_filing과 동일한
        # 이유(graph.py 모듈 네임스페이스에서 그때그때 찾아 호출해야 기존
        # 테스트의 monkeypatch("app.orchestration.graph.find_latest_subsequent_disclosure")
        # 가 계속 유효하다 — Phase A에서 실측으로 확인된 문제의 재발 방지).
        from app.orchestration import graph as _graph_module

        bgn_de = lookback_start or after_filed_at  # after_filed_at 이전 공시는 아래서 걸러지므로 더 당길 필요 없음
        disclosure = _graph_module.find_latest_subsequent_disclosure(
            self.raw_client, issuer_id, as_of, after_filed_at, bgn_de=bgn_de, report_type=self.default_subsequent_filing_form,
        )
        return _to_filing_ref(disclosure) if disclosure is not None else None

    def try_structured_table_parse(self, window_text: str) -> tuple[float, float] | None:
        parsed = _parse_won_facility_amounts(window_text)
        if parsed is None:
            return None
        committed_raw, drawn_raw = parsed  # 원문 그대로(천원 단위) — case_pipeline_kr.py와 동일 규칙
        committed = committed_raw / _FACILITY_UNIT_DIVISOR  # -> 백만원(D·현금과 같은 단위로 완전히 정규화해서 반환)
        available = (committed_raw - drawn_raw) / _FACILITY_UNIT_DIVISOR
        return committed, available
