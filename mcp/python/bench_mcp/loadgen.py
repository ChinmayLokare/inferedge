"""Open-loop load: requests leave on schedule whether or not earlier ones finished.

Texts are synthetic (design.md 8.6: no user text is replayed).
"""

from __future__ import annotations

import asyncio
import random
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

import httpx

from bench_mcp.profile import Profile

WORDS = (
    "pump pressure valve flow sensor threshold motor bearing vibration temperature coolant "
    "seal leak inlet outlet filter clogged reading dropped rose alarm shift line station tank "
    "level gauge drift calibration overheating nominal backup primary circuit relay"
).split()
POOL_SIZE = 20


@dataclass
class Sample:
    phase: int
    status: int  # 0 = no response (timeout, connection error)
    latency_ms: float


@dataclass
class LoadRun:
    samples: list[Sample] = field(default_factory=list)
    not_sent: list[int] = field(
        default_factory=list
    )  # phase of each request skipped at the concurrency cap
    stopped: bool = False
    elapsed_s: float = 0.0


class TextMaker:
    def __init__(self, p: Profile) -> None:
        self.rng = random.Random(p.seed)
        self.p = p
        self.count = 0
        self.pool = [self._fresh() for _ in range(POOL_SIZE)]

    def _fresh(self) -> str:
        self.count += 1
        n = self.rng.randint(self.p.words_min, self.p.words_max)
        words = [self.rng.choice(WORDS) for _ in range(n)]
        return (
            " ".join(words) + f" {self.count}"
        )  # the counter keeps texts unique (no accidental cache hits)

    def texts(self) -> list[str]:
        return [
            self.rng.choice(self.pool) if self.rng.random() < self.p.repeat_ratio else self._fresh()
            for _ in range(self.p.texts_per_request)
        ]


async def run_load(
    client: httpx.AsyncClient,
    url: str,
    api_key: str,
    profile: Profile,
    max_concurrency: int,
    should_stop: Callable[[], Awaitable[bool]],
) -> LoadRun:
    """Send the profile's requests to url/v1/embed. should_stop is polled once
    a second (the kill switch); when it says stop, no more requests leave."""
    out = LoadRun()
    maker = TextMaker(profile)
    headers = {"Authorization": f"Bearer {api_key}"}
    in_flight: set[asyncio.Task[None]] = set()
    start = time.monotonic()

    async def one(phase: int, body: dict) -> None:
        t0 = time.monotonic()
        try:
            r = await client.post(f"{url}/v1/embed", json=body, headers=headers)
            status = r.status_code
        except httpx.HTTPError:
            status = 0
        out.samples.append(Sample(phase, status, (time.monotonic() - t0) * 1000))

    next_check = start + 1.0
    phase_start = start
    for idx, ph in enumerate(profile.phases):
        total = ph.seconds * ph.rps
        for i in range(total):
            due = phase_start + i / ph.rps
            now = time.monotonic()
            if now >= next_check:
                next_check = now + 1.0
                if await should_stop():
                    out.stopped = True
                    break
            if due > now:
                await asyncio.sleep(due - now)
            if len(in_flight) >= max_concurrency:
                out.not_sent.append(idx)
                continue
            body: dict = {"texts": maker.texts(), "lane": profile.lane}
            if profile.deadline_ms is not None:
                body["deadline_ms"] = profile.deadline_ms
            task = asyncio.create_task(one(idx, body))
            in_flight.add(task)
            task.add_done_callback(in_flight.discard)
        if out.stopped:
            break
        phase_start += ph.seconds
    if in_flight:
        await asyncio.wait(in_flight, timeout=35)
    out.elapsed_s = time.monotonic() - start
    return out


def percentile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    k = max(0, min(len(s) - 1, round(q * (len(s) - 1))))
    return round(s[k], 1)


def summarize(samples: list[Sample], not_sent: int, seconds: float) -> dict:
    statuses: dict[str, int] = {}
    for s in samples:
        statuses[str(s.status)] = statuses.get(str(s.status), 0) + 1
    ok = [s.latency_ms for s in samples if s.status == 200]
    sent = len(samples)
    return {
        "sent": sent,
        "not_sent": not_sent,
        "ok": len(ok),
        "by_status": statuses,
        "error_rate": round((sent - len(ok)) / sent, 4) if sent else None,
        "ok_per_second": round(len(ok) / seconds, 2) if seconds > 0 else None,
        "p50_ms": percentile(ok, 0.50),
        "p95_ms": percentile(ok, 0.95),
        "p99_ms": percentile(ok, 0.99),
    }
