"""Dynamic batcher with two priority lanes (design.md section 7.3).

- Interactive goes first: when both lanes have work, the next batch comes
  from interactive.
- Bulk doesn't starve: when both lanes have work, every `bulk_every`-th
  batch comes from bulk.
- Lanes never share a batch, so a bulk batch can't hold up an interactive
  deadline by being mixed into it. While a bulk batch is still filling, an
  interactive arrival ends the wait at once.
"""

import asyncio
import time
from collections import deque
from dataclasses import dataclass

from batch_policy import ArrivalRate, BatchTable, Utilization, adaptive_wait
from deadline import DeadlineExceeded, ewma, expired, will_miss
from metrics import (
    BATCH_WAIT_CHOSEN_SECONDS,
    DEADLINE_DROPPED_TOTAL,
    INFERENCE_BATCH_SIZE,
    INFERENCE_BATCH_WAIT_SECONDS,
    INFERENCE_DURATION_SECONDS,
    INFERENCE_QUEUE_DEPTH,
    INFERENCE_REQUESTS_TOTAL,
    LANE_BATCH_SIZE,
    LANE_QUEUE_DEPTH,
    LANE_QUEUE_WAIT_SECONDS,
)
from model import EmbeddingModel

INTERACTIVE = "interactive"
BULK = "bulk"
LANES = (INTERACTIVE, BULK)

# Weight of the newest batch in the running estimate of batch inference time.
INFERENCE_EWMA_ALPHA = 0.2


@dataclass
class BatchItem:
    text: str
    future: asyncio.Future
    enqueued_at: float
    deadline: float | None = None  # time.monotonic() value; None = no deadline
    lane: str = INTERACTIVE


def drop_expired(item: BatchItem, stage: str, expected_seconds: float | None = None) -> bool:
    """Fail the item's caller if its deadline passed, or (with an estimate)
    can't be met by work taking expected_seconds. True if it was dropped."""
    if expired(item.deadline):
        pass
    elif will_miss(item.deadline, expected_seconds):
        stage = "too_late"
    else:
        return False
    DEADLINE_DROPPED_TOTAL.labels(lane=item.lane, stage=stage).inc()
    if not item.future.done():
        item.future.set_exception(DeadlineExceeded())
    return True


def pick_lane(
    interactive_waiting: bool, bulk_waiting: bool, interactive_streak: int, bulk_every: int
) -> str | None:
    """Which lane the next batch comes from; None if both are empty.

    interactive_streak counts interactive batches in a row taken while bulk
    was waiting. Once it reaches bulk_every - 1, bulk gets the next batch."""
    if interactive_waiting and bulk_waiting:
        return BULK if interactive_streak >= bulk_every - 1 else INTERACTIVE
    if interactive_waiting:
        return INTERACTIVE
    if bulk_waiting:
        return BULK
    return None


class DynamicBatcher:
    def __init__(
        self,
        model: EmbeddingModel,
        max_batch_size: int = 16,
        max_wait_ms: int = 10,
        bulk_every: int = 4,
        policy: str = "fixed",
        table: BatchTable | None = None,
    ):
        self.model = model
        self.max_batch_size = max_batch_size
        self.max_wait_seconds = max_wait_ms / 1000.0
        self.bulk_every = max(1, bulk_every)
        # "fixed": wait up to max_wait for every batch; "adaptive": wait only
        # as long as more items are likely and deadlines allow (batch_policy).
        if policy not in ("fixed", "adaptive"):
            raise ValueError(f"unknown batch policy {policy!r}")
        if policy == "adaptive" and table is None:
            raise ValueError("the adaptive policy needs a batch table")
        self.policy = policy
        self.table = table
        self.rates = {lane: ArrivalRate() for lane in LANES}
        self.utilization = Utilization()

        self.queues: dict[str, deque[BatchItem]] = {lane: deque() for lane in LANES}
        self._arrived = asyncio.Event()
        self._interactive_streak = 0
        self._task: asyncio.Task | None = None
        # Running estimate of one batch's inference time, in seconds. None
        # until the first batch, so nothing is dropped on a guess.
        self.expected_inference_seconds: float | None = None

    def qsize(self) -> int:
        return sum(len(q) for q in self.queues.values())

    def _report_depth(self) -> None:
        INFERENCE_QUEUE_DEPTH.set(self.qsize())
        for lane, queue in self.queues.items():
            LANE_QUEUE_DEPTH.labels(lane=lane).set(len(queue))

    async def start(self):
        if self._task is None:
            self._task = asyncio.create_task(self._batch_loop())

    async def stop(self):
        if self._task is not None:
            self._task.cancel()

            try:
                await self._task
            except asyncio.CancelledError:
                pass

            self._task = None

    async def infer(
        self, text: str, deadline: float | None = None, lane: str = INTERACTIVE
    ) -> dict:
        if lane not in self.queues:
            raise ValueError(f"unknown lane {lane!r}")

        item = BatchItem(
            text=text,
            future=asyncio.get_running_loop().create_future(),
            enqueued_at=time.perf_counter(),
            deadline=deadline,
            lane=lane,
        )

        if drop_expired(item, "arrival"):
            return await item.future  # raises DeadlineExceeded

        self.queues[lane].append(item)
        self.rates[lane].record()
        self._arrived.set()
        self._report_depth()

        return await item.future

    async def _wait_for_arrival(self, timeout: float | None) -> bool:
        """Wait until something is queued; False on timeout."""
        self._arrived.clear()
        try:
            await asyncio.wait_for(self._arrived.wait(), timeout)
        except TimeoutError:
            return False
        return True

    def _next_lane(self) -> str | None:
        lane = pick_lane(
            bool(self.queues[INTERACTIVE]),
            bool(self.queues[BULK]),
            self._interactive_streak,
            self.bulk_every,
        )
        if lane == INTERACTIVE and self.queues[BULK]:
            self._interactive_streak += 1
        elif lane == BULK:
            self._interactive_streak = 0
        return lane

    def _adaptive_wait(self, lane: str, batch: list[BatchItem]) -> float:
        assert self.table is not None
        deadlines = [item.deadline for item in batch if item.deadline is not None]
        return adaptive_wait(
            now=time.monotonic(),
            batch_size=len(batch),
            earliest_deadline=min(deadlines) if deadlines else None,
            arrival_rate=self.rates[lane].per_second(),
            max_wait=self.max_wait_seconds,
            max_batch=self.max_batch_size,
            table=self.table,
            utilization=self.utilization.share(),
        )

    async def _batch_loop(self):
        while True:
            lane = self._next_lane()
            if lane is None:
                await self._wait_for_arrival(None)
                continue

            queue = self.queues[lane]
            batch: list[BatchItem] = []
            started = time.monotonic()
            window_ends = started + self.max_wait_seconds
            chosen: float | None = None

            while len(batch) < self.max_batch_size:
                if queue:
                    item = queue.popleft()
                    # An expired item never takes a place in a batch.
                    if not drop_expired(item, "queue"):
                        batch.append(item)
                    continue
                if not batch:
                    break  # everything taken was expired
                # A bulk batch stops filling as soon as interactive work waits.
                if lane == BULK and self.queues[INTERACTIVE]:
                    break
                remaining = window_ends - time.monotonic()
                if self.policy == "adaptive":
                    remaining = min(remaining, self._adaptive_wait(lane, batch))
                    if chosen is None:
                        chosen = max(0.0, remaining)
                if remaining <= 0 or not await self._wait_for_arrival(remaining):
                    break

            if chosen is not None:
                model_name = getattr(getattr(self.model, "entry", None), "name", "unknown")
                BATCH_WAIT_CHOSEN_SECONDS.labels(model=model_name).observe(chosen)

            self._report_depth()

            # Items can expire during the batching wait, or have too little
            # time left for a batch to finish: don't compute answers nobody
            # will wait for (M1 Problem 12). Skipping only helps when other
            # requests are waiting for the worker. With empty queues the
            # batch runs anyway: that costs nothing else, and it refreshes
            # the estimate, which could otherwise stay too high and drop
            # every request forever (M1 Problem 14).
            expected = self.expected_inference_seconds if self.qsize() else None
            batch = [item for item in batch if not drop_expired(item, "queue", expected)]
            if batch:
                await self._process_batch(batch, lane)

    async def _process_batch(self, batch: list[BatchItem], lane: str = INTERACTIVE):
        texts = [item.text for item in batch]
        model_name = getattr(getattr(self.model, "entry", None), "name", "unknown")

        start = time.perf_counter()

        try:
            embeddings = await asyncio.to_thread(self.model.encode, texts)

            inference_seconds = time.perf_counter() - start
            inference_ms = inference_seconds * 1000
            ended = time.monotonic()
            self.utilization.record(ended - inference_seconds, ended)

            self.expected_inference_seconds = ewma(
                self.expected_inference_seconds, inference_seconds, INFERENCE_EWMA_ALPHA
            )

            INFERENCE_DURATION_SECONDS.observe(inference_seconds)
            INFERENCE_BATCH_SIZE.observe(len(batch))
            LANE_BATCH_SIZE.labels(model=model_name, lane=lane).observe(len(batch))
            INFERENCE_REQUESTS_TOTAL.inc(len(batch))

            for index, item in enumerate(batch):
                queue_wait_seconds = start - item.enqueued_at

                INFERENCE_BATCH_WAIT_SECONDS.observe(queue_wait_seconds)
                LANE_QUEUE_WAIT_SECONDS.labels(lane=lane, model=model_name).observe(
                    queue_wait_seconds
                )

                result = {
                    "embedding": embeddings[index].tolist(),
                    "batch_size": len(batch),
                    "inference_ms": round(inference_ms, 3),
                    "queue_wait_ms": round(queue_wait_seconds * 1000, 3),
                }

                if not item.future.done():
                    item.future.set_result(result)

        except Exception as exc:
            for item in batch:
                if not item.future.done():
                    item.future.set_exception(exc)

        finally:
            self._report_depth()
