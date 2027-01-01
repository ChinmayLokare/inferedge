"""Evidence built by code from real tool results (design.md 8.4, 8.5).

A worker's model decides which tools to call and what they mean; it never
writes the numbers. Each `Evidence` holds exactly what the tool returned
(the template, parameters and absolute time range used), so the judge can
re-run it and compare.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from autopilot.schemas import Evidence


def _series_key(labels: dict[str, str], i: int) -> str:
    if not labels:
        return f"s{i}"
    return ",".join(f"{k}={v}" for k, v in sorted(labels.items()))[:80]


def evidence_from_query(args: dict[str, Any], result: dict[str, Any]) -> Evidence:
    """prometheus-mcp `query`: one Evidence with each series' stats.

    values holds "<series>.<stat>" for mean, max, min, last and the number of
    change points; the summary spells out the change points."""
    values: dict[str, float] = {}
    lines: list[str] = []
    for i, s in enumerate(result.get("series", [])):
        key = _series_key(s.get("labels") or {}, i)
        for stat in ("mean", "max", "min", "last"):
            if s.get(stat) is not None:
                values[f"{key}.{stat}"] = float(s[stat])
        cps = s.get("change_points") or []
        values[f"{key}.change_points"] = float(len(cps))
        desc = (
            ", ".join(f"{cp['time']}: {cp['before_mean']} -> {cp['after_mean']}" for cp in cps[:3])
            or "no change point"
        )
        lines.append(
            f"{key or 'series'}: mean {s.get('mean')}, max {s.get('max')}, "
            f"last {s.get('last')} {result.get('unit', '')}; {desc}"
        )
    summary = f"{result.get('template', args.get('template'))}: " + (
        "; ".join(lines) if lines else "no data"
    )
    return Evidence(
        tool="prometheus-mcp.query",
        template=str(args.get("template", "")),
        params={k: str(v) for k, v in (args.get("params") or {}).items()},
        start=datetime.fromisoformat(str(result["start"]).replace("Z", "+00:00")),
        end=datetime.fromisoformat(str(result["end"]).replace("Z", "+00:00")),
        summary=summary[:1000],
        values=values,
    )


def query_args_for(evidence: Evidence) -> dict[str, Any]:
    """The query that re-creates this evidence (same template, params and
    absolute range), for the judge's re-run."""
    minutes = max(1, round((evidence.end - evidence.start).total_seconds() / 60))
    return {
        "template": evidence.template,
        "params": dict(evidence.params),
        "minutes": minutes,
        "end": evidence.end.isoformat().replace("+00:00", "Z"),
    }


def evidence_from_k8s(
    tool: str, args: dict[str, Any], result: dict[str, Any], window: tuple[datetime, datetime]
) -> Evidence:
    """k8s-mcp `get` or `history`: restarts, last container states and
    revisions, counted by code."""
    values: dict[str, float] = {}
    lines: list[str] = []
    for p in result.get("pods") or []:
        restarts = sum(c.get("restarts", 0) for c in p.get("containers", []))
        values[f"{p['name']}.restarts"] = float(restarts)
        last = "; ".join(c["last_state"] for c in p.get("containers", []) if c.get("last_state"))
        lines.append(
            f"pod {p['name']}: {p.get('phase')}, {restarts} restarts"
            + (f", last {last}" if last else "")
        )
    for w in result.get("workloads") or []:
        values[f"{w['name']}.ready"] = float(w.get("ready", 0))
        lines.append(f"{w['name']}: ready {w.get('ready')}/{w.get('replicas')}")
    revs = result.get("revisions") or []
    if revs:
        values["revisions"] = float(len(revs))
        for r in revs[:5]:
            tmpl = r.get("template_annotations") or {}
            lines.append(
                f"revision {r.get('name')} created {r.get('created')}: "
                f"checksum/config={tmpl.get('checksum/config', '?')[:12]}"
            )
    for c in result.get("configmaps") or []:
        lines.append(
            f"configmap {c['name']}: "
            + ", ".join(
                f"{k}={v}" for k, v in sorted(c.get("data", {}).items()) if k in _CONFIG_KEYS
            )
        )
    return Evidence(
        tool=f"k8s-mcp.{tool}",
        params={k: str(v) for k, v in args.items()},
        start=window[0],
        end=window[1],
        summary=("; ".join(lines) or "nothing found")[:1000],
        values=values,
    )


# Config keys worth showing (the fix menu's keys and the admission override).
_CONFIG_KEYS = {"MAX_WAIT_MS", "MAX_BATCH_SIZE", "BATCHING_ENABLED", "ADMISSION_LIMIT"}
