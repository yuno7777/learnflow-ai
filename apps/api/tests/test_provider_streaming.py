"""Real incremental HTTP parsing with an in-memory provider transport."""

import asyncio
import json
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select

from learnflow.ai import gateway
from learnflow.ai.base import ChatMessage, ProviderUnavailable, ToolCall
from learnflow.ai.mock_provider import MockLLM
from learnflow.ai.ollama_provider import OllamaLLM
from learnflow.ai.openai_provider import OpenAICompatibleLLM
from learnflow.config import settings
from learnflow.errors import ProviderError
from learnflow.models import LLMCall, UsageRecord


def transport(monkeypatch, chunks):
    requests = []
    client = httpx.AsyncClient

    def handle(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, content=chunks())

    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kw: client(transport=httpx.MockTransport(handle), **kw)
    )
    return requests


def event(delta, finish=None):
    data = {"choices": [{"delta": delta, "finish_reason": finish}], "model": "gpt-4o-mini"}
    return f"data: {json.dumps(data)}\n\n".encode()


async def test_openai_stream_preserves_usage_tools_and_incrementality(monkeypatch, session):
    seen = []

    async def chunks():
        yield b": ping\n\n"
        yield event({"content": "Checking "})
        assert seen == ["Checking "]
        yield event({"content": "now."})
        call = {"index": 0, "id": "q", "function": {"name": "search", "arguments": '{"id":'}}
        yield event({"tool_calls": [call]})
        yield event({"tool_calls": [{"index": 0, "function": {"arguments": "2}"}}]}, "tool_calls")
        yield b'data: {"choices":[],"usage":{"prompt_tokens":32,"completion_tokens":8}}\n\n'
        yield b"data: [DONE]\n\n"

    requests = transport(monkeypatch, chunks)
    monkeypatch.setattr(gateway, "get_llm", lambda name: OpenAICompatibleLLM(api_key="test"))

    async def emit(text):
        seen.append(text)

    result = await gateway.AIGateway(session, uuid4()).complete(
        "learner_assistant", [ChatMessage("user", "hello")], on_delta=emit
    )
    assert requests[0]["stream_options"] == {"include_usage": True}
    assert requests[0]["stream"]
    assert result.text == "".join(seen) == "Checking now."
    assert result.tool_calls == [ToolCall("q", "search", {"id": 2})]
    history = ChatMessage("assistant", result.text, tool_calls=result.tool_calls).to_api()
    assert json.loads(history["tool_calls"][0]["function"]["arguments"]) == {"id": 2}
    usage = await session.scalar(select(UsageRecord))
    assert (usage.input_tokens, usage.output_tokens) == (32, 8)
    assert result.estimated_cost_usd > 0


async def test_ollama_stream_parses_native_tool_calls_and_usage(monkeypatch):
    emit = AsyncMock()

    async def chunks():
        yield b'{"message":{"content":"Next"},"done":false}\n'
        emit.assert_awaited_once_with("Next")
        yield b'{"message":{"tool_calls":[{"function":{"name":"progress","arguments":{}}}]}}\n'
        yield b'{"done":true,"prompt_eval_count":10,"eval_count":3}\n'

    requests = transport(monkeypatch, chunks)
    result = await OllamaLLM().complete(
        [], model="local", on_delta=emit, tools=[{"type": "function"}]
    )
    assert requests[0]["stream"] and requests[0]["tools"]
    assert result.text == "Next"
    assert result.tool_calls[0].name == "progress"
    assert (result.input_tokens, result.output_tokens) == (10, 3)


async def test_disconnect_after_partial_output_does_not_retry(monkeypatch, session):
    async def truncated():
        yield event({"content": "partial"})

    requests = transport(monkeypatch, truncated)
    monkeypatch.setattr(gateway, "get_llm", lambda name: OpenAICompatibleLLM(api_key="test"))
    monkeypatch.setattr(settings, "llm_fallback_provider", "ollama")
    with pytest.raises(ProviderError):
        await gateway.AIGateway(session, uuid4()).complete("ask", [], on_delta=AsyncMock())
    assert len(requests) == 1
    assert not (await session.scalar(select(LLMCall))).success
    assert await session.scalar(select(UsageRecord)) is None


async def test_cancel_stops_reading_immediately(monkeypatch):
    async def chunks():
        yield event({"content": "first"})
        pytest.fail("Read after cancellation")

    transport(monkeypatch, chunks)
    with pytest.raises(asyncio.CancelledError):
        await OpenAICompatibleLLM(api_key="test").complete(
            [], model="test", on_delta=AsyncMock(side_effect=asyncio.CancelledError)
        )


async def test_ollama_rejects_stream_error(monkeypatch):
    async def chunks():
        yield b'{"error":"model stopped"}\n'

    transport(monkeypatch, chunks)
    with pytest.raises(ProviderUnavailable):
        await OllamaLLM().complete([], model="local", on_delta=AsyncMock())


async def test_mock_deltas_match_regular_completion():
    messages = [ChatMessage("user", "explain travel policy")]
    emit = AsyncMock()
    regular = await MockLLM().complete(messages)
    streaming = await MockLLM().complete(messages, on_delta=emit)
    assert emit.await_count > 1
    assert "".join(call.args[0] for call in emit.await_args_list) == regular.text == streaming.text


async def test_retry_before_first_delta_is_safe(monkeypatch, session):
    calls = 0

    async def chunks():
        nonlocal calls
        calls += 1
        if calls == 1:
            raise httpx.ReadError("connection lost")
        yield event({"content": "recovered"}, "stop")
        yield b"data: [DONE]\n\n"

    transport(monkeypatch, chunks)
    monkeypatch.setattr(gateway, "get_llm", lambda name: OpenAICompatibleLLM(api_key="test"))
    monkeypatch.setattr(settings, "llm_max_retries", 2)
    emit = AsyncMock()
    result = await gateway.AIGateway(session, uuid4()).complete("ask", [], on_delta=emit)
    assert result.retry_count == 1
    emit.assert_awaited_once_with("recovered")


async def test_truncated_tool_call_is_never_executed(monkeypatch):
    async def chunks():
        call = {"index": 0, "id": "q", "function": {"name": "create_ticket", "arguments": "{}"}}
        yield event({"tool_calls": [call]}, "length")
        yield b"data: [DONE]\n\n"

    transport(monkeypatch, chunks)
    with pytest.raises(ProviderUnavailable):
        await OpenAICompatibleLLM(api_key="test").complete([], model="test", on_delta=AsyncMock())


async def test_zero_retries_still_makes_initial_request(session, monkeypatch):
    monkeypatch.setattr(settings, "llm_max_retries", 0)
    client = gateway.AIGateway(session, uuid4())
    vectors, _ = await client.embed(["sample"])
    assert len(vectors) == 1
    reply = await client.complete("learner_assistant", [ChatMessage("user", "hello")])
    assert reply.text
