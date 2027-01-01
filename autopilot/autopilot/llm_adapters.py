"""Model adapters (LangChain): Claude through langchain-anthropic, local
models through langchain-ollama. The only module that imports LangChain; the
core sees just `llm.LLM` (CLAUDE.md).

Structured output uses Anthropic's JSON-schema output (`method="json_schema"`),
which works with thinking on (current Claude models think by default). A
failed provider call tries the configured fallback model, then raises
LLMUnavailable, which callers turn into lower confidence (design.md 8.9).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel

from autopilot.budget import cost_usd, load_models
from autopilot.llm import LLMUnavailable, Usage


def _chat_model(spec: dict[str, Any]) -> Any:
    if spec["provider"] == "anthropic":
        from langchain_anthropic import ChatAnthropic

        settings: dict[str, Any] = {
            "model": spec["model"],
            "max_tokens": spec["max_tokens"],
            "max_retries": 2,
            "timeout": 60,
        }
        return ChatAnthropic(**settings)
    if spec["provider"] == "ollama":
        from langchain_ollama import ChatOllama

        return ChatOllama(model=spec["model"], num_predict=spec["max_tokens"])
    raise ValueError(f"unknown provider {spec['provider']!r}")


def _method(spec: dict[str, Any]) -> str:
    return "json_schema"  # Anthropic structured outputs; Ollama's format= JSON schema


@dataclass
class ModelAdapter:
    """One configured model, plus an optional fallback of the same shape."""

    spec: dict[str, Any]
    chat: Any
    fallback: ModelAdapter | None = None

    @property
    def name(self) -> str:
        return str(self.spec["model"])

    async def structured(
        self, system: str, user: str, schema: type[BaseModel]
    ) -> tuple[dict[str, Any] | str, Usage]:
        try:
            return await self._call(system, user, schema)
        except LLMUnavailable:
            if self.fallback is None:
                raise
            return await self.fallback.structured(system, user, schema)

    async def _call(
        self, system: str, user: str, schema: type[BaseModel]
    ) -> tuple[dict[str, Any] | str, Usage]:
        runnable = self.chat.with_structured_output(
            schema, method=_method(self.spec), include_raw=True
        )
        try:
            out = await runnable.ainvoke([("system", system), ("human", user)])
        except Exception as exc:  # noqa: BLE001 - any provider failure: network, 429, 5xx, auth
            raise LLMUnavailable(f"{self.name}: {type(exc).__name__}: {str(exc)[:200]}") from exc
        raw = out.get("raw")
        meta = getattr(raw, "usage_metadata", None) or {}
        tin, tout = int(meta.get("input_tokens", 0)), int(meta.get("output_tokens", 0))
        usage = Usage(tin, tout, cost_usd(self.spec["price"], tin, tout))
        parsed = out.get("parsed")
        if parsed is not None:
            return (
                parsed.model_dump(mode="json") if isinstance(parsed, BaseModel) else parsed
            ), usage
        # Not parseable: hand the text back so the caller's repair step sees why.
        content = getattr(raw, "content", "")
        text = content if isinstance(content, str) else json.dumps(content)[:4000]
        return text or f"unparseable output: {out.get('parsing_error')}", usage


def build_llm(profile: str = "default") -> ModelAdapter:
    models = load_models()
    spec = models[profile]
    fallback = build_llm(spec["fallback"]) if spec.get("fallback") else None
    return ModelAdapter(spec, _chat_model(spec), fallback)
