"""The hypothesis and fix menus (design.md 8.3 and 8.6), loaded from config.

Plain code: which tools a hypothesis may use, whether a fix fits its cause and
ranges, and the single MCP call that applies it in staging.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from autopilot.schemas import HYPOTHESES, FixProposal

CONFIG = Path(__file__).with_name("config")


class FixRejected(ValueError):
    """A proposal outside the fix menu. `reason` is a stable string."""

    def __init__(self, reason: str, detail: str) -> None:
        super().__init__(f"{reason}: {detail}")
        self.reason = reason
        self.detail = detail


@dataclass(frozen=True)
class Hypothesis:
    id: str
    description: str
    prometheus_templates: tuple[str, ...]
    k8s_tools: tuple[str, ...]


@dataclass(frozen=True)
class McpCall:
    server: str
    tool: str
    args: dict[str, Any]


@dataclass(frozen=True)
class Menus:
    hypotheses: dict[str, Hypothesis]
    fixes: dict[str, dict[str, Any]]
    escalate_causes: frozenset[str]
    # k8s-mcp config keys: {"int": [lo, hi]} or {"enum": [...]}
    config_ranges: dict[str, dict[str, Any]]
    fallback_plan: tuple[str, ...] = ()  # runbook order if the planner fails twice

    def validate_fix(self, proposal: FixProposal, cause: str) -> None:
        """Raise FixRejected unless the fix is on the menu for this cause, has
        exactly its params, and every value is in range."""
        fix = self.fixes.get(proposal.fix_id)
        if fix is None:
            raise FixRejected("fix_not_on_menu", proposal.fix_id)
        if cause in self.escalate_causes:
            raise FixRejected("cause_escalates", f"{cause} has no automatic fix")
        if cause not in fix["causes"]:
            raise FixRejected("fix_wrong_cause", f"{proposal.fix_id} doesn't fix {cause}")
        if fix["call"] is None:
            raise FixRejected("fix_has_no_tool", f"{proposal.fix_id} can't be applied yet")
        specs: dict[str, Any] = fix["params"]
        if set(proposal.params) != set(specs):
            raise FixRejected("bad_params", f"{proposal.fix_id} takes exactly {sorted(specs)}")
        for name, spec in specs.items():
            value = proposal.params[name]
            if "from_config_key" in spec:
                spec = self.config_ranges[proposal.params[spec["from_config_key"]]]
            _check(name, value, spec)

    def mcp_call(self, proposal: FixProposal) -> McpCall:
        """The MCP call that applies a validated fix in staging."""
        call = self.fixes[proposal.fix_id]["call"]
        args: dict[str, Any] = {
            k: (v.format(**proposal.params) if isinstance(v, str) else v)
            for k, v in call["args"].items()
        }
        for k in call.get("int_args", []):
            args[k] = int(args[k])
        return McpCall(call["server"], call["tool"], args)


def _check(name: str, value: str, spec: dict[str, Any]) -> None:
    if "enum" in spec:
        if value not in spec["enum"]:
            raise FixRejected("param_out_of_range", f"{name}={value!r} not in {spec['enum']}")
        return
    lo, hi = spec["int"]
    if not (value.lstrip("-").isdigit() and str(int(value)) == value) or not lo <= int(value) <= hi:
        raise FixRejected(
            "param_out_of_range", f"{name}={value!r} not a plain integer in {lo}..{hi}"
        )


def load_menus(config: Path = CONFIG, k8s_limits: Path | None = None) -> Menus:
    """Load both menus. k8s-mcp's limits.yaml gives the config keys' ranges
    (revert_config may only set values k8s-mcp would accept)."""
    hyp_file = yaml.safe_load((config / "hypotheses.yaml").read_text(encoding="utf-8"))
    h = hyp_file["hypotheses"]
    fallback = tuple(hyp_file.get("fallback_plan", []))
    if not 2 <= len(fallback) <= 5 or not set(fallback) <= set(HYPOTHESES):
        raise ValueError("fallback_plan must list 2 to 5 hypotheses from the menu")
    if set(h) != set(HYPOTHESES):
        raise ValueError(f"hypotheses.yaml must define exactly {sorted(HYPOTHESES)}")
    hypotheses = {
        k: Hypothesis(k, v["description"], tuple(v["prometheus_templates"]), tuple(v["k8s_tools"]))
        for k, v in h.items()
    }
    f = yaml.safe_load((config / "fixes.yaml").read_text(encoding="utf-8"))
    # In the image the file is copied in (AUTOPILOT_K8S_LIMITS); in the repo
    # it's k8s-mcp's own, so the two can't drift.
    repo_copy = Path(__file__).resolve().parents[2] / "mcp" / "go" / "k8s-mcp" / "limits.yaml"
    env_path = os.environ.get("AUTOPILOT_K8S_LIMITS", "")
    limits_path = k8s_limits or (Path(env_path) if env_path else repo_copy)
    keys = yaml.safe_load(limits_path.read_text(encoding="utf-8"))["config"]["keys"]
    ranges = {
        k: ({"int": [v["min"], v["max"]]} if v["type"] == "int" else {"enum": v["values"]})
        for k, v in keys.items()
    }
    return Menus(hypotheses, f["fixes"], frozenset(f["escalate_causes"]), ranges, fallback)
