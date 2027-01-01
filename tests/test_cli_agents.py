"""The CLI clients stay offline here: every subprocess runs a temporary fake executable."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import signal
import sys
from copy import deepcopy
from pathlib import Path
from time import monotonic
from unittest.mock import Mock

import pytest
from pydantic import BaseModel, SecretStr

from backend.config import settings
from backend.llm import factory
from backend.llm.base import LLMCallFailed, LLMClient, LLMJSONError
from backend.llm.providers.cli_agents import (
    CLAUDE_SYSTEM,
    ClaudeCLIClient,
    CodexCLIClient,
    one_at_a_time,
)

both = pytest.mark.parametrize(
    "name,client_cls", [("claude", ClaudeCLIClient), ("codex", CodexCLIClient)]
)
KEYS = ("PYTHONPATH", "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "LLM_API_KEY", "BROWSER_LLM_API_KEY")


class Detail(BaseModel):
    value: int = 4


class Answer(BaseModel):
    details: list[Detail] | None = None


DETAILS = {"details": [{"value": 4}]}


@pytest.fixture
def fake_cli(tmp_path, monkeypatch):
    """``fake_cli(name, body)`` writes the program and returns the record of its last call."""
    monkeypatch.setenv("PATH", str(tmp_path))
    capture = tmp_path / "capture.json"

    def write(name, body):
        executable = tmp_path / name
        executable.write_text(
            f"#!{sys.executable}\n"
            "import json, os, sys, time\n"
            "from pathlib import Path\n"
            "args = sys.argv[1:]\n"
            "record = {'argv': args, 'stdin': sys.stdin.read(), 'cwd': os.getcwd(), "
            "'files': os.listdir('.'), 'pid': os.getpid(), 'sid': os.getsid(0), "
            "'pgid': os.getpgrp(), 'env': dict(os.environ)}\n"
            "if '--output-schema' in args:\n"
            "    schema_path = Path(args[args.index('--output-schema') + 1])\n"
            "    record['schema'] = json.loads(schema_path.read_text())\n"
            f"capture = Path({str(capture)!r})\n"
            "capture.write_text(json.dumps(record))\n" + body,
            encoding="utf-8",
        )
        executable.chmod(0o755)
        return capture

    return write


def _events(*events):
    return "".join(f"print({json.dumps(event)!r}, flush=True)\n" for event in events)


def _answer(name, text="", structured=None):
    if name == "codex":
        text = json.dumps(structured) if structured is not None else text
        return f"Path(args[args.index('-o') + 1]).write_text({text!r})\n"
    return _events({"type": "system"}, {"type": "result", "result": text}
                   | ({"structured_output": structured} if structured is not None else {}))


def _after(record, flag):
    return record["argv"][record["argv"].index(flag) + 1]


async def test_claude_sees_the_text_and_nothing_of_this_computer(fake_cli):
    capture = fake_cli("claude", _events(
        {"type": "result", "structured_output": {"answer": "old"}},
        {"type": "assistant"},
        {"type": "result", "structured_output": {"answer": "Mira"}},
        {"type": "status"},
    ))
    client = ClaudeCLIClient(model="test-model")
    schema = {"type": "object"}
    assert await client.complete_json('First "name"\nplease', schema, b"png") == {
        "answer": "Mira"}
    record = json.loads(capture.read_text())
    assert record["argv"] == [
        "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
        "--tools", "", "--setting-sources", "", "--strict-mcp-config",
        "--no-session-persistence", "--model", "test-model", "--system-prompt", CLAUDE_SYSTEM,
        "--json-schema", '{"type":"object"}',
    ]
    assert len(record["stdin"].splitlines()) == 1
    assert json.loads(record["stdin"])["message"]["content"] == [
        {"type": "text", "text": 'First "name"\nplease'},
        {"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                     "data": base64.b64encode(b"png").decode()}},
    ]
    assert record["files"] == [] and not Path(record["cwd"]).exists()


async def test_codex_reads_and_runs_nothing(fake_cli):
    capture = fake_cli("codex", _answer("codex", "hello"))
    assert await CodexCLIClient().generate_text("the text") == "hello"
    record = json.loads(capture.read_text())
    assert "--ignore-user-config" in record["argv"] and "--ephemeral" in record["argv"]
    assert "--model" not in record["argv"] and _after(record, "-s") == "read-only"
    assert {value for flag, value in zip(record["argv"], record["argv"][1:], strict=False)
            if flag == "--disable"} == {
        "browser_use", "browser_use_external", "computer_use", "in_app_browser", "apps"}
    assert record["cwd"] == _after(record, "-C") and not Path(record["cwd"]).exists()
    assert record["files"] == [] and record["stdin"].endswith("browse.\nthe text")
    await CodexCLIClient(model="test-model").generate_text("hello")
    assert _after(json.loads(capture.read_text()), "--model") == "test-model"


@both
async def test_text_and_json_come_back(fake_cli, name, client_cls):
    client = client_cls()
    assert isinstance(client, LLMClient)
    fake_cli(name, _answer(name, "hello"))
    assert await client.generate_text("hi") == "hello"
    capture = fake_cli(name, _answer(name, structured=DETAILS))
    assert await client.generate_json("hi", Answer) == Answer(details=[Detail()])
    record = json.loads(capture.read_text())
    if name == "claude":
        assert json.loads(_after(record, "--json-schema")) == Answer.model_json_schema()


async def test_codex_gets_its_strict_form_of_a_schema(fake_cli):
    """Codex takes no default and wants every name as required, at each depth."""
    capture = fake_cli("codex", _answer("codex", "{}"))
    default = {"type": "object", "additionalProperties": True,
               "properties": {"default": {"type": "integer", "default": 4}}}
    schema = {"type": "object", "$defs": {"D": default}, "properties": {
        "answers": {"type": "array", "items": {"anyOf": [{"type": "null"}, default]}}}}
    before = deepcopy(schema)
    await CodexCLIClient().generate_text("answer", response_schema=schema)
    assert schema == before
    strict = {"type": "object", "additionalProperties": False, "required": ["default"],
              "properties": {"default": {"type": "integer"}}}
    assert json.loads(capture.read_text())["schema"] == {
        "type": "object", "additionalProperties": False, "required": ["answers"],
        "$defs": {"D": strict}, "properties": {
            "answers": {"type": "array", "items": {"anyOf": [{"type": "null"}, strict]}}}}


@both
async def test_no_key_of_the_app_reaches_the_cli(fake_cli, monkeypatch, name, client_cls):
    for key in KEYS:
        monkeypatch.setenv(key, "must-not-reach-child")
    capture = fake_cli(name, _answer(name, "hello"))
    await client_cls().generate_text("hello")
    child = json.loads(capture.read_text())["env"]
    assert not set(KEYS) & set(child) and child["HOME"] == os.environ["HOME"]


@pytest.mark.parametrize("name, body, error, message", [
    ("claude", "sys.stderr.write('x' * 5000 + 'the tail'); sys.exit(2)", LLMCallFailed,
     "exited with 2: x+the tail$"),
    ("codex", "print('no JSON'); sys.stderr.write('the tail'); sys.exit(2)", LLMCallFailed,
     "the tail"),
    ("claude", _events({"type": "result", "is_error": True, "result": "old"},
                       {"type": "result", "is_error": True, "result": "sign in"}, [])
     + "sys.exit(1)", LLMCallFailed, "sign in"),
    ("claude", _events({"type": "result", "is_error": True, "result": "sign in"}),
     LLMCallFailed, "^sign in$"),
    ("codex", _events({"type": "error", "message": "old"},
                      {"type": "turn.failed", "error": {"message": "final"}},
                      {"type": "thread.started"}) + "sys.exit(1)", LLMCallFailed, ": final$"),
    ("claude", "", LLMJSONError, "Missing"),
    ("claude", _events({"type": "assistant"}), LLMJSONError, "Missing"),
    ("claude", _events({"type": "result", "structured_output": []}), LLMJSONError, "Invalid"),
    ("claude", _events({"type": "result"}), LLMJSONError, "not an object"),
    ("codex", _answer("codex", "not JSON"), LLMJSONError, "not JSON"),
    ("codex", _answer("codex", '{"details": "private"}'), LLMJSONError,
     "^Answer: details does not fit$"),
])
async def test_what_a_failed_call_says(fake_cli, name, body, error, message):
    fake_cli(name, body + "\n")
    client = ClaudeCLIClient() if name == "claude" else CodexCLIClient()
    with pytest.raises(error, match=message) as caught:
        await client.generate_json("hello", Answer)
    assert len(str(caught.value)) < 2500


@pytest.fixture
def cli_process_tree(fake_cli):
    def write(name):
        return fake_cli(
            name,
            "import subprocess\n"
            "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
            "record['grandchild_pid'] = child.pid\n"
            "capture.write_text(json.dumps(record))\n"
            "time.sleep(60)\n",
        )

    return write


async def _wait_for_process_tree(capture):
    async with asyncio.timeout(5):
        while True:
            try:
                record = json.loads(capture.read_text())
                if "grandchild_pid" in record:
                    return record
            except (FileNotFoundError, json.JSONDecodeError):
                pass
            await asyncio.sleep(0.01)


def _is_running(pid):
    # An orphan can remain a zombie until init reaps it; it no longer holds pipes.
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except FileNotFoundError:
        return False


async def _cleanup_process_tree(capture, task):
    # Keep the regression tests bounded and leak-free even against the broken implementation.
    if capture.exists():
        record = json.loads(capture.read_text())
        for key in ("grandchild_pid", "pid"):
            if key in record:
                try:
                    os.kill(record[key], signal.SIGKILL)
                except ProcessLookupError:
                    pass
    await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 5)


@both
async def test_cli_timeout_kills_group_with_grandchild_holding_stdout(
    cli_process_tree, name, client_cls
):
    capture = cli_process_tree(name)
    timeout = 1
    task = asyncio.create_task(client_cls(timeout=timeout).generate_text("hello"))
    try:
        done, _ = await asyncio.wait({task}, timeout=timeout + 6)
        assert task in done, "CLI hung after its timeout with a grandchild holding stdout open"
        with pytest.raises(LLMCallFailed, match="timed out"):
            task.result()
        record = json.loads(capture.read_text())
        assert record["sid"] == record["pgid"] == record["pid"]
        assert not _is_running(record["pid"])
        assert not _is_running(record["grandchild_pid"])
    finally:
        await _cleanup_process_tree(capture, task)


@both
async def test_cli_cancellation_kills_process_group(cli_process_tree, name, client_cls):
    capture = cli_process_tree(name)
    task = asyncio.create_task(client_cls(timeout=60).generate_text("hello"))
    try:
        record = await _wait_for_process_tree(capture)
        task.cancel()
        done, _ = await asyncio.wait({task}, timeout=6)
        assert task in done, "CLI cancellation hung with a grandchild holding stdout open"
        with pytest.raises(asyncio.CancelledError):
            task.result()
        assert record["sid"] == record["pgid"] == record["pid"]
        assert not _is_running(record["pid"])
        assert not _is_running(record["grandchild_pid"])
    finally:
        await _cleanup_process_tree(capture, task)


@both
async def test_a_cli_that_is_not_installed_is_a_failed_call(fake_cli, name, client_cls):
    with pytest.raises(LLMCallFailed, match=f"Could not start {name}"):
        await client_cls().generate_text("hello")


async def test_form_questions_to_claude_go_one_at_a_time_and_the_wait_costs_no_time(fake_cli):
    fake_cli("claude", "time.sleep(0.3)\n" + _answer("claude", structured={"a": 1}))
    started = monotonic()
    assert await asyncio.gather(*(
        ClaudeCLIClient().complete_json("x", {}, timeout=0.55) for _ in range(2)
    )) == [{"a": 1}] * 2
    assert monotonic() - started >= 0.6


def test_a_lock_belongs_to_its_event_loop():
    async def lock():
        assert one_at_a_time("first") is one_at_a_time("first") is not one_at_a_time("second")
        return one_at_a_time("first")

    assert asyncio.run(lock()) is not asyncio.run(lock())


@pytest.fixture
def no_keys(monkeypatch):
    monkeypatch.setattr(settings, "LLM_PROVIDER", "auto")
    monkeypatch.setattr(settings, "BROWSER_LLM_PROVIDER", "openai")
    for name in ("LLM_BASE_URL", "BROWSER_LLM_BASE_URL", "LLM_CLI_MODEL"):
        monkeypatch.setattr(settings, name, "")
    for name in KEYS[1:]:
        monkeypatch.setattr(settings, name, SecretStr(""))


def test_auto_takes_claude_then_codex_then_a_key(fake_cli, no_keys, monkeypatch, tmp_path):
    fake_cli("claude", "")
    fake_cli("codex", "")
    for name in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.setattr(settings, name, SecretStr("test-key"))
    client = factory.make_llm_client()
    assert isinstance(client, ClaudeCLIClient) and client.model == "sonnet"
    (tmp_path / "claude").unlink()
    assert isinstance(factory.make_llm_client(), CodexCLIClient)
    (tmp_path / "codex").unlink()
    assert type(factory.make_llm_client()).__name__ == "OpenAICompatClient"
    monkeypatch.setattr(settings, "OPENAI_API_KEY", SecretStr(""))
    assert type(factory.make_llm_client()).__name__ == "AnthropicClient"
    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", SecretStr(""))
    assert settings.validate_runtime_config() == [] and not settings.writing_model_available()
    with pytest.raises(ValueError, match="^no writing model$"):
        factory.make_llm_client()


def test_lifespan_without_writing_model_keeps_services_available(fake_cli, no_keys, capfd):
    from starlette.testclient import TestClient

    from backend.main import app

    with TestClient(app) as client:
        assert client.get("/api/health").json()["llm_key_set"] is False
        assert app.state.apply_engine is not None
        assert app.state.batch_runner is not None
        with pytest.raises(LLMCallFailed, match="no writing model"):
            asyncio.run(app.state.llm.generate_text("hello"))
    stderr = capfd.readouterr().err
    assert "no writing model" in stderr
    assert "Tier 2 disabled" in stderr


@pytest.mark.parametrize("mode", ["auto", "assisted"])
async def test_tier2_skips_unconfigured_browser_llm(monkeypatch, caplog, mode):
    from backend.applier import assisted_apply, auto_apply

    module = auto_apply if mode == "auto" else assisted_apply
    strategy_cls = (
        auto_apply.AutoApplyStrategy if mode == "auto" else assisted_apply.AssistedApplyStrategy
    )
    monkeypatch.setattr(module, "_BROWSER_USE_AVAILABLE", True)
    monkeypatch.setattr(module, "Agent", Mock())
    build_browser = Mock(side_effect=AssertionError("Tier 2 must not open a browser"))
    monkeypatch.setattr(module, "build_browser", build_browser)
    monkeypatch.setattr(
        factory, "make_browser_llm", Mock(side_effect=ValueError("no browser model"))
    )
    strategy = strategy_cls.__new__(strategy_cls)
    strategy._form_filler = None
    kwargs = {"job_id": 1} if mode == "auto" else {}
    result = await strategy.apply(apply_url="https://example.com/apply", **kwargs)
    assert result.status == "awaiting_user_submission"
    assert result.next_action_url == "https://example.com/apply"
    assert "Tier 2 disabled" in caplog.text
    build_browser.assert_not_called()
