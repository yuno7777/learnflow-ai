"""Local Ollama AI provider adapter.

===============================================================================
WHAT THIS FILE IS RESPONSIBLE FOR:
===============================================================================
This file implements `OllamaLLM` and `OllamaEmbeddings` for self-hosted local model
inference (e.g. Llama 3, Mistral, Qwen, Nomic Embed Text).

===============================================================================
WHY NATIVE OLLAMA /api ENDPOINTS INSTEAD OF OPENAI COMPATIBILITY ROUTE?
===============================================================================
While Ollama offers an `/v1/chat/completions` endpoint, its native `/api/chat` endpoint
directly accepts JSON Schema definitions inside the `"format"` parameter (Ollama >= 0.5),
enabling strict constrained sampling on local hardware with zero external dependencies.
"""

from __future__ import annotations

import json
from typing import Any

import httpx

from ..config import settings
from .base import (
    ChatMessage,
    Completion,
    DeltaHandler,
    EmbeddingResult,
    ProviderUnavailable,
    ToolCall,
)


class OllamaLLM:
    """Adapter for self-hosted Ollama local LLM instances."""

    name = "ollama"

    def __init__(self, base_url: str | None = None) -> None:
        self.base_url = (base_url or settings.ollama_base_url).rstrip("/")

    async def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        """Sends HTTP POST to Ollama native API with timeout."""
        try:
            async with httpx.AsyncClient(timeout=settings.llm_timeout_seconds) as client:
                resp = await client.post(f"{self.base_url}{path}", json=body)
                resp.raise_for_status()
                return resp.json()
        except httpx.HTTPError as exc:
            raise ProviderUnavailable(f"ollama: {exc}") from exc

    async def _stream(self, body: dict[str, Any], on_delta: DeltaHandler) -> dict[str, Any]:
        """Ollama emits one JSON object per line with counters on the final record."""
        parts: list[str] = []
        calls: list[dict[str, Any]] = []
        try:
            async with (
                httpx.AsyncClient(timeout=settings.llm_timeout_seconds) as client,
                client.stream("POST", f"{self.base_url}/api/chat", json=body) as response,
            ):
                response.raise_for_status()
                async for line in response.aiter_lines():
                    if not line.strip():
                        continue
                    chunk = json.loads(line)
                    if "error" in chunk:
                        raise ProviderUnavailable("ollama: stream error")
                    message = chunk.get("message") or {}
                    if text := message.get("content"):
                        parts.append(text)
                        await on_delta(text)
                    calls.extend(message.get("tool_calls") or [])
                    if chunk.get("done"):
                        if calls and chunk.get("done_reason", "stop") not in {"stop", "tool_calls"}:
                            raise ProviderUnavailable("ollama: incomplete tool calls")
                        chunk["message"] = {"content": "".join(parts), "tool_calls": calls}
                        return chunk
        except (httpx.HTTPError, json.JSONDecodeError) as exc:
            raise ProviderUnavailable("ollama: invalid or interrupted stream") from exc
        raise ProviderUnavailable("ollama: incomplete stream")

    async def complete(
        self,
        messages: list[ChatMessage],
        *,
        model: str,
        temperature: float = 0.2,
        max_tokens: int = 2048,
        json_schema: dict[str, Any] | None = None,
        tools: list[dict[str, Any]] | None = None,
        on_delta: DeltaHandler | None = None,
    ) -> Completion:
        """Invokes Ollama's `/api/chat` endpoint with temperature and schema formatting."""
        body: dict[str, Any] = {
            "model": model,
            "messages": [m.to_api(ollama=True) for m in messages],
            "stream": on_delta is not None,
            "options": {"temperature": temperature, "num_predict": max_tokens},
        }
        if json_schema is not None:
            # Native Ollama JSON schema constraint
            body["format"] = json_schema
        if tools:
            body["tools"] = tools
        data = (
            await self._stream(body, on_delta) if on_delta else await self._post("/api/chat", body)
        )
        message = data.get("message") or {}
        return Completion(
            text=message.get("content") or "",
            tool_calls=[
                ToolCall(
                    id=call.get("id") or f"ollama-{index}",
                    name=call["function"]["name"],
                    arguments=call["function"].get("arguments") or {},
                )
                for index, call in enumerate(message.get("tool_calls") or [])
            ],
            model=model,
            provider=self.name,
            input_tokens=data.get("prompt_eval_count", 0),
            output_tokens=data.get("eval_count", 0),
            finish_reason=data.get("done_reason", "stop"),
        )


class OllamaEmbeddings(OllamaLLM):
    """Adapter for Ollama local vector embedding models (e.g. `nomic-embed-text`)."""

    name = "ollama"

    def __init__(self, base_url: str | None = None, dimensions: int | None = None) -> None:
        super().__init__(base_url)
        self.dimensions = dimensions or settings.embedding_dimensions

    async def embed(self, texts: list[str], *, model: str) -> EmbeddingResult:
        """Invokes Ollama's `/api/embed` endpoint."""
        data = await self._post("/api/embed", {"model": model, "input": texts})
        return EmbeddingResult(
            vectors=data["embeddings"],
            model=model,
            provider=self.name,
            input_tokens=data.get("prompt_eval_count", 0),
        )
