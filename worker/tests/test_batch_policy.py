"""The adaptive wait rule (design.md 7.4) with made-up tables and clocks."""

import asyncio
import time

import pytest

from batch_policy import ArrivalRate, BatchTable, Utilization, adaptive_wait
from batcher import DynamicBatcher

TABLE = BatchTable({1: 10.0, 2: 12.0, 4: 16.0, 8: 24.0})  # ms, made up


@pytest.mark.parametrize(
    ("size", "want"),
    [(1, 10.0), (2, 12.0), (3, 16.0), (8, 24.0), (10, 28.0), (0, 10.0)],
)
def test_expected_ms(size, want):
    # 3 uses the next larger entry; 10 extrapolates at 2 ms per item.
    assert TABLE.expected_ms(size) == pytest.approx(want)


def test_load_reads_the_median(tmp_path):
    path = tmp_path / "t.yaml"
    path.write_text("models:\n  m:\n    batch_ms:\n      1: [5.0, 9.0]\n      2: [7.0, 11.0]\n")
    assert BatchTable.load(path, "m").expected_ms(2) == 7.0


def test_arrival_rate_window():
    rate = ArrivalRate(window_seconds=1.0)
    for t in [0.1, 0.2, 0.3, 0.9]:
        rate.record(now=t)
    assert rate.per_second(now=1.0) == 4
    assert rate.per_second(now=1.25) == 2  # 0.1 and 0.2 fell out


@pytest.mark.parametrize(
    ("case", "size", "deadline", "rate", "want"),
    [
        ("rare arrivals: run now", 1, 10.0, 50, 0.0),  # 50/s x 0.01 s < 1
        ("busy, plenty of slack: wait the max", 1, 10.0, 500, 0.010),
        ("busy, no deadline: wait the max", 1, None, 500, 0.010),
        ("deadline already too close: run now", 1, 0.005, 500, 0.0),
        ("batch already full: run now", 8, 10.0, 500, 0.0),
    ],
)
def test_adaptive_wait(case, size, deadline, rate, want):
    # now = 0, max_wait 10 ms, max batch 8. At 500/s, 5 more items are
    # expected, so the batch would grow to 6 (planned with the 8 entry, 24 ms).
    got = adaptive_wait(0.0, size, deadline, rate, 0.010, 8, TABLE)
    assert got == pytest.approx(want), case


def test_tight_deadline_shortens_the_wait():
    table = BatchTable({1: 1.0, 8: 4.0})
    # 500/s x 10 ms = 5 expected -> batch of 6 -> 4 ms; slack 12 - 4 = 8 ms.
    assert adaptive_wait(0.0, 1, 0.012, 500, 0.010, 8, table) == pytest.approx(0.008)


async def test_adaptive_batcher_runs_a_lone_item_at_once(fake_model):
    batcher = DynamicBatcher(
        fake_model, max_batch_size=16, max_wait_ms=500, policy="adaptive", table=TABLE
    )  # type: ignore[arg-type]
    await batcher.start()
    try:
        start = time.monotonic()
        await asyncio.wait_for(batcher.infer("pump"), 2)
        took = time.monotonic() - start
    finally:
        await batcher.stop()
    assert took < 0.2  # the fixed policy would wait the full 500 ms


async def test_fixed_batcher_waits_the_window(fake_model):
    batcher = DynamicBatcher(fake_model, max_batch_size=16, max_wait_ms=300, policy="fixed")  # type: ignore[arg-type]
    await batcher.start()
    try:
        start = time.monotonic()
        await asyncio.wait_for(batcher.infer("pump"), 2)
        took = time.monotonic() - start
    finally:
        await batcher.stop()
    assert took >= 0.25


async def test_adaptive_batcher_still_batches_a_burst(fake_model):
    batcher = DynamicBatcher(
        fake_model, max_batch_size=16, max_wait_ms=50, policy="adaptive", table=TABLE
    )  # type: ignore[arg-type]
    for _ in range(100):  # a recent burst: 100 arrivals in the last second
        batcher.rates["interactive"].record()
    await batcher.start()
    try:
        await asyncio.wait_for(asyncio.gather(*(batcher.infer(t) for t in ["a", "b", "c", "d"])), 2)
    finally:
        await batcher.stop()
    assert fake_model.batches == [["a", "b", "c", "d"]]


def test_adaptive_needs_a_table(fake_model):
    with pytest.raises(ValueError):
        DynamicBatcher(fake_model, policy="adaptive")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        DynamicBatcher(fake_model, policy="magic")  # type: ignore[arg-type]


def test_spare_worker_time_means_no_wait():
    # Busy, plenty of slack, but the worker was idle half the last second.
    assert adaptive_wait(0.0, 1, 10.0, 500, 0.010, 8, TABLE, utilization=0.5) == 0.0
    assert adaptive_wait(0.0, 1, 10.0, 500, 0.010, 8, TABLE, utilization=0.9) == pytest.approx(
        0.010
    )


def test_utilization_window():
    u = Utilization(window_seconds=1.0)
    u.record(0.0, 0.3)
    u.record(0.5, 0.7)
    assert u.share(now=1.0) == pytest.approx(0.5)
    # Window 0.4 to 1.4 holds only the busy stretch 0.5 to 0.7.
    assert u.share(now=1.4) == pytest.approx(0.2)
