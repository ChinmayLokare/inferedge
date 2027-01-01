"""Permission checks shared by the Python MCP servers (design.md 8.8, section 9).

The same rules as the Go guard in mcp/go/guard, checked by the same cases in
mcp/testdata/guard_cases.yaml. No MCP or agent-framework imports here: the
checks are plain code with table tests.
"""

from mcpguard.audit import MAX_AUDIT_ARGS_BYTES, AuditLog, audit_args, open_audit_log
from mcpguard.guard import (
    DECISION_ALLOWED,
    DECISION_DONE,
    DECISION_REFUSED,
    REASON_KILL_SWITCH_UNREADABLE,
    REASON_TOOL_NOT_ALLOWED,
    REASON_UNKNOWN_TOKEN,
    REASON_WRITES_DISABLED,
    Call,
    Guard,
    Refusal,
)
from mcpguard.killswitch import ConfigMapKillSwitch, KillSwitch, StaticKillSwitch
from mcpguard.policy import (
    Policy,
    Tokens,
    hash_token,
    load_policy,
    load_tokens,
    parse_policy,
    parse_tokens,
)

__all__ = [
    "DECISION_ALLOWED",
    "DECISION_DONE",
    "DECISION_REFUSED",
    "MAX_AUDIT_ARGS_BYTES",
    "REASON_KILL_SWITCH_UNREADABLE",
    "REASON_TOOL_NOT_ALLOWED",
    "REASON_UNKNOWN_TOKEN",
    "REASON_WRITES_DISABLED",
    "AuditLog",
    "Call",
    "ConfigMapKillSwitch",
    "Guard",
    "KillSwitch",
    "Policy",
    "Refusal",
    "StaticKillSwitch",
    "Tokens",
    "audit_args",
    "hash_token",
    "load_policy",
    "load_tokens",
    "open_audit_log",
    "parse_policy",
    "parse_tokens",
]
