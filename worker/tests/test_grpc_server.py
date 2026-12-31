"""The worker's gRPC server, in process, with a fake inference function."""

import time

import grpc
import pytest

import worker_pb2
import worker_pb2_grpc
from deadline import DeadlineExceeded
from grpc_server import WorkerService, server_options
from tests.conftest import FAKE_ENTRY, FAKE_RERANK_ENTRY


class Recorder:
    def __init__(self, fail: Exception | None = None):
        self.calls: list[tuple[list[str], float | None, str]] = []
        self.fail = fail

    async def __call__(self, texts, deadline, lane):
        self.calls.append((texts, deadline, lane))
        if self.fail:
            raise self.fail
        return [
            {
                "embedding": [float(len(t)), 0.5],
                "batch_size": len(texts),
                "inference_ms": 1.5,
                "queue_wait_ms": 0.25,
            }
            for t in texts
        ]


async def serve(infer, entry: object | None = FAKE_ENTRY):
    server = grpc.aio.server()
    worker_pb2_grpc.add_WorkerServicer_to_server(WorkerService(infer, lambda: entry), server)
    port = server.add_insecure_port("127.0.0.1:0")
    await server.start()
    channel = grpc.aio.insecure_channel(f"127.0.0.1:{port}")
    return server, channel, worker_pb2_grpc.WorkerStub(channel)


async def test_infer_returns_float32_embeddings_and_model_info():
    rec = Recorder()
    server, channel, stub = await serve(rec)
    try:
        before = time.monotonic()
        reply = await stub.Infer(
            worker_pb2.InferRequest(texts=[" pump ", "fan"], lane="bulk"), timeout=2.0
        )
    finally:
        await channel.close()
        await server.stop(None)

    assert [list(r.embedding) for r in reply.results] == [[4.0, 0.5], [3.0, 0.5]]
    assert (reply.model, reply.model_version, reply.normalization) == (
        "fake-model",
        "2000-01-01",
        "lowercase_collapse_whitespace",
    )
    [(texts, deadline, lane)] = rec.calls
    assert texts == ["pump", "fan"] and lane == "bulk"
    assert deadline is not None and 1.0 < deadline - before <= 2.1  # the client's timeout


@pytest.mark.parametrize(
    ("request_kwargs", "code"),
    [
        ({"texts": ["pump", "  "]}, grpc.StatusCode.INVALID_ARGUMENT),
        ({"texts": []}, grpc.StatusCode.INVALID_ARGUMENT),
        ({"texts": ["pump"], "lane": "vip"}, grpc.StatusCode.INVALID_ARGUMENT),
    ],
)
async def test_bad_requests(request_kwargs, code):
    rec = Recorder()
    server, channel, stub = await serve(rec)
    try:
        with pytest.raises(grpc.aio.AioRpcError) as err:
            await stub.Infer(worker_pb2.InferRequest(**request_kwargs), timeout=2.0)
    finally:
        await channel.close()
        await server.stop(None)
    assert err.value.code() == code
    assert rec.calls == []


async def test_dropped_for_deadline_is_deadline_exceeded():
    server, channel, stub = await serve(Recorder(fail=DeadlineExceeded()))
    try:
        with pytest.raises(grpc.aio.AioRpcError) as err:
            await stub.Infer(worker_pb2.InferRequest(texts=["pump"]), timeout=2.0)
    finally:
        await channel.close()
        await server.stop(None)
    assert err.value.code() == grpc.StatusCode.DEADLINE_EXCEEDED


async def test_model_not_ready_is_unavailable():
    server, channel, stub = await serve(Recorder(), entry=None)
    try:
        with pytest.raises(grpc.aio.AioRpcError) as err:
            await stub.Infer(worker_pb2.InferRequest(texts=["pump"]), timeout=2.0)
    finally:
        await channel.close()
        await server.stop(None)
    assert err.value.code() == grpc.StatusCode.UNAVAILABLE


async def test_no_client_deadline_means_none():
    rec = Recorder()
    server, channel, stub = await serve(rec)
    try:
        await stub.Infer(worker_pb2.InferRequest(texts=["pump"]))
    finally:
        await channel.close()
        await server.stop(None)
    assert rec.calls[0][1] is None


async def fake_rerank(query, passages, deadline):
    words = set(query.split())
    return {
        "scores": [float(len(words & set(p.split()))) for p in passages],
        "inference_ms": 2.0,
        "queue_wait_ms": 0.5,
    }


async def test_rerank_over_grpc():
    server = grpc.aio.server()
    worker_pb2_grpc.add_WorkerServicer_to_server(
        WorkerService(Recorder(), lambda: FAKE_ENTRY, fake_rerank, lambda: FAKE_RERANK_ENTRY),
        server,
    )
    port = server.add_insecure_port("127.0.0.1:0")
    await server.start()
    channel = grpc.aio.insecure_channel(f"127.0.0.1:{port}")
    try:
        reply = await worker_pb2_grpc.WorkerStub(channel).Rerank(
            worker_pb2.RerankRequest(
                query="pump pressure", passages=["fan", "pump pressure", "pump"]
            ),
            timeout=2.0,
        )
        with pytest.raises(grpc.aio.AioRpcError) as err:
            await worker_pb2_grpc.WorkerStub(channel).Rerank(
                worker_pb2.RerankRequest(query="q", passages=[" "])
            )
    finally:
        await channel.close()
        await server.stop(None)
    assert list(reply.scores) == [0.0, 2.0, 1.0]
    assert reply.model == "fake-reranker"
    assert err.value.code() == grpc.StatusCode.INVALID_ARGUMENT


@pytest.mark.parametrize(
    ("max_age_ms", "want"),
    [
        (30000, {"grpc.max_connection_age_ms": 30000, "grpc.max_connection_age_grace_ms": 5000}),
        (0, {}),
        (-1, {}),
    ],
)
def test_server_options_set_connection_age(max_age_ms, want):
    assert dict(server_options(max_age_ms)) == want
