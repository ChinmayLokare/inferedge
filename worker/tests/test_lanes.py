"""Priority lanes in the batcher (design.md section 7.3), with the fake model."""

import asyncio
import time

import pytest

from batcher import BULK, INTERACTIVE, DynamicBatcher, pick_lane


@pytest.mark.parametrize(
    ("interactive", "bulk", "streak", "want"),
    [
        (False, False, 0, None),
        (True, False, 9, INTERACTIVE),  # no bulk waiting: streak doesn't matter
        (False, True, 0, BULK),
        (True, True, 0, INTERACTIVE),  # both waiting: interactive first
        (True, True, 2, INTERACTIVE),
        (True, True, 3, BULK),  # bulk_every 4: the 4th batch is bulk's
    ],
)
def test_pick_lane(interactive, bulk, streak, want):
    assert pick_lane(interactive, bulk, streak, bulk_every=4) == want


async def queue_then_run(batcher, items):
    """Queue every (text, lane) before the loop starts, then run them all."""
    tasks = [asyncio.create_task(batcher.infer(text, lane=lane)) for text, lane in items]
    await asyncio.sleep(0)  # let every infer() enqueue
    await batcher.start()
    try:
        return await asyncio.wait_for(asyncio.gather(*tasks), 5)
    finally:
        await batcher.stop()


async def test_lanes_never_share_a_batch_and_interactive_goes_first(fake_model):
    batcher = DynamicBatcher(fake_model, max_batch_size=16, max_wait_ms=5)  # type: ignore[arg-type]
    items = [("b1", BULK), ("i1", INTERACTIVE), ("b2", BULK), ("i2", INTERACTIVE)]

    await queue_then_run(batcher, items)

    assert fake_model.batches == [["i1", "i2"], ["b1", "b2"]]


async def test_bulk_gets_every_nth_batch_when_both_lanes_are_busy(fake_model):
    batcher = DynamicBatcher(fake_model, max_batch_size=1, max_wait_ms=1, bulk_every=3)  # type: ignore[arg-type]
    items = [(f"i{n}", INTERACTIVE) for n in range(6)] + [(f"b{n}", BULK) for n in range(3)]

    await queue_then_run(batcher, items)

    lanes = ["b" if batch[0].startswith("b") else "i" for batch in fake_model.batches]
    # Two interactive, then one bulk, while both lanes have work.
    assert "".join(lanes) == "iibiibiib"


async def test_bulk_alone_runs(fake_model):
    batcher = DynamicBatcher(fake_model, max_batch_size=16, max_wait_ms=5)  # type: ignore[arg-type]

    results = await queue_then_run(batcher, [("b1", BULK), ("b2", BULK)])

    assert fake_model.batches == [["b1", "b2"]]
    assert [r["embedding"][0] for r in results] == [2.0, 2.0]


async def test_interactive_arrival_ends_a_filling_bulk_batch(fake_model):
    # Bulk would wait up to 2 s for more items; an interactive arrival cuts it
    # short. (The interactive batch then waits its own window, so time the
    # bulk result, not the interactive one.)
    batcher = DynamicBatcher(fake_model, max_batch_size=16, max_wait_ms=2000)  # type: ignore[arg-type]
    await batcher.start()
    try:
        start = time.monotonic()
        bulk = asyncio.create_task(batcher.infer("b1", lane=BULK))
        await asyncio.sleep(0.05)
        interactive = asyncio.create_task(batcher.infer("i1", lane=INTERACTIVE))
        await asyncio.wait_for(bulk, 5)
        bulk_took = time.monotonic() - start
        await asyncio.wait_for(interactive, 5)
    finally:
        await batcher.stop()

    assert fake_model.batches == [["b1"], ["i1"]]
    assert bulk_took < 1.0


async def test_unknown_lane_is_refused(fake_model):
    batcher = DynamicBatcher(fake_model)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        await batcher.infer("x", lane="vip")
