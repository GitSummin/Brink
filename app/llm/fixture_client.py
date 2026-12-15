"""Recorded-response LLM client — stands in for AnthropicClient before an API
key exists (or for key-free smoke tests / CI later, per the plan's "녹화 응답
기반 CI"). Returns the exact same shapes (LLMResponse, parsed dict matching
the same JSON schema) that AnthropicClient would, so extractor.py and every
downstream validator run unmodified against either client — only the LLM
call itself is swapped.

Fixtures are keyed by an explicit `fixture_key`, not by guessing from prompt
text, so lookups are exact and refactor-proof.
"""

from __future__ import annotations

import json
from pathlib import Path

from app.llm.client import LLMResponse, ModelTier

_FIXTURES_DIR = Path(__file__).parent / "fixtures"


class FixtureNotFound(Exception):
    pass


class FixtureLLMClient:
    """Implements the same methods as AnthropicClient (structural typing via
    LLMClient Protocol) but every method requires `fixture_key` and ignores
    `tier`/the actual prompt content for the response itself — cost is always
    reported as $0 and flagged via model_id='fixture'."""

    def __init__(self) -> None:
        self._cache: dict[str, dict] = {}

    def _load(self, fixture_key: str | None) -> dict:
        if not fixture_key:
            raise FixtureNotFound(
                "FixtureLLMClient requires an explicit fixture_key — "
                "no ANTHROPIC_API_KEY is set, so there is no live model to fall back to."
            )
        if fixture_key not in self._cache:
            path = _FIXTURES_DIR / f"{fixture_key}.json"
            if not path.exists():
                raise FixtureNotFound(f"No fixture file for key '{fixture_key}' at {path}")
            self._cache[fixture_key] = json.loads(path.read_text(encoding="utf-8"))
        return self._cache[fixture_key]

    def complete_text(
        self, *, tier: ModelTier, system: str, user: str, max_tokens: int = 4096, fixture_key: str | None = None
    ) -> LLMResponse:
        data = self._load(fixture_key)
        return self._to_response(data, text=data["text"], parsed=None)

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
        data = self._load(fixture_key)
        return self._to_response(data, text=json.dumps(data["parsed"]), parsed=data["parsed"])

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
        data = self._load(fixture_key)
        return self._to_response(data, text=None, parsed=data["parsed"])

    @staticmethod
    def _to_response(data: dict, *, text: str | None, parsed) -> LLMResponse:
        return LLMResponse(
            text=text,
            parsed=parsed,
            stop_reason="tool_use" if parsed is not None and text is None else "end_turn",
            model_id="fixture",
            input_tokens=0,
            output_tokens=0,
            cost_usd=0.0,
            raw=data,
        )
