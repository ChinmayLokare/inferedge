"""gRPC server for the gateway (M2 step 5; proto/inferedge/v1/worker.proto).

Runs next to the HTTP app and shares its inference path: the servicer is
given the same `infer(texts, deadline, lane)` coroutine that /infer uses and
a function returning the loaded model's registry entry. The request's gRPC
deadline becomes the monotonic deadline the batcher drops expired work by.
"""

import os
import time
from collections.abc import Awaitable, Callable

import grpc
from fastapi import HTTPException

import worker_pb2
import worker_pb2_grpc
from deadline import DeadlineExceeded
from tracing import span

LANES = ("interactive", "bulk")

Infer = Callable[[list[str], float | None, str], Awaitable[list[dict]]]
Rerank = Callable[[str, list[str], float | None], Awaitable[dict]]


class WorkerService(worker_pb2_grpc.WorkerServicer):
    def __init__(
        self,
        infer: Infer,
        entry: Callable[[], object | None],
        rerank: Rerank | None = None,
        rerank_entry: Callable[[], object | None] = lambda: None,
    ):
        self._infer = infer
        self._entry = entry
        self._rerank = rerank
        self._rerank_entry = rerank_entry

    async def Rerank(self, request, context):  # noqa: N802 (name fixed by the proto)
        entry = self._rerank_entry()
        if entry is None or self._rerank is None:
            await context.abort(grpc.StatusCode.UNAVAILABLE, "reranker is not ready")
        query = request.query.strip()
        passages = [p.strip() for p in request.passages]
        if not query or not passages or any(not p for p in passages):
            await context.abort(
                grpc.StatusCode.INVALID_ARGUMENT, "query and passages must be non-blank"
            )
        remaining = context.time_remaining()
        deadline = None if remaining is None else time.monotonic() + remaining
        try:
            with span("rerank", **{"inferedge.passages": len(passages)}):
                result = await self._rerank(query, passages, deadline)  # type: ignore[misc]
        except DeadlineExceeded:
            await context.abort(grpc.StatusCode.DEADLINE_EXCEEDED, "deadline_exceeded")
        return worker_pb2.RerankResponse(
            scores=result["scores"],
            inference_ms=result["inference_ms"],
            queue_wait_ms=result["queue_wait_ms"],
            model=entry.name,  # type: ignore[attr-defined]
            model_version=entry.version,  # type: ignore[attr-defined]
        )

    async def Infer(self, request, context):  # noqa: N802 (name fixed by the proto)
        entry = self._entry()
        if entry is None:
            await context.abort(grpc.StatusCode.UNAVAILABLE, "model is not ready")

        texts = [text.strip() for text in request.texts]
        blank = [index for index, text in enumerate(texts) if not text]
        if not texts or blank:
            await context.abort(
                grpc.StatusCode.INVALID_ARGUMENT, f"texts must be non-blank; blank: {blank}"
            )
        lane = request.lane or "interactive"
        if lane not in LANES:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, f"unknown lane {lane!r}")

        remaining = context.time_remaining()  # None without a client deadline
        deadline = None if remaining is None else time.monotonic() + remaining

        try:
            with span(
                "embed", **{"inferedge.lane": lane, "inferedge.texts": len(texts)}
            ) as current:
                results = await self._infer(texts, deadline, lane)
                if results:
                    current.set_attribute("inferedge.batch_size", results[0]["batch_size"])
                    current.set_attribute("inferedge.queue_wait_ms", results[0]["queue_wait_ms"])
                    current.set_attribute("inferedge.inference_ms", results[0]["inference_ms"])
        except DeadlineExceeded:
            await context.abort(grpc.StatusCode.DEADLINE_EXCEEDED, "deadline_exceeded")
        except HTTPException as exc:  # e.g. "Batcher is not ready" from the shared path
            await context.abort(grpc.StatusCode.UNAVAILABLE, str(exc.detail))

        return worker_pb2.InferResponse(
            results=[
                worker_pb2.Result(
                    embedding=r["embedding"],
                    batch_size=r["batch_size"],
                    inference_ms=r["inference_ms"],
                    queue_wait_ms=r["queue_wait_ms"],
                )
                for r in results
            ],
            model=entry.name,  # type: ignore[attr-defined]
            model_version=entry.version,  # type: ignore[attr-defined]
            normalization=entry.normalization,  # type: ignore[attr-defined]
        )


def server_options(max_age_ms: int) -> list[tuple[str, int]]:
    """gRPC server options. A maximum connection age makes clients reconnect
    and re-resolve the worker service name, so the gateway's round_robin
    finds pods that KEDA added (M2 step 9). 0 keeps connections forever."""
    if max_age_ms <= 0:
        return []
    return [
        ("grpc.max_connection_age_ms", max_age_ms),
        # calls in flight get this long to finish before the connection closes
        ("grpc.max_connection_age_grace_ms", 5000),
    ]


async def start(
    port: int,
    infer: Infer,
    entry: Callable[[], object | None],
    rerank: Rerank | None = None,
    rerank_entry: Callable[[], object | None] = lambda: None,
) -> grpc.aio.Server:
    max_age_ms = int(os.getenv("GRPC_MAX_CONNECTION_AGE_MS", "30000"))
    server = grpc.aio.server(options=server_options(max_age_ms))
    worker_pb2_grpc.add_WorkerServicer_to_server(
        WorkerService(infer, entry, rerank, rerank_entry), server
    )
    server.add_insecure_port(f"[::]:{port}")
    await server.start()
    return server
