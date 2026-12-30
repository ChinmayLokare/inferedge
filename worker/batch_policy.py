"""How long the batcher waits for more items (design.md section 7.4).

Plain functions, no framework imports, so they are easy to test.

fixed:    always wait up to MAX_WAIT_MS for the batch to fill (v1 behaviour).
adaptive: after the first item arrives,
            expected arrivals = arrival rate x max_wait
            wait = 0                   if expected arrivals < 1
                 = min(max_wait, slack) otherwise
          where slack = earliest deadline in the batch - now - expected
          inference time for the batch it would become. The batch still
          stops early when it reaches max_batch_size.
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
) -> float:
    """Seconds to keep the batch open from now (0 = run it now)."""
    if batch_size >= max_batch:
        return 0.0
    expected_arrivals = arrival_rate * max_wait
    if expected_arrivals < 1:
        return 0.0  # nobody else is likely to arrive in time
    if earliest_deadline is None:
        return max_wait
    grown = min(max_batch, batch_size + math.floor(expected_arrivals))
    slack = earliest_deadline - now - table.expected_ms(grown) / 1000
    return max(0.0, min(max_wait, slack))
