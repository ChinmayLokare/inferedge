"""Reliable async jobs on Redis Streams (design.md section 7.6).

Layout (written by the gateway, gateway/jobs.go):

    jobs:stream        stream; fields job_id, model, payload_key
    jobs:payload:{id}  JSON list of texts (TTL 24 h)
    job:{id}           hash: status, attempts, model, created_at, updated_at,
                       error, result (JSON {"embeddings": [...]})
    jobs:dead          stream of jobs that failed MAX_ATTEMPTS times
    consumer group     workers

Rules:
- A message is acknowledged (XACK) only after its result is written, so a
  worker that dies mid-job leaves it pending.
- A reaper takes over messages pending longer than JOB_CLAIM_IDLE_MS
  (XAUTOCLAIM): a dead worker's jobs, and failed attempts, which are
  retried this way after the idle time (the backoff).
- Results are keyed by job id and a completed job is never recomputed, so
  processing a message twice stores one result.
- Each attempt counts; at MAX_ATTEMPTS the job moves to jobs:dead.
- Jobs run through the batcher in the bulk lane, so they yield to
  interactive traffic instead of competing with it.
"""

import asyncio
import json
import os
import socket
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

import redis.asyncio as redis
from redis.exceptions import ResponseError

from batcher import BULK
from metrics import JOB_DURATION_SECONDS, JOBS_COMPLETED_TOTAL, JOBS_DEAD_TOTAL, JOBS_PENDING

STREAM = "jobs:stream"
DEAD_STREAM = "jobs:dead"
GROUP = "workers"
JOB_TTL_SECONDS = 24 * 3600

# Embeds texts for a job; given the texts, returns one embedding list each.
Embedder = Callable[[list[str]], Awaitable[list[list[float]]]]


def job_key(job_id: str) -> str:
    return f"job:{job_id}"


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def seconds_since(created_at: str | None, now: datetime | None = None) -> float | None:
    """Seconds since an RFC 3339 timestamp; None if missing or unreadable."""
    if not created_at:
        return None
    try:
        created = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
    except ValueError:
        return None
    return ((now or datetime.now(UTC)) - created).total_seconds()


class JobProcessor:
    def __init__(
        self,
        model,
        batcher=None,
        redis_client=None,
        consumer: str | None = None,
        claim_idle_ms: int | None = None,
        max_attempts: int | None = None,
        bulk_deadline_seconds: float | None = None,
    ):
        self.model = model
        self.batcher = batcher
        self.redis = redis_client or redis.from_url(
            os.getenv("REDIS_URL", "redis://localhost:6379"),
            decode_responses=True,
            socket_timeout=None,
        )
        # Unique per process, so a restarted worker is a new consumer and the
        # reaper hands it the old one's pending jobs.
        self.consumer = consumer or f"{socket.gethostname()}-{os.getpid()}-{time.time_ns()}"
        self.claim_idle_ms = claim_idle_ms or int(os.getenv("JOB_CLAIM_IDLE_MS", "30000"))
        self.max_attempts = max_attempts or int(os.getenv("JOB_MAX_ATTEMPTS", "3"))
        self.bulk_deadline_seconds = bulk_deadline_seconds or (
            int(os.getenv("BULK_DEFAULT_DEADLINE_MS", "30000")) / 1000
        )
        self._tasks: list[asyncio.Task] = []
        self._task: asyncio.Task | None = None  # the read loop, for /healthz

    # ---- lifecycle -------------------------------------------------------

    async def ensure_group(self) -> None:
        try:
            await self.redis.xgroup_create(STREAM, GROUP, id="0", mkstream=True)
        except ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise

    async def start(self):
        if self._task is None:
            await self.ensure_group()
            self._task = asyncio.create_task(self._read_loop())
            self._tasks = [self._task, asyncio.create_task(self._reaper_loop())]
            for task in self._tasks:
                task.add_done_callback(self._task_done)

    async def stop(self):
        for task in self._tasks:
            task.cancel()
        for task in self._tasks:
            try:
                await task
            except asyncio.CancelledError:
                pass
        self._tasks = []
        self._task = None
        await self.redis.aclose()

    def _task_done(self, task: asyncio.Task):
        if task.cancelled():
            return
        exception = task.exception()
        if exception is not None:
            print(f"JOB LOOP CRASHED: {type(exception).__name__}: {exception}", flush=True)

    # ---- loops -----------------------------------------------------------

    async def _read_loop(self):
        print(f"Job processor {self.consumer} reading {STREAM}", flush=True)
        while True:
            try:
                await self.read_once(block_ms=5000)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                print(f"Job read error: {type(exc).__name__}: {exc}", flush=True)
                await asyncio.sleep(1)

    async def _reaper_loop(self):
        interval = max(1.0, self.claim_idle_ms / 1000 / 2)
        while True:
            try:
                await asyncio.sleep(interval)
                await self.reap_once()
                JOBS_PENDING.set((await self.redis.xpending(STREAM, GROUP))["pending"])
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                print(f"Job reaper error: {type(exc).__name__}: {exc}", flush=True)

    async def read_once(self, block_ms: int | None = None) -> int:
        """Read and process new messages; returns how many were handled."""
        # redis-py types stream replies loosely; this is [[stream, [(id, fields)]]].
        response: list = await self.redis.xreadgroup(  # type: ignore[assignment]
            GROUP, self.consumer, {STREAM: ">"}, count=1, block=block_ms
        )
        handled = 0
        for _stream, messages in response or []:
            for message_id, fields in messages:
                await self.handle(message_id, fields)
                handled += 1
        return handled

    async def reap_once(self) -> int:
        """Take over messages idle longer than claim_idle_ms and process them."""
        _next, messages, *_ = await self.redis.xautoclaim(
            STREAM, GROUP, self.consumer, min_idle_time=self.claim_idle_ms, start_id="0-0", count=10
        )
        for message_id, fields in messages:
            print(f"Reclaimed job message {message_id}", flush=True)
            await self.handle(message_id, fields)
        return len(messages)

    # ---- one message -----------------------------------------------------

    async def handle(self, message_id: str, fields: dict) -> str:
        """Process one stream message; returns the job's resulting status.

        Leaves the message unacknowledged only when the attempt failed and
        retries remain, so the reaper retries it after the idle time."""
        job_id = fields.get("job_id", "")
        key = job_key(job_id)

        status = await self.redis.hget(key, "status")
        if status == "completed":  # already done (duplicate delivery)
            await self.redis.xack(STREAM, GROUP, message_id)
            return "completed"

        attempts = await self.redis.hincrby(key, "attempts", 1)
        if attempts > self.max_attempts:
            return await self._bury(message_id, job_id, f"failed {self.max_attempts} attempts")

        await self.redis.hset(key, mapping={"status": "running", "updated_at": now_iso()})

        raw = await self.redis.get(fields.get("payload_key", ""))
        if raw is None:
            return await self._bury(message_id, job_id, "payload missing or expired")

        try:
            embeddings = await self.embed(json.loads(raw))
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
            if attempts >= self.max_attempts:
                return await self._bury(message_id, job_id, error)
            await self.redis.hset(
                key, mapping={"status": "failed", "error": error, "updated_at": now_iso()}
            )
            print(f"Job {job_id} attempt {attempts} failed, will retry: {error}", flush=True)
            return "failed"

        # Write first, acknowledge second: a crash in between means the job
        # is delivered again and finds status completed.
        await self.redis.hset(
            key,
            mapping={
                "status": "completed",
                "result": json.dumps({"embeddings": embeddings}),
                "error": "",
                "updated_at": now_iso(),
            },
        )
        await self.redis.expire(key, JOB_TTL_SECONDS)
        await self.redis.xack(STREAM, GROUP, message_id)
        JOBS_COMPLETED_TOTAL.inc()
        created_at = await self.redis.hget(key, "created_at")
        took = seconds_since(str(created_at) if created_at is not None else None)
        if took is not None:
            JOB_DURATION_SECONDS.observe(took)
        return "completed"

    async def _bury(self, message_id: str, job_id: str, error: str) -> str:
        await self.redis.hset(
            job_key(job_id), mapping={"status": "dead", "error": error, "updated_at": now_iso()}
        )
        await self.redis.xadd(DEAD_STREAM, {"job_id": job_id, "error": error})
        await self.redis.xack(STREAM, GROUP, message_id)
        JOBS_DEAD_TOTAL.inc()
        JOB_DURATION_SECONDS.observe(float("inf"))  # never completed: always bad
        print(f"Job {job_id} is dead: {error}", flush=True)
        return "dead"

    async def embed(self, texts: list[str]) -> list[list[float]]:
        """Through the batcher in the bulk lane, or directly without batching."""
        if self.batcher is not None:
            deadline = time.monotonic() + self.bulk_deadline_seconds
            results = await asyncio.gather(
                *(self.batcher.infer(text, deadline, BULK) for text in texts)
            )
            return [result["embedding"] for result in results]
        embeddings = await asyncio.to_thread(self.model.encode, texts)
        return [row.tolist() for row in embeddings]
