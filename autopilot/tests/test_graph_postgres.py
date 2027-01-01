"""Crash and resume with the Postgres checkpointer (design.md 8.1, 8.9), the
way a restarted Autopilot pod resumes: a new graph object, the same database.
Skips unless AUTOPILOT_TEST_POSTGRES_URL points at a Postgres (CI has none).
"""

from __future__ import annotations

import os
import sys
import uuid

import pytest

if sys.platform == "win32":  # psycopg's async driver needs the selector loop on Windows
    import asyncio

    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())  # type: ignore[attr-defined]

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

from autopilot.graph import build_graph, checkpoint_serde
from autopilot.llm import FakeLLM
from autopilot.schemas import IncidentState
from test_graph import ALERT, NO_CAUSE, REVERT, Steps, deps, hyp_of, rubric, worker_answers  # noqa: F401

URL = os.environ.get("AUTOPILOT_TEST_POSTGRES_URL", "")
pytestmark = pytest.mark.skipif(not URL, reason="AUTOPILOT_TEST_POSTGRES_URL not set")


class Crash(RuntimeError):
    pass


async def test_resume_from_postgres_in_a_new_graph() -> None:
    calls: dict[str, int] = {}
    tp, v = worker_answers({"config_regression"}, calls)
    crashes = {"left": 3}

    def crashing_plan(system: str, user: str) -> dict:
        if hyp_of(system) == "capacity" and crashes["left"] > 0:
            crashes["left"] -= 1
            raise Crash("pod killed")
        return tp(system, user)

    def llm() -> FakeLLM:
        return FakeLLM(
            {
                "PlanOut": [{"hypotheses": ["config_regression", "capacity"], "rationale": "r"}],
                "ToolPlan": [crashing_plan],
                "WorkerVerdict": [v],
                "Rubric": [rubric("config_regression")],
            }
        )

    cfg = {"configurable": {"thread_id": f"pg-{uuid.uuid4().hex[:8]}"}}
    async with AsyncPostgresSaver.from_conn_string(URL, serde=checkpoint_serde()) as saver:
        await saver.setup()
        with pytest.raises(Crash):
            await build_graph(deps(llm(), Steps(fix=REVERT)), saver).ainvoke(
                IncidentState(incident_id="inc-pg", alert=ALERT), cfg
            )
    assert calls == {"config_regression": 1}

    async with AsyncPostgresSaver.from_conn_string(
        URL
    ) as saver:  # a new process, the same database
        steps = Steps(fix=REVERT)
        out = await build_graph(deps(llm(), steps), saver).ainvoke(None, cfg)
    s = IncidentState.model_validate({k: val for k, val in out.items() if k != "__interrupt__"})
    assert s.status == "awaiting_review" and steps.changes == ["inc-pg"]  # paused for review
    assert calls == {"config_regression": 1, "capacity": 1}  # the finished worker wasn't re-run
