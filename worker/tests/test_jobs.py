import json

import fakeredis
import pytest

from jobs import JobProcessor
from tests.conftest import FakeModel


@pytest.fixture
def processor_factory():
    created: list[JobProcessor] = []

    def make(model: FakeModel) -> JobProcessor:
        processor = JobProcessor(model)  # type: ignore[arg-type]
        processor.redis = fakeredis.FakeAsyncRedis(decode_responses=True)
        created.append(processor)
        return processor

    return make


async def test_job_completes_with_embedding(processor_factory):
    processor = processor_factory(FakeModel())

    await processor._process_job("job1", "pump")

    job = await processor.redis.hgetall("job:job1")
    assert job["status"] == "completed"
    assert job["error"] == ""
    assert json.loads(job["result"])["embedding"] == [4.0, 4.0, 4.0]
    assert 0 < await processor.redis.ttl("job:job1") <= 3600


async def test_failed_job_records_error(processor_factory):
    processor = processor_factory(FakeModel(fail=True))

    await processor._process_job("job2", "pump")

    job = await processor.redis.hgetall("job:job2")
    assert job["status"] == "failed"
    assert "fake model failure" in job["error"]


async def test_jobs_bypass_the_batcher(processor_factory):
    """Documents a v1 gap (design doc section 5): jobs call model.encode
    directly instead of going through the batcher. M1 changes this test."""
    model = FakeModel()
    processor = processor_factory(model)

    await processor._process_job("job3", "pump")

    assert model.batches == [["pump"]]
