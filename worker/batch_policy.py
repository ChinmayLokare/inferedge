"""How long the batcher waits for more items (design.md section 7.4).

Plain functions, no framework imports, so they are easy to test.

fixed:    always wait up to MAX_WAIT_MS for the batch to fill (v1 behaviour).
adaptive: after the first item arrives,
            expected arrivals = arrival rate x max_wait
            wait = 0                   if expected arrivals < 1
                 = 0                   if the worker was busy less than
                                       MIN_UTILIZATION of the last second
                 = min(max_wait, slack) otherwise
          where slack = earliest deadline in the batch - now - expected
          inference time for the batch it would become. The batch still
          stops early when it reaches max_batch_size.

The utilization check was added after the design's rule failed the M2
step 3 gate (M2 Problem 2): waiting leaves the worker idle, and under load
batches form on their own while the previous batch runs. Waiting only pays
when the worker is nearly saturated, so a bigger batch saves CPU it needs.
"""

import math
import time
from collections import deque
from pathlib import Path

import yaml


class BatchTable:
    """Expected inference time per batch size, from models/batch_table.yaml."""

    def __init__(self, ms_by_size: dict[int, float]):
        if not ms_by_size:
            raise ValueError("empty batch table")
        self.ms_by_size = dict(sorted(ms_by_size.items()))
        sizes = list(self.ms_by_size)
        self.largest = sizes[-1]
        # Per-item cost beyond the table, from its last two entries.
        if len(sizes) > 1:
            self.extra_ms = max(
                0.0,
                (self.ms_by_size[sizes[-1]] - self.ms_by_size[sizes[-2]]) / (sizes[-1] - sizes[-2]),
            )
        else:
            self.extra_ms = self.ms_by_size[sizes[0]]

    @classmethod
    def load(cls, path: Path, model: str) -> "BatchTable":
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        rows = data["models"][model]["batch_ms"]
        # Each row is [median, p90]; plan with the median.
        return cls({int(size): float(row[0]) for size, row in rows.items()})

    def expected_ms(self, size: int) -> float:
        size = max(1, size)
        if size in self.ms_by_size:
            return self.ms_by_size[size]
        if size > self.largest:
            return self.ms_by_size[self.largest] + (size - self.largest) * self.extra_ms
        # Between table entries: use the next larger one (conservative).
        return next(ms for s, ms in self.ms_by_size.items() if s >= size)


# Wait only when the worker was busy at least this share of the last second.
MIN_UTILIZATION = 0.8


class Utilization:
    """Share of a sliding window (default 1 s) the worker spent in inference."""

    def __init__(self, window_seconds: float = 1.0):
        self.window = window_seconds
        self.busy: deque[tuple[float, float]] = deque()

    def record(self, start: float, end: float) -> None:
        self.busy.append((start, end))
        self._trim(end)

    def share(self, now: float | None = None) -> float:
        now = time.monotonic() if now is None else now
        self._trim(now)
        since = now - self.window
        total = sum(min(end, now) - max(start, since) for start, end in self.busy if end > since)
        return max(0.0, min(1.0, total / self.window))

    def _trim(self, now: float) -> None:
        while self.busy and self.busy[0][1] < now - self.window:
            self.busy.popleft()


class ArrivalRate:
    """Arrivals per second over a sliding window (default 1 s)."""

    def __init__(self, window_seconds: float = 1.0):
        self.window = window_seconds
        self.times: deque[float] = deque()

    def record(self, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        self.times.append(now)
        self._trim(now)

    def per_second(self, now: float | None = None) -> float:
        now = time.monotonic() if now is None else now
        self._trim(now)
        return len(self.times) / self.window

    def _trim(self, now: float) -> None:
        while self.times and self.times[0] < now - self.window:
            self.times.popleft()


def adaptive_wait(
    now: float,
    batch_size: int,
    earliest_deadline: float | None,
    arrival_rate: float,
    max_wait: float,
    max_batch: int,
    table: BatchTable,
    utilization: float = 1.0,
    min_utilization: float = MIN_UTILIZATION,
) -> float:
    """Seconds to keep the batch open from now (0 = run it now)."""
    if batch_size >= max_batch:
        return 0.0
    expected_arrivals = arrival_rate * max_wait
    if expected_arrivals < 1:
        return 0.0  # nobody else is likely to arrive in time
    if utilization < min_utilization:
        return 0.0  # the worker has spare time: waiting would only idle it
    if earliest_deadline is None:
        return max_wait
    grown = min(max_batch, batch_size + math.floor(expected_arrivals))
    slack = earliest_deadline - now - table.expected_ms(grown) / 1000
    return max(0.0, min(max_wait, slack))
