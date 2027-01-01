"""The change and escalation steps (design.md 8.7, 8.10). Plain code.

A verified fix becomes a pull request that edits production's values file
(the file Argo CD renders). A human reviews and merges it; Argo CD syncs and
the canary rolls it out; Autopilot records the outcome. An escalation is a
GitHub issue. The client has no merge call: approval is the PR review.
"""

from __future__ import annotations

import base64
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import yaml

from autopilot.schemas import FixProposal, IncidentState

CONFIG = Path(__file__).with_name("config")
API = "https://api.github.com"


def load_github_cfg() -> dict[str, Any]:
    return yaml.safe_load((CONFIG / "github.yaml").read_text(encoding="utf-8"))


class ChangeError(RuntimeError):
    """The pull request couldn't be prepared or opened."""


@dataclass
class GitHub:
    """The few GitHub REST calls Autopilot needs. Deliberately no merge."""

    token: str
    owner: str
    repo: str
    client: httpx.AsyncClient

    def _url(self, path: str) -> str:
        return f"{API}/repos/{self.owner}/{self.repo}{path}"

    async def _req(self, method: str, path: str, **kw: Any) -> dict[str, Any]:
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        r = await self.client.request(method, self._url(path), headers=headers, timeout=20, **kw)
        if r.status_code >= 400:
            raise ChangeError(f"GitHub {method} {path}: {r.status_code} {r.text[:200]}")
        return r.json() if r.content else {}

    async def branch_sha(self, branch: str) -> str:
        return (await self._req("GET", f"/git/ref/heads/{branch}"))["object"]["sha"]

    async def create_branch(self, name: str, sha: str) -> None:
        await self._req("POST", "/git/refs", json={"ref": f"refs/heads/{name}", "sha": sha})

    async def get_file(self, path: str, ref: str) -> tuple[str, str]:
        out = await self._req("GET", f"/contents/{path}", params={"ref": ref})
        return base64.b64decode(out["content"]).decode("utf-8"), out["sha"]

    async def put_file(self, path: str, branch: str, text: str, sha: str, message: str) -> None:
        body = {
            "message": message,
            "content": base64.b64encode(text.encode("utf-8")).decode(),
            "sha": sha,
            "branch": branch,
        }
        await self._req("PUT", f"/contents/{path}", json=body)

    async def create_pr(self, head: str, base: str, title: str, body: str) -> dict[str, Any]:
        return await self._req(
            "POST", "/pulls", json={"head": head, "base": base, "title": title, "body": body}
        )

    async def add_labels(self, number: int, labels: list[str]) -> None:
        await self._req("POST", f"/issues/{number}/labels", json={"labels": labels})

    async def pr_state(self, number: int) -> dict[str, Any]:
        pr = await self._req("GET", f"/pulls/{number}")
        return {
            "state": pr["state"],
            "merged": bool(pr.get("merged")),
            "merged_at": pr.get("merged_at"),
            "merge_commit_sha": pr.get("merge_commit_sha"),
        }

    async def create_issue(self, title: str, body: str, labels: list[str]) -> str:
        return (
            await self._req(
                "POST", "/issues", json={"title": title, "body": body, "labels": labels}
            )
        )["html_url"]


# --- editing the values file (text in, text out; comments kept) ---


def _set_child(text: str, parent: str, key: str, value: str) -> str:
    """Set `parent.key: value` in a block-style YAML map, adding the key (or the
    parent) if missing. Only top-level parents with 2-space children."""
    lines = text.splitlines()
    start = next(
        (i for i, ln in enumerate(lines) if re.fullmatch(rf"{re.escape(parent)}:\s*(#.*)?", ln)),
        None,
    )
    if start is None:
        return text.rstrip("\n") + f"\n{parent}:\n  {key}: {value}\n"
    end = start + 1
    while end < len(lines) and (lines[end].startswith("  ") or not lines[end].strip()):
        end += 1
    for i in range(start + 1, end):
        m = re.match(rf"(  {re.escape(key)}:\s*)([^#]*?)(\s*#.*)?$", lines[i])
        if m:
            lines[i] = f"{m.group(1)}{value}{m.group(3) or ''}"
            return "\n".join(lines) + "\n"
    lines.insert(end, f"  {key}: {value}")
    return "\n".join(lines) + "\n"


def apply_fix_to_values(text: str, fix: FixProposal) -> tuple[str, str]:
    """The values file with the fix written in, and a one-line description.
    Raises ChangeError if the result doesn't hold exactly the intended change."""
    before = yaml.safe_load(text) or {}
    p = fix.params
    if fix.fix_id == "revert_config":
        new, path, want = (
            _set_child(text, "config", p["key"], f'"{p["value"]}"'),
            ["config", p["key"]],
            p["value"],
        )
    elif fix.fix_id == "set_admission_limit":
        new, path, want = (
            _set_child(text, "config", "ADMISSION_LIMIT", f'"{p["value"]}"'),
            ["config", "ADMISSION_LIMIT"],
            p["value"],
        )
    elif fix.fix_id == "scale_workers":
        # Production's workers are scaled by KEDA: the fix raises its floor.
        new, path, want = (
            _set_child(text, "keda", "minReplicas", p["replicas"]),
            ["keda", "minReplicas"],
            int(p["replicas"]),
        )
    elif fix.fix_id == "raise_memory_limit":
        if re.search(r"(?m)^resources:", text):
            raise ChangeError("the values file already has a resources block; edit it by hand")
        new = (
            text.rstrip("\n")
            + f"\nresources:\n  worker: {{limits: {{memory: {p['memory_mib']}Mi}}}}\n"
        )
        path, want = ["resources", "worker", "limits", "memory"], f"{p['memory_mib']}Mi"
    else:
        raise ChangeError(f"no values change for {fix.fix_id}")
    after = yaml.safe_load(new) or {}
    got: Any = after
    for k in path:
        got = got.get(k) if isinstance(got, dict) else None
    if got != want:
        raise ChangeError(f"edit didn't take: {'.'.join(path)} is {got!r}, want {want!r}")
    unchanged = _drop(after, path) == _drop(before, path)
    if not unchanged:
        raise ChangeError("the edit changed more than the fix's setting")
    return new, f"set {'.'.join(path)} to {want}"


def _drop(d: Any, path: list[str]) -> Any:
    """A deep copy of d without the value at path (and without parents the edit created)."""
    if not isinstance(d, dict):
        return d
    out = {k: v for k, v in d.items()}
    if len(path) == 1:
        out.pop(path[0], None)
    elif path[0] in out:
        sub = _drop(out[path[0]], path[1:])
        if sub in ({}, None):
            out.pop(path[0])
        else:
            out[path[0]] = sub
    return out


def pr_body(state: IncidentState, change_line: str) -> str:
    """What a reviewer needs (design.md 8.7): summary, findings, reasons, experiment."""
    a, j, e, fix = (
        state.alert,
        state.judgments[-1] if state.judgments else None,
        state.experiment,
        state.fix,
    )
    window = f"{a.window_start.isoformat()} to {a.window_end.isoformat()}"
    cause = f"`{j.cause}` (confidence {j.confidence})" if j else "`?`"
    fix_text = f"`{fix.fix_id}` {fix.params}" if fix else "`?`"
    lines = [
        f"**Autopilot incident `{state.incident_id}`**: alert `{a.name}` "
        f"(SLO `{a.slo}`, burn rate {a.burn_rate}), {window}.",
        "",
        f"**Cause:** {cause}. **Fix:** {fix_text}: {change_line}.",
        "",
        "**Findings** (evidence built from tool results; the judge re-ran every cited "
        "Prometheus query within 2%):",
    ]
    for f in [f for f in state.findings if f.round == len(state.plans)]:
        lines.append(f"- `{f.hypothesis}`: {f.verdict} ({f.confidence})")
        lines += [f"  - {ev.tool} {ev.template}: {ev.summary[:240]}" for ev in f.evidence]
    if j:
        lines += ["", "**Judge's reasons:**", *[f"- {x}" for x in j.reasons[:8]]]
    if e:
        base = f"{e.baseline_p95_ms:.0f} / {e.baseline_repeat_p95_ms:.0f} ms"
        fixed = f"{e.fixed_p95_ms:.0f} / {e.fixed_repeat_p95_ms:.0f} ms"
        lines += [
            "",
            "**Staging experiment** (production's state reproduced, then the fix; each run twice):",
            f"- p95 without the fix: {base}; with it: {fixed}",
            f"- error rate {e.baseline_error_rate:.3f} -> {e.error_rate:.3f}; "
            f"SLO met with the fix: {e.slo_met}",
        ]
    lines += [
        "",
        f"Cost of the investigation: ${state.spent_usd:.4f}, {state.model_calls} model calls.",
        "",
        "Merging this lets Argo CD apply it through the canary. Autopilot can't merge.",
    ]
    return "\n".join(lines)


async def open_change(state: IncidentState, gh: GitHub, cfg: dict[str, Any]) -> str:
    if state.fix is None:
        raise ChangeError("no fix to open a change for")
    branch = f"{cfg['branch_prefix']}{state.incident_id}"
    sha = await gh.branch_sha(cfg["base"])
    await gh.create_branch(branch, sha)
    text, file_sha = await gh.get_file(cfg["values_file"], branch)
    new, change_line = apply_fix_to_values(text, state.fix)
    await gh.put_file(
        cfg["values_file"],
        branch,
        new,
        file_sha,
        f"autopilot: {state.fix.fix_id} for {state.alert.name} ({state.incident_id})",
    )
    pr = await gh.create_pr(
        branch,
        cfg["base"],
        f"Autopilot: {state.fix.fix_id} for {state.alert.name}",
        pr_body(state, change_line),
    )
    await gh.add_labels(int(pr["number"]), list(cfg["pr_labels"]))
    return str(pr["html_url"])


def pr_number(url: str) -> int:
    m = re.search(r"/pull/(\d+)$", url)
    if not m:
        raise ChangeError(f"not a pull request URL: {url}")
    return int(m.group(1))


async def escalate(
    state: IncidentState, reason: str, gh: GitHub | None, cfg: dict[str, Any]
) -> str:
    """A GitHub issue with the findings and the reason (design.md 8.10).
    Without GitHub the escalation is still recorded (returned text)."""
    j = state.judgments[-1] if state.judgments else None
    findings = []
    for f in state.findings:
        note = f" - {(f.error or '')[:160]}" if f.error else ""
        findings.append(f"- round {f.round} `{f.hypothesis}`: {f.verdict} ({f.confidence}){note}")
    body = "\n".join(
        [
            f"**Autopilot escalated incident `{state.incident_id}`**: alert `{state.alert.name}`.",
            "",
            f"**Why:** {reason}",
            "",
            "**Findings:**",
            *findings,
            "",
            "**Judge's reasons:**",
            *[f"- {x}" for x in (j.reasons if j else [])[:8]],
            "",
            f"Spent ${state.spent_usd:.4f}, {state.model_calls} model calls. "
            "No change was made to production.",
        ]
    )
    if gh is None:
        return body
    title = f"Autopilot escalation: {state.alert.name} ({state.incident_id})"
    return await gh.create_issue(title, body, list(cfg["escalation_labels"]))


async def watch_outcome(
    state: IncidentState, mcp: Any, cfg: dict[str, Any], sleep: Callable[[float], Awaitable[None]]
) -> tuple[bool, str]:
    """After a merge: wait for production to show the fix and the canary to
    finish. Returns (ok, what happened). Reads only (k8s-mcp, worker role)."""
    fix = state.fix
    waited = 0.0
    last = "no answer yet"
    while waited <= float(cfg["outcome_timeout_seconds"]):
        try:
            ro = (
                (
                    await mcp.call(
                        "k8s-mcp",
                        "get",
                        {"kind": "rollout", "namespace": "inferedge", "name": "worker"},
                        "worker",
                        state.incident_id,
                    )
                ).get("workloads")
                or [{}]
            )[0]
            live_ok = True
            if fix and fix.fix_id in ("revert_config", "set_admission_limit"):
                key = fix.params.get("key", "ADMISSION_LIMIT")
                cm = await mcp.call(
                    "k8s-mcp",
                    "get",
                    {"kind": "configmap", "namespace": "inferedge", "name": "inferedge-config"},
                    "worker",
                    state.incident_id,
                )
                live_ok = (cm.get("configmaps") or [{}])[0].get("data", {}).get(key) == fix.params[
                    "value"
                ]
            phase = ro.get("phase", "")
            last = f"rollout {phase or '?'}, fix live: {live_ok}"
            if phase == "Degraded":
                return False, f"the canary was rolled back ({last})"
            if phase == "Healthy" and live_ok:
                return True, f"fix live in production, canary healthy ({last})"
        except Exception as exc:  # noqa: BLE001 - keep watching until the timeout
            last = f"watch error: {str(exc)[:160]}"
        await sleep(float(cfg["outcome_poll_seconds"]))
        waited += float(cfg["outcome_poll_seconds"])
    return False, f"no healthy outcome within {cfg['outcome_timeout_seconds']} s ({last})"
