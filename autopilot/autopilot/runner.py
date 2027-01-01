"""The runner: starts incidents from alerts and resumes them after review
(design.md 8.1, 8.7). Plain asyncio around the graph.

- Every 30 s it asks prometheus-mcp for active alerts; a firing alert of a
  trigger severity starts an incident, at most one open incident per alert.
- Every 60 s it checks the PR of each incident awaiting review; merged or
  closed resumes the graph; after 24 h the incident is abandoned.
- On start it finds incidents left paused in the checkpointer.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import yaml
from langgraph.types import Command

from autopilot.change import GitHub, pr_number
from autopilot.mcp_client import McpClient
from autopilot.schemas import AlertContext, IncidentState

CONFIG = Path(__file__).with_name("config")
log = logging.getLogger("autopilot")


def load_runner_cfg() -> dict[str, Any]:
    return yaml.safe_load((CONFIG / "runner.yaml").read_text(encoding="utf-8"))


def incident_id(alert_name: str, active_at: str) -> str:
    return "inc-" + hashlib.sha256(f"{alert_name}|{active_at}".encode()).hexdigest()[:12]


def alert_context(a: dict[str, Any], now: datetime, lookback_min: int) -> AlertContext:
    active = datetime.fromisoformat(str(a["active_at"]).replace("Z", "+00:00"))
    try:
        burn = float(a.get("value") or 0)
    except ValueError:
        burn = 0.0
    labels = a.get("labels") or {}
    return AlertContext(
        name=a["name"],
        slo=labels.get("slo", a["name"]),
        burn_rate=max(burn, 0.0),
        window_start=active - timedelta(minutes=lookback_min),
        window_end=max(now, active + timedelta(minutes=1)),
        labels=labels,
    )


def _values(out: Any) -> dict[str, Any]:
    return {k: v for k, v in dict(out).items() if k != "__interrupt__"}


@dataclass
class Runner:
    graph: Any
    mcp: McpClient
    github: GitHub | None
    cfg: dict[str, Any] = field(default_factory=load_runner_cfg)
    gh_cfg: dict[str, Any] = field(default_factory=dict)
    now: Callable[[], datetime] = lambda: datetime.now(UTC)
    open_by_alert: dict[str, str] = field(default_factory=dict)  # alert name -> incident id
    awaiting: dict[str, tuple[str, datetime]] = field(
        default_factory=dict
    )  # incident id -> (PR url, since)
    tasks: set[asyncio.Task[Any]] = field(default_factory=set)
    results: dict[str, IncidentState] = field(default_factory=dict)

    def _cfg(self, iid: str) -> dict[str, Any]:
        return {"configurable": {"thread_id": iid}}

    async def _run(self, iid: str, payload: Any) -> None:
        try:
            out = await self.graph.ainvoke(payload, self._cfg(iid))
        except Exception:  # noqa: BLE001 - one incident failing must not stop the runner
            log.exception("incident %s failed", iid)
            self._close(iid)
            return
        state = IncidentState.model_validate(_values(out))
        self.results[iid] = state
        log.info(
            "incident %s: status %s%s",
            iid,
            state.status,
            f" ({state.escalation_reason})" if state.escalation_reason else "",
        )
        if state.status == "awaiting_review" and state.pr_url:
            self.awaiting[iid] = (state.pr_url, self.now())
        else:
            self._close(iid)

    def _close(self, iid: str) -> None:
        self.awaiting.pop(iid, None)
        for name, open_id in list(self.open_by_alert.items()):
            if open_id == iid:
                del self.open_by_alert[name]

    def _spawn(self, iid: str, payload: Any) -> None:
        t = asyncio.create_task(self._run(iid, payload))
        self.tasks.add(t)
        t.add_done_callback(self.tasks.discard)

    async def poll_alerts(self) -> list[str]:
        """Start an incident for each new firing alert; returns started IDs."""
        try:
            out = await self.mcp.call("prometheus-mcp", "active_alerts", {}, "worker", "runner")
        except Exception as exc:  # noqa: BLE001
            log.warning("active_alerts failed: %s", exc)
            return []
        started = []
        for a in out.get("alerts", []):
            if (
                a.get("state") != "firing"
                or a.get("severity") not in self.cfg["trigger_severities"]
            ):
                continue
            if a["name"] in self.open_by_alert:
                continue  # one open incident per alert (design.md 9)
            iid = incident_id(a["name"], str(a["active_at"]))
            if iid in self.results:
                continue  # this firing was already handled
            alert = alert_context(a, self.now(), int(self.cfg["lookback_minutes"]))
            self.open_by_alert[a["name"]] = iid
            log.info("alert %s firing: starting incident %s", a["name"], iid)
            self._spawn(iid, IncidentState(incident_id=iid, alert=alert))
            started.append(iid)
        return started

    async def poll_reviews(self) -> list[str]:
        """Resume incidents whose PR was merged or closed, or abandon them after 24 h."""
        resumed = []
        for iid, (url, since) in list(self.awaiting.items()):
            decision: dict[str, Any] | None = None
            if self.now() - since > timedelta(
                hours=float(self.gh_cfg.get("abandon_after_hours", 24))
            ):
                decision = {"merged": False, "reason": "abandoned: no review within 24 h"}
            elif self.github is not None:
                try:
                    st = await self.github.pr_state(pr_number(url))
                except Exception as exc:  # noqa: BLE001
                    log.warning("PR state for %s failed: %s", iid, exc)
                    continue
                if st["merged"]:
                    decision = {"merged": True}
                elif st["state"] == "closed":
                    decision = {"merged": False, "reason": "closed without merging"}
            if decision is not None:
                del self.awaiting[iid]
                self._spawn(iid, Command(resume=decision))
                resumed.append(iid)
        return resumed

    async def recover(self, checkpointer: Any) -> None:
        """Find incidents paused for review before a restart."""
        seen: set[str] = set()
        async for cp in checkpointer.alist(None):
            iid = cp.config["configurable"]["thread_id"]
            if iid in seen:
                continue
            seen.add(iid)
            snap = await self.graph.aget_state(self._cfg(iid))
            values = snap.values if isinstance(snap.values, dict) else {}
            if "await_review" in (snap.next or ()) and values.get("pr_url"):
                state = IncidentState.model_validate(values)
                self.awaiting[iid] = (state.pr_url or "", self.now())
                self.open_by_alert[state.alert.name] = iid
                log.info("recovered incident %s awaiting review of %s", iid, state.pr_url)

    async def serve(self, stop: asyncio.Event) -> None:
        review_every = float(self.gh_cfg.get("poll_seconds", 60))
        last_review = 0.0
        loop = asyncio.get_running_loop()
        while not stop.is_set():
            await self.poll_alerts()
            if loop.time() - last_review >= review_every:
                await self.poll_reviews()
                last_review = loop.time()
            try:
                await asyncio.wait_for(stop.wait(), timeout=float(self.cfg["alert_poll_seconds"]))
            except TimeoutError:
                pass
