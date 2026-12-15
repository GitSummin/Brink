"""IngestionAdapter — 시장별(EDGAR/OpenDART, 향후 ESEF) 공시 조회를 하나의
인터페이스로 분리한다(고도화 4단계, 2026-12-11).

graph.py의 6개 노드(ingest/discover_facilities/verify_roll_forward/
sweep_debt_like/investigate/falsify_conclusion)가 지금 실제로 호출하는
EdgarClient 메서드 목록에 맞춰 설계했다 — 이상화된 인터페이스가 아니라
"지금 쓰이는 것"의 추상화다. 각 시장 간 실제 비대칭(아래)은 통일하지
않고 그대로 드러낸다 — 숨기면 어느 한쪽이 못 주는 걸 공짜로 주는 척하게
되거나, 다른 쪽이 이미 가진 걸 또 찾게 만든다.

- `lookback_start`: OpenDART의 `get_disclosures`는 날짜 범위 조회라 시작일
  (`bgn_de`)이 필수지만 EDGAR의 `get_filings`는 전체 제출 이력을 한 번에
  가져와 클라이언트에서 필터링하므로 이 개념이 없다. EdgarAdapter는
  이 값을 무시하고, OpenDartAdapter는 `None`일 때 자체 기본 규칙을 쓴다.
- `get_filing_text`의 의미 차이: EDGAR는 그 필링의 "주 문서" 하나의
  텍스트, OpenDART는 그 공시의 ZIP에 든 모든 문서를 이어붙인 텍스트
  (DART엔 "주 문서" 개념 자체가 없음). 통일하지 않고 Protocol 설명에만
  명시 — BM25 검색은 이미 양쪽 다 허용하는 걸 기존 한국 테스트가 증명함.
- `prior_period_value`(ConceptValue): OpenDART의 `frmtrm_amount`는 전년도
  비교값을 같은 호출에서 공짜로 준다. EdgarAdapter는 이 필드를 항상
  `None`으로 둔다 — 암묵적으로 2차 조회를 만들어 비용을 숨기지 않는다.
- `fs_div`/`sj_div`(OpenDART 전용 차원)는 이 Protocol에 넣지 않았다 —
  저장소 전체에서 `fs_div="OFS"`를 실제로 쓰는 호출이 0건이라(grep
  확인), 안 쓰는 차원까지 일반화하는 건 투기적 설계다. OpenDartAdapter
  생성자의 고정 기본값(`"CFS"`)으로만 존재한다.
- `try_structured_table_parse`: 한국의 regex 표-파싱 빠른경로(신뢰도
  0.95, LLM 호출 0회, 기존에 이미 검증됨)를 "시장별 if 분기"가 아니라
  "어댑터의 능력"으로 노출한다. EdgarAdapter는 항상 `None`을 돌려줘
  기존 LLM 경로로 그대로 빠진다.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Protocol, runtime_checkable


@dataclass(frozen=True)
class FilingRef:
    """EDGAR의 accession 또는 DART의 rcept_no를 가리키는 시장 무관 참조."""

    id: str  # EDGAR: accession 번호 | DART: rcept_no
    form_label: str  # EDGAR: "10-K" | DART: "사업보고서 (2023.12)" 같은 report_nm
    filed_at: date
    report_date: date | None = None
    raw: dict = field(default_factory=dict)  # 시장별 부가정보(EDGAR: primary_document; DART: bsns_year/reprt_code/fs_div)


@dataclass(frozen=True)
class ConceptValue:
    """하나의 개념(D·현금 등)에 대해 한 필링에서 조회한 수치 — XbrlFact와
    AccountFact를 아우르는 시장 무관 모양."""

    value: float
    unit: str
    tag_or_account: str
    period_end: date
    source_filing_id: str
    prior_period_value: float | None = None
    prior_period_end: date | None = None


@runtime_checkable
class IngestionAdapter(Protocol):
    source_system: str  # 'SEC_EDGAR' | 'OPENDART' — evidence_spans.source_system과 동일 어휘
    market: str  # 'us-gaap' | 'kr-dart' — resolve_concept_tags()와 동일 어휘
    raw_client: object  # 탈출구 — roll_forward_verification 기존 함수·Tupperware를 안 건드리기 위함
    default_subsequent_filing_form: str  # EDGAR: "10-Q" | DART: "A"

    def resolve_issuer(self, identifier: str) -> str: ...

    def list_filings(
        self, issuer_id: str, as_of: date, *, form_or_report_type: str, lookback_start: date | None = None,
    ) -> list[FilingRef]: ...

    def get_concept_value_for_tag(
        self, issuer_id: str, tag_or_account: str, filing: FilingRef,
    ) -> ConceptValue | None: ...

    def get_concept_candidates_pool(self, issuer_id: str, filing: FilingRef) -> list[tuple[str, float, str]]: ...

    def get_filing_text(self, filing: FilingRef) -> str: ...

    def document_url(self, filing: FilingRef) -> str: ...

    def find_latest_subsequent_filing(
        self, issuer_id: str, as_of: date, after_filed_at: date, *, lookback_start: date | None = None,
    ) -> FilingRef | None: ...

    def try_structured_table_parse(self, window_text: str) -> tuple[float, float] | None:
        """(committed_amount, available_amount) — 표 레이아웃을 regex로
        직접 파싱할 수 있으면 반환, 아니면 None(기존 LLM 추출 경로로 진행).
        EdgarAdapter는 항상 None."""
        ...
