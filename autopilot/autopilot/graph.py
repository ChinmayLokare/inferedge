"""The incident graph (design.md 8.1), built with LangGraph.

Nodes are thin wrappers: each reads the state, calls a plain function
(planner, worker, judge, or an injected step) and returns a state update.

    context -> plan -> Send(worker) x N -> judge
    judge: confident -> propose -> experiment -> recheck -> change
           -> await_review (interrupt until the PR is merged or closed)
           -> merged: outcome (canary healthy: resolved; rolled back: escalate)
           -> closed: abandoned
           inconclusive (rounds left) -> plan;   escalate -> escalate -> END
    Any step that can't go on safely routes to escalate (design.md 8.9).
"""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.graph import END, START, StateGraph
from langgraph.types import RetryPolicy, Send, interrupt
from pydantic import BaseModel

from autopilot.budget import BudgetExhausted, BudgetTracker
from autopilot.judge import judge
from autopilot.llm import LLM
from autopilot.mcp_client import McpClient
from autopilot.menus import FixRejected, Menus
from autopilot.planner import plan, recent_changes
from autopilot.schemas import (
    AlertContext,
    Budget,
    ExperimentResult,
    Finding,
    FixProposal,
    IncidentState,
)
from autopilot.worker import LOOKBACK, run_worker

# Steps filled in by later M4 steps (7: propose, experiment, recheck;
# 8: change, escalate); tests inject fakes.
ProposeFix = Callable[[IncidentState], Awaitable[FixProposal | None]]
RunExperiment = Callable[[IncidentState, FixProposal], Awaitable[ExperimentResult]]
Recheck = Callable[[ExperimentResult], tuple[bool, str]]
OpenChange = Callable[[IncidentState], Awaitable[str]]
Escalate = Callable[[IncidentState, str], Awaitable[None]]
WatchOutcome = Callable[[IncidentState], Awaitable[tuple[bool, str]]]


# Autopilot's own types that checkpoints store. LangGraph only restores types
# it is told about (unregistered types will be refused in a future version),
# so every checkpointer uses this serializer.
CHECKPOINT_TYPES = [
    ("autopilot.schemas", name)
    for name in (
        "AlertContext",
        "Budget",
        "Plan",
        "Evidence",
        "Finding",
        "Judgment",
        "FixProposal",
        "ExperimentResult",
        "IncidentState",
    )
] + [("autopilot.graph", "WorkerInput")]


def checkpoint_serde() -> JsonPlusSerializer:
    return JsonPlusSerializer(allowed_msgpack_modules=CHECKPOINT_TYPES)


@dataclass
class Deps:
    menus: Menus
    mcp: McpClient
    llm: LLM
    propose_fix: ProposeFix
    run_experiment: RunExperiment
    recheck: Recheck
    open_change: OpenChange
    escalate: Escalate
    watch_outcome: WatchOutcome
    now: Callable[[], datetime] = lambda: datetime.now(UTC)
    wall_clock: Callable[[], float] = time.time
    extra: dict[str, Any] = field(default_factory=dict)


class WorkerInput(BaseModel):
    """What one Send carries to a worker."""

    incident_id: str
    alert: AlertContext
    budget: Budget
    hypothesis: str
    round: int
    spent_usd: float
    model_calls: int
    started_at: float


def _tracker(
    deps: Deps, budget: Budget, calls: int, spent: float, started_at: float
) -> BudgetTracker:
    return BudgetTracker(
        budget, clock=deps.wall_clock, model_calls=calls, spent_usd=spent, started=started_at
    )


def _current_findings(state: IncidentState) -> list[Finding]:
    r = len(state.plans)
    return [f for f in state.findings if f.round == r]


def build_graph(deps: Deps, checkpointer: Any = None) -> Any:
    async def context(state: IncidentState) -> dict[str, Any]:
        started = state.started_at or deps.wall_clock()
        window = (state.alert.window_start - LOOKBACK, min(state.alert.window_end, deps.now()))
        return {
            "started_at": started,
            "changes": (await recent_changes(deps.mcp, state.incident_id, window))[:4000],
        }

    async def plan_node(state: IncidentState) -> dict[str, Any]:
        tracker = _tracker(deps, state.budget, state.model_calls, state.spent_usd, state.started_at)
        round_no = len(state.plans) + 1
        try:
            tracker.check(round_no - 1)
        except BudgetExhausted as exc:
            return {"escalation_reason": str(exc)}
        previous = _current_findings(state) if state.plans else None
        last = state.judgments[-1] if state.judgments else None
        p, _ = await plan(
            round_no, state.alert, state.changes, deps.menus, deps.llm, tracker, previous, last
        )
        return {
            "plans": [*state.plans, p],
            "spent_usd": tracker.spent_usd - state.spent_usd,
            "model_calls": tracker.model_calls - state.model_calls,
        }

    def fan_out(state: IncidentState) -> list[Send] | Literal["escalate"]:
        if state.escalation_reason:
            return "escalate"
        p = state.plans[-1]
        return [
            Send(
                "worker",
                WorkerInput(
                    incident_id=state.incident_id,
                    alert=state.alert,
                    budget=state.budget,
                    hypothesis=h,
                    round=p.round,
                    spent_usd=state.spent_usd,
                    model_calls=state.model_calls,
                    started_at=state.started_at,
                ),
            )
            for h in p.hypotheses
        ]

    async def worker_node(state: WorkerInput) -> dict[str, Any]:
        w = state
        tracker = _tracker(deps, w.budget, w.model_calls, w.spent_usd, w.started_at)
        f = await run_worker(
            w.hypothesis,
            w.alert,
            deps.menus,
            deps.mcp,
            deps.llm,
            tracker,
            w.incident_id,
            deps.now(),
            w.round - 1,
        )
        f = f.model_copy(update={"round": w.round})
        return {
            "findings": [f],
            "spent_usd": tracker.spent_usd - w.spent_usd,
            "model_calls": tracker.model_calls - w.model_calls,
        }

    async def judge_node(state: IncidentState) -> dict[str, Any]:
        tracker = _tracker(deps, state.budget, state.model_calls, state.spent_usd, state.started_at)
        p = state.plans[-1]
        try:
            tracker.check(p.round - 1)
        except BudgetExhausted as exc:
            return {"escalation_reason": str(exc)}
        j = await judge(
            p,
            _current_findings(state),
            state.alert,
            deps.mcp,
            deps.llm,
            tracker,
            state.incident_id,
            p.round,
            state.budget.max_rounds,
        )
        update: dict[str, Any] = {
            "judgments": [*state.judgments, j],
            "spent_usd": tracker.spent_usd - state.spent_usd,
            "model_calls": tracker.model_calls - state.model_calls,
        }
        if j.outcome == "escalate":
            update["escalation_reason"] = "judge: " + "; ".join(j.reasons[-3:])
        return update

    def after_judge(state: IncidentState) -> Literal["propose", "plan", "escalate"]:
        if state.escalation_reason or not state.judgments:
            return "escalate"
        outcome = state.judgments[-1].outcome
        if outcome == "confident":
            return "propose"
        return (
            "plan"
            if outcome == "inconclusive" and len(state.plans) < state.budget.max_rounds
            else "escalate"
        )

    async def propose(state: IncidentState) -> dict[str, Any]:
        cause = state.judgments[-1].cause or ""
        fix = await deps.propose_fix(state)
        if fix is None:
            return {"escalation_reason": f"no automatic fix for {cause}"}
        try:
            deps.menus.validate_fix(fix, cause)
        except FixRejected as exc:
            return {"escalation_reason": f"fix rejected: {exc}"}
        return {"fix": fix}

    async def experiment(state: IncidentState) -> dict[str, Any]:
        assert state.fix is not None
        try:
            result = await deps.run_experiment(state, state.fix)
        except Exception as exc:  # noqa: BLE001 - nothing reaches production unverified: escalate
            return {"escalation_reason": f"experiment couldn't run: {str(exc)[:300]}"}
        ok, why = deps.recheck(result)
        update: dict[str, Any] = {"experiment": result}
        if not ok:
            update["escalation_reason"] = f"re-check failed: {why}"
        return update

    async def change(state: IncidentState) -> dict[str, Any]:
        try:
            url = await deps.open_change(state)
        except Exception as exc:  # noqa: BLE001 - no PR means a human takes over
            return {"escalation_reason": f"couldn't open the pull request: {str(exc)[:300]}"}
        return {"pr_url": url, "status": "awaiting_review"}

    def await_review(state: IncidentState) -> dict[str, Any]:
        """Pause until the PR is merged or closed (design.md 8.7). The runner
        polls GitHub and resumes with {"merged": bool}."""
        decision = interrupt({"incident_id": state.incident_id, "pr_url": state.pr_url})
        if isinstance(decision, dict) and decision.get("merged"):
            return {"outcome": "merged"}
        why = (
            decision.get("reason", "closed without merging")
            if isinstance(decision, dict)
            else "closed"
        )
        return {"status": "abandoned", "outcome": str(why)[:500]}

    async def outcome(state: IncidentState) -> dict[str, Any]:
        ok, what = await deps.watch_outcome(state)
        if ok:
            return {"status": "resolved", "outcome": what}
        return {"outcome": what, "escalation_reason": f"after the merge: {what}"}

    async def escalate(state: IncidentState) -> dict[str, Any]:
        reason = state.escalation_reason or "escalated"
        await deps.escalate(state, reason)
        return {"status": "escalated", "escalation_reason": reason}

    def route_or_escalate(next_node: str) -> Callable[[IncidentState], str]:
        return lambda s: "escalate" if s.escalation_reason else next_node

    g = StateGraph(IncidentState)
    g.add_node("context", context, retry_policy=RetryPolicy(max_attempts=3))
    g.add_node("plan", plan_node)
    g.add_node(
        "worker",
        worker_node,
        input_schema=WorkerInput,
        retry_policy=RetryPolicy(
            max_attempts=3, retry_on=lambda e: not isinstance(e, KeyboardInterrupt)
        ),
    )
    g.add_node("judge", judge_node)
    g.add_node("propose", propose)
    g.add_node("experiment", experiment)
    g.add_node("change", change)
    g.add_node("await_review", await_review)
    g.add_node("outcome", outcome)
    g.add_node("escalate", escalate)
    g.add_edge(START, "context")
    g.add_edge("context", "plan")
    g.add_conditional_edges("plan", fan_out, ["worker", "escalate"])
    g.add_edge("worker", "judge")
    g.add_conditional_edges("judge", after_judge, ["propose", "plan", "escalate"])
    g.add_conditional_edges("propose", route_or_escalate("experiment"), ["experiment", "escalate"])
    g.add_conditional_edges("experiment", route_or_escalate("change"), ["change", "escalate"])
    g.add_conditional_edges(
        "change", route_or_escalate("await_review"), ["await_review", "escalate"]
    )
    g.add_conditional_edges(
        "await_review", lambda s: "outcome" if s.outcome == "merged" else END, ["outcome", END]
    )
    g.add_conditional_edges("outcome", route_or_escalate(END), [END, "escalate"])
    g.add_edge("escalate", END)
    return g.compile(checkpointer=checkpointer)
