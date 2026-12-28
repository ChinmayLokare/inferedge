"""Request deadlines (design.md section 7.2).

The gateway sends each request's deadline as `X-Deadline-Unix-Ms`, an
absolute wall-clock time. The worker turns it into a `time.monotonic()`
value once, on arrival, so later checks don't depend on the wall clock.
Gateway and worker share one node today; across nodes, clock skew between
them shifts the deadline by the skew.

Plain functions, no framework imports, so they are easy to test."""

import time

DEADLINE_HEADER = "X-Deadline-Unix-Ms"


class DeadlineExceeded(Exception):
    """The request's deadline passed before its result was computed."""


def parse_deadline(
    header: str | None,
    now_wall: float | None = None,
    now_mono: float | None = None,
) -> float | None:
    """Turn the header into a monotonic deadline; None if the header is absent.

    Raises ValueError for a value that isn't a positive integer."""
    if header is None or header == "":
        return None

    unix_ms = int(header)  # ValueError for junk
    if unix_ms <= 0:
        raise ValueError(f"{DEADLINE_HEADER} must be positive, got {unix_ms}")

    wall = time.time() if now_wall is None else now_wall
    mono = time.monotonic() if now_mono is None else now_mono
    return mono + (unix_ms / 1000.0 - wall)


def expired(deadline: float | None, now_mono: float | None = None) -> bool:
    """True once the deadline has passed. No deadline never expires."""
    if deadline is None:
        return False
    return (time.monotonic() if now_mono is None else now_mono) >= deadline


def will_miss(
    deadline: float | None, expected_seconds: float | None, now_mono: float | None = None
) -> bool:
    """True if work expected to take `expected_seconds` can't end by the deadline.

    With no deadline, or no estimate yet, nothing is predicted to miss."""
    if deadline is None or expected_seconds is None:
        return False
    now = time.monotonic() if now_mono is None else now_mono
    return now + expected_seconds > deadline


def ewma(previous: float | None, sample: float, alpha: float) -> float:
    """Exponentially weighted moving average; the first sample starts it."""
    return sample if previous is None else alpha * sample + (1 - alpha) * previous
