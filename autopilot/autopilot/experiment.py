"""The experiment and the re-check (design.md 8.6). Plain code, experiment role.

1. Take the incident's peak load from Prometheus (synthetic texts only).
2. Make staging match production in the one thing the fix changes, so the
   baseline reproduces the problem.
3. Baseline runs (twice), apply the fix through its menu call, fixed runs
   (twice).
4. Always put staging back the way it was, even if a step fails.

`recheck` passes only if staging meets the SLO with the fix, the improvement
is larger than the gap between repeat runs, and the error rate doesn't rise.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC
from pathlib import Path
from typing import Any

import yaml

from autopilot.fixes import mib
from autopilot.mcp_client import McpClient
from autopilot.menus import Menus
from autopilot.schemas import ExperimentResult, FixProposal, IncidentState

CONFIG = Path(__file__).with_name("config")
STAGING = "inferedge-staging"
PRODUCTION = "inferedge"
NO_SUCCESS_P95_MS = 30_000.0  # a run with no successful request counts as this slow


class ExperimentError(RuntimeError):
    """The experiment couldn't run as designed; the graph escalates."""


def load_cfg() -> dict[str, Any]:
    return yaml.safe_load((CONFIG / "experiment.yaml").read_text(encoding="utf-8"))


@dataclass
class Lab:
    """One experiment: the MCP client (experiment role), the incident ID, and
    a record of what was changed in staging so it can be put back."""

    mcp: McpClient
    incident_id: str
    cfg: dict[str, Any] = field(default_factory=load_cfg)
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    undo: list[tuple[str, str, dict[str, Any]]] = field(
        default_factory=list
    )  # (server, tool, args), newest last

    async def call(self, server: str, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        return await self.mcp.call(server, tool, args, "experiment", self.incident_id)

    async def get(self, kind: str, namespace: str, name: str) -> dict[str, Any]:
        out = await self.call(
            "k8s-mcp", "get", {"kind": kind, "namespace": namespace, "name": name}
        )
        return out

    async def staging_worker(self) -> dict[str, Any]:
        return ((await self.get("deployment", STAGING, "worker")).get("workloads") or [{}])[0]

    async def wait_ready(self, deployments: list[str]) -> None:
        deadline = float(self.cfg["rollout_timeout_seconds"])
        waited = 0.0
        while True:
            ready = True
            for d in deployments:
                w = ((await self.get("deployment", STAGING, d)).get("workloads") or [{}])[0]
                want = w.get("replicas") or 0
                ready &= (
                    bool(want)
                    and w.get("ready") == want
                    and w.get("updated") == want
                    and w.get("available") == want
                )
            if ready:
                await self.sleep(float(self.cfg["settle_seconds"]))
                return
            if waited >= deadline:
                raise ExperimentError(f"staging {deployments} not ready after {deadline:.0f} s")
            await self.sleep(float(self.cfg["poll_seconds"]))
            waited += float(self.cfg["poll_seconds"])

    async def apply(
        self, server: str, tool: str, args: dict[str, Any], undo_args: dict[str, Any] | None
    ) -> None:
        """Make one staging change (recording how to undo it) and wait for it."""
        out = await self.call(server, tool, args)
        if undo_args is not None:
            self.undo.append((server, tool, undo_args))
        await self.wait_ready(out.get("restarted") or ["worker"])

    async def restore(self) -> list[str]:
        """Put everything changed in staging back to its original value. Returns any failures."""
        problems = []
        # For each thing changed, only its oldest undo matters: that holds the
        # original value. Restoring straight to it skips needless restarts.
        first: dict[tuple[str, str, str], tuple[str, str, dict[str, Any]]] = {}
        for server, tool, args in self.undo:
            first.setdefault((server, tool, str(args.get("key", ""))), (server, tool, args))
        self.undo = []
        for server, tool, args in reversed(list(first.values())):
            try:
                out = await self.call(server, tool, args)
                await self.wait_ready(out.get("restarted") or ["worker"])
            except Exception as exc:  # noqa: BLE001 - keep undoing the rest
                problems.append(f"{tool} {args}: {str(exc)[:160]}")
        return problems

    async def bench(self, rps: int) -> dict[str, Any]:
        """One bench-mcp run against staging; the result's totals."""
        profile = {
            "phases": [{"seconds": int(self.cfg["run_seconds"]), "rps": rps}],
            "deadline_ms": 500,
        }
        run_id = (await self.call("bench-mcp", "run", {"profile": profile}))["run_id"]
        waited = 0.0
        while True:
            await self.sleep(float(self.cfg["poll_seconds"]))
            waited += float(self.cfg["poll_seconds"])
            r = await self.call("bench-mcp", "result", {"run_id": run_id})
            if r["status"] == "done":
                return r["result"]["total"]
            if r["status"] in ("stopped", "failed"):
                raise ExperimentError(
                    f"bench run {run_id} {r['status']}: {r.get('error', '')}"[:300]
                )
            if waited > float(self.cfg["run_seconds"]) + 120:
                raise ExperimentError(f"bench run {run_id} didn't finish")


async def incident_rps(lab: Lab, state: IncidentState) -> int:
    """The incident's peak offered load, clamped to bench-mcp's range."""
    end = state.alert.window_end.astimezone(UTC).isoformat().replace("+00:00", "Z")
    minutes = max(5, int((state.alert.window_end - state.alert.window_start).total_seconds() // 60))
    try:
        r = await lab.call(
            "prometheus-mcp",
            "query",
            {
                "template": "offered_texts_rate",
                "params": {"lane": "interactive", "window": "1m"},
                "minutes": minutes,
                "end": end,
            },
        )
        peak = max((s.get("max") or 0.0) for s in r.get("series", [])) if r.get("series") else 0.0
    except Exception:  # noqa: BLE001 - no load data: a moderate default
        peak = 0.0
    if not peak:
        return 20
    return int(min(lab.cfg["max_rps"], max(lab.cfg["min_rps"], round(peak))))


async def reproduce_production(lab: Lab, fix: FixProposal, menus: Menus) -> None:
    """Make staging match production in what the fix changes."""
    call = menus.mcp_call(fix)
    if fix.fix_id in ("revert_config", "set_admission_limit"):
        key = call.args["key"]
        prod = (
            (await lab.get("configmap", PRODUCTION, "inferedge-config")).get("configmaps") or [{}]
        )[0].get("data", {})
        stag = (
            (await lab.get("configmap", STAGING, "inferedge-config")).get("configmaps") or [{}]
        )[0].get("data", {})
        if key not in prod:
            raise ExperimentError(f"production has no {key}: nothing to reproduce")
        if stag.get(key) != prod[key]:
            undo = {"key": key, "value": stag[key]} if key in stag else None
            if undo is None:
                raise ExperimentError(f"staging has no {key} to restore afterwards")
            await lab.apply("k8s-mcp", "patch_config", {"key": key, "value": prod[key]}, undo)
    elif fix.fix_id == "scale_workers":
        prod_w = ((await lab.get("rollout", PRODUCTION, "worker")).get("workloads") or [{}])[0]
        prod_replicas = int(prod_w.get("replicas") or 1)
        stag = int((await lab.staging_worker()).get("replicas") or 1)
        if stag != prod_replicas:
            await lab.apply("k8s-mcp", "scale", {"replicas": prod_replicas}, {"replicas": stag})
    elif fix.fix_id == "raise_memory_limit":
        prod_w = ((await lab.get("rollout", PRODUCTION, "worker")).get("workloads") or [{}])[0]
        stag_w = await lab.staging_worker()
        prod_mib, stag_mib = _worker_memory(prod_w), _worker_memory(stag_w)
        if prod_mib is None or stag_mib is None:
            raise ExperimentError("can't read the worker's memory limit")
        if prod_mib != stag_mib:
            await lab.apply(
                "k8s-mcp", "set_memory_limit", {"memory_mib": prod_mib}, {"memory_mib": stag_mib}
            )
    else:
        raise ExperimentError(f"no experiment for {fix.fix_id}")


async def staging_value(lab: Lab, tool: str, args: dict[str, Any]) -> dict[str, Any]:
    """The undo arguments for a staging change: its current value (M4 Problem 3:
    the fix itself must be undone even when reproducing changed nothing)."""
    if tool == "patch_config":
        data = (
            (await lab.get("configmap", STAGING, "inferedge-config")).get("configmaps") or [{}]
        )[0].get("data", {})
        if args["key"] not in data:
            raise ExperimentError(f"staging has no {args['key']} to restore afterwards")
        return {"key": args["key"], "value": data[args["key"]]}
    w = await lab.staging_worker()
    if tool == "scale":
        return {"replicas": int(w.get("replicas") or 1)}
    if tool == "set_memory_limit":
        current = _worker_memory(w)
        if current is None:
            raise ExperimentError("can't read staging's memory limit")
        return {"memory_mib": current}
    raise ExperimentError(f"don't know how to undo {tool}")


def _worker_memory(w: dict[str, Any]) -> int | None:
    for c in w.get("containers", []):
        if c.get("name") == "worker":
            return mib(str(((c.get("resources") or {}).get("limits") or {}).get("memory", "")))
    return None


def _p(total: dict[str, Any], key: str) -> float:
    v = total.get(key)
    return float(v) if v is not None else NO_SUCCESS_P95_MS


def _rate_5xx(total: dict[str, Any]) -> float:
    sent = total.get("sent") or 0
    bad = sum(
        n
        for code, n in (total.get("by_status") or {}).items()
        if code.startswith("5") or code == "0"
    )
    return bad / sent if sent else 1.0


async def run_experiment(
    state: IncidentState, fix: FixProposal, menus: Menus, lab: Lab
) -> ExperimentResult:
    rps = await incident_rps(lab, state)
    try:
        await reproduce_production(lab, fix, menus)
        base = [await lab.bench(rps), await lab.bench(rps)]
        call = menus.mcp_call(fix)
        await lab.apply(
            call.server, call.tool, call.args, await staging_value(lab, call.tool, call.args)
        )
        fixed = [await lab.bench(rps), await lab.bench(rps)]
    finally:
        problems = await lab.restore()
    if problems:
        raise ExperimentError("staging not fully restored: " + "; ".join(problems))
    b1, b2 = _p(base[0], "p95_ms"), _p(base[1], "p95_ms")
    f1, f2 = _p(fixed[0], "p95_ms"), _p(fixed[1], "p95_ms")
    slo = lab.cfg["slo"]
    slo_met = all(
        _p(t, "p99_ms") <= slo["p99_ms"] and _rate_5xx(t) <= slo["max_5xx_rate"] for t in fixed
    )
    improvement, gap = min(b1, b2) - max(f1, f2), max(abs(b1 - b2), abs(f1 - f2))
    return ExperimentResult(
        run_id=state.incident_id,
        baseline_p95_ms=b1,
        baseline_repeat_p95_ms=b2,
        fixed_p95_ms=f1,
        fixed_repeat_p95_ms=f2,
        baseline_error_rate=round(sum(float(t.get("error_rate") or 0) for t in base) / 2, 4),
        error_rate=round(sum(float(t.get("error_rate") or 0) for t in fixed) / 2, 4),
        slo_met=slo_met,
        repeat_agreed=improvement > gap,
    )


def recheck(result: ExperimentResult, cfg: dict[str, Any] | None = None) -> tuple[bool, str]:
    """Design 8.6's three conditions, all required."""
    cfg = cfg or load_cfg()
    improvement = min(result.baseline_p95_ms, result.baseline_repeat_p95_ms) - max(
        result.fixed_p95_ms, result.fixed_repeat_p95_ms
    )
    gap = max(
        abs(result.baseline_p95_ms - result.baseline_repeat_p95_ms),
        abs(result.fixed_p95_ms - result.fixed_repeat_p95_ms),
    )
    if not result.slo_met:
        return False, "staging doesn't meet the SLO with the fix"
    if improvement <= gap:
        return (
            False,
            f"improvement {improvement:.0f} ms isn't larger than the repeat-run gap {gap:.0f} ms",
        )
    if result.error_rate > result.baseline_error_rate + float(cfg["error_rate_tolerance"]):
        return (
            False,
            f"error rate rose from {result.baseline_error_rate:.3f} to {result.error_rate:.3f}",
        )
    before = min(result.baseline_p95_ms, result.baseline_repeat_p95_ms)
    after = max(result.fixed_p95_ms, result.fixed_repeat_p95_ms)
    return True, f"p95 {before:.0f} -> {after:.0f} ms, SLO met"
