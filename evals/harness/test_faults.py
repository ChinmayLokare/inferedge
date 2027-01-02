"""The fault harness: what it injects and that cleanup always undoes it."""

from __future__ import annotations

import json
import subprocess

import pytest

from faults import FaultError, Faults, load_scenario

ROLLOUT = {
    "spec": {
        "template": {
            "spec": {
                "containers": [
                    {
                        "name": "worker",
                        "resources": {"limits": {"memory": "2Gi"}, "requests": {"memory": "512Mi"}},
                    }
                ]
            }
        }
    }
}


class FakeKubectl:
    def __init__(self, fail_on: str = "") -> None:
        self.calls: list[list[str]] = []
        self.fail_on = fail_on

    def __call__(self, args: list[str]) -> subprocess.CompletedProcess[str]:
        self.calls.append(args)
        rc = 1 if self.fail_on and self.fail_on in " ".join(args) else 0
        out = json.dumps(ROLLOUT) if args[:2] == ["get", "rollout"] else '{"data": {"alerts": []}}'
        return subprocess.CompletedProcess(args, rc, stdout=out, stderr="boom" if rc else "")


def verbs(k: FakeKubectl) -> list[str]:
    return [" ".join(a[:3]) for a in k.calls]


def test_config_fault_and_cleanup() -> None:
    k = FakeKubectl()
    f = Faults(kubectl=k)
    f.inject(load_scenario("config-max-wait-500"))
    assert verbs(k) == [
        "patch application inferedge",
        "patch configmap inferedge-config",
        "patch rollout worker",
    ]
    assert json.loads(k.calls[0][-1])["spec"]["syncPolicy"]["automated"]["selfHeal"] is False
    assert json.loads(k.calls[1][-1]) == {"data": {"MAX_WAIT_MS": "500"}}
    k.calls.clear()
    assert f.cleanup() == []
    assert k.calls[0][0] == "apply" and k.calls[0][-1].endswith(
        "inferedge-app.yaml"
    )  # the Application from git
    assert k.calls[1][:3] == ["annotate", "application", "inferedge"]  # forced sync
    restore = json.loads(next(a for a in k.calls if a[:2] == ["patch", "configmap"])[-1])
    assert restore["data"]["MAX_WAIT_MS"] == "0"  # back to git's value
    assert any(a[:2] == ["patch", "rollout"] for a in k.calls)  # worker restarted to read it


def test_spike_pins_and_unpins_keda() -> None:
    k = FakeKubectl()
    f = Faults(kubectl=k)
    f.inject(load_scenario("traffic-spike-keda-paused"))
    assert k.calls[0][-1] == "autoscaling.keda.sh/paused-replicas=1"
    f.cleanup()
    assert k.calls[-1][-1] == "autoscaling.keda.sh/paused-replicas-"
    assert not any(a[0] == "apply" for a in k.calls)  # nothing else to restore


def test_admission_fault_restarts_the_gateway_and_restores_git() -> None:
    k = FakeKubectl()
    f = Faults(kubectl=k)
    f.inject(load_scenario("admission-limit-low"))
    assert json.loads(k.calls[1][-1]) == {"data": {"ADMISSION_LIMIT": "2"}}
    assert k.calls[2][:3] == ["rollout", "restart", "deployment/gateway"]  # the gateway reads it
    assert not any(a[:2] == ["patch", "rollout"] for a in k.calls)  # the worker doesn't
    k.calls.clear()
    assert f.cleanup() == []
    restore = json.loads(next(a for a in k.calls if a[:2] == ["patch", "configmap"])[-1])
    assert restore == {"data": {"ADMISSION_LIMIT": "10"}}  # only the patched key, git's value
    assert k.calls[-1][:3] == ["rollout", "restart", "deployment/gateway"]


def test_memory_fault_goes_back_to_git() -> None:
    k = FakeKubectl()
    f = Faults(kubectl=k)
    f.inject({"fault": {"type": "memory_limit", "target": "inferedge", "memory": "200Mi"}})
    patch = k.calls[-1]
    assert patch[:7] == [
        "patch",
        "rollout",
        "worker",
        "-n",
        "inferedge",
        "--type",
        "json",
    ]  # a Rollout is a CRD
    assert json.loads(patch[-1]) == [
        {
            "op": "replace",
            "path": "/spec/template/spec/containers/0/resources/limits/memory",
            "value": "200Mi",
        },
        {
            "op": "replace",
            "path": "/spec/template/spec/containers/0/resources/requests/memory",
            "value": "200Mi",
        },
    ]
    f.cleanup()
    assert any(a[0] == "apply" for a in k.calls)


def test_cleanup_reports_problems_instead_of_raising() -> None:
    k = FakeKubectl(fail_on="apply")
    f = Faults(kubectl=k)
    f.inject(load_scenario("config-max-wait-500"))
    problems = f.cleanup()
    assert problems and "boom" in problems[0]


def test_only_the_inferedge_namespace() -> None:
    sc = load_scenario("config-max-wait-500")
    sc["fault"]["target"] = "kube-system"
    with pytest.raises(FaultError, match="inferedge namespace only"):
        Faults(kubectl=FakeKubectl()).inject(sc)
