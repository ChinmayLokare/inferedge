"""Planner (design.md 8.3) and judge (8.5): code checks, the model's rubric, code decides."""

from __future__ import annotations

import copy
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from autopilot.budget import BudgetTracker
from autopilot.evidence import evidence_from_query
from autopilot.judge import CheckResult, Rubric, decide, judge, rerun_checks, values_match
from autopilot.llm import FakeLLM
from autopilot.mcp_client import McpClient
from autopilot.menus import load_menus
from autopilot.planner import plan, recent_changes
from autopilot.schemas import AlertContext, Budget, Finding, Judgment, Plan

T0 = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)
ALERT = AlertContext(
    name="InteractiveLatencyBurnRateFast",
    slo="interactive_latency",
    burn_rate=21.3,
    window_start=T0,
    window_end=T0 + timedelta(minutes=20),
)
MENUS = load_menus()
WINDOW = (T0 - timedelta(minutes=30), T0 + timedelta(minutes=20))
QUERY = {
    "template": "queue_wait_p95",
    "unit": "seconds",
    "start": "2027-01-01T11:30:00Z",
    "end": "2027-01-01T12:20:00Z",
    "series": [
        {
            "labels": {},
            "mean": 0.26,
            "max": 0.51,
            "min": 0.02,
            "last": 0.5,
            "change_points": [
                {"time": "2027-01-01T12:01:30Z", "before_mean": 0.02, "after_mean": 0.5}
            ],
        }
    ],
}
Q_ARGS = {
    "template": "queue_wait_p95",
    "params": {"lane": "interactive", "window": "1m"},
    "minutes": 50,
}


class FakeServers:
    def __init__(self, query: dict[str, Any] | None = None, fail: set[str] | None = None) -> None:
        self.query, self.fail = query or QUERY, fail or set()
        self.calls: list[tuple[str, dict]] = []

    async def __call__(
        self, url: str, token: str, incident: str, tool: str, args: dict
    ) -> tuple[bool, str, dict | None]:
        self.calls.append((tool, args))
        if tool in self.fail:
            raise OSError("down")
        answers = {
            "query": self.query,
            "history": {
                "revisions": [
                    {
                        "name": "worker-new",
                        "created": "2027-01-01T12:01:00Z",
                        "template_annotations": {"checksum/config": "bbbbbbbbbbbbbbbb"},
                    }
                ]
            },
            "get": {
                "configmaps": [
                    {
                        "name": "inferedge-config",
                        "data": {"MAX_WAIT_MS": "500", "REDIS_URL": "redis://redis:6379"},
                    }
                ]
            },
        }
        return False, "", answers[tool]


def mcp(servers: FakeServers) -> McpClient:
    async def no_sleep(_: float) -> None:
        return None

    return McpClient(
        {"prometheus-mcp": "http://p/mcp", "k8s-mcp": "http://k/mcp"},
        {"worker": "tok-w"},
        transport=servers,
        sleep=no_sleep,
    )


def finding(h: str, verdict: str, conf: float = 0.8) -> Finding:
    ev = [evidence_from_query(Q_ARGS, QUERY)] if verdict in ("supported", "refuted") else []
    return Finding.model_validate(
        {
            "hypothesis": h,
            "verdict": verdict,
            "evidence": ev,
            "confidence": 0.0 if verdict == "not_checked" else conf,
        }
    )


PLAN = Plan(round=1, hypotheses=["config_regression", "capacity", "worker_health"], rationale="r")


def rubric(cause: str | None = "config_regression", timing: bool = True) -> Rubric:
    items = [
        {
            "hypothesis": "config_regression",
            "about_hypothesis": True,
            "magnitude_explains": True,
            "timing_lines_up": timing,
            "alternatives_refuted": True,
        }
    ]
    return Rubric.model_validate(
        {
            "items": items,
            "cause": cause,
            "confidence": 0.9,
            "reasons": ["queue wait jumped right after the config change"],
        }
    )


# --- planner ---


async def test_recent_changes_as_data() -> None:
    text = await recent_changes(mcp(FakeServers()), "inc-1", WINDOW)
    assert (
        text.startswith("<recent_changes>")
        and "checksum/config=bbbbbbbbbbbb" in text
        and "MAX_WAIT_MS=500" in text
        and "REDIS_URL" not in text
    )
    down = await recent_changes(mcp(FakeServers(fail={"history"})), "inc-1", WINDOW)
    assert "history unavailable" in down and "MAX_WAIT_MS=500" in down


async def test_plan_round_is_set_by_code() -> None:
    llm = FakeLLM(
        {
            "PlanOut": [
                {
                    "hypotheses": ["config_regression", "capacity"],
                    "rationale": "queue wait jumped after a config change",
                }
            ]
        }
    )
    p, fallback = await plan(
        1, ALERT, "<recent_changes>x</recent_changes>", MENUS, llm, BudgetTracker(Budget())
    )
    assert (p.round, p.hypotheses, fallback) == (1, ["config_regression", "capacity"], False)
    system, user = llm.calls[0][1], llm.calls[0][2]
    assert "`config_regression`" in system and "<alert>" in user and "<recent_changes>" in user


async def test_invalid_plan_twice_falls_back_to_the_runbook_order() -> None:
    llm = FakeLLM(
        {
            "PlanOut": [
                {"hypotheses": ["config_regression"], "rationale": "r"},
                {"hypotheses": ["reboot_everything", "capacity"], "rationale": "r"},
            ]
        }
    )
    p, fallback = await plan(1, ALERT, "", MENUS, llm, BudgetTracker(Budget()))
    assert (
        fallback
        and p.hypotheses == ["capacity", "config_regression", "worker_health"]
        and "fallback" in p.rationale
    )


async def test_round_two_sees_the_previous_findings() -> None:
    llm = FakeLLM({"PlanOut": [{"hypotheses": ["rollout", "cache"], "rationale": "r"}]})
    prev = [finding("config_regression", "refuted"), finding("capacity", "refuted")]
    j = Judgment(
        outcome="inconclusive",
        cause=None,
        confidence=0,
        checks_passed=True,
        reasons=["0 hypotheses supported (need exactly 1)"],
    )
    p, _ = await plan(2, ALERT, "", MENUS, llm, BudgetTracker(Budget()), prev, j)
    user = llm.calls[0][2]
    assert (
        p.round == 2
        and "<previous_findings>" in user
        and "need exactly 1" in user
        and "round 2" in llm.calls[0][1]
    )


# --- judge: deterministic checks ---


@pytest.mark.parametrize(
    ("a", "b", "ok"),
    [
        (0.5, 0.5, True),
        (0.5, 0.509, True),
        (0.5, 0.52, False),
        (0.0, 0.0, True),
        (0.0, 0.001, False),
        (100.0, 98.1, True),
        (100.0, 97.9, False),
    ],
)
def test_values_match(a: float, b: float, ok: bool) -> None:
    assert values_match(a, b) is ok


async def test_rerun_keeps_matching_findings() -> None:
    fs = [
        finding("config_regression", "supported"),
        finding("capacity", "refuted"),
        finding("cache", "not_checked"),
    ]
    servers = FakeServers()
    r = await rerun_checks(fs, mcp(servers), "inc-1")
    assert len(r.passed) == 3 and not r.discarded and not r.could_not_run
    tool, args = servers.calls[0]
    assert (
        tool == "query" and args["end"] == "2027-01-01T12:20:00Z" and args["minutes"] == 50
    )  # same absolute range


async def test_rerun_discards_a_finding_whose_numbers_dont_match() -> None:
    changed = copy.deepcopy(QUERY)
    changed["series"][0]["max"] = 0.61  # the cited 0.51 is now 20% off
    r = await rerun_checks(
        [finding("config_regression", "supported")], mcp(FakeServers(query=changed)), "inc-1"
    )
    assert not r.passed and "s0.max: cited 0.51, re-run 0.61" in r.discarded[0][1]


async def test_a_check_that_cant_run_escalates() -> None:
    fs = [finding("config_regression", "supported"), finding("capacity", "refuted")]
    r = await rerun_checks(fs, mcp(FakeServers(fail={"query"})), "inc-1")
    assert r.could_not_run
    j = decide(PLAN, r, rubric(), 1, 2)
    assert (
        j.outcome == "escalate"
        and not j.checks_passed
        and any("a human decides" in x for x in j.reasons)
    )


# --- judge: code decides ---


def checks(*fs: Finding, discarded: list[tuple[Finding, str]] | None = None) -> CheckResult:
    return CheckResult(passed=list(fs), discarded=discarded or [])


@pytest.mark.parametrize(
    ("case", "result", "rub", "round_no", "want", "cause"),
    [
        (
            "one cause, confirmed",
            checks(finding("config_regression", "supported"), finding("capacity", "refuted")),
            rubric(),
            1,
            "confident",
            "config_regression",
        ),
        (
            "two causes, round 1",
            checks(finding("config_regression", "supported"), finding("capacity", "supported")),
            rubric(),
            1,
            "inconclusive",
            None,
        ),
        (
            "two causes, last round",
            checks(finding("config_regression", "supported"), finding("capacity", "supported")),
            rubric(),
            2,
            "escalate",
            None,
        ),
        (
            "timing doesn't line up",
            checks(finding("config_regression", "supported"), finding("capacity", "refuted")),
            rubric(timing=False),
            1,
            "inconclusive",
            None,
        ),
        (
            "rubric names another cause",
            checks(finding("config_regression", "supported"), finding("capacity", "refuted")),
            rubric(cause="capacity"),
            1,
            "inconclusive",
            None,
        ),
        (
            "no rubric",
            checks(finding("config_regression", "supported"), finding("capacity", "refuted")),
            None,
            1,
            "inconclusive",
            None,
        ),
        (
            "top two not checked",
            checks(
                finding("config_regression", "supported"),
                finding("capacity", "not_checked"),
                finding("worker_health", "refuted"),
            ),
            rubric(),
            1,
            "inconclusive",
            None,
        ),
        (
            "only one checked",
            checks(finding("config_regression", "supported"), finding("capacity", "not_checked")),
            rubric(),
            1,
            "escalate",
            None,
        ),
        (
            "cited numbers didn't match",
            checks(
                finding("capacity", "refuted"),
                finding("worker_health", "refuted"),
                discarded=[(finding("config_regression", "supported"), "max off")],
            ),
            rubric(),
            1,
            "inconclusive",
            None,
        ),
    ],
    ids=lambda v: v if isinstance(v, str) and " " in v else None,
)
def test_decide(
    case: str, result: CheckResult, rub: Rubric | None, round_no: int, want: str, cause: str | None
) -> None:
    j = decide(PLAN, result, rub, round_no, 2)
    assert (j.outcome, j.cause) == (want, cause), j.reasons
    if want == "confident":
        assert j.checks_passed and j.confidence == pytest.approx(
            0.8
        )  # the lower of the finding's and the rubric's


async def test_judge_end_to_end() -> None:
    llm = FakeLLM({"Rubric": [rubric().model_dump()]})
    fs = [
        finding("config_regression", "supported"),
        finding("capacity", "refuted"),
        finding("worker_health", "refuted"),
    ]
    j = await judge(
        PLAN, fs, ALERT, mcp(FakeServers()), llm, BudgetTracker(Budget()), "inc-1", 1, 2
    )
    assert j.outcome == "confident" and j.cause == "config_regression"
    assert "<finding>" in llm.calls[0][2] and "<alert>" in llm.calls[0][2]
