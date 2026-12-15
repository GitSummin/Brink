"""PDF 메모 다운로드 — Phase 4 마무리. `/screen`이 이미 가져온(저장된) 결과
JSON을 그대로 넘겨받아 PDF로 포맷팅만 한다 — Claude/OpenDART/EDGAR를 다시
호출하지 않는다(그럴 코드 경로 자체가 없음, `app/memo/render.py` 참고)."""

from __future__ import annotations

import re
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict

from app.auth.service import require_csrf_header
from app.memo.render import render_case_memo_pdf

router = APIRouter(prefix="/api/memo", tags=["memo"])


class BasisItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str
    value: float | None = None
    period_end: str | None = None  # 수치 기준일
    filed_at: str | None = None  # 공시 접수일
    accession: str | None = None
    url: str | None = None
    decisive: bool = False  # 화면의 "판정을 가른 근거" 강조 행과 동일한 플래그 — PDF도 같은 행을 강조한다
    # 2026-12-13 내용 보강 — 이 근거 행의 trace 설명(화면 "상세 실행 로그"에
    # 이미 있는 문구, 예: "원문 표를 정규식으로 직접 파싱해 가용액... 확인")을
    # 그대로 재사용한다(새로 작성 안 함). 없으면 행에 설명을 덧붙이지 않는다.
    explanation: str | None = None


class ProcessSummaryMemo(BaseModel):
    """조사 과정 요약 — tool_calls_used 등 각 파이프라인이 이미 들고 있는
    값을 그대로 전달한다(새 계산 없음). 전부 optional — 메모가 '부실하다'는
    지적에 대응해 추가했지만, 수치를 지어내지 않는다는 원칙은 그대로다."""

    model_config = ConfigDict(extra="forbid")

    tool_calls: int | None = None
    llm_calls: int | None = None
    cost_usd: float | None = None
    candidates_investigated: int | None = None
    candidates_total: int | None = None


class RollForwardMemo(BaseModel):
    """부채 증감 검증 결과 — 시스템이 이미 state에 들고 있던 값인데
    메모에는 notes 문자열로만 눌려 들어가 있었다(2026-12-14 보강)."""

    model_config = ConfigDict(extra="forbid")

    classification: str | None = None  # match | mismatch | verification_impossible
    debt_scope: str | None = None
    epsilon: float | None = None
    pct_of_beginning: float | None = None
    source: str | None = None  # xbrl | account_fact | filing_text | error
    reasons: list[str] = []


class VerificationMemo(BaseModel):
    """시스템이 자기 결론을 검증한 결과 묶음 — 반증 탐색 상태 + 부채 증감
    검증. 지금까지 PDF에 전혀 안 들어갔다(화면에만 있었다). 신용 메모의
    신뢰도를 판단하는 데 가장 직접적인 정보라 별도 섹션으로 올린다."""

    model_config = ConfigDict(extra="forbid")

    falsification_status: str | None = None  # passed | reversed | incomplete_* | not_run
    falsification_note: str | None = None
    roll_forward: RollForwardMemo | None = None
    terminal_reason: str | None = None


class InvestigationScopeMemo(BaseModel):
    """조사 범위 — 어떤 항목을 실제로 조사했고 어떤 항목이 미확인으로
    남았는지. 사용자 요청(2026-12-14): "선택적 조사로 생략한 항목들도
    전체적으로 확인되도록". 생략된 항목을 숨기지 않고 이름으로 적는다."""

    model_config = ConfigDict(extra="forbid")

    investigated: list[str] = []
    remaining: list[str] = []
    excluded: list[str] = []  # 통화 불일치 등으로 후보에서 사전 제외된 항목
    note: str | None = None


class ScenarioMemo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str | None = None  # 이 시나리오가 무엇인지 설명하는 제목 — 호출부가 명시
    assumption: str | None = None
    available_amount_assumed: float | None = None
    g_max: float | None = None
    g_max_label: str | None = None
    verdict: str | None = None


class EvidenceOnlyMemo(BaseModel):
    """가정 없이 공시 근거만 적용한 결과(예: RRX 8-K 재생의 접수 후 상태) —
    `scenario`(가정 기반)와 나란히 보여주되 섞지 않기 위한 별도 필드.
    scenario보다 먼저 렌더링해 "먼저 근거만 본 결과, 그다음 가정 적용 시"
    순서를 지킨다."""

    model_config = ConfigDict(extra="forbid")

    label: str | None = None
    g_min: float | None = None
    g_min_label: str | None = None
    g_max: float | None = None
    g_max_label: str | None = None
    verdict: str | None = None


class FollowupReviewMemo(BaseModel):
    """falsify_conclusion(반증 탐색) 결과 — scenario(가정/병행 계산)와 달리
    실제로 접수된 후속 공시로 재확인한 사실. 반증 전후 수치·판정과 후속
    공시의 기준일·접수일·원문 링크를 basis_items에 담는다."""

    model_config = ConfigDict(extra="forbid")

    heading: str = "후속 공시 재검토"
    summary: str | None = None
    basis_items: list[BasisItem] = []


class CaseMemoRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str
    subtitle: str | None = None
    as_of: str | None = None  # 공시 조회 기준일 — 화면과 동일 용어로 PDF에도 표시
    final_verdict: str
    tau: float = 0.0
    currency: str | None = None
    unit: str | None = None
    g_min: float | None = None
    g_min_label: str | None = None
    g_max: float | None = None
    g_max_label: str | None = None
    basis_items: list[BasisItem] = []
    evidence_only: EvidenceOnlyMemo | None = None
    scenario: ScenarioMemo | None = None
    # scenario(예: 단기차입금 포함 시)와는 다른 항목(지급보증)이라 별도
    # 필드로 받는다 — 두 설명을 한 필드에 섞지 않기 위함(사용자 요청).
    guarantee_scenario: ScenarioMemo | None = None
    followup: FollowupReviewMemo | None = None
    notes: list[str] = []
    # 2026-12-13 내용 보강(사용자 지적: 메모가 너무 부실함) — 전부 optional이라
    # 호출부(analysis.js의 4개 페이로드 빌더)가 당장 안 채워도 기존처럼 그대로
    # 렌더링된다.
    methodology_note: str | None = None  # 비어 있으면 render.py가 고정 기본 문단을 렌더링
    # 기존 범용 notes에 뒤섞여 있던 범위 설명(예: 한국의 단기차입금 제외)을
    # 전용 콜아웃으로 분리 — notes는 그 외 잡다한 항목 전용으로 남긴다.
    scope_note: str | None = None
    process_summary: ProcessSummaryMemo | None = None
    # 2026-12-14 추가 보강 — 시스템이 이미 state에 들고 있으면서 PDF에는
    # 전혀 안 들어가던 두 묶음. 둘 다 optional이라 기존 호출부는 영향 없음.
    verification: VerificationMemo | None = None
    investigation_scope: InvestigationScopeMemo | None = None


def _ascii_fallback_slug(text: str) -> str:
    # Content-Disposition's plain `filename=` param must be latin-1 —
    # Korean titles need the ASCII fallback here; the real (Korean) name
    # still reaches the browser via the RFC 5987 `filename*=UTF-8''...` param.
    slug = re.sub(r"[^A-Za-z0-9_-]+", "_", text).strip("_")
    return slug or "brink_memo"


@router.post("/pdf")
async def memo_pdf_endpoint(request: CaseMemoRequest, http_request: Request) -> Response:
    # 2026-12-14 — 이 라우트만 CSRF 검사가 빠져 있었다(app/ 안의 다른 POST
    # 라우트는 전부 require_csrf_header를 거친다). 쿠키·헤더 없이도 200을
    # 돌려줬고, 프런트엔드는 이미 헤더를 보내고 있어 동작 변화는 없다.
    require_csrf_header(http_request)
    pdf_bytes = await run_in_threadpool(render_case_memo_pdf, request.model_dump())
    ascii_name = f"{_ascii_fallback_slug(request.title)}.pdf"
    utf8_name = quote(f"{request.title}.pdf")
    return Response(
        content=pdf_bytes, media_type="application/pdf",
        headers={"Content-Disposition": f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{utf8_name}"},
    )
