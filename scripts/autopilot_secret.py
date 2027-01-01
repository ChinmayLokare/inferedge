"""Print the autopilot-secrets Secret manifest (for `kubectl apply -f -`).

Reads the git-ignored secrets/ folder, so no secret appears on a command line:
  mcp_tokens.env     the worker and experiment role tokens (scripts/mcp_tokens.py)
  autopilot.env      POSTGRES_PASSWORD (made here on first use)
  anthropic_api_key  optional: one line, the Anthropic API key
  github_token       optional: one line, a fine-grained token for this repository

Exit codes: 0 ok, 1 error.
"""

from __future__ import annotations

import base64
import os
import secrets
import sys
from pathlib import Path

import yaml

SECRETS = Path(__file__).resolve().parents[1] / "secrets"


def read_env(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip()
    return out


def postgres_password() -> str:
    env_file = SECRETS / "autopilot.env"
    values = read_env(env_file)
    if not values.get("POSTGRES_PASSWORD"):
        values["POSTGRES_PASSWORD"] = secrets.token_urlsafe(24)
        env_file.write_text(
            "# Made by scripts/autopilot_secret.py. Git-ignored.\n"
            + "".join(f"{k}={v}\n" for k, v in values.items()),
            encoding="utf-8",
            newline="\n",
        )
        os.chmod(env_file, 0o600)
    return values["POSTGRES_PASSWORD"]


def manifest(namespace: str = "autopilot") -> dict:
    tokens = read_env(SECRETS / "mcp_tokens.env")
    if "MCP_TOKEN_WORKER" not in tokens or "MCP_TOKEN_EXPERIMENT" not in tokens:
        raise SystemExit(
            "secrets/mcp_tokens.env lacks the worker or experiment token: run make mcp-tokens"
        )
    data = {
        "mcp-token-worker": tokens["MCP_TOKEN_WORKER"],
        "mcp-token-experiment": tokens["MCP_TOKEN_EXPERIMENT"],
        "postgres-password": postgres_password(),
    }
    for key, name in (("anthropic-api-key", "anthropic_api_key"), ("github-token", "github_token")):
        f = SECRETS / name
        if f.exists() and f.read_text(encoding="utf-8").strip():
            data[key] = f.read_text(encoding="utf-8").strip()
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": "autopilot-secrets", "namespace": namespace},
        "type": "Opaque",
        "data": {k: base64.b64encode(v.encode()).decode() for k, v in data.items()},
    }


def main() -> int:
    m = manifest()
    print(f"autopilot-secrets keys: {', '.join(sorted(m['data']))}", file=sys.stderr)
    sys.stdout.write(yaml.safe_dump(m))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
