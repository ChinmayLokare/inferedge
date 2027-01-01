"""Load profiles and the limits they must fit."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import yaml
from pydantic import BaseModel, Field

from mcpguard import Refusal

REASON_PROFILE_OVER_LIMIT = "profile_over_limit"
REASON_RUN_IN_PROGRESS = "run_in_progress"
REASON_UNKNOWN_RUN = "unknown_run"


class Phase(BaseModel):
    seconds: int = Field(description="length of this phase in seconds")
    rps: int = Field(description="requests per second in this phase")


class Profile(BaseModel):
    """A load shape, usually copied from an incident's request rate."""

    phases: list[Phase] = Field(
        description="phases run one after another; at most 300 s in total, 100 RPS each"
    )
    lane: Literal["interactive", "bulk"] = "interactive"
    texts_per_request: int = Field(default=1, description="texts per /v1/embed request, 1 to 16")
    words_min: int = Field(default=4, description="shortest synthetic text, in words")
    words_max: int = Field(default=12, description="longest synthetic text, in words")
    repeat_ratio: float = Field(
        default=0.0,
        description="share of texts drawn from a small repeated pool (cache hits), 0 to 1",
    )
    deadline_ms: int | None = Field(
        default=None, description="deadline_ms sent with each request (gateway default if left out)"
    )
    seed: int = 0


@dataclass(frozen=True)
class Limits:
    max_rps: int
    max_seconds: int
    max_phases: int
    max_texts_per_request: int
    max_words: int
    max_concurrency: int
    keep_results: int
    allowed_target_hosts: tuple[str, ...]


def load_limits(path: Path | None = None) -> Limits:
    raw = yaml.safe_load(
        (path or Path(__file__).with_name("limits.yaml")).read_text(encoding="utf-8")
    )
    raw["allowed_target_hosts"] = tuple(raw["allowed_target_hosts"])
    return Limits(**raw)


def check_profile(p: Profile, lim: Limits) -> None:
    """Refuse a profile outside the limits (refused whole, never trimmed)."""

    def over(msg: str) -> Refusal:
        return Refusal(REASON_PROFILE_OVER_LIMIT, msg)

    if not 1 <= len(p.phases) <= lim.max_phases:
        raise over(f"1 to {lim.max_phases} phases, got {len(p.phases)}")
    for i, ph in enumerate(p.phases):
        if ph.seconds < 1:
            raise over(f"phase {i}: seconds must be at least 1")
        if not 1 <= ph.rps <= lim.max_rps:
            raise over(f"phase {i}: rps must be 1 to {lim.max_rps}, got {ph.rps}")
    total = sum(ph.seconds for ph in p.phases)
    if total > lim.max_seconds:
        raise over(f"{total} s in total; the limit is {lim.max_seconds}")
    if not 1 <= p.texts_per_request <= lim.max_texts_per_request:
        raise over(f"texts_per_request must be 1 to {lim.max_texts_per_request}")
    if not 1 <= p.words_min <= p.words_max <= lim.max_words:
        raise over(f"need 1 <= words_min <= words_max <= {lim.max_words}")
    if not 0.0 <= p.repeat_ratio <= 1.0:
        raise over("repeat_ratio must be 0 to 1")
    if p.deadline_ms is not None and not 1 <= p.deadline_ms <= 30000:
        raise over("deadline_ms must be 1 to 30000")


def check_target(url: str, lim: Limits, allow_local: bool) -> str:
    """The load target must be staging's gateway. Raises ValueError otherwise,
    so the server refuses to start; BENCH_ALLOW_LOCAL_TARGET=true also allows
    localhost for development."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https") or not host:
        raise ValueError(f"STAGING_GATEWAY_URL {url!r} is not an http(s) URL")
    if host in lim.allowed_target_hosts:
        return url.rstrip("/")
    if allow_local and host in ("localhost", "127.0.0.1"):
        return url.rstrip("/")
    allowed = ", ".join(lim.allowed_target_hosts)
    raise ValueError(
        f"STAGING_GATEWAY_URL host {host!r} is not staging's gateway (allowed: {allowed})"
    )
