"""The change and escalation steps (design.md 8.7, 8.10) against a fake GitHub."""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml

from autopilot.change import (
    ChangeError,
    GitHub,
    apply_fix_to_values,
    escalate,
    load_github_cfg,
    open_change,
    pr_number,
    watch_outcome,
)
from autopilot.schemas import (
    AlertContext,
    Evidence,
    ExperimentResult,
    Finding,
    FixProposal,
    IncidentState,
    Judgment,
    Plan,
)

REPO = Path(__file__).resolve().parents[2]
VALUES = (REPO / "charts/inferedge/values-k3d.yaml").read_text(encoding="utf-8")
T0 = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)
CFG = load_github_cfg()


def changed_lines(a: str, b: str) -> int:
    la, lb = a.splitlines(), b.splitlines()
    return sum(1 for x in lb if x not in la) + sum(1 for x in la if x not in lb)


@pytest.mark.parametrize(
    ("fix", "path", "want"),
    [
        (
            FixProposal(fix_id="revert_config", params={"key": "MAX_WAIT_MS", "value": "0"}),
            ["config", "MAX_WAIT_MS"],
            "0",
        ),
        (
            FixProposal(fix_id="set_admission_limit", params={"value": "40"}),
            ["config", "ADMISSION_LIMIT"],
            "40",
        ),
        (FixProposal(fix_id="scale_workers", params={"replicas": "3"}), ["keda", "minReplicas"], 3),
        (
            FixProposal(fix_id="raise_memory_limit", params={"memory_mib": "1024"}),
            ["resources", "worker", "limits", "memory"],
            "1024Mi",
        ),
    ],
    ids=["revert config", "admission limit", "scale (KEDA floor)", "memory"],
)
def test_fix_edits_the_real_values_file(fix: FixProposal, path: list[str], want: Any) -> None:
    new, line = apply_fix_to_values(VALUES, fix)
    got: Any = yaml.safe_load(new)
    for k in path:
        got = got[k]
    assert got == want and ".".join(path) in line
    assert changed_lines(VALUES, new) <= 3  # a small diff
    assert (
        new.startswith("# Laptop profile for the k3d cluster")
        and 'WORKER_RELEASE: "m2-canary-good"   # harmless change' in new
    )  # comments kept


def test_existing_key_is_replaced_keeping_its_comment() -> None:
    text = 'config:\n  MAX_WAIT_MS: "500"   # the incident\n  RERANK_ENABLED: "false"\n'
    new, _ = apply_fix_to_values(
        text, FixProposal(fix_id="revert_config", params={"key": "MAX_WAIT_MS", "value": "0"})
    )
    assert new == 'config:\n  MAX_WAIT_MS: "0"   # the incident\n  RERANK_ENABLED: "false"\n'


def test_refuses_edits_it_cant_make_precisely() -> None:
    with pytest.raises(ChangeError, match="resources block"):
        apply_fix_to_values(
            VALUES + "resources:\n  gateway: {}\n",
            FixProposal(fix_id="raise_memory_limit", params={"memory_mib": "1024"}),
        )
    with pytest.raises(ChangeError):
        apply_fix_to_values(VALUES, FixProposal(fix_id="rollback_model", params={}))


class FakeGitHub:
    def __init__(self, fail: str = "") -> None:
        self.requests: list[tuple[str, str, Any]] = []
        self.files = {CFG["values_file"]: VALUES}
        self.fail = fail

    def handler(self, req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content) if req.content else None
        path = req.url.path.removeprefix("/repos/ChinmayLokare/inferedge")
        self.requests.append((req.method, path, body))
        assert req.headers["Authorization"] == "Bearer gh-test-token"
        if self.fail and self.fail in path:
            return httpx.Response(403, json={"message": "Resource not accessible by integration"})
        if req.method == "GET" and path == "/git/ref/heads/main":
            return httpx.Response(200, json={"object": {"sha": "abc123"}})
        if req.method == "POST" and path == "/git/refs":
            return httpx.Response(201, json={})
        if req.method == "GET" and path.startswith("/contents/"):
            f = path.removeprefix("/contents/")
            return httpx.Response(
                200,
                json={
                    "content": base64.b64encode(self.files[f].encode()).decode(),
                    "sha": "file-sha",
                },
            )
        if req.method == "PUT" and path.startswith("/contents/"):
            assert body is not None
            self.files[path.removeprefix("/contents/")] = base64.b64decode(body["content"]).decode()
            return httpx.Response(200, json={})
        if req.method == "POST" and path == "/pulls":
            return httpx.Response(
                201,
                json={"number": 7, "html_url": "https://github.com/ChinmayLokare/inferedge/pull/7"},
            )
        if req.method == "POST" and path.endswith("/labels"):
            return httpx.Response(200, json=[])
        if req.method == "POST" and path == "/issues":
            return httpx.Response(
                201, json={"html_url": "https://github.com/ChinmayLokare/inferedge/issues/8"}
            )
        return httpx.Response(404, json={"message": f"unexpected {req.method} {path}"})


def gh(fake: FakeGitHub) -> GitHub:
    return GitHub(
        "gh-test-token",
        "ChinmayLokare",
        "inferedge",
        httpx.AsyncClient(transport=httpx.MockTransport(fake.handler)),
    )


def incident() -> IncidentState:
    alert = AlertContext(
        name="InteractiveLatencyBurnRateFast",
        slo="interactive_latency",
        burn_rate=21.3,
        window_start=T0,
        window_end=T0 + timedelta(minutes=20),
    )
    ev = Evidence(
        tool="prometheus-mcp.query",
        template="queue_wait_p95",
        params={"lane": "interactive"},
        start=T0,
        end=T0 + timedelta(minutes=20),
        summary="queue_wait_p95: 0.02 -> 0.5 s at 12:01:30",
        values={"s0.max": 0.51},
    )
    return IncidentState(
        incident_id="inc-42",
        alert=alert,
        plans=[Plan(round=1, hypotheses=["config_regression", "capacity"], rationale="r")],
        findings=[
            Finding(
                hypothesis="config_regression",
                verdict="supported",
                evidence=[ev],
                confidence=0.85,
                round=1,
            )
        ],
        judgments=[
            Judgment(
                outcome="confident",
                cause="config_regression",
                confidence=0.85,
                checks_passed=True,
                reasons=["jump one minute after the config change"],
            )
        ],
        fix=FixProposal(fix_id="revert_config", params={"key": "MAX_WAIT_MS", "value": "0"}),
        experiment=ExperimentResult(
            run_id="r",
            baseline_p95_ms=520,
            baseline_repeat_p95_ms=510,
            fixed_p95_ms=42,
            fixed_repeat_p95_ms=45,
            baseline_error_rate=0.2,
            error_rate=0.0,
            slo_met=True,
            repeat_agreed=True,
        ),
        spent_usd=0.0123,
        model_calls=7,
    )


async def test_open_change_makes_one_reviewable_pr() -> None:
    fake = FakeGitHub()
    url = await open_change(incident(), gh(fake), CFG)
    assert url.endswith("/pull/7") and pr_number(url) == 7
    assert [(m, p) for m, p, _ in fake.requests] == [
        ("GET", "/git/ref/heads/main"),
        ("POST", "/git/refs"),
        ("GET", "/contents/charts/inferedge/values-k3d.yaml"),
        ("PUT", "/contents/charts/inferedge/values-k3d.yaml"),
        ("POST", "/pulls"),
        ("POST", "/issues/7/labels"),
    ]
    assert fake.requests[1][2] == {"ref": "refs/heads/autopilot/inc-42", "sha": "abc123"}
    assert yaml.safe_load(fake.files[CFG["values_file"]])["config"]["MAX_WAIT_MS"] == "0"
    pr = fake.requests[4][2]
    assert pr["base"] == "main" and pr["head"] == "autopilot/inc-42"
    for must in (
        "inc-42",
        "config_regression",
        "queue_wait_p95",
        "520 / 510 ms",
        "42 / 45 ms",
        "SLO met with the fix: True",
        "Autopilot can't merge",
    ):
        assert must in pr["body"], must
    assert fake.requests[5][2] == {"labels": ["autopilot"]}


async def test_no_merge_is_ever_requested() -> None:
    fake = FakeGitHub()
    await open_change(incident(), gh(fake), CFG)
    await escalate(incident(), "why", gh(fake), CFG)
    assert not any("merge" in p for _, p, _ in fake.requests)
    assert not any("merge" in name for name in dir(GitHub) if not name.startswith("_"))


async def test_github_errors_surface() -> None:
    with pytest.raises(ChangeError, match="403"):
        await open_change(incident(), gh(FakeGitHub(fail="/pulls")), CFG)


async def test_escalation_issue() -> None:
    fake = FakeGitHub()
    url = await escalate(incident(), "re-check failed: SLO not met in staging", gh(fake), CFG)
    method, path, body = fake.requests[-1]
    assert (
        url.endswith("/issues/8")
        and (method, path) == ("POST", "/issues")
        and body["labels"] == ["autopilot-escalation"]
    )
    assert "re-check failed" in body["body"] and "No change was made to production" in body["body"]
    text = await escalate(incident(), "offline", None, CFG)
    assert "offline" in text


class FakeProd:
    def __init__(self, phases: list[str], value: str = "0") -> None:
        self.phases, self.value = phases, value

    async def call(self, server: str, tool: str, args: dict, role: str, incident_id: str) -> dict:
        assert role == "worker" and tool == "get" and args["namespace"] == "inferedge"
        if args["kind"] == "rollout":
            return {
                "workloads": [
                    {
                        "name": "worker",
                        "phase": self.phases.pop(0) if len(self.phases) > 1 else self.phases[0],
                    }
                ]
            }
        return {"configmaps": [{"name": "inferedge-config", "data": {"MAX_WAIT_MS": self.value}}]}


@pytest.mark.parametrize(
    ("phases", "value", "ok", "what"),
    [
        (["Progressing", "Paused", "Healthy"], "0", True, "fix live in production"),
        (["Progressing", "Degraded"], "0", False, "rolled back"),
        (["Healthy"], "500", False, "no healthy outcome"),
    ],
    ids=["canary promoted", "canary rolled back", "fix never live"],
)
async def test_watch_outcome(phases: list[str], value: str, ok: bool, what: str) -> None:
    async def no_sleep(_: float) -> None:
        return None

    cfg = CFG | {"outcome_timeout_seconds": 90, "outcome_poll_seconds": 30}
    got, text = await watch_outcome(incident(), FakeProd(phases, value), cfg, no_sleep)
    assert got is ok and what in text


def test_an_edit_that_changes_more_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """The guard behind the text editor: if an edit ever touches another
    setting, the change is refused rather than put in a PR."""
    import autopilot.change as change_mod

    real = change_mod._set_child

    def sloppy(text: str, parent: str, key: str, value: str) -> str:
        return real(text, parent, key, value).replace(
            'RERANK_ENABLED: "false"', 'RERANK_ENABLED: "true"'
        )

    monkeypatch.setattr(change_mod, "_set_child", sloppy)
    with pytest.raises(ChangeError, match="changed more than"):
        apply_fix_to_values(
            VALUES, FixProposal(fix_id="revert_config", params={"key": "MAX_WAIT_MS", "value": "0"})
        )
