-- Brink Evidence Ledger (DuckDB)
-- Single schema file, extended in place as phases add tables (hackathon scope —
-- no migration framework). All CREATE statements are idempotent.

-- Point-in-time span registry. Every numeric value reported anywhere downstream
-- must trace back to a row here via span_id, or be labeled 'unknown' (enforced
-- in app/extraction/schemas.py, not here) — this table is what makes that
-- provenance claim checkable.
CREATE TABLE IF NOT EXISTS evidence_spans (
    span_id             UUID PRIMARY KEY,
    issuer_id           VARCHAR NOT NULL,       -- SEC CIK or OpenDART corp_code
    source_system       VARCHAR NOT NULL,       -- 'SEC_EDGAR' | 'OPENDART'
    accession_number    VARCHAR NOT NULL,
    form_type           VARCHAR NOT NULL,       -- 10-K/10-Q/8-K/EX-10 or 사업보고서/분기보고서
    filed_at            TIMESTAMP NOT NULL,     -- point-in-time anchor: official filing date
    received_at         TIMESTAMP NOT NULL,     -- when our pipeline first observed it
    period_of_report    DATE,
    document_path       VARCHAR NOT NULL,       -- local content-addressed cache path
    content_hash        VARCHAR NOT NULL,
    section_path        VARCHAR,                -- e.g. 'Item 7/Liquidity and Capital Resources'
    char_offset_start    INTEGER,
    char_offset_end      INTEGER,
    text_snippet        VARCHAR,
    extraction_method   VARCHAR NOT NULL,       -- 'xbrl_tag' | 'full_text' | 'manual'
    xbrl_tag            VARCHAR,
    retrieved_at        TIMESTAMP NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_spans_issuer_filed ON evidence_spans (issuer_id, filed_at);
CREATE INDEX IF NOT EXISTS idx_spans_accession ON evidence_spans (accession_number);

-- Structured financial objects extracted from spans. 'unknown' value_status is
-- the only way span_ids may be empty (validated in pydantic, re-checked here
-- is out of scope for DDL but enforced at write time in app/ledger/repo.py).
CREATE TABLE IF NOT EXISTS financial_objects (
    object_id               UUID PRIMARY KEY,
    object_type              VARCHAR NOT NULL,   -- debt_instrument | credit_facility | cash_equivalent
                                                  -- | maturity_bucket | lease_liability | quasi_debt | guarantee
    issuer_id                VARCHAR NOT NULL,
    as_of                    DATE NOT NULL,
    fields                    JSON NOT NULL,       -- typed per object_type
    currency                  VARCHAR NOT NULL,
    period                    DATE,
    value_status              VARCHAR NOT NULL,   -- disclosed | derived | unknown
    confidence                DOUBLE,
    span_ids                  UUID[],
    interpretation_branches   JSON,                -- [{branch_id, description, resolved_value, probability_prior, supporting_span_id}]
    extracted_by              VARCHAR NOT NULL,    -- model id + run id
    cross_check_status        VARCHAR NOT NULL DEFAULT 'not_run',  -- agree | disagree | not_run
    superseded_by             UUID,
    created_at                TIMESTAMP NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_objects_issuer_asof ON financial_objects (issuer_id, as_of);

-- Tool-call cache (budget guard, §2 of the plan): avoids re-spending the
-- per-case 12-call budget on a repeated identical call within a case.
CREATE TABLE IF NOT EXISTS tool_cache (
    cache_key     VARCHAR PRIMARY KEY,   -- tool_name + content_hash(params)
    tool_name     VARCHAR NOT NULL,
    output        JSON NOT NULL,
    created_at    TIMESTAMP NOT NULL DEFAULT now()
);

-- Server-wide daily budget guard (independent of the per-case $3 cap) — the
-- safety net that stays in effect regardless of whether Basic Auth is on.
CREATE TABLE IF NOT EXISTS daily_budget_usage (
    usage_date      DATE PRIMARY KEY,
    total_cost_usd  DOUBLE NOT NULL DEFAULT 0.0
);

-- 회원 계정(2026-12-08 신규). 일반 가입은 항상 is_admin=false로 생성되고,
-- 최초 관리자는 scripts/create_admin.py로만 만든다(UI에 "관리자로 승격"
-- 버튼 없음 — 의도적으로 화면 밖에 둔다).
CREATE TABLE IF NOT EXISTS users (
    user_id         UUID PRIMARY KEY,
    email           VARCHAR NOT NULL UNIQUE,
    password_hash   VARCHAR NOT NULL,
    display_name    VARCHAR,
    is_admin        BOOLEAN NOT NULL DEFAULT false,
    is_active       BOOLEAN NOT NULL DEFAULT true,
    created_at      TIMESTAMP NOT NULL DEFAULT now()
);

-- 서버 저장 불투명 세션 토큰(JWT 아님) — 로그아웃 시 행을 지우면 바로
-- 무효화된다는 성질이 필요해서 이 방식을 쓴다(§3 설계 결정).
CREATE TABLE IF NOT EXISTS sessions (
    session_token   VARCHAR PRIMARY KEY,
    user_id         UUID NOT NULL,
    created_at      TIMESTAMP NOT NULL DEFAULT now(),
    expires_at      TIMESTAMP NOT NULL,
    last_seen_at    TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions (user_id);

-- 로그인한 회원이 "신규 발행사"(공통 EDGAR 경로) 분석을 완료하면 여기에
-- 자동 저장된다 — eval/results/new_issuer_pilot/*.json과 같은
-- {state, run_metadata} 모양을 state_json 한 컬럼에 그대로 담아, 저장
-- 결과 화면·PDF가 기존 공유 카탈로그와 동일한 코드 경로로 렌더링되게
-- 한다. LangGraph 체크포인터(메모리 백엔드, 프로세스 재시작 시 소실)와
-- 독립적인 영구 기록이다.
CREATE TABLE IF NOT EXISTS user_analyses (
    analysis_id     UUID PRIMARY KEY,
    user_id         UUID NOT NULL,
    ticker          VARCHAR NOT NULL,
    as_of           DATE NOT NULL,
    tau             DOUBLE NOT NULL DEFAULT 0.0,
    final_verdict   VARCHAR,
    status          VARCHAR NOT NULL,   -- terminal_reason(verdict_stable/budget_exhausted/...)
    state_json      JSON NOT NULL,      -- {state, run_metadata} — eval/results/new_issuer_pilot/*.json과 동일 모양
    created_at      TIMESTAMP NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_user_analyses_user ON user_analyses (user_id, created_at);

-- 고도화 1단계(2026-12-10) — D(12개월 내 상환 원금)·현금 등 "개념 -> 실제
-- 태그/계정명" 해석을 코드 상수가 아니라 데이터로 관리한다. 지금까지는
-- graph.py/case_pipeline_tup.py/case_pipeline_kr.py/roll_forward_verification.py
-- 네 곳에 각자 다른 모양으로 하드코딩돼 있었다(app/orchestration/concept_resolver.py
-- 참고) — 새 발행사를 만날 때마다 사람이 코드를 고쳐야 했던 반복 패턴(ABBV·
-- NDSN·XOM 버그)의 근본 원인 중 하나였다. confidence가 높은 순으로 시도하고,
-- 전부 실패하면 LLM이 그 발행사의 전체 공시 태그 중에서 추론해 새 행으로
-- 기록한다(source='inferred:<case_id>') — 다음 발행사부터 그 추론을 재사용할
-- 수 있다는 점이 "학습"에 해당하는 부분이다.
CREATE TABLE IF NOT EXISTS concept_tag_candidates (
    candidate_id    UUID PRIMARY KEY,
    concept         VARCHAR NOT NULL,   -- 'd_current_debt' | 'cash' | 'debt_noncurrent' | 'debt_issuances' | 'debt_repayments'
    market          VARCHAR NOT NULL,   -- 'us-gaap' | 'kr-dart'
    tag_or_account  VARCHAR NOT NULL,
    combine_mode    VARCHAR NOT NULL DEFAULT 'first_match',  -- 'first_match'(처음 맞는 것 하나) | 'sum'(전부 합산)
    priority        INTEGER NOT NULL DEFAULT 0,  -- combine_mode='first_match'일 때 시도 순서(낮을수록 먼저, seed 리스트의 기존 순서를 그대로 보존)
    confidence      DOUBLE NOT NULL,    -- 1.0 = 기존에 검증된 태그(seed), 그보다 낮으면 추론(inferred)
    source          VARCHAR NOT NULL,   -- 'seed' | 'inferred:<case_id>'
    created_at      TIMESTAMP NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_concept_tags ON concept_tag_candidates (concept, market, confidence DESC, priority ASC);

-- 고도화 2단계(2026-12-10) — rank_unknowns가 매 조사 라운드(성공/실패 모두)
-- 어떤 자원 유형을 조사했는지, 비용이 얼마였는지, 판정을 실제로 뒤집었는지
-- 영구 기록한다(app/orchestration/investigation_history.py 참고). 기획서의
-- Memory 계층이 약속한 조사비용(cj) 이력 갱신에 해당 — rank_unknowns는
-- 이 이력을 조회해 프롬프트에 수치로 반영한다(πj=ΔWj/cj를 대체하는 게
-- 아니라, 아직은 LLM 판단을 돕는 참고 지표). outcome='investigation_failed'
-- 행도 기록하는 이유: 실패도 비용이 들었고, 성공만 기록하면 추출이 자주
-- 실패하는 자원 유형이 통계에서 빠져 생존자 편향이 생긴다.
CREATE TABLE IF NOT EXISTS investigation_outcomes (
    outcome_id        UUID PRIMARY KEY,
    case_label        VARCHAR NOT NULL,   -- "{ticker}@{as_of}" (concept_resolver의 origin과 동일 관례)
    ticker            VARCHAR NOT NULL,
    cik               VARCHAR,
    resource_type     VARCHAR NOT NULL,   -- CreditFacilityCandidate.facility_type과 동일 값 집합(app/extraction/schemas.py의 7종 Literal)
    resource_name     VARCHAR NOT NULL,   -- candidate['name'] — 디버깅용 세부 식별자
    rank_round        INTEGER NOT NULL,
    outcome           VARCHAR NOT NULL,   -- 'resolved'(investigate 성공, recompute까지 도달) | 'investigation_failed'
    tool_calls        INTEGER NOT NULL,   -- 이번 라운드에만 쓴 수(누적값 아님)
    llm_calls         INTEGER NOT NULL,
    cost_usd          DOUBLE NOT NULL,
    flipped_verdict   BOOLEAN NOT NULL,
    verdict_before    VARCHAR NOT NULL,   -- classify_verdict()의 4값 중 하나(app/solver/milp.py)
    verdict_after     VARCHAR NOT NULL,
    recorded_at       TIMESTAMP NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_investigation_outcomes_resource_type ON investigation_outcomes (resource_type);

-- 관측성 인프라(2026-12-11) — 케이스별 트레이스가 지금까지 LangGraph
-- in-process state(state["trace"])에만 있어 CHECKPOINT_BACKEND=memory
-- (기본값)에서 프로세스가 재시작되면 통째로 사라졌다. _append_trace
-- (app/orchestration/graph.py)가 state["trace"]에 쌓는 모양을 한 행씩
-- 그대로 복제해 영구 기록한다 — Langfuse 전송 성공 여부와 완전히
-- 독립적으로 항상 기록된다(app/observability/case_trace.py 참고),
-- Langfuse 계정이 없는 로컬 클론에서도 이 테이블 자체는 정상적으로 쌓인다.
CREATE TABLE IF NOT EXISTS trace_events (
    event_id            UUID PRIMARY KEY,
    case_id             VARCHAR NOT NULL,   -- LangGraph thread_id(=CaseState.case_id)와 동일
    ticker              VARCHAR NOT NULL,
    as_of               DATE,
    step                INTEGER NOT NULL,   -- state["trace"]의 1-base step과 동일
    stage               VARCHAR NOT NULL,
    description         VARCHAR NOT NULL,
    g_min               DOUBLE,
    g_max               DOUBLE,
    verdict             VARCHAR,
    evidence_span_ids   UUID[],
    trace_id            VARCHAR NOT NULL,   -- Langfuse.create_trace_id(seed=case_id) — 순수 함수라 Langfuse 미설정이어도 항상 채워짐
    recorded_at         TIMESTAMP NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_trace_events_case ON trace_events (case_id, step);
-- 고도화(2026-12-14) — "이 발행사를 real로 실행한 적 있는가"(신규발행사
-- 교차검증 강제의 근거) 조회용. trace_events는 fixture_plan이 없는(real)
-- 실행에서만 기록되므로(_record_trace_event 참고) 이 테이블 자체가 이미
-- "real 실행 이력"만 담고 있다 — 티커로만 조회하면 된다.
CREATE INDEX IF NOT EXISTS idx_trace_events_ticker ON trace_events (ticker);

-- 고도화 3단계(신뢰도 인식 추출 + 2차 교차검증, 2026-12-11) — extract_
-- credit_facility가 confidence 필드를 이미 보고하지만 어디서도 분기에
-- 쓰이지 않았다(저장·트레이스 문구 표시뿐). 이 테이블은 "낮은 신뢰도·
-- 다른 후보와 키워드 충돌·과거 불일치 이력"으로 트리거된 독립 재검증 1건
-- 1건을 전부 기록한다(불일치만 기록하면 생존자 편향 — investigation_
-- outcomes와 동일 설계 원칙). financial_objects.cross_check_status는
-- "agree"인 경우만 알 수 있고 "disagree"는 FinancialObject 자체가 안
-- 만들어져 보이지 않으므로, 분모(검사 건수)까지 보려면 이 테이블이 꼭
-- 필요하다.
CREATE TABLE IF NOT EXISTS extraction_cross_checks (
    check_id              UUID PRIMARY KEY,
    case_label            VARCHAR NOT NULL,   -- "{ticker}@{as_of}"
    ticker                VARCHAR NOT NULL,
    cik                   VARCHAR,
    object_type           VARCHAR NOT NULL,   -- 'credit_facility' | 'quasi_debt'(향후 확장용, 이번엔 credit_facility만 연결)
    resource_type         VARCHAR,            -- CreditFacilityCandidate.facility_type 7종 Literal과 동일 값 집합
    resource_name         VARCHAR NOT NULL,
    candidate_value       DOUBLE NOT NULL,
    extraction_confidence DOUBLE NOT NULL,
    trigger_reason        VARCHAR NOT NULL,   -- 'low_confidence' | 'historical_disagreement' | 'keyword_collision' | '+'로 조합
    outcome               VARCHAR NOT NULL,   -- 'agree' | 'disagree'
    corrected_value       DOUBLE,
    reason                VARCHAR NOT NULL,
    llm_calls             INTEGER NOT NULL,
    cost_usd              DOUBLE NOT NULL,
    recorded_at           TIMESTAMP NOT NULL DEFAULT now()
);

-- 고도화 5단계(검색 인프라 스케일링, 2026-12-13) — bge-m3 청크 임베딩 영속
-- 캐시. app/retrieval/hybrid_index.py의 HybridIndex는 지금까지 문서 하나당
-- 280~320초(CPU, 1,000+ 청크/10-K)를 매번 다시 들여 임베딩했다(인스턴스
-- 안에서만 메모이즈, 프로세스 재시작·다른 문서 재분석 시 전부 소실). 같은
-- content_hash(evidence_spans 등 저장소 전체가 이미 쓰는 동일한 해시 규약
-- — hashlib.sha256(document_text...))면 청크 분할이 결정적(chunker.py는
-- 순수 함수)이라 chunk_index가 안정적으로 같은 청크를 가리킨다. model_name
-- 도 키에 포함 — 모델이 바뀌면(예: bge-m3 -> 차기 모델) 옛 임베딩을 새
-- 모델 것인 양 재사용하지 않는다.
CREATE TABLE IF NOT EXISTS retrieval_chunk_embeddings (
    content_hash      VARCHAR NOT NULL,
    chunk_index       INTEGER NOT NULL,
    char_offset_start INTEGER NOT NULL,
    char_offset_end   INTEGER NOT NULL,
    embedding         FLOAT[] NOT NULL,
    model_name        VARCHAR NOT NULL,
    created_at        TIMESTAMP NOT NULL DEFAULT now(),
    PRIMARY KEY (content_hash, chunk_index)
);
CREATE INDEX IF NOT EXISTS idx_extraction_cross_checks_resource_type ON extraction_cross_checks (resource_type);

-- 발행사 아키타입 분류(2026-12-14) — "비슷한 유형의 발행사는 비슷하게
-- 다룬다"는 일반화 축. investigation_outcomes(위)는 resource_type별로만
-- 묶이는데, 이건 발행사 단위 특성(현금 대비 상환의무 비율, 시설 개수)로
-- 묶어 rank_unknowns가 "같은 아키타입 발행사들의 과거 통계"도 참고할 수
-- 있게 한다. 1단계(ingest 직후, 무료 — D·현금 비율만)는 모든 발행사가
-- 즉시 받고, 2단계(discover_facilities 이후, 이미 유료 호출을 한 뒤 —
-- 시설 개수로 보강)는 조사가 실제로 진행된 발행사만 덮어쓴다. tier
-- 컬럼으로 어느 단계까지 분류됐는지 구분(호출부가 "아직 1단계뿐"을
-- 자연스럽게 알 수 있게).
CREATE TABLE IF NOT EXISTS issuer_archetypes (
    ticker       VARCHAR NOT NULL,
    market       VARCHAR NOT NULL,   -- 'us-gaap' | 'kr-dart'
    archetype    VARCHAR NOT NULL,   -- '현금풍부형' | '조사필요형' | '단일시설형' | '다중시설혼재형'
    tier         INTEGER NOT NULL,   -- 1(무료, 현금/D 비율만) | 2(유료 이후, 시설 개수까지 반영)
    basis        JSON NOT NULL,      -- {cash_to_d_ratio, facility_count, ...} — 분류 근거를 숫자로 남김(추측 아님)
    computed_at  TIMESTAMP NOT NULL DEFAULT now(),
    PRIMARY KEY (ticker, market)
);
