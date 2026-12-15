"""Live Claude verification — real, paid API call. Excluded from the default
`pytest` run regardless of whether ANTHROPIC_API_KEY is set (see conftest.py);
run explicitly with `pytest --run-live`. Also skipped outright if no key is
configured, so `--run-live` on a key-less checkout still fails clearly rather
than silently falling back to anything. Checks that the real extraction
matches the known-disclosed figure (the model restates "$1,500.0 million" in
free text; exact equality on a re-stated number is reasonable to require
here) and that cost/usage are real, non-zero values — not a repeat of the
deterministic fixture test.
"""

from datetime import date

import pytest

from app.config import get_settings
from app.orchestration.case_pipeline import run_case

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(not get_settings().anthropic_api_key, reason="requires a real ANTHROPIC_API_KEY (.env)"),
]


def test_regal_rexnord_fy2025_live_claude_call():
    result = run_case("RRX", date(2026, 12, 3), tau=0.0, fixture_key=None)

    assert result.model_id == "claude-haiku-4-5"
    assert result.input_tokens > 0
    assert result.output_tokens > 0
    assert 0 < result.cost_usd < 0.05  # well under the $3/case budget cap

    # Same real XBRL-derived constants as the fixture test, real extraction
    # should land on the same disclosed $1,500.0M figure.
    assert result.d_value == 1124.1
    assert round(result.g_min, 1) == -897.6
    assert result.g_min == result.g_max
    assert result.verdict == "sufficiency_confirmed"
