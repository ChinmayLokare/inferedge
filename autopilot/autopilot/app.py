"""Wiring: builds the graph's real dependencies from the environment.

MCP_PROMETHEUS_URL, MCP_K8S_URL, MCP_BENCH_URL  (default: the autopilot
    namespace's Services)
MCP_TOKEN_WORKER, MCP_TOKEN_EXPERIMENT   role tokens (from the mcp-tokens Secret)
AUTOPILOT_POSTGRES_URL   checkpointer (without it: in memory, with a warning)
ANTHROPIC_API_KEY        read by langchain-anthropic
AUTOPILOT_GITHUB_TOKEN   PRs and escalation issues (without it: escalations go
    to the log, and opening a PR fails, which escalates)
AUTOPILOT_MODEL_PROFILE  models.yaml profile (default "default")
"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any

import httpx

from autopilot.change import GitHub, escalate, load_github_cfg, open_change, watch_outcome
from autopilot.experiment import Lab, recheck, run_experiment
from autopilot.fixes import git_values_from_github, propose_fix
from autopilot.graph import Deps
from autopilot.llm import LLM
from autopilot.mcp_client import McpClient
from autopilot.menus import Menus, load_menus

log = logging.getLogger("autopilot")


def mcp_from_env() -> McpClient:
    env = os.environ
    servers = {
        "prometheus-mcp": env.get("MCP_PROMETHEUS_URL", "http://prometheus-mcp:8090/mcp"),
        "k8s-mcp": env.get("MCP_K8S_URL", "http://k8s-mcp:8091/mcp"),
        "bench-mcp": env.get("MCP_BENCH_URL", "http://bench-mcp:8092/mcp"),
    }
    tokens = {
        role: env[var]
        for role, var in (("worker", "MCP_TOKEN_WORKER"), ("experiment", "MCP_TOKEN_EXPERIMENT"))
        if env.get(var)
    }
    if "worker" not in tokens:
        raise RuntimeError("MCP_TOKEN_WORKER is not set")
    return McpClient(servers, tokens)


def github_from_env(client: httpx.AsyncClient) -> GitHub | None:
    token = os.environ.get("AUTOPILOT_GITHUB_TOKEN", "")
    if not token:
        log.warning("AUTOPILOT_GITHUB_TOKEN not set: escalations go to the log; no pull requests")
        return None
    cfg = load_github_cfg()
    return GitHub(token, cfg["owner"], cfg["repo"], client)


def build_deps(llm: LLM, mcp: McpClient, gh: GitHub | None, menus: Menus | None = None) -> Deps:
    menus = menus or load_menus()
    gh_cfg = load_github_cfg()
    git_values = git_values_from_github(gh_cfg["base"])

    async def _propose(s: Any) -> Any:
        return await propose_fix(s, menus, mcp, git_values)

    async def _experiment(s: Any, f: Any) -> Any:
        return await run_experiment(s, f, menus, Lab(mcp, s.incident_id))

    async def _change(s: Any) -> str:
        if gh is None:
            raise RuntimeError("no GitHub token: can't open a pull request")
        return await open_change(s, gh, gh_cfg)

    async def _escalate(s: Any, reason: str) -> None:
        where = await escalate(s, reason, gh, gh_cfg)
        log.warning(
            "ESCALATED incident %s: %s -> %s", s.incident_id, reason, where if gh else "(log only)"
        )

    async def _watch(s: Any) -> tuple[bool, str]:
        return await watch_outcome(s, mcp, gh_cfg, asyncio.sleep)

    return Deps(menus, mcp, llm, _propose, _experiment, recheck, _change, _escalate, _watch)
