"""Run inferedge-mcp.

  python -m inferedge_mcp           Streamable HTTP on LISTEN_PORT (default 8093)
  python -m inferedge_mcp --stdio   stdio, for Claude Code on this machine; the
                                    caller's token comes from MCP_STDIO_TOKEN

Environment: INFEREDGE_GATEWAY_URL (default http://gateway.inferedge:8080),
INFEREDGE_API_KEY (the inferedge-mcp tenant's key), and the guard's
PERMISSIONS_FILE, TOKENS_FILE, AUDIT_LOG, KILL_SWITCH.
"""

from __future__ import annotations

import os
import sys

import httpx
import uvicorn

from inferedge_mcp.client import Gateway
from inferedge_mcp.server import build_server
from mcpserve import guard_from_env, http_app


def main() -> None:
    guard = guard_from_env("inferedge-mcp")
    api_key = os.environ.get("INFEREDGE_API_KEY", "")
    if not api_key:
        raise RuntimeError(
            "INFEREDGE_API_KEY is not set (the inferedge-mcp tenant's key, from make api-keys)"
        )
    gw = Gateway(
        httpx.AsyncClient(timeout=60.0),
        os.environ.get("INFEREDGE_GATEWAY_URL", "http://gateway.inferedge:8080"),
        api_key,
    )
    server = build_server(guard, gw)
    if "--stdio" in sys.argv[1:]:
        server.run("stdio")
        return
    uvicorn.run(
        http_app(server, guard),
        host="0.0.0.0",
        port=int(os.environ.get("LISTEN_PORT", "8093")),
        log_level="info",
    )


if __name__ == "__main__":
    main()
