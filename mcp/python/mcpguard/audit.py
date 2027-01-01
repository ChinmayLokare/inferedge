"""Append-only JSON-lines audit log (design.md section 9). Never holds tokens."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any, TextIO

MAX_AUDIT_ARGS_BYTES = 2048


def audit_args(args: Any) -> str:
    """Arguments as compact JSON with sorted keys (as Go writes them), cut to size."""
    try:
        text = json.dumps(args, sort_keys=True, separators=(",", ":"))
    except (TypeError, ValueError):
        return '"<unencodable>"'
    raw = text.encode()
    if len(raw) > MAX_AUDIT_ARGS_BYTES:
        return raw[:MAX_AUDIT_ARGS_BYTES].decode(errors="ignore") + "...<truncated>"
    return text


class AuditLog:
    def __init__(self, stream: TextIO) -> None:
        self._stream = stream
        self._lock = threading.Lock()

    def write(self, entry: dict[str, Any]) -> None:
        line = json.dumps(entry, separators=(",", ":")) + "\n"
        with self._lock:
            self._stream.write(line)  # one write per line keeps lines whole
            self._stream.flush()


def open_audit_log(path: str | Path) -> AuditLog:
    """Open the server's audit file for appending (on its own volume in the cluster)."""
    return AuditLog(open(path, "a", encoding="utf-8"))  # stays open for the life of the server
