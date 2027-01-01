"""The planner (design.md 8.3): the alert plus recent changes in, a Plan out.

Recent changes (production's worker revisions and config) are gathered by code
through k8s-mcp and shown to the model as data. If the model's plan is invalid
twice, the runbook order in config is used instead (design.md 8.9).
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from pydantic import BaseModel, Field

from autopilot.budget import BudgetTracker
from autopilot.evidence import evidence_from_k8s
from autopilot.llm import LLM, InvalidOutput, LLMUnavailable, structured_with_repair
from autopilot.mcp_client import McpClient, McpError, ToolRefused, as_prompt_content
from autopilot.menus import Menus
from autopilot.schemas import AlertContext, Finding, HypothesisId, Judgment, Plan

PROMPTS = Path(__file__).with_name("prompts")


class PlanOut(BaseModel):
    """What the model returns; `round` is set by code."""

    hypotheses: list[HypothesisId] = Field(
        min_length=2, max_length=5, description="2 to 5 hypotheses from the menu, most likely first"
    )
    rationale: str = Field(max_length=1000)


async def recent_changes(
    mcp: McpClient, incident_id: str, window: tuple[datetime, datetime]
) -> str:
    """Worker revisions and the config's fix-menu keys, as data for the planner."""
    parts: list[str] = []
    calls = [
        ("history", {"kind": "rollout", "namespace": "inferedge", "name": "worker"}),
        ("get", {"kind": "configmap", "namespace": "inferedge", "name": "inferedge-config"}),
    ]
    for tool, args in calls:
        try:
            result = await mcp.call("k8s-mcp", tool, args, "worker", incident_id)
        except (ToolRefused, McpError) as exc:
            parts.append(f"{tool} unavailable: {str(exc)[:160]}")
            continue
        parts.append(evidence_from_k8s(tool, args, result, window).summary)
    return (
        "<recent_changes>\n"
        + as_prompt_content("k8s-mcp", "recent", "\n".join(parts))
        + "\n</recent_changes>"
    )


def _findings_block(findings: list[Finding], judgment: Judgment | None) -> str:
    rows = [
        {
            "hypothesis": f.hypothesis,
            "verdict": f.verdict,
            "confidence": f.confidence,
            "error": f.error,
        }
        for f in findings
    ]
    body = {"findings": rows, "judge_reasons": judgment.reasons if judgment else []}
    return "<previous_findings>\n" + json.dumps(body, ensure_ascii=False) + "\n</previous_findings>"


async def plan(
    round_no: int,
    alert: AlertContext,
    changes: str,
    menus: Menus,
    llm: LLM,
    budget: BudgetTracker,
    previous: list[Finding] | None = None,
    judgment: Judgment | None = None,
) -> tuple[Plan, bool]:
    """Return (plan, used_fallback)."""
    menu = "\n".join(f"- `{h.id}`: {h.description}" for h in menus.hypotheses.values())
    note = (
        "This is round 1."
        if round_no == 1
        else f"This is round {round_no}: the previous round was inconclusive; "
        "use the findings below to choose what to check now."
    )
    system = (PROMPTS / "planner.md").read_text(encoding="utf-8").format(menu=menu, round_note=note)
    user = (
        "<alert>\n"
        + json.dumps(alert.model_dump(mode="json"), ensure_ascii=False)
        + "\n</alert>\n"
        + changes
    )
    if previous:
        user += "\n" + _findings_block(previous, judgment)
    try:
        out = await structured_with_repair(llm, system, user, PlanOut, budget, round_no - 1)
    except (InvalidOutput, LLMUnavailable) as exc:
        why = "fallback runbook order: the planner's output was invalid twice "
        why += f"or the model was unavailable ({str(exc)[:200]})"
        fallback = {"round": round_no, "hypotheses": list(menus.fallback_plan), "rationale": why}
        return Plan.model_validate(fallback), True
    return Plan(round=round_no, hypotheses=out.hypotheses, rationale=out.rationale), False
