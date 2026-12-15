"""DuckDB connection + schema bootstrap. as_of enforcement for evidence
queries belongs here (not in orchestration/tools) so it can't be bypassed by
a careless query built elsewhere — see §7 of the implementation plan."""

from __future__ import annotations

import json
import os
import secrets
import threading
import uuid
from datetime import datetime
from pathlib import Path

import duckdb

from app.config import get_settings
from app.extraction.schemas import FinancialObject

_SCHEMA_PATH = Path(__file__).parent / "schema.sql"

_base_connection: duckdb.DuckDBPyConnection | None = None
_connection_lock = threading.Lock()
# FastAPI의 동기(def) 라우트는 스레드풀에서 실행되므로, 모듈 전역 커넥션
# 객체 하나를 여러 스레드가 동시에 execute()/fetchone()하면 결과가
# 서로 섞일 수 있다(2026-12-08, /admin 페이지가 두 API를 동시에 호출하며
# 실제로 재현 — 다른 스레드의 쿼리 결과 행이 섞여 들어와 컬럼 수가 맞지
# 않는 IndexError가 났다). DuckDB 권장 패턴대로 베이스 커넥션 하나 +
# 스레드별 cursor()로 분리해 안전하게 동시 접근한다.
_thread_local = threading.local()


def get_connection() -> duckdb.DuckDBPyConnection:
    global _base_connection
    if _base_connection is None:
        with _connection_lock:
            if _base_connection is None:
                settings = get_settings()
                os.makedirs(Path(settings.duckdb_path).parent, exist_ok=True)
                _base_connection = duckdb.connect(settings.duckdb_path)
                _base_connection.execute(_SCHEMA_PATH.read_text(encoding="utf-8"))
    if not hasattr(_thread_local, "conn"):
        _thread_local.conn = _base_connection.cursor()
    return _thread_local.conn


def get_daily_cost_usd(usage_date: str) -> float:
    conn = get_connection()
    row = conn.execute(
        "SELECT total_cost_usd FROM daily_budget_usage WHERE usage_date = ?",
        [usage_date],
    ).fetchone()
    return row[0] if row else 0.0


def add_daily_cost_usd(usage_date: str, cost_usd: float) -> float:
    conn = get_connection()
    conn.execute(
        """
        INSERT INTO daily_budget_usage (usage_date, total_cost_usd)
        VALUES (?, ?)
        ON CONFLICT (usage_date) DO UPDATE SET total_cost_usd = total_cost_usd + excluded.total_cost_usd
        """,
        [usage_date, cost_usd],
    )
    return get_daily_cost_usd(usage_date)


def insert_evidence_span(
    *,
    issuer_id: str,
    source_system: str,
    accession_number: str,
    form_type: str,
    filed_at,
    period_of_report=None,
    document_path: str,
    content_hash: str,
    section_path: str | None = None,
    char_offset_start: int | None = None,
    char_offset_end: int | None = None,
    text_snippet: str | None = None,
    extraction_method: str,
    xbrl_tag: str | None = None,
) -> str:
    span_id = str(uuid.uuid4())
    conn = get_connection()
    conn.execute(
        """
        INSERT INTO evidence_spans (
            span_id, issuer_id, source_system, accession_number, form_type,
            filed_at, received_at, period_of_report, document_path, content_hash,
            section_path, char_offset_start, char_offset_end, text_snippet,
            extraction_method, xbrl_tag, retrieved_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            span_id, issuer_id, source_system, accession_number, form_type,
            filed_at, datetime.utcnow(), period_of_report, document_path, content_hash,
            section_path, char_offset_start, char_offset_end, text_snippet,
            extraction_method, xbrl_tag, datetime.utcnow(),
        ],
    )
    return span_id


def insert_financial_object(obj: FinancialObject) -> str:
    conn = get_connection()
    conn.execute(
        """
        INSERT INTO financial_objects (
            object_id, object_type, issuer_id, as_of, fields, currency, period,
            value_status, confidence, span_ids, interpretation_branches,
            extracted_by, cross_check_status
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            obj.object_id, obj.object_type, obj.issuer_id, obj.as_of,
            json.dumps(obj.fields), obj.currency, obj.period,
            obj.value_status, obj.confidence, obj.span_ids,
            json.dumps([b.model_dump() for b in obj.interpretation_branches]),
            obj.extracted_by, obj.cross_check_status,
        ],
    )
    return obj.object_id


# --- 회원 계정 · 세션 · 내 분석 이력(2026-12-08 신규) --------------------
# user_id는 어디서나 str로 다룬다 — duckdb가 UUID 컬럼을 uuid.UUID로
# 돌려주므로 repo 경계에서 항상 str()로 변환해 호출부가 타입을 신경
# 쓰지 않게 한다.


def create_user(*, email: str, password_hash: str, display_name: str | None = None, is_admin: bool = False) -> str:
    user_id = str(uuid.uuid4())
    conn = get_connection()
    conn.execute(
        """
        INSERT INTO users (user_id, email, password_hash, display_name, is_admin, is_active)
        VALUES (?, ?, ?, ?, ?, true)
        """,
        [user_id, email.strip().lower(), password_hash, display_name, is_admin],
    )
    return user_id


_USER_COLUMNS = "user_id, email, password_hash, display_name, is_admin, is_active, created_at"


def _row_to_user(row) -> dict:
    return {
        "user_id": str(row[0]), "email": row[1], "password_hash": row[2],
        "display_name": row[3], "is_admin": bool(row[4]), "is_active": bool(row[5]),
        "created_at": row[6],
    }


def get_user_by_email(email: str) -> dict | None:
    conn = get_connection()
    row = conn.execute(
        f"SELECT {_USER_COLUMNS} FROM users WHERE email = ?", [email.strip().lower()],
    ).fetchone()
    return _row_to_user(row) if row else None


def get_user_by_id(user_id: str) -> dict | None:
    conn = get_connection()
    row = conn.execute(f"SELECT {_USER_COLUMNS} FROM users WHERE user_id = ?", [user_id]).fetchone()
    return _row_to_user(row) if row else None


def list_users() -> list[dict]:
    conn = get_connection()
    rows = conn.execute(f"SELECT {_USER_COLUMNS} FROM users ORDER BY created_at DESC").fetchall()
    return [_row_to_user(r) for r in rows]


def set_user_active(user_id: str, is_active: bool) -> None:
    conn = get_connection()
    conn.execute("UPDATE users SET is_active = ? WHERE user_id = ?", [is_active, user_id])


def count_users() -> int:
    conn = get_connection()
    return conn.execute("SELECT count(*) FROM users").fetchone()[0]


def create_session(user_id: str, *, ttl_days: int = 7) -> str:
    token = secrets.token_urlsafe(32)
    conn = get_connection()
    conn.execute(
        """
        INSERT INTO sessions (session_token, user_id, expires_at)
        VALUES (?, ?, now() + INTERVAL (?) DAY)
        """,
        [token, user_id, ttl_days],
    )
    return token


def get_session_user(session_token: str) -> dict | None:
    """세션이 유효하면(만료 전) 사용자 행을 돌려주고 last_seen_at을
    갱신한다. 유효하지 않으면(없음·만료) None — 호출부가 비로그인으로
    처리한다."""
    conn = get_connection()
    row = conn.execute(
        f"""
        SELECT {", ".join("u." + c for c in _USER_COLUMNS.split(", "))}
        FROM sessions s JOIN users u ON u.user_id = s.user_id
        WHERE s.session_token = ? AND s.expires_at > now()
        """,
        [session_token],
    ).fetchone()
    if not row:
        return None
    try:
        conn.execute("UPDATE sessions SET last_seen_at = now() WHERE session_token = ?", [session_token])
    except duckdb.TransactionException:
        # 같은 세션으로 거의 동시에 들어온 다른 요청(예: 한 페이지가 API
        # 2개를 병렬 호출)이 같은 행을 먼저 갱신했을 때 DuckDB의 MVCC가
        # 내는 낙관적 동시성 충돌 — last_seen_at은 참고용 타임스탬프일
        # 뿐이라 이번 갱신을 건너뛰어도 로그인 상태 자체는 정확하다.
        pass
    return _row_to_user(row)


def delete_session(session_token: str) -> None:
    conn = get_connection()
    conn.execute("DELETE FROM sessions WHERE session_token = ?", [session_token])


def save_user_analysis(
    *, user_id: str, ticker: str, as_of, tau: float, final_verdict: str | None,
    status: str, state_json: dict,
) -> str:
    analysis_id = str(uuid.uuid4())
    conn = get_connection()
    conn.execute(
        """
        INSERT INTO user_analyses (analysis_id, user_id, ticker, as_of, tau, final_verdict, status, state_json)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        # default=str가 반드시 필요하다 — 그래프 state의 "as_of"는 문자열이
        # 아니라 datetime.date 객체이고(graph.py가 state["as_of"].isoformat()을
        # 부르는 것이 그 증거), 이게 없으면 유료 분석이 끝난 직후 저장에서
        # TypeError로 500이 나 결과가 통째로 버려진다. 배치 러너의 파일
        # 저장 경로는 처음부터 default=str를 썼기에 89건 베이스라인은
        # 멀쩡했고 회원 저장만 깨져 있었다(2026-12-15).
        [analysis_id, user_id, ticker, as_of, tau, final_verdict, status,
         json.dumps(state_json, default=str)],
    )
    return analysis_id


_ANALYSIS_LIST_COLUMNS = "analysis_id, user_id, ticker, as_of, tau, final_verdict, status, created_at"


def _row_to_analysis_summary(row) -> dict:
    return {
        "analysis_id": str(row[0]), "user_id": str(row[1]), "ticker": row[2], "as_of": row[3],
        "tau": row[4], "final_verdict": row[5], "status": row[6], "created_at": row[7],
    }


def list_user_analyses(user_id: str) -> list[dict]:
    conn = get_connection()
    rows = conn.execute(
        f"SELECT {_ANALYSIS_LIST_COLUMNS} FROM user_analyses WHERE user_id = ? ORDER BY created_at DESC",
        [user_id],
    ).fetchall()
    return [_row_to_analysis_summary(r) for r in rows]


def get_user_analysis(analysis_id: str, user_id: str) -> dict | None:
    """소유자가 아니면 행이 있어도 None — 존재 여부를 흘리지 않기 위해
    호출부는 이 결과를 그대로 404로 변환한다(다른 회원의 ID를 직접
    넣어도 구분할 수 없게)."""
    conn = get_connection()
    row = conn.execute(
        "SELECT state_json FROM user_analyses WHERE analysis_id = ? AND user_id = ?",
        [analysis_id, user_id],
    ).fetchone()
    return json.loads(row[0]) if row else None


def count_user_analyses_by_status() -> dict[str, int]:
    conn = get_connection()
    rows = conn.execute("SELECT status, count(*) FROM user_analyses GROUP BY status").fetchall()
    return {r[0]: r[1] for r in rows}


# --- 개념(concept) -> 태그/계정명 후보(고도화 1단계, 2026-12-10) ---------


def list_concept_tag_candidates(concept: str, market: str) -> list[dict]:
    """confidence 내림차순 -> priority 오름차순(같은 confidence 안에서는
    seed 리스트의 기존 순서를 그대로 보존)으로 반환한다. 호출부
    (concept_resolver.resolve_concept)가 이 순서 그대로 하나씩 시도한다."""
    conn = get_connection()
    rows = conn.execute(
        """
        SELECT tag_or_account, combine_mode, priority, confidence, source
        FROM concept_tag_candidates
        WHERE concept = ? AND market = ?
        ORDER BY confidence DESC, priority ASC
        """,
        [concept, market],
    ).fetchall()
    return [
        {"tag_or_account": r[0], "combine_mode": r[1], "priority": r[2], "confidence": r[3], "source": r[4]}
        for r in rows
    ]


def concept_tag_candidate_exists(concept: str, market: str, tag_or_account: str) -> bool:
    conn = get_connection()
    row = conn.execute(
        "SELECT 1 FROM concept_tag_candidates WHERE concept = ? AND market = ? AND tag_or_account = ?",
        [concept, market, tag_or_account],
    ).fetchone()
    return row is not None


def insert_concept_tag_candidate(
    *, concept: str, market: str, tag_or_account: str, confidence: float, source: str,
    combine_mode: str = "first_match", priority: int = 0,
) -> str:
    """같은 (concept, market, tag_or_account)가 이미 있으면 새로 추가하지
    않는다 — 같은 발행사·비슷한 발행사를 여러 번 분석해도 추론 후보가
    중복으로 쌓이지 않게 한다(호출부가 매번 exists 체크를 반복하지 않도록
    여기서 함께 보장)."""
    if concept_tag_candidate_exists(concept, market, tag_or_account):
        return ""
    candidate_id = str(uuid.uuid4())
    conn = get_connection()
    conn.execute(
        """
        INSERT INTO concept_tag_candidates
            (candidate_id, concept, market, tag_or_account, combine_mode, priority, confidence, source)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [candidate_id, concept, market, tag_or_account, combine_mode, priority, confidence, source],
    )
    return candidate_id


# --- 조사 이력(고도화 2단계, 2026-12-10) -----------------------------------


def insert_investigation_outcome(
    *, case_label: str, ticker: str, cik: str | None, resource_type: str, resource_name: str,
    rank_round: int, outcome: str, tool_calls: int, llm_calls: int, cost_usd: float,
    flipped_verdict: bool, verdict_before: str, verdict_after: str,
) -> str:
    """중복 제거를 하지 않는다(concept_tag_candidates와 차이점) — 같은
    케이스를 다시 돌려도 매 조사 라운드가 통계적으로 유의미한 별개의
    관측치이기 때문이다."""
    outcome_id = str(uuid.uuid4())
    conn = get_connection()
    conn.execute(
        """
        INSERT INTO investigation_outcomes (
            outcome_id, case_label, ticker, cik, resource_type, resource_name, rank_round,
            outcome, tool_calls, llm_calls, cost_usd, flipped_verdict, verdict_before, verdict_after
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [outcome_id, case_label, ticker, cik, resource_type, resource_name, rank_round,
         outcome, tool_calls, llm_calls, cost_usd, flipped_verdict, verdict_before, verdict_after],
    )
    return outcome_id


def get_investigation_outcome_stats(resource_types: list[str]) -> dict[str, dict]:
    """resource_type별로 GROUP BY 한 번에 묶어서 조회한다 — 라운드마다 남은
    후보가 여럿이어도 N+1 쿼리가 되지 않게 한다. 이력이 없는 resource_type은
    반환 dict에 키 자체가 없다(호출부가 "이력 없음"을 자연스럽게 구분)."""
    if not resource_types:
        return {}
    conn = get_connection()
    placeholders = ", ".join("?" for _ in resource_types)
    rows = conn.execute(
        f"""
        SELECT resource_type, count(*), sum(CASE WHEN flipped_verdict THEN 1 ELSE 0 END),
               avg(cost_usd), avg(tool_calls), avg(llm_calls)
        FROM investigation_outcomes
        WHERE resource_type IN ({placeholders})
        GROUP BY resource_type
        """,
        resource_types,
    ).fetchall()
    return {
        r[0]: {
            "investigated_count": r[1], "flip_count": int(r[2] or 0),
            "avg_cost_usd": float(r[3] or 0.0), "avg_tool_calls": float(r[4] or 0.0),
            "avg_llm_calls": float(r[5] or 0.0),
        }
        for r in rows
    }


# --- 트레이스 이벤트(관측성 인프라, 2026-12-11) ------------------------------


def insert_trace_event(
    *, case_id: str, ticker: str, as_of, step: int, stage: str, description: str,
    g_min: float | None, g_max: float | None, verdict: str | None,
    evidence_span_ids: list[str], trace_id: str,
) -> str:
    """중복 제거 없음(investigation_outcomes와 동일 이유) — 매 단계가 그
    자체로 유의미한 별개의 기록이다."""
    event_id = str(uuid.uuid4())
    conn = get_connection()
    conn.execute(
        """
        INSERT INTO trace_events (
            event_id, case_id, ticker, as_of, step, stage, description,
            g_min, g_max, verdict, evidence_span_ids, trace_id
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [event_id, case_id, ticker, as_of, step, stage, description,
         g_min, g_max, verdict, evidence_span_ids, trace_id],
    )
    return event_id


# --- 추출 교차검증(고도화 3단계, 2026-12-11) --------------------------------


def insert_extraction_cross_check(
    *, case_label: str, ticker: str, cik: str | None, object_type: str, resource_type: str | None,
    resource_name: str, candidate_value: float, extraction_confidence: float, trigger_reason: str,
    outcome: str, corrected_value: float | None, reason: str, llm_calls: int, cost_usd: float,
) -> str:
    """중복 제거 없음(investigation_outcomes와 동일 이유) — 검사 1건 1건이
    그 자체로 유의미한 별개의 관측치다."""
    check_id = str(uuid.uuid4())
    conn = get_connection()
    conn.execute(
        """
        INSERT INTO extraction_cross_checks (
            check_id, case_label, ticker, cik, object_type, resource_type, resource_name,
            candidate_value, extraction_confidence, trigger_reason, outcome, corrected_value,
            reason, llm_calls, cost_usd
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [check_id, case_label, ticker, cik, object_type, resource_type, resource_name,
         candidate_value, extraction_confidence, trigger_reason, outcome, corrected_value,
         reason, llm_calls, cost_usd],
    )
    return check_id


def get_cross_check_disagreement_stats(resource_types: list[str]) -> dict[str, dict]:
    """resource_type별 과거 검사 건수·불일치 건수를 묻는다. 이력이 없는
    resource_type은 반환 dict에 키가 없다(get_investigation_outcome_stats
    와 동일 관례)."""
    if not resource_types:
        return {}
    conn = get_connection()
    placeholders = ", ".join("?" for _ in resource_types)
    rows = conn.execute(
        f"""
        SELECT resource_type, count(*), sum(CASE WHEN outcome = 'disagree' THEN 1 ELSE 0 END)
        FROM extraction_cross_checks
        WHERE resource_type IN ({placeholders})
        GROUP BY resource_type
        """,
        resource_types,
    ).fetchall()
    return {r[0]: {"checked_count": r[1], "disagree_count": int(r[2] or 0)} for r in rows}


def get_cached_chunk_embeddings(content_hash: str, model_name: str) -> list[tuple[int, int, int, list[float]]] | None:
    """(chunk_index, char_offset_start, char_offset_end, embedding) 전부,
    chunk_index 순. 캐시 미스는 None — 빈 리스트("캐시는 됐는데 청크가
    0개")와 구분한다(고도화 5단계, HybridIndex._ensure_embeddings 전용)."""
    conn = get_connection()
    rows = conn.execute(
        """
        SELECT chunk_index, char_offset_start, char_offset_end, embedding
        FROM retrieval_chunk_embeddings
        WHERE content_hash = ? AND model_name = ?
        ORDER BY chunk_index
        """,
        [content_hash, model_name],
    ).fetchall()
    return rows or None


def save_chunk_embeddings(content_hash: str, model_name: str, rows: list[tuple[int, int, int, list[float]]]) -> None:
    """rows: (chunk_index, char_offset_start, char_offset_end, embedding) 리스트.
    ON CONFLICT DO NOTHING — 같은 문서를 동시에 두 요청이 처음 임베딩하는
    드문 경쟁 상황에서도 크래시하지 않는다(캐시는 참고 데이터, 판정 로직
    아님)."""
    if not rows:
        return
    conn = get_connection()
    conn.executemany(
        """
        INSERT INTO retrieval_chunk_embeddings
            (content_hash, chunk_index, char_offset_start, char_offset_end, embedding, model_name)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT (content_hash, chunk_index) DO NOTHING
        """,
        [(content_hash, idx, start, end, emb, model_name) for idx, start, end, emb in rows],
    )


# --- 발행사 아키타입(2026-12-14) ---------------------------------------


def get_issuer_archetype(ticker: str, market: str) -> dict | None:
    conn = get_connection()
    row = conn.execute(
        "SELECT archetype, tier, basis FROM issuer_archetypes WHERE ticker = ? AND market = ?",
        [ticker, market],
    ).fetchone()
    if row is None:
        return None
    return {"archetype": row[0], "tier": row[1], "basis": row[2]}


def upsert_issuer_archetype(*, ticker: str, market: str, archetype: str, tier: int, basis: dict) -> None:
    """같은 (ticker, market)을 다시 분류하면 덮어쓴다(concept_tag_candidates와
    차이점 — 이건 "그때그때 가장 최근 관측"이 맞는 값이라, 과거 이력을
    쌓아두는 게 아니라 최신값 하나만 유지한다). tier는 1(무료)→2(유료
    이후)로만 올라가야 자연스럽지만, 그 순서를 여기서 강제하지는 않는다
    — 호출부(graph.py)가 1단계 다음에만 2단계를 부르므로 실제로 역행할
    일이 없다."""
    conn = get_connection()
    conn.execute(
        """
        INSERT INTO issuer_archetypes (ticker, market, archetype, tier, basis)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT (ticker, market) DO UPDATE SET
            archetype = excluded.archetype, tier = excluded.tier, basis = excluded.basis,
            computed_at = now()
        """,
        [ticker, market, archetype, tier, json.dumps(basis, default=str)],
    )


def has_any_real_run(ticker: str) -> bool:
    """이 발행사가 real로(fixture 아닌) 실행된 적이 있는가 — 신규발행사
    교차검증 강제의 근거. trace_events는 fixture_plan이 없는 실행에서만
    기록되므로(_record_trace_event, app/orchestration/graph.py) 이
    테이블에 행이 하나라도 있으면 그걸로 충분하다 — 조사(investigate)
    까지 안 가고 현금만으로 즉시 확정된 케이스도 ingest 단계 자체가
    trace_events에 기록되므로 놓치지 않는다."""
    conn = get_connection()
    row = conn.execute("SELECT 1 FROM trace_events WHERE ticker = ? LIMIT 1", [ticker]).fetchone()
    return row is not None


def get_investigation_outcome_stats_by_archetype(archetype: str) -> dict | None:
    """investigation_outcomes를 발행사 단위(resource_type이 아니라
    issuer_archetypes.archetype)로 묶은 요약 — "같은 유형의 다른 발행사들은
    평균적으로 어땠는가"를 rank_unknowns 프롬프트에 참고 지표로 보탠다.
    ticker만으로 조인한다(시장별로 티커 형식이 겹치지 않음 — 미국은 영문,
    한국은 숫자 6자리 — 이라 실제로 충돌 위험이 없다)."""
    conn = get_connection()
    row = conn.execute(
        """
        SELECT count(*), sum(CASE WHEN io.flipped_verdict THEN 1 ELSE 0 END), avg(io.cost_usd)
        FROM investigation_outcomes io
        JOIN issuer_archetypes ia ON io.ticker = ia.ticker
        WHERE ia.archetype = ?
        """,
        [archetype],
    ).fetchone()
    if not row or not row[0]:
        return None
    return {"investigated_count": row[0], "flip_count": int(row[1] or 0), "avg_cost_usd": float(row[2] or 0.0)}
