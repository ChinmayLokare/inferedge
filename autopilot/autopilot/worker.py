"""Hypothesis workers (design.md 8.4). Plain code around two model calls:

1. the model picks up to 4 read-only tool calls from its hypothesis's subset;
   code checks each call and sets the absolute time window from the alert;
2. the model reads the evidence (built by code from the real results,
   labelled as data) and returns a verdict citing evidence by number; code
   attaches exactly the cited items to the Finding.

So every number in a Finding is what a tool returned, and the judge can re-run it.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from autopilot.budget import BudgetExhausted, BudgetTracker
from autopilot.evidence import evidence_from_k8s, evidence_from_query
from autopilot.llm import LLM, InvalidOutput, LLMUnavailable, structured_with_repair
from autopilot.mcp_client import McpClient, McpError, ToolRefused, as_prompt_content
from autopilot.menus import Menus
from autopilot.schemas import AlertContext, Evidence, Finding

WORKER_TIMEOUT_S = 60  # design 8.4
MAX_CALLS = 4
LOOKBACK = timedelta(minutes=30)  # queries start this long before the alert window
PROMPTS = Path(__file__).with_name("prompts")
INVESTIGATED_NAMESPACE = "inferedge"

# Template params a worker may set (the rest of the query is fixed by the template).
TEMPLATE_PARAMS = {
    "lane": ["interactive", "bulk", "generate"],
    "window": ["1m", "5m", "15m", "30m"],
    "sli": ["interactive_latency", "interactive_availability", "job_completion"],
    "slo_window": ["5m", "30m", "1h", "6h"],
}


class ToolCall(BaseModel):
    tool: Literal["query", "get", "logs", "history"]
    template: str = Field(default="", description="for query: a template name from your list")
    params: dict[str, str] = Field(default={}, description="for query: the template's params")
    kind: str = Field(
        default="",
        description="for get/history: deployment, rollout, pod, configmap, service or replicaset",
    )
    name: str = Field(
        default="", description="for get/history/logs: object or pod name (optional for get)"
    )


class ToolPlan(BaseModel):
    calls: list[ToolCall] = Field(min_length=1, max_length=MAX_CALLS)


class WorkerVerdict(BaseModel):
    verdict: Literal["supported", "refuted", "inconclusive"]
    confidence: float = Field(ge=0, le=1)
    cited: list[int] = Field(
        default=[], description="numbers of the evidence items the verdict rests on"
    )
    reasoning: str = Field(max_length=800)


def _prompt(name: str, **kw: str) -> str:
    return (PROMPTS / f"{name}.md").read_text(encoding="utf-8").format(**kw)


def _alert_block(alert: AlertContext) -> str:
    return (
        "<alert>\n" + json.dumps(alert.model_dump(mode="json"), ensure_ascii=False) + "\n</alert>"
    )


def query_window(alert: AlertContext, now: datetime) -> tuple[datetime, int]:
    """The absolute window every query uses: from LOOKBACK before the alert
    window to its end (or now, if earlier), in whole minutes up to 360."""
    end = min(alert.window_end, now)
    minutes = int(min(360, max(5, (end - (alert.window_start - LOOKBACK)).total_seconds() // 60)))
    return end, minutes


def mcp_args(call: ToolCall, alert: AlertContext, now: datetime) -> tuple[str, str, dict[str, Any]]:
    """The (server, tool, args) for a planned call. Time is set here, not by the model."""
    if call.tool == "query":
        end, minutes = query_window(alert, now)
        return (
            "prometheus-mcp",
            "query",
            {
                "template": call.template,
                "params": call.params,
                "minutes": minutes,
                "end": end.astimezone(UTC).isoformat().replace("+00:00", "Z"),
            },
        )
    args: dict[str, Any] = {"namespace": INVESTIGATED_NAMESPACE}
    if call.tool in ("get", "history"):
        args["kind"] = call.kind
    if call.name:
        args["pod" if call.tool == "logs" else "name"] = call.name
    if call.tool == "logs":
        args["minutes"] = 30
    return "k8s-mcp", call.tool, args


def check_call(call: ToolCall, menus: Menus, hypothesis: str) -> str:
    """'' if the call is in the hypothesis's subset, else why not."""
    h = menus.hypotheses[hypothesis]
    if call.tool == "query":
        if call.template not in h.prometheus_templates:
            return f"template {call.template!r} is not in {hypothesis}'s list"
        return ""
    if call.tool not in h.k8s_tools:
        return f"tool {call.tool!r} is not in {hypothesis}'s tools"
    return ""


async def run_worker(
    hypothesis: str,
    alert: AlertContext,
    menus: Menus,
    mcp: McpClient,
    llm: LLM,
    budget: BudgetTracker,
    incident_id: str,
    now: datetime,
    rounds_done: int = 0,
) -> Finding:
    """Investigate one hypothesis and return one Finding. Never raises:
    failures become a `not_checked` finding with the error (design 8.9)."""
    spent_before = budget.spent_usd
    try:
        return await asyncio.wait_for(
            _investigate(
                hypothesis,
                alert,
                menus,
                mcp,
                llm,
                budget,
                incident_id,
                now,
                rounds_done,
                spent_before,
            ),
            WORKER_TIMEOUT_S,
        )
    except TimeoutError:
        return _not_checked(
            hypothesis,
            f"worker timed out after {WORKER_TIMEOUT_S} s",
            budget.spent_usd - spent_before,
        )
    except BudgetExhausted as exc:
        return _not_checked(hypothesis, str(exc), budget.spent_usd - spent_before)
    except InvalidOutput as exc:
        return _not_checked(
            hypothesis, f"invalid model output twice: {exc}"[:900], budget.spent_usd - spent_before
        )
    except LLMUnavailable as exc:
        return _not_checked(
            hypothesis, f"model unavailable: {exc}"[:900], budget.spent_usd - spent_before
        )


def _not_checked(hypothesis: str, error: str, cost: float) -> Finding:
    return Finding.model_validate(
        {
            "hypothesis": hypothesis,
            "verdict": "not_checked",
            "evidence": [],
            "confidence": 0.0,
            "cost_usd": round(max(cost, 0.0), 6),
            "error": error[:900],
        }
    )


async def _investigate(
    hypothesis: str,
    alert: AlertContext,
    menus: Menus,
    mcp: McpClient,
    llm: LLM,
    budget: BudgetTracker,
    incident_id: str,
    now: datetime,
    rounds_done: int,
    spent_before: float,
) -> Finding:
    h = menus.hypotheses[hypothesis]
    system = _prompt(
        "worker_plan",
        hypothesis=hypothesis,
        description=h.description,
        templates=", ".join(h.prometheus_templates) or "none",
        template_params=json.dumps(TEMPLATE_PARAMS),
        k8s_tools=", ".join(h.k8s_tools) or "none",
    )
    plan = await structured_with_repair(
        llm, system, _alert_block(alert), ToolPlan, budget, rounds_done
    )

    evidence: list[Evidence] = []
    notes: list[str] = []
    window = (alert.window_start - LOOKBACK, min(alert.window_end, now))
    for call in plan.calls:
        why_not = check_call(call, menus, hypothesis)
        if why_not:
            notes.append(f"skipped: {why_not}")
            continue
        server, tool, args = mcp_args(call, alert, now)
        try:
            result = await mcp.call(server, tool, args, "worker", incident_id)
        except ToolRefused as exc:
            notes.append(f"{server}.{tool} refused: {exc.reason}")
            continue
        except McpError as exc:
            notes.append(f"{server}.{tool} failed: {str(exc)[:200]}")
            continue
        if tool == "query":
            evidence.append(evidence_from_query(args, result))
        elif tool == "logs":
            evidence.append(
                Evidence(
                    tool="k8s-mcp.logs",
                    params={k: str(v) for k, v in args.items()},
                    start=window[0],
                    end=window[1],
                    summary=str(result.get("log", ""))[-1000:],
                    values={"lines": float(result.get("lines", 0))},
                )
            )
        else:
            evidence.append(evidence_from_k8s(tool, args, result, window))

    if not evidence:
        return _not_checked(
            hypothesis,
            "no evidence: " + ("; ".join(notes) or "no valid calls"),
            budget.spent_usd - spent_before,
        )

    numbered = "\n".join(
        f"[{i}] "
        + as_prompt_content(
            e.tool.split(".")[0],
            e.tool.split(".")[-1],
            {
                "template": e.template,
                "params": e.params,
                "start": e.start.isoformat(),
                "end": e.end.isoformat(),
                "summary": e.summary,
                "values": e.values,
            },
        )
        for i, e in enumerate(evidence)
    )
    user = (
        _alert_block(alert)
        + "\n\nEvidence:\n"
        + numbered
        + ("\n\nNotes: " + "; ".join(notes) if notes else "")
    )

    def cites_evidence(v: WorkerVerdict) -> None:
        bad = [i for i in v.cited if not 0 <= i < len(evidence)]
        if bad:
            raise ValueError(f"cited evidence numbers {bad} don't exist (0 to {len(evidence) - 1})")
        if v.verdict in ("supported", "refuted") and not v.cited:
            raise ValueError(f"a {v.verdict} verdict must cite at least one evidence number")

    verdict = await structured_with_repair(
        llm,
        _prompt("worker_verdict", hypothesis=hypothesis, description=h.description),
        user,
        WorkerVerdict,
        budget,
        rounds_done,
        cites_evidence,
    )
    cited = [evidence[i] for i in dict.fromkeys(verdict.cited)]
    if cited:
        kept = cited
    else:
        kept = evidence[:1] if verdict.verdict == "inconclusive" else []
    return Finding.model_validate(
        {
            "hypothesis": hypothesis,
            "verdict": verdict.verdict,
            "evidence": kept,
            "confidence": verdict.confidence,
            "cost_usd": round(budget.spent_usd - spent_before, 6),
            "error": "; ".join(notes)[:900] or None,
        }
    )
