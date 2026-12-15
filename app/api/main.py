import json
import re
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from app.api.basic_auth import BasicAuthMiddleware
from app.api.routes_cases import router as cases_router
from app.api.routes_cases_kr import router as cases_kr_router
from app.api.routes_cases_tup import router as cases_tup_router
from app.api.routes_memo import router as memo_router
from app.api.templating import COMMIT, render_page
from app.auth.service import get_current_user
from app.auth.routes_account import router as account_router
from app.auth.routes_admin import router as admin_router
from app.auth.routes_auth import router as auth_router
from app.ledger.repo import get_connection
from app.observability.langfuse_client import get_langfuse_client


@asynccontextmanager
async def lifespan(app: FastAPI):
    yield
    # 안전망 — Langfuse SDK는 이미 atexit로 자체 shutdown()을 등록하지만,
    # ASGI lifespan에서도 명시적으로 한 번 더 호출해 컨테이너 종료 시 배치
    # 큐에 남은 트레이스가 누락되지 않게 한다. 프로세스 종료 1회에만
    # 호출되므로 케이스 응답 지연과는 무관하다(관측성 인프라, 2026-12-11).
    client = get_langfuse_client()
    if client is not None:
        client.shutdown()


# 2026-12-11 — /docs·/redoc·/openapi.json을 끈다. 내부 API 전체 스펙(엔드포인트
# 이름·파라미터·스키마)이 배포 주소에 그대로 공개되고 있었다. 심사위원이
# 보는 것은 운영 페이지여야 하고, API 스펙은 저장소 문서로 충분하다.
app = FastAPI(title="Brink API", lifespan=lifespan,
              docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(BasicAuthMiddleware)
app.include_router(cases_router)
app.include_router(cases_kr_router)
app.include_router(cases_tup_router)
app.include_router(memo_router)
app.include_router(auth_router)
app.include_router(account_router)
app.include_router(admin_router)

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
_LANDING_SAMPLES_DIR = _REPO_ROOT / "eval" / "results" / "landing_samples"
_SUIT_VARIABLE_PATH = _REPO_ROOT / "frontend" / "fonts" / "SUIT-Variable.woff2"
_BRINK_THEME_CSS = _REPO_ROOT / "frontend" / "brink-theme.css"
_STATIC_DIR = _REPO_ROOT / "frontend" / "static"
_TICKER_SAFE_RE = re.compile(r"^[A-Za-z0-9]{1,10}$")

app.mount("/assets/js", StaticFiles(directory=str(_STATIC_DIR)), name="static-js")


@app.get("/healthz")
def healthz() -> dict:
    get_connection()  # fails fast if the DuckDB file/schema is unreachable
    return {"status": "ok", "service": "brink"}


@app.get("/api/meta")
def meta() -> dict:
    """현재 서버가 실행 중인 커밋 — 새 분석 결과의 "버전" 표시에 사용
    (저장 결과의 run_metadata.commit과 같은 자리에 보여 비교 가능하게 함)."""
    return {"commit": COMMIT}


# --- 신규 페이지(2026-12-08) — Jinja2 공통 레이아웃(templating.py) ------
# 운영 경로는 /, /analysis, /cases, /methodology, /validation 다섯 개다.
# 과거 시안 경로(/screen, /home-preview, /screen-preview)는 2026-12-11에
# 제거했다 — 수치가 갱신되지 않은 옛 화면이 배포 주소에서 열리고 있었다.


@app.get("/")
def home_page(request: Request):
    user = get_current_user(request)
    return render_page(request, "home.html", active_nav="home", current_user=user)


@app.get("/analysis")
def analysis_page(request: Request):
    user = get_current_user(request)
    return render_page(request, "analysis.html", active_nav="analysis", current_user=user)


@app.get("/cases")
def cases_page(request: Request):
    user = get_current_user(request)
    return render_page(request, "cases.html", active_nav="cases", current_user=user)


@app.get("/questions")
def questions_page(request: Request):
    """실사 질의 모음(2026-12-11) — 미결 건의 "무엇을 확인하면 판정이
    나는가"를 발행사 횡단으로 본다. 발행사별 상세에는 이미 떠 있었지만
    전체를 한 번에 보는 자리가 없었다."""
    user = get_current_user(request)
    return render_page(request, "questions.html", active_nav="questions", current_user=user)


@app.get("/coverage")
def coverage_page(request: Request):
    """공시 반영 현황(2026-12-11) — 저장된 판정이 기준일 이후 공시를
    반영했는지. scripts/watchlist_check.py가 찍은 스냅샷만 읽는다."""
    user = get_current_user(request)
    return render_page(request, "coverage.html", active_nav="coverage", current_user=user)


@app.get("/methodology")
def methodology_page(request: Request):
    user = get_current_user(request)
    return render_page(request, "methodology.html", active_nav="methodology", current_user=user)


@app.get("/validation")
def validation_page(request: Request):
    user = get_current_user(request)
    return render_page(request, "validation.html", active_nav="validation", current_user=user)


@app.get("/privacy")
def privacy_page(request: Request):
    """개인정보 처리방침(2026-12-11) — 회원가입이 이메일·이름·비밀번호를
    받으므로 실제 배포 시 필요하다. active_nav는 주지 않는다: 상단 내비에
    노출하지 않고 푸터·가입 화면에서만 연결한다."""
    user = get_current_user(request)
    return render_page(request, "privacy.html", current_user=user)


@app.get("/signup")
def signup_page(request: Request):
    if get_current_user(request):
        return RedirectResponse(request.query_params.get("next") or "/", status_code=303)
    return render_page(request, "signup.html", active_nav=None, current_user=None)


@app.get("/login")
def login_page(request: Request):
    if get_current_user(request):
        return RedirectResponse(request.query_params.get("next") or "/", status_code=303)
    return render_page(request, "login.html", active_nav=None, current_user=None)


@app.get("/account")
def account_page(request: Request):
    user = get_current_user(request)
    if user is None:
        return RedirectResponse("/login?next=/account", status_code=303)
    return render_page(request, "account.html", active_nav="account", current_user=user)


@app.get("/admin")
def admin_page(request: Request):
    user = get_current_user(request)
    if user is None:
        return RedirectResponse("/login?next=/admin", status_code=303)
    if not user["is_admin"]:
        return RedirectResponse("/", status_code=303)
    return render_page(request, "admin.html", active_nav="admin", current_user=user)


@app.get("/api/landing/sample-memo/{ticker}")
async def landing_sample_memo(ticker: str) -> dict:
    """홈페이지 전용 "미리 생성한 메모" — eval/results/landing_samples/의
    정적 파일만 읽는다(재호출 없음, Claude·EDGAR 호출 없음). 카탈로그의
    새 발행사 블라인드 파일럿(eval/results/new_issuer_pilot/)과는 별개
    디렉터리다 — 이쪽은 "이미 검증된 기존 사례를 홈페이지에서 보여주기
    위해 고정 fixture로 재현한 기록"이라는 성격이 다르다(2026-12-07)."""
    if not _TICKER_SAFE_RE.match(ticker):
        raise HTTPException(status_code=400, detail=f"티커 형식이 올바르지 않습니다: {ticker}")
    path = _LANDING_SAMPLES_DIR / f"{ticker.upper()}.json"
    if not path.exists():
        raise HTTPException(status_code=404, detail=f"{ticker}의 홈페이지 샘플 메모가 없습니다.")
    raw = json.loads(path.read_text(encoding="utf-8"))
    return {"state": raw["state"], "run_metadata": raw.get("run_metadata") or {}}


@app.get("/assets/fonts/SUIT-Variable.woff2")
def suit_variable_font() -> FileResponse:
    """2026-12-09 — 바탕체(명조) 시안 대신 전체 사이트 공통 고딕으로 채택한
    가변 폰트(100~900 전 weight, 624KB 1개 파일). SIL OFL 라이선스
    (frontend/fonts/SUIT-LICENSE.txt), 로컬 번들이라 외부 CDN 요청이
    없다 — Windows 내장 폰트에 의존했던 이전 바탕체 시안의 한계(Mac/
    Linux에서 다르게 보임)를 해소한다."""
    return FileResponse(_SUIT_VARIABLE_PATH, media_type="font/woff2")


@app.get("/assets/css/brink-theme.css")
def brink_theme_css() -> FileResponse:
    """홈페이지·분석 결과 화면이 공유하는 디자인 토큰(색상·폰트) 1곳 —
    폰트를 바꿀 때 이 파일 하나만 고치면 전체 페이지에 반영된다(2026-12-07,
    사용자 지침 "공통 폰트 설정에서 한 번에 교체")."""
    return FileResponse(_BRINK_THEME_CSS, media_type="text/css")


