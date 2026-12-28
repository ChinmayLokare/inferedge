"""HTTP tests for the worker. TestClient is used without its context manager,
so the startup hook (which loads the real model) does not run; the test sets
the module globals directly instead."""

import pytest
from fastapi.testclient import TestClient

import main
from tests.conftest import FakeModel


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
    assert all(r["batch_size"] == 1 and r["queue_wait_ms"] == 0.0 for r in results)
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


def test_healthz_reports_state(client):
    body = client.get("/healthz").json()

    assert body["status"] == "ok"
    assert body["model_loaded"] is True
    assert body["batching_enabled"] is False


class FakeJobProcessor:
    """Records start/stop instead of talking to Redis."""

    instances: list["FakeJobProcessor"] = []

    def __init__(self, model):
        self.model = model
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
