"""The role-to-tool table (mcp/permissions.yaml) and role tokens by hash."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

import yaml

_HEX64 = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True)
class Policy:
    server: str
    roles: dict[str, frozenset[str]]
    writes: frozenset[str]

    def allowed(self, role: str, tool: str) -> bool:
        return tool in self.roles.get(role, frozenset())

    def is_write(self, tool: str) -> bool:
        return tool in self.writes


def parse_policy(text: str, server: str) -> Policy:
    """Parse one server's entry. A write tool no role may call is a config error."""
    data = yaml.safe_load(text) or {}
    servers = data.get("servers") or {}
    if server not in servers:
        raise ValueError(f"permissions: no entry for server {server!r}")
    entry = servers[server] or {}
    roles = {role: frozenset(tools or []) for role, tools in (entry.get("roles") or {}).items()}
    known = frozenset().union(*roles.values()) if roles else frozenset()
    writes = frozenset(entry.get("writes") or [])
    for tool in writes:
        if tool not in known:
            raise ValueError(
                f"permissions: write tool {tool!r} on {server} is not granted to any role"
            )
    return Policy(server=server, roles=roles, writes=writes)


def load_policy(path: str | Path, server: str) -> Policy:
    return parse_policy(Path(path).read_text(encoding="utf-8"), server)


def hash_token(token: str) -> str:
    """Hex SHA-256 of a token, the form stored in Kubernetes Secrets."""
    return hashlib.sha256(token.encode()).hexdigest()


@dataclass(frozen=True)
class Tokens:
    """SHA-256 of each role token mapped to its role; tokens are never held."""

    by_hash: dict[str, str]

    def role(self, token: str) -> str | None:
        # The lookup is on the hash, so timing doesn't reveal how much of a
        # real token was guessed.
        if not token:
            return None
        return self.by_hash.get(hash_token(token))


def parse_tokens(text: str) -> Tokens:
    raw = yaml.safe_load(text) or {}
    by_hash: dict[str, str] = {}
    for h, role in raw.items():
        h = str(h).lower()
        if not _HEX64.match(h):
            raise ValueError(f"tokens: {h!r} is not a hex SHA-256")
        if not role:
            raise ValueError(f"tokens: empty role for hash {h}")
        by_hash[h] = str(role)
    return Tokens(by_hash=by_hash)


def load_tokens(path: str | Path) -> Tokens:
    return parse_tokens(Path(path).read_text(encoding="utf-8"))
