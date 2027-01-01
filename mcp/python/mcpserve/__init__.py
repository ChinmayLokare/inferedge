"""Connects mcpguard to the official MCP Python SDK (2.x), like mcp/go/mcpserve.

Every tool calls `guarded(...)`, which reads the caller's token and incident ID
from the HTTP headers, runs the call through `Guard.run` and turns a refusal
into a tool error that starts with "refused: <reason>". `http_app` answers 401
before any MCP processing when the token is unknown. The permission logic
itself stays in mcpguard, which has no SDK imports.
"""

from __future__ import annotations

import os
import time
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import Request
from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from mcpguard import (
    DECISION_REFUSED,
    REASON_UNKNOWN_TOKEN,
    ConfigMapKillSwitch,
    Guard,
    KillSwitch,
    Refusal,
    StaticKillSwitch,
    load_policy,
    load_tokens,
    open_audit_log,
)
from mcpguard.guard import Call, _rfc3339

INCIDENT_HEADER = "x-incident-id"
# Over stdio there are no headers: the local caller's token comes from here.
STDIO_TOKEN_ENV = "MCP_STDIO_TOKEN"


def bearer_token(headers: Mapping[str, str] | None) -> str:
    if headers is None:
        return os.environ.get(STDIO_TOKEN_ENV, "")
    value = headers.get("authorization") or headers.get("Authorization") or ""
    return value[len("Bearer ") :] if value.startswith("Bearer ") else ""


def _incident(headers: Mapping[str, str] | None) -> str:
    if headers is None:
        return ""
    return (headers.get(INCIDENT_HEADER) or headers.get("X-Incident-Id") or "")[:64]


async def guarded(
    guard: Guard, ctx: Context | None, tool: str, args: Any, fn: Callable[[str], Awaitable[Any]]
) -> Any:
    """Run fn(role) through the guard for this call."""
    headers = ctx.headers if ctx is not None else None
    call = Call(token=bearer_token(headers), tool=tool, incident_id=_incident(headers), args=args)
    try:
        return await guard.run(call, fn)
    except Refusal as ref:
        raise ToolError(str(ref)) from None
    except ToolError:
        raise
    except Exception as exc:  # the caller sees the message, as with the Go servers
        raise ToolError(f"error: {exc}") from exc


class _RequireKnownToken:
    """ASGI middleware: 401 for /mcp requests without a known token."""

    def __init__(self, app: ASGIApp, guard: Guard) -> None:
        self.app = app
        self.guard = guard

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["path"].startswith("/mcp"):
            headers = {k.decode().lower(): v.decode() for k, v in scope["headers"]}
            if self.guard.tokens.role(bearer_token(headers)) is None:
                self.guard.audit.write(
                    {
                        "time": _rfc3339(time.time()),
                        "server": self.guard.policy.server,
                        "incident_id": _incident(headers),
                        "role": "",
                        "tool": "(http)",
                        "args": '""',
                        "decision": DECISION_REFUSED,
                        "reason": REASON_UNKNOWN_TOKEN,
                        "duration_ms": 0.0,
                    }
                )
                response = PlainTextResponse(
                    "unauthorized\n",
                    status_code=401,
                    headers={"WWW-Authenticate": 'Bearer realm="inferedge-mcp"'},
                )
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


def http_app(server: MCPServer, guard: Guard) -> ASGIApp:
    """Stateless Streamable HTTP at /mcp (JSON responses) behind the token
    check, plus an open /healthz. Allowed Host headers come from
    MCP_ALLOWED_HOSTS (comma-separated, e.g. "bench-mcp:*,bench-mcp.autopilot.svc:*");
    localhost is always allowed."""
    hosts = ["127.0.0.1:*", "localhost:*", "[::1]:*"] + [
        h.strip() for h in os.environ.get("MCP_ALLOWED_HOSTS", "").split(",") if h.strip()
    ]
    app = server.streamable_http_app(
        streamable_http_path="/mcp",
        stateless_http=True,
        json_response=True,
        host="0.0.0.0",
        transport_security=TransportSecuritySettings(allowed_hosts=hosts, allowed_origins=[]),
    )

    async def healthz(_: Request) -> PlainTextResponse:
        return PlainTextResponse("ok\n")

    app.add_route("/healthz", healthz)
    return _RequireKnownToken(app, guard)


def guard_from_env(server: str) -> Guard:
    """PERMISSIONS_FILE, TOKENS_FILE, AUDIT_LOG and KILL_SWITCH, as in Go.
    Anything missing raises: a server that can't check permissions doesn't start."""
    policy = load_policy(_required("PERMISSIONS_FILE"), server)
    tokens = load_tokens(_required("TOKENS_FILE"))
    audit = open_audit_log(_required("AUDIT_LOG"))
    return Guard(policy, tokens, kill_switch_from_env(os.environ.get("KILL_SWITCH", "")), audit)


def kill_switch_from_env(value: str) -> KillSwitch:
    if value == "on":
        return StaticKillSwitch(True)
    if value == "off":
        return StaticKillSwitch(False)
    ref = value or "configmap:autopilot/mcp-kill-switch"
    ns_name = ref.removeprefix("configmap:")
    ns, _, name = ns_name.partition("/")
    if not ref.startswith("configmap:") or not ns or not name:
        raise ValueError(f"KILL_SWITCH {value!r}: want configmap:<namespace>/<name>, on or off")
    return ConfigMapKillSwitch.in_cluster(ns, name)


def _required(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        raise RuntimeError(f"{name} is not set")
    return value
