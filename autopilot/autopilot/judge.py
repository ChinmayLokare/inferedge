"""The judge (design.md 8.5). Code checks first, the model's rubric second,
and code decides the outcome.

1. Re-run every cited prometheus-mcp query (same template, params, absolute
   range) and require each value to match within 2%. A finding that doesn't
   match is discarded; a re-run that can't run escalates (CLAUDE.md: if a
   check can't run, a human decides).
2. The model answers the rubric for the findings that passed.
3. `decide` (plain code): confident only with exactly one supported cause
   that passed its checks and all four rubric answers, and the planner's top
   two hypotheses checked; else inconclusive (replan) or escalate.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from autopilot.budget import BudgetTracker
from autopilot.evidence import evidence_from_query, query_args_for
from autopilot.llm import LLM, InvalidOutput, LLMUnavailable, structured_with_repair
from autopilot.mcp_client import McpClient, McpError, ToolRefused
from autopilot.schemas import AlertContext, Finding, HypothesisId, Judgment, Plan

PROMPTS = Path(__file__).with_name("prompts")
TOLERANCE = 0.02  # design 8.5: values must match within 2%
MIN_CHECKED = 2  # design 8.9: fewer hypotheses checked -> escalate


def values_match(a: float, b: float, tol: float = TOLERANCE) -> bool:
    """Within `tol` of the larger magnitude; two near-zero values match."""
    scale = max(abs(a), abs(b))
    return scale < 1e-9 or abs(a - b) <= tol * scale


@dataclass
class CheckResult:
    passed: list[Finding] = field(default_factory=list)
    discarded: list[tuple[Finding, str]] = field(default_factory=list)
    could_not_run: list[str] = field(default_factory=list)


async def rerun_checks(findings: list[Finding], mcp: McpClient, incident_id: str) -> CheckResult:
    """Deterministic checks on every supported or refuted finding's
    prometheus evidence. k8s evidence (restarts, revisions) isn't re-runnable
    over a past range, so it isn't re-checked."""
    out = CheckResult()
    for f in findings:
        if f.verdict not in ("supported", "refuted"):
            out.passed.append(f)
            continue
        problem = ""
        for ev in f.evidence:
            if ev.tool != "prometheus-mcp.query":
                continue
            args = query_args_for(ev)
            try:
                again = evidence_from_query(
                    args, await mcp.call("prometheus-mcp", "query", args, "worker", incident_id)
                )
            except (ToolRefused, McpError) as exc:
                out.could_not_run.append(
                    f"{f.hypothesis}: re-run of {ev.template} failed: {str(exc)[:160]}"
                )
                problem = "could not run"
                break
            for key, value in ev.values.items():
                if key not in again.values or not values_match(value, again.values[key]):
                    problem = f"{ev.template} {key}: cited {value}, re-run {again.values.get(key)}"
                    break
            if problem:
                break
        if not problem:
            out.passed.append(f)
        elif problem != "could not run":
            out.discarded.append((f, problem))
    return out


class RubricItem(BaseModel):
    hypothesis: HypothesisId
    about_hypothesis: bool
    magnitude_explains: bool
    timing_lines_up: bool
    alternatives_refuted: bool


class Rubric(BaseModel):
    items: list[RubricItem] = Field(max_length=6)
    cause: HypothesisId | None
    confidence: float = Field(ge=0, le=1)
    reasons: list[str] = Field(max_length=10)


def decide(
    plan: Plan, checks: CheckResult, rubric: Rubric | None, round_no: int, max_rounds: int
) -> Judgment:
    """The outcome, by rule (design 8.5, 8.9)."""
    reasons = [f"discarded {f.hypothesis}: {why}" for f, why in checks.discarded]
    if checks.could_not_run:
        return Judgment(
            outcome="escalate",
            cause=None,
            confidence=0.0,
            checks_passed=False,
            reasons=[
                *reasons,
                *checks.could_not_run,
                "a deterministic check couldn't run: a human decides",
            ][:20],
        )
    checked = [f for f in checks.passed if f.verdict != "not_checked"]
    last: Literal["inconclusive", "escalate"] = (
        "escalate" if round_no >= max_rounds else "inconclusive"
    )
    if len(checked) < MIN_CHECKED:
        return Judgment(
            outcome="escalate",
            cause=None,
            confidence=0.0,
            checks_passed=not checks.discarded,
            reasons=[*reasons, f"only {len(checked)} hypotheses checked (need {MIN_CHECKED})"][:20],
        )
    supported = [f for f in checked if f.verdict == "supported"]
    top_two = plan.hypotheses[:2]
    top_checked = all(any(f.hypothesis == h for f in checked) for h in top_two)
    checks_ok = not checks.discarded
    if rubric is not None:
        reasons += rubric.reasons
    if len(supported) != 1:
        return Judgment(
            outcome=last,
            cause=None,
            confidence=0.0,
            checks_passed=checks_ok,
            reasons=[*reasons, f"{len(supported)} hypotheses supported (need exactly 1)"][:20],
        )
    cause = supported[0].hypothesis
    item = next((i for i in (rubric.items if rubric else []) if i.hypothesis == cause), None)
    rubric_ok = (
        rubric is not None
        and rubric.cause == cause
        and item is not None
        and all(
            [
                item.about_hypothesis,
                item.magnitude_explains,
                item.timing_lines_up,
                item.alternatives_refuted,
            ]
        )
    )
    if not (rubric_ok and top_checked and checks_ok):
        why = [] if rubric_ok else ["the rubric doesn't confirm it"]
        why += (
            [] if top_checked else [f"the planner's top hypotheses {top_two} weren't all checked"]
        )
        why += [] if checks_ok else ["a cited value didn't match its re-run"]
        return Judgment(
            outcome=last,
            cause=None,
            confidence=0.0,
            checks_passed=checks_ok,
            reasons=[*reasons, f"{cause} supported but: " + "; ".join(why)][:20],
        )
    confidence = round(min(supported[0].confidence, rubric.confidence if rubric else 0.0), 3)
    return Judgment(
        outcome="confident",
        cause=cause,
        confidence=confidence,
        checks_passed=True,
        reasons=reasons[:20],
    )


async def judge(
    plan: Plan,
    findings: list[Finding],
    alert: AlertContext,
    mcp: McpClient,
    llm: LLM,
    budget: BudgetTracker,
    incident_id: str,
    round_no: int,
    max_rounds: int,
) -> Judgment:
    checks = await rerun_checks(findings, mcp, incident_id)
    rubric: Rubric | None = None
    if not checks.could_not_run and [f for f in checks.passed if f.verdict != "not_checked"]:
        body = "\n".join(
            "<finding>\n"
            + json.dumps(
                {
                    "hypothesis": f.hypothesis,
                    "verdict": f.verdict,
                    "confidence": f.confidence,
                    "evidence": [
                        {"tool": e.tool, "template": e.template, "summary": e.summary}
                        for e in f.evidence
                    ],
                },
                ensure_ascii=False,
            )
            + "\n</finding>"
            for f in checks.passed
        )
        user = (
            "<alert>\n"
            + json.dumps(alert.model_dump(mode="json"), ensure_ascii=False)
            + "\n</alert>\n"
            + body
        )
        try:
            rubric = await structured_with_repair(
                llm,
                (PROMPTS / "judge.md").read_text(encoding="utf-8"),
                user,
                Rubric,
                budget,
                round_no - 1,
            )
        except (InvalidOutput, LLMUnavailable):
            rubric = None  # no rubric: can't be confident, decide() says why
    return decide(plan, checks, rubric, round_no, max_rounds)
