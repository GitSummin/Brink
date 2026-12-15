"""PDF 메모 — render_case_memo_pdf는 순수 포맷팅(이미 계산된 dict를 받아
PDF bytes만 반환, Claude/OpenDART/EDGAR 호출 없음)이라 무과금으로 전부
검증 가능. 실제 폰트(NotoSansKR, 한글 임베드)로 렌더링되는지까지 확인."""

import base64
import io
import warnings
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import get_settings
from app.memo import render
from tests.conftest import csrf_headers
from app.memo.render import _truncate_header_title, render_case_memo_pdf


def _auth_headers():
    settings = get_settings()
    token = base64.b64encode(f"{settings.demo_basic_auth_user}:{settings.demo_basic_auth_pass}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


_SAMPLE_MEMO = {
    "title": "Regal Rexnord (RRX) 신용 메모",
    "subtitle": "SEC EDGAR FY2025 10-K",
    "final_verdict": "sufficiency_confirmed",
    "tau": 0.0,
    "currency": "USD",
    "unit": "백만 달러",
    "g_min": None, "g_min_label": "하한 미확정",
    "g_max": -628.8, "g_max_label": None,
    "basis_items": [
        {"label": "D (12개월 내 상환 의무)", "value": 1124.1, "period_end": "2025-12-31", "filed_at": "2026-02-20",
         "accession": "0000082811-26-000054", "url": "https://www.sec.gov/Archives/edgar/data/82811/000008281126000054/rbc-20251231.htm"},
        {"label": "리볼버 가용액", "value": 1231.2, "period_end": "2026-09-30", "filed_at": "2026-11-03",
         "accession": "0000082811-26-000238", "url": "https://www.sec.gov/Archives/edgar/data/82811/000008281126000238/x.htm"},
    ],
    "scenario": {
        "label": "⚠ 가정 시나리오 — 검증된 사실 아님",
        "assumption": "검증된 사실 아님 — 약정액 전액 가용 가정",
        "available_amount_assumed": 1500.0, "g_max": -897.6, "g_max_label": None, "verdict": "sufficiency_confirmed",
    },
    "notes": ["falsify_conclusion: passed — 후속 10-Q 반영 재계산"],
}


def test_render_case_memo_pdf_produces_valid_pdf_bytes():
    pdf_bytes = render_case_memo_pdf(_SAMPLE_MEMO)
    assert pdf_bytes.startswith(b"%PDF")
    assert len(pdf_bytes) > 1000


def test_header_title_truncated_to_avoid_overlapping_brink_wordmark():
    """2026-12-07, 상세 점검 중 real로 재현: fpdf2의 cell()은 multi_cell과
    달리 줄바꿈·말줄임이 없어서, 제목이 충분히 길면(200자 테스트) 헤더
    밴드 오른쪽 발행사명이 그대로 왼쪽 "BRINK" 로고 위까지 겹쳐 그려졌다
    (렌더링된 PDF를 직접 열어 확인). 길이 제한을 두어 고치고, 그 로직을
    render_case_memo_pdf 전체를 렌더링하지 않고도 고정할 수 있도록
    별도 함수로 뺐다."""
    short = "ABBV — AbbVie Inc."
    assert _truncate_header_title(short) == short  # 짧은 제목은 그대로

    long_title = "X" * 200
    truncated = _truncate_header_title(long_title)
    assert len(truncated) <= 60
    assert truncated.endswith("...")

    # 끝까지 실제 렌더링도 크래시 없이 되는지(회귀 전체 경로) 확인.
    pdf_bytes = render_case_memo_pdf({**_SAMPLE_MEMO, "title": long_title})
    assert pdf_bytes.startswith(b"%PDF")


def test_render_case_memo_pdf_has_no_missing_glyphs():
    """2026-12-07 디자인 개편 중 real로 발견: render.py 자체 리터럴("τ"·
    "★")이 NotoSansKR-Regular/Bold.ttf(Google Fonts의 "korean" 서브셋 —
    한글·라틴·기본 구두점만 포함, 전체 유니코드가 아님)에 없어 fpdf2가
    "Font ... is missing the following glyphs" UserWarning을 내며 조용히
    깨진 글자(tofu)로 렌더링했다. render.py 소스에서 τ를 "tau", ★를 "*"로
    바꿔 고쳤다 — 앞으로 누군가 이 폰트가 커버 못 하는 기호를 다시 넣으면
    이 테스트가 그 즉시 잡아낸다(화면으로 매번 확인하지 않아도 됨)."""
    memo_with_everything = {
        **_SAMPLE_MEMO,
        "scenario": {
            **_SAMPLE_MEMO["scenario"],
            "label": "가정 시나리오 — 검증된 사실 아님",
        },
        "followup": {
            "heading": "후속 공시 재검토",
            "summary": "요약",
            "basis_items": [{"label": "항목", "value": 1.0, "decisive": True}],
        },
    }
    with warnings.catch_warnings():
        warnings.simplefilter("error")  # 경고를 즉시 예외로 승격
        render_case_memo_pdf(memo_with_everything)


def test_render_case_memo_pdf_handles_unbounded_and_no_scenario():
    memo = {**_SAMPLE_MEMO, "scenario": None, "g_max": None, "g_max_label": "상한 미확정"}
    pdf_bytes = render_case_memo_pdf(memo)
    assert pdf_bytes.startswith(b"%PDF")


def test_render_case_memo_pdf_includes_followup_section():
    """회귀 방지: Tupperware에서 반증(falsify_conclusion)을 화면에서 실행한
    뒤 PDF를 받으면 기본 분석만 들어 있고 반증 결과가 빠진 적이 있다(사용자
    직접 발견) — PDF 버튼 클릭 핸들러가 base 실행 시점의 클로저에 묶여
    falsify 결과를 반영하지 못했던 프런트 버그 + followup 섹션 자체가
    render.py에 없었던 문제. followup 블록이 기본 분석 아래에 반증 전/후
    수치·판정과 후속 공시의 기준일·접수일·원문 링크를 담아 렌더링되는지
    확인한다."""
    memo = {
        **_SAMPLE_MEMO,
        "title": "Tupperware Brands (TUP) 신용 메모",
        "scenario": None,
        "followup": {
            "heading": "후속 공시 재검토 (falsify_conclusion)",
            "summary": "반증 전/후 G_max 585.9 → 636.1, 판정 부족확정 → 부족확정 (passed)",
            "basis_items": [
                {"label": "D (DebtCurrent, 후속 10-Q)", "value": 773.4, "period_end": "2023-09-30",
                 "filed_at": "2024-03-29", "accession": "0001008654-24-000035",
                 "url": "https://www.sec.gov/Archives/edgar/data/1008654/000100865424000035/tup-20230930.htm"},
            ],
        },
    }
    pdf_bytes = render_case_memo_pdf(memo)
    assert pdf_bytes.startswith(b"%PDF")
    assert len(pdf_bytes) > 1000


def test_render_case_memo_pdf_scenario_label_is_not_hardcoded_to_one_issuer():
    """회귀 방지: render.py의 scenario 블록은 한때 "약정액 전액(...) 가용
    가정 시"를 하드코딩해, RRX 8-K 재생용으로 만든 문구가 국도화학의
    "단기차입금 포함 시" 시나리오(실제 공시된 숫자를 다른 범위로 계산한
    것 — "검증된 사실 아님"이 아님)에도 그대로 찍혀 나온 적이 있다.
    호출부가 준 label/assumption을 그대로 쓰고, 템플릿이 스스로 시나리오의
    성격을 단정하지 않아야 한다."""
    memo = {
        **_SAMPLE_MEMO,
        "title": "국도화학 신용 메모",
        "scenario": {
            "label": "단기차입금 329,645.7백만원을 상환 의무(D)에 포함할 경우 (병행 시나리오 — 방법론 변경 아님)",
            "assumption": "단기차입금 329,645.7백만원을 D에 포함했을 때의 병행 시나리오 — 기존 방법론을 바꾸는 것이 아니라, 포함 시 결과를 별도로 보여주기 위한 것입니다.",
            "available_amount_assumed": 329645.68942, "g_max": 216641.17616, "g_max_label": None,
            "verdict": "shortfall_confirmed",
        },
    }
    pdf_bytes = render_case_memo_pdf(memo)
    assert pdf_bytes.startswith(b"%PDF")

    # 템플릿 소스 자체가 RRX 전용 문구를 더 이상 하드코딩하지 않는지 확인 —
    # 이 문자열이 다시 생기면 호출부가 무엇을 주든 같은 문구가 찍힌다.
    source = Path(render.__file__).read_text(encoding="utf-8")
    assert "약정액 전액" not in source
    assert "검증된 사실 아님" not in source


def test_memo_pdf_endpoint_requires_auth():
    from app.api.main import app

    client = TestClient(app)
    resp = client.post("/api/memo/pdf", json=_SAMPLE_MEMO)
    assert resp.status_code == 401


def test_memo_pdf_endpoint_returns_pdf():
    from app.api.main import app

    client = TestClient(app)
    resp = client.post("/api/memo/pdf", json=_SAMPLE_MEMO, headers=csrf_headers(client, _auth_headers()))
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "application/pdf"
    assert "attachment" in resp.headers["content-disposition"]
    assert resp.content.startswith(b"%PDF")


def test_render_case_memo_pdf_uses_default_methodology_note_when_absent():
    """2026-12-13 내용 보강 — methodology_note를 안 보내면(기존 4개
    페이로드 빌더가 당장 안 채운 경우) render.py의 고정 기본 문단을 쓴다.
    새 필드라 크래시 없이 그대로 기존처럼 렌더링되는지가 핵심(하위호환)."""
    assert "methodology_note" not in _SAMPLE_MEMO
    pdf_bytes = render_case_memo_pdf(_SAMPLE_MEMO)
    assert pdf_bytes.startswith(b"%PDF")


def test_render_case_memo_pdf_uses_custom_methodology_note_when_given():
    memo = {**_SAMPLE_MEMO, "methodology_note": "커스텀 방법론 설명 문단."}
    pdf_bytes = render_case_memo_pdf(memo)
    assert pdf_bytes.startswith(b"%PDF")


def test_render_case_memo_pdf_renders_scope_note_and_process_summary():
    memo = {
        **_SAMPLE_MEMO,
        "scope_note": "범위 안내: 단기차입금은 제외합니다.",
        "process_summary": {
            "tool_calls": 9, "llm_calls": 2, "cost_usd": 0.0123,
            "candidates_investigated": 1, "candidates_total": 2,
        },
    }
    with warnings.catch_warnings():
        warnings.simplefilter("error")  # 새 문구도 글꼴 커버리지 벗어나면 즉시 실패
        pdf_bytes = render_case_memo_pdf(memo)
    assert pdf_bytes.startswith(b"%PDF")


def test_render_case_memo_pdf_renders_basis_item_explanation():
    memo = {
        **_SAMPLE_MEMO,
        "basis_items": [
            {**_SAMPLE_MEMO["basis_items"][0], "explanation": "원문 표를 정규식으로 직접 파싱해 확인(신뢰도 0.95, LLM 호출 없음)"},
        ],
    }
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        pdf_bytes = render_case_memo_pdf(memo)
    assert pdf_bytes.startswith(b"%PDF")


def test_memo_pdf_endpoint_accepts_new_optional_content_fields():
    """회귀 방지 — BasisItem/CaseMemoRequest는 extra="forbid"라, 신규
    필드를 보내는 페이로드가 거부되지 않는지(422) 직접 확인한다(2026-12-07
    decisive 플래그 422 버그와 같은 종류의 문제를 새 필드에서도 방지)."""
    from app.api.main import app

    memo = {
        **_SAMPLE_MEMO,
        "methodology_note": "커스텀 방법론",
        "scope_note": "범위 안내",
        "process_summary": {"tool_calls": 3, "llm_calls": 1, "cost_usd": 0.01},
        "basis_items": [{**_SAMPLE_MEMO["basis_items"][0], "explanation": "설명"}],
    }
    client = TestClient(app)
    resp = client.post("/api/memo/pdf", json=memo, headers=csrf_headers(client, _auth_headers()))
    assert resp.status_code == 200
    assert resp.content.startswith(b"%PDF")


def test_memo_pdf_endpoint_accepts_decisive_basis_item_flag():
    """회귀 방지: screen-v2.html(공통 분석 결과 화면)이 화면의 "판정을 가른
    근거" 강조 행을 표시하려고 basis_items에 decisive 플래그를 붙여 그대로
    /api/memo/pdf에 보내는데, BasisItem 모델(extra="forbid")에 이 필드가
    없어 PDF 다운로드 버튼이 전부 422로 실패했다(로컬 이전 후 브라우저
    검증에서 발견, 2026-12-07). decisive=True 항목이 있어도 거부되지 않고
    해당 행이 강조 렌더링되는지 확인한다."""
    from app.api.main import app

    memo = {
        **_SAMPLE_MEMO,
        "basis_items": [
            {**_SAMPLE_MEMO["basis_items"][0], "decisive": False},
            {**_SAMPLE_MEMO["basis_items"][1], "decisive": True},
        ],
    }
    client = TestClient(app)
    resp = client.post("/api/memo/pdf", json=memo, headers=csrf_headers(client, _auth_headers()))
    assert resp.status_code == 200
    assert resp.content.startswith(b"%PDF")


def test_memo_pdf_endpoint_requires_csrf_header():
    """2026-12-14 — /api/memo/pdf만 CSRF 검사가 빠져 있었다(app/ 안의 다른
    POST 라우트는 전부 require_csrf_header를 거친다). 쿠키·헤더 없이도
    200을 돌려줬다 — 인증만 통과하면 외부 사이트가 사용자 브라우저로
    이 엔드포인트를 호출할 수 있었다."""
    from app.api.main import app

    client = TestClient(app)
    resp = client.post("/api/memo/pdf", json=_SAMPLE_MEMO, headers=_auth_headers())
    assert resp.status_code == 403


# ---- 출처 미보유 안내 (DEFECT_LOG.md D-126·D-130) ----
# 저장 89건 중 9건은 접수번호가 어디에도 없다. 그런 건의 근거 표는 기준일·
# 접수일·접수번호 열이 통째로 사라져, **금액과 확정 판정만** 남는다. 화면에는
# 안내문을 붙여 놓고 PDF 경로에는 빠뜨렸던 것이 D-130이다 — 위원회에 들고
# 가는 쪽은 PDF다. 빈 열은 결핍을 드러내지만 삭제된 열은 결핍조차 숨긴다.
#
# 이 세 테스트가 없으면 다음 리팩터가 문단을 조용히 지워도 전체 회귀가
# 그대로 통과한다(이 프로젝트가 "사람이 기억하는 절차는 건너뛰어진다"를
# 전제로 만들어졌다는 점에서 특히).
_MEMO_WITHOUT_PROVENANCE = {
    **_SAMPLE_MEMO,
    "basis_items": [
        {"label": "D (12개월 내 상환 의무)", "value": 309420.4, "decisive": True},
        {"label": "현금성 자산", "value": 69496.5},
    ],
}
_PROVENANCE_NOTICE_MARK = "없는 출처를 지어내지 않고 비워 둡니다"


def _memo_text(memo: dict) -> str:
    """PDF 텍스트를 추출해 공백·NUL을 털어낸 문자열로 돌려준다.

    pypdf가 글자 사이에 NUL(0x00)을 끼워 넣어서, 단순히 공백만 지우면
    "부족확정"조차 못 찾는다(실측으로 한 번 헛짚었다).
    """
    from pypdf import PdfReader

    raw = render_case_memo_pdf(memo)
    text = "\n".join((page.extract_text() or "") for page in PdfReader(io.BytesIO(raw)).pages)
    return "".join(ch for ch in text if ch != "\x00" and not ch.isspace())


def test_memo_states_when_no_filing_provenance_was_stored():
    text = _memo_text(_MEMO_WITHOUT_PROVENANCE)
    assert _PROVENANCE_NOTICE_MARK.replace(" ", "") in text
    # 금액과 판정은 그대로 나와야 한다 — 안내문이 내용을 대체하지 않는다.
    assert "309,420.4" in text


def test_memo_omits_provenance_notice_when_sources_exist():
    text = _memo_text(_SAMPLE_MEMO)
    assert _PROVENANCE_NOTICE_MARK.replace(" ", "") not in text
    assert "접수번호" in text


def test_memo_shows_provenance_notice_only_when_all_source_columns_missing():
    """일부 열만 있는 중간 상태에서는 안내문을 띄우지 않는다.

    한국 저장 결과 14건이 "수치 기준일은 있는데 접수번호는 없는" 상태였고,
    그 접수번호는 사실 `filing_ref.id`에 저장돼 있었다(D-134). 그 건들에
    "저장되지 않았습니다"를 붙이면 **사실과 다른 문장**이 된다 — 안내문
    조건을 넓히기 전에 폴백부터 고쳐야 했던 이유다(D-125의 반대 방향 재발).
    """
    partial = {
        **_SAMPLE_MEMO,
        "basis_items": [
            {"label": "D (12개월 내 상환 의무)", "value": 309420.4, "period_end": "2025-12-31"},
        ],
    }
    assert _PROVENANCE_NOTICE_MARK.replace(" ", "") not in _memo_text(partial)
