"""Shared by the cluster permission tests (test_rbac.py, test_netpol.py).

A module with a unique name, not a package: worker/tests is already a
package called "tests" (M3 Problem 10).
"""

from __future__ import annotations

import shutil
import subprocess

CONTEXT = "k3d-inferedge"


def kubectl(*args: str, timeout: float = 20) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["kubectl", "--context", CONTEXT, *args], capture_output=True, text=True, timeout=timeout
    )


def cluster_ready() -> str:
    """ "" when the k3d cluster and the MCP chart are up, else why not (a skip reason)."""
    if shutil.which("kubectl") is None:
        return "kubectl not installed"
    try:
        r = kubectl("get", "serviceaccount", "k8s-mcp", "-n", "autopilot", timeout=15)
    except (subprocess.TimeoutExpired, OSError) as exc:
        return f"cluster not reachable: {exc}"
    return (
        ""
        if r.returncode == 0
        else "k3d cluster or the MCP chart isn't running: " + (r.stderr.strip()[:120] or "?")
    )
