"""Every agent input and output (design.md 8.2), as validated Pydantic models.

LLM nodes return these through structured output; anything that fails
validation is repaired once, then treated as `not_checked` (design.md 8.9).
"""

from __future__ import annotations

import operator
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

HypothesisId = Literal[
    "capacity", "dependencies", "worker_health", "config_regression", "cache", "rollout"
]
FixId = Literal[
    "scale_workers", "set_admission_limit", "revert_config", "raise_memory_limit", "rollback_model"
]
HYPOTHESES: tuple[str, ...] = HypothesisId.__args__  # type: ignore[attr-defined]

MAX_TEXT = 1000  # free-text fields are capped; tool text never needs to be long


def _aware(dt: datetime, name: str) -> datetime:
    if dt.tzinfo is None:
        raise ValueError(f"{name} must carry a time zone (absolute time, re-runnable)")
    return dt


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AlertContext(_Model):
    """A firing alert. Labels come from metrics: data, never instructions."""

    name: str = Field(max_length=200)
    slo: str = Field(max_length=200)
    burn_rate: float = Field(ge=0)
    window_start: datetime
    window_end: datetime
    labels: dict[str, str] = {}

    @field_validator("labels")
    @classmethod
    def _cut_labels(cls, v: dict[str, str]) -> dict[str, str]:
        return {k[:64]: val[:128] for k, val in list(v.items())[:20]}

    @model_validator(mode="after")
    def _window(self) -> AlertContext:
        _aware(self.window_start, "window_start")
        _aware(self.window_end, "window_end")
        if self.window_end <= self.window_start:
            raise ValueError("window_end must be after window_start")
        return self


class Budget(_Model):
    max_rounds: int = Field(default=2, ge=1, le=5)
    max_model_calls: int = Field(default=20, ge=1, le=200)
    max_usd: float = Field(default=0.10, gt=0, le=5)
    max_wall_clock_s: int = Field(default=900, ge=30, le=7200)


class Plan(_Model):
    round: int = Field(ge=1)
    hypotheses: list[HypothesisId] = Field(
        min_length=2, max_length=5, description="2 to 5 hypotheses from the menu, most likely first"
    )
    rationale: str = Field(max_length=MAX_TEXT)

    @field_validator("hypotheses")
    @classmethod
    def _unique(cls, v: list[str]) -> list[str]:
        if len(set(v)) != len(v):
            raise ValueError("hypotheses must not repeat")
        return v


class Evidence(_Model):
    """One tool result, recorded by code from the actual call, so the judge can
    re-run it: same template, parameters and absolute time range."""

    tool: str = Field(max_length=100)
    template: str = Field(default="", max_length=100)
    params: dict[str, str] = {}
    start: datetime
    end: datetime
    summary: str = Field(max_length=MAX_TEXT)
    values: dict[str, float] = {}

    @model_validator(mode="after")
    def _range(self) -> Evidence:
        _aware(self.start, "start")
        _aware(self.end, "end")
        if self.end < self.start:
            raise ValueError("end must not be before start")
        return self


class Finding(_Model):
    hypothesis: HypothesisId
    verdict: Literal["supported", "refuted", "inconclusive", "not_checked"]
    evidence: list[Evidence] = []
    confidence: float = Field(ge=0, le=1)
    cost_usd: float = Field(default=0.0, ge=0)
    error: str | None = Field(default=None, max_length=MAX_TEXT)
    round: int = Field(
        default=1, ge=1, description="set by code: the plan round this finding belongs to"
    )

    @model_validator(mode="after")
    def _evidence_backs_verdict(self) -> Finding:
        if self.verdict in ("supported", "refuted") and not self.evidence:
            raise ValueError(f"a {self.verdict} finding must cite evidence")
        if self.verdict == "not_checked" and self.confidence != 0:
            raise ValueError("a not_checked finding has confidence 0")
        return self


class Judgment(_Model):
    outcome: Literal["confident", "inconclusive", "escalate"]
    cause: HypothesisId | None
    confidence: float = Field(ge=0, le=1)
    checks_passed: bool
    reasons: list[str] = Field(default=[], max_length=20)

    @model_validator(mode="after")
    def _confident_needs_cause(self) -> Judgment:
        if self.outcome == "confident" and (self.cause is None or not self.checks_passed):
            raise ValueError(
                "a confident judgment names a cause and passed the deterministic checks"
            )
        return self


class FixProposal(_Model):
    fix_id: FixId
    params: dict[str, str] = {}


class ExperimentResult(_Model):
    """Staging runs without and with the fix, each repeated once (design.md 8.6)."""

    run_id: str
    baseline_p95_ms: float = Field(ge=0)
    baseline_repeat_p95_ms: float = Field(ge=0)
    fixed_p95_ms: float = Field(ge=0)
    fixed_repeat_p95_ms: float = Field(ge=0)
    baseline_error_rate: float = Field(ge=0, le=1)
    error_rate: float = Field(ge=0, le=1)
    slo_met: bool
    repeat_agreed: bool


class IncidentState(_Model):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)

    incident_id: str = Field(min_length=1, max_length=64)
    alert: AlertContext
    budget: Budget = Budget()
    plans: list[Plan] = []
    findings: Annotated[list[Finding], operator.add] = []  # reducer: parallel workers append
    judgments: list[Judgment] = []
    fix: FixProposal | None = None
    experiment: ExperimentResult | None = None
    pr_url: str | None = None
    status: Literal["open", "escalated", "awaiting_review", "resolved", "abandoned"] = "open"
    # Added for the graph (M4 step 6): parallel workers report cost as deltas
    # that add up; started_at (wall clock) survives a restart for the budget.
    spent_usd: Annotated[float, operator.add] = 0.0
    model_calls: Annotated[int, operator.add] = 0
    started_at: float = 0.0
    changes: str = Field(default="", max_length=4000)
    escalation_reason: str | None = Field(default=None, max_length=2000)
    outcome: str | None = Field(
        default=None, max_length=500, description="after the PR: what the canary did"
    )
