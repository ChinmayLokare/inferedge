"""The incident graph (design.md 8.1, 8.9) end to end, with a scripted model,
fake MCP servers and fake experiment/change/escalate steps."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from autopilot.graph import Deps, build_graph, checkpoint_serde
from autopilot.llm import FakeLLM, LLMUnavailable
from autopilot.mcp_client import McpClient
from autopilot.menus import load_menus
from autopilot.schemas import AlertContext, Budget, ExperimentResult, FixProposal, IncidentState

T0 = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)
ALERT = AlertContext(
    name="InteractiveLatencyBurnRateFast",
    slo="interactive_latency",
    burn_rate=21.3,
    window_start=T0,
    window_end=T0 + timedelta(minutes=20),
)
MENUS = load_menus()
QUERY = {
    "template": "queue_wait_p95",
    "unit": "seconds",
    "start": "2027-01-01T11:30:00Z",
    "end": "2027-01-01T12:20:00Z",
    "series": [
        {
            "labels": {},
            "mean": 0.26,
            "max": 0.51,
            "min": 0.02,
            "last": 0.5,
            "change_points": [
                {"time": "2027-01-01T12:01:30Z", "before_mean": 0.02, "after_mean": 0.5}
            ],
        }
    ],
}
GOOD_RESULT = ExperimentResult(
    run_id="r1",
    baseline_p95_ms=480,
    baseline_repeat_p95_ms=470,
    fixed_p95_ms=42,
    fixed_repeat_p95_ms=45,
    baseline_error_rate=0.2,
    error_rate=0.0,
    slo_met=True,
    repeat_agreed=True,
)


async def fake_servers(
    url: str, token: str, incident: str, tool: str, args: dict
) -> tuple[bool, str, dict | None]:
    answers = {
        "query": QUERY,
        "history": {
            "revisions": [
                {
                    "name": "worker-new",
                    "created": "2027-01-01T12:01:00Z",
                    "template_annotations": {"checksum/config": "bbbb"},
                }
            ]
        },
        "get": {"configmaps": [{"name": "inferedge-config", "data": {"MAX_WAIT_MS": "500"}}]},
    }
    return False, "", answers[tool]


def hyp_of(system: str) -> str:
    m = re.search(r"Your hypothesis: \*\*([a-z_]+)\*\*", system)
    return m.group(1) if m else ""


def worker_answers(supported: set[str], calls: dict[str, int] | None = None) -> tuple[Any, Any]:
    def tool_plan(system: str, user: str) -> dict:
        h = hyp_of(system)
        if calls is not None:
            calls[h] = calls.get(h, 0) + 1
        t = {
            "capacity": "admission_rejections",
            "worker_health": "workers_ready",
            "cache": "cache_hit_ratio",
            "dependencies": "cache_errors",
            "rollout": "latency_p95",
        }.get(h, "queue_wait_p95")
        return {
            "calls": [
                {
                    "tool": "query",
                    "template": t,
                    "params": {"lane": "interactive", "window": "1m"}
                    if t not in ("workers_ready", "cache_hit_ratio", "cache_errors")
                    else ({"window": "1m"} if t != "workers_ready" else {}),
                }
            ]
        }

    def verdict(system: str, user: str) -> dict:
        return {
            "verdict": "supported" if hyp_of(system) in supported else "refuted",
            "confidence": 0.8,
            "cited": [0],
            "reasoning": "r",
        }

    return tool_plan, verdict


NO_CAUSE = {"items": [], "cause": None, "confidence": 0.2, "reasons": ["nothing explains it"]}


def rubric(cause: str) -> dict:
    items = [
        {
            "hypothesis": cause,
            "about_hypothesis": True,
            "magnitude_explains": True,
            "timing_lines_up": True,
            "alternatives_refuted": True,
        }
    ]
    return {
        "items": items,
        "cause": cause,
        "confidence": 0.9,
        "reasons": ["jump right after the change"],
    }


class Steps:
    def __init__(
        self,
        fix: FixProposal | None = None,
        result: ExperimentResult | Exception = GOOD_RESULT,
        recheck_ok: bool = True,
    ) -> None:
        self.fix, self.result, self.recheck_ok = fix, result, recheck_ok
        self.escalated: list[str] = []
        self.changes: list[str] = []

    async def propose_fix(self, state: IncidentState) -> FixProposal | None:
        return self.fix

    async def run_experiment(self, state: IncidentState, fix: FixProposal) -> ExperimentResult:
        if isinstance(self.result, Exception):
            raise self.result
        return self.result

    def recheck(self, result: ExperimentResult) -> tuple[bool, str]:
        return self.recheck_ok, "" if self.recheck_ok else "SLO not met in staging"

    async def open_change(self, state: IncidentState) -> str:
        self.changes.append(state.incident_id)
        return "https://github.com/example/pull/1"

    async def escalate(self, state: IncidentState, reason: str) -> None:
        self.escalated.append(reason)

    outcome: tuple[bool, str] = (True, "fix live in production, canary healthy")

    async def watch_outcome(self, state: IncidentState) -> tuple[bool, str]:
        return self.outcome


def deps(llm: FakeLLM, steps: Steps) -> Deps:
    async def no_sleep(_: float) -> None:
        return None

    mcp = McpClient(
        {"prometheus-mcp": "http://p/mcp", "k8s-mcp": "http://k/mcp"},
        {"worker": "tok-w"},
        transport=fake_servers,
        sleep=no_sleep,
    )
    return Deps(
        MENUS,
        mcp,
        llm,
        steps.propose_fix,
        steps.run_experiment,
        steps.recheck,
        steps.open_change,
        steps.escalate,
        steps.watch_outcome,
        now=lambda: T0 + timedelta(minutes=25),
        wall_clock=lambda: 1_000.0,
    )


def as_state(out: dict[str, Any]) -> IncidentState:
    return IncidentState.model_validate({k: v for k, v in out.items() if k != "__interrupt__"})


async def run(
    llm: FakeLLM,
    steps: Steps,
    budget: Budget | None = None,
    checkpointer: Any = None,
    thread: str = "t1",
) -> IncidentState:
    """Run until the graph ends or pauses for review (a checkpointer is needed to pause)."""
    g = build_graph(deps(llm, steps), checkpointer or InMemorySaver(serde=checkpoint_serde()))
    state = IncidentState(incident_id="inc-1", alert=ALERT, budget=budget or Budget())
    return as_state(await g.ainvoke(state, {"configurable": {"thread_id": thread}}))


REVERT = FixProposal(fix_id="revert_config", params={"key": "MAX_WAIT_MS", "value": "0"})


async def test_confident_incident_opens_a_change() -> None:
    tp, v = worker_answers({"config_regression"})
    llm = FakeLLM(
        {
            "PlanOut": [{"hypotheses": ["config_regression", "capacity"], "rationale": "r"}],
            "ToolPlan": [tp],
            "WorkerVerdict": [v],
            "Rubric": [rubric("config_regression")],
        }
    )
    steps = Steps(fix=REVERT)
    s = await run(llm, steps)
    assert (
        s.status == "awaiting_review"
        and s.pr_url
        and s.fix == REVERT
        and s.experiment == GOOD_RESULT
    )
    assert [f.hypothesis for f in sorted(s.findings, key=lambda f: f.hypothesis)] == [
        "capacity",
        "config_regression",
    ]
    assert s.judgments[-1].cause == "config_regression" and not steps.escalated
    assert s.model_calls == 6 and s.spent_usd == pytest.approx(
        0.006
    )  # plan + 2x(plan + verdict) + rubric, summed across parallel workers
    assert "MAX_WAIT_MS=500" in s.changes and s.started_at == 1000.0


async def test_inconclusive_round_then_confident() -> None:
    tp, _ = worker_answers(set())
    seen: list[str] = []

    def verdict(system: str, user: str) -> dict:
        seen.append(hyp_of(system))
        return {
            "verdict": "supported" if hyp_of(system) == "rollout" else "refuted",
            "confidence": 0.8,
            "cited": [0],
            "reasoning": "r",
        }

    plans = [
        {"hypotheses": ["config_regression", "capacity"], "rationale": "r1"},
        {"hypotheses": ["rollout", "worker_health"], "rationale": "r2"},
    ]
    llm = FakeLLM(
        {
            "PlanOut": plans,
            "ToolPlan": [tp],
            "WorkerVerdict": [verdict],
            "Rubric": [NO_CAUSE, rubric("rollout")],
        }
    )
    s = await run(llm, Steps(fix=FixProposal(fix_id="scale_workers", params={"replicas": "2"})))
    # round 1: nothing supported -> inconclusive; round 2: rollout is the cause,
    # but the proposed fix doesn't match it, so it is rejected
    assert len(s.plans) == 2 and [j.outcome for j in s.judgments] == ["inconclusive", "confident"]
    assert (
        {f.round for f in s.findings} == {1, 2}
        and s.status == "escalated"
        and "fix rejected" in (s.escalation_reason or "")
    )


async def test_two_inconclusive_rounds_escalate() -> None:
    tp, v = worker_answers(set())
    llm = FakeLLM(
        {
            "PlanOut": [{"hypotheses": ["config_regression", "capacity"], "rationale": "r"}] * 2,
            "ToolPlan": [tp],
            "WorkerVerdict": [v],
            "Rubric": [NO_CAUSE, NO_CAUSE],
        }
    )
    steps = Steps(fix=REVERT)
    s = await run(llm, steps)
    assert (
        s.status == "escalated"
        and len(s.plans) == 2
        and steps.escalated
        and "need exactly 1" in steps.escalated[0]
        and not steps.changes
    )


@pytest.mark.parametrize(
    ("steps", "reason"),
    [
        (Steps(fix=None), "no automatic fix"),
        (
            Steps(fix=FixProposal(fix_id="scale_workers", params={"replicas": "2"})),
            "fix rejected: fix_wrong_cause",
        ),
        (
            Steps(
                fix=FixProposal(
                    fix_id="revert_config", params={"key": "MAX_WAIT_MS", "value": "900"}
                )
            ),
            "fix rejected: param_out_of_range",
        ),
        (Steps(fix=REVERT, result=RuntimeError("bench-mcp down")), "experiment couldn't run"),
        (Steps(fix=REVERT, recheck_ok=False), "re-check failed: SLO not met"),
    ],
    ids=[
        "no fix",
        "fix for the wrong cause",
        "value out of range",
        "experiment can't run",
        "re-check fails",
    ],
)
async def test_nothing_unverified_reaches_a_change(steps: Steps, reason: str) -> None:
    tp, v = worker_answers({"config_regression"})
    llm = FakeLLM(
        {
            "PlanOut": [{"hypotheses": ["config_regression", "capacity"], "rationale": "r"}],
            "ToolPlan": [tp],
            "WorkerVerdict": [v],
            "Rubric": [rubric("config_regression")],
        }
    )
    s = await run(llm, steps)
    assert (
        s.status == "escalated"
        and reason in (s.escalation_reason or "")
        and not steps.changes
        and s.pr_url is None
    )


async def test_budget_exhausted_escalates() -> None:
    tp, v = worker_answers({"config_regression"})
    llm = FakeLLM(
        {
            "PlanOut": [{"hypotheses": ["config_regression", "capacity"], "rationale": "r"}],
            "ToolPlan": [tp],
            "WorkerVerdict": [v],
            "Rubric": [rubric("config_regression")],
        }
    )
    steps = Steps(fix=REVERT)
    s = await run(llm, steps, budget=Budget(max_model_calls=3))
    assert (
        s.status == "escalated" and not steps.changes and s.model_calls <= 5
    )  # parallel workers may each use their share


async def test_provider_outage_lowers_confidence_never_crashes() -> None:
    down = LLMUnavailable("overloaded")
    llm = FakeLLM(
        {
            "PlanOut": [lambda s, u: down],
            "ToolPlan": [lambda s, u: down],
            "Rubric": [lambda s, u: down],
        }
    )
    steps = Steps(fix=REVERT)
    s = await run(llm, steps)
    assert s.plans[0].hypotheses == [
        "capacity",
        "config_regression",
        "worker_health",
    ]  # runbook fallback
    assert all(
        f.verdict == "not_checked" and "model unavailable" in (f.error or "") for f in s.findings
    )
    assert (
        s.status == "escalated"
        and "hypotheses checked" in (s.escalation_reason or "")
        and not steps.changes
    )


class Crash(RuntimeError):
    pass


async def test_resume_after_a_crash_reuses_finished_workers() -> None:
    calls: dict[str, int] = {}
    tp, v = worker_answers({"config_regression"}, calls)
    crashes = {"left": 3}  # the worker node's RetryPolicy tries 3 times

    def crashing_plan(system: str, user: str) -> dict:
        if hyp_of(system) == "capacity" and crashes["left"] > 0:
            crashes["left"] -= 1
            raise Crash("orchestrator killed mid-incident")
        return tp(system, user)

    llm = FakeLLM(
        {
            "PlanOut": [{"hypotheses": ["config_regression", "capacity"], "rationale": "r"}],
            "ToolPlan": [crashing_plan],
            "WorkerVerdict": [v],
            "Rubric": [rubric("config_regression")],
        }
    )
    steps = Steps(fix=REVERT)
    saver = InMemorySaver(serde=checkpoint_serde())
    g = build_graph(deps(llm, steps), saver)
    cfg = {"configurable": {"thread_id": "crash-1"}}
    with pytest.raises(Crash):
        await g.ainvoke(IncidentState(incident_id="inc-1", alert=ALERT), cfg)
    assert calls == {"config_regression": 1}  # finished before the crash
    s = as_state(await g.ainvoke(None, cfg))  # resume from the checkpoint
    assert s.status == "awaiting_review" and calls == {
        "config_regression": 1,
        "capacity": 1,
    }  # config_regression not re-run


async def test_budget_spent_before_round_two_escalates_without_replanning() -> None:
    """Round 1 uses all 6 calls (plan, 2 workers x 2, rubric) and is inconclusive.
    The plan node checks the budget first and escalates instead of calling the planner."""
    tp, v = worker_answers(set())
    llm = FakeLLM(
        {
            "PlanOut": [{"hypotheses": ["config_regression", "capacity"], "rationale": "r"}] * 2,
            "ToolPlan": [tp],
            "WorkerVerdict": [v],
            "Rubric": [NO_CAUSE, NO_CAUSE],
        }
    )
    s = await run(llm, Steps(fix=REVERT), budget=Budget(max_model_calls=6))
    assert s.status == "escalated" and "budget exhausted" in (s.escalation_reason or "")
    assert [c[0] for c in llm.calls].count("PlanOut") == 1 and len(s.plans) == 1


def confident_llm() -> FakeLLM:
    tp, v = worker_answers({"config_regression"})
    return FakeLLM(
        {
            "PlanOut": [{"hypotheses": ["config_regression", "capacity"], "rationale": "r"}],
            "ToolPlan": [tp],
            "WorkerVerdict": [v],
            "Rubric": [rubric("config_regression")],
        }
    )


@pytest.mark.parametrize(
    ("decision", "outcome", "status", "escalated"),
    [
        ({"merged": True}, (True, "fix live in production, canary healthy"), "resolved", False),
        (
            {"merged": True},
            (False, "the canary was rolled back (rollout Degraded)"),
            "escalated",
            True,
        ),
        ({"merged": False, "reason": "closed by a reviewer"}, (True, ""), "abandoned", False),
    ],
    ids=["merged and healthy", "merged, canary rolled back", "closed without merging"],
)
async def test_review_pause_then_outcome(
    decision: dict, outcome: tuple[bool, str], status: str, escalated: bool
) -> None:
    steps = Steps(fix=REVERT)
    steps.outcome = outcome
    g = build_graph(deps(confident_llm(), steps), InMemorySaver(serde=checkpoint_serde()))
    cfg = {"configurable": {"thread_id": "review-1"}}
    paused = await g.ainvoke(IncidentState(incident_id="inc-1", alert=ALERT), cfg)
    assert paused["__interrupt__"][0].value == {
        "incident_id": "inc-1",
        "pr_url": "https://github.com/example/pull/1",
    }
    assert as_state(paused).status == "awaiting_review"
    s = as_state(await g.ainvoke(Command(resume=decision), cfg))
    assert s.status == status and bool(steps.escalated) is escalated
    if escalated:
        assert "canary was rolled back" in (s.escalation_reason or "")
