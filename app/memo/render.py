"""Credit memo PDF rendering (계획 §1 "크레딧 메모 PDF", Phase 4 마무리).

Pure formatting only: takes an already-computed, normalized memo dict (built
by the caller — `/screen`'s JS — from a case's own ALREADY-FETCHED result)
and renders a one-page PDF. This module never calls Claude, OpenDART, or
EDGAR itself — "다운로드를 위해 Claude를 다시 호출하지 않도록" is guaranteed
structurally: there is no code path here that could make such a call.

2026-12-07 디자인 개정: 이전 버전은 순수 텍스트 나열(글머리 하나 없이 한 줄에
라벨/값/메타데이터를 전부 욱여넣고, 강조는 빨간 글자색 하나뿐)이라 "신용
메모"라기보다 디버그 덤프에 가까웠다 — 브랜드 헤더 밴드, 판정 콜아웃 박스,
실제 표(fpdf2 Table API, 금액 우측 정렬), 왼쪽 악센트 바를 쓴 시나리오/반증
콜아웃, 푸터로 다시 짰다. 색상 토큰은 frontend/brink-theme.css와 동일하게
맞춰 웹 화면과 PDF가 같은 브랜드로 보이게 한다. 폰트는 기존 NotoSansKR.ttf가
실제로는 "Thin" 두께 하나뿐이었던 것을 확인하고(파일명과 달리 OS/2 테이블
기준 Thin), Google Fonts의 공식 Regular/Bold 두 벌로 교체해 두께로 위계를
표현할 수 있게 했다(OFL 라이선스, 기존과 같은 출처).
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from fpdf import FPDF
from fpdf.enums import Align, XPos, YPos
from fpdf.fonts import FontFace

# 2026-12-13 검토 — frontend/fonts/SUIT-Variable.woff2(웹사이트가 이미
# 쓰는 서체)로 교체를 시도했으나 보류했다: fontTools로 glyph coverage를
# 직접 확인한 결과 SUIT는 em dash(—, U+2014)가 없다 — 이 파일이 "미확인"
# 자리표시자로 실제 렌더링에 쓰는 바로 그 문자(아래 _bound_text, 접수번호
# 열 등 — 댓글이 아니라 pdf.cell()에 직접 들어가는 문자열)다.
#
# 2026-12-14 — 본문 서체를 **명조(세리프)**로 교체했다(사용자 요청:
# "고딕체가 아니라 바탕체 등으로 더 전문성 있는 디자인"). 신용 메모는
# 인쇄·정독용 문서이고 세리프가 그 용도의 관례에 맞다.
#
# 폰트 선택 근거: 윈도우 내장 바탕체(batang.ttc)는 (a) TrueType
# collection이라 fpdf2가 직접 못 읽고 (b) Railway/Docker 배포 환경에
# 존재하지 않는다 — frontend/brink-theme.css가 2026-12-09에 명조 웹
# 디자인을 접은 이유와 같다. 그래서 OFL 라이선스인 Noto Serif KR
# (notofonts/noto-cjk, SubsetOTF/KR)을 저장소에 직접 번들하고, fontTools로
# 현대 한글 음절 전체(U+AC00-D7A3) + 라틴 + 이 파일이 쓰는 구두점/기호만
# 남겨 7.7MB -> 3.5MB로 줄였다. 자주 쓰는 2,350자만 남기는 더 작은
# 서브셋은 쓰지 않았다 — 메모 본문은 발행사명·시설명이 임의 한국어라
# 드문 음절에서 glyph 누락이 나고, tests/test_memo.py가 그 경고를 예외로
# 올려 잡는다.
#
# 숫자·표는 세리프에서도 가독성이 떨어지지 않지만, 머리글 밴드의 워드마크
# 처럼 "UI 라벨" 성격인 자리만 기존 고딕(NotoSansKR)을 남겨 문서 본문과
# 구분한다 — 두 서체를 역할로 나눠 쓰는 것이고 섞어 쓰는 게 아니다.
_FONT_DIR = Path(__file__).parent / "fonts"
_FONT_REGULAR = _FONT_DIR / "NotoSerifKR-Regular.otf"
_FONT_BOLD = _FONT_DIR / "NotoSerifKR-SemiBold.otf"
_FONT_UI_REGULAR = _FONT_DIR / "NotoSansKR-Regular.ttf"
_FONT_UI_BOLD = _FONT_DIR / "NotoSansKR-Bold.ttf"

# frontend/brink-theme.css의 :root 토큰과 동일한 값(hex -> RGB 0-255).
# 2026-12-10 전체 개편 — 브랜드 레드를 더 또렷한 톤으로 올린 CSS 변경에 맞춤.
# 2026-12-13 색상 축소(사용자 지적: 색이 너무 많아 가독성·전문성이 떨어짐) —
# 정의만 있고 호출부가 0건이던 _LINK_COLOR 삭제, 비네임드 앰버 2개(시나리오
# 라벨 텍스트·강조바)를 _SCENARIO_ACCENT 하나로 통합. 부족확정=브랜드레드
# 매핑(아래 _VERDICT_STYLE)은 기존 의도적 결정 그대로 유지 — "가장 눈에
# 띄게"라는 목적상 시맨틱 재설계가 아니라 죽은/중복 색상 제거가 핵심.
# 2026-12-14 채도 하향(사용자 지적: "테이블 색상이 너무 튄다") — 색의
# **역할**은 그대로 두고 채도만 낮춘다. 인쇄물에서 배경 틴트는 "글자를
# 읽는 데 방해가 되지 않는 수준"이어야 하고, 강조는 색 면적이 아니라
# 글자 두께·굵은 구분선으로 주는 것이 문서 관례다.
#  - 표 머리글 배경(_BG_ALT): 크림톤 -> 거의 무채색 연회색(글자와의
#    명도 대비는 유지하되 색감 자체를 뺀다)
#  - 결정적 근거 행(_BRAND_TINT): 분홍빛 틴트 -> 아주 옅은 중성 틴트
#    (행 강조는 아래에서 Bold + 왼쪽 굵은 선으로 대체)
#  - 판정 콜아웃(_OK_BG/_WARN_BG): 면적이 큰 박스라 가장 눈에 띄므로
#    같은 비율로 더 눌러 둔다
_BRAND = (143, 48, 38)        # 브랜드 적 — 톤 약간 하향(제목/강조 글자 전용)
_BRAND_TINT = (246, 240, 238)  # 결정적 근거 행 배경 — 거의 흰색에 가까운 중성 틴트
_TEXT = (33, 34, 30)
_TEXT_MUTED = (96, 97, 90)
_BORDER = (205, 205, 198)
_BG_ALT = (242, 242, 240)     # 표 머리글 배경 — 무채색에 가깝게
_WHITE = (255, 255, 255)
_OK_BG, _OK_TEXT = (236, 241, 235), (52, 84, 50)
_WARN_BG, _WARN_TEXT = (241, 240, 235), (97, 95, 86)
_SCENARIO_ACCENT = (132, 100, 28)  # 시나리오/가정 기반 콜아웃 전용(텍스트+강조바 겸용)

# 타이포 스케일(2026-12-13, 11개 포인트값 → 5개 tier로 축소):
# Display(제목) 18 / Emphasis(판정값) 16 / Heading(섹션·서브헤딩 통합) 12 /
# Body(본문·표) 10 / Caption(워드마크·라벨·푸터·notes) 8 — 전부 NSK/NSK-Bold
# 두 두께만으로 위계를 표현한다(예: 워드마크·태그라인은 같은 8pt지만
# Bold/Regular로 구분).
_SIZE_DISPLAY = 17
_SIZE_EMPHASIS = 15
_SIZE_HEADING = 11
_SIZE_BODY = 9.5
_SIZE_CAPTION = 8
# 2026-12-14 — 표/박스 안쪽 전용 크기(사용자 지적: "테이블 내 박스 내 폰트
# 크기가 너무 크다"). 지금까지 표 셀이 본문과 같은 10pt였고, 라벨 셀의
# 2번째 줄(explanation)까지 같은 크기로 들어가 표가 과도하게 무거웠다.
# 본문보다 한 단 작게 둬서 "표는 참조용"이라는 위계를 만든다.
_SIZE_TABLE = 8.5
_SIZE_TABLE_NOTE = 7.5

# 2026-12-13 내용 보강(사용자 지적: 메모 내용이 너무 부실함) — 호출부가
# methodology_note를 안 보내면(기존 4개 페이로드 빌더가 아직 안 채운 경우
# 포함) 이 고정 문단을 쓴다. 새 데이터 의존 없음 — 시스템이 실제로 하는
# 일(추정으로 채우지 않음, 구간 전체 반영, 공개 근거 소진 시 미결 유지)을
# 그대로 설명한다.
_DEFAULT_METHODOLOGY_NOTE = (
    "이 판정은 공시된 수치 중 확인되지 않은 항목을 추정으로 채우지 않고, "
    "그 항목이 가질 수 있는 범위 전체를 반영해 산출한 구간입니다. [Gmin, Gmax]는 "
    "가장 유리한 경우부터 불리한 경우까지를 모두 포함하며, 이 구간이 부족 기준(tau)을 "
    "완전히 벗어날 때만 판정이 확정됩니다. 공개된 근거가 모두 소진된 뒤에도 "
    "확정되지 않으면 '미결'로 남기고, 추가로 필요한 근거를 명시합니다."
)

_VERDICT_LABELS = {
    "sufficiency_confirmed": "충족확정",
    "shortfall_confirmed": "부족확정",
    "undetermined": "미결",
    "not_run": "미실행(데이터 누락)",
    "infeasible": "계산 불가(infeasible)",
}
# 판정별 콜아웃 박스 배경·글자색 — 부족확정(위험 확정)은 중립 경고색이 아니라
# 브랜드의 경보색(브랜드 틴트+브랜드 적) 그대로 써서 가장 눈에 띄게 한다.
_VERDICT_STYLE = {
    "sufficiency_confirmed": (_OK_BG, _OK_TEXT),
    "shortfall_confirmed": (_BRAND_TINT, _BRAND),
    "undetermined": (_WARN_BG, _WARN_TEXT),
    "not_run": (_WARN_BG, _WARN_TEXT),
    "infeasible": (_WARN_BG, _WARN_TEXT),
}


def _verdict_text(verdict: str | None) -> str:
    if not verdict:
        return "—"
    return _VERDICT_LABELS.get(verdict, verdict)


def _bound_text(value: float | None, label: str | None) -> str:
    """Same convention as app/api/serialization.py's `_bound_fields` — a
    `label` (e.g. "하한 미확정") takes priority over a raw ±inf value;
    otherwise format the finite number to 1 decimal."""
    if label:
        return label
    if value is None:
        return "—"
    return f"{value:,.1f}"


_HEADER_TITLE_MAX_LEN = 60


def _truncate_header_title(text: str) -> str:
    """헤더 밴드 오른쪽의 발행사명 — fpdf2의 cell()은 multi_cell과 달리
    줄바꿈·말줄임이 없어, 제목이 충분히 길면 그대로 왼쪽 "BRINK" 로고
    위까지 겹쳐 그려지는 실제 버그를 스트레스 테스트로 확인했다(200자
    제목 투입 시 재현, 2026-12-07). 고정 길이로 안전하게 자른다."""
    if len(text) <= _HEADER_TITLE_MAX_LEN:
        return text
    return text[: _HEADER_TITLE_MAX_LEN - 3] + "..."


class _MemoPDF(FPDF):
    """헤더 밴드·푸터를 매 페이지 자동으로 그린다(FPDF의 표준 훅) — 메모가
    드물게 2페이지로 넘어가도(근거 항목이 아주 많은 경우) 브랜드 일관성이
    유지된다."""

    issuer_title = ""

    def header(self) -> None:
        # 밴드 안은 "UI 라벨" 성격이라 고딕(NSKUI)을 쓴다 — 문서 본문은
        # 명조(NSK)로 두고 역할로 서체를 나눈다(모듈 상단 주석 참고).
        self.set_fill_color(*_BRAND)
        self.rect(0, 0, self.w, 16, style="F")
        self.set_xy(15, 4.5)
        self.set_font("NSKUI-Bold", size=_SIZE_CAPTION)
        self.set_text_color(*_WHITE)
        self.cell(0, 7, "BRINK", new_x=XPos.LEFT, new_y=YPos.TOP)
        self.set_font("NSKUI", size=_SIZE_CAPTION)
        self.set_xy(15, 10.2)
        self.cell(0, 5, "공시 근거 기반 차환 위험 검토", new_x=XPos.LEFT, new_y=YPos.TOP)
        if self.issuer_title:
            label = _truncate_header_title(self.issuer_title)
            self.set_font("NSKUI", size=_SIZE_CAPTION)
            self.set_xy(45, 6)
            self.cell(self.w - 45 - 15, 5, label, align=Align.R, new_x=XPos.LEFT, new_y=YPos.TOP)
        self.set_text_color(*_TEXT)
        self.set_y(22)

    def footer(self) -> None:
        self.set_y(-16)
        self.set_draw_color(*_BORDER)
        self.set_line_width(0.2)
        self.line(15, self.get_y(), self.w - 15, self.get_y())
        self.set_y(-12)
        self.set_font("NSKUI", size=_SIZE_CAPTION)
        self.set_text_color(*_TEXT_MUTED)
        generated = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        self.cell(0, 5, f"Brink — 공시 근거 기반 차환 위험 검토 AI Agent · 생성 {generated}", new_x=XPos.LMARGIN, new_y=YPos.TOP)
        self.set_xy(0, -12)
        self.cell(self.w - 15, 5, f"{self.page_no()}", align=Align.R)
        self.set_text_color(*_TEXT)


def _section_heading(pdf: FPDF, text: str) -> None:
    pdf.set_font("NSK-Bold", size=_SIZE_HEADING)
    pdf.set_text_color(*_TEXT)
    pdf.cell(0, 8, text, new_x=XPos.LMARGIN, new_y=YPos.NEXT)


def _accent_box(pdf: FPDF, *, accent_rgb: tuple[int, int, int], render_body) -> None:
    """왼쪽에 색 띠(두꺼운 선)를 두른 콜아웃 — fpdf2 multi_cell의 부분 테두리
    ("L"=left only)와 호출 시점의 set_draw_color/set_line_width를 그대로
    반영하는 성질을 이용한다. 시나리오·반증 섹션에 공통으로 쓴다."""
    pdf.set_draw_color(*accent_rgb)
    pdf.set_line_width(1.1)
    x0 = pdf.get_x()
    pdf.set_x(x0 + 3)
    render_body()
    pdf.set_x(x0)
    pdf.set_line_width(0.2)


def _render_methodology_and_process(pdf: FPDF, memo: dict) -> None:
    """방법론 설명(없으면 고정 기본 문단) + 조사 과정 요약(있을 때만) —
    둘 다 2026-12-13 내용 보강분. 조사 과정 요약은 각 파이프라인이 이미
    들고 있는 값을 그대로 전달받은 것이라 새로 계산하지 않는다."""
    pdf.set_font("NSK", size=_SIZE_CAPTION)
    pdf.set_text_color(*_TEXT_MUTED)
    pdf.multi_cell(0, 4.6, memo.get("methodology_note") or _DEFAULT_METHODOLOGY_NOTE, new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    summary = memo.get("process_summary")
    if summary:
        parts = []
        if summary.get("tool_calls") is not None:
            parts.append(f"도구 호출 {summary['tool_calls']}회")
        if summary.get("llm_calls") is not None:
            parts.append(f"LLM 호출 {summary['llm_calls']}회")
        if summary.get("cost_usd") is not None:
            parts.append(f"비용 ${summary['cost_usd']:,.4f}")
        if summary.get("candidates_investigated") is not None and summary.get("candidates_total") is not None:
            parts.append(f"조사 대상 {summary['candidates_investigated']}/{summary['candidates_total']}건")
        if parts:
            pdf.multi_cell(0, 4.6, "조사 과정: " + " · ".join(parts), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.set_text_color(*_TEXT)
    pdf.ln(3)


_FALSIFY_LABELS = {
    "passed": "판정 유지 — 후속 공시로 재확인했으나 결론을 뒤집을 근거 없음",
    "reversed": "판정 변경 — 후속 공시 근거를 반영해 결론이 바뀜",
    "incomplete_budget": "미완료 — 조사 예산 소진으로 반증 탐색을 끝내지 못함",
    "incomplete_evidence_error": "미완료 — 조회·검증 오류로 반증 탐색을 끝내지 못함",
    "not_run": "미실행 — 판정이 확정되지 않아 반증 단계에 도달하지 않음",
}
_ROLLFORWARD_LABELS = {
    "match": "일치 — 기초 + 발행 − 상환 = 기말이 허용 오차(기초의 5%) 안에서 성립",
    "mismatch": "불일치 — 잔차가 허용 오차를 넘음(아래 사유 참고)",
    "verification_impossible": "검증 불가 — 비교에 필요한 공시 항목이 없음",
}
_ROLLFORWARD_SOURCE_LABELS = {
    "xbrl": "XBRL 구조화 수치 대조",
    "account_fact": "DART 구조화 재무제표 대조",
    "filing_text": "공시 원문 추출(구조화 수치가 없어 보완 경로)",
    "error": "조회 오류로 미완료",
}
_TERMINAL_REASON_LABELS = {
    "verdict_stable": "판정이 안정화되어 종료(추가 조사로도 결론이 바뀌지 않는 상태)",
    "budget_exhausted": "조사 예산 소진으로 종료",
    "evidence_exhausted": "공개 근거를 모두 확인한 뒤에도 확정되지 않아 종료",
    "data_missing": "필수 공시 항목이 없어 실행하지 못함",
    "scope_rejected": "분석 범위가 승인되지 않아 실행하지 않음",
}


def _render_verification(pdf: FPDF, verification: dict | None) -> None:
    """2026-12-14 — 시스템이 자기 결론을 검증한 결과(반증 탐색 + 부채 증감
    검증 + 종료 사유). 지금까지 화면에만 있고 PDF에는 전혀 없었다 — 신용
    메모를 읽는 사람이 "이 결론을 얼마나 믿어야 하는가"를 판단하는 데 가장
    직접적인 정보라 본문 섹션으로 올린다. 상태 코드를 날것으로 적지 않고
    뜻을 풀어 쓴다(PDF는 화면처럼 툴팁을 띄울 수 없으므로)."""
    if not verification:
        return
    _section_heading(pdf, "검증 결과")
    pdf.set_font("NSK", size=_SIZE_BODY)
    pdf.set_text_color(*_TEXT)

    status = verification.get("falsification_status")
    if status:
        status_label = _FALSIFY_LABELS.get(status, status)
        pdf.multi_cell(0, 5.2, f"반증 탐색: {status_label}", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        # 상태 라벨과 같은 말을 되풀이하지 않는다 — 호출부가 보내는 note는
        # 그 단계의 trace 설명이라 라벨과 겹칠 때가 있다(실측으로 확인).
        note = (verification.get("falsification_note") or "").strip()
        if note and note not in status_label:
            pdf.set_font("NSK", size=_SIZE_TABLE)
            pdf.set_text_color(*_TEXT_MUTED)
            pdf.multi_cell(0, 4.4, note, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
            pdf.set_font("NSK", size=_SIZE_BODY)
            pdf.set_text_color(*_TEXT)

    rf = verification.get("roll_forward")
    if rf and rf.get("classification"):
        cls = rf["classification"]
        pdf.multi_cell(0, 5.2, f"부채 증감 검증: {_ROLLFORWARD_LABELS.get(cls, cls)}", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.set_font("NSK", size=_SIZE_TABLE)
        pdf.set_text_color(*_TEXT_MUTED)
        detail = []
        if rf.get("debt_scope"):
            detail.append(f"비교 범위: {rf['debt_scope']}")
        if rf.get("epsilon") is not None:
            pct = f" (기초 대비 {rf['pct_of_beginning'] * 100:,.2f}%)" if rf.get("pct_of_beginning") is not None else ""
            detail.append(f"잔차 {rf['epsilon']:,.1f}{pct}")
        if rf.get("source"):
            detail.append(f"대조 방식: {_ROLLFORWARD_SOURCE_LABELS.get(rf['source'], rf['source'])}")
        if detail:
            pdf.multi_cell(0, 4.4, " · ".join(detail), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        # 사유는 검증 불가/불일치일 때만 — 일치면 설명할 게 없다.
        reasons = [r for r in (rf.get("reasons") or []) if not r.startswith("참고:")]
        if cls != "match" and reasons:
            pdf.multi_cell(0, 4.4, "사유: " + "; ".join(reasons), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.set_font("NSK", size=_SIZE_BODY)
        pdf.set_text_color(*_TEXT)

    if verification.get("terminal_reason"):
        reason = verification["terminal_reason"]
        pdf.set_font("NSK", size=_SIZE_TABLE)
        pdf.set_text_color(*_TEXT_MUTED)
        pdf.multi_cell(0, 4.4, f"종료 사유: {_TERMINAL_REASON_LABELS.get(reason, reason)}", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.set_font("NSK", size=_SIZE_BODY)
        pdf.set_text_color(*_TEXT)
    pdf.ln(2)


def _render_investigation_scope(pdf: FPDF, scope: dict | None) -> None:
    """2026-12-14 — 조사 범위. 사용자 요청: "선택적 조사로 생략한 항목들도
    전체적으로 확인되도록". 미확인으로 남은 항목을 숨기지 않고 이름으로
    적어, 읽는 사람이 "무엇이 아직 안 봤는지"를 알 수 있게 한다."""
    if not scope:
        return
    investigated = scope.get("investigated") or []
    remaining = scope.get("remaining") or []
    excluded = scope.get("excluded") or []
    if not (investigated or remaining or excluded or scope.get("note")):
        return

    _section_heading(pdf, "조사 범위")
    pdf.set_font("NSK", size=_SIZE_TABLE)
    pdf.set_text_color(*_TEXT)
    if investigated:
        pdf.multi_cell(0, 4.6, f"조사 완료({len(investigated)}건): " + ", ".join(investigated), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    if remaining:
        pdf.set_text_color(*_SCENARIO_ACCENT)
        pdf.multi_cell(
            0, 4.6,
            f"미확인으로 남음({len(remaining)}건): " + ", ".join(remaining)
            + " — 이 항목들은 값을 추정하지 않고 범위 계산에 '상한 없음'으로 반영했습니다.",
            new_x=XPos.LMARGIN, new_y=YPos.NEXT,
        )
        pdf.set_text_color(*_TEXT)
    if excluded:
        pdf.set_text_color(*_TEXT_MUTED)
        pdf.multi_cell(0, 4.6, f"후보에서 제외({len(excluded)}건): " + ", ".join(excluded), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.set_text_color(*_TEXT)
    if scope.get("note"):
        pdf.set_text_color(*_TEXT_MUTED)
        pdf.multi_cell(0, 4.4, scope["note"], new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.set_text_color(*_TEXT)
    pdf.ln(2)


def _render_basis_table(pdf: FPDF, items: list[dict], *, heading: str) -> None:
    if not items:
        return
    _section_heading(pdf, heading)
    has_period = any(i.get("period_end") for i in items)
    has_filed = any(i.get("filed_at") for i in items)
    has_accession = any(i.get("accession") for i in items)

    headers = ["근거 항목", "금액"]
    widths = [56, 26]
    # 날짜("2025-12-31", 10자)가 9pt 폭에서 한 줄에 들어가려면 28mm는
    # 필요하다 — 전에는 24mm라 "2025-12-3\n1"처럼 글자 중간에서 줄바꿈되는
    # 문제가 real 렌더링에서 실제로 보였다(스크린샷으로 직접 확인 후 수정).
    if has_period:
        headers.append("수치 기준일")
        widths.append(28)
    if has_filed:
        headers.append("공시 접수일")
        widths.append(28)
    if has_accession:
        headers.append("접수번호")
        widths.append(0)  # 남은 폭 전부

    total_fixed = sum(w for w in widths if w)
    widths = [w if w else (pdf.epw - total_fixed) for w in widths]

    # 2026-12-14 — 표 전용 크기(_SIZE_TABLE)로 내린다. 결정적 근거 행은
    # 색 면적(분홍 틴트)이 아니라 **Bold + 거의 무채색 틴트**로 강조한다 —
    # 색으로 튀게 하는 대신 두께로 구분하는 문서 관례.
    header_style = FontFace(family="NSK-Bold", fill_color=_BG_ALT, color=_TEXT, size_pt=_SIZE_TABLE)
    decisive_style = FontFace(family="NSK-Bold", fill_color=_BRAND_TINT, color=_TEXT, size_pt=_SIZE_TABLE)
    normal_style = FontFace(family="NSK", color=_TEXT, size_pt=_SIZE_TABLE)

    with pdf.table(
        col_widths=widths, text_align="LEFT", borders_layout="HORIZONTAL_LINES",
        line_height=6, first_row_as_headings=True, headings_style=header_style,
        padding=(1.6, 2, 1.6, 2), width=pdf.epw,
    ) as table:
        row = table.row()
        for h in headers:
            row.cell(h)
        for item in items:
            decisive = bool(item.get("decisive"))
            style = decisive_style if decisive else normal_style
            row = table.row()
            label = ("* " if decisive else "") + str(item.get("label", ""))
            if item.get("explanation"):
                # 화면 "상세 실행 로그"의 trace 설명을 그대로 재사용(새로 작성
                # 안 함) — 같은 셀 안에 둘째 줄로 붙인다(fpdf2 Table API는
                # 셀 하나에 두 가지 폰트 스타일을 섞지 못해 톤 구분은 포기하고
                # 줄바꿈으로만 구분, 2026-12-13 내용 보강).
                label += f"\n{item['explanation']}"
            row.cell(label, style=style)
            value = item.get("value")
            value_text = f"{value:,.1f}" if value is not None else "미확인"
            row.cell(value_text, align=Align.R, style=style)
            if has_period:
                row.cell(item.get("period_end") or "—", style=style)
            if has_filed:
                row.cell(item.get("filed_at") or "—", style=style)
            if has_accession:
                acc_style = style
                row.cell(item.get("accession") or "—", style=acc_style, link=item.get("url") or None)
    if any(item.get("decisive") for item in items):
        pdf.set_font("NSK", size=_SIZE_CAPTION)
        pdf.set_text_color(*_BRAND)
        pdf.cell(0, 5, "* 판정을 가른 근거", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.set_text_color(*_TEXT)

    # 출처 열이 하나도 없으면 **그 사실을 적는다**. 전에는 has_period/
    # has_filed/has_accession이 전부 False일 때 세 열을 조용히 빼 버려서,
    # 금액과 확정 판정만 남고 "공시 연결이 없다"는 사실 자체가 지워졌다
    # (DEFECT_LOG.md D-130). 공백은 결핍을 드러내지만 삭제된 열은 결핍조차
    # 숨긴다 — 머리글이 "공시 근거 기반"인 문서에서는 특히 그렇다.
    # 화면에는 같은 취지의 안내가 이미 붙는데(renderMissingProvenanceNotice)
    # PDF 경로에만 빠져 있었다. 위원회에 들고 가는 쪽은 PDF다.
    if not (has_period or has_filed or has_accession):
        pdf.ln(1)
        pdf.set_font("NSK", size=_SIZE_CAPTION)
        pdf.set_text_color(*_TEXT_MUTED)
        pdf.multi_cell(
            0, 4.4,
            "이 결과에는 공시 접수번호와 수치 기준일이 저장돼 있지 않아 해당 열을 표시하지 "
            "못했습니다. 실제 실행으로 산출된 금액이지만 당시 저장 형식이 출처를 함께 "
            "기록하지 않았습니다 — 없는 출처를 지어내지 않고 비워 둡니다. 같은 조회 "
            "기준일로 다시 실행하면 출처까지 채워집니다.",
            new_x=XPos.LMARGIN, new_y=YPos.NEXT,
        )
        pdf.set_text_color(*_TEXT)
    pdf.ln(2)


def _render_scenario_block(pdf: FPDF, scenario: dict | None) -> None:
    """"포함 시" 병행 시나리오 한 블록 — label은 호출부가 이 시나리오의
    성격을 그때그때 직접 명시한다(가정 기반인지, 실제 공시 수치를 쓴
    병행 계산인지 등 — 발행사·항목마다 성격이 다르므로 이 함수가 하나의
    문구로 단정하지 않는다). `memo["scenario"]`와 `memo["guarantee_
    scenario"]` 둘 다 이 함수로 렌더링하되, 서로 다른 항목을 가리키는
    두 개의 독립된 호출이라 설명이 섞이지 않는다."""
    if not scenario:
        return
    label = scenario.get("label") or "시나리오"

    def body() -> None:
        pdf.set_font("NSK-Bold", size=_SIZE_HEADING)
        pdf.set_text_color(*_SCENARIO_ACCENT)
        pdf.multi_cell(0, 6.5, label, new_x=XPos.LMARGIN, new_y=YPos.NEXT, border="L")
        pdf.set_text_color(*_TEXT)
        pdf.set_font("NSK", size=_SIZE_BODY)
        if scenario.get("assumption"):
            pdf.multi_cell(0, 5.5, scenario["assumption"], new_x=XPos.LMARGIN, new_y=YPos.NEXT, border="L")
        g_max_s = _bound_text(scenario.get("g_max"), scenario.get("g_max_label"))
        pdf.set_font("NSK-Bold", size=_SIZE_BODY)
        pdf.multi_cell(
            0, 6, f"이 시나리오 적용 시: 부족액 상한 {g_max_s}, 판정 {_verdict_text(scenario.get('verdict'))}",
            new_x=XPos.LMARGIN, new_y=YPos.NEXT, border="L",
        )

    _accent_box(pdf, accent_rgb=_SCENARIO_ACCENT, render_body=body)
    pdf.ln(3)


def render_case_memo_pdf(memo: dict) -> bytes:
    pdf = _MemoPDF(format="A4")
    pdf.issuer_title = memo.get("title", "")
    pdf.add_font("NSK", "", str(_FONT_REGULAR))
    pdf.add_font("NSK-Bold", "", str(_FONT_BOLD))
    pdf.add_font("NSKUI", "", str(_FONT_UI_REGULAR))
    pdf.add_font("NSKUI-Bold", "", str(_FONT_UI_BOLD))
    pdf.set_auto_page_break(auto=True, margin=20)
    pdf.set_margins(15, 22, 15)
    pdf.add_page()  # header()가 여기서 호출되므로 add_font가 반드시 먼저 와야 함
    pdf.set_font("NSK", size=_SIZE_BODY)
    pdf.set_text_color(*_TEXT)

    pdf.set_font("NSK-Bold", size=_SIZE_DISPLAY)
    pdf.multi_cell(0, 10, memo.get("title", "Brink 신용 메모"), new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    if memo.get("subtitle"):
        pdf.set_font("NSK", size=_SIZE_BODY)
        pdf.set_text_color(*_TEXT_MUTED)
        pdf.multi_cell(0, 6, memo["subtitle"], new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.set_text_color(*_TEXT)

    if memo.get("as_of"):
        pdf.set_font("NSK", size=_SIZE_CAPTION)
        pdf.set_text_color(*_TEXT_MUTED)
        pdf.multi_cell(0, 5, f"공시 조회 기준일 {memo['as_of']}", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.set_text_color(*_TEXT)
    pdf.ln(2)
    pdf.set_draw_color(*_BORDER)
    pdf.set_line_width(0.3)
    pdf.line(15, pdf.get_y(), pdf.w - 15, pdf.get_y())
    pdf.ln(5)

    # 판정 콜아웃 박스 — 먼저 텍스트 높이를 가늠할 수 없으니(폭 가변) 고정
    # 높이 박스로 충분히 여유 있게 잡는다(최대 2줄 문구를 가정).
    verdict = memo.get("final_verdict")
    fill_rgb, text_rgb = _VERDICT_STYLE.get(verdict, (_WARN_BG, _WARN_TEXT))
    box_y = pdf.get_y()
    box_h = 24
    pdf.set_fill_color(*fill_rgb)
    pdf.rect(15, box_y, pdf.epw, box_h, style="F")
    pdf.set_xy(20, box_y + 3.5)
    pdf.set_font("NSK", size=_SIZE_CAPTION)
    pdf.set_text_color(*text_rgb)
    pdf.cell(0, 5, "최종 판정", new_x=XPos.LMARGIN, new_y=YPos.TOP)
    pdf.set_xy(20, box_y + 8.5)
    pdf.set_font("NSK-Bold", size=_SIZE_EMPHASIS)
    pdf.cell(0, 8, _verdict_text(verdict), new_x=XPos.LMARGIN, new_y=YPos.TOP)

    g_min_text = _bound_text(memo.get("g_min"), memo.get("g_min_label"))
    g_max_text = _bound_text(memo.get("g_max"), memo.get("g_max_label"))
    unit_text = f"{memo.get('currency', '')} {memo.get('unit', '')}".strip()
    pdf.set_xy(20, box_y + 17)
    pdf.set_font("NSK", size=_SIZE_BODY)
    pdf.cell(
        0, 5,
        f"부족액 범위 [{g_min_text}, {g_max_text}] {unit_text}   ·   판정 기준(tau) {memo.get('tau', 0)}",
        new_x=XPos.LMARGIN, new_y=YPos.TOP,
    )
    pdf.set_text_color(*_TEXT)
    pdf.set_y(box_y + box_h + 7)

    _render_methodology_and_process(pdf, memo)

    if memo.get("scope_note"):
        def _scope_body() -> None:
            pdf.set_font("NSK", size=_SIZE_BODY)
            pdf.set_text_color(*_TEXT)
            pdf.multi_cell(0, 5.5, memo["scope_note"], new_x=XPos.LMARGIN, new_y=YPos.NEXT, border="L")

        _accent_box(pdf, accent_rgb=_BORDER, render_body=_scope_body)
        pdf.ln(3)

    _render_basis_table(pdf, memo.get("basis_items") or [], heading="항목별 근거")

    # 2026-12-14 내용 보강 — 근거 표 바로 뒤에 "그 근거로 무엇을 검증했고,
    # 무엇을 아직 안 봤는지"를 붙인다. 둘 다 시스템이 이미 들고 있던 값이고
    # 추정이 아니다.
    _render_verification(pdf, memo.get("verification"))
    _render_investigation_scope(pdf, memo.get("investigation_scope"))

    # 가정 없이 공시 근거만 적용한 결과 — scenario(가정 기반)보다 먼저
    # 렌더링해 "먼저 근거만 본 결과, 그다음 가정 적용 시"라는 순서를
    # 화면과 같게 유지하고, 두 결과를 섞지 않는다.
    evidence_only = memo.get("evidence_only")
    if evidence_only:
        _section_heading(pdf, evidence_only.get("label") or "공시 근거만 적용한 결과")
        pdf.set_font("NSK", size=_SIZE_BODY)
        g_min_e = _bound_text(evidence_only.get("g_min"), evidence_only.get("g_min_label"))
        g_max_e = _bound_text(evidence_only.get("g_max"), evidence_only.get("g_max_label"))
        pdf.multi_cell(
            0, 6, f"G: [{g_min_e}, {g_max_e}], 판정 {_verdict_text(evidence_only.get('verdict'))}",
            new_x=XPos.LMARGIN, new_y=YPos.NEXT,
        )
        pdf.ln(3)

    _render_scenario_block(pdf, memo.get("scenario"))
    # guarantee_scenario는 scenario(단기차입금 등)와 완전히 다른 항목이라
    # 별도 필드로 받는다 — 같은 memo 안에서도 두 설명을 섞지 않기 위해
    # 독립된 블록으로 렌더링한다(사용자 요청: 단기차입금과 지급보증은
    # 서로 다른 항목이므로 설명을 섞지 말 것).
    _render_scenario_block(pdf, memo.get("guarantee_scenario"))

    # falsify_conclusion(반증 탐색) 결과 — scenario(가정/병행 계산)와는
    # 다른 종류: 실제로 접수된 후속 공시로 재확인한 사실이라 경고색이
    # 아니라 중립(브랜드 톤) 악센트를 쓴다.
    followup = memo.get("followup")
    if followup:
        def body() -> None:
            pdf.set_font("NSK-Bold", size=_SIZE_HEADING)
            pdf.set_text_color(*_TEXT)
            pdf.multi_cell(0, 6.5, followup.get("heading", "후속 공시 재검토"), new_x=XPos.LMARGIN, new_y=YPos.NEXT, border="L")
            if followup.get("summary"):
                pdf.set_font("NSK", size=_SIZE_BODY)
                pdf.multi_cell(0, 5.5, followup["summary"], new_x=XPos.LMARGIN, new_y=YPos.NEXT, border="L")

        _accent_box(pdf, accent_rgb=_BRAND, render_body=body)
        pdf.ln(2)
        followup_items = followup.get("basis_items") or []
        if followup_items:
            _render_basis_table(pdf, followup_items, heading="후속 공시 근거")

    notes = memo.get("notes") or []
    if notes:
        pdf.set_draw_color(*_BORDER)
        pdf.set_line_width(0.2)
        pdf.line(15, pdf.get_y(), pdf.w - 15, pdf.get_y())
        pdf.ln(3)
        pdf.set_font("NSK", size=_SIZE_CAPTION)
        pdf.set_text_color(*_TEXT_MUTED)
        for note in notes:
            pdf.multi_cell(0, 5, note, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.set_text_color(*_TEXT)

    output = pdf.output()
    return bytes(output)
