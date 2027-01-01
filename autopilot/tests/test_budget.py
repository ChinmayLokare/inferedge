"""Budget and cost (design.md 8.2, 13)."""

from __future__ import annotations

import pytest

from autopilot.budget import BudgetExhausted, BudgetTracker, cost_usd, load_budget, load_models
from autopilot.schemas import Budget


def test_config_defaults() -> None:
    b = load_budget()
    assert (b.max_rounds, b.max_model_calls, b.max_usd, b.max_wall_clock_s) == (2, 20, 0.10, 900)
    m = load_models()
    assert m["default"]["model"] == "claude-haiku-5-5" and m["local"]["provider"] == "ollama"


def test_cost() -> None:
    price = load_models()["default"]["price"]
    assert cost_usd(price, 50_000, 2_000) == pytest.approx((50_000 * 0.10 + 2_000 * 0.50) / 1e6)
    assert cost_usd(price, 150_000, 1_000) == pytest.approx(
        (150_000 * 0.50 + 1_000 * 2.50) / 1e6
    )  # long-prompt price
    assert cost_usd(load_models()["local"]["price"], 10**6, 10**6) == 0


@pytest.mark.parametrize(
    ("calls", "usd", "elapsed", "rounds", "what"),
    [
        (19, 0.09, 899, 1, ""),
        (20, 0.0, 0, 0, "model calls"),
        (0, 0.10, 0, 0, "spent"),
        (0, 0.0, 900, 0, "wall clock"),
        (0, 0.0, 0, 2, "rounds"),
    ],
)
def test_budget_limits(calls: int, usd: float, elapsed: float, rounds: int, what: str) -> None:
    now = [0.0]
    t = BudgetTracker(Budget(), clock=lambda: now[0])
    t.model_calls, t.spent_usd = calls, usd
    now[0] = elapsed
    if not what:
        t.check(rounds)
        return
    with pytest.raises(BudgetExhausted, match=what):
        t.check(rounds)


def test_charge_counts_calls_and_money() -> None:
    t = BudgetTracker(Budget(max_model_calls=2))
    t.charge(0.01)
    t.charge(0.02)
    assert (t.model_calls, round(t.spent_usd, 4)) == (2, 0.03)
    with pytest.raises(BudgetExhausted):
        t.check()
