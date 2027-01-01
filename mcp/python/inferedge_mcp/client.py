"""Calls to the gateway's public API."""

from __future__ import annotations

import json
from typing import Any

import httpx

from mcpguard import Refusal

REASON_GATEWAY_REFUSED = "gateway_refused"  # the gateway said 401, 429 or 503


class GatewayError(Exception):
    """A non-2xx answer; the message carries the gateway's error code."""


class Gateway:
    def __init__(self, client: httpx.AsyncClient, base_url: str, api_key: str) -> None:
        self.client = client
        self.base = base_url.rstrip("/")
        self.headers = {"Authorization": f"Bearer {api_key}"}

    async def _json(
        self, method: str, path: str, body: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        r = await self.client.request(method, self.base + path, json=body, headers=self.headers)
        if r.status_code // 100 != 2:
            raise _error(r.status_code, r.text, r.headers.get("Retry-After"))
        return r.json()

    async def embed(self, texts: list[str], lane: str, deadline_ms: int | None) -> dict[str, Any]:
        body: dict[str, Any] = {"texts": texts, "lane": lane}
        if deadline_ms is not None:
            body["deadline_ms"] = deadline_ms
        out = await self._json("POST", "/v1/embed", body)
        # 6 decimals is far below the model's parity tolerance and saves tokens.
        out["embeddings"] = [[round(x, 6) for x in e] for e in out.get("embeddings", [])]
        return out

    async def rerank(
        self, query: str, passages: list[str], deadline_ms: int | None
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"query": query, "passages": passages}
        if deadline_ms is not None:
            body["deadline_ms"] = deadline_ms
        return await self._json("POST", "/v1/rerank", body)

    async def generate(self, prompt: str, max_tokens: int) -> dict[str, Any]:
        """Collect the server-sent events into one answer."""
        parts: list[str] = []
        done: dict[str, Any] = {}
        async with self.client.stream(
            "POST",
            self.base + "/v1/generate",
            json={"prompt": prompt, "max_tokens": max_tokens},
            headers=self.headers,
        ) as r:
            if r.status_code // 100 != 2:
                raise _error(
                    r.status_code,
                    (await r.aread()).decode(errors="replace"),
                    r.headers.get("Retry-After"),
                )
            event = ""
            async for line in r.aiter_lines():
                if line.startswith("event: "):
                    event = line[len("event: ") :].strip()
                    continue
                if not line.startswith("data: "):
                    continue
                data = json.loads(line[len("data: ") :])
                if event == "error":
                    err = data.get("error", {})
                    raise GatewayError(
                        f"gateway stream error {err.get('code', '?')}: {err.get('message', '')}"
                    )
                if data.get("done"):
                    done = data
                elif "text" in data:
                    parts.append(data["text"])
                event = ""
        if not done:
            raise GatewayError("gateway stream ended without a done event")
        return {
            "text": "".join(parts),
            "tokens": done.get("tokens"),
            "first_token_ms": done.get("first_token_ms"),
            "tokens_per_s": done.get("tokens_per_s"),
        }

    async def submit_job(self, texts: list[str]) -> dict[str, Any]:
        return await self._json("POST", "/v1/jobs", {"texts": texts})

    async def job_status(self, job_id: str) -> dict[str, Any]:
        return await self._json("GET", f"/v1/jobs/{job_id}")


def _error(status: int, body: str, retry_after: str | None) -> Exception:
    try:
        err = json.loads(body).get("error", {})
        code, message = err.get("code", "error"), err.get("message", "")
    except (ValueError, AttributeError):
        code, message = "error", body[:200]
    detail = f"gateway {status} {code}: {message}" + (
        f" (retry after {retry_after} s)" if retry_after else ""
    )
    if status in (401, 429, 503):
        # The gateway's own limits said no: audited as a refusal.
        return Refusal(REASON_GATEWAY_REFUSED, detail)
    return GatewayError(detail)
