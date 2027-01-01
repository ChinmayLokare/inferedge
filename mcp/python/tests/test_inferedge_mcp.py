"""Tests for inferedge-mcp against a fake gateway (httpx.MockTransport)."""

from __future__ import annotations

import io
import json
from pathlib import Path

import httpx
import httpx2
import pytest
import yaml
from mcp.client.streamable_http import streamable_http_client

from inferedge_mcp.client import REASON_GATEWAY_REFUSED, Gateway, GatewayError
from inferedge_mcp.server import build_server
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
from mcpserve import STDIO_TOKEN_ENV, bearer_token, http_app

MCP_DIR = Path(__file__).resolve().parents[2]
RUNNING_EXAMPLE = "Pump pressure dropped below threshold"


class FakeGateway:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict | None, str]] = []
        self.next_status: int | None = None
        self.stream = [
            b'data: {"text":"Hel"}\n\n',
            b'data: {"text":"lo"}\n\n',
            b'data: {"done":true,"tokens":2,"first_token_ms":12.5,"tokens_per_s":40.1}\n\n',
        ]

    def handler(self, req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content) if req.content else None
        self.calls.append((req.method, req.url.path, body, req.headers.get("Authorization", "")))
        if self.next_status:
            status, self.next_status = self.next_status, None
            return httpx.Response(
                status,
                json={
                    "error": {
                        "code": "rate_limited",
                        "message": "tenant inferedge-mcp is over its limit",
                    }
                },
                headers={"Retry-After": "2"},
            )
        path = req.url.path
        if path == "/v1/embed":
            assert body is not None
            return httpx.Response(
                200,
                json={
                    "model": {"name": "minilm-l6-v2"},
                    "embeddings": [[-0.05241018161177635, 0.123456789]] * len(body["texts"]),
                    "cache_hits": [False],
                },
            )
        if path == "/v1/rerank":
            return httpx.Response(200, json={"scores": [0.9, 0.1]})
        if path == "/v1/generate":
            return httpx.Response(
                200, content=b"".join(self.stream), headers={"Content-Type": "text/event-stream"}
            )
        if path == "/v1/jobs":
            return httpx.Response(202, json={"job_id": "abc123def456", "status": "queued"})
        if path.startswith("/v1/jobs/"):
            return httpx.Response(
                200, json={"job_id": path.rsplit("/", 1)[1], "status": "completed", "attempts": 1}
            )
        return httpx.Response(404)


def gateway(fake: FakeGateway) -> Gateway:
    return Gateway(
        httpx.AsyncClient(transport=httpx.MockTransport(fake.handler)),
        "http://gw:8080",
        "key-mcp-test",
    )


async def test_embed_rerank_generate_jobs() -> None:
    fake = FakeGateway()
    gw = gateway(fake)
    e = await gw.embed([RUNNING_EXAMPLE], "interactive", 500)
    assert e["embeddings"] == [[-0.05241, 0.123457]]
    assert fake.calls[-1] == (
        "POST",
        "/v1/embed",
        {"texts": [RUNNING_EXAMPLE], "lane": "interactive", "deadline_ms": 500},
        "Bearer key-mcp-test",
    )
    assert (await gw.rerank("q", ["a", "b"], None))["scores"] == [0.9, 0.1]
    g = await gw.generate("hi", 16)
    assert g == {"text": "Hello", "tokens": 2, "first_token_ms": 12.5, "tokens_per_s": 40.1}
    assert (await gw.submit_job(["x"]))["job_id"] == "abc123def456"
    assert (await gw.job_status("abc123def456"))["status"] == "completed"


async def test_gateway_limits_become_refusals() -> None:
    fake = FakeGateway()
    fake.next_status = 429
    with pytest.raises(Refusal) as exc:
        await gateway(fake).embed(["x"], "interactive", None)
    assert (
        exc.value.reason == REASON_GATEWAY_REFUSED
        and "429 rate_limited" in exc.value.detail
        and "retry after 2 s" in exc.value.detail
    )


async def test_generate_stream_errors() -> None:
    fake = FakeGateway()
    fake.stream = [
        b'data: {"text":"Hel"}\n\n',
        b'event: error\ndata: {"error":{"code":"deadline_exceeded","message":"passed"}}\n\n',
    ]
    with pytest.raises(GatewayError, match="deadline_exceeded"):
        await gateway(fake).generate("hi", 16)
    fake.stream = [b'data: {"text":"Hel"}\n\n']
    with pytest.raises(GatewayError, match="without a done event"):
        await gateway(fake).generate("hi", 16)


def test_stdio_token_comes_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(STDIO_TOKEN_ENV, "tok-local")
    assert bearer_token(None) == "tok-local"
    assert bearer_token({"authorization": "Bearer tok-http"}) == "tok-http"
    assert bearer_token({"authorization": "Basic x"}) == ""


async def test_over_mcp() -> None:
    policy = load_policy(MCP_DIR / "permissions.yaml", "inferedge-mcp")
    tokens = parse_tokens(
        yaml.safe_dump(
            {hash_token("tok-client-test"): "client", hash_token("tok-worker-test"): "worker"}
        )
    )
    fake = FakeGateway()

    async def call(kill: bool, token: str, tool: str, args: dict) -> tuple[bool, str, str]:
        log = io.StringIO()
        guard = Guard(policy, tokens, StaticKillSwitch(kill), AuditLog(log))
        asgi = http_app(build_server(guard, gateway(fake)), guard)
        inner = asgi.app  # type: ignore[attr-defined]
        async with inner.router.lifespan_context(inner):
            hc = httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=asgi),
                headers={"Authorization": f"Bearer {token}"},
            )
            async with Client(
                streamable_http_client("http://127.0.0.1:8093/mcp", http_client=hc)
            ) as client:
                res = await client.call_tool(tool, args)
        return bool(res.is_error), res.content[0].text if res.content else "", log.getvalue()  # type: ignore[union-attr]

    err, text, log = await call(False, "tok-client-test", "embed", {"texts": [RUNNING_EXAMPLE]})
    assert not err and "-0.05241" in text, text  # reads work with writes switched off
    assert RUNNING_EXAMPLE not in log  # the audit log records counts, not texts

    err, text, _ = await call(False, "tok-client-test", "submit_job", {"texts": ["x"]})
    assert err and "refused: writes_disabled" in text
    assert not any(c[1] == "/v1/jobs" and c[0] == "POST" for c in fake.calls)

    err, text, _ = await call(True, "tok-client-test", "submit_job", {"texts": ["x"]})
    assert not err and "abc123def456" in text

    err, text, _ = await call(True, "tok-worker-test", "embed", {"texts": ["x"]})
    assert err and "refused: tool_not_allowed" in text

    err, text, _ = await call(True, "tok-client-test", "job_status", {"job_id": "../../v1/embed"})
    assert err and "refused: bad_job_id" in text

    fake.next_status = 429
    err, text, log = await call(True, "tok-client-test", "embed", {"texts": ["x"]})
    assert err and "refused: gateway_refused" in text and '"reason":"gateway_refused"' in log
