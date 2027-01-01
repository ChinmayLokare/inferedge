"""Tests for scripts/mcp_tokens.py (files only under tmp_path)."""

from __future__ import annotations

import hashlib
import importlib.util
from pathlib import Path

import pytest
import yaml

_spec = importlib.util.spec_from_file_location(
    "mcp_tokens", Path(__file__).with_name("mcp_tokens.py")
)
assert _spec and _spec.loader
mcp_tokens = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mcp_tokens)


def test_roles_come_from_the_real_permission_table() -> None:
    assert mcp_tokens.roles_from(mcp_tokens.PERMISSIONS) == ["client", "experiment", "worker"]


def test_generate_keep_rotate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mcp_tokens, "SECRETS_DIR", tmp_path)
    monkeypatch.setattr(mcp_tokens, "TOKENS_ENV", tmp_path / "t.env")
    monkeypatch.setattr(mcp_tokens, "TOKENS_YAML", tmp_path / "t.yaml")
    assert mcp_tokens.main([]) == 0
    first = mcp_tokens.read_env(tmp_path / "t.env")
    assert mcp_tokens.main([]) == 0 and mcp_tokens.read_env(tmp_path / "t.env") == first
    assert mcp_tokens.main(["--rotate", "worker"]) == 0
    now = mcp_tokens.read_env(tmp_path / "t.env")
    assert (
        now["MCP_TOKEN_WORKER"] != first["MCP_TOKEN_WORKER"]
        and now["MCP_TOKEN_CLIENT"] == first["MCP_TOKEN_CLIENT"]
    )
    hashes = yaml.safe_load((tmp_path / "t.yaml").read_text(encoding="utf-8"))
    assert hashes == {
        hashlib.sha256(t.encode()).hexdigest(): k.removeprefix("MCP_TOKEN_").lower()
        for k, t in now.items()
    }
    assert mcp_tokens.main(["--rotate", "admin"]) == 1
