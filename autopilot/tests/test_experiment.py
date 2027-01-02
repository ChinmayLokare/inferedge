"""Choosing the fix, the staging experiment and the re-check (design.md 8.6),
against a fake cluster whose staging actually responds to the changes."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from autopilot.evidence import evidence_from_k8s, evidence_from_query
from autopilot.experiment import ExperimentError, Lab, load_cfg, recheck, run_experiment
from autopilot.fixes import git_values_from_dir, propose_fix
from autopilot.mcp_client import McpClient
from autopilot.menus import load_menus
from autopilot.schemas import (
    AlertContext,
    ExperimentResult,
    Finding,
    FixProposal,
    IncidentState,
    Judgment,
)

T0 = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)
ALERT = AlertContext(
    name="InteractiveLatencyBurnRateFast",
    slo="interactive_latency",
    burn_rate=21.3,
    window_start=T0,
    window_end=T0 + timedelta(minutes=20),
)
MENUS = load_menus()
REPO = Path(__file__).resolve().parents[2]


class FakeCluster:
    """Production and staging as data; bench runs measure staging."""

    def __init__(
        self,
        prod_wait: str = "500",
        offered_peak: float = 30.0,
        prod_replicas: int = 1,
        prod_memory: str = "512Mi",
        stop_bench_after: int | None = None,
        prod_admission: str = "10",
    ) -> None:
        self.config = {
            "inferedge": {
                "ADMISSION_LIMIT": prod_admission,
                "MAX_WAIT_MS": prod_wait,
                "MAX_BATCH_SIZE": "16",
                "BATCHING_ENABLED": "true",
            },
            "inferedge-staging": {
                "ADMISSION_LIMIT": "10",
                "MAX_WAIT_MS": "0",
                "MAX_BATCH_SIZE": "16",
                "BATCHING_ENABLED": "true",
            },
        }
        self.replicas = {"inferedge": prod_replicas, "inferedge-staging": 1}
        self.memory = {"inferedge": prod_memory, "inferedge-staging": "2Gi"}
        self.offered_peak = offered_peak
        self.runs: dict[str, dict[str, Any]] = {}
        self.stop_after = stop_bench_after
        self.log: list[str] = []
        self.never_ready = False

    def _workload(self, ns: str, name: str) -> dict[str, Any]:
        n = self.replicas[ns]
        ready = 0 if self.never_ready else n
        return {
            "workloads": [
                {
                    "name": name,
                    "replicas": n,
                    "ready": ready,
                    "updated": ready,
                    "available": ready,
                    "containers": [
                        {"name": "worker", "resources": {"limits": {"memory": self.memory[ns]}}}
                    ],
                }
            ]
        }

    async def __call__(
        self, url: str, token: str, incident: str, tool: str, args: dict
    ) -> tuple[bool, str, dict | None]:
        assert token == "tok-e", "the experiment uses the experiment role"
        ns = args.get("namespace", "inferedge-staging")
        if tool == "get":
            if args["kind"] == "configmap":
                return (
                    False,
                    "",
                    {"configmaps": [{"name": "inferedge-config", "data": dict(self.config[ns])}]},
                )
            return False, "", self._workload(ns, args["name"])
        if tool == "patch_config":
            assert ns == "inferedge-staging"
            self.log.append(f"patch {args['key']}={args['value']}")
            self.config[ns][args["key"]] = args["value"]
            return False, "", {"restarted": ["worker"], "before": None, "after": args["value"]}
        if tool == "scale":
            self.log.append(f"scale {args['replicas']}")
            self.replicas["inferedge-staging"] = args["replicas"]
            return False, "", {}
        if tool == "set_memory_limit":
            self.log.append(f"memory {args['memory_mib']}")
            self.memory["inferedge-staging"] = f"{args['memory_mib']}Mi"
            return False, "", {}
        if tool == "query":
            return (
                False,
                "",
                {
                    "template": "offered_texts_rate",
                    "series": [
                        {"labels": {}, "max": self.offered_peak, "mean": self.offered_peak / 2}
                    ],
                },
            )
        if tool == "run":
            run_id = f"r{len(self.runs)}"
            rps = args["profile"]["phases"][0]["rps"]
            slow = (
                self.config["inferedge-staging"]["MAX_WAIT_MS"] == "500"
                or rps > 90 * self.replicas["inferedge-staging"]
            )
            stopped = self.stop_after is not None and len(self.runs) >= self.stop_after
            p95 = 520.0 + len(self.runs) if slow else 40.0 + len(self.runs)
            self.runs[run_id] = {
                "status": "stopped" if stopped else "done",
                "result": {
                    "total": {
                        "sent": 100,
                        "ok": 100,
                        "by_status": {"200": 100},
                        "error_rate": 0.0,
                        "p95_ms": p95,
                        "p99_ms": p95 + 20,
                    }
                },
            }
            self.log.append(f"bench {rps} rps")
            return False, "", {"run_id": run_id}
        if tool == "result":
            return False, "", {"run_id": args["run_id"], "error": "", **self.runs[args["run_id"]]}
        raise AssertionError(tool)


def lab(cluster: FakeCluster) -> Lab:
    async def no_sleep(_: float) -> None:
        return None

    mcp = McpClient(
        {"prometheus-mcp": "http://p/mcp", "k8s-mcp": "http://k/mcp", "bench-mcp": "http://b/mcp"},
        {"experiment": "tok-e"},
        transport=cluster,
        sleep=no_sleep,
    )
    return Lab(mcp, "inc-1", sleep=no_sleep)


def state(cause: str, findings: list[Finding] | None = None) -> IncidentState:
    j = Judgment(outcome="confident", cause=cause, confidence=0.9, checks_passed=True)  # type: ignore[arg-type]
    return IncidentState(incident_id="inc-1", alert=ALERT, judgments=[j], findings=findings or [])


async def git(values: dict[str, str]) -> dict[str, str]:
    return values


# --- choosing the fix ---


@pytest.mark.parametrize(
    ("live_wait", "git_cfg", "want"),
    [
        (
            "500",
            {"MAX_WAIT_MS": "0", "MAX_BATCH_SIZE": "16", "BATCHING_ENABLED": "true"},
            FixProposal(fix_id="revert_config", params={"key": "MAX_WAIT_MS", "value": "0"}),
        ),
        ("0", {"MAX_WAIT_MS": "0", "MAX_BATCH_SIZE": "16", "BATCHING_ENABLED": "true"}, None),
        ("500", {"MAX_WAIT_MS": "0", "MAX_BATCH_SIZE": "32", "BATCHING_ENABLED": "true"}, None),
    ],
    ids=["one key drifted", "nothing drifted", "two keys drifted"],
)
async def test_revert_config_comes_from_git(
    live_wait: str, git_cfg: dict[str, str], want: FixProposal | None
) -> None:
    c = FakeCluster(prod_wait=live_wait)

    async def gv() -> dict[str, str]:
        return git_cfg

    assert await propose_fix(state("config_regression"), MENUS, lab(c).mcp, gv) == want


async def test_git_values_from_this_repo() -> None:
    cfg = await git_values_from_dir(REPO)()
    assert (
        cfg["MAX_WAIT_MS"] == "0" and cfg["RERANK_ENABLED"] == "false"
    )  # values-k3d.yaml overrides values.yaml


def offered(peak: float) -> Finding:
    ev = evidence_from_query(
        {"template": "offered_texts_rate", "params": {"lane": "interactive", "window": "1m"}},
        {
            "template": "offered_texts_rate",
            "start": "2027-01-01T11:30:00Z",
            "end": "2027-01-01T12:20:00Z",
            "series": [{"labels": {}, "max": peak, "mean": peak / 2}],
        },
    )
    return Finding(hypothesis="capacity", verdict="supported", evidence=[ev], confidence=0.8)


@pytest.mark.parametrize(("peak", "replicas"), [(150.0, "3"), (30.0, "2"), (900.0, "4")])
async def test_scale_workers_from_offered_load(peak: float, replicas: str) -> None:
    fix = await propose_fix(
        state("capacity", [offered(peak)]), MENUS, lab(FakeCluster()).mcp, git_values_from_dir(REPO)
    )
    assert fix == FixProposal(fix_id="scale_workers", params={"replicas": replicas})


@pytest.mark.parametrize(
    ("live", "want"),
    [
        ("2", FixProposal(fix_id="set_admission_limit", params={"value": "10"})),
        ("10", FixProposal(fix_id="scale_workers", params={"replicas": "3"})),
        ("50", FixProposal(fix_id="scale_workers", params={"replicas": "3"})),
    ],
    ids=["lowered: restore git's limit", "as in git: scale", "raised: scale"],
)
async def test_capacity_restores_a_lowered_admission_limit(live: str, want: FixProposal) -> None:
    fix = await propose_fix(
        state("capacity", [offered(150.0)]),
        MENUS,
        lab(FakeCluster(prod_admission=live)).mcp,
        git_values_from_dir(REPO),
    )
    assert fix == want


def oom_finding(oom: bool) -> Finding:
    last = (
        "terminated: OOMKilled (exit 137) at 2027-01-01T12:10:00Z"
        if oom
        else "terminated: Completed (exit 0)"
    )
    pods = {
        "pods": [
            {
                "name": "worker-a",
                "phase": "Running",
                "containers": [{"name": "worker", "restarts": 3, "last_state": last}],
            }
        ]
    }
    return Finding(
        hypothesis="worker_health",
        verdict="supported",
        evidence=[
            evidence_from_k8s("get", {"kind": "pod"}, pods, (T0, T0 + timedelta(minutes=20)))
        ],
        confidence=0.8,
    )


@pytest.mark.parametrize(
    ("oom", "prod_memory", "want"),
    [(True, "512Mi", "1024"), (True, "1Gi", "2048"), (True, "2Gi", None), (False, "512Mi", None)],
    ids=["double 512", "double 1Gi", "already at the max", "not OOM"],
)
async def test_raise_memory_only_for_oom(oom: bool, prod_memory: str, want: str | None) -> None:
    fix = await propose_fix(
        state("worker_health", [oom_finding(oom)]),
        MENUS,
        lab(FakeCluster(prod_memory=prod_memory)).mcp,
        git_values_from_dir(REPO),
    )
    assert (fix.params["memory_mib"] if fix else None) == want


async def test_no_automatic_fix_for_other_causes() -> None:
    assert (
        await propose_fix(state("cache"), MENUS, lab(FakeCluster()).mcp, git_values_from_dir(REPO))
        is None
    )


# --- the experiment ---


async def test_config_experiment_reproduces_fixes_and_restores() -> None:
    c = FakeCluster(prod_wait="500", offered_peak=30)
    fix = FixProposal(fix_id="revert_config", params={"key": "MAX_WAIT_MS", "value": "0"})
    result = await run_experiment(state("config_regression"), fix, MENUS, lab(c))
    assert c.log == [
        "patch MAX_WAIT_MS=500",
        "bench 30 rps",
        "bench 30 rps",
        "patch MAX_WAIT_MS=0",
        "bench 30 rps",
        "bench 30 rps",
        "patch MAX_WAIT_MS=0",
    ]
    assert c.config["inferedge-staging"]["MAX_WAIT_MS"] == "0"  # staging back as it was
    assert (
        (result.baseline_p95_ms, result.fixed_p95_ms) == (520.0, 42.0)
        and result.slo_met
        and result.repeat_agreed
    )
    assert recheck(result)[0]


async def test_capacity_experiment_scales_and_scales_back() -> None:
    c = FakeCluster(offered_peak=100.0)
    result = await run_experiment(
        state("capacity"),
        FixProposal(fix_id="scale_workers", params={"replicas": "2"}),
        MENUS,
        lab(c),
    )
    assert c.log == [
        "bench 100 rps",
        "bench 100 rps",
        "scale 2",
        "bench 100 rps",
        "bench 100 rps",
        "scale 1",
    ]
    assert c.replicas["inferedge-staging"] == 1 and result.slo_met


async def test_admission_experiment_copies_production_then_restores() -> None:
    c = FakeCluster(offered_peak=50.0, prod_admission="2")
    await run_experiment(
        state("capacity"),
        FixProposal(fix_id="set_admission_limit", params={"value": "10"}),
        MENUS,
        lab(c),
    )
    assert c.log[0] == "patch ADMISSION_LIMIT=2"  # staging reproduces production first
    assert "patch ADMISSION_LIMIT=10" in c.log  # then the fix
    assert c.config["inferedge-staging"]["ADMISSION_LIMIT"] == "10"  # back to staging's own
    assert c.config["inferedge"]["ADMISSION_LIMIT"] == "2"  # production untouched


async def test_memory_experiment_copies_production_limit_first() -> None:
    c = FakeCluster(prod_memory="512Mi")
    await run_experiment(
        state("worker_health"),
        FixProposal(fix_id="raise_memory_limit", params={"memory_mib": "1024"}),
        MENUS,
        lab(c),
    )
    assert (
        c.log[0] == "memory 512"
        and c.log[3] == "memory 1024"
        and c.log[-1] == "memory 2048"
        and c.memory["inferedge-staging"] == "2048Mi"
    )


async def test_a_stopped_run_still_restores_staging() -> None:
    c = FakeCluster(prod_wait="500", stop_bench_after=1)  # the kill switch stops the 2nd run
    with pytest.raises(ExperimentError, match="stopped"):
        await run_experiment(
            state("config_regression"),
            FixProposal(fix_id="revert_config", params={"key": "MAX_WAIT_MS", "value": "0"}),
            MENUS,
            lab(c),
        )
    assert (
        c.config["inferedge-staging"]["MAX_WAIT_MS"] == "0" and c.log[-1] == "patch MAX_WAIT_MS=0"
    )


async def test_staging_that_never_becomes_ready() -> None:
    c = FakeCluster(prod_wait="500")
    c.never_ready = True
    with pytest.raises(ExperimentError):
        await run_experiment(
            state("config_regression"),
            FixProposal(fix_id="revert_config", params={"key": "MAX_WAIT_MS", "value": "0"}),
            MENUS,
            lab(c),
        )


# --- the re-check ---


def result(
    b: tuple[float, float],
    f: tuple[float, float],
    slo: bool = True,
    err: tuple[float, float] = (0.0, 0.0),
) -> ExperimentResult:
    return ExperimentResult(
        run_id="r",
        baseline_p95_ms=b[0],
        baseline_repeat_p95_ms=b[1],
        fixed_p95_ms=f[0],
        fixed_repeat_p95_ms=f[1],
        baseline_error_rate=err[0],
        error_rate=err[1],
        slo_met=slo,
        repeat_agreed=True,
    )


@pytest.mark.parametrize(
    ("r", "ok", "why"),
    [
        (result((520, 510), (42, 45)), True, "510 -> 45"),
        (result((520, 510), (42, 45), slo=False), False, "SLO"),
        (result((120, 60), (40, 45)), False, "repeat-run gap"),
        (result((520, 510), (42, 45), err=(0.0, 0.05)), False, "error rate rose"),
        (result((520, 510), (42, 45), err=(0.2, 0.0)), True, ""),
    ],
    ids=["clear win", "SLO not met", "noise larger than the win", "errors rose", "errors fell"],
)
def test_recheck(r: ExperimentResult, ok: bool, why: str) -> None:
    got, reason = recheck(r, load_cfg())
    assert got is ok and why in reason
