"""Every `make <target>` the docs tell people to run must exist (M4 Problem 6:
a Makefile edit silently deleted six documented targets)."""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def makefile_targets() -> set[str]:
    text = (REPO / "Makefile").read_text(encoding="utf-8")
    return set(re.findall(r"(?m)^([a-z][a-z0-9-]*):", text))


def documented_targets() -> set[str]:
    """`make <target>` at the start of a line inside CLAUDE.md's code blocks."""
    text = (REPO / "CLAUDE.md").read_text(encoding="utf-8")
    blocks = re.findall(r"```[a-z]*\n(.*?)```", text, re.S)
    return {m for b in blocks for m in re.findall(r"(?m)^make ([a-z][a-z0-9-]*)", b)}


def test_documented_make_targets_exist() -> None:
    missing = documented_targets() - makefile_targets()
    assert not missing, f"CLAUDE.md mentions make targets the Makefile lacks: {sorted(missing)}"


def test_the_milestone_targets_are_there() -> None:
    must = {
        "deploy",
        "staging",
        "mcp-tokens",
        "mcp-images",
        "mcp-deploy",
        "mcp-kill",
        "mcp-unkill",
        "test-permissions",
        "autopilot-deploy",
        "check",
    }
    assert must <= makefile_targets(), sorted(must - makefile_targets())
