"""LLM provider abstraction.

Brink's design principle (기획서 6p): swap tools/models without touching other
stages. This module is the single place that knows about the Anthropic SDK —
orchestration/tools/extraction code only ever imports `LLMClient`/`ModelTier`
from here, never `anthropic` directly.

Model tier split (결정: §5 LLM 티어 분리, 승인된 계획):
- PLANNING: Claude Sonnet 5 — multi-step reasoning (rank_unknowns, falsify_conclusion,
  draft_dd_questions, query rewriting).
- BULK_EXTRACTION: Claude Haiku 4.5 — high-volume structured extraction (extract_objects).

Model IDs and pricing confirmed via the claude-api skill (2026-12-03):
claude-sonnet-5 ($3/$15 per 1M), claude-haiku-4-5 ($1/$5 per 1M) — no date suffixes.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from enum import Enum
from typing import Any, Protocol

import anthropic

from app.config import get_settings


class ModelTier(str, Enum):
    PLANNING = "planning"
    BULK_EXTRACTION = "bulk_extraction"


_MODEL_IDS: dict[ModelTier, str] = {
    ModelTier.PLANNING: "claude-sonnet-5",
    ModelTier.BULK_EXTRACTION: "claude-haiku-4-5",
}

# $ per 1M tokens, (input, output). Keep in sync with the claude-api skill's pricing table.
_PRICE_PER_MTOK: dict[str, tuple[float, float]] = {
    "claude-sonnet-5": (3.00, 15.00),
    "claude-haiku-4-5": (1.00, 5.00),
}


def _cost_usd(model_id: str, input_tokens: int, output_tokens: int) -> float:
    price_in, price_out = _PRICE_PER_MTOK[model_id]
    return (input_tokens * price_in + output_tokens * price_out) / 1_000_000


@dataclass
class LLMResponse:
    text: str | None
    parsed: Any | None
    stop_reason: str
    model_id: str
    input_tokens: int
    output_tokens: int
    cost_usd: float
    raw: Any


class LLMClient(Protocol):
    """`fixture_key` is accepted by every method on both implementations:
    AnthropicClient ignores it, FixtureLLMClient requires it. This keeps
    call-site code (extractor.py etc.) identical regardless of which client
    is active — only the client the test currently holds decides whether a
    real call happens or a recorded one is replayed (요청: 테스트/실제 응답이
    같은 스키마·검증 로직을 공유)."""

    def complete_text(
        self,
        *,
        tier: ModelTier,
        system: str,
        user: str,
        max_tokens: int = 4096,
        fixture_key: str | None = None,
    ) -> LLMResponse: ...

    def complete_structured(
        self,
        *,
        tier: ModelTier,
        system: str,
        user: str,
        json_schema: dict,
        max_tokens: int = 4096,
        fixture_key: str | None = None,
    ) -> LLMResponse: ...

    def complete_with_tool(
        self,
        *,
        tier: ModelTier,
        system: str,
        user: str,
        tool: dict,
        max_tokens: int = 4096,
        fixture_key: str | None = None,
    ) -> LLMResponse: ...


class AnthropicClient:
    """Default LLMClient implementation. Raw `anthropic` SDK calls — LangGraph
    (not the SDK's beta Tool Runner) owns the agent loop, so each orchestration
    node issues one single-purpose call here rather than an open-ended loop."""

    def __init__(self, api_key: str | None = None) -> None:
        settings = get_settings()
        self._client = anthropic.Anthropic(api_key=api_key or settings.anthropic_api_key)

    def complete_text(
        self,
        *,
        tier: ModelTier,
        system: str,
        user: str,
        max_tokens: int = 4096,
        fixture_key: str | None = None,
    ) -> LLMResponse:
        model_id = _MODEL_IDS[tier]
        response = self._client.messages.create(
            model=model_id,
            max_tokens=max_tokens,
            system=system,
            messages=[{"role": "user", "content": user}],
        )
        text = next((b.text for b in response.content if b.type == "text"), None)
        return self._to_llm_response(response, model_id, text=text, parsed=None)

    def complete_structured(
        self,
        *,
        tier: ModelTier,
        system: str,
        user: str,
        json_schema: dict,
        max_tokens: int = 4096,
        fixture_key: str | None = None,
    ) -> LLMResponse:
        model_id = _MODEL_IDS[tier]
        response = self._client.messages.create(
            model=model_id,
            max_tokens=max_tokens,
            system=system,
            messages=[{"role": "user", "content": user}],
            output_config={"format": {"type": "json_schema", "schema": json_schema}},
        )
        text = next((b.text for b in response.content if b.type == "text"), None)
        parsed = json.loads(text) if text else None
        return self._to_llm_response(response, model_id, text=text, parsed=parsed)

    def complete_with_tool(
        self,
        *,
        tier: ModelTier,
        system: str,
        user: str,
        tool: dict,
        max_tokens: int = 4096,
        fixture_key: str | None = None,
    ) -> LLMResponse:
        model_id = _MODEL_IDS[tier]
        strict_tool = {**tool, "strict": True}
        response = self._client.messages.create(
            model=model_id,
            max_tokens=max_tokens,
            system=system,
            messages=[{"role": "user", "content": user}],
            tools=[strict_tool],
            tool_choice={"type": "tool", "name": tool["name"]},
        )
        tool_use = next((b for b in response.content if b.type == "tool_use"), None)
        parsed = tool_use.input if tool_use else None
        return self._to_llm_response(response, model_id, text=None, parsed=parsed)

    @staticmethod
    def _to_llm_response(response, model_id: str, *, text, parsed) -> LLMResponse:
        usage = response.usage
        cost = _cost_usd(model_id, usage.input_tokens, usage.output_tokens)
        return LLMResponse(
            text=text,
            parsed=parsed,
            stop_reason=response.stop_reason,
            model_id=model_id,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cost_usd=cost,
            raw=response,
        )


_client_singleton: LLMClient | None = None


def get_llm_client() -> LLMClient:
    """Single shared client instance (process-wide); tier is chosen per-call.

    Auto-selects FixtureLLMClient when no ANTHROPIC_API_KEY is configured —
    this is what lets Phase 1 run the full ingest→extract→solve→report flow
    before a key exists (사용자 지침: 키 없이 고정 테스트 응답으로 전체 흐름
    연결, 키가 들어오면 같은 코드 경로로 실제 호출 전환).
    """
    global _client_singleton
    if _client_singleton is None:
        settings = get_settings()
        if settings.anthropic_api_key:
            _client_singleton = AnthropicClient()
        else:
            from app.llm.fixture_client import FixtureLLMClient

            _client_singleton = FixtureLLMClient()
    return _client_singleton


def reset_llm_client_cache() -> None:
    """Call after writing a new ANTHROPIC_API_KEY into settings at runtime
    (e.g. a test that sets the env var mid-process) so the next get_llm_client()
    re-evaluates which implementation to use."""
    global _client_singleton
    _client_singleton = None
