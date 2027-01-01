"""The client for OpenAI-compatible servers, against a small server on this computer."""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from time import monotonic

import anthropic
import httpx
import pytest
from pydantic import BaseModel

from backend.config import settings
from backend.llm import factory
from backend.llm.base import LLMCallFailed, LLMJSONError, LLMRateLimitError
from backend.llm.providers.anthropic_client import AnthropicClient
from backend.llm.providers.cli_agents import one_at_a_time
from backend.llm.providers.openai_compat import LOW_REASONING, OpenAICompatClient

SCHEMA = {"type": "object", "properties": {"answer": {"type": "string"}}}


class Out(BaseModel):
    a: int


@asynccontextmanager
async def server(*replies, slow=False):
    """Each reply is a status or the text of an answer; the last one repeats."""
    requests, ahead = [], list(replies or ['{"answer":"Mira"}'])

    async def handle(reader, writer):
        head = (await reader.readuntil(b"\r\n\r\n")).decode().lower()
        length = head.partition("content-length:")[2].split("\r\n")[0]
        body = await reader.readexactly(int(length or 0))
        requests.append(json.loads(body) if body else head.splitlines()[0])
        reply = ahead.pop(0) if len(ahead) > 1 else ahead[0]
        status = reply if isinstance(reply, int) else 200
        finish, content = reply if isinstance(reply, tuple) else ("stop", reply)
        result = (
            {"error": {"message": "private reply and prompt"}} if status != 200
            else {"object": "list", "data": [{"id": "first"}, {"id": "second"}]} if not body
            else {"choices": [{"index": 0, "finish_reason": finish, "message": {
                "role": "assistant", "content": content}}] if content != "no choice" else [],
                "usage": {"prompt_tokens": 800, "completion_tokens": 345, "total_tokens": 1145}}
        )
        raw = json.dumps(result).encode()
        writer.write(f"HTTP/1.1 {status} X\r\nContent-Type: application/json\r\n"
                     f"Content-Length: {len(raw)}\r\nConnection: close\r\n\r\n".encode())
        try:
            for start in range(0, len(raw), 1 if slow else len(raw)):
                writer.write(raw[start:start + (1 if slow else len(raw))])
                await writer.drain()
                await asyncio.sleep(0.01 if slow else 0)
        except ConnectionError:
            pass
        writer.close()

    listener = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = listener.sockets[0].getsockname()[1]
    client = OpenAICompatClient(model="test-model", base_url=f"http://127.0.0.1:{port}/v1")
    client._client.max_retries = 0
    try:
        yield client, requests
    finally:
        await client._client.close()
        listener.close()


async def test_a_form_question_sends_the_schema_the_picture_and_low_reasoning():
    async with server() as (client, requests):
        assert await client.complete_json("First name", SCHEMA, b"png") == {"answer": "Mira"}
        assert client.last_usage == (800, 345) and client.model == "test-model"
    (request,) = requests
    assert request["response_format"] == {"type": "json_schema", "json_schema": {
        "name": "answer", "strict": True, "schema": SCHEMA}}
    assert request["messages"] == [{"role": "user", "content": [
        {"type": "text", "text": "First name"},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,cG5n"}}]}]
    assert request["chat_template_kwargs"] == LOW_REASONING["chat_template_kwargs"]


@pytest.mark.parametrize("status, error, message", [
    (429, LLMRateLimitError, "rate limit"),
    (400, LLMCallFailed, "^the model server answered HTTP 400$"),
])
@pytest.mark.parametrize("call", [
    lambda client: client.complete_json("private prompt", SCHEMA),
    lambda client: client.served_models(),
    lambda client: client.generate_text("private prompt"),
])
async def test_an_error_repeats_neither_the_prompt_nor_the_address(status, error, message, call):
    async with server(status) as (client, requests):
        with pytest.raises(error, match=message) as caught:
            await call(client)
        assert caught.value.__suppress_context__ and len(requests) == 1


async def test_no_server_is_a_failed_call():
    async with server() as (client, _):
        pass
    fresh = OpenAICompatClient(model="test", base_url=client._base_url)
    with pytest.raises(LLMCallFailed, match="^could not reach the model server$"):
        await fresh.complete_json("First name", SCHEMA)


@pytest.mark.parametrize("reply", [
    None, "", "private invalid reply", "[]", ("length", '{"answer":"Mira"}'), "no choice"])
async def test_an_answer_that_does_not_fit_is_not_repeated(reply):
    async with server(reply) as (client, _):
        with pytest.raises(LLMJSONError) as caught:
            await client.complete_json("First name", SCHEMA)
        assert "private" not in str(caught.value) and "Mira" not in str(caught.value)


async def test_the_limit_covers_the_whole_call():
    async with server(slow=True) as (client, _):
        started = monotonic()
        with pytest.raises(LLMCallFailed, match="timed out after 0.1 s"):
            await client.complete_json("First name", SCHEMA, timeout=0.1)
        assert monotonic() - started < 1


async def test_the_wait_for_another_form_question_costs_no_time():
    async with server() as (client, requests):
        async with one_at_a_time(("openai", str(client._client.base_url))):
            # The limit leaves room for a first request, which took more than 0.1 s alone.
            task = asyncio.create_task(client.complete_json("First name", SCHEMA, timeout=1))
            await asyncio.sleep(1.2)
            assert not task.done() and requests == []
        assert await task == {"answer": "Mira"}


async def test_served_models():
    async with server() as (client, _):
        assert await client.served_models() == ["first", "second"]


async def test_only_a_local_model_is_sent_its_own_limits(monkeypatch):
    async with server("letter") as (client, requests):
        assert await client.generate_text("p", max_tokens=700, low_reasoning=True) == "letter"
        await client.generate_text("p")
        monkeypatch.setattr(settings, "LLM_DISABLE_THINKING", True)
        await client.generate_text("p")
    assert requests[0]["max_tokens"] == 700 and "chat_template_kwargs" in requests[0]
    assert requests[1].keys() == {"model", "messages"}
    assert requests[2]["chat_template_kwargs"] == {"enable_thinking": False}


@pytest.mark.parametrize("replies, formats", [
    (['{"a": 1}'], ["json_schema"]),
    ([400, '{"a": 1}', '```json\n{"a": 1}'], ["json_schema", "json_object"]),
    (["no JSON", '{"b": 1}', '{"a": 1}'], ["json_schema", "json_object", None]),
])
async def test_json_is_asked_in_the_strictest_form_that_works(replies, formats):
    async with server(*replies) as (client, requests):
        assert (await client.generate_json("p", Out)).a == 1
        assert [request.get("response_format", {}).get("type") for request in requests] == formats
        if replies[0] == 400:  # a server that refused a schema is not sent one again
            assert (await client.generate_json("p", Out)).a == 1
            assert requests[2]["response_format"] == {"type": "json_object"}


@pytest.mark.parametrize("reply, error, asked", [
    ('{"b": 1}', LLMJSONError, 3), (429, LLMRateLimitError, 1), (401, LLMCallFailed, 1)])
async def test_json_that_never_comes_says_why(reply, error, asked):
    async with server(reply) as (client, requests):
        with pytest.raises(error):
            await client.generate_json("p", Out)
        assert len(requests) == asked


def _anthropic(status, body):
    client = AnthropicClient(api_key="k", model="m")
    client._client = anthropic.AsyncAnthropic(
        api_key="k", max_retries=0, http_client=httpx.AsyncClient(
            transport=httpx.MockTransport(lambda request: httpx.Response(status, json=body))))
    return client


async def test_the_anthropic_api():
    message = {"id": "1", "type": "message", "role": "assistant", "model": "m",
               "stop_reason": "end_turn", "usage": {"input_tokens": 1, "output_tokens": 1},
               "content": [{"type": "text", "text": '{"a": 7}'}]}
    assert (await _anthropic(200, message).generate_json("hi", Out)).a == 7
    with pytest.raises(LLMRateLimitError):
        await _anthropic(429, {}).generate_text("hi")
    with pytest.raises(LLMCallFailed):
        await _anthropic(500, {}).generate_text("hi")


def test_the_browser_agent_needs_an_openai_compatible_address(monkeypatch):
    monkeypatch.setattr(factory.settings, "BROWSER_LLM_PROVIDER", "anthropic")
    monkeypatch.setattr(factory.settings, "BROWSER_LLM_BASE_URL", "")
    with pytest.raises(ValueError, match="base_url"):
        factory.make_browser_llm()
    monkeypatch.setattr(factory.settings, "BROWSER_LLM_BASE_URL", "http://localhost:11434/v1")
    assert str(factory.make_browser_llm().base_url) == "http://localhost:11434/v1"
