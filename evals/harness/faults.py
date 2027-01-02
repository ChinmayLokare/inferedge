"""Fault injection for Autopilot's platform scenarios (design.md 10, M4 step 10).

Test code with the local cluster's admin credentials; never used by Autopilot.
Every injection is undone in `cleanup`, always called from a `finally`:
production's config goes back to git (Argo CD self-heal back on, the
Application re-applied from the repo), the autoscaler is un-paused.

Refuses any kubectl context but k3d-inferedge.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

REPO = Path(__file__).resolve().parents[2]
CONTEXT = "k3d-inferedge"
NS = "inferedge"

Kubectl = Callable[[list[str]], subprocess.CompletedProcess[str]]


def real_kubectl(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["kubectl", "--context", CONTEXT, *args], capture_output=True, text=True, timeout=120
    )


def load_scenario(name: str) -> dict[str, Any]:
    return yaml.safe_load(
        (REPO / "evals" / "scenarios" / f"{name}.yaml").read_text(encoding="utf-8")
    )


def _config_keys() -> dict[str, Any]:
    limits = REPO / "mcp" / "go" / "k8s-mcp" / "limits.yaml"
    return yaml.safe_load(limits.read_text(encoding="utf-8"))["config"]["keys"]


class FaultError(RuntimeError):
    pass


@dataclass
class Faults:
    kubectl: Kubectl = real_kubectl
    log: list[str] = field(default_factory=list)
    undo: list[str] = field(default_factory=list)  # what cleanup must do, in order added
    patched_keys: list[str] = field(default_factory=list)  # config keys the fault changed

    def _run(self, args: list[str]) -> str:
        r = self.kubectl(args)
        self.log.append(f"{datetime.now(UTC):%H:%M:%S} kubectl {' '.join(args)} -> {r.returncode}")
        if r.returncode != 0:
            raise FaultError(f"kubectl {' '.join(args[:4])}: {r.stderr.strip()[:300]}")
        return r.stdout

    def check_context(self) -> None:
        r = (
            subprocess.run(
                ["kubectl", "config", "current-context"], capture_output=True, text=True, timeout=20
            )
            if self.kubectl is real_kubectl
            else None
        )
        if r is not None and r.stdout.strip() != CONTEXT:
            raise FaultError(f"refusing: kubectl context is {r.stdout.strip()!r}, not {CONTEXT}")

    def pause_self_heal(self) -> None:
        """Argo CD would put production's config back within minutes; off for the scenario."""
        patch = {"spec": {"syncPolicy": {"automated": {"selfHeal": False, "prune": False}}}}
        self._run(
            [
                "patch",
                "application",
                "inferedge",
                "-n",
                "argocd",
                "--type",
                "merge",
                "-p",
                json.dumps(patch),
            ]
        )
        self.undo.append("self_heal")

    def restart_gateway(self) -> None:
        self._run(["rollout", "restart", "deployment/gateway", "-n", NS])

    def restart_readers(self, keys: list[str]) -> None:
        """Restart what reads these config keys (k8s-mcp's limits.yaml says which)."""
        readers = {r for k in keys for r in _config_keys().get(k, {}).get("restarts", ["worker"])}
        if "gateway" in readers:
            self.restart_gateway()
        if "worker" in readers:
            self.restart_worker()

    def restart_worker(self) -> None:
        stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        self._run(
            [
                "patch",
                "rollout",
                "worker",
                "-n",
                NS,
                "--type",
                "merge",
                "-p",
                json.dumps({"spec": {"restartAt": stamp}}),
            ]
        )

    def inject(self, scenario: dict[str, Any]) -> None:
        self.check_context()
        f = scenario["fault"]
        if f.get("target") != NS:
            raise FaultError("scenarios target the inferedge namespace only")
        if f["type"] == "config_patch":
            self.pause_self_heal()
            self._run(
                [
                    "patch",
                    "configmap",
                    "inferedge-config",
                    "-n",
                    NS,
                    "--type",
                    "merge",
                    "-p",
                    json.dumps({"data": f["patch"]}),
                ]
            )
            self.undo.append("config")
            self.patched_keys = sorted(f["patch"])
            self.restart_readers(self.patched_keys)
        elif f["type"] == "load":
            if f.get("pin_workers"):
                self._run(
                    [
                        "annotate",
                        "scaledobject",
                        "worker",
                        "-n",
                        NS,
                        "--overwrite",
                        f"autoscaling.keda.sh/paused-replicas={int(f['pin_workers'])}",
                    ]
                )
                self.undo.append("keda")
        elif f["type"] == "memory_limit":
            # A Rollout is a custom resource: no strategic-merge patch, and a
            # merge patch would replace the whole container list. A JSON patch
            # changes just the worker container's memory.
            self.pause_self_heal()
            ro = json.loads(self._run(["get", "rollout", "worker", "-n", NS, "-o", "json"]))
            names = [c["name"] for c in ro["spec"]["template"]["spec"]["containers"]]
            if "worker" not in names:
                raise FaultError("the Rollout has no worker container")
            base = f"/spec/template/spec/containers/{names.index('worker')}/resources"
            ops = [
                {"op": "replace", "path": f"{base}/limits/memory", "value": f["memory"]},
                {"op": "replace", "path": f"{base}/requests/memory", "value": f["memory"]},
            ]
            self._run(
                ["patch", "rollout", "worker", "-n", NS, "--type", "json", "-p", json.dumps(ops)]
            )
            self.undo.append("rollout_template")
        else:
            raise FaultError(f"unknown fault type {f['type']!r}")

    def cleanup(self) -> list[str]:
        """Undo everything injected, even after a failure. Returns problems."""
        problems: list[str] = []
        steps = set(self.undo)
        self.undo = []
        try:
            if "keda" in steps:
                self._run(
                    [
                        "annotate",
                        "scaledobject",
                        "worker",
                        "-n",
                        NS,
                        "autoscaling.keda.sh/paused-replicas-",
                    ]
                )
            if steps & {"config", "rollout_template", "self_heal"}:
                # Back to git: re-apply the Application (self-heal on) and force a sync.
                self._run(["apply", "-f", str(REPO / "deploy" / "argo" / "inferedge-app.yaml")])
                self._run(
                    [
                        "annotate",
                        "application",
                        "inferedge",
                        "-n",
                        "argocd",
                        "argocd.argoproj.io/refresh=hard",
                        "--overwrite",
                    ]
                )
            if "config" in steps:
                desired = _git_config()
                keys = self.patched_keys
                missing = [k for k in keys if k not in desired]
                if missing:
                    problems.append(f"git has no value for {missing}: restore by hand")
                self._run(
                    [
                        "patch",
                        "configmap",
                        "inferedge-config",
                        "-n",
                        NS,
                        "--type",
                        "merge",
                        "-p",
                        json.dumps({"data": {k: desired[k] for k in keys if k in desired}}),
                    ]
                )
                self.restart_readers(keys)
        except FaultError as exc:
            problems.append(str(exc))
        return problems

    def rollout_status(self) -> dict[str, Any]:
        ro = json.loads(self._run(["get", "rollout", "worker", "-n", NS, "-o", "json"]))
        st = ro.get("status", {})
        return {
            "phase": st.get("phase", ""),
            "abort": bool(st.get("abort")),
            "message": str(st.get("message", ""))[:200],
        }

    def retry_rollout(self) -> None:
        """What `kubectl argo rollouts retry` does: clear the abort so the canary runs again."""
        self._run(
            [
                "patch",
                "rollout",
                "worker",
                "-n",
                NS,
                "--subresource=status",
                "--type",
                "merge",
                "-p",
                json.dumps({"status": {"abort": False}}),
            ]
        )

    def firing_alerts(self) -> list[dict[str, Any]]:
        out = json.loads(
            self._run(
                [
                    "get",
                    "--raw",
                    "/api/v1/namespaces/inferedge/services/prometheus:9090/proxy/api/v1/alerts",
                ]
            )
        )
        return [a for a in out["data"]["alerts"] if a.get("state") == "firing"]


def _git_config() -> dict[str, str]:
    cfg: dict[str, str] = {}
    for f in ("charts/inferedge/values.yaml", "charts/inferedge/values-k3d.yaml"):
        cfg.update(
            {
                k: str(v)
                for k, v in (
                    (yaml.safe_load((REPO / f).read_text(encoding="utf-8")) or {}).get("config")
                    or {}
                ).items()
            }
        )
    return cfg
