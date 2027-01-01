"""HTTP tests for the worker. TestClient is used without its context manager,
so the startup hook (which loads the real model) does not run; the test sets
the module globals directly instead."""

import time

import pytest
from fastapi.testclient import TestClient

import main
from tests.conftest import FakeModel, FakeReranker


@pytest.fixture
def client(monkeypatch, fake_model):
    monkeypatch.setattr(main, "model", fake_model)
    monkeypatch.setattr(main, "batching_enabled", False)
    monkeypatch.setattr(main, "batcher", None)
    return TestClient(main.app)


def test_infer_without_batching_returns_one_result_per_text(client, fake_model):
    response = client.post("/infer", json={"texts": ["pump", "fan"]})

    assert response.status_code == 200
    results = response.json()["results"]
    assert [r["embedding"][0] for r in results] == [4.0, 3.0]
    # queue_wait_ms is the wait for an encode slot (M2 Problem 3): small, never negative.
    assert all(r["batch_size"] == 1 and r["queue_wait_ms"] >= 0 for r in results)
    assert fake_model.batches == [["pump", "fan"]]


def test_infer_reports_the_model_that_served_it(client):
    body = client.post("/infer", json={"texts": ["pump"]}).json()

    assert body["model"] == "fake-model"
    assert body["model_version"] == "2000-01-01"
    assert body["normalization"] == "lowercase_collapse_whitespace"


@pytest.mark.parametrize(
    ("body", "status"),
    [
        ({"texts": []}, 422),  # schema: at least one item
        ({}, 422),  # schema: texts required
        ({"texts": ["  ", ""]}, 400),  # only blank texts
        ({"texts": ["pump", " "]}, 400),  # one blank text among others
        ({"texts": ["pump"], "lane": "vip"}, 422),  # unknown lane
    ],
)
def test_infer_rejects_bad_input(client, body, status):
    assert client.post("/infer", json=body).status_code == status


def test_infer_strips_texts(client, fake_model):
    response = client.post("/infer", json={"texts": ["  pump  ", "fan"]})

    assert response.status_code == 200
    assert fake_model.batches == [["pump", "fan"]]


def test_infer_rejects_blank_texts_without_calling_the_model(client, fake_model):
    response = client.post("/infer", json={"texts": ["pump", "   ", "fan"]})

    assert response.status_code == 400
    assert "[1]" in response.json()["detail"]
    assert fake_model.batches == []


def test_infer_returns_503_before_model_loads(monkeypatch):
    monkeypatch.setattr(main, "model", None)

    assert TestClient(main.app).post("/infer", json={"texts": ["x"]}).status_code == 503


def test_infer_returns_503_when_batching_on_but_batcher_missing(monkeypatch):
    monkeypatch.setattr(main, "model", FakeModel())
    monkeypatch.setattr(main, "batching_enabled", True)
    monkeypatch.setattr(main, "batcher", None)

    assert TestClient(main.app).post("/infer", json={"texts": ["x"]}).status_code == 503


def deadline_header(seconds_from_now: float) -> dict[str, str]:
    return {"X-Deadline-Unix-Ms": str(int((time.time() + seconds_from_now) * 1000))}


def test_infer_past_deadline_returns_503_without_inference(client, fake_model):
    # Batching off; the batcher's own tests cover the batching path.
    response = client.post("/infer", json={"texts": ["pump"]}, headers=deadline_header(-1))

    assert response.status_code == 503
    assert response.json()["detail"] == "deadline_exceeded"
    assert fake_model.batches == []


def test_infer_future_deadline_succeeds(client, fake_model):
    response = client.post("/infer", json={"texts": ["pump"]}, headers=deadline_header(5))

    assert response.status_code == 200
    assert fake_model.batches == [["pump"]]


def test_infer_bad_deadline_header_is_400(client):
    response = client.post(
        "/infer", json={"texts": ["pump"]}, headers={"X-Deadline-Unix-Ms": "soon"}
    )

    assert response.status_code == 400


def test_healthz_reports_state(client):
    body = client.get("/healthz").json()

    assert body["status"] == "ok"
    assert body["model_loaded"] is True
    assert body["batching_enabled"] is False


class FakeJobProcessor:
    """Records start/stop instead of talking to Redis."""

    instances: list["FakeJobProcessor"] = []

    def __init__(self, model, batcher=None):
        self.model = model
        self.batcher = batcher
        self.started = False
        self.stopped = False
        self._task = None
        FakeJobProcessor.instances.append(self)

    async def start(self):
        self.started = True

    async def stop(self):
        self.stopped = True


@pytest.mark.parametrize("batching", ["true", "false"])
def test_lifespan_starts_and_stops_everything(monkeypatch, batching):
    FakeJobProcessor.instances.clear()
    monkeypatch.setattr(main, "EmbeddingModel", FakeModel)
    monkeypatch.setattr(main, "RerankModel", FakeReranker)
    monkeypatch.setattr(main, "JobProcessor", FakeJobProcessor)
    monkeypatch.setenv("BATCHING_ENABLED", batching)
    monkeypatch.setenv("MAX_BATCH_SIZE", "4")
    monkeypatch.setenv("MAX_WAIT_MS", "5")

    with TestClient(main.app) as client:  # the context manager runs the lifespan
        health = client.get("/healthz").json()
        assert health["model_loaded"] is True
        assert health["batching_enabled"] is (batching == "true")
        assert health["batcher_running"] is (batching == "true")

        response = client.post("/infer", json={"texts": ["pump"]})
        assert response.status_code == 200
        assert response.json()["results"][0]["embedding"][0] == 4.0

    [processor] = FakeJobProcessor.instances
    assert processor.started and processor.stopped
    if batching == "true":
        assert main.batcher is not None and main.batcher._task is None  # stopped


def test_unbatched_encodes_are_capped(monkeypatch, fake_model):
    """At most WORKER_ENCODE_CONCURRENCY unbatched encodes run at once (M2 Problem 3)."""
    import asyncio
    import threading

    running = 0
    peak = 0
    lock = threading.Lock()
    original = fake_model.encode

    def slow_encode(texts):
        nonlocal running, peak
        with lock:
            running += 1
            peak = max(peak, running)
        time.sleep(0.05)
        with lock:
            running -= 1
        return original(texts)

    monkeypatch.setattr(fake_model, "encode", slow_encode)
    monkeypatch.setattr(main, "model", fake_model)
    monkeypatch.setattr(main, "batching_enabled", False)
    monkeypatch.setattr(main, "encode_slots", asyncio.Semaphore(2))

    async def run_many():
        return await asyncio.gather(*(main._infer_texts([f"t{i}"], None) for i in range(6)))

    results = asyncio.run(run_many())

    assert len(results) == 6
    assert peak == 2
    assert any(r[0]["queue_wait_ms"] > 0 for r in results)


@pytest.fixture
def rerank_client(monkeypatch):
    fake = FakeReranker()
    monkeypatch.setattr(main, "reranker", fake)
    return TestClient(main.app), fake


def test_rerank_scores_in_request_order(rerank_client):
    client, fake = rerank_client
    body = client.post(
        "/rerank",
        json={"query": "pump pressure", "passages": ["fan noise", "pump pressure low", " pump "]},
    ).json()

    assert body["scores"] == [0.0, 2.0, 1.0]
    assert body["model"] == "fake-reranker"
    assert fake.calls == [("pump pressure", ["fan noise", "pump pressure low", "pump"])]


@pytest.mark.parametrize(
    ("body", "status"),
    [
        ({"query": " ", "passages": ["a"]}, 400),
        ({"query": "q", "passages": ["a", " "]}, 400),
        ({"query": "q", "passages": []}, 422),
    ],
)
def test_rerank_rejects_bad_input(rerank_client, body, status):
    client, fake = rerank_client
    assert client.post("/rerank", json=body).status_code == status
    assert fake.calls == []


def test_rerank_past_deadline_is_503(rerank_client):
    client, fake = rerank_client
    response = client.post(
        "/rerank", json={"query": "q", "passages": ["a"]}, headers=deadline_header(-1)
    )
    assert response.status_code == 503 and response.json()["detail"] == "deadline_exceeded"
    assert fake.calls == []


def test_rerank_not_loaded_is_503(monkeypatch):
    monkeypatch.setattr(main, "reranker", None)
    assert (
        TestClient(main.app).post("/rerank", json={"query": "q", "passages": ["a"]}).status_code
        == 503
    )


def test_deadline_drop_series_exist_before_any_drop() -> None:
    """Every lane and stage is exported at 0 from the start (M3 Problem 6)."""
    from prometheus_client import REGISTRY

    import metrics  # noqa: F401  (creates the series on import)

    for lane in ("interactive", "bulk"):
        for stage in ("arrival", "queue", "too_late"):
            value = REGISTRY.get_sample_value(
                "inferedge_deadline_dropped_total", {"lane": lane, "stage": stage}
            )
            assert value is not None, (lane, stage)
