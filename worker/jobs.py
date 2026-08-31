import asyncio
import json
import os

import redis.asyncio as redis

from model import EmbeddingModel


class JobProcessor:
    def __init__(self, model: EmbeddingModel):
        self.model = model

        redis_url = os.getenv(
            "REDIS_URL",
            "redis://localhost:6379",
        )

        self.redis = redis.from_url(
            redis_url,
            decode_responses=True,
            socket_timeout=None,
        )

        self._task: asyncio.Task | None = None

    async def start(self):
        if self._task is None:
            self._task = asyncio.create_task(
                self._job_loop()
            )

            self._task.add_done_callback(
                self._task_done
            )

    async def stop(self):
        if self._task is not None:
            self._task.cancel()

            try:
                await self._task
            except asyncio.CancelledError:
                pass

            self._task = None

        await self.redis.aclose()

    def _task_done(self, task: asyncio.Task):
        if task.cancelled():
            print(
                "Job processor task was cancelled",
                flush=True,
            )
            return

        exception = task.exception()

        if exception is not None:
            print(
                f"JOB PROCESSOR CRASHED: "
                f"{type(exception).__name__}: {exception}",
                flush=True,
            )
        else:
            print(
                "JOB PROCESSOR EXITED WITHOUT ERROR",
                flush=True,
            )

    async def _job_loop(self):
        print(
            "Job processor waiting on Redis queue",
            flush=True,
        )

        while True:
            try:
                item = await self.redis.blpop(
                    "jobs:queue",
                    timeout=0,
                )

                if item is None:
                    continue

                _, payload = item

                print(
                    f"Dequeued job: {payload}",
                    flush=True,
                )

                job = json.loads(payload)

                job_id = job["job_id"]
                text = job["text"]

                await self._process_job(
                    job_id,
                    text,
                )

            except asyncio.CancelledError:
                raise

            except Exception as exc:
                print(
                    f"Job processor error: "
                    f"{type(exc).__name__}: {exc}",
                    flush=True,
                )

                await asyncio.sleep(1)

    async def _process_job(
        self,
        job_id: str,
        text: str,
    ):
        job_key = f"job:{job_id}"

        try:
            print(
                f"Processing job: {job_id}",
                flush=True,
            )

            await self.redis.hset(
                job_key,
                mapping={
                    "status": "running",
                },
            )

            embeddings = await asyncio.to_thread(
                self.model.encode,
                [text],
            )

            result = {
                "embedding": embeddings[0].tolist(),
            }

            await self.redis.hset(
                job_key,
                mapping={
                    "status": "completed",
                    "result": json.dumps(result),
                    "error": "",
                },
            )

            await self.redis.expire(
                job_key,
                3600,
            )

            print(
                f"Job completed: {job_id}",
                flush=True,
            )

        except Exception as exc:
            print(
                f"Job failed: {job_id}: "
                f"{type(exc).__name__}: {exc}",
                flush=True,
            )

            try:
                await self.redis.hset(
                    job_key,
                    mapping={
                        "status": "failed",
                        "error": str(exc),
                    },
                )

                await self.redis.expire(
                    job_key,
                    3600,
                )

            except Exception as redis_exc:
                print(
                    f"Failed to store job failure: "
                    f"{type(redis_exc).__name__}: "
                    f"{redis_exc}",
                    flush=True,
                )