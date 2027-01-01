"""NetworkPolicy checks (design.md 7.11, M3 step 9) on the local k3d cluster.

Only the autopilot namespace reaches the MCP servers; only the gateway
reaches the workers; each MCP server reaches only what it calls. Each case
starts a short-lived curl pod in a namespace, or runs a command in a real
pod, and checks whether a connection gets through. Skips without the cluster.
"""

from __future__ import annotations

import json
import os
import secrets
import subprocess
from pathlib import Path

import pytest

from cluster_helpers import CONTEXT, cluster_ready

REPO = Path(__file__).resolve().parents[2]
CURL_IMAGE = "curlimages/curl:8.24.0"
BLOCKED = "blocked"

# Under REQUIRE_CLUSTER=1 (make test-permissions) a missing cluster fails instead of skipping.
pytestmark = pytest.mark.skipif(
    bool(reason := cluster_ready()) and not os.environ.get("REQUIRE_CLUSTER"),
    reason=reason or "ready",
)


def _kubectl(*args: str, timeout: float = 90) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["kubectl", "--context", CONTEXT, *args], capture_output=True, text=True, timeout=timeout
    )


def from_new_pod(namespace: str, url: str) -> str:
    """HTTP status seen by a fresh curl pod in namespace, or "blocked".

    k3s's policy controller adds a new pod's address to the allowed sources a
    moment after it starts, so a connection made at once can be dropped even
    when it is allowed (M3 Problem 9); on a paging laptop that moment can
    exceed 3 s (M4 Problem 4)."""
    name = "netprobe-" + secrets.token_hex(3)
    # Up to 3 tries, 3 s apart: an allowed path may need a few seconds on a
    # loaded node; a blocked path must stay blocked on every try (M4 Problem 4).
    curl = f"curl -s -o /dev/null -w '%{{http_code}}' -m 4 {url}"
    script = (
        f'sleep 3; for i in 1 2 3; do c=$({curl}); [ "$c" != 000 ] && break; sleep 3; done; echo $c'
    )
    r = _kubectl(
        "run",
        name,
        "-n",
        namespace,
        "--rm",
        "-i",
        "--restart=Never",
        f"--image={CURL_IMAGE}",
        "--command",
        "--",
        "sh",
        "-c",
        script,
    )
    code = r.stdout.strip()[:3]
    return code if code.isdigit() and code != "000" else BLOCKED


def from_pod(namespace: str, deploy: str, url: str, python: bool = False) -> str:
    """HTTP status seen from inside a running Deployment's pod, or "blocked"."""
    if python:
        cmd = [
            "python",
            "-c",
            "import urllib.request as u\n"
            f"try:\n print(u.urlopen('{url}', timeout=4).status)\n"
            f"except Exception as e:\n print(getattr(e, 'code', '{BLOCKED}'))",
        ]
    else:
        cmd = ["wget", "-q", "-T", "4", "-O", "/dev/null", "-S", url]
    r = _kubectl("exec", "-n", namespace, f"deploy/{deploy}", "--", *cmd, timeout=30)
    if python:
        return r.stdout.strip() or BLOCKED
    if "HTTP/1.1 200" in r.stderr:
        return "200"
    return BLOCKED


CASES = [
    # (what, how, namespace, deploy, url, want)
    (
        "staging can't reach k8s-mcp",
        "new",
        "inferedge-staging",
        "",
        "http://k8s-mcp.autopilot:8091/healthz",
        BLOCKED,
    ),
    (
        "default can't reach prometheus-mcp",
        "new",
        "default",
        "",
        "http://prometheus-mcp.autopilot:8090/healthz",
        BLOCKED,
    ),
    (
        "production can't reach bench-mcp",
        "new",
        "inferedge",
        "",
        "http://bench-mcp.autopilot:8092/healthz",
        BLOCKED,
    ),
    ("autopilot reaches k8s-mcp", "new", "autopilot", "", "http://k8s-mcp:8091/healthz", "200"),
    (
        "autopilot reaches inferedge-mcp",
        "new",
        "autopilot",
        "",
        "http://inferedge-mcp:8093/healthz",
        "200",
    ),
    (
        "only the gateway reaches the worker (autopilot can't)",
        "new",
        "autopilot",
        "",
        "http://worker.inferedge-staging:8000/healthz",
        BLOCKED,
    ),
    (
        "only the gateway reaches the worker (staging's own pods can't)",
        "new",
        "inferedge-staging",
        "",
        "http://worker:8000/healthz",
        BLOCKED,
    ),
    (
        "the gateway reaches its worker",
        "exec",
        "inferedge-staging",
        "gateway",
        "http://worker:8000/healthz",
        "200",
    ),
    (
        "bench-mcp reaches staging's gateway",
        "py",
        "autopilot",
        "bench-mcp",
        "http://gateway.inferedge-staging:8080/healthz",
        "200",
    ),
    (
        "bench-mcp can't load production's gateway",
        "py",
        "autopilot",
        "bench-mcp",
        "http://gateway.inferedge:8080/healthz",
        BLOCKED,
    ),
    (
        "inferedge-mcp reaches production's gateway",
        "py",
        "autopilot",
        "inferedge-mcp",
        "http://gateway.inferedge:8080/healthz",
        "200",
    ),
    (
        "inferedge-mcp can't reach staging",
        "py",
        "autopilot",
        "inferedge-mcp",
        "http://gateway.inferedge-staging:8080/healthz",
        BLOCKED,
    ),
    (
        "prometheus-mcp can't reach a gateway",
        "exec",
        "autopilot",
        "prometheus-mcp",
        "http://gateway.inferedge:8080/healthz",
        BLOCKED,
    ),
    (
        "k8s-mcp can't reach a gateway",
        "exec",
        "autopilot",
        "k8s-mcp",
        "http://gateway.inferedge-staging:8080/healthz",
        BLOCKED,
    ),
]


@pytest.mark.parametrize(
    ("what", "how", "ns", "deploy", "url", "want"), CASES, ids=[c[0] for c in CASES]
)
def test_network_paths(what: str, how: str, ns: str, deploy: str, url: str, want: str) -> None:
    got = from_new_pod(ns, url) if how == "new" else from_pod(ns, deploy, url, python=how == "py")
    assert got == want, f"{what}: got {got}, want {want}"


def _tokens() -> dict[str, str]:
    env = (REPO / "secrets" / "mcp_tokens.env").read_text(encoding="utf-8")
    return dict(line.split("=", 1) for line in env.splitlines() if line.startswith("MCP_TOKEN_"))


def test_servers_still_work_behind_the_policies() -> None:
    """Each server's own calls (API server, Prometheus, gateways, kill switch)
    still get through: one tool call per server, through MCP, from autopilot."""
    t = _tokens()
    calls = [
        (
            "http://prometheus-mcp:8090/mcp",
            t["MCP_TOKEN_WORKER"],
            "query",
            {"template": "workers_ready", "minutes": 5},
        ),
        (
            "http://k8s-mcp:8091/mcp",
            t["MCP_TOKEN_WORKER"],
            "get",
            {"kind": "configmap", "namespace": "inferedge-staging", "name": "inferedge-config"},
        ),
        (
            "http://bench-mcp:8092/mcp",
            t["MCP_TOKEN_EXPERIMENT"],
            "run",
            {"profile": {"phases": [{"seconds": 1, "rps": 2}], "deadline_ms": 5000}},
        ),
        (
            "http://inferedge-mcp:8093/mcp",
            t["MCP_TOKEN_CLIENT"],
            "embed",
            {"texts": ["Pump pressure dropped below threshold"], "deadline_ms": 5000},
        ),
    ]
    script = "\n".join(
        "curl -s -m 60 -X POST '{url}' -H 'Authorization: Bearer {tok}' "
        "-H 'Content-Type: application/json' "
        "-H 'Accept: application/json, text/event-stream' -H 'MCP-Protocol-Version: 2025-06-18' "
        "-d '{body}'; echo".format(
            url=u,
            tok=tok,
            body=json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": tool, "arguments": args},
                }
            ),
        )
        for u, tok, tool, args in calls
    )
    r = _kubectl(
        "run",
        "mcp-smoke-" + secrets.token_hex(3),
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
        "sleep 2\n" + script,
        timeout=180,
    )
    results = [json.loads(line) for line in r.stdout.splitlines() if line.startswith('{"jsonrpc"')]
    assert len(results) == len(calls), r.stdout[-500:] + r.stderr[-300:]
    for (url, _, tool, _), res in zip(calls, results, strict=True):
        assert not res["result"].get("isError"), (
            f"{url} {tool}: {res['result']['content'][0]['text'][:200]}"
        )
