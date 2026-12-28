import asyncio
import time
from dataclasses import dataclass

from deadline import DeadlineExceeded, ewma, expired, will_miss

from metrics import (
    DEADLINE_DROPPED_TOTAL,
    INFERENCE_BATCH_SIZE,
    INFERENCE_BATCH_WAIT_SECONDS,
    INFERENCE_DURATION_SECONDS,
    INFERENCE_QUEUE_DEPTH,
    INFERENCE_REQUESTS_TOTAL,
)
from model import EmbeddingModel

LANE = "interactive"  # one lane until M1 step 7

# Weight of the newest batch in the running estimate of batch inference time.
INFERENCE_EWMA_ALPHA = 0.2


@dataclass
class BatchItem:
    text: str
    future: asyncio.Future
    enqueued_at: float
    deadline: float | None = None  # time.monotonic() value; None = no deadline


def drop_expired(item: BatchItem, stage: str, expected_seconds: float | None = None) -> bool:
    """Fail the item's caller if its deadline passed, or (with an estimate)
    can't be met by work taking expected_seconds. True if it was dropped."""
    if expired(item.deadline):
        pass
    elif will_miss(item.deadline, expected_seconds):
        stage = "too_late"
    else:
        return False
    DEADLINE_DROPPED_TOTAL.labels(lane=LANE, stage=stage).inc()
    if not item.future.done():
        item.future.set_exception(DeadlineExceeded())
    return True


class DynamicBatcher:
    def __init__(
        self,
        model: EmbeddingModel,
        max_batch_size: int = 16,
        max_wait_ms: int = 10,
    ):
        self.model = model
        self.max_batch_size = max_batch_size
        self.max_wait_seconds = max_wait_ms / 1000.0

        self.queue: asyncio.Queue[BatchItem] = asyncio.Queue()
        self._task: asyncio.Task | None = None
        # Running estimate of one batch's inference time, in seconds. None
        # until the first batch, so nothing is dropped on a guess.
        self.expected_inference_seconds: float | None = None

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

    async def infer(self, text: str, deadline: float | None = None) -> dict:
        loop = asyncio.get_running_loop()

        future = loop.create_future()

        item = BatchItem(
            text=text,
            future=future,
            enqueued_at=time.perf_counter(),
            deadline=deadline,
        )

        if drop_expired(item, "arrival"):
            return await future  # raises DeadlineExceeded

        await self.queue.put(item)

        INFERENCE_QUEUE_DEPTH.set(self.queue.qsize())

        return await future

    async def _batch_loop(self):
        while True:
            first_item = await self.queue.get()

            INFERENCE_QUEUE_DEPTH.set(self.queue.qsize())

            # An expired item never starts a batch or takes a place in one.
            if drop_expired(first_item, "queue"):
                continue

            batch = [first_item]

            deadline = time.perf_counter() + self.max_wait_seconds

            while len(batch) < self.max_batch_size:
                remaining = deadline - time.perf_counter()

                if remaining <= 0:
                    break

                try:
                    item = await asyncio.wait_for(
                        self.queue.get(),
                        timeout=remaining,
                    )

                    INFERENCE_QUEUE_DEPTH.set(self.queue.qsize())

                    if not drop_expired(item, "queue"):
                        batch.append(item)

                except TimeoutError:
                    break

            # Items can expire during the batching wait, or have too little
            # time left for a batch to finish: don't compute answers nobody
            # will wait for (M1 Problem 12). Skipping only helps when other
            # requests are waiting for the worker. With an empty queue the
            # batch runs anyway: that costs nothing else, and it refreshes
            # the estimate, which could otherwise stay too high and drop
            # every request forever (M1 Problem 14).
            expected = None if self.queue.empty() else self.expected_inference_seconds
            batch = [item for item in batch if not drop_expired(item, "queue", expected)]
            if batch:
                await self._process_batch(batch)

    async def _process_batch(
        self,
        batch: list[BatchItem],
    ):
        texts = [item.text for item in batch]

        start = time.perf_counter()

        try:
            embeddings = await asyncio.to_thread(
                self.model.encode,
                texts,
            )

            inference_seconds = time.perf_counter() - start

            inference_ms = inference_seconds * 1000

            self.expected_inference_seconds = ewma(
                self.expected_inference_seconds, inference_seconds, INFERENCE_EWMA_ALPHA
            )

            INFERENCE_DURATION_SECONDS.observe(inference_seconds)

            INFERENCE_BATCH_SIZE.observe(len(batch))

            INFERENCE_REQUESTS_TOTAL.inc(len(batch))

            for index, item in enumerate(batch):
                queue_wait_seconds = start - item.enqueued_at

                INFERENCE_BATCH_WAIT_SECONDS.observe(queue_wait_seconds)

                result = {
                    "embedding": (embeddings[index].tolist()),
                    "batch_size": len(batch),
                    "inference_ms": round(
                        inference_ms,
                        3,
                    ),
                    "queue_wait_ms": round(
                        queue_wait_seconds * 1000,
                        3,
                    ),
                }

                if not item.future.done():
                    item.future.set_result(result)

        except Exception as exc:
            for item in batch:
                if not item.future.done():
                    item.future.set_exception(exc)

        finally:
            INFERENCE_QUEUE_DEPTH.set(self.queue.qsize())
