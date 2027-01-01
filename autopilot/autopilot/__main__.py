"""Run Autopilot.

    python -m autopilot serve                  poll alerts and reviews until stopped
    python -m autopilot once --alert NAME      handle one firing alert, then stop when the
                                               incident ends or pauses for review

Exit codes (CLAUDE.md): 0 ok (resolved or awaiting review), 1 error,
2 escalated or abandoned.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import os
import signal
import sys
from collections.abc import AsyncIterator
from typing import Any

import httpx

from autopilot.app import build_deps, github_from_env, mcp_from_env
from autopilot.change import load_github_cfg
from autopilot.graph import build_graph, checkpoint_serde
from autopilot.runner import Runner

log = logging.getLogger("autopilot")


@contextlib.asynccontextmanager
async def checkpointer() -> AsyncIterator[Any]:
    url = os.environ.get("AUTOPILOT_POSTGRES_URL", "")
    if not url:
        from langgraph.checkpoint.memory import InMemorySaver

        log.warning("AUTOPILOT_POSTGRES_URL not set: checkpoints in memory (lost on restart)")
        yield InMemorySaver(serde=checkpoint_serde())
        return
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

    async with AsyncPostgresSaver.from_conn_string(url, serde=checkpoint_serde()) as saver:
        await saver.setup()
        yield saver


async def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="autopilot")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve")
    once = sub.add_parser("once")
    once.add_argument("--alert", required=True, help="the firing alert's name")
    args = parser.parse_args(argv)

    from autopilot.llm_adapters import build_llm

    llm = build_llm(os.environ.get("AUTOPILOT_MODEL_PROFILE", "default"))
    mcp = mcp_from_env()
    async with httpx.AsyncClient() as http, checkpointer() as saver:
        gh = github_from_env(http)
        graph = build_graph(build_deps(llm, mcp, gh), saver)
        runner = Runner(graph, mcp, gh, gh_cfg=load_github_cfg())
        await runner.recover(saver)
        if args.cmd == "serve":
            stop = asyncio.Event()
            with contextlib.suppress(NotImplementedError, AttributeError):
                asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, stop.set)
            log.info("autopilot serving: %s", llm.name)
            await runner.serve(stop)
            return 0
        runner.cfg["trigger_severities"] = ["page", "ticket"]
        started = [
            i for i in await runner.poll_alerts() if runner.open_by_alert.get(args.alert) == i
        ]
        if not started:
            log.error("alert %s is not firing (or already has an open incident)", args.alert)
            return 1
        while runner.tasks:
            await asyncio.gather(*list(runner.tasks))
        state = runner.results.get(started[0])
        if state is None:
            return 1
        cause = state.judgments[-1].cause if state.judgments else None
        print(f"incident {state.incident_id}: {state.status}; cause {cause}; fix {state.fix}")
        print(f"pull request: {state.pr_url}")
        print(f"spent ${state.spent_usd:.4f} in {state.model_calls} model calls")
        return 0 if state.status in ("resolved", "awaiting_review") else 2


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())  # type: ignore[attr-defined]
    raise SystemExit(asyncio.run(main(sys.argv[1:])))
