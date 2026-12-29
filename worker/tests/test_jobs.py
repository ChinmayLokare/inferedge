"""Jobs on Redis Streams, with fakeredis and the fake model (no real Redis)."""

import asyncio
import json
from typing import Any, cast

import fakeredis
import pytest

from batcher import BULK
from jobs import DEAD_STREAM, GROUP, STREAM, JobProcessor, job_key, seconds_since
from tests.conftest import FakeModel


@pytest.fixture
def server():
    return fakeredis.FakeServer()


def make_processor(server, model, consumer="w1", **kwargs) -> JobProcessor:
    client = fakeredis.FakeAsyncRedis(server=server, decode_responses=True)
    return JobProcessor(model, redis_client=client, consumer=consumer, **kwargs)


async def enqueue(processor: JobProcessor, job_id: str, texts: list[str]) -> None:
    """What gateway/jobs.go writes for a new job."""
    r = processor.redis
    await r.set(f"jobs:payload:{job_id}", json.dumps(texts), ex=3600)
    await r.hset(job_key(job_id), mapping={"status": "queued", "attempts": 0})
    await r.xadd(
        STREAM, {"job_id": job_id, "model": "fake-model", "payload_key": f"jobs:payload:{job_id}"}
    )


async def pending(processor: JobProcessor) -> int:
    return (await processor.redis.xpending(STREAM, GROUP))["pending"]


async def test_job_completes_and_is_acknowledged(server):
    p = make_processor(server, FakeModel())
    await p.ensure_group()
    await enqueue(p, "job1", ["pump", "fan"])

    assert await p.read_once() == 1

    job = await p.redis.hgetall(job_key("job1"))
    assert job["status"] == "completed"
    assert job["attempts"] == "1"
    assert json.loads(job["result"])["embeddings"] == [[4.0] * 3, [3.0] * 3]
    assert await pending(p) == 0
    assert 0 < await p.redis.ttl(job_key("job1")) <= 24 * 3600


async def test_job_of_a_crashed_worker_is_reclaimed_and_completed(server):
    crashed = make_processor(server, FakeModel(), consumer="crashed")
    await crashed.ensure_group()
    await enqueue(crashed, "job2", ["pump"])
    # The crashed worker took the message and died before acknowledging it.
    await crashed.redis.xreadgroup(GROUP, "crashed", {STREAM: ">"}, count=1)
    assert await pending(crashed) == 1

    model = FakeModel()
    survivor = make_processor(server, model, consumer="survivor", claim_idle_ms=1)
    await asyncio.sleep(0.01)

    assert await survivor.reap_once() == 1
    assert (await survivor.redis.hgetall(job_key("job2")))["status"] == "completed"
    assert await pending(survivor) == 0
    assert model.batches == [["pump"]]


async def test_duplicate_delivery_computes_once(server):
    model = FakeModel()
    p = make_processor(server, model)
    await p.ensure_group()
    await enqueue(p, "job3", ["pump"])
    reply = cast(list[Any], await p.redis.xreadgroup(GROUP, "w1", {STREAM: ">"}, count=1))
    [[_, [(message_id, fields)]]] = reply

    assert await p.handle(message_id, fields) == "completed"
    assert await p.handle(message_id, fields) == "completed"

    assert model.batches == [["pump"]]  # the second delivery found it completed


async def test_failing_job_is_retried_then_buried(server):
    p = make_processor(server, FakeModel(fail=True), claim_idle_ms=1, max_attempts=2)
    await p.ensure_group()
    await enqueue(p, "job4", ["pump"])

    await p.read_once()  # attempt 1 fails; left pending for a retry
    job = await p.redis.hgetall(job_key("job4"))
    assert job["status"] == "failed" and "fake model failure" in str(job["error"])
    assert await pending(p) == 1

    await asyncio.sleep(0.01)
    await p.reap_once()  # attempt 2 fails: max reached

    job = await p.redis.hgetall(job_key("job4"))
    assert job["status"] == "dead"
    assert await pending(p) == 0
    [(_, dead)] = cast(list[Any], await p.redis.xrange(DEAD_STREAM))
    assert dead["job_id"] == "job4"


async def test_missing_payload_is_buried(server):
    p = make_processor(server, FakeModel())
    await p.ensure_group()
    await enqueue(p, "job5", ["pump"])
    await p.redis.delete("jobs:payload:job5")

    await p.read_once()

    assert (await p.redis.hgetall(job_key("job5")))["status"] == "dead"
    assert await pending(p) == 0


async def test_group_creation_is_idempotent(server):
    p = make_processor(server, FakeModel())
    await p.ensure_group()
    await p.ensure_group()  # BUSYGROUP is not an error


class RecordingBatcher:
    def __init__(self):
        self.calls: list[tuple[str, str]] = []

    async def infer(self, text, deadline=None, lane="interactive"):
        self.calls.append((text, lane))
        return {"embedding": [float(len(text))]}


async def test_jobs_go_through_the_batcher_in_the_bulk_lane(server):
    batcher = RecordingBatcher()
    model = FakeModel()
    p = make_processor(server, model, batcher=batcher)
    await p.ensure_group()
    await enqueue(p, "job6", ["pump", "fan"])

    await p.read_once()

    assert batcher.calls == [("pump", BULK), ("fan", BULK)]
    assert model.batches == []  # nothing bypassed the batcher
    result = json.loads((await p.redis.hgetall(job_key("job6")))["result"])
    assert result["embeddings"] == [[4.0], [3.0]]


def test_seconds_since():
    from datetime import UTC, datetime

    now = datetime(2026, 12, 29, 12, 0, 30, tzinfo=UTC)
    assert seconds_since("2026-12-29T12:00:00Z", now) == 30
    assert seconds_since("2026-12-29T12:00:00+00:00", now) == 30
    assert seconds_since(None, now) is None
    assert seconds_since("yesterday", now) is None
