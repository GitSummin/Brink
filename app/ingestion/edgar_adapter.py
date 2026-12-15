"""EdgarAdapter — IngestionAdapter(app/ingestion/adapter.py)를 기존
EdgarClient에 순수 위임으로 구현한다(고도화 4단계, 2026-12-11). 새 조회
로직은 없다 — graph.py의 6개 노드가 지금 EdgarClient를 직접 부르던 것을
그대로 감싸기만 한다(행동 변화 없음, 이게 Phase A의 성공 기준 전부)."""

from __future__ import annotations

from datetime import date

from app.ingestion.adapter import ConceptValue, FilingRef
from app.ingestion.edgar_client import EdgarClient, Filing


def _to_filing_ref(filing: Filing) -> FilingRef:
    return FilingRef(
        id=filing.accession, form_label=filing.form, filed_at=filing.filed_at,
        report_date=filing.report_date,
        raw={"primary_document": filing.primary_document, "cik": filing.cik},
    )


def _from_filing_ref(ref: FilingRef, issuer_id: str) -> Filing:
    return Filing(
        accession=ref.id, form=ref.form_label, filed_at=ref.filed_at,
        primary_document=ref.raw.get("primary_document", ""),
        cik=issuer_id or ref.raw.get("cik", ""),
        report_date=ref.report_date,
    )


class EdgarAdapter:
    source_system = "SEC_EDGAR"
    market = "us-gaap"
    default_subsequent_filing_form = "10-Q"

    def __init__(self, client: EdgarClient | None = None):
        self.raw_client = client or EdgarClient()

    def resolve_issuer(self, identifier: str) -> str:
        return self.raw_client.get_cik_for_ticker(identifier)

    def list_filings(
        self, issuer_id: str, as_of: date, *, form_or_report_type: str, lookback_start: date | None = None,
    ) -> list[FilingRef]:
        # lookback_start: EDGAR는 전체 제출 이력을 한 번에 가져와 as_of로
        # 클라이언트 필터링하므로 날짜 범위 시작점이 필요 없다 — 무시한다.
        filings = self.raw_client.get_filings(issuer_id, as_of, form_or_report_type)
        return [_to_filing_ref(f) for f in filings]

    def get_concept_value_for_tag(self, issuer_id: str, tag_or_account: str, filing: FilingRef) -> ConceptValue | None:
        raw_filing = _from_filing_ref(filing, issuer_id)
        fact = self.raw_client.get_xbrl_concept_for_filing(issuer_id, tag_or_account, raw_filing)
        if fact is None:
            return None
        return ConceptValue(
            value=fact.value, unit=fact.unit, tag_or_account=fact.tag,
            period_end=fact.period_end, source_filing_id=fact.accession,
            # EDGAR는 전년도 비교값을 공짜로 안 준다 — 암묵적 2차 호출을
            # 만들지 않는다(비용을 숨기지 않는다는 설계 원칙).
            prior_period_value=None, prior_period_end=None,
        )

    def get_concept_candidates_pool(self, issuer_id: str, filing: FilingRef) -> list[tuple[str, float, str]]:
        raw_filing = _from_filing_ref(filing, issuer_id)
        return self.raw_client.get_company_facts_for_filing(issuer_id, raw_filing)

    def get_filing_text(self, filing: FilingRef) -> str:
        raw_filing = _from_filing_ref(filing, filing.raw.get("cik", ""))
        return self.raw_client.get_filing_text(raw_filing)

    def document_url(self, filing: FilingRef) -> str:
        raw_filing = _from_filing_ref(filing, filing.raw.get("cik", ""))
        return self.raw_client.document_url(raw_filing)

    def find_latest_subsequent_filing(
        self, issuer_id: str, as_of: date, after_filed_at: date, *, lookback_start: date | None = None,
    ) -> FilingRef | None:
        # 지연 임포트(모듈 최상단이 아니라 함수 본문) — graph.py의 기존
        # 테스트 다수가 "app.orchestration.graph.find_latest_subsequent_filing"
        # 을 monkeypatch한다(실제 EDGAR 호출 없이 빠르게 끝내려는 스텁).
        # 이 함수를 graph 모듈 네임스페이스에서 그때그때 찾아 호출해야
        # 그 monkeypatch가 계속 유효하다 — 이 파일 자체가 독립적으로
        # app.orchestration.falsify를 import해 버리면 monkeypatch가 조용히
        # 무효화되고 테스트가 실제 네트워크를 친다(실측으로 확인된 문제).
        # 함수 본문 안에서만 import하므로 graph.py<->이 파일 사이의
        # 순환 임포트도 생기지 않는다(호출 시점엔 두 모듈 다 이미 로드 완료).
        from app.orchestration import graph as _graph_module

        filing = _graph_module.find_latest_subsequent_filing(
            self.raw_client, issuer_id, as_of, after_filed_at, form=self.default_subsequent_filing_form,
        )
        return _to_filing_ref(filing) if filing is not None else None

    def try_structured_table_parse(self, window_text: str) -> tuple[float, float] | None:
        return None
