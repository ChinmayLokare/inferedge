import asyncio
import time
from dataclasses import dataclass

from metrics import (
    INFERENCE_BATCH_SIZE,
    INFERENCE_BATCH_WAIT_SECONDS,
    INFERENCE_DURATION_SECONDS,
    INFERENCE_QUEUE_DEPTH,
    INFERENCE_REQUESTS_TOTAL,
)
from model import EmbeddingModel


@dataclass
class BatchItem:
    text: str
    future: asyncio.Future
    enqueued_at: float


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

    async def start(self):
        if self._task is None:
            self._task = asyncio.create_task(
                self._batch_loop()
            )

    async def stop(self):
        if self._task is not None:
            self._task.cancel()

            try:
                await self._task
            except asyncio.CancelledError:
                pass

            self._task = None

    async def infer(self, text: str) -> dict:
        loop = asyncio.get_running_loop()

        future = loop.create_future()

        item = BatchItem(
            text=text,
            future=future,
            enqueued_at=time.perf_counter(),
        )

        await self.queue.put(item)

        INFERENCE_QUEUE_DEPTH.set(
            self.queue.qsize()
        )

        return await future

    async def _batch_loop(self):
        while True:
            first_item = await self.queue.get()

            INFERENCE_QUEUE_DEPTH.set(
                self.queue.qsize()
            )

            batch = [first_item]

            deadline = (
                time.perf_counter()
                + self.max_wait_seconds
            )

            while len(batch) < self.max_batch_size:
                remaining = (
                    deadline
                    - time.perf_counter()
                )

                if remaining <= 0:
                    break

                try:
                    item = await asyncio.wait_for(
                        self.queue.get(),
                        timeout=remaining,
                    )

                    batch.append(item)

                    INFERENCE_QUEUE_DEPTH.set(
                        self.queue.qsize()
                    )

                except asyncio.TimeoutError:
                    break

            await self._process_batch(batch)

    async def _process_batch(
        self,
        batch: list[BatchItem],
    ):
        texts = [
            item.text
            for item in batch
        ]

        start = time.perf_counter()

        try:
            embeddings = await asyncio.to_thread(
                self.model.encode,
                texts,
            )

            inference_seconds = (
                time.perf_counter()
                - start
            )

            inference_ms = (
                inference_seconds
                * 1000
            )

            INFERENCE_DURATION_SECONDS.observe(
                inference_seconds
            )

            INFERENCE_BATCH_SIZE.observe(
                len(batch)
            )

            INFERENCE_REQUESTS_TOTAL.inc(
                len(batch)
            )

            for index, item in enumerate(batch):
                queue_wait_seconds = (
                    start
                    - item.enqueued_at
                )

                INFERENCE_BATCH_WAIT_SECONDS.observe(
                    queue_wait_seconds
                )

                result = {
                    "embedding": (
                        embeddings[index].tolist()
                    ),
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
                    item.future.set_result(
                        result
                    )

        except Exception as exc:
            for item in batch:
                if not item.future.done():
                    item.future.set_exception(
                        exc
                    )

        finally:
            INFERENCE_QUEUE_DEPTH.set(
                self.queue.qsize()
            )