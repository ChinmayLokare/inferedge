"""The model adapter (against a stub chat model) and the runner (real graph,
scripted model, fake MCP servers and GitHub)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import BaseModel

from autopilot.budget import load_models
from autopilot.graph import build_graph, checkpoint_serde
from autopilot.llm import LLMUnavailable
from autopilot.llm_adapters import ModelAdapter, build_llm
from autopilot.mcp_client import McpClient
from autopilot.runner import Runner, incident_id
from test_graph import REVERT, Steps, confident_llm, deps, fake_servers

# --- adapter ---


class Answer(BaseModel):
    verdict: str


class StubRaw:
    def __init__(self, content: str = "", tokens: tuple[int, int] = (1000, 200)) -> None:
        self.content = content
        self.usage_metadata = {"input_tokens": tokens[0], "output_tokens": tokens[1]}


class StubChat:
    def __init__(self, out: dict[str, Any] | Exception) -> None:
        self.out = out
        self.methods: list[str] = []

    def with_structured_output(
        self, schema: type[BaseModel], method: str, include_raw: bool
    ) -> StubChat:
        assert include_raw
        self.methods.append(method)
        return self

    async def ainvoke(self, messages: list[tuple[str, str]]) -> dict[str, Any]:
        assert messages[0][0] == "system" and messages[1][0] == "human"
        if isinstance(self.out, Exception):
            raise self.out
        return self.out


HAIKU = load_models()["default"]


async def test_adapter_parses_and_prices() -> None:
    chat = StubChat(
        {
            "raw": StubRaw(tokens=(50_000, 2_000)),
            "parsed": Answer(verdict="supported"),
            "parsing_error": None,
        }
    )
    out, usage = await ModelAdapter(HAIKU, chat).structured("sys", "user", Answer)
    assert out == {"verdict": "supported"} and chat.methods == ["json_schema"]
    assert (usage.input_tokens, usage.output_tokens) == (
        50_000,
        2_000,
    ) and usage.cost_usd == pytest.approx((50_000 * 0.10 + 2_000 * 0.50) / 1e6)


async def test_adapter_returns_text_it_cant_parse() -> None:
    out, _ = await ModelAdapter(
        HAIKU, StubChat({"raw": StubRaw("not json"), "parsed": None, "parsing_error": "bad"})
    ).structured("s", "u", Answer)
    assert out == "not json"


async def test_adapter_falls_back_then_gives_up() -> None:
    fallback = ModelAdapter(
        load_models()["comparison"],
        StubChat({"raw": StubRaw(), "parsed": Answer(verdict="refuted"), "parsing_error": None}),
    )
    primary = ModelAdapter(HAIKU, StubChat(RuntimeError("529 overloaded")), fallback)
    out, _ = await primary.structured("s", "u", Answer)
    assert out == {"verdict": "refuted"}
    dead = ModelAdapter(
        HAIKU, StubChat(RuntimeError("529")), ModelAdapter(HAIKU, StubChat(ConnectionError("down")))
    )
    with pytest.raises(LLMUnavailable, match="ConnectionError"):
        await dead.structured("s", "u", Answer)


def test_build_llm_uses_the_configured_models() -> None:
    m = build_llm()
    assert (
        m.name == "claude-haiku-5-5"
        and m.fallback is not None
        and m.fallback.name == "claude-sonnet-5-6"
        and m.fallback.fallback is None
    )


# --- runner ---

T_ACTIVE = "2027-01-01T12:05:00Z"


def alerts(*items: tuple[str, str, str]) -> dict[str, Any]:
    return {
        "alerts": [
            {
                "name": n,
                "state": st,
                "severity": sev,
                "active_at": T_ACTIVE,
                "value": "21.3",
                "labels": {"slo": "interactive_latency", "severity": sev},
            }
            for n, st, sev in items
        ]
    }


class AlertServers:
    def __init__(self, answer: dict[str, Any]) -> None:
        self.answer = answer

    async def __call__(
        self, url: str, token: str, incident: str, tool: str, args: dict
    ) -> tuple[bool, str, dict | None]:
        if tool == "active_alerts":
            return False, "", self.answer
        return await fake_servers(url, token, incident, tool, args)


class FakeGH:
    def __init__(self, state: dict[str, Any]) -> None:
        self.state = state

    async def pr_state(self, number: int) -> dict[str, Any]:
        assert number == 1
        return self.state


def make_runner(
    answer: dict[str, Any], steps: Steps, saver: Any, gh: Any = None, now: datetime | None = None
) -> Runner:
    d = deps(confident_llm(), steps)

    async def no_sleep(_: float) -> None:
        return None

    d.mcp = McpClient(
        {"prometheus-mcp": "http://p/mcp", "k8s-mcp": "http://k/mcp"},
        {"worker": "tok-w"},
        transport=AlertServers(answer),
        sleep=no_sleep,
    )
    clock = [now or datetime(2027, 1, 1, 12, 30, tzinfo=UTC)]
    r = Runner(
        build_graph(d, saver),
        d.mcp,
        gh,
        cfg={"alert_poll_seconds": 30, "trigger_severities": ["page"], "lookback_minutes": 15},
        gh_cfg={"abandon_after_hours": 24, "poll_seconds": 60},
        now=lambda: clock[0],
    )
    r.clock = clock  # type: ignore[attr-defined]
    return r


async def drain(r: Runner) -> None:
    while r.tasks:
        await asyncio.gather(*list(r.tasks))


async def test_one_incident_per_firing_page_alert() -> None:
    r = make_runner(
        alerts(
            ("InteractiveLatencyBurnRateFast", "firing", "page"),
            ("InteractiveLatencyBurnRateSlow", "firing", "ticket"),
            ("JobCompletionBurnRateFast", "pending", "page"),
        ),
        Steps(fix=REVERT),
        InMemorySaver(serde=checkpoint_serde()),
    )
    started = await r.poll_alerts()
    assert started == [incident_id("InteractiveLatencyBurnRateFast", T_ACTIVE)]
    assert await r.poll_alerts() == []  # still open: no second incident
    await drain(r)
    iid = started[0]
    assert r.results[iid].status == "awaiting_review" and iid in r.awaiting
    assert r.results[iid].alert.window_start == datetime(
        2027, 1, 1, 11, 50, tzinfo=UTC
    )  # 15 min before active


@pytest.mark.parametrize(
    ("gh_state", "advance_h", "status"),
    [
        ({"state": "closed", "merged": True}, 0, "resolved"),
        ({"state": "closed", "merged": False}, 0, "abandoned"),
        ({"state": "open", "merged": False}, 25, "abandoned"),
    ],
    ids=["merged", "closed", "no review for 24 h"],
)
async def test_reviews_resume_the_incident(
    gh_state: dict[str, Any], advance_h: int, status: str
) -> None:
    r = make_runner(
        alerts(("InteractiveLatencyBurnRateFast", "firing", "page")),
        Steps(fix=REVERT),
        InMemorySaver(serde=checkpoint_serde()),
        gh=FakeGH(gh_state),
    )
    [iid] = await r.poll_alerts()
    await drain(r)
    r.clock[0] += timedelta(hours=advance_h)  # type: ignore[attr-defined]
    assert await r.poll_reviews() == [iid]
    await drain(r)
    assert r.results[iid].status == status and iid not in r.awaiting and not r.open_by_alert


async def test_open_review_keeps_waiting() -> None:
    r = make_runner(
        alerts(("InteractiveLatencyBurnRateFast", "firing", "page")),
        Steps(fix=REVERT),
        InMemorySaver(serde=checkpoint_serde()),
        gh=FakeGH({"state": "open", "merged": False}),
    )
    await r.poll_alerts()
    await drain(r)
    assert await r.poll_reviews() == [] and len(r.awaiting) == 1


async def test_recover_finds_incidents_paused_before_a_restart() -> None:
    saver = InMemorySaver(serde=checkpoint_serde())
    first = make_runner(
        alerts(("InteractiveLatencyBurnRateFast", "firing", "page")), Steps(fix=REVERT), saver
    )
    [iid] = await first.poll_alerts()
    await drain(first)
    second = make_runner(alerts(), Steps(fix=REVERT), saver)  # a restarted pod, same checkpointer
    await second.recover(saver)
    assert iid in second.awaiting and second.open_by_alert == {
        "InteractiveLatencyBurnRateFast": iid
    }


class BrokenGraph:
    """A graph whose incidents crash."""

    def __init__(self) -> None:
        self.calls = 0

    async def ainvoke(self, payload: Any, cfg: Any) -> Any:
        self.calls += 1
        raise RuntimeError("bug in a node")


async def test_a_failing_incident_doesnt_stop_the_runner() -> None:
    answer = alerts(("InteractiveLatencyBurnRateFast", "firing", "page"))
    r = make_runner(answer, Steps(fix=REVERT), InMemorySaver(serde=checkpoint_serde()))
    r.graph = BrokenGraph()
    [first] = await r.poll_alerts()
    await drain(r)  # the incident crashed; the runner didn't
    assert not r.open_by_alert and first not in r.awaiting and first not in r.results
    answer["alerts"][0]["active_at"] = "2027-01-01T12:20:00Z"  # the alert fires again later
    [second] = await r.poll_alerts()
    await drain(r)
    assert second != first and r.graph.calls == 2
