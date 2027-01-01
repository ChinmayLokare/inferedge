"""Restart production's worker on k3d so it picks up an image rebuilt under the same tag.

With the Argo Rollouts canary on, the worker is a Rollout: its restart is the
`spec.restartAt` field (Argo CD ignores it, deploy/argo/inferedge-app.yaml).
Otherwise it is a Deployment: `kubectl rollout restart`.

Exit codes: 0 ok, 1 error.
"""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import UTC, datetime

NAMESPACE = "inferedge"


def kubectl(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["kubectl", *args], capture_output=True, text=True, timeout=60)


def main() -> int:
    if kubectl("get", "rollout", "worker", "-n", NAMESPACE).returncode == 0:
        stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        r = kubectl(
            "patch",
            "rollout",
            "worker",
            "-n",
            NAMESPACE,
            "--type",
            "merge",
            "-p",
            json.dumps({"spec": {"restartAt": stamp}}),
        )
        what = f"Rollout worker restartAt={stamp}"
    else:
        r = kubectl("rollout", "restart", "-n", NAMESPACE, "deploy/worker")
        what = "Deployment worker restarted"
    if r.returncode != 0:
        print(r.stderr.strip(), file=sys.stderr)
        return 1
    print(what)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
