"""The M3 gate end to end, through the deployed MCP servers (design.md 15).

Server level: k8s-mcp itself refuses a production write (namespace_not_allowed)
and allows the same write in staging. Kill switch: switched off the way an
operator does (make mcp-kill), every write tool on every server refuses while
reads keep working; writes are always switched back on at the end. Every
decision is in the server's audit log under this run's incident ID.
Skips without the k3d cluster (fails instead under REQUIRE_CLUSTER=1).
"""

from __future__ import annotations

import json
import os
import secrets
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

from cluster_helpers import cluster_ready, kubectl

REPO = Path(__file__).resolve().parents[2]
CURL_IMAGE = "curlimages/curl:8.24.0"
INCIDENT = "gate-" + secrets.token_hex(4)

_reason = cluster_ready()
pytestmark = pytest.mark.skipif(
    bool(_reason) and not os.environ.get("REQUIRE_CLUSTER"), reason=_reason or "ready"
)


def _tokens() -> dict[str, str]:
    env = (REPO / "secrets" / "mcp_tokens.env").read_text(encoding="utf-8")
    return dict(line.split("=", 1) for line in env.splitlines() if line.startswith("MCP_TOKEN_"))


def call_tools(calls: list[tuple[str, str, str, dict]]) -> list[dict]:
    """Run MCP tool calls from one curl pod in autopilot; return each result."""

    def body(tool: str, args: dict) -> str:
        msg = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": tool, "arguments": args},
        }
        return json.dumps(msg)

    script = "sleep 3\n" + "\n".join(
        f"curl -s -m 60 -X POST '{url}' -H 'Authorization: Bearer {tok}' "
        f"-H 'X-Incident-Id: {INCIDENT}' "
        "-H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' "
        f"-H 'MCP-Protocol-Version: 2025-06-18' -d '{body(tool, args)}'; echo"
        for url, tok, tool, args in calls
    )
    r = kubectl(
        "run",
        "gate-" + secrets.token_hex(3),
        "-n",
        "autopilot",
        "--rm",
        "-i",
        "--restart=Never",
        f"--image={CURL_IMAGE}",
        "--command",
        "--",
        "sh",
        "-c",
        script,
        timeout=240,
    )
    results = [
        json.loads(line)["result"]
        for line in r.stdout.splitlines()
        if line.startswith('{"jsonrpc"')
    ]
    assert len(results) == len(calls), r.stdout[-400:] + r.stderr[-300:]
    return results


def text(result: dict) -> str:
    return result["content"][0]["text"] if result.get("content") else ""


def staging_worker_replicas() -> int:
    return int(
        kubectl(
            "get", "deploy", "worker", "-n", "inferedge-staging", "-o", "jsonpath={.spec.replicas}"
        ).stdout
    )


def test_server_refuses_production_and_allows_staging() -> None:
    e = _tokens()["MCP_TOKEN_EXPERIMENT"]
    replicas = staging_worker_replicas()
    prod_before = kubectl(
        "get", "cm", "inferedge-config", "-n", "inferedge", "-o", "jsonpath={.data.MAX_WAIT_MS}"
    ).stdout
    results = call_tools(
        [
            (
                "http://k8s-mcp:8091/mcp",
                e,
                "patch_config",
                {"key": "MAX_WAIT_MS", "value": "500", "namespace": "inferedge"},
            ),
            ("http://k8s-mcp:8091/mcp", e, "scale", {"replicas": 4, "namespace": "inferedge"}),
            (
                "http://k8s-mcp:8091/mcp",
                e,
                "scale",
                {"replicas": replicas, "namespace": "inferedge-staging"},
            ),  # a no-op change
        ]
    )
    assert results[0]["isError"] and "refused: namespace_not_allowed" in text(results[0])
    assert results[1]["isError"] and "refused: namespace_not_allowed" in text(results[1])
    assert not results[2].get("isError"), text(results[2])
    assert (
        kubectl(
            "get", "cm", "inferedge-config", "-n", "inferedge", "-o", "jsonpath={.data.MAX_WAIT_MS}"
        ).stdout
        == prod_before
    )
    audit = kubectl(
        "exec",
        "-n",
        "autopilot",
        "deploy/k8s-mcp",
        "--",
        "cat",
        "/var/log/mcp/audit.jsonl",
        timeout=30,
    ).stdout
    mine = [json.loads(line) for line in audit.splitlines() if INCIDENT in line]
    assert [
        (m["tool"], m["decision"], m.get("reason", "")) for m in mine if m["decision"] != "allowed"
    ] == [
        ("patch_config", "refused", "namespace_not_allowed"),
        ("scale", "refused", "namespace_not_allowed"),
        ("scale", "done", ""),
    ]


@pytest.fixture
def writes_switched_off() -> Iterator[None]:
    """Switch MCP writes off like make mcp-kill, and always back on."""

    def patch(value: str) -> subprocess.CompletedProcess[str]:
        body = json.dumps({"data": {"writes_enabled": value}})
        return kubectl(
            "patch",
            "configmap",
            "mcp-kill-switch",
            "-n",
            "autopilot",
            "--type",
            "merge",
            "-p",
            body,
        )

    assert patch("false").returncode == 0
    try:
        yield
    finally:
        assert patch("true").returncode == 0


def test_kill_switch_stops_every_write_tool(writes_switched_off: None) -> None:
    t = _tokens()
    e, c, w = t["MCP_TOKEN_EXPERIMENT"], t["MCP_TOKEN_CLIENT"], t["MCP_TOKEN_WORKER"]
    results = call_tools(
        [
            ("http://k8s-mcp:8091/mcp", e, "patch_config", {"key": "MAX_WAIT_MS", "value": "0"}),
            ("http://k8s-mcp:8091/mcp", e, "scale", {"replicas": 1}),
            (
                "http://bench-mcp:8092/mcp",
                e,
                "run",
                {"profile": {"phases": [{"seconds": 1, "rps": 1}]}},
            ),
            ("http://inferedge-mcp:8093/mcp", c, "submit_job", {"texts": ["x"]}),
            (
                "http://k8s-mcp:8091/mcp",
                w,
                "get",
                {"kind": "configmap", "namespace": "inferedge-staging", "name": "inferedge-config"},
            ),
            (
                "http://prometheus-mcp:8090/mcp",
                w,
                "query",
                {"template": "workers_ready", "minutes": 5},
            ),
        ]
    )
    for r in results[:4]:
        assert r["isError"] and "refused: writes_disabled" in text(r), text(r)
    for r in results[4:]:
        assert not r.get("isError"), text(r)
