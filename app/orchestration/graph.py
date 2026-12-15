"""LangGraph StateGraph version of the Phase 2 investigation engine.

Reuses the exact same building blocks as `case_pipeline.py` (EdgarClient,
locate_sections, extract_credit_facility, solve_bounds, check_measurement_basis,
Evidence Ledger writers) — only the orchestration layer changes, per the
project's own design principle (swap orchestration without touching tools).

HITL design note (verified empirically against the installed langgraph==1.2.25
API before writing this — `interrupt()`'s own docs say "resumes from the start
of the node, re-executing all logic"): `scope_approval` is therefore kept
strictly side-effect-free (nothing but the interrupt() call itself) — all
EDGAR/LLM/DB work lives in nodes AFTER it, so re-executing the approval node on
resume is harmless and nothing already completed ever re-runs. This was
confirmed with a standalone reproduction before integrating it here (counters
in a toy graph: the interrupted node re-ran, nodes after it ran exactly once).

Two-unknown design (현재 범위): Regal Rexnord's FY2025 10-K discloses TWO
currently-available-but-XBRL-unconfirmed resources as of the balance sheet
date — the "2025 Revolving Facility" (up to $1,500.0M) and the "2025 Term
Facility" / Delayed Draw Term Loan (up to $850.0M, undrawn as of 2025-12-31;
it was drawn in Feb 2026 to refinance the 2026 Senior Notes, which is a
SUBSEQUENT event and out of scope here — that belongs to Pillar C
falsify_conclusion in Phase 3, not to "what was available as of the
measurement date"). Both are modeled as genuinely unbounded unknowns up
front (see initial_solve); `rank_unknowns` picks which to investigate first
via an LLM call (Sonnet-tier, strict tool-use) rather than a hardcoded
priority, with its own stated reason logged into the trace. After each
investigation, `recompute` re-solves with whatever remains unresolved still
treated honestly as unbounded — if the verdict is already determined from
the conservative worst case, the loop stops without investigating the
remaining candidate(s), even though they're still formally "unknown".

Budget scope note: wall-clock (240s) gating across a human-paused interrupt
gap needs careful design (shouldn't count approval wait time against compute
budget) and is deferred — this graph enforces the tool-call-count and
LLM-cost caps (the ones exercised by the required test scenarios), not the
wall-clock cap. The non-graph `case_pipeline.run_case` still enforces all
four caps for cases that don't need HITL.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, TypedDict

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from app.config import get_settings
from app.extraction.extractor import discover_credit_facilities, extract_credit_facility, extract_quasi_debt
from app.extraction.cross_check import verify_extraction
from app.extraction.guard import (
    declared_currency_in_facility_name,
    facility_identity_plausible,
    value_is_evidenced_in_text,
)
from app.extraction.schemas import FinancialObject
from app.ingestion.adapter import ConceptValue, FilingRef, IngestionAdapter
from app.ingestion.edgar_adapter import EdgarAdapter
from app.ingestion.opendart_adapter import OpenDartAdapter
# EdgarClient/Filing/XbrlFact: graph.py 자체 코드는 이제 이걸 직접 안
# 쓴다(EdgarAdapter를 통해서만 접근) — 하지만 기존 테스트 일부가
# "app.orchestration.graph.EdgarClient.get_filing_text" 같은 경로로
# 클래스 메서드를 직접 monkeypatch한다(클래스 객체는 import 경로와
# 무관하게 공유되므로 여전히 유효하게 작동함). 이 import를 지우면 그
# monkeypatch 대상 자체가 없어져 테스트가 ImportError로 깨진다 — 실제로
# 겪은 회귀(고도화 4단계, 2026-12-11).
from app.ingestion.edgar_client import EdgarClient, Filing, XbrlFact
from app.ledger.repo import (
    get_investigation_outcome_stats_by_archetype, get_issuer_archetype, has_any_real_run, insert_evidence_span,
    insert_financial_object, upsert_issuer_archetype,
)
from app.llm.client import get_llm_client
from app.llm.fixture_client import FixtureLLMClient
from app.orchestration.concept_resolver import propose_fallback_tag, record_inferred_tag, resolve_concept_tags
from app.orchestration.case_pipeline_kr import _FACILITY_NAME_KEYWORDS as _KR_FACILITY_NAME_KEYWORDS
from app.orchestration.case_pipeline_kr import _FACILITY_QUERY as _KR_FACILITY_QUERY
from app.orchestration.dd_questions import _template_fallback, compute_breakeven, draft_dd_question
from app.orchestration.falsify import find_latest_subsequent_disclosure, find_latest_subsequent_filing
from app.orchestration import cross_check_history
from app.orchestration import investigation_history
from app.orchestration import issuer_archetype
from app.observability import case_trace
from app.orchestration.rank_unknowns import rank_unknowns as rank_unknowns_call
from app.retrieval.bm25_index import locate_sections
from app.solver.constraints import check_measurement_basis
from app.orchestration.investigation_policy import decide_continue_investigation
from app.solver.milp import BranchGroup, InterpretationBranch, UnknownVar, classify_verdict, solve_bounds
from app.solver.roll_forward_verification import verify_debt_rollforward_for_market

# 고도화 5단계(한국 비큐레이션 경로 일반화, 2026-12-13) — 시장별 질의
# dict로 전환. concept_tag_candidates(DB 테이블, 발행사마다 늘어나는 학습
# 데이터)와 달리 이 질의들은 "언어별로 고정된 어휘"라 코드 상수가 맞다 —
# 새 DB 테이블을 만들지 않는다. 한국어 질의는 1차 추정이며, 비큐레이션
# 한국 발행사 실증(아래 4-4)에서 실제로 걸리는지 확인 후 필요시 조정한다
# (미국 쪽 질의도 여러 블라인드 파일럿을 거쳐 지금 형태가 됐다는 선례와
# 동일한 과정).
_FALSIFY_QUERY = {
    "us-gaap": "revolving facility available borrowing capacity undrawn",
    "kr-dart": "약정한도 가용 미사용 대출한도",
}

# 2026-12-14 — 상환의무 "증가" 방향 반증은 텍스트 검색을 쓰지 않는다.
# 이전 두 버전(BM25 질의 + 정규식 후처리)이 왜 실패했는지와 지금의 수치
# 대조 방식은 _falsify_conclusion_increase 독스트링에 실측 근거와 함께
# 정리돼 있다. 요약: 10-Q/10-K는 예외 없이 기존 사채·term loan을 서술해
# 질의가 실제 공시 132건 중 117건(88.6%)에 걸렸고, 정규식으로 28.0%까지
# 낮춰도 가정문·부정문·과거 발행을 구분할 수 없었다 — 그래서 같은 태그의
# 두 시점 잔액을 직접 비교하는 결정론적 방식으로 전면 교체했다(LLM 0회).


def _falsify_target_name(state: "CaseState") -> str | None:
    """반증 탐색이 재확인할 '그 자원'의 이름 — 과거에는 RRX 전용으로
    "revolving_facility_availability"를 하드코딩해 둬서, 공통 경로(NDSN
    등)에서는 실제로 조사·확정된 자원과 이름이 달라 키가 안 맞고(실제
    확인된 버그, 2026-12-06), 그 결과 "원래 미확인"으로 잘못 표시되는
    일이 있었다(실제로는 787.5가 확정돼 있었음). 일반 규칙으로 교체:
    확정된 자원 중 값이 가장 큰 것(= 판정을 가장 크게 좌우했을 후보)을
    재확인 대상으로 삼는다. 확정된 자원이 하나도 없으면(FLS/AOS처럼
    현금만으로 이미 확정된 경우) None — 재확인할 특정 자원이 없다는
    뜻이고, 그 경우 이 함수를 쓰는 곳은 기존과 동일하게 "원래 미확인"
    경로를 그대로 탄다(정확한 설명).

    2026-12-07 상세 점검 메모: resolved_branch_groups(해석 분기로만 확정된
    자원)는 의도적으로 여기 포함하지 않았다 — draft_dd_question의 손익분기
    계산(바로 아래 _resolved_including_branch_groups_conservative)은 "보수적
    합산"이라는 분명한 기준이 있지만, 이 함수의 "가장 큰 자원 = 재확인
    대상"이라는 순위 매기기에 분기 자원을 섞으려면 분기 중 어느 값을 그
    자원의 "크기"로 볼지부터 새로 정해야 한다 — 검증할 real 사례가 아직
    하나도 없는 상태(README.md 참고)에서 그 판단까지 같이 바꾸는 것은
    과잉 설계로 보고 범위에서 제외했다. 분기로만 확정된 자원만 있으면
    이 함수는 그대로 None을 돌려주고, falsify_conclusion은 기존과 동일하게
    "재확인 대상 없음" 경로로 안전하게(크래시 없이) 빠진다."""
    resolved = state.get("resolved_resources", {})
    if not resolved:
        return None
    return max(resolved, key=lambda k: resolved[k])


def _resolved_including_branch_groups_conservative(state: "CaseState") -> dict[str, float]:
    """resolved_resources(점값 확정)만 보던 곳들을 위해 resolved_branch_
    groups(해석 분기로만 확정된 자원 — graph.py의 investigate() 참고)도
    같이 반영한 dict를 만든다. 2026-12-07 상세 점검으로 발견: 이 병합이
    없으면 분기로만 확정된 자원은 draft_dd_question의 손익분기 계산·근거
    표시에서 마치 전혀 조사 안 된 것처럼(기여분 0으로) 빠진다 — 지금까지
    real 사례에서 이 경로가 발동한 적은 없지만(RRX 2025 Q3 10-Q의 real
    ambiguity는 available_amount 자체는 안 갈림, README.md 참고), 발동하면
    확정된 자원의 가치를 과소평가해 손익분기 값이 실제보다 더 보수적으로
    나오는 조용한 오차가 생긴다.

    분기별 값 중 "최솟값"을 그 자원의 기여분으로 쓴다 — solve_bounds가
    G_max(최악의 경우) 계산 때 쓰는 것과 같은 보수적 관례(분기 중 가장
    작은 값만 확실하다고 본다)를 그대로 따른다. falsify_conclusion의
    재확인 대상 선정(_falsify_target_name 자체)은 의도적으로 건드리지
    않는다 — "어느 분기 값을 그 자원의 대표 크기로 볼지"가 손익분기
    계산과는 다른 판단이라(순위 매기기 vs 보수적 합산), 검증할 real
    사례 없이 그 판단까지 같이 바꾸는 것은 과잉 설계로 판단했다."""
    combined = dict(state.get("resolved_resources", {}))
    for name, group in (state.get("resolved_branch_groups") or {}).items():
        branch_values = [b["resolved_value"] for b in group.get("branches", [])]
        if branch_values:
            combined[name] = min(branch_values)
    return combined

# D(12개월 내 상환 원금)·현금 태그는 고도화 1단계(2026-12-10)로 코드 상수가
# 아니라 concept_tag_candidates 테이블(app/ledger/schema.sql)로 옮겼다 —
# resolve_concept_tags("d_current_debt"/"cash", "us-gaap")가 confidence 순
# 후보를 돌려준다(이전 하드코딩 값은 scripts/seed_concept_tags.py로 전부
# 이전됨). ingest()가 그 후보를 전부 시도해도 못 찾으면 propose_fallback_tag로
# LLM 폴백(discover_facilities()와 같은 설계 — 발행사별 하드코딩 없이, 그
# 공시가 실제로 보고한 태그 중에서 고른다).

# RRX의 손으로 검증해 둔 고정 후보 목록 — 이미 수백 건의 real 테스트·eval
# 라벨(비용·trace 포함)이 이 정확한 경로에 묶여 있어 그대로 유지한다.
# 새 발행사는 이런 손검증 목록이 없으므로 discover_facilities()가 매 케이스
# 실제로 찾아낸다 — "검증된 목록이 있으면 쓰고, 없으면 발견한다"는 하나의
# 공통 규칙이지 발행사별 전용 코드가 아니다(아래 _CURATED_CANDIDATES_BY_ISSUER).
_RRX_CIK = "0000082811"
_RRX_CURATED_CANDIDATES = [
    {
        "name": "revolving_facility_availability",
        "label": "2025 Revolving Facility",
        # CreditFacilityCandidate.facility_type(app/extraction/schemas.py)과 동일
        # 값 집합 — 고도화 2단계(investigation_outcomes) 조사 이력 집계 키.
        "resource_type": "revolving",
        "description": "무담보 리볼빙 신용공여(최대 한도 추정 $1,500.0M), 가용(미인출) 금액 미확인",
        "query": "2025 Revolving Facility available borrowing capacity undrawn",
        "required_data": "최신 10-Q/8-K 신용시설 주석의 가용(미인출) 잔액 공시, 또는 발행사 IR 확인 회신",
        # 실제로 발견된 위험(replay_8k.py의 rrx_8k_replay_after_wrong_facility
        # fixture 참고): 한 문장에 Term Loan과 Revolving이 같이 나오면 모델이
        # 가끔 먼저 언급된 쪽 금액을 돌려준다 — investigate()엔 이 검사가
        # 없었다(국도화학에서 먼저 발견된 버그의 일반화, 아래 참고).
        "name_keywords": ("Revolving", "Revolver"),
    },
    {
        "name": "term_facility_availability",
        "label": "2025 Term Facility (Delayed Draw Term Loan)",
        "resource_type": "delayed_draw_term_loan",
        "description": "무담보 Delayed Draw Term Loan(최대 한도 추정 $850.0M), 가용(미인출) 금액 미확인",
        "query": "2025 Term Facility Delayed Draw Term Loan undrawn available",
        "required_data": "최신 10-Q/8-K 신용시설 주석의 Delayed Draw Term Loan 인출 현황 공시, 또는 발행사 IR 확인 회신",
        "name_keywords": ("Term Facility", "Term Loan", "Delayed Draw"),
    },
]
# 국도화학(007690, corp_code 00104388) — case_pipeline_kr.py가 이미
# 검증해 둔 유일한 알려진 시설("원화대출한도") 1개뿐이라(고도화 4단계
# Phase B, 2026-12-12), discover_facilities의 generic LLM 열거 프롬프트로
# 보내지 않고 RRX와 같은 방식으로 고정 후보 등록 — 그 프롬프트는 다열
# 표가 평문으로 평탄화된 이 공시 레이아웃을 오인식하는 위험이 이미
# case_pipeline_kr.py 모듈 docstring에 문서화돼 있다. query/name_keywords는
# 그 모듈의 검증된 상수를 그대로 재사용(복제 아님).
_KUKDO_CORP_CODE = "00104388"
_KUKDO_CURATED_CANDIDATES = [
    {
        "name": "credit_line_availability",
        "label": "원화대출한도",
        "resource_type": "revolving",
        "description": "원화대출한도(신한은행 외), 가용(미인출) 금액 미확인",
        "query": _KR_FACILITY_QUERY,
        "required_data": "최신 정기공시 약정사항 주석의 가용(미인출) 잔액 공시",
        "name_keywords": _KR_FACILITY_NAME_KEYWORDS,
    },
]
_CURATED_CANDIDATES_BY_ISSUER = {_RRX_CIK: _RRX_CURATED_CANDIDATES, _KUKDO_CORP_CODE: _KUKDO_CURATED_CANDIDATES}

_FACILITY_DISCOVERY_QUERY = {
    "us-gaap": (
        "revolving credit facility term loan credit agreement available borrowing capacity "
        "undrawn letter of credit commercial paper delayed draw"
    ),
    "kr-dart": "신용공여 여신약정 대출약정 한도대출 미사용 가용 신용장 기업어음",
}
_FACILITY_DISCOVERY_WINDOW_CHARS = 2000
_FACILITY_DISCOVERY_TOP_K = 3
_SLUG_RE = re.compile(r"[^a-z0-9]+")

# investigate()의 새 발행사 공통 경로(비-curated) 전용 — 시설명 질의
# 하나만으로는 MD&A 요약 문장(직접 공시된 가용액)과 신용계약 주석(약정·
# 인출액만 있고 가용액은 차감해야 하는 경우)을 둘 다 못 찾는 경우가
# NDSN·ROP 블라인드 파일럿에서 real로 확인됐다 — 유동성 섹션 질의를
# 추가해 두 출처를 모두 찾는다.
_INVESTIGATE_LIQUIDITY_QUERY = {
    "us-gaap": "liquidity capital resources undrawn availability available borrowing capacity letters of credit",
    "kr-dart": "유동성 자금조달 가용한도 미사용약정 차입능력",
}
# discover_facilities가 후보마다 만드는 개별 질의("<시설명> + 접미어")의
# 접미어 — 2026-12-14까지 영어로 하드코딩돼 있어 한국 발행사의 후보 질의가
# "<한국어 시설명> available borrowing capacity undrawn"이 됐다. 한국어
# 원문에서는 접미어가 잡음으로만 작용한다(위 _INVESTIGATE_LIQUIDITY_QUERY는
# 이미 시장별인데 이 자리만 남아 있었다).
_FACILITY_QUERY_SUFFIX = {
    "us-gaap": "available borrowing capacity undrawn",
    "kr-dart": "약정한도 사용액 미사용 가용",
}
# 1500 -> 4500: 52개사 코호트 기반 Recall@5 측정(2026-12-06, RRX/DUK/CHTR/
# WMB)으로 실제 발견한 문제 — BM25가 올바른 단락(시설명이 언급된 청크)을
# 정확히 1위로 찾아도, _stitch_windows가 그 청크의 "시작" 지점부터만
# 앞으로 창을 넓히기 때문에, 같은 단락 안에서 몇 문장 뒤에 나오는 실제
# 가용액 문장이 창 끝을 200~3000자 차이로 벗어나는 경우가 4건 중 4건에서
# 재현됐다(검색 실패가 아니라 창 크기 부족 — chunk_document의 청크
# 크기(200~1200자) 대비 1500자는 앞으로 1~2개 청크만 덧붙이는 수준이라
# 부족했다). 실제 발견된 간극(최대 ~3000자)을 덮도록 4500으로 늘린다.
_INVESTIGATE_WINDOW_CHARS = 4500
_INVESTIGATE_GENERIC_TOP_K = 3


def _candidates_by_name(state: "CaseState") -> dict:
    return {c["name"]: c for c in state.get("credit_facility_candidates", [])}


def _slugify_facility_name(name: str, index: int) -> str:
    slug = _SLUG_RE.sub("_", name.lower()).strip("_")
    return f"{slug or 'facility'}_{index}"


def _stitch_windows(document_text: str, spans: list, window_chars: int) -> tuple[str, list[tuple[int, int]]]:
    """여러 locate_sections 결과(서로 다른 질의에서 나온 것 포함)를 겹치지
    않게 이어붙인다 — sweep_debt_like/discover_facilities가 이미 쓰는
    패턴과 같다. 반환값: (LLM에 넘길 합쳐진 텍스트, 각 윈도우의
    (char_offset_start, char_offset_end) 목록 — Evidence Ledger에 윈도우
    단위로 각각 기록해 출처를 추적하기 위함)."""
    windows: list[tuple[int, int]] = []
    for span in spans:
        start = span.char_offset_start
        end = min(start + window_chars, len(document_text))
        if windows and start <= windows[-1][1]:
            windows[-1] = (windows[-1][0], max(windows[-1][1], end))
        else:
            windows.append((start, end))
    text = "\n...\n".join(document_text[s:e] for s, e in windows)
    return text, windows


_FACILITY_SCALE_MULTIPLIER = 1000  # 아래 _facility_value_scale_plausible 참고

# 단위(천/백만) 선언 탐지 — 금액 크기로 단위를 추정하지 않는다(사용자
# 명시 요청). Nordson("...are expressed in thousands")·Roper("currency
# amounts are in millions") 실제 원문으로 검증한 패턴 — "amounts/dollars/
# currency amounts/figures" 같은 단어 뒤 60자 이내에 "in thousands"/
# "in millions"가 오는 경우만 문서 전체의 보고 단위 선언으로 인정한다.
_UNIT_THOUSANDS_RE = re.compile(
    r"(?:amounts?|dollars?|currency\s+amounts?|figures?)[^.]{0,60}?\bin\s+thousands\b", re.IGNORECASE | re.DOTALL,
)
_UNIT_MILLIONS_RE = re.compile(
    r"(?:amounts?|dollars?|currency\s+amounts?|figures?)[^.]{0,60}?\bin\s+millions\b", re.IGNORECASE | re.DOTALL,
)
# 고도화 5단계(한국 비큐레이션 경로 일반화, 2026-12-13) — 위 두 정규식은
# 영어 전용이라("in thousands"/"in millions") 한국 공시의 단위 선언
# ("(원화단위 : 천원...)")을 인식 못 해, 비큐레이션 한국 발행사의 LLM
# 추출값이 단위 보정 없이 그대로(1000배 틀리게) 쓰일 위험이 있었다(실측
# 확인 — 국도화학은 큐레이션 대상이라 이 경로를 안 타서 지금까지 드러나지
# 않았음). 최초 버전은 "원화단위"를 필수로 뒀으나(국도화학 원문의 정확한
# 표현), WS-KR 4-4 사전 정찰(실제 OpenDART 조회 3건: 휴켐스/유니드/
# 송원산업)에서 전부 "원화" 없이 "(단위 : 백만원)"/"(단위:천원)"만 쓴다는
# 게 실측으로 드러나 "원화" 접두를 선택적으로 바꿨다 — 기존 "원화단위"
# 매칭은 그대로 포함하는 상위집합이라 국도화학 경로에는 영향 없음.
_UNIT_THOUSANDS_RE_KR = re.compile(r"(?:원화)?\s*단위\s*[:：]\s*천\s*원", re.DOTALL)
_UNIT_MILLIONS_RE_KR = re.compile(r"(?:원화)?\s*단위\s*[:：]\s*백만\s*원", re.DOTALL)


def _detect_reporting_unit_divisor(document_text: str, market: str = "us-gaap", local_text: str | None = None) -> float | None:
    """문서 전체에서 "~in thousands"/"~in millions"(한국은 "원화단위 :
    천원/백만원") 선언을 찾아 백만 단위로 정규화할 나눗값을 돌려준다.
    선언이 없거나(None 반환) 양쪽이 다 나오면(문서 안에서 표마다 단위가
    다른 경우, 실제로 Flowserve에서 확인됨 — 특정 표 캡션만 다른 단위를
    쓰는 경우) 문서 전체의 보고 단위를 하나로 확정할 수 없다는 뜻이므로
    **변환을 적용하지 않는다** — 금액 크기 추정이 아니라 명시적 텍스트
    근거가 있을 때만 변환한다는 원칙. 이 경우 `_facility_value_scale_
    plausible`가 명백히 잘못된 값만 걸러내는 마지막 안전장치로 남는다.

    local_text(추출에 실제로 쓰인 window_text/발췌문)가 주어지면 거기서
    먼저 선언을 찾는다 — WS-KR 4-4 사전 정찰(실제 OpenDART 무료 조회
    3곳: 휴켐스/유니드/송원산업)에서 한국 사업보고서는 Flowserve가 US
    쪽의 드문 예외였던 것과 달리 **표마다 다른 단위가 흔하다**는 게 실측
    확인됐다(세 회사 전부 같은 문서 안에 "단위: 천원"과 "단위: 백만원"이
    혼재) — 전체 문서 스캔만 쓰면 이런 문서는 거의 항상 None(미조정)으로
    빠져, 해당 시설의 로컬 캡션이 실제로는 "천원"인데도 위 1000x 안전장치
    (최대 1000배까지 허용)를 통과해 버리는 조용한 오류 경로가 생긴다.
    local_text에서 못 찾으면(캡션이 window 밖에 있는 경우) 전체 문서로
    그대로 폴백한다 — local_text=None인 기존 호출부 동작은 100% 동일."""
    thousands_re, millions_re = (
        (_UNIT_THOUSANDS_RE_KR, _UNIT_MILLIONS_RE_KR) if market == "kr-dart" else (_UNIT_THOUSANDS_RE, _UNIT_MILLIONS_RE)
    )
    if local_text:
        has_thousands_local = bool(thousands_re.search(local_text))
        has_millions_local = bool(millions_re.search(local_text))
        if has_thousands_local and not has_millions_local:
            return 1000.0
        if has_millions_local and not has_thousands_local:
            return 1.0
    has_thousands = bool(thousands_re.search(document_text))
    has_millions = bool(millions_re.search(document_text))
    if has_thousands and not has_millions:
        return 1000.0
    if has_millions and not has_thousands:
        return 1.0
    return None


# "$<숫자> million/billion"처럼 발췌문 자체에 배율 단어가 붙은 금액
# 리터럴이 있으면 — 실제로 Nordson 10-Q에서 확인(2026-12-06): "We have a
# $1,200,000 Revolving Credit Facility ... and $192 million of outstanding
# commercial paper"처럼 같은 문장에 서로 다른 표기 단위가 섞여 있으면,
# CP 백스탑 차감(extractor.py 프롬프트 지시)을 계산하려는 모델이 두
# 숫자를 같은 배율(백만)로 맞춰 이미 반환한다. 이 경우 문서 전체 단위
# 선언(_detect_reporting_unit_divisor)을 그 위에 또 적용하면 이중 변환이
# 된다(1,008.0 → 1.008로 깨짐, real 실행에서 확인) — 발췌문 자체에 이미
# 명시적 배율 근거가 있으면 문서 전체 선언을 건너뛴다.
_EXCERPT_EXPLICIT_SCALE_RE = re.compile(r"\$[\d,]+(?:\.\d+)?\s*(?:million|billion)\b", re.IGNORECASE)
# 250자 반경은 NDSN "Term Loan Facility" 조사에서 실제 오탐을 냈다 — MD&A가
# "자사주 매입 \$300 million... 배당 \$179 million"을 서술한 바로 다음
# 문장에서 신용시설을 설명하는 경우(119~209자 거리)가 real로 존재한다.
# 반면 실제 정답 사례(CP 백스탑, "...Revolving Credit Facility and $192
# million...")는 키워드와 배율 문구가 같은 절 안(5자)에 붙어 있다 — 60자는
# _UNIT_THOUSANDS_RE/_UNIT_MILLIONS_RE가 이미 쓰는 "같은 절" 기준과 같다.
_SCALE_PROXIMITY_CHARS = 60

# "$<숫자> billion" 리터럴의 숫자와 배율 단어를 함께 캡처한다(위
# _EXCERPT_EXPLICIT_SCALE_RE는 "있는지"만 보고 숫자는 버린다) — ABBV
# 신규 발행사 조사에서 real로 확인된 버그(2026-12-09): extract_credit_
# facility의 스키마 지시("same scale as the excerpt")가 "billion"을
# 백만 단위로 환산하는 일을 전적으로 모델 판단에 맡겨 둔다. 같은 조사에서
# UNP의 "$2.0 billion"은 2000.0으로 정확히 환산됐지만 ABBV의 "$3.0
# billion"은 3.0(원문 숫자 그대로, 10억→백만 환산 누락)으로 반환돼 가용액이
# 1,000배 작게 기록되고, D=6,000.0·현금=5,229.0과 비교해 부족확정(G=768.0>0)
# 오판정으로 이어졌다(올바르게 환산하면 가용액=3,000.0, G=-2,229.0<0으로
# 충분확정이 맞다) — _detect_reporting_unit_divisor와 같은 원칙(금액 크기
# 추정이 아니라 명시적 텍스트 근거로만 변환)을 "billion" 리터럴 자체에도
# 적용해, 모델이 아니라 코드가 결정적으로 보정한다.
_EXCERPT_EXPLICIT_SCALE_VALUE_RE = re.compile(r"\$\s*([\d,]+(?:\.\d+)?)\s*(million|billion)\b", re.IGNORECASE)


def _bare_billion_literal_value_near(text: str, name_keywords: tuple[str, ...]) -> float | None:
    """이 시설 자신의 이름(name_keywords) 근처(앞뒤 _SCALE_PROXIMITY_CHARS자,
    _excerpt_has_explicit_dollar_scale와 동일 기준)에 있는 "$X billion"
    리터럴의 숫자 X를 결정적으로 돌려준다(아직 ×1000 하지 않은 "원문 그대로"
    값 — 모델이 환산을 빠뜨렸는지 판단하는 비교 기준으로 쓰인다). "million"
    리터럴은 대상이 아니다(이미 이 파이프라인의 기준 단위라 환산 자체가
    필요 없음). 못 찾으면 None(그 경우 "0"과 구분해야 하므로 0.0을 쓰지
    않는다)."""
    for scale_match in _EXCERPT_EXPLICIT_SCALE_VALUE_RE.finditer(text):
        if scale_match.group(2).lower() != "billion":
            continue
        start = max(0, scale_match.start() - _SCALE_PROXIMITY_CHARS)
        end = min(len(text), scale_match.end() + _SCALE_PROXIMITY_CHARS)
        nearby = text[start:end]
        if any(re.search(re.escape(kw), nearby, re.IGNORECASE) for kw in name_keywords if kw):
            return float(scale_match.group(1).replace(",", ""))
    return None


def _correct_bare_billion_passthrough(
    value: float | None, raw_text: str, name_keywords: tuple[str, ...],
) -> tuple[float | None, str]:
    """value가 실은 "billion" 단위 숫자인데 모델이 백만으로 환산하지 않고
    그대로 반환한 것인지 확인해, 맞으면 ×1000 보정한다. 추측이 아니라
    value가 원문 리터럴의 숫자와 거의 같을 때만(상대오차 2% 이내) 적용한다
    — 크기가 우연히 비슷한, 이미 올바르게 환산된 값까지 건드리지 않기
    위함(예: UNP처럼 모델이 이미 2000.0을 정확히 반환한 경우, 원문의
    "billion" 리터럴 자체 숫자는 2.0이라 2000.0과 2% 이내로 가깝지 않으므로
    보정 조건이 성립하지 않는다)."""
    if value is None:
        return value, ""
    bare = _bare_billion_literal_value_near(raw_text, name_keywords)
    if not bare:
        return value, ""
    if abs(value - bare) > abs(bare) * 0.02:
        return value, ""
    corrected = value * 1000
    note = f"(원문 '${bare:,.1f} billion' 리터럴을 추출값이 10억 단위 그대로 반환한 것으로 판단해 ×1000 보정, 보정 전 {value:,.1f}) "
    return corrected, note


def _excerpt_has_explicit_dollar_scale(text: str, name_keywords: tuple[str, ...] = ()) -> bool:
    """name_keywords 없이는(과거 호출부 하위호환) 발췌문 전체에서 찾는다 —
    단, investigate()의 신규 발행사 공통 경로는 여러 span을 넓게 이어붙인
    창을 쓰므로(falsify_conclusion의 좁은 단일 span과 다름), 대상 시설과
    전혀 무관한 "$X million" 문구가 같은 창 안 다른 문단에 섞여 들어와
    오탐을 낼 수 있다 — 실제로 NDSN "Term Loan Facility" 조사에서 재현
    (MD&A의 "repurchase over $300 million in common shares..." 자사주
    매입 서술이 같은 창에 들어와, Term Loan 자신의 $300,000/$265,000
    (천 달러 단위) 수치의 정규화를 건너뛰게 만들어 가용액이 35.0 대신
    35,000.0으로 1,000배 부풀려짐). name_keywords가 주어지면, 배율
    문구가 그 키워드 근처(앞뒤 60자, 같은 절 안)에 있을 때만 "이 시설
    자신의 배율 근거"로 인정한다."""
    if not name_keywords:
        return bool(_EXCERPT_EXPLICIT_SCALE_RE.search(text))
    for scale_match in _EXCERPT_EXPLICIT_SCALE_RE.finditer(text):
        start = max(0, scale_match.start() - _SCALE_PROXIMITY_CHARS)
        end = min(len(text), scale_match.end() + _SCALE_PROXIMITY_CHARS)
        nearby = text[start:end]
        if any(re.search(re.escape(kw), nearby, re.IGNORECASE) for kw in name_keywords if kw):
            return True
    return False


# 명시적으로 "상환/종료됐다"고 서술된 시설은 더 이상 가용 자원이 아니다 —
# discover_credit_facilities의 프롬프트 지시(2026-12-06, 커밋 85d2cba)가
# 이미 이런 시설을 후보에서 빼라고 안내하지만, LLM이 그 지시를 매번
# 따른다는 보장은 없다 — 실제로 NDSN "364-Day Term Loan Facility"(2023년
# 인수 브릿지론, "was subsequently paid off in September 2023"라고 10-K에
# 명시)가 후보로 다시 등장해 investigate()까지 진행됐고, 그 단계에서 모델이
# 완전히 무관한 다른 채무상품("$500,000 aggregate principal amount of
# 5.800% Notes due 2033")의 금액을 이 죽은 시설의 "가용액"으로 잘못
# 가져오는 2차 오류까지 real로 확인됐다(2026-12-07). 프롬프트 방어
# 아래에 코드 레벨 백스톱을 추가한다 — 이 코드베이스가 프롬프트 주입에
# 쓰는 것과 같은 원칙(1차 방어=프롬프트, 2차 방어=결정적 코드 검사).
_FACILITY_TERMINATED_RE = re.compile(
    r"\b(?:was|has been|had been|were)\s+(?:subsequently\s+|fully\s+)?"
    r"(?:paid off|repaid|terminated|retired|extinguished|cancell?ed)\b",
    re.IGNORECASE,
)
_TERMINATION_PROXIMITY_CHARS = 100


def _excerpt_states_facility_terminated(
    text: str, own_label: str, other_labels: tuple[str, ...] = (),
) -> bool:
    """키워드 조각이 아니라 후보의 전체 이름(label)으로 직접 매칭한다 —
    실제로 NDSN 원문에서 확인된 함정(2026-12-07): "Term Loan Facility"는
    "364-Day Term Loan Facility"의 부분 문자열이다. 후자의 상환 서술
    ("...364-Day Term Loan Facility was subsequently paid off...") 근처를
    짧은 키워드 조각("Term Loan","Facility")으로 검사하면, 전혀 무관한
    (여전히 살아있는) "Term Loan Facility"까지 같이 걸려 오탐한다.
    other_labels(같은 발췌문의 다른 후보 전체 이름) 중 own_label을 포함하는
    "더 구체적인(더 긴)" 이름이 같은 근처에 있으면, 그 상환 서술은 "이
    후보"가 아니라 그 다른 후보 얘기다 — 방향성 있는 포함 관계로 판단하므로
    반대 방향(짧은 이름이 긴 이름 안에 있는 경우만)은 걸러지지 않는다."""
    if not own_label:
        return False
    for m in _FACILITY_TERMINATED_RE.finditer(text):
        start = max(0, m.start() - _TERMINATION_PROXIMITY_CHARS)
        end = min(len(text), m.end() + _TERMINATION_PROXIMITY_CHARS)
        nearby = text[start:end]
        if not re.search(re.escape(own_label), nearby, re.IGNORECASE):
            continue
        more_specific_other_nearby = any(
            own_label.lower() in other.lower() and re.search(re.escape(other), nearby, re.IGNORECASE)
            for other in other_labels if other
        )
        if more_specific_other_nearby:
            continue
        return True
    return False


# 후보 수 기반 예산 확장(discover_facilities에서 적용) — 라운드당 실측
# 소요가 도구 2회·LLM 1~2회이므로 그 비례식을 쓴다. 천장은 "조사 자체가
# 의미를 잃는 지점"이 아니라 폭주 방지용이고, 건당 비용 상한
# (max_cost_usd, 기본 $3.0)이 그 아래에서 실질적인 안전망으로 먼저 작동한다.
_CANDIDATE_BUDGET_TOOL_PER_CANDIDATE = 2
_CANDIDATE_BUDGET_LLM_PER_CANDIDATE = 2
_CANDIDATE_BUDGET_CEILING_TOOL = 90
_CANDIDATE_BUDGET_CEILING_LLM = 60


def _budget_for_candidate_count(n_candidates: int) -> tuple[int, int]:
    """후보 n건을 끝까지 조사하는 데 필요한 (도구, LLM) 호출 상한.
    기본값(12/6)보다 작게 내려가지 않고, 천장을 넘지 않는다."""
    tool = _DEFAULT_MAX_TOOL_CALLS + _CANDIDATE_BUDGET_TOOL_PER_CANDIDATE * max(0, n_candidates - 2)
    llm = _DEFAULT_MAX_LLM_CALLS + _CANDIDATE_BUDGET_LLM_PER_CANDIDATE * max(0, n_candidates - 2)
    return min(tool, _CANDIDATE_BUDGET_CEILING_TOOL), min(llm, _CANDIDATE_BUDGET_CEILING_LLM)


def _facility_value_scale_plausible(value: float, d_value: float, cash_value: float) -> bool:
    """단위(스케일) 불일치 방지 — replay_8k.py의 `_to_millions`(RRX 8-K가
    "$1,500,000,000"을 '백만 단위'로 착각해 반환한 사례)와 같은 종류의
    문제를 새 발행사 공통 경로에서도 real로 확인했다(2026-12-06,
    Nordson): 원문이 "천 달러" 단위인데 모델이 숫자를 그대로(백만 단위인
    것처럼) 반환해 가용액이 657,500.0으로 나왔다 — D=315.0·현금=108.4와
    비교하면 명백히 다른 스케일인데도 그대로 받아들이면 오확정(근거는
    있지만 틀린 판정)이 된다. 정확한 단위로 자동 보정하지는 못하지만(그건
    매 발행사·매 공시마다 다른 서술 관행이라 일반화가 어렵다), 최소한
    D·현금과 비교해 명백히 스케일이 다른 값은 "확인됨"으로 받아들이지
    않는다 — RRX replay_8k.py가 이미 쓰는 임계값(100,000)과 같은 종류의
    보수적 여유를 D·현금 쪽을 기준으로 일반화한 것."""
    reference = max(abs(d_value), abs(cash_value), 1.0)
    return abs(value) <= reference * _FACILITY_SCALE_MULTIPLIER


_DEFAULT_MAX_TOOL_CALLS = 12
_DEFAULT_MAX_LLM_CALLS = 6
_DEFAULT_MAX_COST_USD = 3.0


class CaseState(TypedDict, total=False):
    ticker: str
    as_of: date
    tau: float
    # 관측성 인프라(2026-12-11) — Langfuse trace_id 유도 + trace_events
    # 영구 기록의 유일한 케이스 식별자. {ticker}@{as_of}(1·2단계의 case_label
    # 관례)는 같은 발행사·기준일을 다시 실행하면 충돌하므로 여기서는 쓸 수
    # 없다 — LangGraph의 thread_id(=start_case()의 uuid4())와 값을 맞춘다.
    # CaseState에 선언하지 않으면 체크포인터가 조용히 버린다(roll_forward_
    # verification·_route_after_investigate에서 이미 두 번 재현된 함정).
    case_id: str
    # fixture_plan: {"rank_1": "...", "extract_revolving_facility_availability": "...", ...}.
    # Internal/test-only — never exposed via the public API (same policy as
    # the old single-unknown fixture_key).
    fixture_plan: dict[str, str] | None
    approved: bool
    max_tool_calls: int
    max_llm_calls: int
    max_cost_usd: float
    # 고도화(2026-12-14) — start_case()가 케이스 시작 시점에 한 번만 계산해
    # 고정한다(investigate()가 라운드마다 다시 조회하면 이번 케이스 자신의
    # 이전 라운드 trace_events 때문에 2라운드부터 거짓으로 뒤집힘). 위
    # case_id 주석과 동일한 함정 — 여기 선언하지 않으면 scope_approval
    # 인터럽트(resume_case)를 건너며 체크포인터가 조용히 버린다.
    is_first_real_run: bool

    cik: str
    filing_accession: str
    filing_form: str
    filing_filed_at: date
    filing_primary_document: str

    # 고도화 4단계(시장 어댑터 통합, 2026-12-11) — 추가만, 기존 cik/
    # filing_* 필드는 리네임하지 않는다(73곳·6개 파일 영향, filing_primary_
    # document는 DART에 대응값이 전혀 없어 깨끗한 리네임 자체가 불가능 —
    # Context 참고). market이 없으면("us-gaap" 기본) EdgarAdapter를 쓴다.
    # filing_ref는 dataclass가 아니라 plain dict — resolved_branch_groups가
    # 이미 같은 이유(체크포인터의 JSON-safe 직렬화)로 쓰는 패턴과 동일.
    issuer_id: str
    market: str
    filing_ref: dict

    d_value: float
    cash_value: float
    # 2026-12-14 — 반증 증가방향(_falsify_conclusion_increase)이 후속 공시에서
    # 같은 태그를 다시 조회해 D를 수치로 대조하는 데 쓴다. CaseState에
    # 선언하지 않으면 LangGraph 체크포인터가 노드 반환값을 조용히 버린다
    # (이 저장소에서 이미 두 번 겪은 함정 — roll_forward_verification·
    # is_first_real_run 주석 참고).
    d_tag: str | None
    # 2026-12-14 — 가용액은 못 찾았지만 약정한도는 공시로 확인된 자원의
    # 상한({후보명: 한도}). 미선언 시 체크포인터가 조용히 버린다(기존 함정).
    candidate_upper_bounds: dict[str, float]
    d_value_anchor: float | None  # 원래 공시 기준 D(증가 반영으로 d_value가 덮어써질 때 원값 보존)
    cash_period_end: date
    _balance_sheet_value: float | None
    _maturity_value: float

    # discover_facilities — RRX uses the curated list; any other issuer gets
    # this populated by live discovery (see _CURATED_CANDIDATES_BY_ISSUER).
    credit_facility_candidates: list[dict]

    # verify_roll_forward — 근거 로그 전용(사용자 지침, 2026-12-06). 이
    # 키를 CaseState에 선언하지 않으면 LangGraph의 체크포인터가 노드가
    # 반환한 값을 조용히 버린다(HITL로 interrupt()를 거치는 케이스에서
    # real로 재현됨 — 트레이스 메시지는 남는데 state["roll_forward_verification"]
    # 는 null로 돌아옴).
    roll_forward_verification: dict | None

    # sweep_debt_like (quasi-debt, starting with supply-chain finance)
    d_value_pre_quasi_debt: float
    quasi_debt_amount: float
    quasi_debt_status: str  # "not_found" | "included" | "excluded_overlap" | "excluded_not_due_12mo" | "excluded_unknown_value"
    quasi_debt_comparison: dict | None
    include_quasi_debt: bool  # scope-approval policy toggle — sweep_debt_like only runs when True

    constraint_flags: list[str]
    provenance: list[dict]
    trace: list[dict]

    tool_calls_used: int
    llm_calls_used: int
    cost_usd_used: float

    pre_g_min: float
    pre_g_max: float
    pre_verdict: str

    remaining_candidates: list[str]
    investigated_names: list[str]
    resolved_resources: dict[str, float]
    # "조사는 끝났지만 원문 해석이 갈리는"(ambiguity.is_ambiguous=true이고
    # 모든 분기에 수치화된 resolved_value가 있는) 자원 — resolved_resources
    # (단일 점값)와 별도로 둔다. JSON-safe 직렬화를 위해 BranchGroup
    # 데이터클래스가 아니라 {"name":, "branches":[{"branch_id":, "resolved_value":}]}
    # 평범한 dict로 저장하고, recompute()에서만 BranchGroup으로 복원한다.
    resolved_branch_groups: dict[str, dict]
    resolved_spans: dict[str, str]
    # Provenance for date-mixing transparency (Pillar B-2 dd_question basis):
    # which filing + as_of date each resolved figure actually came from —
    # distinct from filing_accession/filing_filed_at (the ORIGINAL case
    # filing D/cash come from), since falsify_conclusion may later overwrite
    # a resolved resource's value using a LATER filing's figure.
    resolved_resource_sources: dict[str, dict]
    rank_round: int
    current_unknown_name: str
    current_unknown_reason: str
    # 고도화 2단계(investigation_outcomes) — "이번 라운드에만 쓴 비용"을
    # 구하기 위한 스냅샷. tool_calls_used/llm_calls_used/cost_usd_used는
    # 케이스 전체 누적값이라 라운드 단위 비용을 바로 못 구하므로,
    # rank_unknowns() 진입 시(자신의 +1을 반영하기 전) 누적값을 여기 담아
    # 두고 recompute()/_fail_investigation()에서 차를 낸다. CaseState에
    # 선언하지 않으면 LangGraph 체크포인터가 조용히 버린다(roll_forward_
    # verification·_route_after_investigate와 같은 버그 패턴).
    round_start_tool_calls_used: int
    round_start_llm_calls_used: int
    round_start_cost_usd_used: float
    ready_for_recompute: bool
    # investigate()의 실패 분기가 _fail_investigation으로 미리 정해 두는
    # 다음 경로("rank_unknowns" 다음 후보 조사 | "draft_dd_question" 종료).
    # CaseState에 선언하지 않으면 LangGraph가 노드 업데이트의 이 키를
    # 조용히 버린다(roll_forward_verification과 동일한 버그 패턴, 2026-12-06
    # real 실행으로 재현·확인).
    _route_after_investigate: str
    dd_question: dict | None

    final_g_min: float | None
    final_g_max: float | None
    final_verdict: str
    terminal_reason: str
    model_id: str
    input_tokens: int
    output_tokens: int

    # Pillar C-2: falsify_conclusion (runs once, after the first confirmed verdict)
    falsification_status: str  # "not_run" | "passed" | "reversed" | "incomplete_budget" | "incomplete_evidence_error"


def _fmt_bound(value: float | None) -> str:
    """Display-only formatting for a g_min/g_max value embedded directly into
    a trace description STRING (not the structured g_min/g_max kwargs, which
    `app/api/serialization.py` already desensitizes separately) — ±inf and
    many-decimal floats were leaking into human-facing log text verbatim
    (e.g. "-628.8000000000002", "-inf") before this helper existed. Formats
    only; never changes which value is computed or shown structurally."""
    if value is None:
        return "미확인"
    if value == float("-inf"):
        return "하한 미확정"
    if value == float("inf"):
        return "상한 미확정"
    return f"{value:,.1f}"


def _concept_value_hash(cv: "ConceptValue") -> str:
    raw = f"{cv.tag_or_account}|{cv.value}|{cv.unit}|{cv.period_end}|{cv.source_filing_id}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _filing_identity_fields(adapter, filing) -> dict:
    """공시 식별 정보를 state에 싣는다 — 시장과 무관하게 접수번호·접수일을 채운다.

    2026-12-11까지 이 블록 전체가 `source_system == "SEC_EDGAR"`로 막혀 있었고,
    주석은 "DART엔 대응값이 없다(특히 filing_primary_document - 주 문서 개념
    자체가 없음)"이라고 적혀 있었다. 그 근거는 **filing_primary_document
    하나에만** 맞다. 접수번호와 접수일은 DART에 정확한 대응값이 있고
    (`rcept_no`/`rcept_dt`), `opendart_adapter.py`가 이미 그 값을 각각
    `Filing.id`/`Filing.filed_at`으로 넣어 두고 있었다.

    결과: 한국 19개사 전부 `filing_accession`이 비어, 판정의 토대인 D와
    현금성 자산 두 행에서 공시 원문으로 가는 링크가 끊겼다. 화면 코드는
    이미 준비돼 있었고(`market === "kr-dart"`면 DART URL을 만든다) 접수번호도
    `filing_ref.id`에 저장돼 있었는데 이 필드만 비어 있던 것이다
    (DEFECT_LOG.md D-134).

    `filing_primary_document`만 EDGAR 전용으로 남긴다 — DART 문서 URL은
    접수번호 하나로 만들어지므로 애초에 필요가 없다.
    """
    fields = {
        "filing_accession": filing.id,
        "filing_form": filing.form_label,
        "filing_filed_at": filing.filed_at,
    }
    if adapter.source_system == "SEC_EDGAR":
        fields["filing_primary_document"] = filing.raw.get("primary_document", "")
    return fields


def _append_trace(state: CaseState, stage: str, description: str, **kw) -> dict:
    trace = list(state.get("trace", []))
    step = {
        "step": len(trace) + 1, "stage": stage, "description": description,
        "g_min": kw.get("g_min"), "g_max": kw.get("g_max"), "verdict": kw.get("verdict"),
        "evidence_span_ids": kw.get("evidence_span_ids", []),
    }
    trace.append(step)
    _record_trace_event(state, step)
    return {"trace": trace}


def _record_trace_event(state: CaseState, step: dict) -> None:
    """관측성 인프라(2026-12-11) — Langfuse 전송 + trace_events 영구 기록.

    fixture_plan이 설정된 모든 실행(빈 dict {}도 포함)은 절대 기록하지 않는다
    — investigation_outcomes(고도화 2단계)와 동일한 오염 방지 이유(pytest
    반복 실행이 실제 DuckDB 파일과 사용자의 실제 Langfuse 프로젝트를 합성
    fixture 트래픽으로 오염시키는 것을 막음).

    case_id가 없으면(이 필드를 아직 모르는 채 손으로 state dict를 만들어
    recompute()/_fail_investigation()을 직접 호출하는 기존 단위 테스트들,
    test_investigation_history.py 참고) 귀속시킬 케이스가 없다는 뜻이므로
    조용히 건너뛴다.

    기록 실패(DB 오류·Langfuse SDK 예외) 자체가 노드 실행을 깨뜨려서는 안
    된다 — _record_investigation_round_outcome과 동일 원칙. 트레이스는
    판정 로직이 아니라 참고/관측 데이터다."""
    if state.get("fixture_plan") is not None:
        return
    case_id = state.get("case_id")
    if not case_id:
        return
    try:
        case_trace.record_trace_event(
            case_id=case_id, ticker=state.get("ticker", ""), as_of=state.get("as_of"),
            step=step["step"], stage=step["stage"], description=step["description"],
            g_min=step["g_min"], g_max=step["g_max"], verdict=step["verdict"],
            evidence_span_ids=step["evidence_span_ids"],
        )
    except Exception:  # noqa: BLE001 — 트레이스 기록/Langfuse 전송 실패가 케이스 실행 자체를 깨뜨려서는 안 됨
        pass


def _budget_exceeded(state: CaseState) -> bool:
    return (
        state.get("tool_calls_used", 0) > state.get("max_tool_calls", _DEFAULT_MAX_TOOL_CALLS)
        or state.get("llm_calls_used", 0) > state.get("max_llm_calls", _DEFAULT_MAX_LLM_CALLS)
        or state.get("cost_usd_used", 0.0) > state.get("max_cost_usd", _DEFAULT_MAX_COST_USD)
    )


_FALSIFY_SCALE_RATIO = 10.0


def _falsify_scale_mismatch(new_value_raw: float, original_value: float | None) -> bool:
    """반증(감소 방향)에서 후속 공시 추출값이 기존 확정값과 자릿수가 안 맞는지.

    2026-12-14 실측으로 발견한 비대칭 — 기존 가드는 **10배 큰 값만** 막고
    있었다. 그런데 위험한 쪽은 오히려 작은 값이다: 1000배 작게 읽힌 값은
    "가용액이 극적으로 줄었다"는 **그럴듯한 감소**로 보여 그대로 반영되고
    판정을 뒤집는다. 큰 값은 적어도 눈에 띄지만 작은 값은 조용히 통과한다.

    실제 사례(Conagra Brands/CAG, 대조군 재실행에서 포착): 원래 확정값
    2,000.0(백만 달러)인 리볼빙 가용액이 후속 공시에서 **2.0**으로 읽혀
    (원문은 "$2.0 billion" 표기로 추정) "감소"로 반영됐고, 충족확정이
    미확정으로 뒤집혔다. 대조군을 넣지 않았으면 못 잡았을 회귀다.

    양방향 대칭으로 본다 — 어느 쪽이든 10배를 넘게 벌어지면 단위가 다르다고
    보고 비교하지 않는다(추정해서 고치지 않는다, 기존 원칙 그대로).
    original_value가 0이거나 없으면 비교 기준이 없으므로 큰 쪽만 본다."""
    base = abs(original_value or 0.0)
    if new_value_raw > _FALSIFY_SCALE_RATIO * max(base, 1.0):
        return True
    if base > 0 and new_value_raw > 0 and base > _FALSIFY_SCALE_RATIO * new_value_raw:
        return True
    return False


def _disclosed_upper_bound_from_failed_extraction(
    state: "CaseState", extraction, *, candidate: dict, window_text: str,
    document_text: str, adapter, is_curated: bool,
) -> float | None:
    """가용액 추출이 실패한 시설에서, 공시된 **약정한도**만이라도 건져
    이 자원의 상한으로 쓸 수 있으면 그 값을 돌려준다(없으면 None).

    추출 성공 경로와 **동일한 가드**를 전부 통과해야 한다 — 여기서 기준을
    느슨하게 하면 "확정값은 엄격히 검증하면서 상한은 대충 받는" 비대칭이
    생기고, 상한은 부족확정을 직접 만들어내므로 오히려 더 위험하다.
      1) 원문 리터럴 대조(프롬프트 주입 방어)
      2) 시설 동일성(통화·시설명) — 다른 시설의 한도를 이 자원에 붙이면 안 됨
      3) 단위 정규화(원문의 명시적 선언이 있을 때만)
      4) 스케일 타당성(D·현금 대비 말이 안 되는 크기 거부)
    """
    committed = getattr(extraction, "committed_amount", None)
    if committed is None or committed <= 0:
        return None
    if not value_is_evidenced_in_text(committed, window_text):
        return None
    if not facility_identity_plausible(
        extraction.facility_name, extraction.currency,
        expected_currency="KRW" if adapter.market == "kr-dart" else "USD",
        name_keywords=candidate.get("name_keywords", ()),
    ):
        return None
    unit_divisor = None if is_curated else _detect_reporting_unit_divisor(
        document_text, adapter.market, local_text=window_text,
    )
    if unit_divisor is not None and _excerpt_has_explicit_dollar_scale(
        window_text, candidate.get("name_keywords", ()) or (candidate["label"],)
    ):
        unit_divisor = None
    value = committed / unit_divisor if (unit_divisor is not None and unit_divisor != 1.0) else committed
    # 성공 경로(investigate)와 **같은** billion 보정을 반드시 거친다.
    #
    # 2026-12-11 선검증에서 CHTR이 미결 -> 부족확정으로 뒤집혔는데, 그게
    # 거짓 확정이었다(DEFECT_LOG.md D-145). 원문은 "borrowing capacity of
    # $2.0 billion"인데 이 함수가 2.0을 그대로 상한으로 썼다 - 파이프라인
    # 기준 단위는 백만 달러라 2,000.0이어야 한다. 바로 위
    # `_excerpt_has_explicit_dollar_scale` 분기가 "발췌문에 자체 배율이
    # 있으니 모델이 이미 반영했을 것"이라며 unit_divisor를 끄는데, 모델이
    # 환산을 빠뜨린 경우는 그 가정이 깨진다. 성공 경로는 이 보정을 타고
    # 있었고 여기만 빠져 있었다.
    #
    # 상한은 **부족확정을 직접 만들어내므로** 가용액보다 오히려 더 위험하다
    # - 상한이 작을수록 G_min이 커지고, 작게 잡힌 상한은 "한도를 전부 써도
    # 모자란다"는 결론을 근거 없이 만들어낸다. 이 함수 독스트링이 그 점을
    # 이미 적어 뒀는데 가드 하나를 빠뜨렸다.
    value, _ = _correct_bare_billion_passthrough(
        value, window_text, candidate.get("name_keywords", ()) or (candidate["label"],)
    )
    # 보정이 발동하지 않았는데 발췌문에 "$X billion"(X ≈ value)이 있으면,
    # 이 값은 **환산되지 않은 10억 단위**일 수 있다 — 그러면 상한이 실제의
    # 1/1000이 되고, 작은 상한은 G_min을 끌어올려 "한도를 전부 써도
    # 모자란다"는 **거짓 부족확정**을 만든다.
    #
    # 위 `_correct_bare_billion_passthrough`는 시설명 근처 60자 안에서만
    # 리터럴을 찾는다. CHTR의 "The EIP Financing Facility was increased to a
    # borrowing capacity of $2.0 billion"은 시설명과 리터럴이 그보다 멀어
    # 보정이 발동하지 않았고, 2.0이 그대로 상한이 돼 미결이 부족확정으로
    # 뒤집혔다(DEFECT_LOG.md D-145, 선검증에서 발견).
    #
    # 근접 조건을 느슨하게 풀어 **보정 범위를 넓히는** 선택지도 있지만,
    # 그러면 같은 창에 있는 다른 시설의 배율을 잘못 붙일 수 있다. 상한은
    # 없어도 기존처럼 미결로 남을 뿐이고(정보가 줄 뿐 틀리지 않는다),
    # 잘못 잡히면 틀린 확정을 만든다 — 그래서 모호하면 **버린다**.
    if any(
        m.group(2).lower() == "billion"
        and abs(float(m.group(1).replace(",", "")) - value) <= max(0.02 * value, 1e-9)
        for m in _EXCERPT_EXPLICIT_SCALE_VALUE_RE.finditer(window_text)
    ):
        return None
    if not _facility_value_scale_plausible(value, state["d_value"], state["cash_value"]):
        return None
    return value


def _unknowns_for(state: "CaseState", names: list[str]) -> list[UnknownVar]:
    """미확인 자원 목록을 UnknownVar로 만든다 — 공시로 확인된 약정한도가
    있으면 그것을 상한으로 쓰고, 없으면 기존처럼 upper=None(진짜 무한).
    2026-12-14 이전에는 모든 호출부가 무조건 upper=None을 넘겨서
    G_min이 항상 -inf였다(위 _disclosed_upper_bound_from_failed_extraction
    독스트링의 실측 근거 참고)."""
    bounds = state.get("candidate_upper_bounds") or {}
    return [UnknownVar(name=n, lower=0.0, upper=bounds.get(n)) for n in names]


def _investigate_failure_outcome(state: "CaseState", update: dict) -> tuple[str, str]:
    """investigate()가 한 후보에서 실패했을 때, 이 실패가 바로 종료로
    이어질지 다음 후보 조사로 이어질지를 판정한다(사용자 지침, 2026-12-06
    — NDSN real 실행에서 재현된 버그: 364-Day Term Loan 추출 실패 직후
    바로 근거 소진으로 종료되고, 아직 조사하지 않은 Revolving Facility는
    남아 있었다). 공통 규칙이다 — 특정 티커 전용 분기가 아니라 '남은
    후보가 있고 예산이 남으면 계속 조사한다'는 조건 하나로 모든 발행사에
    동일하게 적용된다.

    반환값: (route, terminal_reason).
    - route="rank_unknowns": 남은 후보가 있고 예산도 남아 있음 — 다음
      후보를 조사한다. terminal_reason은 rank_unknowns가 재진입 시 자체
      provisional 값으로 다시 덮어쓰므로 여기서는 의미가 없지만, 재진입
      전에 혹시 그대로 노출되더라도 오해가 없도록 "evidence_exhausted"
      대신 명시적으로 표시한다.
    - route="draft_dd_question": 더 조사할 후보가 없거나(판정은 여전히
      미결), 예산이 소진됨 — 둘을 구분해 terminal_reason에 정확히
      남긴다(사용자 지침: "후보 모두 확인했으나 근거 부족"과 "예산
      소진"을 화면·로그에서 구분할 것)."""
    merged = {**state, **update}
    if update.get("remaining_candidates") and not _budget_exceeded(merged):
        # 2026-12-14 — 연속 추출 실패 조기 중단. 후보 수 기반 예산 확장과
        # 짝으로 넣는다: 예산을 늘리면 "확정은 못 하면서 라운드만 더 도는"
        # 경우에 비용이 그만큼 더 나간다. 실측(롯데케미칼 011170): 18라운드
        # 전부 근거검증 탈락(교차검증 불일치 8·추출 실패 5·시설 불일치 5)
        # 으로 확정 0건인데 $1.32를 썼다. 한 번도 확정하지 못한 채 이만큼
        # 연속으로 실패하면 남은 후보도 같은 이유로 실패할 가능성이 높다 —
        # 추측으로 채우는 게 아니라 "공개 근거로는 확정 불가"라는 **같은
        # 결론에 더 싸게** 도달한다.
        # +1 — 지금 이 실패의 trace 이벤트는 호출부(_fail_investigation)가
        # 이 함수를 부른 **뒤에** 덧붙이므로 아래 집계에 아직 안 들어 있다.
        if _consecutive_investigation_failures(merged) + 1 >= _MAX_CONSECUTIVE_INVESTIGATION_FAILURES:
            return "draft_dd_question", "evidence_exhausted"
        return "rank_unknowns", "next_candidate_pending"
    if _budget_exceeded(merged):
        return "draft_dd_question", "budget_exhausted"
    return "draft_dd_question", "evidence_exhausted"


_INVESTIGATE_OUTCOME_SUFFIX = {
    "next_candidate_pending": " — 남은 후보 조사로 이어짐",
    "evidence_exhausted": " — 남은 후보 없음(모두 확인), 근거 부족으로 미결 종료",
    "budget_exhausted": " — 예산 소진으로 종료",
}


def _fail_investigation(state: "CaseState", update: dict, category: str, detail: str, span_ids: list[str] | None = None) -> dict:
    route, terminal_reason = _investigate_failure_outcome(state, update)
    update["ready_for_recompute"] = False
    update["terminal_reason"] = terminal_reason
    update["_route_after_investigate"] = route
    update.update(_append_trace(
        state, "investigate", f"[{category}] {detail}{_INVESTIGATE_OUTCOME_SUFFIX[terminal_reason]}",
        evidence_span_ids=span_ids or [],
    ))
    _record_investigation_round_outcome(state, update, outcome="investigation_failed", flipped_verdict=False)
    return update


def _get_llm(state: CaseState):
    return FixtureLLMClient() if state.get("fixture_plan") is not None else get_llm_client()


def _get_ingestion_adapter(state: CaseState) -> "IngestionAdapter":
    """고도화 4단계 — _get_llm()과 동일한 모양의 팩토리. market이 없으면
    (기존 모든 케이스) EdgarAdapter — 하위 호환 기본값."""
    if state.get("market") == "kr-dart":
        return OpenDartAdapter()
    return EdgarAdapter()


def _filing_ref_to_dict(ref: "FilingRef") -> dict:
    return {"id": ref.id, "form_label": ref.form_label, "filed_at": ref.filed_at, "report_date": ref.report_date, "raw": ref.raw}


def _issuer_id_from_state(state: CaseState) -> str:
    """하위호환 — issuer_id 없이 cik만 채운 손으로 만든 state(이번 단계
    이전부터 있던, 노드를 직접 호출하는 단위 테스트들)에서도 동작해야
    한다. ingest()는 항상 둘 다 채우므로(EDGAR 경로에서 issuer_id==cik),
    정상 경로에서는 이 fallback이 쓰이지 않는다."""
    return state.get("issuer_id") or state["cik"]


def _filing_ref_from_state(state: CaseState) -> "FilingRef":
    ref = state.get("filing_ref")
    if ref is not None:
        return FilingRef(
            id=ref["id"], form_label=ref["form_label"], filed_at=ref["filed_at"],
            report_date=ref.get("report_date"), raw=ref.get("raw", {}),
        )
    # 하위호환 — filing_ref 없이 기존 EDGAR 스칼라 필드만 채운 손으로 만든
    # state(이번 단계 이전부터 있던 단위 테스트들)에서도 그대로 동작해야
    # 한다. ingest()는 항상 filing_ref를 채우므로, 이 분기는 ingest()를
    # 거치지 않고 노드를 직접 호출하는 테스트 전용 경로다.
    return FilingRef(
        id=state["filing_accession"], form_label=state["filing_form"], filed_at=state["filing_filed_at"],
        report_date=None,
        raw={"primary_document": state.get("filing_primary_document", ""), "cik": state.get("cik", "")},
    )


def _record_investigation_round_outcome(
    state: "CaseState", update: dict, *, outcome: str, flipped_verdict: bool, verdict_after: str | None = None,
) -> None:
    """조사 1라운드가 끝날 때마다(성공 — recompute / 실패 — _fail_investigation)
    investigation_outcomes에 기록한다(고도화 2단계).

    fixture_plan이 설정된 모든 실행(빈 dict {}도 포함 — _get_llm()이 쓰는
    것과 동일한 판별 신호)은 절대 기록하지 않는다. 이게 없으면 pytest를
    돌릴 때마다 RRX/NDSN/Tupperware/국도화학 합성 fixture 시나리오가 같은
    실제 DuckDB 파일(이 프로젝트의 테스트는 격리 DB를 쓰지 않음, test_
    concept_resolver.py 참고)에 반복 삽입되어, 통계가 "실제 조사 패턴"이
    아니라 "개발자가 pytest를 몇 번 돌렸는가"를 반영하게 된다 — 이 테이블의
    존재 목적 자체를 무너뜨리는 오염이다.

    current_unknown_name이 없으면(rank_round==0 무조사 확정 경로, 또는
    recompute()를 직접 호출하는 합성 state 단위 테스트) 귀속시킬 라운드가
    없다는 뜻이므로 조용히 건너뛴다. 기록 실패 자체가 성공한 조사 라운드를
    망가뜨려서는 안 되므로(이력은 참고 데이터, 판정 로직이 아님) DB 오류는
    삼킨다 — falsify_conclusion의 EDGAR 조회 실패 처리와 같은 원칙."""
    if state.get("fixture_plan") is not None:
        return
    name = state.get("current_unknown_name")
    if not name:
        return
    candidate = _candidates_by_name(state).get(name)
    if candidate is None:
        return
    cumulative_tool_calls = update.get("tool_calls_used", state.get("tool_calls_used", 0))
    cumulative_llm_calls = update.get("llm_calls_used", state.get("llm_calls_used", 0))
    cumulative_cost_usd = update.get("cost_usd_used", state.get("cost_usd_used", 0.0))
    round_tool_calls = cumulative_tool_calls - state.get("round_start_tool_calls_used", cumulative_tool_calls)
    round_llm_calls = cumulative_llm_calls - state.get("round_start_llm_calls_used", cumulative_llm_calls)
    round_cost_usd = cumulative_cost_usd - state.get("round_start_cost_usd_used", cumulative_cost_usd)
    verdict_before = state.get("final_verdict", state.get("pre_verdict", "undetermined"))
    try:
        investigation_history.record_investigation_outcome(
            case_label=f"{state.get('ticker')}@{state.get('as_of')}",
            ticker=state.get("ticker", ""), cik=state.get("cik"),
            resource_type=candidate.get("resource_type") or "other",
            resource_name=name, rank_round=state.get("rank_round", 0),
            outcome=outcome, tool_calls=round_tool_calls, llm_calls=round_llm_calls, cost_usd=round_cost_usd,
            flipped_verdict=flipped_verdict, verdict_before=verdict_before,
            verdict_after=verdict_after if verdict_after is not None else verdict_before,
        )
    except Exception:  # noqa: BLE001 — 이력 기록 실패가 성공한 조사 라운드를 망가뜨려선 안 됨
        pass


def _record_cross_check_outcome(
    state: "CaseState", candidate: dict, *, trigger_reason: str, candidate_value: float,
    confidence: float, cc_result, cc_response,
) -> None:
    """고도화 3단계 — 교차검증 1건을 extraction_cross_checks에 기록한다.
    _record_investigation_round_outcome(2단계)과 동일한 오염 방지 원칙:
    fixture_plan이 설정된 실행은 기록하지 않고, 기록 실패는 통째로 삼킨다
    (이력은 참고 데이터, 판정 로직이 아님)."""
    if state.get("fixture_plan") is not None:
        return
    try:
        cross_check_history.record_cross_check_outcome(
            case_label=f"{state.get('ticker')}@{state.get('as_of')}",
            ticker=state.get("ticker", ""), cik=state.get("cik"),
            object_type="credit_facility", resource_type=candidate.get("resource_type"),
            resource_name=candidate["name"], candidate_value=candidate_value,
            extraction_confidence=confidence, trigger_reason=trigger_reason,
            outcome="agree" if cc_result.agrees_with_candidate else "disagree",
            corrected_value=cc_result.corrected_value, reason=cc_result.reason,
            llm_calls=1, cost_usd=cc_response.cost_usd,
        )
    except Exception:  # noqa: BLE001 — 기록 실패가 조사 라운드를 망가뜨려선 안 됨
        pass


# --- Nodes -------------------------------------------------------------

def scope_approval(state: CaseState) -> dict:
    """Side-effect-free by design (see module docstring) — re-runs harmlessly on resume."""
    decision = interrupt(
        {
            "message": "분석 범위를 승인하시겠습니까? (τ와 포함 정책 확인)",
            "ticker": state["ticker"],
            "as_of": str(state["as_of"]),
            "tau": state["tau"],
            "include_quasi_debt": state.get("include_quasi_debt", False),
        }
    )
    return {"approved": bool(decision.get("approved", False))}


def ingest(state: CaseState) -> dict:
    adapter = _get_ingestion_adapter(state)
    issuer_id = adapter.resolve_issuer(state["ticker"])
    filings = adapter.list_filings(issuer_id, state["as_of"], form_or_report_type="10-K")
    if not filings:
        # 52개사 배치 실행에서 real로 확인(2026-12-09, XOM): SEC의 현재
        # ticker->CIK 매핑이 진행 중인 기업 구조 개편(신규 지주사 설립 등)을
        # 반영해 "XOM"을 10-K를 아직 한 건도 내지 않은 새 CIK로 돌릴 수
        # 있다 — 실제 재무 공시는 여전히 이전 CIK 밑에 쌓여 있지만, 티커
        # 문자열 매칭만으로는 그 이전 CIK를 알 길이 없다. 크래시(IndexError)
        # 대신 기존 data_missing과 같은 명시적 종료 사유로 구별한다("입력
        # 범위 미지원은 결과에서 구별"이라는 기존 원칙의 연장).
        update = {
            "cik": issuer_id, "issuer_id": issuer_id, "market": adapter.market,
            "tool_calls_used": state.get("tool_calls_used", 0) + 1,
            "terminal_reason": "data_missing",
        }
        update.update(_append_trace(
            state, "ingest",
            f"CIK {issuer_id}(ticker {state['ticker']}로 SEC가 현재 매핑 중)에 10-K 제출 기록 없음 — "
            "최근 기업 구조 개편으로 티커가 아직 보고 이력이 없는 CIK로 재배정됐을 가능성(입력 범위 미지원)",
        ))
        return update
    filing = filings[0]

    # 2026-12-10 고도화 1단계 — 하드코딩 상수 대신 concept_tag_candidates
    # 테이블(confidence 순)을 시도한다. d_tags[0]/[1]이 기존 _MATURITY_TAG/
    # _BALANCE_SHEET_CURRENT_TAG와 같은 자리라 그대로 둘 다 조회(측정 대상
    # 혼동 비교는 이 둘 사이에서만 의미가 있음) — 기존 발행사(RRX 등)는
    # 이 둘 중 하나가 항상 이겨서 호출 수가 기존과 동일하게 유지된다.
    # 세 번째 이후 후보(예: Tupperware가 쓰던 DebtCurrent)는 앞의 둘이
    # 전부 실패했을 때만 추가로 시도한다 — "전용 모듈 없이도 공통경로가
    # 더 넓게 커버"하는 효과는 그대로 가져가되, 이미 잘 풀리는 발행사의
    # 예산을 불필요하게 깎지 않는다. 그래도 전부 실패하면 LLM 폴백으로.
    tool_calls = 1  # list_filings
    d_tags = resolve_concept_tags("d_current_debt", adapter.market)
    cash_tags = resolve_concept_tags("cash", adapter.market)

    d_facts_by_tag: dict[str, "ConceptValue | None"] = {}
    for tag in d_tags[:2]:
        d_facts_by_tag[tag] = adapter.get_concept_value_for_tag(issuer_id, tag, filing)
        tool_calls += 1
    maturity_fact = d_facts_by_tag.get(d_tags[0]) if len(d_tags) > 0 else None
    balance_sheet_fact = d_facts_by_tag.get(d_tags[1]) if len(d_tags) > 1 else None
    if maturity_fact is None and balance_sheet_fact is None:
        for tag in d_tags[2:]:
            d_facts_by_tag[tag] = adapter.get_concept_value_for_tag(issuer_id, tag, filing)
            tool_calls += 1
            if d_facts_by_tag[tag] is not None:
                break
    d_fact = next((d_facts_by_tag[t] for t in d_tags if d_facts_by_tag.get(t) is not None), None)

    cash_fact = None
    for tag in cash_tags:
        cash_fact = adapter.get_concept_value_for_tag(issuer_id, tag, filing)
        tool_calls += 1
        if cash_fact is not None:
            break

    inferred_notes: list[str] = []
    if d_fact is None or cash_fact is None:
        # 알려진 후보를 전부 시도해도 못 찾았다 — discover_facilities()와
        # 같은 설계로, 이 공시가 실제로 보고한 전체 태그에서 LLM이 찾아본다
        # (발행사별 하드코딩 없음). 찾은 태그가 그럴듯해 보이면(값을 실제로
        # 돌려주면) concept_tag_candidates에 기록해 다음 발행사부터 재사용.
        pool = adapter.get_concept_candidates_pool(issuer_id, filing)
        tool_calls += 1
        llm = _get_llm(state)
        if pool:
            if d_fact is None:
                selected, _reason, _resp = propose_fallback_tag(
                    llm, concept_description="12개월 이내 상환해야 하는 부채 원금(유동성 분류 또는 만기 스케줄)",
                    candidates_pool=pool,
                )
                tool_calls += 1
                if selected:
                    d_fact = adapter.get_concept_value_for_tag(issuer_id, selected, filing)
                    tool_calls += 1
                    if d_fact is not None:
                        record_inferred_tag("d_current_debt", adapter.market, selected, origin=f"{state['ticker']}@{state['as_of']}")
                        inferred_notes.append(f"D는 알려진 태그로 못 찾아 '{selected}' 태그를 추론으로 사용")
            if cash_fact is None:
                selected, _reason, _resp = propose_fallback_tag(
                    llm, concept_description="현금 및 현금성 자산(기말 잔액)",
                    candidates_pool=pool,
                )
                tool_calls += 1
                if selected:
                    cash_fact = adapter.get_concept_value_for_tag(issuer_id, selected, filing)
                    tool_calls += 1
                    if cash_fact is not None:
                        record_inferred_tag("cash", adapter.market, selected, origin=f"{state['ticker']}@{state['as_of']}")
                        inferred_notes.append(f"현금성 자산은 알려진 태그로 못 찾아 '{selected}' 태그를 추론으로 사용")

    # 둘 다 없거나 현금 태그 자체가 없으면, 크래시가 아니라 "data_missing"
    # 이라는 명시적 종료 사유로 구별한다(사용자 요청: "입력 범위 미지원은
    # 결과에서 구별"). route_after_ingest가 이 분기를 라우팅한다.
    if d_fact is None or cash_fact is None:
        # 이 문장은 /cases 하단에 그대로 노출된다(2026-12-11) — 항목명과
        # "어떤 태그를 시도했는지"를 섞어 쓰면 "…분류 태그) 태그를 찾지 못함"
        # 처럼 같은 말이 두 번 나온다. 항목은 항목대로, 시도 내역은 괄호로.
        missing = []
        if d_fact is None:
            missing.append("12개월 내 상환 원금")
        if cash_fact is None:
            missing.append("현금성 자산")
        tried = (
            "만기 스케줄·대차대조표 유동성 분류 등 알려진 태그와 LLM 폴백을 모두 시도"
            if d_fact is None
            else "알려진 태그와 LLM 폴백을 모두 시도"
        )
        update = {
            "cik": issuer_id, "issuer_id": issuer_id, "market": adapter.market,
            "filing_ref": _filing_ref_to_dict(filing),
            "tool_calls_used": state.get("tool_calls_used", 0) + tool_calls,
            "terminal_reason": "data_missing",
        }
        update.update(_filing_identity_fields(adapter, filing))
        update.update(_append_trace(
            state, "ingest",
            f"필수 정형 데이터 누락 — 공시에서 {' · '.join(missing)}을 찾지 못했습니다"
            f"({tried}, 입력 범위 미지원)",
        ))
        return update

    provenance = list(state.get("provenance", []))

    def _span_for_fact(cv: "ConceptValue", description: str) -> None:
        span_id = insert_evidence_span(
            issuer_id=issuer_id, source_system=adapter.source_system, accession_number=filing.id,
            form_type=filing.form_label, filed_at=filing.filed_at, period_of_report=cv.period_end,
            document_path=adapter.document_url(filing), content_hash=_concept_value_hash(cv),
            xbrl_tag=cv.tag_or_account, extraction_method="xbrl_tag",
            text_snippet=f"{cv.tag_or_account}={cv.value:,.0f} {cv.unit}",
        )
        provenance.append({"span_id": span_id, "description": description, "accession": filing.id, "source": "xbrl_tag"})

    _span_for_fact(
        d_fact,
        "12개월 내 상환 원금 (만기 스케줄 태그)" if maturity_fact
        else "12개월 내 상환 원금 (대차대조표 유동성 분류 태그 — 만기 스케줄 태그 없음)",
    )
    _span_for_fact(cash_fact, "현금성 자산")
    if balance_sheet_fact and maturity_fact:
        _span_for_fact(balance_sheet_fact, "대차대조표 유동성 분류 태그 (비교용)")

    d_value = d_fact.value / 1_000_000
    cash_value = cash_fact.value / 1_000_000
    # 2026-12-14 — D를 만든 태그/계정명을 그대로 저장한다. 반증의 증가방향
    # (_falsify_conclusion_increase)이 후속 공시에서 **같은 태그**를 다시
    # 조회해 수치로 대조하는 데 쓴다. 같은 태그끼리만 비교해야 하는 이유:
    # 만기 스케줄 태그와 대차대조표 유동성 분류 태그는 서로 다른 측정치라
    # 섞어 비교하면 의미가 없다(그게 바로 "차기 12개월 태그 대 태그 비교가
    # 구조적으로 불가능"했던 이유다 — 같은 태그로 한정하면 그 문제가 사라진다).
    d_tag = d_fact.tag_or_account

    # 고도화(2026-12-14) — 발행사 아키타입 1단계(무료 — 여기서 이미 아는
    # D·현금만으로 분류). 이 시점엔 아직 조사가 전혀 안 일어났어도(심지어
    # 즉시 충족확정으로 끝날 수도 있어도) 분류는 저장해 둔다 — 다음에
    # "비슷한 유형"으로 묶일 다른 발행사들이 이 발행사의 조사 이력(있다면)
    # 을 참고할 수 있게.
    archetype_tier1, archetype_basis = issuer_archetype.classify_tier1(d_value, cash_value)
    upsert_issuer_archetype(
        ticker=state["ticker"], market=adapter.market, archetype=archetype_tier1, tier=1, basis=archetype_basis,
    )

    update = {
        "cik": issuer_id, "issuer_id": issuer_id, "market": adapter.market,
        "filing_ref": _filing_ref_to_dict(filing),
        "d_value": d_value, "cash_value": cash_value, "cash_period_end": cash_fact.period_end,
        "d_tag": d_tag, "d_value_anchor": d_value,
        "provenance": provenance,
        "tool_calls_used": state.get("tool_calls_used", 0) + tool_calls,
        # 두 태그가 모두 있을 때만 비교(측정 대상 혼동 체크, check_constraints
        # 전담) — 만기 스케줄 태그가 없어 대차대조표 태그를 D로 그대로 쓴
        # 경우는 비교 대상이 아니라 D 자체이므로 None으로 둔다.
        "_balance_sheet_value": balance_sheet_fact.value if (balance_sheet_fact and maturity_fact) else None,
        "_maturity_value": maturity_fact.value if maturity_fact else None,
    }
    update.update(_filing_identity_fields(adapter, filing))
    note_suffix = f" ({'; '.join(inferred_notes)})" if inferred_notes else ""
    update.update(_append_trace(
        state, "ingest",
        f"D(12개월 상환 의무)={d_value:,.1f}, 현금={cash_value:,.1f} — 신용시설 가용액 아직 미확인{note_suffix} "
        f"(아키타입: {archetype_tier1})",
    ))
    return update


def route_after_ingest(state: CaseState) -> str:
    return "finalize_data_missing" if state.get("terminal_reason") == "data_missing" else "discover_facilities"


def finalize_data_missing(state: CaseState) -> dict:
    update = {"final_verdict": "not_run", "terminal_reason": "data_missing"}
    update.update(_append_trace(state, "terminal", "필수 정형 데이터 누락으로 분석 중단(입력 범위 미지원)"))
    return update


def discover_facilities(state: CaseState) -> dict:
    """새 발행사 공통 경로 — RRX처럼 손으로 검증해 둔 고정 후보 목록이 없는
    모든 발행사는, 이 필링 자체에서 신용시설 후보를 실제로 찾아낸다(한 번의
    locate_sections + 한 번의 discover_credit_facilities 호출). 금액은 여기서
    추출하지 않는다 — 어떤 시설이 '있는지'만 확정하고, 각 후보의 실제 가용액
    추출은 기존 investigate()가 그 후보를 조사할 차례가 됐을 때 담당한다(이미
    있는 extract_credit_facility 재사용, 변경 없음)."""
    curated = _CURATED_CANDIDATES_BY_ISSUER.get(_issuer_id_from_state(state))
    if curated is not None:
        return {"credit_facility_candidates": curated}

    adapter = _get_ingestion_adapter(state)
    filing = _filing_ref_from_state(state)
    document_text = adapter.get_filing_text(filing)
    spans = locate_sections(document_text, _FACILITY_DISCOVERY_QUERY[adapter.market], top_k=_FACILITY_DISCOVERY_TOP_K)

    update: dict = {"tool_calls_used": state.get("tool_calls_used", 0) + 1}

    if not spans:
        update["credit_facility_candidates"] = []
        update.update(_append_trace(state, "discover_facilities", "신용시설 관련 근거 없음 — 미확인 자원 0건으로 판정"))
        return update

    windows: list[tuple[int, int]] = []
    for span in spans:
        start = span.char_offset_start
        end = min(start + _FACILITY_DISCOVERY_WINDOW_CHARS, len(document_text))
        if windows and start <= windows[-1][1]:
            windows[-1] = (windows[-1][0], max(windows[-1][1], end))
        else:
            windows.append((start, end))
    discovery_text = "\n...\n".join(document_text[s:e] for s, e in windows)

    content_hash = hashlib.sha256(document_text.encode("utf-8")).hexdigest()
    provenance = list(state.get("provenance", []))
    span_ids: list[str] = []
    issuer_id = _issuer_id_from_state(state)
    for start, end in windows:
        span_id = insert_evidence_span(
            issuer_id=issuer_id, source_system=adapter.source_system, accession_number=filing.id,
            form_type=filing.form_label, filed_at=filing.filed_at, document_path=adapter.document_url(filing),
            content_hash=content_hash, char_offset_start=start,
            char_offset_end=end, text_snippet=document_text[start:end],
            extraction_method="full_text",
        )
        span_ids.append(span_id)
        provenance.append({
            "span_id": span_id, "description": "신용시설 후보 탐색(discover_facilities) 원문",
            "accession": filing.id, "source": "full_text",
        })
    update["provenance"] = provenance

    llm = _get_llm(state)
    fixture_key = (state.get("fixture_plan") or {}).get("discover_facilities")
    discovery, llm_response = discover_credit_facilities(llm, discovery_text, fixture_key=fixture_key)

    update["llm_calls_used"] = state.get("llm_calls_used", 0) + 1
    update["cost_usd_used"] = state.get("cost_usd_used", 0.0) + llm_response.cost_usd
    update["model_id"] = llm_response.model_id
    update["input_tokens"] = state.get("input_tokens", 0) + llm_response.input_tokens
    update["output_tokens"] = state.get("output_tokens", 0) + llm_response.output_tokens

    expected_currency = "KRW" if adapter.market == "kr-dart" else "USD"
    candidates = []
    excluded_foreign: list[str] = []
    for i, fac in enumerate(discovery.facilities):
        # 2026-12-14 실측 교정 — 이름에 외화가 선언된 시설은 investigate()
        # 까지 가도 facility_identity_plausible의 통화 조건에서 반드시
        # 거부된다(app/extraction/guard.py::declared_currency_in_facility_name
        # 독스트링의 측정 결과 참고). 결과가 정해진 후보에 조사 라운드를
        # 쓰지 않도록 여기서 제외하고, 조용히 버리지 않고 trace에 남긴다 —
        # "원화 상환 의무를 외화 시설로 메우지 않는다"는 기존 통화 가드의
        # 판단을 후보 단계로 앞당긴 것이고, 새 판단을 만든 게 아니다.
        declared = declared_currency_in_facility_name(fac.facility_name)
        if declared is not None and declared != expected_currency:
            excluded_foreign.append(f"{fac.facility_name}[{declared}]")
            continue
        name = _slugify_facility_name(fac.facility_name, i)
        candidates.append({
            "name": name, "label": fac.facility_name,
            "resource_type": fac.facility_type,
            "description": f"{fac.facility_name}({fac.facility_type}) 가용(미인출) 금액 미확인",
            # 2026-12-14 — 질의 접미어도 시장별로 맞춘다. 이전에는 한국
            # 발행사에도 영어("available borrowing capacity undrawn")를
            # 붙여, 한국어 원문에서 라벨 토큰만 일하고 접미어는 잡음으로만
            # 작용했다(_INVESTIGATE_LIQUIDITY_QUERY는 이미 시장별인데 이
            # 자리만 하드코딩으로 남아 있었다).
            "query": f"{fac.facility_name} {_FACILITY_QUERY_SUFFIX[adapter.market]}",
            "required_data": f"최신 {adapter.default_subsequent_filing_form} '{fac.facility_name}' 가용액 공시, 또는 발행사 IR 확인 회신",
            "name_keywords": tuple(fac.distinct_keywords) or (fac.facility_name,),
        })
    update["credit_facility_candidates"] = candidates

    # 2026-12-14 — 후보 수에 맞춰 조사 예산을 자동 확장한다. 고정 상한
    # (도구 12회·LLM 6회)은 "후보가 2~3건"인 미국 공시를 전제로 정해진
    # 값인데, 한국 사업보고서는 은행별 한도를 개별 행으로 나열해 후보가
    # 6~33건까지 나온다(실측: 후성 33, 롯데케미칼 21, 율촌화학 14) — 고정
    # 상한으로는 3라운드만 돌고 budget_exhausted로 미확정 종료되며, 조사
    # 안 된 후보가 그냥 "생략"된다.
    #
    # 상한을 올려 돌려본 실측(도구 30·LLM 18)에서도 후보 20건대는 여전히
    # 소진됐다 — 라운드당 도구 2회·LLM 1~2회가 필요하므로 후보 수에
    # 비례해야 한다. 아래는 그 비례식이고, 폭주를 막는 두 겹의 안전망이
    # 그대로 남는다: (a) _CANDIDATE_BUDGET_CEILING, (b) 건당 비용 상한
    # max_cost_usd(기본 $3.0)는 건드리지 않으므로 어떤 경우에도 비용이
    # 그 선을 넘지 못한다.
    #
    # 호출자가 명시적으로 더 큰 값을 준 경우(배치 러너의 --max-tool-calls)
    # 는 내리지 않는다 — max()로 둘 중 큰 값을 쓴다.
    needed_tool, needed_llm = _budget_for_candidate_count(len(candidates))
    if needed_tool > state.get("max_tool_calls", _DEFAULT_MAX_TOOL_CALLS):
        update["max_tool_calls"] = needed_tool
    if needed_llm > state.get("max_llm_calls", _DEFAULT_MAX_LLM_CALLS):
        update["max_llm_calls"] = needed_llm

    excluded_note = ""
    if excluded_foreign:
        excluded_note = (
            f" / 외화 표기 시설 {len(excluded_foreign)}건은 {expected_currency} 상환 의무를 메우는 "
            f"유동성으로 인정하지 않아 후보에서 제외: {', '.join(excluded_foreign)}"
        )

    if not candidates:
        update.update(_append_trace(
            state, "discover_facilities",
            f"원문 근거는 찾았으나 명시적 신용시설을 식별하지 못함 — 미확인 자원 0건으로 판정{excluded_note}",
            evidence_span_ids=span_ids,
        ))
    else:
        labels = ", ".join(f"'{c['label']}'" for c in candidates)
        update.update(_append_trace(
            state, "discover_facilities", f"신용시설 후보 {len(candidates)}건 발견: {labels}{excluded_note}",
            evidence_span_ids=span_ids,
        ))
    return update


def verify_roll_forward(state: CaseState) -> dict:
    """check_roll_forward(Tool #5의 2번째 체크) 실제 연결 — 사용자 지침
    (2026-12-06): 초기 연결에서는 이 결과를 근거 로그에만 남기고, 솔버
    입력이나 최종 판정을 자동으로 바꾸지 않는다. d_value/cash_value/
    credit_facility_candidates 등 판정 입력은 건드리지 않고 roll_forward_
    verification 키만 추가한다.

    tool_calls_used/llm_calls_used/cost_usd_used(핵심 조사 루프의 예산
    게이트가 읽는 공용 카운터)는 일부러 건드리지 않는다 — 실제로
    `tool_calls_used`에 +1만 더해도 budget_exhausted 경계에 있던 기존
    다단계 조사·반증 테스트 2건이 예산 소진으로 조기 종료되는 회귀가
    실제로 재현됐다(2026-12-06). 이 보조 체크의 호출 비용이 핵심 조사
    루프가 쓸 수 있는 예산을 잠식하면, "판정을 자동 변경하지 않는다"는
    지침의 정신(핵심 루프에 영향 없음)에 어긋난다. 실제 비용(LLM 호출
    발생 시)은 roll_forward_verification 안의 tool_calls/llm_calls/
    cost_usd로 따로 기록하고, 서버 전역 일일 예산 집계(approve_case_endpoint
    의 record_cost)에서는 이 값도 더해 반영한다 — 전역 과금 안전장치는
    그대로 정확하게 유지된다."""
    adapter = _get_ingestion_adapter(state)
    filing = _filing_ref_from_state(state)
    update: dict = {}
    try:
        llm = _get_llm(state)
        fixture_key = (state.get("fixture_plan") or {}).get("roll_forward")
        result = verify_debt_rollforward_for_market(adapter, llm, _issuer_id_from_state(state), filing, fixture_key=fixture_key)
    except Exception as exc:  # noqa: BLE001 — 근거 로그 전용 보조 체크, 케이스 전체를 실패시키지 않음
        update["roll_forward_verification"] = {
            "classification": "verification_impossible", "epsilon": None, "pct_of_beginning": None,
            "debt_scope": "확인 안 됨", "source": "error", "reasons": [f"조회 오류로 검증 미완료: {exc}"], "basis": [],
            "tool_calls": 1, "llm_calls": 0, "cost_usd": 0.0,
        }
        update.update(_append_trace(state, "verify_roll_forward", f"부채 증감 검증 조회 오류: {exc}"))
        return update

    update["roll_forward_verification"] = {
        "classification": result.classification, "epsilon": result.epsilon, "pct_of_beginning": result.pct_of_beginning,
        "debt_scope": result.debt_scope, "source": result.source, "reasons": result.reasons,
        # 2026-12-14 — basis에서 tag·accession이 빠져 있었다. 이 제품의 핵심
        # 주장이 "모든 수치가 원문까지 추적된다"인데, 정작 부채 증감 검증의
        # 근거 숫자만 어느 공시·어느 태그에서 왔는지 화면·PDF에 못 나갔다.
        "basis": [
            {
                "label": b.label, "value": b.value,
                "period_end": b.period_end.isoformat() if b.period_end else None,
                "tag": b.tag, "accession": b.accession,
            }
            for b in result.basis
        ],
        # materiality_applied(허용오차를 실제로 적용했는지)와 flag(데이터 품질
        # 경고)도 계산해 놓고 버리고 있었다 — flag는 constraint_flags와 같은
        # 성격의 경고라 사용자에게 보이는 게 맞다.
        "materiality_applied": result.materiality_applied,
        "flag": (
            {"code": result.flag.code, "severity": result.flag.severity, "message": result.flag.message}
            if result.flag is not None else None
        ),
        "tool_calls": 1, "llm_calls": result.llm_calls, "cost_usd": result.cost_usd,
    }
    label = {"match": "일치", "mismatch": "불일치", "verification_impossible": "검증 불가"}[result.classification]
    update.update(_append_trace(
        state, "verify_roll_forward",
        f"부채 증감 검증[{label}] 비교 범위: {result.debt_scope}"
        + (f" (잔차 ε={result.epsilon:,.1f}, 기초 대비 {result.pct_of_beginning:.1%})" if result.epsilon is not None else ""),
    ))
    return update


def check_constraints(state: CaseState) -> dict:
    constraint_flags = list(state.get("constraint_flags", []))
    update: dict = {"tool_calls_used": state.get("tool_calls_used", 0) + 1}
    balance_sheet_value = state.get("_balance_sheet_value")
    if balance_sheet_value is not None:
        flag = check_measurement_basis(state["_maturity_value"], balance_sheet_value)
        if flag:
            constraint_flags.append(flag.message)
            update.update(_append_trace(state, "check_constraints", flag.message))
    update["constraint_flags"] = constraint_flags
    return update


def route_after_check_constraints(state: CaseState) -> str:
    # sweep_debt_like (Tool #8) only runs when the scope-approval policy
    # includes quasi-debt — matches the plan's own "호출조건: 준부채 정책
    # 포함 시" and keeps every case that doesn't opt in byte-for-byte
    # identical to before this tool existed.
    return "sweep_debt_like" if state.get("include_quasi_debt") else "initial_solve"


_QUASI_DEBT_QUERY = "supplier finance program supply chain finance accounts payable obligation"
_QUASI_DEBT_WINDOW_CHARS = 1500  # BM25 anchor point -> wider slice (roll-forward table sits past the intro paragraph)
_QUASI_DEBT_TOP_K = 3  # Tupperware FY2022 10-K로 실제 확인한 점(2026-12-05): top_k=1이면 "General
# Risk Factors"의 무관한 공급망 서술이 실제 ASU 2022-04 공시 문단(바로 다음 순위)을 근소하게
# 앞질러 근거가 틀린 문단에 붙는다 — RRX에서는 top_k=1로도 올바른 문단이 1위였기 때문에 발견되지
# 않았던, 발행사별 BM25 순위 불안정성 문제. 상위 k개 윈도우를 모두 모아 한 번에 LLM에 넘긴다.


def sweep_debt_like(state: CaseState) -> dict:
    """sweep_debt_like (Tool #8) — starting scope: supply-chain/supplier
    finance programs (ASU 2022-04). Three checks gate inclusion into D, each
    logged regardless of outcome: evidence found at all, not already counted
    in reported debt (overlaps_with_reported_debt), and due within the
    case's 12-month window (due_within_12_months) — only a program passing
    all three gets added to D. Always reports a same-pipeline-point
    before/after comparison when something is actually included.
    """
    adapter = _get_ingestion_adapter(state)
    filing = _filing_ref_from_state(state)
    document_text = adapter.get_filing_text(filing)
    spans = locate_sections(document_text, _QUASI_DEBT_QUERY, top_k=_QUASI_DEBT_TOP_K)

    d_pre = state["d_value"]
    update: dict = {
        "tool_calls_used": state.get("tool_calls_used", 0) + 1,  # locate_sections
        "d_value_pre_quasi_debt": d_pre,
        "quasi_debt_amount": 0.0,
    }

    if not spans:
        update["quasi_debt_status"] = "not_found"
        update.update(_append_trace(state, "sweep_debt_like", "공급망금융 등 준부채 근거 없음 — D 변경 없음"))
        return update

    # 실제 원문으로 확인된 점: "Supplier Finance Program"을 소개하는 서술
    # 문단과, 실제 롤포워드 숫자표("Balance... $41.0 / Plus... $173.0 /
    # Less... $172.0 / Balance... $42.0")가 떨어져 있어 BM25 1개 청크
    # (~200자)에는 숫자표가 아예 안 들어온다 — Korean 파이프라인에서 겪은
    # 것과 같은 종류의 문제. 각 후보 지점부터 더 넓게 슬라이스하고, 상위
    # 후보들을 겹치지 않게 이어붙여 LLM에 한 번에 넘긴다(발행사마다 어느
    # 순위에 실제 문단이 오는지 다를 수 있어 1위만 보지 않음).
    windows: list[tuple[int, int]] = []
    for span in spans:
        start = span.char_offset_start
        end = min(start + _QUASI_DEBT_WINDOW_CHARS, len(document_text))
        if windows and start <= windows[-1][1]:
            windows[-1] = (windows[-1][0], max(windows[-1][1], end))
        else:
            windows.append((start, end))
    quasi_debt_text = "\n...\n".join(document_text[s:e] for s, e in windows)

    content_hash = hashlib.sha256(document_text.encode("utf-8")).hexdigest()
    provenance = list(state.get("provenance", []))
    span_ids: list[str] = []
    issuer_id = _issuer_id_from_state(state)
    for start, end in windows:
        span_id = insert_evidence_span(
            issuer_id=issuer_id, source_system=adapter.source_system, accession_number=filing.id,
            form_type=filing.form_label, filed_at=filing.filed_at, document_path=adapter.document_url(filing),
            content_hash=content_hash, char_offset_start=start,
            char_offset_end=end, text_snippet=document_text[start:end],
            extraction_method="full_text",
        )
        span_ids.append(span_id)
        provenance.append({"span_id": span_id, "description": "준부채 후보(공급망금융) 원문", "accession": filing.id, "source": "full_text"})
    update["provenance"] = provenance

    llm = _get_llm(state)
    fixture_key = (state.get("fixture_plan") or {}).get("quasi_debt")
    extraction, llm_response = extract_quasi_debt(llm, quasi_debt_text, fixture_key=fixture_key)

    update["llm_calls_used"] = state.get("llm_calls_used", 0) + 1
    update["cost_usd_used"] = state.get("cost_usd_used", 0.0) + llm_response.cost_usd
    update["model_id"] = llm_response.model_id
    update["input_tokens"] = state.get("input_tokens", 0) + llm_response.input_tokens
    update["output_tokens"] = state.get("output_tokens", 0) + llm_response.output_tokens

    if extraction.value_status == "unknown" or extraction.outstanding_balance is None:
        update["quasi_debt_status"] = "excluded_unknown_value"
        update.update(_append_trace(
            state, "sweep_debt_like", f"'{extraction.program_name}' 근거는 찾았으나 금액을 특정하지 못함 — D 변경 없음",
            evidence_span_ids=span_ids,
        ))
        return update

    if not value_is_evidenced_in_text(extraction.outstanding_balance, quasi_debt_text):
        # 프롬프트 주입 방어 — graph.py investigate()와 동일 원칙.
        update["quasi_debt_status"] = "excluded_unknown_value"
        update.update(_append_trace(
            state, "sweep_debt_like",
            f"'{extraction.program_name}' 추출값 {extraction.outstanding_balance:,.1f}이 원문 스팬에서 확인되지 않아 거부(프롬프트 주입 의심) — D 변경 없음",
            evidence_span_ids=span_ids,
        ))
        return update

    # 단위 정규화는 **원문 대조(바로 위)를 통과한 다음**에만 한다 — 대조는
    # 원문에 적힌 숫자 그대로("8,097")를 찾는 검사라, 먼저 나누면 "8.097"을
    # 찾게 돼 정상 값이 주입 의심으로 거부된다.
    #
    # 이게 빠져 있어서 FLS가 1,000배로 들어갔다(2026-12-15, D-170). 다른
    # 두 추출 경로(_investigate_one_candidate·investigate)는 처음부터
    # _detect_reporting_unit_divisor를 거치는데 준부채만 원값을 그대로 D에
    # 더하고 있었다 — 화이자처럼 백만 단위로 보고하는 발행사에서는 우연히
    # 맞아떨어져서 드러나지 않았다.
    #
    # local_text(=quasi_debt_text)를 반드시 넘긴다. 하필 Flowserve가
    # _detect_reporting_unit_divisor 주석이 지목해 둔 "표마다 단위가 다른"
    # 문서라, 문서 전체 스캔만 쓰면 천/백만이 둘 다 잡혀 None(미조정)으로
    # 빠진다 — 공급망금융 표 자신의 캡션("in thousands")을 봐야 한다.
    unit_divisor = _detect_reporting_unit_divisor(
        document_text, adapter.market, local_text=quasi_debt_text,
    )
    if unit_divisor is not None and _excerpt_has_explicit_dollar_scale(
        quasi_debt_text, (extraction.program_name,) if extraction.program_name else ()
    ):
        # 창이 최대 3×1500자를 이어붙인 넓은 범위라 name_keywords 없이는
        # 무관한 "$X million"에 오탐한다(NDSN에서 실측) — 프로그램 이름
        # 근처에 배율 문구가 있을 때만 "모델이 이미 환산했다"고 본다.
        unit_divisor = None
    outstanding_balance = extraction.outstanding_balance
    unit_note = ""
    if unit_divisor is not None and unit_divisor != 1.0:
        outstanding_balance = extraction.outstanding_balance / unit_divisor
        unit_note = (f"(원문 단위 선언에 따라 {unit_divisor:,.0f}로 나눠 정규화, "
                     f"원값 {extraction.outstanding_balance:,.1f}) ")

    if extraction.overlaps_with_reported_debt:
        update["quasi_debt_status"] = "excluded_overlap"
        update.update(_append_trace(
            state, "sweep_debt_like",
            f"'{extraction.program_name}' {outstanding_balance:,.1f} {unit_note}확인 — 기존 보고 부채와 중복으로 판단되어 제외(D 변경 없음)",
            evidence_span_ids=span_ids,
        ))
        return update

    if not extraction.due_within_12_months:
        update["quasi_debt_status"] = "excluded_not_due_12mo"
        update.update(_append_trace(
            state, "sweep_debt_like",
            f"'{extraction.program_name}' {outstanding_balance:,.1f} {unit_note}확인 — 12개월 내 지급 의무 아님으로 판단되어 제외(D 변경 없음)",
            evidence_span_ids=span_ids,
        ))
        return update

    # All three gates passed — include in D, and log a same-pipeline-point
    # before/after comparison (unknowns still fully unbounded at this stage,
    # exactly mirroring what initial_solve is about to compute anyway).
    d_post = d_pre + outstanding_balance
    quasi_debt_object = FinancialObject(
        object_type="quasi_debt", issuer_id=state["cik"], as_of=state["as_of"].isoformat(),
        fields=extraction.model_dump(exclude={"value_status", "confidence", "ambiguity", "currency"}),
        currency=extraction.currency, period=state["cash_period_end"].isoformat(),
        value_status=extraction.value_status, confidence=extraction.confidence,
        span_ids=span_ids, extracted_by=llm_response.model_id,
    )
    insert_financial_object(quasi_debt_object)

    unknowns = _unknowns_for(state, [c["name"] for c in state.get("credit_facility_candidates", [])])
    before = solve_bounds(d_value=d_pre, r_known=state["cash_value"], unknowns=unknowns)
    after = solve_bounds(d_value=d_post, r_known=state["cash_value"], unknowns=unknowns)
    update["tool_calls_used"] = update["tool_calls_used"] + 2  # two solve_bounds calls, before/after
    update["quasi_debt_comparison"] = {
        "g_min_before": before.g_min, "g_max_before": before.g_max,
        "verdict_before": classify_verdict(before.g_min, before.g_max, state["tau"]),
        "g_min_after": after.g_min, "g_max_after": after.g_max,
        "verdict_after": classify_verdict(after.g_min, after.g_max, state["tau"]),
    }

    update["quasi_debt_amount"] = outstanding_balance
    update["quasi_debt_status"] = "included"
    update["d_value"] = d_post
    update.update(_append_trace(
        state, "sweep_debt_like",
        f"'{extraction.program_name}' {outstanding_balance:,.1f} {unit_note}포함 — D {d_pre:,.1f} → {d_post:,.1f} "
        f"(범위 G_max {before.g_max:,.1f} → {after.g_max:,.1f}, 판정 {update['quasi_debt_comparison']['verdict_before']} → "
        f"{update['quasi_debt_comparison']['verdict_after']})",
        evidence_span_ids=span_ids,
    ))
    return update


def initial_solve(state: CaseState) -> dict:
    candidates = state.get("credit_facility_candidates", [])
    unknowns = _unknowns_for(state, [c["name"] for c in candidates])
    result = solve_bounds(d_value=state["d_value"], r_known=state["cash_value"], unknowns=unknowns)
    verdict = classify_verdict(result.g_min, result.g_max, state["tau"])
    update = {
        "tool_calls_used": state.get("tool_calls_used", 0) + 1,
        "pre_g_min": result.g_min, "pre_g_max": result.g_max, "pre_verdict": verdict,
        "remaining_candidates": [c["name"] for c in candidates],
        "investigated_names": [],
        "resolved_resources": {},
        "resolved_spans": {},
        "rank_round": 0,
        "falsification_status": "not_run",
        # Provisional — overwritten by recompute() if the path continues past
        # this node; stands as the real reason only when
        # route_after_initial_solve goes straight to finalize_stable.
        "terminal_reason": "verdict_stable",
    }
    desc = (
        f"미확인 자원 {len(candidates)}건(신용시설) 모두 상한 없이 범위 산출 (상한 미설정, 조작 없음)"
        if candidates else "신용시설 후보 없음 — 현금·확정 자원만으로 범위 산출"
    )
    update.update(_append_trace(
        state, "initial_solve", desc, g_min=result.g_min, g_max=result.g_max, verdict=verdict,
    ))
    return update


def route_after_initial_solve(state: CaseState) -> str:
    if state["pre_verdict"] == "undetermined":
        return "rank_unknowns"
    # Confirmed without ever investigating — still subject to one falsification
    # pass, but via recompute() first: that's the only node that writes
    # final_g_min/final_g_max/final_verdict, which falsify_conclusion reads
    # unconditionally. Routing straight to falsify_conclusion here (skipping
    # recompute) left those keys unset and crashed with KeyError the first
    # time a case was confirmed with zero remaining unknowns to investigate.
    return "recompute"


def rank_unknowns(state: CaseState) -> dict:
    round_num = state.get("rank_round", 0) + 1
    remaining = state.get("remaining_candidates", [])
    by_name = _candidates_by_name(state)
    candidates = [by_name[name] for name in remaining]
    llm = _get_llm(state)
    fixture_key = (state.get("fixture_plan") or {}).get(f"rank_{round_num}")
    current_g_min = state.get("final_g_min", state.get("pre_g_min"))
    current_g_max = state.get("final_g_max", state.get("pre_g_max"))

    # 고도화 2단계 — 이번 라운드 후보들의 resource_type에 대한 과거 통계
    # (반전율·평균비용)를 조회해 LLM 프롬프트에 수치로 제시한다. DB 읽기
    # 전용(쓰기 없음)이라 fixture 실행에서도 안전하게 호출 가능 — 설령
    # 실제 케이스가 쌓아둔 이력을 fixture 테스트가 읽어와도, FixtureLLMClient는
    # user 프롬프트 내용을 완전히 무시하므로 테스트 결과에 전혀 영향 없다.
    # resolve_concept_tags()와 동일하게 예산(tool_calls_used)에 포함하지 않는다.
    resource_types = sorted({c["resource_type"] for c in candidates if c.get("resource_type")})
    history_by_resource_type = investigation_history.get_stats_for_resource_types(resource_types)

    # 고도화(2026-12-14) — 아키타입 2단계(유료 이후 — 이 시점엔 이미
    # discover_facilities가 실제 후보 개수를 확정해 뒀다)로 보강하고, 같은
    # 아키타입의 다른 발행사들이 쌓아 온 조사 이력을 참고 지표로 추가한다.
    all_candidates_count = len(state.get("credit_facility_candidates", []))
    archetype = None
    if all_candidates_count > 0:
        archetype, archetype_basis = issuer_archetype.classify_tier2(all_candidates_count)
        upsert_issuer_archetype(
            ticker=state["ticker"], market=_get_ingestion_adapter(state).market,
            archetype=archetype, tier=2, basis=archetype_basis,
        )
    archetype_stats = get_investigation_outcome_stats_by_archetype(archetype) if archetype else None

    selected_name, reason, response = rank_unknowns_call(
        llm, candidates=candidates, g_min=current_g_min, g_max=current_g_max,
        tau=state["tau"], d_value=state["d_value"], cash_value=state["cash_value"],
        history_by_resource_type=history_by_resource_type,
        archetype=archetype, archetype_stats=archetype_stats, fixture_key=fixture_key,
    )

    update = {
        "rank_round": round_num,
        "current_unknown_name": selected_name,
        "current_unknown_reason": reason,
        "tool_calls_used": state.get("tool_calls_used", 0) + 1,
        "llm_calls_used": state.get("llm_calls_used", 0) + 1,
        "cost_usd_used": state.get("cost_usd_used", 0.0) + response.cost_usd,
        "model_id": response.model_id,
        "input_tokens": state.get("input_tokens", 0) + response.input_tokens,
        "output_tokens": state.get("output_tokens", 0) + response.output_tokens,
        # Provisional — overwritten by investigate()/recompute() if the path
        # continues; stands as the real reason only if route_after_rank_unknowns
        # finds the budget already exceeded.
        "terminal_reason": "budget_exhausted",
        # 고도화 2단계 — 이번 라운드 시작 전 누적값 스냅샷(이 호출 자신의
        # +1이 반영되기 전). recompute()/_fail_investigation()가 "이번
        # 라운드에만 쓴 비용"을 계산하는 기준값.
        "round_start_tool_calls_used": state.get("tool_calls_used", 0),
        "round_start_llm_calls_used": state.get("llm_calls_used", 0),
        "round_start_cost_usd_used": state.get("cost_usd_used", 0.0),
    }
    label = by_name[selected_name]["label"]
    update.update(_append_trace(state, "rank_unknowns", f"[라운드 {round_num}] '{label}' 선택 — {reason}"))
    return update


def route_after_rank_unknowns(state: CaseState) -> str:
    # tool_calls_used/llm_calls_used already include rank_unknowns' own call.
    return "finalize_budget_exhausted" if _budget_exceeded(state) else "investigate"


def investigate(state: CaseState) -> dict:
    name = state["current_unknown_name"]
    candidate = _candidates_by_name(state)[name]
    adapter = _get_ingestion_adapter(state)
    filing = _filing_ref_from_state(state)
    document_text = adapter.get_filing_text(filing)
    content_hash = hashlib.sha256(document_text.encode("utf-8")).hexdigest()

    is_curated = _issuer_id_from_state(state) in _CURATED_CANDIDATES_BY_ISSUER
    if is_curated:
        # RRX의 기존 검증된 경로 — 동작을 전혀 바꾸지 않는다(같은 top_k=1,
        # 같은 단일 질의, 같은 비용·trace). 아래 "else"가 새 발행사
        # 공통 경로(블라인드 파일럿으로 검색 누락을 발견한 지점)다.
        spans = locate_sections(document_text, candidate["query"], top_k=1)
        windows = [(s.char_offset_start, s.char_offset_end) for s in spans]
        window_text = spans[0].text if spans else ""
    else:
        # 새 발행사 공통 경로 — NDSN·ROP 블라인드 파일럿으로 실제 확인된
        # 검색 누락(시설명 질의 top_k=1 하나로는 MD&A 요약 문장과 신용
        # 계약 주석 중 한쪽만 찾아 가용액을 놓침, 또는 증액 개정처럼
        # 같은 문단 안에서도 여러 금액이 뒤섞여 top_k=1 창이 일부만
        # 잘라옴)을 고친다 — 시설명 질의와 유동성(MD&A) 질의 둘 다로
        # 찾아 창을 넓게 합친다. 특정 티커 전용 분기가 아니라 "고정
        # 목록이 없는 모든 발행사"에 공통 적용되는 규칙이다.
        facility_spans = locate_sections(document_text, candidate["query"], top_k=_INVESTIGATE_GENERIC_TOP_K)
        liquidity_spans = locate_sections(document_text, _INVESTIGATE_LIQUIDITY_QUERY[adapter.market], top_k=_INVESTIGATE_GENERIC_TOP_K)
        spans = sorted(facility_spans + liquidity_spans, key=lambda s: s.char_offset_start)
        window_text, windows = _stitch_windows(document_text, spans, _INVESTIGATE_WINDOW_CHARS)

    investigated = list(state.get("investigated_names", []))
    investigated.append(name)
    remaining = [n for n in state.get("remaining_candidates", []) if n != name]

    update: dict = {
        "tool_calls_used": state.get("tool_calls_used", 0) + 1,  # locate_sections (1~2회를 1 Tool 호출로 집계)
        "investigated_names": investigated,
        "remaining_candidates": remaining,
    }

    if not spans:
        return _fail_investigation(state, update, "검색 누락", f"'{candidate['label']}' 원문에서 가용액 관련 구간을 찾지 못함")

    span_ids: list[str] = []
    provenance = list(state.get("provenance", []))
    issuer_id = _issuer_id_from_state(state)
    for start, end in windows:
        span_id = insert_evidence_span(
            issuer_id=issuer_id, source_system=adapter.source_system, accession_number=filing.id,
            form_type=filing.form_label, filed_at=filing.filed_at, document_path=adapter.document_url(filing),
            content_hash=content_hash, char_offset_start=start,
            char_offset_end=end, text_snippet=document_text[start:end],
            extraction_method="full_text",
        )
        span_ids.append(span_id)
        provenance.append({"span_id": span_id, "description": f"{candidate['label']} 가용액 (원문)", "accession": filing.id, "source": "full_text"})
    update["provenance"] = provenance

    # 코드 regex 빠른경로(현재는 한국 원화대출한도만, adapter.try_structured_
    # table_parse 참고) — 성공하면 LLM을 전혀 부르지 않고 끝낸다. 이 경로는
    # 모델이 숫자를 보지도 않으므로, 아래 LLM 환각 방어 가드(value_is_
    # evidenced_in_text/facility_identity_plausible/단위 정규화 — 전부 "모델이
    # 숫자를 지어냈을 수 있다"는 전제)는 적용 대상이 아니다(사용자 지침과
    # 동일한 원칙: 코드가 계산한 값은 코드가 계산했다는 것 자체가 근거).
    structured = adapter.try_structured_table_parse(window_text)
    if structured is not None:
        committed_amount, available_amount = structured
        resolved_spans = dict(state.get("resolved_spans", {}))
        resolved_spans[name] = span_ids[0]
        resolved_sources = dict(state.get("resolved_resource_sources", {}))
        resolved_sources[name] = {
            "accession": filing.id, "as_of": filing.filed_at.isoformat(),
            "period_end": state["cash_period_end"].isoformat(), "primary_document": filing.raw.get("primary_document", ""),
        }
        resolved_resources = dict(state.get("resolved_resources", {}))
        resolved_resources[name] = available_amount
        facility_object = FinancialObject(
            object_type="credit_facility", issuer_id=issuer_id, as_of=state["as_of"].isoformat(),
            fields={"facility_name": candidate["label"], "committed_amount": committed_amount, "available_amount": available_amount},
            currency="KRW", period=state["cash_period_end"].isoformat(),
            value_status="disclosed", confidence=0.95,
            span_ids=span_ids, extracted_by="code:regex_row_parse",
        )
        insert_financial_object(facility_object)
        update["resolved_spans"] = resolved_spans
        update["resolved_resource_sources"] = resolved_sources
        update["resolved_resources"] = resolved_resources
        update["ready_for_recompute"] = True
        update.update(_append_trace(
            state, "investigate",
            f"[근거검증 통과·코드 계산] '{candidate['label']}' 원문 표를 정규식으로 직접 파싱해 가용액 "
            f"{available_amount:,.1f} 확인(약정한도 {committed_amount:,.1f}, 신뢰도 0.95, LLM 호출 없음)",
            evidence_span_ids=span_ids,
        ))
        return update

    name_keywords = candidate.get("name_keywords", ()) or (candidate["label"],)
    other_labels = tuple(c["label"] for n, c in _candidates_by_name(state).items() if n != name)
    if _excerpt_states_facility_terminated(window_text, candidate["label"], other_labels):
        # 원문이 이 시설의 상환/종료를 명시했다 — 금액을 추출하려고도
        # 하지 않는다(LLM 호출 비용도 아낌). discover_facilities의 프롬프트
        # 지시가 이 후보를 걸러내지 못했을 때의 코드 레벨 백스톱.
        return _fail_investigation(
            state, update, "시설 상환·종료 확인됨",
            f"'{candidate['label']}' 원문에 상환/종료가 명시돼 더 이상 가용 자원이 아님 — 미확인으로 유지",
            span_ids,
        )

    llm = _get_llm(state)
    fixture_key = (state.get("fixture_plan") or {}).get(f"extract_{name}")
    # 조사 대상 시설명을 추출 호출에 명시 — Nordson 블라인드 파일럿에서 실제로
    # 발견된 버그(위 facility_identity_plausible 주석 참고): 같은 신용계약 안에
    # 여러 하위 시설(Term Loan + Revolving)이 섞인 창을 주면, 어느 시설을
    # 찾는지 모르는 모델이 둘을 합친 금액(구 총액 - 두 시설 인출액 합)을
    # 돌려줄 수 있다. name_keywords(이미 짧은 이름 조각으로 한정된 필드)만
    # 넘겨 원문 전체를 또 모델에 노출하지 않는다.
    target_facility_hint = ", ".join(name_keywords) if name_keywords else None
    extraction, llm_response = extract_credit_facility(
        llm, window_text, fixture_key=fixture_key, target_facility_hint=target_facility_hint,
    )

    update["llm_calls_used"] = state.get("llm_calls_used", 0) + 1
    update["cost_usd_used"] = state.get("cost_usd_used", 0.0) + llm_response.cost_usd
    update["model_id"] = llm_response.model_id
    update["input_tokens"] = state.get("input_tokens", 0) + llm_response.input_tokens
    update["output_tokens"] = state.get("output_tokens", 0) + llm_response.output_tokens

    if extraction.value_status == "unknown" or extraction.available_amount is None:
        # 2026-12-14 — 가용액은 못 특정했어도 **약정한도**를 찾았다면 그걸
        # 버리지 않고 이 자원의 상한으로 남긴다. 가용액은 정의상 약정한도를
        # 넘을 수 없으므로 이건 가정이 아니라 공시를 읽는 것이다.
        #
        # 왜 필요한가(실측): 지금까지 모든 호출부가 UnknownVar(upper=None)을
        # 넘겨서, 미확인 자원이 하나라도 있으면 G_min = -inf가 됐다. 그런데
        # classify_verdict는 `g_min > tau`일 때만 부족확정을 낸다 — 즉
        # **미확인이 남아 있는 한 부족확정이 구조적으로 불가능**했다.
        # 저장된 부족확정 3건이 전부 미확인 0건인 것이 그 증거다. 충족확정은
        # g_max(확정 자원만으로 계산)로 조기에 나는데 부족확정만 모든 후보를
        # 소진해야 가능한, 신용위험 도구로서 방향이 거꾸로인 비대칭이었다.
        #
        # 한도를 상한으로 쓰면 "공시된 모든 한도를 끝까지 당겨 써도 여전히
        # 모자란다"는 추론이 가능해진다 — 이건 근거 있는 강한 결론이다.
        # 기존 가드를 전부 통과했을 때만 인정한다(원문 리터럴·시설 동일성·
        # 단위 정규화·스케일) — 추출 성공 경로와 같은 기준.
        bound = _disclosed_upper_bound_from_failed_extraction(
            state, extraction, candidate=candidate, window_text=window_text,
            document_text=document_text, adapter=adapter, is_curated=is_curated,
        )
        detail = f"'{candidate['label']}' 조사했으나 가용액을 특정하지 못함(value_status=unknown)"
        if bound is not None:
            bounds = dict(state.get("candidate_upper_bounds", {}))
            bounds[name] = bound
            update["candidate_upper_bounds"] = bounds
            detail += f" — 다만 약정한도 {bound:,.1f}는 공시로 확인돼 이 자원의 상한으로 반영(가용액 ≤ 한도)"
        return _fail_investigation(state, update, "추출 실패", detail, span_ids)

    if not value_is_evidenced_in_text(extraction.available_amount, window_text):
        # 프롬프트 주입 방어: 모델이 값을 반환했어도 그 숫자가 원문 스팬에
        # 실제로 없으면 신뢰하지 않는다 — 근거 소진과 동일하게 처리(Ledger/
        # solver로 넘어가지 않음, 조용히 거부하지 않고 사유를 남김).
        return _fail_investigation(
            state, update, "근거검증 탈락: 프롬프트 주입 의심",
            f"'{candidate['label']}' 추출값 {extraction.available_amount:,.1f}이 원문 스팬에서 확인되지 않아 거부",
            span_ids,
        )

    if not facility_identity_plausible(
        extraction.facility_name, extraction.currency,
        # 고도화 5단계(2026-12-13) — 하드코딩된 "USD"는 한국 비큐레이션
        # 발행사의 추출 결과(currency="KRW")를 전부 "시설 불일치"로
        # 거부시켰다(실측 확인). adapter.market으로 분기.
        expected_currency="KRW" if adapter.market == "kr-dart" else "USD", name_keywords=candidate.get("name_keywords", ()),
    ):
        # 금액이 원문에 실재해도(위 가드 통과) 시설 자체가 다를 수 있다 —
        # 국도화학에서 실제로 발견된 버그(다른 약정을 집어 옴)의 일반화.
        # 한 문장에 두 시설이 같이 나오면 모델이 엉뚱한 쪽을 돌려줄 수
        # 있음을 replay_8k.py의 실제 사례로도 확인했다.
        return _fail_investigation(
            state, update, "근거검증 탈락: 시설 불일치",
            f"추출된 약정('{extraction.facility_name}', 통화 {extraction.currency})이 추적 대상"
            f"('{candidate['label']}')과 다른 시설로 판단해 거부 — 통화·시설명 불일치",
            span_ids,
        )

    # 단위(천/백만) 정규화 — 원문의 명시적 단위 선언(예: "...are expressed
    # in thousands", 한국은 "원화단위 : 천원...")이 있을 때만 적용한다(금액
    # 크기 추정 아님, 사용자 명시 요청). 선언이 없으면 원값 그대로 두고,
    # 아래 스케일 가드가 명백히 잘못된 값만 최종적으로 걸러낸다.
    #
    # 여전히 남아있는 한계(고도화 4단계 Phase B, 2026-12-12 — 5단계에서도
    # 의도적으로 그대로 둠): is_curated=True에서 unit_divisor를 강제로
    # None으로 두는 건 "LLM이 이미 D·현금과 같은 단위(백만 단위)로 값을
    # 돌려준다"는 RRX 큐레이션 경로의 기존 가정(같은 비용·trace 보장 —
    # 건드리지 않음)이다. 국도화학처럼 큐레이션된 한국 발행사가 LLM
    # 폴백으로 내려가면(= try_structured_table_parse 실패) 이 가정이 깨져
    # 값이 1000배 그대로 쓰일 수 있다 — 다만 국도화학 실제 문서는 늘
    # regex가 성공해 이 경로에 실제로 도달하지 않는다. 아래 market 전달은
    # is_curated=False(비큐레이션 새 발행사) 분기만 고친다 — 고도화 5단계
    # 실증(4-4)이 바로 이 분기를 탄다.
    unit_divisor = None if is_curated else _detect_reporting_unit_divisor(document_text, adapter.market, local_text=window_text)
    if unit_divisor is not None and _excerpt_has_explicit_dollar_scale(
        window_text, candidate.get("name_keywords", ()) or (candidate["label"],)
    ):
        unit_divisor = None  # 이 시설 자신의 근처에 이미 배율 근거가 있어 모델이 선반영했을 가능성 — 이중 변환 방지
    available_amount = extraction.available_amount
    unit_note = ""
    if unit_divisor is not None and unit_divisor != 1.0:
        available_amount = extraction.available_amount / unit_divisor
        unit_note = f"(원문 단위 선언에 따라 {unit_divisor:,.0f}로 나눠 정규화, 원값 {extraction.available_amount:,.1f}) "
    available_amount, billion_note = _correct_bare_billion_passthrough(
        available_amount, window_text, candidate.get("name_keywords", ()) or (candidate["label"],)
    )
    unit_note += billion_note

    if not _facility_value_scale_plausible(available_amount, state["d_value"], state["cash_value"]):
        return _fail_investigation(
            state, update, "근거검증 탈락: 단위 불일치",
            f"'{candidate['label']}' 추출값 {available_amount:,.1f} {unit_note}이 "
            f"D({state['d_value']:,.1f})·현금({state['cash_value']:,.1f})과 스케일이 맞지 않아 거부 — 미확인으로 유지",
            span_ids,
        )

    # 해석 분기(MILP) — ambiguity.is_ambiguous=true이고 "모든" 분기에
    # 수치화된 resolved_value가 있으면(= 어느 쪽이 맞는지는 모르지만 둘 다
    # 구체적 숫자로 제시됨), 점값 하나로 뭉개지 않고 그대로 분기로 남긴다.
    # 실제 RRX 2025 Q3 10-Q에서 확인된 real ambiguity(committed_amount를
    # 두 시설에 어떻게 나눌지)는 분기 양쪽 모두 resolved_value=null이라(=
    # 모델 스스로 "수치화 불가"로 정직하게 답함) 이 분기를 안 탄다 — 그
    # 경우는 기존처럼 점값(available_amount)만 그대로 쓴다. 숫자가 있는
    # 분기만 대상으로 하므로 기존 동작은 전혀 바뀌지 않는다(하위호환).
    branch_group: BranchGroup | None = None
    numeric_branches = [b for b in extraction.ambiguity.branches if isinstance(b.resolved_value, (int, float))]
    if extraction.ambiguity.is_ambiguous and len(numeric_branches) >= 2 and len(numeric_branches) == len(extraction.ambiguity.branches):
        normalized: list[InterpretationBranch] = []
        all_plausible = True
        for b in numeric_branches:
            branch_value = float(b.resolved_value)
            if unit_divisor is not None and unit_divisor != 1.0:
                branch_value = branch_value / unit_divisor
            branch_value, _ = _correct_bare_billion_passthrough(
                branch_value, window_text, candidate.get("name_keywords", ()) or (candidate["label"],)
            )
            if not _facility_value_scale_plausible(branch_value, state["d_value"], state["cash_value"]):
                all_plausible = False  # 분기 중 하나라도 스케일이 안 맞으면 보수적으로 전체를 점값 경로로 되돌린다
                break
            normalized.append(InterpretationBranch(branch_id=b.branch_id, resolved_value=branch_value))
        if all_plausible:
            branch_group = BranchGroup(name=name, branches=normalized)

    # 고도화 3단계(2026-12-11) — 신뢰도 인식 추출 + 2차 교차검증. 해석
    # 분기(branch_group)로 이미 처리된 경우는 건너뛴다 — 그 경로는 "둘 다
    # 구체적 숫자로 제시됐지만 어느 쪽이 맞는지 모른다"는 걸 이미 정직하게
    # 반영한 별도 신호라, 단일값 경로의 "틀린 걸 하나 골랐다"는 오류와는
    # 다른 문제다.
    cross_check_status = "not_run"
    if branch_group is None:
        other_candidates = [c for c in state.get("credit_facility_candidates", []) if c.get("name") != name]
        resource_type = candidate.get("resource_type")
        history = cross_check_history.get_disagreement_stats_for_resource_types(
            [resource_type] if resource_type else []
        )
        should_check, trigger_reason = cross_check_history.should_cross_check(
            confidence=extraction.confidence, resource_type=resource_type, window_text=window_text,
            other_candidates=other_candidates, history_by_resource_type=history,
            force=state.get("is_first_real_run", False),
        )
        if should_check:
            cc_llm = _get_llm(state)
            cc_fixture_key = (state.get("fixture_plan") or {}).get(f"cross_check_{name}")
            cc_result, cc_response = verify_extraction(
                cc_llm, span_text=window_text, target_label=candidate["label"],
                field_description="가용(미인출) 금액", candidate_value=available_amount,
                fixture_key=cc_fixture_key,
            )
            update["llm_calls_used"] = update.get("llm_calls_used", state.get("llm_calls_used", 0)) + 1
            update["cost_usd_used"] = update.get("cost_usd_used", state.get("cost_usd_used", 0.0)) + cc_response.cost_usd
            _record_cross_check_outcome(
                state, candidate, trigger_reason=trigger_reason, candidate_value=available_amount,
                confidence=extraction.confidence, cc_result=cc_result, cc_response=cc_response,
            )
            # 2026-12-14 검토 메모 — "재검증이 불일치라면서 후보와 같은 숫자를
            # 제안하면 사실상 동의한 것"으로 보고 통과시키려 했으나 **되돌렸다**.
            # corrected_value의 의미가 그렇게 고정돼 있지 않기 때문이다:
            # synthetic_cross_check_disagree fixture는 corrected_value=850.0을
            # "그 850은 **다른 시설**(Term Facility)의 금액"이라는 뜻으로 쓴다 —
            # 숫자가 같아도 "이 시설의 값으로 맞다"는 의미가 아니다. 그대로
            # 통과시키면 다른 시설의 금액을 이 자원의 확정값으로 받아들이게
            # 되어, 잘못된 확정을 막는다는 이 가드의 목적 자체가 무너진다.
            # (회귀 테스트 test_cross_check_disagreement_routes_to_draft_dd_question
            #  이 이 실수를 실제로 잡아냈다.)
            if not cc_result.agrees_with_candidate:
                corrected_note = (
                    f" (제안값 {cc_result.corrected_value:,.1f})" if cc_result.corrected_value is not None else ""
                )
                # 2026-12-14 — 거부하더라도 **약정한도는 버리지 않는다**.
                # 불일치 사유를 전수 확인한 결과 대부분이 "그건 약정한도지
                # 가용액이 아니다"였다 — 즉 한도 자체는 정확히 파악된 상태인데
                # 통째로 버리고 있었다. 가용액 ≤ 약정한도이므로 이 자원의
                # 상한으로 남겨 두면 범위를 좁힐 수 있다(value_status=unknown
                # 분기에 이미 있는 것과 같은 처리).
                bound = _disclosed_upper_bound_from_failed_extraction(
                    state, extraction, candidate=candidate, window_text=window_text,
                    document_text=document_text, adapter=adapter, is_curated=is_curated,
                )
                detail = (
                    f"'{candidate['label']}' 추출값 {available_amount:,.1f}에 대한 독립 재검증 불일치"
                    f"{corrected_note} — {cc_result.reason} — 미확인으로 유지"
                )
                if bound is not None:
                    bounds = dict(state.get("candidate_upper_bounds", {}))
                    bounds[name] = bound
                    update["candidate_upper_bounds"] = bounds
                    detail += f" (다만 약정한도 {bound:,.1f}는 공시로 확인돼 상한으로 반영)"
                return _fail_investigation(
                    state, update, "근거검증 탈락: 교차검증 불일치", detail, span_ids,
                )
            cross_check_status = "agree"

    facility_object = FinancialObject(
        object_type="credit_facility", issuer_id=state["cik"], as_of=state["as_of"].isoformat(),
        fields={**extraction.model_dump(exclude={"value_status", "confidence", "ambiguity", "currency", "available_amount"}),
                "available_amount": available_amount, "available_amount_raw": extraction.available_amount,
                "reporting_unit_divisor": unit_divisor},
        currency=extraction.currency, period=state["cash_period_end"].isoformat(),
        value_status=extraction.value_status, confidence=extraction.confidence,
        span_ids=span_ids, extracted_by=llm_response.model_id,
        interpretation_branches=list(extraction.ambiguity.branches),
        cross_check_status=cross_check_status,
    )
    insert_financial_object(facility_object)

    resolved_spans = dict(state.get("resolved_spans", {}))
    resolved_spans[name] = span_ids[0]
    resolved_sources = dict(state.get("resolved_resource_sources", {}))
    resolved_sources[name] = {
        # filing_accession/filing_primary_document(상태 직접 인덱싱)은 EDGAR
        # 전용 하위호환 필드라 DART 케이스엔 아예 없다(KeyError) — filing_ref
        # 는 모든 시장에서 ingest()가 항상 채우므로 여기서 다시 꺼낸다
        # (고도화 4단계 Phase B 실측으로 발견한 버그, 2026-12-12).
        "accession": filing.id, "as_of": filing.filed_at.isoformat(),
        # 수치 기준일(기업이 보고하는 결산/보고 기간) — 접수일(as_of)과는 별개.
        # 원 필링과 같은 필링이므로 cash_period_end를 그대로 재사용(새 조회 없음).
        "period_end": state["cash_period_end"].isoformat(), "primary_document": filing.raw.get("primary_document", ""),
    }
    update["resolved_spans"] = resolved_spans
    update["resolved_resource_sources"] = resolved_sources
    update["ready_for_recompute"] = True

    if branch_group is not None:
        resolved_branch_groups = dict(state.get("resolved_branch_groups", {}))
        resolved_branch_groups[name] = {
            "name": branch_group.name,
            "branches": [{"branch_id": b.branch_id, "resolved_value": b.resolved_value} for b in branch_group.branches],
        }
        update["resolved_branch_groups"] = resolved_branch_groups
        branch_desc = " / ".join(f"{b.branch_id}={b.resolved_value:,.1f}" for b in branch_group.branches)
        update.update(_append_trace(
            state, "investigate",
            f"[근거검증 통과·해석 분기] '{candidate['label']}' 원문 해석이 갈려({branch_desc}) 점값으로 확정하지 않고 "
            f"범위에 분기로 반영(신뢰도 {extraction.confidence})",
            evidence_span_ids=span_ids,
        ))
    else:
        resolved_resources = dict(state.get("resolved_resources", {}))
        resolved_resources[name] = available_amount
        update["resolved_resources"] = resolved_resources
        update.update(_append_trace(
            state, "investigate",
            f"[근거검증 통과] '{candidate['label']}' 원문 근거로 가용액 {available_amount:,.1f} {unit_note}확인 (신뢰도 {extraction.confidence})",
            evidence_span_ids=span_ids,
        ))
    return update


def route_after_investigate(state: CaseState) -> str:
    if state.get("ready_for_recompute"):
        return "recompute"
    # _fail_investigation이 이미 결정해 둔 경로 — 남은 후보가 있고 예산도
    # 남아 있으면 "rank_unknowns"(다음 후보 조사), 아니면 "draft_dd_question"
    # (모든 후보 확인 완료 또는 예산 소진). 기본값은 기존 동작과 동일하게
    # draft_dd_question(이 필드가 없는 과거 fixture/테스트 상태 대비).
    return state.get("_route_after_investigate", "draft_dd_question")


def draft_dd_question_node(state: CaseState) -> dict:
    """draft_dd_questions (Tool #10) — public evidence is exhausted for
    `current_unknown_name` while the verdict is still undetermined. The
    breakeven threshold is always computed here by registered arithmetic
    (compute_breakeven); the LLM, if reachable, only phrases the question
    text and answer implications around that number — it never derives the
    threshold itself. If it isn't reachable (budget) or fails, a
    deterministic template still delivers a complete, usable question.
    """
    name = state["current_unknown_name"]
    by_name = _candidates_by_name(state)
    candidate = by_name[name]
    resolved = _resolved_including_branch_groups_conservative(state)
    sources = state.get("resolved_resource_sources", {})
    other_remaining = [n for n in state.get("remaining_candidates", []) if n != name]
    other_labels = [by_name[n]["label"] for n in other_remaining]

    update: dict = {"tool_calls_used": state.get("tool_calls_used", 0) + 1}

    # Basis: every figure the breakeven calc actually used, each with its OWN
    # as_of/accession — this is what makes a mixed-date breakeven honest
    # rather than silently blending snapshots (사용자 요청: 기준일 표시).
    # "as_of" here means "the filing this figure was read from was received
    # on this date" — the same convention used in resolved_resource_sources
    # (investigate()/falsify_conclusion()), so every entry is comparable:
    # D/cash always trace to the case's original filing; a resolved resource
    # traces to whichever filing most recently supplied it (the original one,
    # or a later one if falsify_conclusion corrected it).
    filing_filed_at = state.get("filing_filed_at")
    basis = [
        {
            "figure": "D (12개월 내 상환 의무)", "value": state.get("d_value"),
            "as_of": filing_filed_at.isoformat() if filing_filed_at else None,
            "accession": state.get("filing_accession"),
        },
        {
            "figure": "현금성 자산", "value": state.get("cash_value"),
            "as_of": filing_filed_at.isoformat() if filing_filed_at else None,
            "accession": state.get("filing_accession"),
        },
    ]
    for rname, rvalue in resolved.items():
        src = sources.get(rname, {})
        basis.append({
            "figure": by_name[rname]["label"], "value": rvalue,
            "as_of": src.get("as_of"), "accession": src.get("accession"),
        })

    breakeven = compute_breakeven(state.get("d_value"), state.get("cash_value"), resolved, state["tau"])

    if breakeven is None:
        update["dd_question"] = {
            "computable": False, "decisive_variable": name, "decisive_variable_label": candidate["label"],
            "required_data": [candidate["required_data"], "D(12개월 상환 의무)·현금성 자산 수치 확정 필요"],
            "basis": basis,
        }
        update.update(_append_trace(
            state, "draft_dd_question", f"'{candidate['label']}' 기준 손익분기 계산 불가 — 확인할 항목만 제시",
        ))
        return update

    if _budget_exceeded(state):
        # Only the budget gate falls back silently — an LLM/fixture failure
        # when we DO attempt the call should surface loudly, same as every
        # other LLM-calling node in this graph (extract_objects, rank_unknowns).
        question_text, if_yes, if_no = _template_fallback(candidate["label"], breakeven, other_labels)
    else:
        fixture_key = (state.get("fixture_plan") or {}).get("dd_question")
        question_text, if_yes, if_no, llm_response = draft_dd_question(
            _get_llm(state), candidate_label=candidate["label"], candidate_description=candidate["description"],
            # 2026-12-11 — 여기만 "USD"가 박혀 있었다. 같은 파일의 다른
            # 호출부는 전부 market으로 갈라 쓰는데(ingest·investigate 등)
            # 이 노드만 빠져서, 한국 발행사 실사 질의가 "… USD 이상입니까?"로
            # 생성됐다. 근거 표에서 똑같은 결함을 이미 한 번 고쳤었다
            # (analysis-common.js: kr-dart면 KRW/백만원) — 한 종류를 한
            # 화면에서만 고친 사례가 또 나온 것이다.
            breakeven_value=breakeven,
            currency="KRW" if state.get("market") == "kr-dart" else "USD",
            other_unresolved_labels=other_labels, fixture_key=fixture_key,
        )
        update["llm_calls_used"] = state.get("llm_calls_used", 0) + 1
        update["cost_usd_used"] = state.get("cost_usd_used", 0.0) + llm_response.cost_usd
        update["model_id"] = llm_response.model_id
        update["input_tokens"] = state.get("input_tokens", 0) + llm_response.input_tokens
        update["output_tokens"] = state.get("output_tokens", 0) + llm_response.output_tokens

    update["dd_question"] = {
        "computable": True, "decisive_variable": name, "decisive_variable_label": candidate["label"],
        "question_text": question_text, "breakeven_value": breakeven, "if_yes": if_yes, "if_no": if_no,
        "required_data": [candidate["required_data"]], "basis": basis,
    }
    update.update(_append_trace(
        state, "draft_dd_question",
        f"'{candidate['label']}' 손익분기값 {breakeven:,.1f} 산출 — 실사 질의 1건 작성: {question_text}",
    ))
    return update


def recompute(state: CaseState) -> dict:
    resolved = state.get("resolved_resources", {})
    remaining = state.get("remaining_candidates", [])
    by_name = _candidates_by_name(state)
    branch_groups_raw = state.get("resolved_branch_groups", {})
    branch_groups = [
        BranchGroup(
            name=g["name"],
            branches=[InterpretationBranch(b["branch_id"], b["resolved_value"]) for b in g["branches"]],
        )
        for g in branch_groups_raw.values()
    ] or None
    decision = decide_continue_investigation(
        state["d_value"], state["cash_value"], resolved, remaining, state["tau"],
        remaining_labels={n: by_name[n]["label"] for n in remaining},
        resolved_branch_groups=branch_groups,
    )

    update = {
        "tool_calls_used": state.get("tool_calls_used", 0) + 1,
        "final_g_min": decision.g_min, "final_g_max": decision.g_max, "final_verdict": decision.verdict,
    }

    resolved_count, total_count = len(resolved), len(state.get("credit_facility_candidates", []))
    desc = f"{resolved_count}/{total_count}개 자원 반영 후 재계산 — {decision.reason}"
    update.update(_append_trace(
        state, "recompute", desc, g_min=decision.g_min, g_max=decision.g_max, verdict=decision.verdict,
    ))

    # 고도화 2단계 — verdict_before는 이번 update가 반영되기 "전" 값(=이번
    # 라운드 진입 시점의 판정)이어야 하므로 update가 아니라 state에서 읽는다.
    verdict_before = state.get("final_verdict", state.get("pre_verdict"))
    _record_investigation_round_outcome(
        state, update, outcome="resolved",
        flipped_verdict=(verdict_before != decision.verdict), verdict_after=decision.verdict,
    )

    if decision.verdict != "undetermined" or not remaining:
        update["terminal_reason"] = "verdict_stable"
    else:
        # Provisional — overwritten by the next rank_unknowns/investigate
        # round if route_after_recompute loops back; stands as the real
        # reason only if the budget is already exhausted.
        update["terminal_reason"] = "budget_exhausted"
    return update


# 연속 추출 실패 조기 중단(2026-12-14). 후보 수 기반 예산 확장과 **짝으로**
# 넣는다 — 예산을 늘리면 "확정은 못 하면서 라운드만 더 도는" 경우에 비용이
# 그만큼 더 나가기 때문이다. 실측(후성 093370): 21라운드 중 20라운드가
# 근거검증 탈락(교차검증 불일치 10·시설 불일치 7·주입 의심 3)이었고
# 확정은 0건인데 $1.56을 썼다. 한 번도 확정하지 못한 채 이만큼 연속으로
# 실패하면, 남은 후보도 같은 이유로 실패할 가능성이 높다 — 추측으로 채우는
# 게 아니라 "공개 근거로는 확정 불가"라는 같은 결론에 더 싸게 도달한다.
_MAX_CONSECUTIVE_INVESTIGATION_FAILURES = 6


def _consecutive_investigation_failures(state: CaseState) -> int:
    streak = 0
    for event in reversed(state.get("trace", []) or []):
        if event.get("stage") != "investigate":
            continue
        if "근거검증 통과" in (event.get("description") or ""):
            break
        streak += 1
    return streak


def route_after_recompute(state: CaseState) -> str:
    if state["final_verdict"] == "undetermined" and state.get("remaining_candidates"):
        if _budget_exceeded(state):
            return "finalize_budget_exhausted"
        if _consecutive_investigation_failures(state) >= _MAX_CONSECUTIVE_INVESTIGATION_FAILURES:
            return "finalize_budget_exhausted"  # 같은 종료 경로 재사용(새 상태값 안 만듦)
        return "rank_unknowns"
    # Confirmed (or no candidates left). Falsify exactly once per case — if
    # this is a re-arrival after falsify_conclusion already ran once (e.g. a
    # reversal sent the verdict back to undetermined and the loop re-confirmed
    # it), go straight to finalize instead of falsifying again.
    if state.get("falsification_status", "not_run") == "not_run":
        return "falsify_conclusion"
    return "finalize_stable"


def _apply_falsify_reduction(
    state: "CaseState", update: dict, *, candidate: "FilingRef", target_name: str, original_value: float,
    new_value: float, tentative_verdict: str, tentative_g_min: float | None, tentative_g_max: float | None,
    span_id: str, note: str = "",
) -> dict:
    """falsify_conclusion이 '가용액이 줄었다'는 반증을 실제로 반영할 때
    쓰는 공통 꼬리 — LLM 추출 경로(미국)와 코드 regex 경로(한국, 고도화
    4단계 Phase B) 둘 다 같은 모양(resolved_resources 덮어쓰기 →
    solve_bounds 재계산 → 판정 유지/반전 판단)이라 분기 전엔 LLM 경로
    하나에만 있던 이 블록을 공통화했다(2026-12-12)."""
    resolved_resources = dict(state.get("resolved_resources", {}))
    resolved_resources[target_name] = new_value
    # Overwrite the provenance too — this resolved figure now traces to the
    # LATER filing just checked, not the original case filing. This is what
    # lets dd_question later show mixed as_of dates honestly if a subsequent
    # DD question ends up built on top of this corrected figure.
    resolved_sources = dict(state.get("resolved_resource_sources", {}))
    resolved_sources[target_name] = {
        "accession": candidate.id, "as_of": candidate.filed_at.isoformat(),
        # 후속 공시 자신의 보고 기간(예: 2026-09-30) — 접수일(as_of)과는
        # 다른 날짜. 제출목록의 reportDate를 그대로 사용(추가 조회 없음).
        "period_end": (candidate.report_date or candidate.filed_at).isoformat(),
        "primary_document": candidate.raw.get("primary_document", ""),
    }
    remaining = state.get("remaining_candidates", [])
    r_known = state["cash_value"] + sum(resolved_resources.values())
    unresolved_unknowns = _unknowns_for(state, remaining)
    result = solve_bounds(d_value=state["d_value"], r_known=r_known, unknowns=unresolved_unknowns)
    new_verdict = classify_verdict(result.g_min, result.g_max, state["tau"])

    update["resolved_resources"] = resolved_resources
    update["resolved_resource_sources"] = resolved_sources
    update["falsification_status"] = "passed" if new_verdict == tentative_verdict else "reversed"
    update["final_g_min"], update["final_g_max"], update["final_verdict"] = result.g_min, result.g_max, new_verdict
    verdict_change_note = "판정 유지" if new_verdict == tentative_verdict else f"판정 반전: {tentative_verdict} → {new_verdict}"
    update.update(_append_trace(
        state, "falsify_conclusion",
        f"반증 발견{note} — '{candidate.form_label} {candidate.filed_at}' 가용액 {new_value:,.1f} (원래 {original_value:,.1f}에서 감소) "
        f"반영 재계산: [{_fmt_bound(tentative_g_min)}, {_fmt_bound(tentative_g_max)}] → "
        f"[{_fmt_bound(result.g_min)}, {_fmt_bound(result.g_max)}] ({verdict_change_note})",
        g_min=result.g_min, g_max=result.g_max, verdict=new_verdict, evidence_span_ids=[span_id],
    ))
    return update


def _falsify_conclusion_reduction(state: CaseState) -> dict:
    """Pillar C-2: before reporting a confirmed verdict, search filings
    received on/before as_of — but filed AFTER the one the case's figures
    came from — for evidence that the investigated resource (so far, only
    the revolving facility is covered) has since been reduced. Only checked
    once per case (see route_after_initial_solve/route_after_recompute).

    Symmetric scope note: an INCREASED 12-month obligation (the other half
    of the user's request) still can't be checked by reusing the existing
    tag lookup as-is — a later filing's own "next twelve months" XBRL tag is
    anchored to ITS OWN period end, not directly comparable to this case's
    original window, so there's no clean tag-to-tag diff here. 2026-12-14:
    a bounded version of that check now runs as a follow-up when THIS
    function concludes "passed" — see falsify_conclusion() (the public
    entry point this function feeds) and _falsify_conclusion_increase()
    below. It doesn't reconstruct a full maturity schedule; it only looks
    for language describing a specific new-debt/acceleration event, and
    never computes a revised G itself (see that function's docstring for why).
    """
    if _budget_exceeded(state):
        update = {"falsification_status": "incomplete_budget"}
        update.update(_append_trace(
            state, "falsify_conclusion", "예산 소진 — 반증 탐색을 완료하지 못함 (기존 잠정 판정 유지, 미검증 표시)",
        ))
        return update

    tentative_verdict, tentative_g_min, tentative_g_max = state["final_verdict"], state["final_g_min"], state["final_g_max"]
    adapter = _get_ingestion_adapter(state)
    issuer_id = _issuer_id_from_state(state)
    original_filing_filed_at = _filing_ref_from_state(state).filed_at

    try:
        candidate = adapter.find_latest_subsequent_filing(issuer_id, state["as_of"], original_filing_filed_at)
    except Exception as exc:  # noqa: BLE001 — any lookup failure here means "couldn't verify", not "crash the case"
        update = {"tool_calls_used": state.get("tool_calls_used", 0) + 1, "falsification_status": "incomplete_evidence_error"}
        update.update(_append_trace(state, "falsify_conclusion", f"조회 오류로 반증 탐색 미완료: {exc} (기존 잠정 판정 유지, 미검증 표시)"))
        return update

    if candidate is None:
        update = {"tool_calls_used": state.get("tool_calls_used", 0) + 1, "falsification_status": "passed"}
        update.update(_append_trace(
            state, "falsify_conclusion",
            f"as_of({state['as_of']}) 이전에 접수된 후속 {adapter.default_subsequent_filing_form} 없음 — 반증 대상 없이 판정 유지",
        ))
        return update

    try:
        document_text = adapter.get_filing_text(candidate)
        # 고도화 5단계(2026-12-13)로 한국어 질의 추가 — Phase B 당시엔
        # _FALSIFY_QUERY가 영어 전용이라 한국 원문과 전혀 매칭되지 않는
        # 한계가 있었다(국도화학 실측은 investigate가 이미 확정을 내 이
        # 분기 자체에 도달하지 않아 영향은 없었음). 지금은 adapter.market
        # 으로 분기해 한국 비큐레이션 발행사도 실제로 재확인을 시도한다.
        spans = locate_sections(document_text, _FALSIFY_QUERY[adapter.market], top_k=1)
    except Exception as exc:  # noqa: BLE001
        update = {"tool_calls_used": state.get("tool_calls_used", 0) + 2, "falsification_status": "incomplete_evidence_error"}
        update.update(_append_trace(state, "falsify_conclusion", f"조회 오류로 반증 탐색 미완료: {exc} (기존 잠정 판정 유지, 미검증 표시)"))
        return update

    if not spans:
        update = {"tool_calls_used": state.get("tool_calls_used", 0) + 2, "falsification_status": "passed"}
        update.update(_append_trace(
            state, "falsify_conclusion",
            f"'{candidate.form_label} {candidate.filed_at}'({candidate.id}) 확인했으나 관련 근거 없음 — 판정 유지",
        ))
        return update

    best_span = spans[0]
    content_hash = hashlib.sha256(document_text.encode("utf-8")).hexdigest()
    span_id = insert_evidence_span(
        issuer_id=issuer_id, source_system=adapter.source_system, accession_number=candidate.id,
        form_type=candidate.form_label, filed_at=candidate.filed_at, document_path=adapter.document_url(candidate),
        content_hash=content_hash, char_offset_start=best_span.char_offset_start,
        char_offset_end=best_span.char_offset_end, text_snippet=best_span.text,
        extraction_method="full_text",
    )
    provenance = list(state.get("provenance", []))
    provenance.append({
        "span_id": span_id, "description": f"반증 탐색: {candidate.form_label} {candidate.filed_at} 신용시설 가용액 재확인",
        "accession": candidate.id, "source": "full_text",
    })

    target_name = _falsify_target_name(state)
    target_candidate = _candidates_by_name(state).get(target_name) if target_name else None
    target_facility_hint = ", ".join(target_candidate.get("name_keywords", ())) if target_candidate else None
    original_value = state.get("resolved_resources", {}).get(target_name) if target_name else None

    # 코드 regex 빠른경로(현재는 한국 원화대출한도만) — investigate()와
    # 동일 원칙으로, 성공하면 아래 LLM 환각 방어 가드(단위 정규화·
    # value_is_evidenced_in_text·facility_identity_plausible — 전부 "모델이
    # 숫자를 지어냈을 수 있다"는 전제)를 건너뛰고 LLM도 부르지 않는다.
    # _FALSIFY_QUERY가 영어 전용이라(위 참고) spans 자체가 한국 원문에서
    # 거의 항상 비므로, 이 분기가 실제로 도달하는 경우는 드물지만 — 도달
    # 했을 때 틀리지 않도록 investigate()와 대칭으로 구현해 둔다.
    structured = adapter.try_structured_table_parse(best_span.text)
    if structured is not None:
        _committed, new_value = structured
        update: dict = {"tool_calls_used": state.get("tool_calls_used", 0) + 2, "provenance": provenance}
        if new_value is None or original_value is None or new_value >= original_value:
            update["falsification_status"] = "passed"
            update.update(_append_trace(
                state, "falsify_conclusion",
                f"'{candidate.form_label} {candidate.filed_at}' 확인 — 원문 표를 정규식으로 직접 파싱해 가용액 "
                f"{new_value:,.1f} 확인(원래 {_fmt_bound(original_value)}), 감소 근거 없음 — 판정 유지(LLM 호출 없음)",
                evidence_span_ids=[span_id],
            ))
            return update
        return _apply_falsify_reduction(
            state, update, candidate=candidate, target_name=target_name, original_value=original_value,
            new_value=new_value, tentative_verdict=tentative_verdict, tentative_g_min=tentative_g_min,
            tentative_g_max=tentative_g_max, span_id=span_id, note="(코드 계산)",
        )

    llm = _get_llm(state)
    fixture_key = (state.get("fixture_plan") or {}).get("falsify_extract")
    try:
        extraction, llm_response = extract_credit_facility(
            llm, best_span.text, fixture_key=fixture_key, target_facility_hint=target_facility_hint,
        )
    except Exception as exc:  # noqa: BLE001
        update = {
            "tool_calls_used": state.get("tool_calls_used", 0) + 2, "provenance": provenance,
            "falsification_status": "incomplete_evidence_error",
        }
        update.update(_append_trace(state, "falsify_conclusion", f"추출 오류로 반증 탐색 미완료: {exc}", evidence_span_ids=[span_id]))
        return update

    update: dict = {
        "tool_calls_used": state.get("tool_calls_used", 0) + 2,  # get_filings + locate_sections (extraction counted below)
        "llm_calls_used": state.get("llm_calls_used", 0) + 1,
        "cost_usd_used": state.get("cost_usd_used", 0.0) + llm_response.cost_usd,
        "model_id": llm_response.model_id,
        "input_tokens": state.get("input_tokens", 0) + llm_response.input_tokens,
        "output_tokens": state.get("output_tokens", 0) + llm_response.output_tokens,
        "provenance": provenance,
    }

    # 단위 정규화 — investigate()와 동일한 규칙(명시적 단위 선언이 있을
    # 때만 적용, 금액 크기로 추정하지 않음). 과거 falsify_conclusion은
    # 이 정규화가 없어서, 원문이 "in thousands"로 선언된 값을 그대로
    # raw 값으로 비교해 버리는 버그가 있었다(NDSN 10-Q real 실행에서
    # 확인: "$1,200,000"이 원값 그대로 노출돼 787.5(이미 백만 단위로
    # 정규화된 기존값)와 비교 불가능한 스케일로 섞였었다, 2026-12-06).
    unit_divisor = _detect_reporting_unit_divisor(document_text, adapter.market, local_text=best_span.text)
    target_name_keywords = (target_candidate.get("name_keywords", ()) if target_candidate else ()) or (
        (target_candidate["label"],) if target_candidate else ()
    )
    if unit_divisor is not None and _excerpt_has_explicit_dollar_scale(best_span.text, target_name_keywords):
        unit_divisor = None  # 이 시설 자신의 근처에 이미 배율 근거가 있어 모델이 선반영했을 가능성 — 이중 변환 방지(investigate()와 동일 규칙)
    new_value_raw = extraction.available_amount
    new_value = new_value_raw
    unit_note = ""
    if new_value is not None and unit_divisor is not None and unit_divisor != 1.0:
        new_value = new_value_raw / unit_divisor
        unit_note = f"(원문 단위 선언에 따라 {unit_divisor:,.0f}로 나눠 정규화, 원값 {new_value_raw:,.1f}) "
    new_value, billion_note = _correct_bare_billion_passthrough(new_value, best_span.text, target_name_keywords)
    unit_note += billion_note

    comparison_blocked_reason = None
    if new_value is not None and not value_is_evidenced_in_text(new_value_raw, best_span.text):
        # 프롬프트 주입 방어 — 근거 없는 값은 "미확인"과 동일하게 취급한다.
        # 실제로 재현된 경계 사례(NDSN 10-Q, 2026-12-06): 커밋먼트리밋과
        # CP 잔액이 원문에서 서로 다른 표기 단위(원값 그대로 vs "million"
        # 서술)로 등장해, 둘 다 리터럴로 존재하는데도 이 가드의 "같은
        # 배율" 가정이 안 맞아 거부될 수 있다 — 값이 틀렸다는 뜻이 아니라
        # 이 가드가 보수적으로 "확인 못 함"을 택한 것이므로, 조용히
        # "미확인"으로 섞지 않고 비교 불가로 명시한다.
        comparison_blocked_reason = (
            f"추출값({new_value_raw:,.1f}{' → ' + format(new_value, ',.1f') if unit_note else ''})이 "
            "원문 리터럴 근거 검증(프롬프트 주입 방어)을 통과하지 못해 비교 불가"
        )
        new_value = None

    # 시설 불일치 — 추출값이 원문에 실재해도, 재확인 대상 시설과 다른
    # 시설일 수 있다(investigate()와 동일한 방어, 2026-12-06 이전까지
    # falsify_conclusion에는 이 검사가 전혀 없었다).
    identity_ok = target_candidate is None or facility_identity_plausible(
        extraction.facility_name, extraction.currency,
        # 고도화 5단계(2026-12-13) — investigate()와 동일한 이유로 market 분기.
        expected_currency="KRW" if adapter.market == "kr-dart" else "USD", name_keywords=target_candidate.get("name_keywords", ()),
    )
    if new_value is not None and not identity_ok:
        comparison_blocked_reason = (
            f"추출된 약정('{extraction.facility_name}')이 재확인 대상"
            f"('{target_candidate['label']}')과 다른 시설로 판단돼 비교 불가"
        )
        new_value = None
    elif comparison_blocked_reason is None and new_value is not None and _falsify_scale_mismatch(new_value, original_value):
        # 2026-12-14 — CAG 회귀로 두 가지를 실측 교정했다:
        #  (1) 이전엔 `unit_divisor is None`일 때만 검사해서, 단위가 1.0으로
        #      **검출되면**(예: 10-Q가 "in millions"라고 선언) 가드를 통째로
        #      건너뛰었다 — CAG가 정확히 이 경로로 빠져나갔다.
        #  (2) 이전엔 정규화 **전** 값(new_value_raw)을 봤다. 실제로 반영될
        #      값은 new_value이므로 비교 대상도 그쪽이어야 한다.
        # 이제 정규화·billion 보정까지 끝난 최종값을 항상 검사한다. 단위가
        # 제대로 적용됐다면 스케일이 맞아 발동하지 않고, 그래도 자릿수가
        # 어긋나면 그건 진짜 비교 불가다.
        comparison_blocked_reason = (
            f"추출값({new_value:,.1f})이 기존 확정값"
            f"({_fmt_bound(original_value)})과 스케일이 맞지 않아 비교 불가 — 금액 크기로 단위를 추정하지 않음"
        )
        new_value = None

    if comparison_blocked_reason:
        update["falsification_status"] = "incomplete_evidence_error"
        update.update(_append_trace(
            state, "falsify_conclusion",
            f"[비교 불가] '{candidate.form_label} {candidate.filed_at}' 확인 — {comparison_blocked_reason} (기존 잠정 판정 유지, 미검증 표시)",
            evidence_span_ids=[span_id],
        ))
        return update

    if extraction.value_status == "unknown" or new_value is None or original_value is None or new_value >= original_value:
        update["falsification_status"] = "passed"
        update.update(_append_trace(
            state, "falsify_conclusion",
            f"'{candidate.form_label} {candidate.filed_at}' 확인 — 가용액 "
            f"{'미확인' if new_value is None else f'{new_value:,.1f}'} {unit_note}(원래 {_fmt_bound(original_value)}), 감소 근거 없음 — 판정 유지",
            evidence_span_ids=[span_id],
        ))
        return update

    # A genuine reduction was found — always apply it and recompute honestly,
    # regardless of whether the verdict classification itself ends up
    # changing. The status label is about the VERDICT surviving or not
    # ("판정 유지" vs "판정 변경"), which is a separate question from "did any
    # number get corrected" — a narrower-but-still-confirmed range is still a
    # "passed" falsification pass, just with an updated figure on record.
    return _apply_falsify_reduction(
        state, update, candidate=candidate, target_name=target_name, original_value=original_value,
        new_value=new_value, tentative_verdict=tentative_verdict, tentative_g_min=tentative_g_min,
        tentative_g_max=tentative_g_max, span_id=span_id,
    )


def _apply_falsify_increase(
    state: "CaseState", update: dict, *, candidate: "FilingRef", d_tag: str,
    anchor_d: float, new_d: float, tentative_verdict: str,
    span_id: str,
) -> dict:
    """증가 방향 반증을 실제로 반영한다 — _apply_falsify_reduction의 대칭.
    감소 방향은 resolved_resources(가용 자원)를 덮어쓰고, 이쪽은 D(상환
    의무)를 덮어쓴 뒤 똑같이 solve_bounds 재계산 → 판정 유지/반전을
    판단한다. 확정된 자원·남은 미확인 후보는 그대로 둔다(이 단계가
    바꾸는 건 의무 쪽 숫자 하나뿐)."""
    resolved_resources = dict(state.get("resolved_resources", {}))
    remaining = state.get("remaining_candidates", [])
    r_known = state["cash_value"] + sum(resolved_resources.values())
    unresolved_unknowns = _unknowns_for(state, remaining)
    result = solve_bounds(d_value=new_d, r_known=r_known, unknowns=unresolved_unknowns)
    new_verdict = classify_verdict(result.g_min, result.g_max, state["tau"])

    update["d_value"] = new_d
    update["falsification_status"] = "passed" if new_verdict == tentative_verdict else "reversed"
    update["final_g_min"], update["final_g_max"], update["final_verdict"] = result.g_min, result.g_max, new_verdict
    verdict_change_note = "판정 유지" if new_verdict == tentative_verdict else f"판정 반전: {tentative_verdict} → {new_verdict}"
    update.update(_append_trace(
        state, "falsify_conclusion",
        f"'{candidate.form_label} {candidate.filed_at}'의 동일 태그({d_tag})로 D 재대조 — "
        f"{anchor_d:,.1f} → {new_d:,.1f}(증가 {new_d - anchor_d:,.1f}) 반영해 재계산, {verdict_change_note}",
        g_min=result.g_min, g_max=result.g_max, verdict=new_verdict,
        evidence_span_ids=[span_id],
    ))
    return update


def _falsify_conclusion_increase(state: CaseState, reduction_update: dict) -> dict | None:
    """감소 방향(_falsify_conclusion_reduction)이 '판정 유지(passed, 감소
    근거 없음)'로 끝난 뒤에만 시도하는 증가 방향 반증. 감소 방향이 이미
    reversed나 incomplete_*로 끝났으면 시도하지 않는다(None 반환) — 두
    방향을 겹쳐 처리하면 추적이 복잡해지고, 감소 방향에서 이미 결론이
    났다면 이번 반증 단계의 목적은 달성된다.

    2026-12-14 전면 재구현 — 이전 두 버전은 둘 다 실패했다:
    (1) 첫 버전은 후속 공시를 BM25로 검색해 "신규 차입·코베넌트" 언어가
        있으면 incomplete_evidence_error로 표시했는데, 캐시된 실제 공시
        132건으로 재어 보니 **117건(88.6%)**에서 발동했다 — 10-Q/10-K는
        예외 없이 기존 사채·term loan을 서술하므로 사실상 모든 발행사가
        "미검증"이 되어 상태값의 정보량이 0이 됐다(현금이 D의 2배인
        MSFT까지 오염).
    (2) 두 번째 버전은 정규식 후처리로 28.0%까지 낮추고 판정에 영향을 주지
        않는 "참고 힌트"로 격하했다. 오염은 멈췄지만, 남은 28%에도 위험요소
        가정문("위반하면 기한이익이 상실될 수 있다")·부정문("가속화 조항은
        없다")·이미 반영된 과거 발행이 섞이고, 반대로 진짜 신규 차입이 상환
        문맥에 묻혀 탈락했다 — 즉 **여전히 의미 있는 신호가 아니었다**.

    이제 **텍스트 검색을 버리고 구조화 수치를 대조한다**: ingest가 D를
    만든 태그(state["d_tag"])를 후속 공시에서 **같은 태그로** 다시 조회해
    숫자를 직접 비교한다. 핵심은 "같은 태그"다 — 만기 스케줄 태그는 공시
    자신의 회계연도 말일에 묶여 창이 달라지므로 비교가 불가능했지만
    (그게 이 방향이 막혀 있던 원래 이유), 대차대조표 유동성 분류 태그처럼
    **같은 태그의 두 시점 잔액**은 "그 시점 기준 12개월 내 상환 의무"라는
    동일 정의의 측정치라 비교가 성립한다. 후속 공시가 그 태그를 보고하지
    않으면 비교 불가로 보고 아무것도 바꾸지 않는다(추정하지 않음).

    LLM 호출 0회, 결정론적. D가 실제로 늘었을 때만 재계산하고, 판정이
    실제로 바뀔 때만 reversed가 된다 — 즉 이제 falsification_status가
    "숫자로 확인된 사실"을 뜻한다."""
    if reduction_update.get("falsification_status") != "passed":
        return None
    d_tag = state.get("d_tag")
    anchor_d = state.get("d_value_anchor", state.get("d_value"))
    if not d_tag or anchor_d is None:
        return None  # 비교 기준이 없음(구 체크포인트 등) — 추정하지 않는다

    adapter = _get_ingestion_adapter(state)
    issuer_id = _issuer_id_from_state(state)
    original_filing_filed_at = _filing_ref_from_state(state).filed_at
    try:
        candidate = adapter.find_latest_subsequent_filing(issuer_id, state["as_of"], original_filing_filed_at)
        if candidate is None:
            return None
        subsequent_fact = adapter.get_concept_value_for_tag(issuer_id, d_tag, candidate)
    except Exception:  # noqa: BLE001 — 조회 실패는 "증가 근거 없음"과 같게 취급(감소 방향이 이미 자기 오류를 보고했다)
        return None
    if subsequent_fact is None:
        # 후속 공시가 같은 태그를 보고하지 않음 — 다른 태그로 갈아타 비교하면
        # 서로 다른 측정치를 비교하는 것이 되므로 하지 않는다.
        update = dict(reduction_update)
        update.update(_append_trace(
            state, "falsify_conclusion",
            f"'{candidate.form_label} {candidate.filed_at}'이 D 태그({d_tag})를 보고하지 않아 "
            "상환의무 증가 방향은 대조 불가 — 다른 태그로 대체 비교하지 않음(측정치가 달라짐)",
        ))
        return update

    new_d = subsequent_fact.value / 1_000_000  # ingest와 동일 정규화
    if new_d <= anchor_d:
        update = dict(reduction_update)
        update.update(_append_trace(
            state, "falsify_conclusion",
            f"'{candidate.form_label} {candidate.filed_at}'의 동일 태그({d_tag}) 대조 — "
            f"D {anchor_d:,.1f} → {new_d:,.1f}로 증가하지 않음(상환의무 증가 근거 없음)",
        ))
        return update

    span_id = insert_evidence_span(
        issuer_id=issuer_id, source_system=adapter.source_system, accession_number=candidate.id,
        form_type=candidate.form_label, filed_at=candidate.filed_at, document_path=adapter.document_url(candidate),
        content_hash=hashlib.sha256(f"{d_tag}@{candidate.id}={subsequent_fact.value}".encode()).hexdigest(),
        char_offset_start=0, char_offset_end=0,
        text_snippet=f"{d_tag} = {subsequent_fact.value:,.1f} ({subsequent_fact.period_end})",
        extraction_method="xbrl_concept",
    )
    update = dict(reduction_update)
    update["tool_calls_used"] = reduction_update.get("tool_calls_used", state.get("tool_calls_used", 0)) + 2
    return _apply_falsify_increase(
        state, update, candidate=candidate, d_tag=d_tag, anchor_d=anchor_d, new_d=new_d,
        tentative_verdict=state["final_verdict"], span_id=span_id,
    )


def falsify_conclusion(state: CaseState) -> dict:
    """공개 진입점(LangGraph 노드로 등록되는 이름) — 감소 방향
    (_falsify_conclusion_reduction, 기존 로직 그대로)을 먼저 실행하고,
    그 결론이 '감소 근거 없음(passed)'일 때만 증가 방향 보조 탐색
    (_falsify_conclusion_increase)을 추가로 시도한다."""
    update = _falsify_conclusion_reduction(state)
    increase_update = _falsify_conclusion_increase(state, update)
    return increase_update if increase_update is not None else update


def route_after_falsify(state: CaseState) -> str:
    if (
        state.get("falsification_status") == "reversed"
        and state.get("final_verdict") == "undetermined"
        and state.get("remaining_candidates")
        and not _budget_exceeded(state)
    ):
        return "rank_unknowns"  # genuinely need another round after the reversal
    return "finalize_stable"


def _resolve_with_disclosed_caps_at_terminal(state: CaseState) -> tuple[float, float, str] | None:
    """2026-12-14 — 종료 시점 재계산. 조사에서 가용액은 못 특정했지만
    **약정한도**는 공시로 확인된 자원이 있으면, 그 상한을 반영해 범위를
    다시 낸다.

    왜 여기여야 하는가(실측으로 확인한 공백): 후보를 전부 조사했는데 전부
    실패하면 remaining_candidates가 비고, 그 경로는 recompute를 거치지 않고
    draft_dd_question -> terminal로 간다. draft_dd_question_node는 범위를
    재계산하지 않으므로 **초기 산출값(G_min=-inf)이 그대로 남는다**(GT·
    애경케미칼·MAR에서 재현). 상한을 기록해 둬도 쓰이지 않는 상태였다.

    여기서 쓰는 "미확인 자원"은 remaining_candidates(아직 조사 안 한 것)가
    아니라 **확정되지 않은 전체 후보**다 — 조사해서 실패한 자원도 여전히
    값을 모르는 자원이므로 범위에 들어가야 한다(둘을 구분하지 않던 것이
    위 공백의 원인이기도 하다).

    적용 범위를 의도적으로 좁힌다: 기록된 상한이 하나라도 있을 때만 다시
    계산한다. 그렇지 않으면 기존 경로가 낸 값과 동일한 결과를 다시 쓰는
    셈이라 바꿀 이유가 없고, 괜히 기존 동작을 흔들 위험만 생긴다."""
    caps = state.get("candidate_upper_bounds") or {}
    if not caps:
        return None
    resolved = state.get("resolved_resources", {}) or {}
    candidates = state.get("credit_facility_candidates", []) or []
    unresolved_names = [c["name"] for c in candidates if c["name"] not in resolved]
    if not unresolved_names or not any(n in caps for n in unresolved_names):
        return None
    d_value, cash_value = state.get("d_value"), state.get("cash_value")
    if d_value is None or cash_value is None:
        return None
    result = solve_bounds(
        d_value=d_value, r_known=cash_value + sum(resolved.values()),
        unknowns=_unknowns_for(state, unresolved_names),
    )
    if result.g_min is None or result.g_max is None:
        return None
    return result.g_min, result.g_max, classify_verdict(result.g_min, result.g_max, state["tau"])


def finalize(state: CaseState) -> dict:
    final_g_min = state.get("final_g_min", state.get("pre_g_min"))
    final_g_max = state.get("final_g_max", state.get("pre_g_max"))
    final_verdict = state.get("final_verdict", state.get("pre_verdict"))

    update: dict = {}
    recomputed = _resolve_with_disclosed_caps_at_terminal(state)
    if recomputed is not None:
        capped_min, capped_max, capped_verdict = recomputed
        if (capped_min, capped_max, capped_verdict) != (final_g_min, final_g_max, final_verdict):
            # 변화가 있을 때만 그 사실을 trace에 남긴다 — 어떤 근거로 범위가
            # 좁아졌는지 보이지 않으면 "조용히 판정이 바뀐" 것처럼 읽힌다.
            update.update(_append_trace(
                state, "terminal",
                f"공시된 약정한도를 미확인 자원의 상한으로 반영해 재계산 — "
                f"범위 [{_fmt_bound(final_g_min)}, {_fmt_bound(final_g_max)}] → "
                f"[{capped_min:,.1f}, {capped_max:,.1f}], 판정 {final_verdict} → {capped_verdict}",
            ))
            state = {**state, "trace": update["trace"]}  # 아래 terminal 줄이 이 항목 뒤에 붙도록
        final_g_min, final_g_max, final_verdict = capped_min, capped_max, capped_verdict

    update.update({"final_g_min": final_g_min, "final_g_max": final_g_max, "final_verdict": final_verdict})
    update.update(_append_trace(
        state, "terminal",
        f"최종 판정: {final_verdict} (종료 사유: {state.get('terminal_reason')}, "
        f"반증탐색: {state.get('falsification_status', 'not_run')})",
        g_min=final_g_min, g_max=final_g_max, verdict=final_verdict,
    ))
    return update


def finalize_rejected(state: CaseState) -> dict:
    update = {"terminal_reason": "scope_rejected", "final_verdict": "not_run"}
    update.update(_append_trace(state, "terminal", "분석 범위가 승인되지 않아 실행하지 않음"))
    return update


def route_after_approval(state: CaseState) -> str:
    return "ingest" if state.get("approved") else "finalize_rejected"


# --- Graph assembly ------------------------------------------------------

def build_graph():
    g = StateGraph(CaseState)
    g.add_node("scope_approval", scope_approval)
    g.add_node("ingest", ingest)
    g.add_node("discover_facilities", discover_facilities)
    g.add_node("verify_roll_forward", verify_roll_forward)
    g.add_node("check_constraints", check_constraints)
    g.add_node("sweep_debt_like", sweep_debt_like)
    g.add_node("initial_solve", initial_solve)
    g.add_node("rank_unknowns", rank_unknowns)
    g.add_node("investigate", investigate)
    g.add_node("draft_dd_question", draft_dd_question_node)
    g.add_node("recompute", recompute)
    g.add_node("falsify_conclusion", falsify_conclusion)
    g.add_node("finalize_stable", finalize)
    g.add_node("finalize_budget_exhausted", finalize)
    g.add_node("finalize_evidence_exhausted", finalize)
    g.add_node("finalize_rejected", finalize_rejected)
    g.add_node("finalize_data_missing", finalize_data_missing)

    g.add_edge(START, "scope_approval")
    g.add_conditional_edges("scope_approval", route_after_approval, ["ingest", "finalize_rejected"])
    g.add_conditional_edges("ingest", route_after_ingest, ["discover_facilities", "finalize_data_missing"])
    g.add_edge("discover_facilities", "verify_roll_forward")
    g.add_edge("verify_roll_forward", "check_constraints")
    g.add_conditional_edges("check_constraints", route_after_check_constraints, ["sweep_debt_like", "initial_solve"])
    g.add_edge("sweep_debt_like", "initial_solve")
    g.add_conditional_edges("initial_solve", route_after_initial_solve, ["recompute", "rank_unknowns"])
    g.add_conditional_edges("rank_unknowns", route_after_rank_unknowns, ["investigate", "finalize_budget_exhausted"])
    g.add_conditional_edges("investigate", route_after_investigate, ["recompute", "rank_unknowns", "draft_dd_question"])
    g.add_edge("draft_dd_question", "finalize_evidence_exhausted")
    # Loop: if still undetermined and candidates remain (and budget allows),
    # go back to rank_unknowns for the next round instead of finalizing.
    g.add_conditional_edges(
        "recompute", route_after_recompute,
        # "finalize_stable" is reachable here too: a post-reversal loop-back
        # (falsification_status already != "not_run") skips falsify_conclusion
        # a second time and goes straight to finalize once re-confirmed.
        ["falsify_conclusion", "finalize_budget_exhausted", "rank_unknowns", "finalize_stable"],
    )
    # falsify_conclusion runs exactly once per case; a reversal that leaves the
    # verdict undetermined re-enters the normal investigation loop instead of
    # falsifying again.
    g.add_conditional_edges("falsify_conclusion", route_after_falsify, ["finalize_stable", "rank_unknowns"])
    g.add_edge("finalize_stable", END)
    g.add_edge("finalize_budget_exhausted", END)
    g.add_edge("finalize_evidence_exhausted", END)
    g.add_edge("finalize_rejected", END)
    g.add_edge("finalize_data_missing", END)
    return g


_compiled_graph = None
# The checkpointer's lifetime is kept separate from the compiled-graph
# object's: reset_compiled_graph_cache() drops the StateGraph wrapper (to
# simulate rebuilding it after a restart) but must NOT drop the saver itself
# when running on the in-memory backend, or there would be nothing left to
# "reconnect" to — see get_compiled_graph().
_checkpointer = None


def _build_checkpointer():
    settings = get_settings()
    if settings.checkpoint_backend == "sqlite":
        # Real file persistence (Railway/local-disk deployments). NOT used as
        # the default in this dev environment — see Settings.checkpoint_backend
        # for why (SQLite file locking over the shared NFS mount here hangs).
        path = Path(settings.checkpoint_sqlite_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(path), check_same_thread=False)
        return SqliteSaver(conn)
    return InMemorySaver()


def get_compiled_graph():
    """Process-wide singleton: one compiled graph, many thread_ids (case_ids)."""
    global _compiled_graph, _checkpointer
    if _checkpointer is None:
        _checkpointer = _build_checkpointer()
    if _compiled_graph is None:
        _compiled_graph = build_graph().compile(checkpointer=_checkpointer)
    return _compiled_graph


def reset_compiled_graph_cache() -> None:
    """Drops the compiled-graph wrapper (but keeps the checkpointer instance
    alive) — simulates rebuilding the graph after a restart. On the sqlite
    backend this also reflects a real process restart (the on-disk file
    outlives the process); on the in-memory backend (this environment's
    default) it only proves "the graph object can be rebuilt and resume still
    finds the right checkpoint," not literal cross-process persistence, since
    an in-memory store cannot outlive the process by construction."""
    global _compiled_graph
    _compiled_graph = None


@dataclass
class GraphCaseResult:
    case_id: str
    status: str  # "pending_approval" | "done"
    interrupt: dict | None = None
    state: dict | None = None


def start_case(
    ticker: str,
    as_of: date,
    tau: float = 0.0,
    *,
    market: str = "us-gaap",
    include_quasi_debt: bool = False,
    fixture_plan: dict[str, str] | None = None,
    max_tool_calls: int = _DEFAULT_MAX_TOOL_CALLS,
    max_llm_calls: int = _DEFAULT_MAX_LLM_CALLS,
    max_cost_usd: float = _DEFAULT_MAX_COST_USD,
) -> GraphCaseResult:
    # market: "us-gaap"(기본, EdgarAdapter) | "kr-dart"(OpenDartAdapter,
    # 고도화 4단계 Phase B) — ticker는 그 시장의 발행사 식별자 그대로
    # 재사용한다(美: SEC 티커, 韓: DART 종목코드). ingest()가 실행되기
    # 전에 _get_ingestion_adapter가 이 값을 읽어야 하므로 여기서 state에
    # 직접 넣는다(ingest() 자신의 출력이 아니라 호출자의 입력).
    case_id = str(uuid.uuid4())
    # 고도화(2026-12-14) — 신규발행사 교차검증 강제의 근거. fixture 실행
    # (테스트)은 애초에 trace_events에 안 남으므로(아래 _record_trace_event
    # 참고) is_first_real_run이 항상 False로 고정돼 기존 테스트에 영향이
    # 없다 — fixture_plan이 없는 real 실행에서만 실제로 True가 될 수 있다.
    # investigate()가 라운드마다 매번 새로 조회하면 "이번 케이스 자신의
    # 1라운드가 이미 trace_events에 남아" 2라운드부터 거짓으로 뒤집히므로,
    # 케이스 시작 시점 한 번만 계산해 state에 고정한다.
    is_first_real_run = fixture_plan is None and not has_any_real_run(ticker)
    graph = get_compiled_graph()
    config = {"configurable": {"thread_id": case_id}}
    result = graph.invoke(
        {"ticker": ticker, "as_of": as_of, "tau": tau, "market": market, "fixture_plan": fixture_plan,
         "include_quasi_debt": include_quasi_debt,
         "max_tool_calls": max_tool_calls, "max_llm_calls": max_llm_calls, "max_cost_usd": max_cost_usd,
         "case_id": case_id, "is_first_real_run": is_first_real_run,
         "trace": [], "provenance": [], "tool_calls_used": 0, "llm_calls_used": 0, "cost_usd_used": 0.0},
        config=config,
    )
    if "__interrupt__" in result:
        return GraphCaseResult(case_id=case_id, status="pending_approval", interrupt=result["__interrupt__"][0].value)
    return GraphCaseResult(case_id=case_id, status="done", state=result)


def resume_case(case_id: str, approved: bool) -> GraphCaseResult:
    graph = get_compiled_graph()
    config = {"configurable": {"thread_id": case_id}}
    result = graph.invoke(Command(resume={"approved": approved}), config=config)
    if "__interrupt__" in result:
        return GraphCaseResult(case_id=case_id, status="pending_approval", interrupt=result["__interrupt__"][0].value)
    return GraphCaseResult(case_id=case_id, status="done", state=result)


def get_case_state(case_id: str) -> dict[str, Any]:
    graph = get_compiled_graph()
    config = {"configurable": {"thread_id": case_id}}
    snapshot = graph.get_state(config)
    return snapshot.values
