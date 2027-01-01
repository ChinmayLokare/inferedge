"""The menus (design.md 8.3, 8.6) and their agreement with the M3 servers."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from autopilot.menus import FixRejected, load_menus
from autopilot.schemas import HYPOTHESES, FixProposal

REPO = Path(__file__).resolve().parents[2]
MENUS = load_menus()
TEMPLATES = {
    t["name"]
    for t in yaml.safe_load(
        (REPO / "mcp/go/prometheus-mcp/templates.yaml").read_text(encoding="utf-8")
    )["templates"]
}
PERMS = yaml.safe_load((REPO / "mcp/permissions.yaml").read_text(encoding="utf-8"))["servers"]
LIMITS = yaml.safe_load((REPO / "mcp/go/k8s-mcp/limits.yaml").read_text(encoding="utf-8"))


def test_every_hypothesis_uses_real_read_only_tools() -> None:
    for h in MENUS.hypotheses.values():
        assert set(h.prometheus_templates) <= TEMPLATES, (
            f"{h.id}: unknown templates {set(h.prometheus_templates) - TEMPLATES}"
        )
        worker_k8s = set(PERMS["k8s-mcp"]["roles"]["worker"])
        assert set(h.k8s_tools) <= worker_k8s, f"{h.id}: k8s tools the worker role can't call"
        assert not set(h.k8s_tools) & set(PERMS["k8s-mcp"]["writes"]), (
            f"{h.id}: a hypothesis worker must not write"
        )


def test_every_fix_fits_the_servers_limits_and_roles() -> None:
    keys = LIMITS["config"]["keys"]
    for fix_id, fix in MENUS.fixes.items():
        assert set(fix["causes"]) <= set(HYPOTHESES), fix_id
        call = fix["call"]
        if call is None:
            continue
        assert call["tool"] in PERMS[call["server"]]["roles"]["experiment"], (
            f"{fix_id}: experiment role can't call {call['tool']}"
        )
        for name, spec in fix["params"].items():
            if "int" not in spec:
                continue
            lo, hi = spec["int"]
            if call["tool"] == "scale":
                assert LIMITS["scale"]["min"] <= lo <= hi <= LIMITS["scale"]["max"], fix_id
            elif call["tool"] == "set_memory_limit":
                assert LIMITS["memory"]["min_mib"] <= lo <= hi <= LIMITS["memory"]["max_mib"], (
                    fix_id
                )
            elif call["tool"] == "patch_config":
                k = keys[call["args"]["key"]]
                assert k["min"] <= lo <= hi <= k["max"], f"{fix_id}.{name}"
    assert set(MENUS.fixes["revert_config"]["params"]["key"]["enum"]) <= set(keys)
    fixable = {c for f in MENUS.fixes.values() for c in f["causes"]}
    assert MENUS.escalate_causes == set(HYPOTHESES) - fixable


@pytest.mark.parametrize(
    ("fix_id", "params", "cause", "want"),
    [
        ("revert_config", {"key": "MAX_WAIT_MS", "value": "0"}, "config_regression", ""),
        (
            "revert_config",
            {"key": "MAX_WAIT_MS", "value": "501"},
            "config_regression",
            "param_out_of_range",
        ),
        (
            "revert_config",
            {"key": "REDIS_URL", "value": "redis://x"},
            "config_regression",
            "param_out_of_range",
        ),
        ("revert_config", {"key": "BATCHING_ENABLED", "value": "true"}, "config_regression", ""),
        ("revert_config", {"key": "MAX_WAIT_MS", "value": "0"}, "capacity", "fix_wrong_cause"),
        ("scale_workers", {"replicas": "3"}, "capacity", ""),
        ("scale_workers", {"replicas": "5"}, "capacity", "param_out_of_range"),
        ("scale_workers", {"replicas": "2.0"}, "capacity", "param_out_of_range"),
        ("scale_workers", {"replicas": "2", "namespace": "inferedge"}, "capacity", "bad_params"),
        ("set_admission_limit", {"value": "40"}, "capacity", ""),
        ("set_admission_limit", {"value": "9"}, "capacity", "param_out_of_range"),
        ("raise_memory_limit", {"memory_mib": "1024"}, "worker_health", ""),
        ("raise_memory_limit", {"memory_mib": "4096"}, "worker_health", "param_out_of_range"),
        ("rollback_model", {}, "rollout", "fix_has_no_tool"),
        ("scale_workers", {"replicas": "2"}, "cache", "cause_escalates"),
    ],
)
def test_validate_fix(fix_id: str, params: dict[str, str], cause: str, want: str) -> None:
    p = FixProposal(fix_id=fix_id, params=params)  # type: ignore[arg-type]
    if not want:
        MENUS.validate_fix(p, cause)
        return
    with pytest.raises(FixRejected) as exc:
        MENUS.validate_fix(p, cause)
    assert exc.value.reason == want


def test_mcp_calls() -> None:
    c = MENUS.mcp_call(
        FixProposal(fix_id="revert_config", params={"key": "MAX_WAIT_MS", "value": "0"})
    )
    assert (c.server, c.tool, c.args) == (
        "k8s-mcp",
        "patch_config",
        {"key": "MAX_WAIT_MS", "value": "0"},
    )
    c = MENUS.mcp_call(FixProposal(fix_id="set_admission_limit", params={"value": "40"}))
    assert c.args == {"key": "ADMISSION_LIMIT", "value": "40"}  # patch_config takes strings
    assert MENUS.mcp_call(FixProposal(fix_id="scale_workers", params={"replicas": "3"})).args == {
        "replicas": 3
    }
    assert MENUS.mcp_call(
        FixProposal(fix_id="raise_memory_limit", params={"memory_mib": "1024"})
    ).args == {"memory_mib": 1024}
    for call in (
        MENUS.mcp_call(FixProposal(fix_id=f, params=p))  # type: ignore[arg-type]
        for f, p in [
            ("scale_workers", {"replicas": "2"}),
            ("revert_config", {"key": "MAX_WAIT_MS", "value": "0"}),
        ]
    ):
        assert (
            "namespace" not in call.args
        )  # staging is the server's default; no fix names a namespace


def test_limits_path_from_the_environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """In the image, k8s-mcp's limits come from AUTOPILOT_K8S_LIMITS (M4 Problem 7)."""
    copy = tmp_path / "k8s-limits.yaml"
    copy.write_text(
        (REPO / "mcp/go/k8s-mcp/limits.yaml").read_text(encoding="utf-8"), encoding="utf-8"
    )
    monkeypatch.setenv("AUTOPILOT_K8S_LIMITS", str(copy))
    assert load_menus().config_ranges == MENUS.config_ranges
    monkeypatch.setenv("AUTOPILOT_K8S_LIMITS", str(tmp_path / "missing.yaml"))
    with pytest.raises(FileNotFoundError):
        load_menus()
