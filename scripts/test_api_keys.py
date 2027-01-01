"""Tests for scripts/api_keys.py (no files outside tmp_path are touched)."""

from __future__ import annotations

import hashlib
import importlib.util
from pathlib import Path

import pytest
import yaml

_spec = importlib.util.spec_from_file_location("api_keys", Path(__file__).with_name("api_keys.py"))
assert _spec and _spec.loader
api_keys = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(api_keys)


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    tenants = tmp_path / "tenants.yaml"
    tenants.write_text(
        "tenants: {alpha: {rate_per_second: 1, burst: 64}, beta-x: {rate_per_second: 1, burst: 64}}"
    )
    monkeypatch.setattr(api_keys, "REPO", tmp_path)
    monkeypatch.setattr(api_keys, "TENANTS_FILE", tenants)
    monkeypatch.setattr(api_keys, "SECRETS_DIR", tmp_path / "secrets")
    monkeypatch.setattr(api_keys, "KEYS_ENV", tmp_path / "secrets" / "api_keys.env")
    monkeypatch.setattr(api_keys, "KEYS_YAML", tmp_path / "secrets" / "api_keys.yaml")
    return tmp_path


def test_generate_keep_and_rotate(repo: Path) -> None:
    assert api_keys.main([]) == 0
    first = api_keys.read_env(repo / "secrets" / "api_keys.env")
    assert set(first) == {"INFEREDGE_API_KEY_ALPHA", "INFEREDGE_API_KEY_BETA_X"}
    assert all(k.startswith("ie_") and len(k) > 40 for k in first.values())

    assert api_keys.main([]) == 0  # re-run keeps keys
    assert api_keys.read_env(repo / "secrets" / "api_keys.env") == first

    assert api_keys.main(["--rotate", "alpha"]) == 0
    rotated = api_keys.read_env(repo / "secrets" / "api_keys.env")
    assert rotated["INFEREDGE_API_KEY_ALPHA"] != first["INFEREDGE_API_KEY_ALPHA"]
    assert rotated["INFEREDGE_API_KEY_BETA_X"] == first["INFEREDGE_API_KEY_BETA_X"]

    # The gateway's file holds only hashes, one per tenant, matching the keys.
    hashes = yaml.safe_load((repo / "secrets" / "api_keys.yaml").read_text(encoding="utf-8"))
    want = {
        hashlib.sha256(k.encode()).hexdigest(): t
        for t, k in (
            ("alpha", rotated["INFEREDGE_API_KEY_ALPHA"]),
            ("beta-x", rotated["INFEREDGE_API_KEY_BETA_X"]),
        )
    }
    assert hashes == want
    assert not any(
        k in (repo / "secrets" / "api_keys.yaml").read_text(encoding="utf-8")
        for k in rotated.values()
    )


def test_unknown_tenant_to_rotate_fails(repo: Path) -> None:
    assert api_keys.main(["--rotate", "nobody"]) == 1
