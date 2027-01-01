"""Tests for bench-mcp (no network: a fake gateway behind httpx.MockTransport)."""

from __future__ import annotations

import asyncio
import io
import json
from pathlib import Path

import httpx
import httpx2
import pytest
import yaml
from mcp.client.streamable_http import streamable_http_client

from bench_mcp.loadgen import TextMaker, run_load, summarize
from bench_mcp.profile import (
    REASON_PROFILE_OVER_LIMIT,
    REASON_RUN_IN_PROGRESS,
    REASON_UNKNOWN_RUN,
    Phase,
    Profile,
    check_profile,
    check_target,
    load_limits,
)
from bench_mcp.server import BenchApp, build_server
from mcp import Client
from mcpguard import (
    AuditLog,
    Guard,
    Refusal,
    StaticKillSwitch,
    hash_token,
    load_policy,
    parse_tokens,
)
from mcpserve import http_app

LIMITS = load_limits()
MCP_DIR = Path(__file__).resolve().parents[2]


def prof(**kw: object) -> Profile:
    return Profile.model_validate({"phases": [Phase(seconds=1, rps=20)]} | kw)


@pytest.mark.parametrize(
    ("profile", "ok"),
    [
        (prof(), True),
        (prof(phases=[Phase(seconds=300, rps=100)]), True),
        (prof(phases=[Phase(seconds=200, rps=10), Phase(seconds=101, rps=10)]), False),
        (prof(phases=[Phase(seconds=10, rps=101)]), False),
        (prof(phases=[Phase(seconds=10, rps=0)]), False),
        (prof(phases=[Phase(seconds=0, rps=5)]), False),
        (prof(phases=[]), False),
        (prof(phases=[Phase(seconds=1, rps=1)] * 11), False),
        (prof(texts_per_request=17), False),
        (prof(words_min=10, words_max=5), False),
        (prof(words_max=201), False),
        (prof(repeat_ratio=1.5), False),
        (prof(deadline_ms=0), False),
    ],
    ids=[
        "default",
        "at the limits",
        "301 s in total",
        "101 rps",
        "0 rps",
        "0 s phase",
        "no phases",
        "11 phases",
        "17 texts",
        "words reversed",
        "201 words",
        "repeat ratio > 1",
        "deadline 0",
    ],
)
def test_check_profile(profile: Profile, ok: bool) -> None:
    if ok:
        check_profile(profile, LIMITS)
    else:
        with pytest.raises(Refusal) as exc:
            check_profile(profile, LIMITS)
        assert exc.value.reason == REASON_PROFILE_OVER_LIMIT


@pytest.mark.parametrize(
    ("url", "allow_local", "ok"),
    [
        ("http://gateway.inferedge-staging:8080", False, True),
        ("http://gateway.inferedge-staging.svc.cluster.local:8080", False, True),
        ("http://gateway.inferedge:8080", False, False),
        ("http://gateway.inferedge.svc.cluster.local:8080", False, False),
        ("http://inferedge.local:8088", False, False),
        ("http://gateway.inferedge-staging.evil.com", False, False),
        ("http://localhost:18080", False, False),
        ("http://localhost:18080", True, True),
        ("gateway.inferedge-staging:8080", False, False),
    ],
)
def test_check_target(url: str, allow_local: bool, ok: bool) -> None:
    if ok:
        assert check_target(url, LIMITS, allow_local) == url.rstrip("/")
    else:
        with pytest.raises(ValueError):
            check_target(url, LIMITS, allow_local)


def test_texts_are_synthetic_unique_and_sized() -> None:
    p = prof(texts_per_request=4, words_min=3, words_max=5, seed=7)
    a, b = TextMaker(p), TextMaker(p)
    batch = [t for _ in range(50) for t in a.texts()]
    assert len(set(batch)) == len(batch)  # repeat_ratio 0: no accidental cache hits
    assert all(3 + 1 <= len(t.split()) <= 5 + 1 for t in batch)  # words + the counter
    assert b.texts() == [batch[0], batch[1], batch[2], batch[3]]  # same seed, same texts
    pooled = TextMaker(prof(repeat_ratio=1.0))
    assert {t for _ in range(100) for t in pooled.texts()} <= set(pooled.pool)


class FakeGateway:
    def __init__(self, status: int = 200) -> None:
        self.bodies: list[dict] = []
        self.auth: set[str] = set()
        self.status = status

    def handler(self, req: httpx.Request) -> httpx.Response:
        self.bodies.append(json.loads(req.content))
        self.auth.add(req.headers.get("Authorization", ""))
        assert req.url.path == "/v1/embed"
        return httpx.Response(self.status if len(self.bodies) % 5 else 429, json={})


async def never_stop() -> bool:
    return False


async def test_run_load_open_loop() -> None:
    gw = FakeGateway()
    async with httpx.AsyncClient(transport=httpx.MockTransport(gw.handler)) as client:
        load = await run_load(
            client, "http://gw", "key-test", prof(lane="bulk", deadline_ms=900), 512, never_stop
        )
    assert len(load.samples) == 20 and not load.stopped
    assert gw.auth == {"Bearer key-test"}
    assert all(
        b["lane"] == "bulk" and b["deadline_ms"] == 900 and len(b["texts"]) == 1 for b in gw.bodies
    )
    assert 0.9 < load.elapsed_s < 2.5  # 20 requests spread over the 1 s phase
    s = summarize(load.samples, 0, load.elapsed_s)
    assert (
        s["sent"] == 20
        and s["by_status"] == {"200": 16, "429": 4}
        and s["error_rate"] == 0.2
        and s["p95_ms"] is not None
    )


async def test_kill_switch_stops_a_run() -> None:
    gw = FakeGateway()
    checks = 0

    async def stop_after_first_check() -> bool:
        nonlocal checks
        checks += 1
        return True

    async with httpx.AsyncClient(transport=httpx.MockTransport(gw.handler)) as client:
        load = await run_load(
            client,
            "http://gw",
            "k",
            prof(phases=[Phase(seconds=3, rps=10)]),
            512,
            stop_after_first_check,
        )
    assert load.stopped and checks == 1
    assert 5 <= len(load.samples) <= 12  # about the first second of 30 planned


async def test_one_run_at_a_time_and_results() -> None:
    gw = FakeGateway()
    async with httpx.AsyncClient(transport=httpx.MockTransport(gw.handler)) as client:
        app = BenchApp(LIMITS, "http://gw", "k", client, StaticKillSwitch(True))
        started = await app.start(prof())
        with pytest.raises(Refusal) as exc:
            await app.start(prof())
        assert exc.value.reason == REASON_RUN_IN_PROGRESS
        assert (await app.result(started["run_id"]))["status"] == "running"
        assert app.task is not None
        await app.task
        res = await app.result(started["run_id"])
        assert (
            res["status"] == "done"
            and res["result"]["total"]["sent"] == 20
            and len(res["result"]["phases"]) == 1
        )
        with pytest.raises(Refusal) as exc:
            await app.result("nope")
        assert exc.value.reason == REASON_UNKNOWN_RUN
        await app.start(prof())  # the slot is free again
        await app.task


async def test_over_mcp() -> None:
    """Roles, the kill switch and the 401, through the SDK's own HTTP client."""
    policy = load_policy(MCP_DIR / "permissions.yaml", "bench-mcp")
    tokens = parse_tokens(
        yaml.safe_dump(
            {hash_token("tok-exp-test"): "experiment", hash_token("tok-worker-test"): "worker"}
        )
    )
    gw = FakeGateway()

    async def call(kill: bool, token: str, tool: str, args: dict) -> tuple[bool, str, str]:
        log = io.StringIO()
        guard = Guard(policy, tokens, StaticKillSwitch(kill), AuditLog(log))
        async with httpx.AsyncClient(transport=httpx.MockTransport(gw.handler)) as gw_client:
            bench = BenchApp(LIMITS, "http://gw", "k", gw_client, guard.kill)
            asgi = http_app(build_server(guard, bench), guard)
            inner = asgi.app  # type: ignore[attr-defined]
            async with inner.router.lifespan_context(inner):
                hc = httpx2.AsyncClient(
                    transport=httpx2.ASGITransport(app=asgi),
                    headers={"Authorization": f"Bearer {token}", "X-Incident-Id": "inc-9"},
                )
                async with Client(
                    streamable_http_client("http://127.0.0.1:8092/mcp", http_client=hc)
                ) as client:
                    res = await client.call_tool(tool, args)
                if bench.task is not None:
                    await bench.task
        text = res.content[0].text if res.content else ""  # type: ignore[union-attr]
        return bool(res.is_error), text, log.getvalue()

    run_args = {"profile": {"phases": [{"seconds": 1, "rps": 5}]}}
    err, text, log = await call(True, "tok-exp-test", "run", run_args)
    assert not err and "run_id" in text, text
    assert '"incident_id":"inc-9","role":"experiment","tool":"run"' in log
    assert "tok-exp-test" not in log

    err, text, _ = await call(True, "tok-worker-test", "run", run_args)
    assert err and "refused: tool_not_allowed" in text

    before = len(gw.bodies)
    err, text, _ = await call(False, "tok-exp-test", "run", run_args)
    assert err and "refused: writes_disabled" in text and len(gw.bodies) == before

    err, text, _ = await call(
        True, "tok-exp-test", "run", {"profile": {"phases": [{"seconds": 301, "rps": 1}]}}
    )
    assert err and "refused: profile_over_limit" in text

    with pytest.raises(Exception):  # noqa: B017 - any failure to connect will do; the server answered 401
        await call(True, "not-a-token", "result", {"run_id": "x"})


def test_http_rejects_unknown_tokens_before_mcp() -> None:
    from starlette.testclient import TestClient

    policy = load_policy(MCP_DIR / "permissions.yaml", "bench-mcp")
    log = io.StringIO()
    guard = Guard(policy, parse_tokens("{}"), StaticKillSwitch(True), AuditLog(log))
    bench = BenchApp(LIMITS, "http://gw", "k", httpx.AsyncClient(), guard.kill)
    with TestClient(
        http_app(build_server(guard, bench), guard), base_url="http://127.0.0.1:8092"
    ) as tc:
        r = tc.post("/mcp", json={}, headers={"Authorization": "Bearer nope"})
        assert r.status_code == 401 and "Bearer" in r.headers["WWW-Authenticate"]
        assert tc.get("/healthz").status_code == 200
    assert '"tool":"(http)"' in log.getvalue() and '"reason":"unknown_token"' in log.getvalue()
    asyncio.run(bench.client.aclose())


class FlippingKillSwitch:
    """On for the first read (the guard's check), then unreadable."""

    def __init__(self) -> None:
        self.reads = 0

    async def writes_enabled(self) -> bool:
        self.reads += 1
        if self.reads > 1:
            raise RuntimeError("configmap unreachable")
        return True


async def test_bench_app_stops_when_kill_switch_becomes_unreadable() -> None:
    gw = FakeGateway()
    kill = FlippingKillSwitch()
    async with httpx.AsyncClient(transport=httpx.MockTransport(gw.handler)) as client:
        app = BenchApp(LIMITS, "http://gw", "k", client, kill)
        await kill.writes_enabled()  # what the guard reads before the run starts
        started = await app.start(prof(phases=[Phase(seconds=3, rps=10)]))
        assert app.task is not None
        await app.task
        res = await app.result(started["run_id"])
    assert res["status"] == "stopped" and res["result"]["total"]["sent"] < 15
