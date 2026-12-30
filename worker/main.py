import asyncio
import os
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

import grpc
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import Response
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    generate_latest,
)
from pydantic import BaseModel, Field

import grpc_server as grpc_server_module
from batch_policy import BatchTable
from batcher import INTERACTIVE, DynamicBatcher
from deadline import DeadlineExceeded, expired, parse_deadline
from jobs import JobProcessor
from metrics import DEADLINE_DROPPED_TOTAL
from model import EmbeddingModel, RerankModel
from tracing import init_tracing, span

BATCH_TABLE_PATH = Path(__file__).resolve().parent.parent / "models" / "batch_table.yaml"


class InferenceRequest(BaseModel):
    texts: list[str] = Field(min_length=1)
    lane: Literal["interactive", "bulk"] = INTERACTIVE  # one of batcher.LANES


class SingleInferenceResult(BaseModel):
    embedding: list[float]
    batch_size: int
    inference_ms: float
    queue_wait_ms: float


class InferenceResponse(BaseModel):
    results: list[SingleInferenceResult]
    # The model that served the request. The gateway keys its cache on these.
    model: str
    model_version: str
    normalization: str


model: EmbeddingModel | None = None
reranker: RerankModel | None = None
batcher: DynamicBatcher | None = None
job_processor: JobProcessor | None = None
grpc_server: "grpc.aio.Server | None" = None

batching_enabled = True

# Without batching each request runs encode() in its own thread. More of them
# at once than the CPU limit allows only slows all of them down (M2 Problem 3),
# so at most WORKER_ENCODE_CONCURRENCY run at a time; the rest wait in order.
encode_slots = asyncio.Semaphore(int(os.getenv("WORKER_ENCODE_CONCURRENCY", "2")))


async def startup_event():
    global grpc_server
    global model
    global reranker
    global batcher
    global job_processor
    global batching_enabled

    model = EmbeddingModel()

    # The reranker (M2 step 6) is optional so a worker can serve embeddings only.
    if os.getenv("RERANK_ENABLED", "true").lower() == "true":
        reranker = RerankModel()
        await asyncio.to_thread(reranker.score, "warm up", ["warm up"])

    # The first inference after a start is slow (graph setup, allocations).
    # Pay for it here, not in the first request or the batch-time estimate.
    await asyncio.to_thread(model.encode, ["warm up"])

    batching_enabled = os.getenv("BATCHING_ENABLED", "true").lower() == "true"

    max_batch_size = int(os.getenv("MAX_BATCH_SIZE", "16"))

    # 0 = work-conserving: run each batch as soon as the worker is free (ADR-0011).
    max_wait_ms = int(os.getenv("MAX_WAIT_MS", "0"))

    # When both lanes have work, every BULK_EVERY_N-th batch comes from bulk.
    bulk_every = int(os.getenv("BULK_EVERY_N", "4"))

    # BATCH_POLICY: "fixed" (wait up to MAX_WAIT_MS) or "adaptive" (design
    # 7.4: wait only while more items are likely and deadlines allow, using
    # models/batch_table.yaml).
    policy = os.getenv("BATCH_POLICY", "fixed")
    table = None
    if policy == "adaptive":
        table = BatchTable.load(
            Path(os.getenv("BATCH_TABLE", str(BATCH_TABLE_PATH))), model.entry.name
        )

    if batching_enabled:
        batcher = DynamicBatcher(
            model=model,
            max_batch_size=max_batch_size,
            max_wait_ms=max_wait_ms,
            bulk_every=bulk_every,
            policy=policy,
            table=table,
        )

        await batcher.start()

        print(
            f"Dynamic batching enabled: max_batch_size={max_batch_size}, "
            f"max_wait_ms={max_wait_ms}, bulk_every={bulk_every}, policy={policy}",
            flush=True,
        )

    else:
        batcher = None

        print(
            "Dynamic batching disabled. Using direct ONNX inference.",
            flush=True,
        )

    # Jobs go through the batcher's bulk lane when batching is on.
    job_processor = JobProcessor(model, batcher=batcher)
    await job_processor.start()

    print(
        "Async job processor started",
        flush=True,
    )

    # gRPC for the gateway (M2 step 5), sharing the inference path with /infer.
    grpc_port = int(os.getenv("GRPC_PORT", "50051"))
    grpc_server = await grpc_server_module.start(
        grpc_port,
        _infer_texts,
        lambda: model.entry if model is not None else None,
        _rerank,
        lambda: reranker.entry if reranker is not None else None,
    )
    print(f"gRPC server listening on :{grpc_port}", flush=True)


async def shutdown_event():
    if grpc_server is not None:
        await grpc_server.stop(grace=2)

    if batcher is not None:
        await batcher.stop()

    if job_processor is not None:
        await job_processor.stop()


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Load the model and start background tasks; stop them on shutdown.

    Replaces the deprecated @app.on_event hooks."""
    await startup_event()
    try:
        yield
    finally:
        await shutdown_event()


app = FastAPI(
    title="InferEdge Worker",
    version="0.4.0",
    lifespan=lifespan,
)

# Continues the gateway's trace for /infer when OTEL_EXPORTER_OTLP_ENDPOINT is set.
init_tracing(app)


@app.get("/healthz")
async def health():
    return {
        "status": "ok",
        "service": "worker",
        "model_loaded": model is not None,
        "model": (
            {"name": model.entry.name, "version": model.entry.version}
            if model is not None and hasattr(model, "entry")
            else None
        ),
        "batching_enabled": batching_enabled,
        "batcher_running": (
            batcher is not None and batcher._task is not None and not batcher._task.done()
        ),
        "job_processor_running": (
            job_processor is not None
            and job_processor._task is not None
            and not job_processor._task.done()
        ),
    }


@app.post(
    "/infer",
    response_model=InferenceResponse,
)
async def infer(
    request: InferenceRequest,
    x_deadline_unix_ms: str | None = Header(default=None),
):
    if model is None:
        raise HTTPException(
            status_code=503,
            detail="Model is not ready",
        )

    cleaned_texts = [text.strip() for text in request.texts]

    # Reject rather than drop blanks: dropping one would shift every later
    # result onto the wrong text in the gateway's reply.
    blank = [index for index, text in enumerate(cleaned_texts) if not text]
    if blank:
        raise HTTPException(
            status_code=400,
            detail=f"texts {blank} are blank",
        )

    try:
        deadline = parse_deadline(x_deadline_unix_ms)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"bad X-Deadline-Unix-Ms: {exc}") from exc

    try:
        with span(
            "embed", **{"inferedge.lane": request.lane, "inferedge.texts": len(cleaned_texts)}
        ) as current:
            results = await _infer_texts(cleaned_texts, deadline, request.lane)
            if results:
                current.set_attribute("inferedge.batch_size", results[0]["batch_size"])
                current.set_attribute("inferedge.queue_wait_ms", results[0]["queue_wait_ms"])
                current.set_attribute("inferedge.inference_ms", results[0]["inference_ms"])
    except DeadlineExceeded as exc:
        # The gateway maps this 503 to its own deadline_exceeded error.
        raise HTTPException(status_code=503, detail="deadline_exceeded") from exc

    return InferenceResponse(
        results=[SingleInferenceResult(**result) for result in results],
        model=model.entry.name,
        model_version=model.entry.version,
        normalization=model.entry.normalization,
    )


async def _infer_texts(
    cleaned_texts: list[str], deadline: float | None, lane: str = INTERACTIVE
) -> list[dict]:
    assert model is not None
    if batching_enabled:
        if batcher is None:
            raise HTTPException(
                status_code=503,
                detail="Batcher is not ready",
            )

        return list(
            await asyncio.gather(*[batcher.infer(text, deadline, lane) for text in cleaned_texts])
        )

    else:
        if expired(deadline):
            DEADLINE_DROPPED_TOTAL.labels(lane=lane, stage="arrival").inc()
            raise DeadlineExceeded()

        waited_from = time.perf_counter()
        async with encode_slots:
            # The deadline may pass while waiting for a slot.
            if expired(deadline):
                DEADLINE_DROPPED_TOTAL.labels(lane=lane, stage="queue").inc()
                raise DeadlineExceeded()
            start = time.perf_counter()
            embeddings = await asyncio.to_thread(model.encode, cleaned_texts)
            inference_ms = (time.perf_counter() - start) * 1000
        queue_wait_ms = (start - waited_from) * 1000

        results = [
            {
                "embedding": embeddings[index].tolist(),
                "batch_size": 1,
                "inference_ms": round(
                    inference_ms,
                    3,
                ),
                "queue_wait_ms": round(queue_wait_ms, 3),
            }
            for index in range(len(cleaned_texts))
        ]

        return results


class RerankRequest(BaseModel):
    query: str
    passages: list[str] = Field(min_length=1)


class RerankResponse(BaseModel):
    scores: list[float]
    inference_ms: float
    queue_wait_ms: float
    model: str
    model_version: str


async def _rerank(query: str, passages: list[str], deadline: float | None) -> dict:
    """Score passages; shares the encode slots with unbatched embedding, since
    both are CPU-bound inference on the same 1.5 CPUs (M2 Problem 3)."""
    assert reranker is not None
    if expired(deadline):
        DEADLINE_DROPPED_TOTAL.labels(lane=INTERACTIVE, stage="arrival").inc()
        raise DeadlineExceeded()
    waited_from = time.perf_counter()
    async with encode_slots:
        if expired(deadline):
            DEADLINE_DROPPED_TOTAL.labels(lane=INTERACTIVE, stage="queue").inc()
            raise DeadlineExceeded()
        start = time.perf_counter()
        scores = await asyncio.to_thread(reranker.score, query, passages)
        inference_ms = (time.perf_counter() - start) * 1000
    return {
        "scores": scores.tolist(),
        "inference_ms": round(inference_ms, 3),
        "queue_wait_ms": round((start - waited_from) * 1000, 3),
    }


@app.post("/rerank", response_model=RerankResponse)
async def rerank(
    request: RerankRequest,
    x_deadline_unix_ms: str | None = Header(default=None),
):
    if reranker is None:
        raise HTTPException(status_code=503, detail="Reranker is not ready")
    query = request.query.strip()
    passages = [p.strip() for p in request.passages]
    if not query or any(not p for p in passages):
        raise HTTPException(status_code=400, detail="query and passages must be non-blank")
    try:
        deadline = parse_deadline(x_deadline_unix_ms)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"bad X-Deadline-Unix-Ms: {exc}") from exc
    try:
        result = await _rerank(query, passages, deadline)
    except DeadlineExceeded as exc:
        raise HTTPException(status_code=503, detail="deadline_exceeded") from exc
    return RerankResponse(**result, model=reranker.entry.name, model_version=reranker.entry.version)


@app.get("/metrics")
async def metrics():
    return Response(
        content=generate_latest(),
        media_type=CONTENT_TYPE_LATEST,
    )
