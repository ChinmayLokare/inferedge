"""Make a token per MCP role (design.md 8.8, M3 step 7).

Roles come from mcp/permissions.yaml. Writes two git-ignored files in secrets/:
  mcp_tokens.yaml  SHA-256 of each token -> role; the servers' TOKENS_FILE
                   (`make mcp-deploy` turns it into the mcp-tokens Secret)
  mcp_tokens.env   the tokens, MCP_TOKEN_<ROLE>=..., for Autopilot (M4) and tests

Existing tokens are kept; `--rotate ROLE` replaces one. Exit codes: 0 ok, 1 error.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import secrets
import sys
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[1]
PERMISSIONS = REPO / "mcp" / "permissions.yaml"
SECRETS_DIR = REPO / "secrets"
TOKENS_ENV = SECRETS_DIR / "mcp_tokens.env"
TOKENS_YAML = SECRETS_DIR / "mcp_tokens.yaml"


def roles_from(permissions: Path) -> list[str]:
    servers = (yaml.safe_load(permissions.read_text(encoding="utf-8")) or {})["servers"]
    return sorted({role for s in servers.values() for role in (s.get("roles") or {})})


def env_name(role: str) -> str:
    return "MCP_TOKEN_" + role.upper().replace("-", "_")


def read_env(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip()
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Make a token per MCP role.")
    parser.add_argument("--rotate", action="append", default=[], metavar="ROLE")
    args = parser.parse_args(argv)
    try:
        roles = roles_from(PERMISSIONS)
    except (OSError, KeyError, TypeError, yaml.YAMLError) as exc:
        print(f"cannot read roles from {PERMISSIONS}: {exc}", file=sys.stderr)
        return 1
    unknown = set(args.rotate) - set(roles)
    if unknown:
        print(f"unknown role(s): {', '.join(sorted(unknown))}", file=sys.stderr)
        return 1
    SECRETS_DIR.mkdir(exist_ok=True)
    existing = read_env(TOKENS_ENV)
    tokens: dict[str, str] = {}
    for r in roles:
        current = existing.get(env_name(r), "")
        tokens[r] = (
            current if current and r not in args.rotate else "mcp_" + secrets.token_urlsafe(32)
        )
    header = "# Made by scripts/mcp_tokens.py. Git-ignored: never commit this file.\n"
    for path, text in (
        (TOKENS_ENV, header + "".join(f"{env_name(r)}={t}\n" for r, t in tokens.items())),
        (
            TOKENS_YAML,
            header
            + yaml.safe_dump(
                {hashlib.sha256(t.encode()).hexdigest(): r for r, t in tokens.items()},
                sort_keys=True,
            ),
        ),
    ):
        path.write_text(text, encoding="utf-8", newline="\n")
        os.chmod(path, 0o600)
    made = [r for r in roles if tokens[r] != existing.get(env_name(r))]
    print(f"mcp tokens: roles {', '.join(roles)}; new or rotated: {', '.join(made) or 'none'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
