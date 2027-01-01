"""Check a call against the role table, tokens and kill switch, and audit it."""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from mcpguard.audit import AuditLog, audit_args
from mcpguard.killswitch import KillSwitch
from mcpguard.policy import Policy, Tokens

# Stable strings: tests, the audit log and Autopilot match on them.
REASON_UNKNOWN_TOKEN = "unknown_token"
REASON_TOOL_NOT_ALLOWED = "tool_not_allowed"
REASON_WRITES_DISABLED = "writes_disabled"
REASON_KILL_SWITCH_UNREADABLE = "kill_switch_unreadable"

DECISION_REFUSED = "refused"
DECISION_ALLOWED = "allowed"  # written before the tool runs
DECISION_DONE = "done"  # written after, with the result


class Refusal(Exception):
    """A refused call. Servers raise it from their own argument checks too."""

    def __init__(self, reason: str, detail: str = "") -> None:
        self.reason = reason
        self.detail = detail
        super().__init__(f"refused: {reason}" + (f": {detail}" if detail else ""))


@dataclass
class Call:
    token: str
    tool: str
    incident_id: str = ""
    args: Any = None


@dataclass
class Guard:
    policy: Policy
    tokens: Tokens
    kill: KillSwitch
    audit: AuditLog
    clock: Callable[[], float] = field(default=time.time)

    async def authorize(self, token: str, tool: str) -> str:
        """Return the caller's role or raise Refusal."""
        role = self.tokens.role(token)
        if role is None:
            raise Refusal(REASON_UNKNOWN_TOKEN)
        if not self.policy.allowed(role, tool):
            raise _RoleRefusal(role, REASON_TOOL_NOT_ALLOWED, f"{role} may not call {tool}")
        if self.policy.is_write(tool):
            try:
                enabled = await self.kill.writes_enabled()
            except Exception as exc:  # any failure to read the switch means no
                raise _RoleRefusal(role, REASON_KILL_SWITCH_UNREADABLE, str(exc)) from exc
            if not enabled:
                raise _RoleRefusal(role, REASON_WRITES_DISABLED)
        return role

    async def run(self, call: Call, fn: Callable[[str], Awaitable[Any]]) -> Any:
        """Authorize, run fn(role) if allowed, and audit. An allowed call writes
        "allowed" before fn and "done" (or "refused") after; if the first line
        can't be written, fn doesn't run."""
        start = self.clock()
        entry: dict[str, Any] = {
            "time": _rfc3339(start),
            "server": self.policy.server,
            "incident_id": call.incident_id,
            "role": "",
            "tool": call.tool,
            "args": audit_args(call.args),
        }
        try:
            role = await self.authorize(call.token, call.tool)
        except Refusal as ref:
            entry["role"] = getattr(ref, "role", "")
            self.audit.write(
                entry
                | {
                    "decision": DECISION_REFUSED,
                    "reason": ref.reason,
                    "error": ref.detail,
                    "duration_ms": 0.0,
                }
            )
            raise
        entry["role"] = role
        try:
            self.audit.write(entry | {"decision": DECISION_ALLOWED, "duration_ms": 0.0})
        except Exception as exc:
            raise RuntimeError(f"audit log unwritable, call not run: {exc}") from exc
        try:
            out = await fn(role)
        except Refusal as ref:
            self.audit.write(
                self._after(entry, start)
                | {"decision": DECISION_REFUSED, "reason": ref.reason, "error": ref.detail}
            )
            raise
        except Exception as exc:
            self.audit.write(
                self._after(entry, start)
                | {"decision": DECISION_DONE, "result": "error", "error": str(exc)}
            )
            raise
        self.audit.write(self._after(entry, start) | {"decision": DECISION_DONE, "result": "ok"})
        return out

    def _after(self, entry: dict[str, Any], start: float) -> dict[str, Any]:
        end = self.clock()
        return entry | {"time": _rfc3339(end), "duration_ms": round((end - start) * 1000, 3)}


class _RoleRefusal(Refusal):
    """A refusal after the token was recognized, so the audit line names the role."""

    def __init__(self, role: str, reason: str, detail: str = "") -> None:
        super().__init__(reason, detail)
        self.role = role


def _rfc3339(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).isoformat().replace("+00:00", "Z")
