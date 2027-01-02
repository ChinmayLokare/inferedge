"""Choosing the fix (design.md 8.6): plain code, from data, never from a model.

- config_regression -> revert_config: the one fix-menu key whose live value in
  production differs from git goes back to git's value ("last known good").
- capacity -> set_admission_limit when production's ADMISSION_LIMIT is below
  git's (someone lowered it), else scale_workers: enough workers for the peak
  offered load.
- worker_health -> raise_memory_limit: only with OOMKilled evidence; double
  the current limit, up to the menu's maximum.
- anything else -> None: escalate with the diagnosis.
"""

from __future__ import annotations

import math
import re
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import httpx
import yaml

from autopilot.mcp_client import McpClient, McpError, ToolRefused
from autopilot.menus import Menus
from autopilot.schemas import FixProposal, IncidentState

CONFIG = Path(__file__).with_name("config")
VALUE_FILES = (
    "charts/inferedge/values.yaml",
    "charts/inferedge/values-k3d.yaml",
)  # what Argo CD renders for production
RAW_URL = "https://raw.githubusercontent.com/ChinmayLokare/inferedge/{ref}/{path}"

GitValues = Callable[[], Awaitable[dict[str, str]]]


def merged_config(files: list[str]) -> dict[str, str]:
    """The `config` map after the value files are layered, as Helm does."""
    out: dict[str, str] = {}
    for text in files:
        out.update(
            {k: str(v) for k, v in ((yaml.safe_load(text) or {}).get("config") or {}).items()}
        )
    return out


def git_values_from_dir(repo: Path) -> GitValues:
    async def read() -> dict[str, str]:
        return merged_config([(repo / f).read_text(encoding="utf-8") for f in VALUE_FILES])

    return read


def git_values_from_github(ref: str = "main", client: httpx.AsyncClient | None = None) -> GitValues:
    """Production's desired config as committed on `ref` (public raw files)."""

    async def read() -> dict[str, str]:
        async with client or httpx.AsyncClient(timeout=15) as c:
            texts = []
            for f in VALUE_FILES:
                r = await c.get(RAW_URL.format(ref=ref, path=f))
                r.raise_for_status()
                texts.append(r.text)
        return merged_config(texts)

    return read


def mib(quantity: str) -> int | None:
    m = re.fullmatch(r"(\d+)(Mi|Gi)", quantity.strip())
    if not m:
        return None
    return int(m.group(1)) * (1024 if m.group(2) == "Gi" else 1)


def _cfg() -> dict[str, Any]:
    return yaml.safe_load((CONFIG / "experiment.yaml").read_text(encoding="utf-8"))


async def propose_fix(
    state: IncidentState, menus: Menus, mcp: McpClient, git_values: GitValues
) -> FixProposal | None:
    cause = state.judgments[-1].cause if state.judgments else None
    if cause == "config_regression":
        return await _revert_config(menus, mcp, git_values, state.incident_id)
    if cause == "capacity":
        return await _restore_admission(menus, mcp, git_values, state.incident_id) or (
            _scale_workers(state)
        )
    if cause == "worker_health":
        return await _raise_memory(state, menus, mcp)
    return None


async def _revert_config(
    menus: Menus, mcp: McpClient, git_values: GitValues, incident_id: str
) -> FixProposal | None:
    try:
        live = await mcp.call(
            "k8s-mcp",
            "get",
            {"kind": "configmap", "namespace": "inferedge", "name": "inferedge-config"},
            "experiment",
            incident_id,
        )
        desired = await git_values()
    except (ToolRefused, McpError, httpx.HTTPError):
        return None
    data = (live.get("configmaps") or [{}])[0].get("data", {})
    keys = menus.fixes["revert_config"]["params"]["key"]["enum"]
    drifted = [k for k in keys if k in desired and data.get(k) != desired[k]]
    if len(drifted) != 1:
        return None  # none or several: not a single, revertible change
    return FixProposal(
        fix_id="revert_config", params={"key": drifted[0], "value": desired[drifted[0]]}
    )


async def _restore_admission(
    menus: Menus, mcp: McpClient, git_values: GitValues, incident_id: str
) -> FixProposal | None:
    """set_admission_limit back to git's value if production's is lower."""
    try:
        live = await mcp.call(
            "k8s-mcp",
            "get",
            {"kind": "configmap", "namespace": "inferedge", "name": "inferedge-config"},
            "experiment",
            incident_id,
        )
        desired = await git_values()
    except (ToolRefused, McpError, httpx.HTTPError):
        return None
    data = (live.get("configmaps") or [{}])[0].get("data", {})
    try:
        now, want = int(data["ADMISSION_LIMIT"]), int(desired["ADMISSION_LIMIT"])
    except (KeyError, ValueError):
        return None
    lo, hi = menus.fixes["set_admission_limit"]["params"]["value"]["int"]
    if now >= want or not lo <= want <= hi:
        return None
    return FixProposal(fix_id="set_admission_limit", params={"value": str(want)})


def _scale_workers(state: IncidentState) -> FixProposal:
    """From the capacity finding's offered-load evidence, if it has some."""
    per_worker = float(_cfg()["texts_per_second_per_worker"])
    peak = 0.0
    for f in state.findings:
        if f.hypothesis != "capacity":
            continue
        for e in f.evidence:
            if e.template == "offered_texts_rate":
                peak = max([peak, *(v for k, v in e.values.items() if k.endswith(".max"))])
    needed = math.ceil(peak / per_worker) if peak else 2
    return FixProposal(fix_id="scale_workers", params={"replicas": str(min(4, max(2, needed)))})


async def _raise_memory(state: IncidentState, menus: Menus, mcp: McpClient) -> FixProposal | None:
    oom = any(
        "OOMKilled" in e.summary
        for f in state.findings
        if f.hypothesis == "worker_health"
        for e in f.evidence
    )
    if not oom:
        return None  # unhealthy, but not for lack of memory: a human decides
    try:
        w = await mcp.call(
            "k8s-mcp",
            "get",
            {"kind": "rollout", "namespace": "inferedge", "name": "worker"},
            "experiment",
            state.incident_id,
        )
    except (ToolRefused, McpError):
        return None
    containers = (w.get("workloads") or [{}])[0].get("containers", [])
    current = next(
        (
            mib(str((c.get("resources") or {}).get("limits", {}).get("memory", "")))
            for c in containers
            if c.get("name") == "worker"
        ),
        None,
    )
    lo, hi = menus.fixes["raise_memory_limit"]["params"]["memory_mib"]["int"]
    if current is None or current >= hi:
        return None
    return FixProposal(
        fix_id="raise_memory_limit", params={"memory_mib": str(min(hi, max(lo, current * 2)))}
    )
