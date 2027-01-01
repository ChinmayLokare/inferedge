"""The model interface the core uses (no agent-framework imports here).

Every LLM call in Autopilot asks for structured output: a Pydantic schema in,
a validated instance out. `structured_with_repair` charges the budget, and
repairs once when the output doesn't validate (design.md 8.2, 8.9).
Adapters for Claude and Ollama (LangChain) live in llm_adapters.py.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from pydantic import BaseModel, ValidationError

from autopilot.budget import BudgetTracker


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0


class LLM(Protocol):
    @property
    def name(self) -> str: ...

    async def structured(
        self, system: str, user: str, schema: type[BaseModel]
    ) -> tuple[dict[str, Any] | str, Usage]:
        """Return the model's answer for `schema` (a dict, or raw text that
        should be JSON) and the call's usage. Validation is the caller's job."""
        ...


class LLMUnavailable(Exception):  # noqa: N818
    """The model provider (and its fallback) failed. Callers lower confidence:
    a worker reports not_checked, the planner uses the runbook order, the judge
    has no rubric (design.md 8.9)."""


class InvalidOutput(Exception):  # noqa: N818
    """The model's output failed validation twice (asked once, repaired once)."""


async def structured_with_repair[T: BaseModel](
    llm: LLM,
    system: str,
    user: str,
    schema: type[T],
    budget: BudgetTracker,
    rounds_done: int = 0,
    extra_check: Callable[[T], None] | None = None,
) -> T:
    """Ask for `schema`; if it doesn't validate (or `extra_check` raises
    ValueError), ask once more with the error, then give up."""
    prompt = user
    last = ""
    for attempt in range(2):
        budget.check(rounds_done)
        raw, usage = await llm.structured(system, prompt, schema)
        budget.charge(usage.cost_usd)
        try:
            out = (
                schema.model_validate_json(raw)
                if isinstance(raw, str)
                else schema.model_validate(raw)
            )
            if extra_check is not None:
                extra_check(out)
            return out
        except (ValidationError, ValueError) as exc:
            last = str(exc)[:800]
            if attempt == 0:
                prompt = f"{user}\n\nYour previous answer was invalid:\n{last}\n"
                prompt += "Answer again, following the schema exactly."
    raise InvalidOutput(last)


@dataclass
class FakeLLM:
    """A scripted model for tests: answers are popped in order per schema name.
    An answer may be a dict, a raw string, an Exception to raise, or a function
    of (system, user) that answers every call (for parallel workers)."""

    answers: dict[str, list[Any]]
    name: str = "fake"
    cost_per_call: float = 0.001
    calls: list[tuple[str, str, str]] = field(default_factory=list)  # (schema, system, user)

    async def structured(
        self, system: str, user: str, schema: type[BaseModel]
    ) -> tuple[dict[str, Any] | str, Usage]:
        self.calls.append((schema.__name__, system, user))
        queue = self.answers.get(schema.__name__, [])
        if not queue:
            raise AssertionError(f"FakeLLM has no answer left for {schema.__name__}")
        a = queue[0] if callable(queue[0]) else queue.pop(0)  # a function answers every call
        if callable(a):
            a = a(system, user)
        if isinstance(a, BaseException):
            raise a
        if not isinstance(a, dict | str):
            raise TypeError(
                f"FakeLLM answer for {schema.__name__} must be a dict or str, got {type(a)}"
            )
        return a, Usage(100, 50, self.cost_per_call)
