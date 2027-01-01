"""Per-incident budget and model cost (design.md 8.2, 8.9 and 13). Plain code."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from autopilot.schemas import Budget

CONFIG = Path(__file__).with_name("config")


class BudgetExhausted(RuntimeError):
    """Stop and escalate with what is known (design.md 8.9)."""

    def __init__(self, what: str) -> None:
        super().__init__(f"budget exhausted: {what}")
        self.what = what


def load_budget(config: Path = CONFIG) -> Budget:
    return Budget(**yaml.safe_load((config / "budget.yaml").read_text(encoding="utf-8")))


def load_models(config: Path = CONFIG) -> dict[str, dict[str, Any]]:
    return yaml.safe_load((config / "models.yaml").read_text(encoding="utf-8"))["models"]


def cost_usd(price: dict[str, float], input_tokens: int, output_tokens: int) -> float:
    """Cost of one call; above `long_above_tokens` of input the long prices apply."""
    long = "long_above_tokens" in price and input_tokens > price["long_above_tokens"]
    pin = price["input_long"] if long else price["input"]
    pout = price["output_long"] if long else price["output"]
    return (input_tokens * pin + output_tokens * pout) / 1_000_000


@dataclass
class BudgetTracker:
    budget: Budget
    clock: Callable[[], float] = time.monotonic
    model_calls: int = 0
    spent_usd: float = 0.0
    started: float = field(default=-1.0)

    def __post_init__(self) -> None:
        if self.started < 0:
            self.started = self.clock()

    def check(self, rounds_done: int = 0) -> None:
        """Raise BudgetExhausted if any limit is reached. Call before each model call."""
        if self.model_calls >= self.budget.max_model_calls:
            raise BudgetExhausted(
                f"{self.model_calls} model calls (limit {self.budget.max_model_calls})"
            )
        if self.spent_usd >= self.budget.max_usd:
            raise BudgetExhausted(f"${self.spent_usd:.4f} spent (limit ${self.budget.max_usd})")
        if self.clock() - self.started >= self.budget.max_wall_clock_s:
            raise BudgetExhausted(f"{self.budget.max_wall_clock_s} s of wall clock")
        if rounds_done >= self.budget.max_rounds:
            raise BudgetExhausted(f"{rounds_done} rounds (limit {self.budget.max_rounds})")

    def charge(self, usd: float) -> None:
        self.model_calls += 1
        self.spent_usd += usd
