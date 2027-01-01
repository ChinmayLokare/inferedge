"""Run bench-mcp: python -m bench_mcp

Environment: STAGING_GATEWAY_URL (must be staging's gateway), BENCH_API_KEY
(the staging bench tenant's key), LISTEN_PORT (default 8092),
BENCH_ALLOW_LOCAL_TARGET=true to allow localhost in development, and the
guard's PERMISSIONS_FILE, TOKENS_FILE, AUDIT_LOG, KILL_SWITCH.
"""

from __future__ import annotations

import os

import httpx
import uvicorn

from bench_mcp.profile import check_target, load_limits
from bench_mcp.server import BenchApp, build_server
from mcpserve import guard_from_env, http_app


def main() -> None:
    guard = guard_from_env("bench-mcp")
    limits = load_limits()
    target = check_target(
        os.environ.get("STAGING_GATEWAY_URL", ""),
        limits,
        os.environ.get("BENCH_ALLOW_LOCAL_TARGET") == "true",
    )
    api_key = os.environ.get("BENCH_API_KEY", "")
    if not api_key:
        raise RuntimeError("BENCH_API_KEY is not set")
    client = httpx.AsyncClient(
        timeout=30.0, limits=httpx.Limits(max_connections=limits.max_concurrency)
    )
    app = BenchApp(limits, target, api_key, client, guard.kill)
    uvicorn.run(
        http_app(build_server(guard, app), guard),
        host="0.0.0.0",
        port=int(os.environ.get("LISTEN_PORT", "8092")),
        log_level="info",
    )


if __name__ == "__main__":
    main()
