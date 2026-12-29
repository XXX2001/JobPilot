import asyncio
import base64
import json
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from time import monotonic
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from backend.llm.base import LLMCallFailed, LLMJSONError, LLMRateLimitError
from backend.llm.providers.cli_agents import CLAUDE_SYSTEM, ClaudeCLIClient
from backend.llm.providers.openai_compat import OpenAICompatClient

SCHEMA = {
    "type": "object",
    "properties": {"answer": {"type": "string"}},
    "required": ["answer"],
    "additionalProperties": False,
}


@asynccontextmanager
async def server(*, status=200, content='{"answer":"Mira"}', finish="stop", slow=False):
    requests, tasks = [], set()

    async def handle(reader, writer):
        tasks.add(asyncio.current_task())
        try:
            head = (await reader.readuntil(b"\r\n\r\n")).decode()
            length = next(
                (
                    int(line.split(":", 1)[1])
                    for line in head.splitlines()
                    if line.lower().startswith("content-length:")
                ),
                0,
            )
            body = await reader.readexactly(length)
            requests.append(json.loads(body) if body else head.splitlines()[0])
            if head.startswith("GET"):
                result = {"object": "list", "data": [{"id": "first"}, {"id": "second"}]}
            else:
                result = {
                    "choices": [
                        {
                            "index": 0,
                            "finish_reason": finish,
                            "message": {"role": "assistant", "content": content},
                        }
                    ]
                }
            if status != 200:
                result = {"error": {"message": "private reply and prompt", "type": "failure"}}
            raw = json.dumps(result).encode()
            writer.write(
                f"HTTP/1.1 {status} Result\r\nContent-Type: application/json\r\n"
                f"Content-Length: {len(raw)}\r\nConnection: close\r\n\r\n".encode()
            )
            if slow:
                for byte in raw:
                    writer.write(bytes([byte]))
                    await writer.drain()
                    await asyncio.sleep(0.01)
            else:
                writer.write(raw)
                await writer.drain()
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()
            tasks.discard(asyncio.current_task())

    listener = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = listener.sockets[0].getsockname()[1]
    client = OpenAICompatClient(model="test-model", base_url=f"http://127.0.0.1:{port}/v1")
    try:
        yield client, requests
    finally:
        await client._client.close()
        listener.close()
        await listener.wait_closed()
        pending = list(tasks)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)


async def test_schema_and_image_reach_the_server():
    async with server() as (client, requests):
        assert await client.complete_json("First name", SCHEMA, b"png") == {"answer": "Mira"}
        assert len(requests) == 1
        request = requests[0]
        assert request["response_format"] == {
            "type": "json_schema",
            "json_schema": {"name": "answer", "strict": True, "schema": SCHEMA},
        }
        assert request["messages"] == [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "First name"},
                    {
                        "type": "image_url",
                        "image_url": {
                            "url": "data:image/png;base64," + base64.b64encode(b"png").decode()
                        },
                    },
                ],
            }
        ]
        assert request["chat_template_kwargs"] == {"reasoning_effort": "low"}
        assert request["model"] == client.model == "test-model"
        with pytest.raises(AttributeError):
            client.model = "changed"


@pytest.mark.parametrize(
    "status,error,message",
    [
        (429, LLMRateLimitError, "rate limit"),
        (400, LLMCallFailed, "the model server answered HTTP 400"),
        (500, LLMCallFailed, "the model server answered HTTP 500"),
    ],
)
@pytest.mark.parametrize("method", ["complete_json", "served_models"])
async def test_errors_are_private_and_not_retried(status, error, message, method):
    async with server(status=status) as (client, requests):
        with pytest.raises(error) as exc:
            if method == "complete_json":
                await client.complete_json("private prompt", SCHEMA)
            else:
                await client.served_models()
        assert message in str(exc.value)
        assert all(s not in str(exc.value) for s in ("127.0.0.1", "private", "/v1"))
        assert exc.value.__suppress_context__
        assert len(requests) == 1


@pytest.mark.parametrize(
    "content,finish",
    [
        (None, "stop"),
        ("", "stop"),
        ("private invalid reply", "stop"),
        ("[]", "stop"),
        ('{"answer":"Mira"}', "length"),
    ],
)
async def test_bad_json_does_not_repeat_the_answer(content, finish):
    async with server(content=content, finish=finish) as (client, requests):
        with pytest.raises(LLMJSONError) as exc:
            await client.complete_json("First name", SCHEMA)
        assert "private" not in str(exc.value) and "Mira" not in str(exc.value)
        assert len(requests) == 1


async def test_total_timeout_with_slow_server():
    async with server(slow=True) as (client, requests):
        started = monotonic()
        with pytest.raises(LLMCallFailed, match="timed out after 0.1 s"):
            await client.complete_json("First name", SCHEMA, timeout=0.1)
        assert monotonic() - started < 1 and len(requests) == 1


async def test_served_models():
    async with server() as (client, requests):
        assert await client.served_models() == ["first", "second"]
        assert requests == ["GET /v1/models HTTP/1.1"]


async def test_connection_error_does_not_include_address():
    async with server() as (client, _):
        pass
    # The listener is closed, but a fresh SDK client can still attempt the local port.
    fresh = OpenAICompatClient(model="test", base_url=client._base_url)
    try:
        with pytest.raises(LLMCallFailed, match="^could not reach the model server$"):
            await fresh.complete_json("First name", SCHEMA)
    finally:
        await fresh._client.close()


@pytest.fixture
def fake_cli(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    capture = tmp_path / "capture.json"

    def write(events, *, exit_code=0, delay=0):
        executable = tmp_path / "claude"
        executable.write_text(
            f"#!{sys.executable}\n"
            "import json, os, sys, time\n"
            "from pathlib import Path\n"
            "record = {'argv': sys.argv[1:], 'stdin': sys.stdin.read(), "
            "'cwd': os.getcwd(), 'files': os.listdir('.')}\n"
            f"Path({str(capture)!r}).write_text(json.dumps(record))\n"
            f"time.sleep({delay!r})\n"
            + "\n".join(f"print({json.dumps(event)!r}, flush=True)" for event in events)
            + f"\nsys.exit({exit_code})\n",
            encoding="utf-8",
        )
        executable.chmod(0o755)
        return capture

    return write


async def test_claude_argv_stdin_image_and_empty_cwd(fake_cli):
    capture = fake_cli(
        [
            {"type": "result", "structured_output": {"answer": "old"}},
            {"type": "assistant"},
            {"type": "result", "structured_output": {"answer": "Mira"}},
            {"type": "status"},
        ]
    )
    client = ClaudeCLIClient(model="test-model")
    assert await client.complete_json('First "name"\nplease', SCHEMA, b"png") == {"answer": "Mira"}
    record = json.loads(capture.read_text())
    assert record["argv"] == [
        "-p",
        "--input-format",
        "stream-json",
        "--output-format",
        "stream-json",
        "--verbose",
        "--tools",
        "",
        "--setting-sources",
        "",
        "--strict-mcp-config",
        "--no-session-persistence",
        "--model",
        "test-model",
        "--system-prompt",
        CLAUDE_SYSTEM,
        "--json-schema",
        json.dumps(SCHEMA, separators=(",", ":")),
    ]
    assert record["stdin"].endswith("\n") and len(record["stdin"].splitlines()) == 1
    assert json.loads(record["stdin"]) == {
        "type": "user",
        "message": {
            "role": "user",
            "content": [
                {"type": "text", "text": 'First "name"\nplease'},
                {
                    "type": "image",
                    "source": {
                        "type": "base64",
                        "media_type": "image/png",
                        "data": base64.b64encode(b"png").decode(),
                    },
                },
            ],
        },
    }
    assert record["files"] == [] and not Path(record["cwd"]).exists()
    assert client.model == "test-model"
    with pytest.raises(AttributeError):
        client.model = "changed"


@pytest.mark.parametrize(
    "events",
    [
        [],
        [{"type": "assistant"}],
        [{"type": "result", "structured_output": []}],
        [{"type": "result"}],
    ],
)
async def test_claude_invalid_result(fake_cli, events):
    fake_cli(events)
    with pytest.raises(LLMJSONError):
        await ClaudeCLIClient().complete_json("First name", SCHEMA)


@pytest.mark.parametrize("exit_code", [0, 1])
async def test_stream_error_on_nonzero_exit(fake_cli, exit_code):
    fake_cli(
        [{"type": "system"}, {"type": "result", "is_error": True, "result": "usage exhausted"}],
        exit_code=exit_code,
    )
    with pytest.raises(LLMCallFailed, match="usage exhausted"):
        await ClaudeCLIClient().complete_json("First name", SCHEMA)


async def test_claude_timeout(fake_cli):
    fake_cli([], delay=5)
    with pytest.raises(LLMCallFailed, match="timed out"):
        await ClaudeCLIClient().complete_json("First name", SCHEMA, timeout=0.05)


def test_locks_are_per_loop_and_key():
    from backend.llm.providers.cli_agents import one_at_a_time

    async def check():
        a = one_at_a_time("first")
        assert a is one_at_a_time("first") and a is not one_at_a_time("second")
        return a

    assert asyncio.run(check()) is not asyncio.run(check())


async def test_claude_wait_for_lock_is_outside_timeout(fake_cli):
    fake_cli([{"type": "result", "structured_output": {"answer": "Mira"}}], delay=0.12)
    a, b = ClaudeCLIClient(), ClaudeCLIClient()
    started = monotonic()
    results = await asyncio.gather(
        a.complete_json("One", SCHEMA, timeout=0.22), b.complete_json("Two", SCHEMA, timeout=0.22)
    )
    assert results == [{"answer": "Mira"}] * 2
    assert monotonic() - started >= 0.24


async def test_openai_wait_for_lock_is_outside_timeout():
    from backend.llm.providers.cli_agents import one_at_a_time

    async with server() as (client, requests):
        lock = one_at_a_time(("openai", str(client._client.base_url)))
        async with lock:
            # The wait is longer than the limit; the limit leaves room for a first request,
            # which took more than 0.1 s when this test ran alone.
            task = asyncio.create_task(client.complete_json("First name", SCHEMA, timeout=1))
            await asyncio.sleep(1.2)
            assert not task.done() and requests == []
        assert await task == {"answer": "Mira"}


@pytest.mark.parametrize("method", ["complete_json", "served_models"])
async def test_sdk_options_and_private_unknown_error(monkeypatch, method):
    from types import SimpleNamespace

    class Fake:
        base_url = "unused"

        def with_options(self, **kw):
            assert kw == {"max_retries": 0, "timeout": 10 if method == "served_models" else 45}
            return self

        async def fail(self, **kw):
            raise RuntimeError("private prompt and reply")

        async def close(self):
            pass

    async with server() as (client, _):
        original = client._client
        fake = Fake()
        fake.models = SimpleNamespace(list=fake.fail)
        fake.chat = SimpleNamespace(completions=SimpleNamespace(create=fake.fail))
        monkeypatch.setattr(client, "_client", fake)
        try:
            with pytest.raises(LLMCallFailed, match="^RuntimeError$") as exc:
                if method == "served_models":
                    await client.served_models()
                else:
                    await client.complete_json("First name", SCHEMA)
            assert exc.value.__suppress_context__
        finally:
            await original.close()


async def test_served_models_total_timeout(monkeypatch):
    from backend.llm.providers import openai_compat

    timeout = asyncio.timeout
    limits = []

    def short_limit(seconds):
        limits.append(seconds)
        return timeout(0.1)

    async with server(slow=True) as (client, requests):
        monkeypatch.setattr(openai_compat.asyncio, "timeout", short_limit)
        with pytest.raises(LLMCallFailed, match="^timed out after 10 s$"):
            await client.served_models()
        assert limits == [10] and len(requests) == 1


async def test_claude_without_image_and_nonzero_stream_uses_last_result(fake_cli):
    capture = fake_cli(
        [
            {"type": "result", "is_error": True, "result": "old error"},
            {"type": "result", "is_error": True, "result": "current error"},
            {"type": "status"},
        ],
        exit_code=1,
    )
    with pytest.raises(LLMCallFailed, match="current error") as exc:
        await ClaudeCLIClient().complete_json("First name", SCHEMA)
    assert "old error" not in str(exc.value)
    message = json.loads(json.loads(capture.read_text())["stdin"])["message"]
    assert message["content"] == [{"type": "text", "text": "First name"}]


@pytest.mark.parametrize("choices", [[], [None], [SimpleNamespace(message=None)]])
async def test_malformed_envelope_is_an_invalid_answer(monkeypatch, choices):
    client = OpenAICompatClient(api_key="k", model="m", base_url="http://127.0.0.1:9/v1")
    create = AsyncMock(return_value=SimpleNamespace(choices=choices))
    completions = SimpleNamespace(completions=SimpleNamespace(create=create))
    fake = SimpleNamespace(
        base_url="x", with_options=lambda **kw: SimpleNamespace(chat=completions)
    )
    monkeypatch.setattr(client, "_client", fake)
    with pytest.raises(LLMJSONError):
        await client.complete_json("First name", SCHEMA)
