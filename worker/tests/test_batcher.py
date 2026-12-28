import asyncio
import time

import pytest
from deadline import DeadlineExceeded

from batcher import DynamicBatcher
from tests.conftest import FakeModel


async def run_batcher(
    model: FakeModel, texts: list[str], max_batch_size: int = 16, max_wait_ms: int = 50
) -> list[dict]:
    batcher = DynamicBatcher(model, max_batch_size=max_batch_size, max_wait_ms=max_wait_ms)  # type: ignore[arg-type]
    await batcher.start()
    try:
        return await asyncio.gather(*(batcher.infer(t) for t in texts))
    finally:
        await batcher.stop()


async def test_single_request_gets_its_own_embedding(fake_model):
    [result] = await run_batcher(fake_model, ["pump"])

    assert result["embedding"] == [4.0, 4.0, 4.0]
    assert result["batch_size"] == 1
    assert result["inference_ms"] >= 0
    assert result["queue_wait_ms"] >= 0


async def test_concurrent_requests_share_one_batch(fake_model):
    texts = ["a", "bb", "ccc", "dddd", "eeeee"]
    results = await run_batcher(fake_model, texts)

    assert fake_model.batches == [texts]
    assert [r["batch_size"] for r in results] == [5] * 5
    # Each caller gets the row for its own text, not a neighbour's.
    assert [r["embedding"][0] for r in results] == [1.0, 2.0, 3.0, 4.0, 5.0]


@pytest.mark.parametrize(
    ("count", "max_batch_size", "expected_sizes"),
    [
        (16, 16, [16]),
        (20, 16, [16, 4]),
        (5, 2, [2, 2, 1]),
    ],
)
async def test_batches_never_exceed_max_size(fake_model, count, max_batch_size, expected_sizes):
    await run_batcher(fake_model, [f"t{i}" for i in range(count)], max_batch_size=max_batch_size)

    assert [len(b) for b in fake_model.batches] == expected_sizes


async def test_model_error_reaches_every_caller_in_the_batch():
    model = FakeModel(fail=True)

    batcher = DynamicBatcher(model, max_batch_size=16, max_wait_ms=50)  # type: ignore[arg-type]
    await batcher.start()
    try:
        results = await asyncio.gather(
            *(batcher.infer(t) for t in ["a", "b", "c"]), return_exceptions=True
        )
    finally:
        await batcher.stop()

    assert len(results) == 3
    assert all(isinstance(r, RuntimeError) for r in results)


async def test_batcher_keeps_running_after_a_model_error():
    model = FakeModel(fail=True)
    batcher = DynamicBatcher(model, max_batch_size=4, max_wait_ms=10)  # type: ignore[arg-type]
    await batcher.start()
    try:
        with pytest.raises(RuntimeError):
            await batcher.infer("first")
        model.fail = False
        result = await batcher.infer("second")
    finally:
        await batcher.stop()

    assert result["embedding"][0] == 6.0


async def test_expired_request_is_dropped_on_arrival(fake_model):
    batcher = DynamicBatcher(fake_model, max_batch_size=16, max_wait_ms=10)  # type: ignore[arg-type]
    await batcher.start()
    try:
        with pytest.raises(DeadlineExceeded):
            # wait_for: a broken check must fail the test, not hang it.
            await asyncio.wait_for(batcher.infer("pump", deadline=time.monotonic() - 1), 2)
    finally:
        await batcher.stop()

    assert fake_model.batches == []


async def test_request_expiring_in_the_queue_never_reaches_the_model(fake_model):
    # A 200 ms batching window; one item has 20 ms left, the other has plenty.
    batcher = DynamicBatcher(fake_model, max_batch_size=16, max_wait_ms=200)  # type: ignore[arg-type]
    await batcher.start()
    try:
        short, long = await asyncio.wait_for(
            asyncio.gather(
                batcher.infer("short", deadline=time.monotonic() + 0.02),
                batcher.infer("long", deadline=time.monotonic() + 5),
                return_exceptions=True,
            ),
            2,
        )
    finally:
        await batcher.stop()

    assert isinstance(short, DeadlineExceeded)
    assert isinstance(long, dict) and long["batch_size"] == 1
    assert fake_model.batches == [["long"]]


async def test_no_deadline_never_expires(fake_model):
    [result] = await run_batcher(fake_model, ["pump"])
    assert result["embedding"][0] == 4.0


async def test_request_that_cannot_finish_in_time_is_skipped_when_others_wait(fake_model):
    # One item per batch, so later items are still queued while "tight" is checked.
    batcher = DynamicBatcher(fake_model, max_batch_size=1, max_wait_ms=10)  # type: ignore[arg-type]
    batcher.expected_inference_seconds = 0.5  # pretend batches take 500 ms
    await batcher.start()
    try:
        tight, roomy, last = await asyncio.wait_for(
            asyncio.gather(
                batcher.infer("tight", deadline=time.monotonic() + 0.2),
                batcher.infer("roomy", deadline=time.monotonic() + 5),
                batcher.infer("last", deadline=time.monotonic() + 5),
                return_exceptions=True,
            ),
            2,
        )
    finally:
        await batcher.stop()

    assert isinstance(tight, DeadlineExceeded)
    assert isinstance(roomy, dict) and isinstance(last, dict)
    assert fake_model.batches == [["roomy"], ["last"]]


async def test_too_high_estimate_cannot_lock_the_worker_out(fake_model):
    # M1 Problem 14: after a slow cold start the estimate was 1.8 s, so every
    # 500 ms request was dropped and no batch ever ran to correct it.
    batcher = DynamicBatcher(fake_model, max_batch_size=16, max_wait_ms=10)  # type: ignore[arg-type]
    batcher.expected_inference_seconds = 10.0
    await batcher.start()
    try:
        result = await asyncio.wait_for(batcher.infer("pump", deadline=time.monotonic() + 0.5), 2)
    finally:
        await batcher.stop()

    assert result["embedding"][0] == 4.0
    assert batcher.expected_inference_seconds is not None
    assert batcher.expected_inference_seconds < 10.0  # it learned from the batch


async def test_estimate_learns_from_batches(fake_model):
    batcher = DynamicBatcher(fake_model, max_batch_size=16, max_wait_ms=10)  # type: ignore[arg-type]
    assert batcher.expected_inference_seconds is None
    await batcher.start()
    try:
        await asyncio.wait_for(batcher.infer("pump"), 2)
    finally:
        await batcher.stop()

    assert batcher.expected_inference_seconds is not None
    assert batcher.expected_inference_seconds >= 0
