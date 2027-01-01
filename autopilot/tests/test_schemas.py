"""Schema checks (design.md 8.2): what an LLM node's structured output must satisfy."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from autopilot.schemas import (
    AlertContext,
    Evidence,
    ExperimentResult,
    Finding,
    IncidentState,
    Judgment,
    Plan,
)

T0 = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)


def evidence(**kw: object) -> Evidence:
    base: dict[str, object] = {
        "tool": "prometheus-mcp.query",
        "template": "queue_wait_p95",
        "params": {"lane": "interactive", "window": "1m"},
        "start": T0,
        "end": T0 + timedelta(minutes=30),
        "summary": "queue wait p95 0.02 s -> 0.5 s at 12:01:30",
        "values": {"before": 0.02, "after": 0.5},
    }
    return Evidence.model_validate(base | kw)


def alert(**kw: object) -> AlertContext:
    base: dict[str, object] = {
        "name": "InteractiveLatencyBurnRateFast",
        "slo": "interactive_latency",
        "burn_rate": 21.3,
        "window_start": T0,
        "window_end": T0 + timedelta(minutes=30),
    }
    return AlertContext.model_validate(base | kw)


@pytest.mark.parametrize(
    ("hypotheses", "ok"),
    [
        (["config_regression", "capacity"], True),
        (["config_regression", "capacity", "worker_health", "cache", "rollout"], True),
        (["config_regression"], False),
        (
            ["config_regression", "capacity", "worker_health", "cache", "rollout", "dependencies"],
            False,
        ),
        (["config_regression", "config_regression"], False),
        (["config_regression", "restart_everything"], False),
    ],
    ids=["two", "five", "one", "six", "repeated", "off the menu"],
)
def test_plan_hypotheses(hypotheses: list[str], ok: bool) -> None:
    if ok:
        Plan(round=1, hypotheses=hypotheses, rationale="r")  # type: ignore[arg-type]
    else:
        with pytest.raises(ValidationError):
            Plan(round=1, hypotheses=hypotheses, rationale="r")  # type: ignore[arg-type]


def test_evidence_needs_absolute_time() -> None:
    with pytest.raises(ValidationError, match="time zone"):
        evidence(start=datetime(2027, 1, 1, 12, 0))
    with pytest.raises(ValidationError, match="before start"):
        evidence(end=T0 - timedelta(minutes=1))


def test_finding_verdict_needs_evidence() -> None:
    Finding(
        hypothesis="config_regression", verdict="supported", evidence=[evidence()], confidence=0.8
    )
    with pytest.raises(ValidationError, match="must cite evidence"):
        Finding(hypothesis="config_regression", verdict="supported", evidence=[], confidence=0.8)
    with pytest.raises(ValidationError, match="must cite evidence"):
        Finding(hypothesis="capacity", verdict="refuted", evidence=[], confidence=0.6)
    Finding(hypothesis="cache", verdict="not_checked", confidence=0, error="timeout")
    with pytest.raises(ValidationError, match="confidence 0"):
        Finding(hypothesis="cache", verdict="not_checked", confidence=0.4)


def test_judgment_confident_needs_cause_and_checks() -> None:
    Judgment(outcome="confident", cause="config_regression", confidence=0.9, checks_passed=True)
    with pytest.raises(ValidationError):
        Judgment(outcome="confident", cause=None, confidence=0.9, checks_passed=True)
    with pytest.raises(ValidationError):
        Judgment(outcome="confident", cause="capacity", confidence=0.9, checks_passed=False)
    Judgment(outcome="escalate", cause=None, confidence=0.2, checks_passed=False)


def test_alert_labels_are_cut_and_window_checked() -> None:
    a = alert(labels={"x" * 100: "y" * 500, **{f"k{i}": "v" for i in range(30)}})
    assert len(a.labels) == 20 and all(len(k) <= 64 and len(v) <= 128 for k, v in a.labels.items())
    with pytest.raises(ValidationError):
        alert(window_end=T0)


def test_unknown_fields_are_rejected() -> None:
    with pytest.raises(ValidationError):
        Plan.model_validate(
            {
                "round": 1,
                "hypotheses": ["cache", "capacity"],
                "rationale": "r",
                "action": "delete namespace",
            }
        )


def test_incident_state_findings_reducer_and_assignment_checks() -> None:
    s = IncidentState(incident_id="inc-1", alert=alert())
    f = Finding(hypothesis="cache", verdict="not_checked", confidence=0)
    merged = IncidentState.model_fields["findings"].metadata[0](
        [f], [f]
    )  # the operator.add reducer
    assert len(merged) == 2
    with pytest.raises(ValidationError):
        s.status = "deleted"  # type: ignore[assignment]
    ExperimentResult(
        run_id="r",
        baseline_p95_ms=480,
        baseline_repeat_p95_ms=470,
        fixed_p95_ms=40,
        fixed_repeat_p95_ms=42,
        baseline_error_rate=0.2,
        error_rate=0.0,
        slo_met=True,
        repeat_agreed=True,
    )
