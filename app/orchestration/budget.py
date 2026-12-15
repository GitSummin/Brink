"""Per-case budget guard (§2/§7 of the plan): 12 tool calls / 6 LLM calls /
$3 / 240s hard caps. `exceeded()` is checked immediately BEFORE dispatching
the next tool/LLM call, not after — a budget-exhausted case always stops with
'undetermined', never by running one call past the limit.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field


@dataclass
class BudgetState:
    max_tool_calls: int = 12
    max_llm_calls: int = 6
    max_cost_usd: float = 3.0
    max_wall_clock_s: float = 240.0

    tool_calls_used: int = 0
    llm_calls_used: int = 0
    cost_usd_used: float = 0.0
    _start: float = field(default_factory=time.monotonic, repr=False)

    def consume_tool_call(self) -> None:
        self.tool_calls_used += 1

    def consume_llm_call(self, cost_usd: float) -> None:
        self.llm_calls_used += 1
        self.cost_usd_used += cost_usd

    def exceeded(self) -> bool:
        return (
            self.tool_calls_used > self.max_tool_calls
            or self.llm_calls_used > self.max_llm_calls
            or self.cost_usd_used > self.max_cost_usd
            or self.elapsed_seconds() > self.max_wall_clock_s
        )

    def elapsed_seconds(self) -> float:
        return time.monotonic() - self._start
