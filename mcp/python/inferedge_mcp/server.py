"""inferedge-mcp's tools."""

from __future__ import annotations

import re
from typing import Any, Literal

from mcp.server.mcpserver import Context, MCPServer
from pydantic import Field

from inferedge_mcp.client import Gateway
from mcpguard import Guard, Refusal
from mcpserve import guarded

_JOB_ID = re.compile(r"^[0-9a-f]{8,64}$")

DESCRIPTIONS = {
    "embed": (
        "Embed texts with the platform's embedding model (MiniLM, 384 numbers each, "
        "rounded to 6 decimals). At most 64 texts."
    ),
    "rerank": (
        "Score passages against a query with the cross-encoder reranker; higher is more relevant."
    ),
    "generate": (
        "Generate text with the platform's small LLM (SmolLM2-360M). max_tokens 1 to 256."
    ),
    "submit_job": (
        "Queue an async embedding job (the bulk lane). Returns a job_id for job_status."
    ),
    "job_status": ("Status, attempts and (when done) the result of an async job."),
}
INSTRUCTIONS = (
    "InferEdge's inference API: embeddings, reranking, a small LLM and async embedding jobs."
)


def build_server(guard: Guard, gw: Gateway) -> MCPServer:
    server = MCPServer(
        "inferedge-mcp",
        version="0.1.0",
        instructions=INSTRUCTIONS,
    )

    @server.tool(
        name="embed",
        description=DESCRIPTIONS["embed"],
    )
    async def embed(
        texts: list[str],
        ctx: Context,
        lane: Literal["interactive", "bulk"] = "interactive",
        deadline_ms: int | None = Field(
            default=None, description="1 to 30000; the gateway's default if left out"
        ),
    ) -> dict[str, Any]:
        return await guarded(
            guard,
            ctx,
            "embed",
            {"texts": len(texts), "lane": lane},
            lambda _r: gw.embed(texts, lane, deadline_ms),
        )

    @server.tool(
        name="rerank",
        description=DESCRIPTIONS["rerank"],
    )
    async def rerank(
        query: str, passages: list[str], ctx: Context, deadline_ms: int | None = None
    ) -> dict[str, Any]:
        return await guarded(
            guard,
            ctx,
            "rerank",
            {"passages": len(passages)},
            lambda _r: gw.rerank(query, passages, deadline_ms),
        )

    @server.tool(
        name="generate",
        description=DESCRIPTIONS["generate"],
    )
    async def generate(prompt: str, ctx: Context, max_tokens: int = 128) -> dict[str, Any]:
        return await guarded(
            guard,
            ctx,
            "generate",
            {"prompt_chars": len(prompt), "max_tokens": max_tokens},
            lambda _r: gw.generate(prompt, max_tokens),
        )

    @server.tool(
        name="submit_job",
        description=DESCRIPTIONS["submit_job"],
    )
    async def submit_job(texts: list[str], ctx: Context) -> dict[str, Any]:
        return await guarded(
            guard, ctx, "submit_job", {"texts": len(texts)}, lambda _r: gw.submit_job(texts)
        )

    @server.tool(
        name="job_status",
        description=DESCRIPTIONS["job_status"],
    )
    async def job_status(job_id: str, ctx: Context) -> dict[str, Any]:
        async def check(_role: str) -> dict[str, Any]:
            if not _JOB_ID.match(job_id):
                raise Refusal("bad_job_id", "a job_id is 8 to 64 lowercase hex characters")
            return await gw.job_status(job_id)

        return await guarded(guard, ctx, "job_status", {"job_id": job_id}, check)

    return server
