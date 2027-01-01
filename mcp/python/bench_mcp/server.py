"""bench-mcp's tools: run(profile) and result(run_id)."""

from __future__ import annotations

import asyncio
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx
from mcp.server.mcpserver import Context, MCPServer

from bench_mcp.loadgen import run_load, summarize
from bench_mcp.profile import (
    REASON_RUN_IN_PROGRESS,
    REASON_UNKNOWN_RUN,
    Limits,
    Profile,
    check_profile,
)
from mcpguard import Guard, KillSwitch, Refusal
from mcpserve import guarded


@dataclass
class RunRecord:
    run_id: str
    profile: Profile
    started: str
    status: str = "running"  # running, done, stopped (kill switch), failed
    result: dict[str, Any] = field(default_factory=dict)
    error: str = ""


class BenchApp:
    def __init__(
        self, limits: Limits, target: str, api_key: str, client: httpx.AsyncClient, kill: KillSwitch
    ) -> None:
        self.limits = limits
        self.target = target
        self.api_key = api_key
        self.client = client
        self.kill = kill
        self.runs: OrderedDict[str, RunRecord] = OrderedDict()
        self.current: str | None = None
        self.task: asyncio.Task[None] | None = None
        self._lock = asyncio.Lock()

    async def start(self, profile: Profile) -> dict[str, Any]:
        check_profile(profile, self.limits)
        async with self._lock:  # one run at a time
            if self.current is not None:
                raise Refusal(REASON_RUN_IN_PROGRESS, f"run {self.current} is still running")
            run_id = uuid.uuid4().hex[:12]
            rec = RunRecord(run_id, profile, datetime.now(UTC).isoformat().replace("+00:00", "Z"))
            self.runs[run_id] = rec
            while len(self.runs) > self.limits.keep_results:
                self.runs.popitem(last=False)
            self.current = run_id
            self.task = asyncio.create_task(self._run(rec))
        return {
            "run_id": run_id,
            "expected_seconds": sum(p.seconds for p in profile.phases),
            "target": "staging gateway",
        }

    async def _should_stop(self) -> bool:
        try:
            return not await self.kill.writes_enabled()
        except Exception:
            return True  # can't read the kill switch: stop (fail closed)

    async def _run(self, rec: RunRecord) -> None:
        try:
            load = await run_load(
                self.client,
                self.target,
                self.api_key,
                rec.profile,
                self.limits.max_concurrency,
                self._should_stop,
            )
            phases = []
            for i, ph in enumerate(rec.profile.phases):
                samples = [s for s in load.samples if s.phase == i]
                phases.append(
                    {"phase": i, "rps": ph.rps, "seconds": ph.seconds}
                    | summarize(samples, load.not_sent.count(i), ph.seconds)
                )
            rec.result = {
                "total": summarize(load.samples, len(load.not_sent), load.elapsed_s),
                "phases": phases,
                "elapsed_s": round(load.elapsed_s, 1),
            }
            rec.status = "stopped" if load.stopped else "done"
        except Exception as exc:  # recorded for result(); the run slot is freed below
            rec.status, rec.error = "failed", str(exc)
        finally:
            self.current = None

    async def result(self, run_id: str) -> dict[str, Any]:
        rec = self.runs.get(run_id)
        if rec is None:
            raise Refusal(
                REASON_UNKNOWN_RUN,
                f"no run {run_id!r} (the last {self.limits.keep_results} are kept)",
            )
        return {
            "run_id": rec.run_id,
            "status": rec.status,
            "started": rec.started,
            "profile": rec.profile.model_dump(),
            "result": rec.result,
            "error": rec.error,
        }


def build_server(guard: Guard, app: BenchApp) -> MCPServer:
    server = MCPServer("bench-mcp", version="0.1.0")

    @server.tool(
        name="run",
        description=(
            "Start a load run against the staging gateway (synthetic texts; at most 100 RPS, "
            "300 s; one run at a time). Returns a run_id for result."
        ),
    )
    async def run(profile: Profile, ctx: Context) -> dict[str, Any]:
        return await guarded(
            guard, ctx, "run", {"profile": profile.model_dump()}, lambda _role: app.start(profile)
        )

    @server.tool(
        name="result",
        description=(
            "Status and results of a run: per phase and in total, requests sent, by status, "
            "error rate, p50/p95/p99 of successes."
        ),
    )
    async def result(run_id: str, ctx: Context) -> dict[str, Any]:
        return await guarded(
            guard, ctx, "result", {"run_id": run_id}, lambda _role: app.result(run_id)
        )

    return server
