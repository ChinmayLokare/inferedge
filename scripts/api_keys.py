"""Make API keys for the gateway's tenants (design.md 7.11, M3 step 2).

Writes two git-ignored files in secrets/:
  api_keys.yaml  SHA-256 of each key -> tenant; the gateway's API_KEYS_FILE
                 (Compose mounts it; `make deploy` turns it into a Secret)
  api_keys.env   the keys themselves, INFEREDGE_API_KEY_<TENANT>=..., for the
                 benchmark, k6 and your own curl calls

Existing keys are kept, so re-running only adds keys for new tenants.
`--rotate TENANT` replaces one tenant's key.

Exit codes: 0 ok, 1 error.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import secrets
import sys
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[1]
TENANTS_FILE = REPO / "charts" / "inferedge" / "files" / "tenants.yaml"
SECRETS_DIR = REPO / "secrets"
KEYS_ENV = SECRETS_DIR / "api_keys.env"
KEYS_YAML = SECRETS_DIR / "api_keys.yaml"
KEY_PREFIX = "ie_"


def env_name(tenant: str) -> str:
    return "INFEREDGE_API_KEY_" + re.sub(r"[^A-Z0-9]", "_", tenant.upper())


def new_key() -> str:
    return KEY_PREFIX + secrets.token_urlsafe(32)


def key_hash(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def read_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.startswith("#"):
                name, value = line.split("=", 1)
                values[name.strip()] = value.strip()
    return values


def build(tenants: list[str], existing: dict[str, str], rotate: set[str]) -> dict[str, str]:
    """Return tenant -> key: existing keys kept unless rotated, new ones made."""
    keys = {}
    for tenant in tenants:
        current = existing.get(env_name(tenant), "")
        keys[tenant] = new_key() if (tenant in rotate or not current) else current
    return keys


def write_private(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8", newline="\n")
    os.chmod(path, 0o600)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Make API keys for the gateway's tenants.")
    parser.add_argument(
        "--rotate", action="append", default=[], metavar="TENANT", help="replace this tenant's key"
    )
    args = parser.parse_args(argv)
    try:
        tenants = sorted(
            (yaml.safe_load(TENANTS_FILE.read_text(encoding="utf-8")) or {})["tenants"]
        )
    except (OSError, KeyError, TypeError, yaml.YAMLError) as exc:
        print(f"cannot read tenants from {TENANTS_FILE}: {exc}", file=sys.stderr)
        return 1
    unknown = set(args.rotate) - set(tenants)
    if unknown:
        print(f"unknown tenant(s) to rotate: {', '.join(sorted(unknown))}", file=sys.stderr)
        return 1
    SECRETS_DIR.mkdir(exist_ok=True)
    existing = read_env(KEYS_ENV)
    keys = build(tenants, existing, set(args.rotate))
    header = "# Made by scripts/api_keys.py. Git-ignored: never commit this file.\n"
    write_private(KEYS_ENV, header + "".join(f"{env_name(t)}={k}\n" for t, k in keys.items()))
    write_private(
        KEYS_YAML,
        header + yaml.safe_dump({key_hash(k): t for t, k in keys.items()}, sort_keys=True),
    )
    made = [t for t in tenants if keys[t] != existing.get(env_name(t))]
    where = KEYS_ENV.relative_to(REPO)
    print(f"api keys: {len(keys)} tenants in {where}; new or rotated: {', '.join(made) or 'none'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
