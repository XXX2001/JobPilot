"""The record of model calls: what a call writes, and what the summary adds up."""

import asyncio
import json
import sys
from datetime import UTC, datetime

import pytest

from backend.llm import usage
from backend.llm.base import LLMCallFailed
from backend.llm.providers.cli_agents import ClaudeCLIClient

RESULT = {
    "type": "result", "is_error": False, "result": "hello", "structured_output": {"answer": 4},
    "duration_api_ms": 900, "num_turns": 2, "total_cost_usd": 0.0125,
    "usage": {"input_tokens": 3, "cache_creation_input_tokens": 40,
              "cache_read_input_tokens": 4000, "output_tokens": 56,
              "output_tokens_details": {"thinking_tokens": 12}},
    "modelUsage": {"claude-sonnet-x": {"inputTokens": 3}},
}


@pytest.fixture
def folder(tmp_path, monkeypatch):
    monkeypatch.setattr(usage, "_folder", lambda: tmp_path / "usage")
    return tmp_path / "usage"


@pytest.fixture
def claude(tmp_path, monkeypatch):
    def write(body):
        executable = tmp_path / "claude"
        executable.write_text(f"#!{sys.executable}\nimport sys, time\nsys.stdin.read()\n" + body)
        executable.chmod(0o755)

    monkeypatch.setenv("PATH", str(tmp_path), prepend=":")
    return write


def _lines(folder):
    return [json.loads(raw) for path in sorted(folder.glob("*.jsonl"))
            for raw in path.read_text().splitlines()]


async def test_a_text_call_is_recorded_with_its_purpose_and_counts(folder, claude):
    claude(f"print({json.dumps(RESULT)!r})\n")
    client = ClaudeCLIClient("sonnet")
    with usage.purpose("shortlist"):
        assert await client.generate_text("secret prompt") == "hello"
    (line,) = _lines(folder)
    assert line["purpose"] == "shortlist" and line["provider"] == "claude" and line["ok"]
    assert line["model"] == "sonnet" and line["served_model"] == "claude-sonnet-x"
    assert (line["input_tokens"], line["cache_write_tokens"], line["cache_read_tokens"],
            line["output_tokens"]) == (3, 40, 4000, 56)
    assert line["cost_usd"] == 0.0125 and line["turns"] == 2 and line["api_ms"] == 900
    assert line["thinking_tokens"] == 12
    assert client.last_usage == (4043, 56)
    # Numbers and labels only.
    assert "secret" not in json.dumps(line) and "hello" not in json.dumps(line)


async def test_a_form_call_reads_the_last_result_event_and_marks_the_image(folder, claude):
    events = [{"type": "system"}, {"type": "assistant"}, RESULT]
    claude("".join(f"print({json.dumps(event)!r})\n" for event in events))
    client = ClaudeCLIClient("sonnet")
    answer = await client.complete_json("form", {"type": "object"}, image=b"png")
    assert answer == {"answer": 4}
    (line,) = _lines(folder)
    assert line["image"] is True and line["purpose"] == "other" and line["turns"] == 2
    assert client.last_usage == (4043, 56)


async def test_a_count_that_is_no_number_is_left_out_and_fails_nothing(folder, claude):
    """CI: a test double gave its token counts as objects, and the text call failed on them."""
    odd = RESULT | {"num_turns": 2, "total_cost_usd": True, "duration_api_ms": None,
                    "modelUsage": None,
                    "usage": {"input_tokens": {}, "output_tokens": "many",
                              "output_tokens_details": None, "cache_read_input_tokens": 7}}
    claude(f"print({json.dumps(odd)!r})\nprint(end='')\n")
    assert await ClaudeCLIClient("sonnet").generate_text("x") == "hello"
    claude(f"print({json.dumps(RESULT | {'usage': None})!r})\n")
    assert await ClaudeCLIClient("sonnet").generate_text("x") == "hello"
    line, bare = _lines(folder)
    assert line["turns"] == 2 and line["cache_read_tokens"] == 7 and bare["turns"] == 2
    assert not {"input_tokens", "output_tokens", "cost_usd", "served_model"} & set(line)
    assert usage.Counts.model_validate({"cost_usd": float("nan")}).cost_usd is None


async def test_a_failed_call_is_recorded_without_counts(folder, claude):
    claude("sys.stderr.write('boom')\nsys.exit(3)\n")
    client = ClaudeCLIClient("sonnet")
    with pytest.raises(LLMCallFailed):
        await client.generate_text("x")
    (line,) = _lines(folder)
    assert line["ok"] is False and "exited with 3" in line["error"]
    assert "input_tokens" not in line and client.last_usage is None


async def test_a_call_that_the_caller_gives_up_on_is_recorded_as_cancelled(folder, claude):
    claude("time.sleep(30)\n")
    client = ClaudeCLIClient("sonnet")
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.5):
            await client.generate_text("x")
    (line,) = _lines(folder)
    assert line["ok"] is False and line["error"] == "cancelled" and line["seconds"] < 10


async def test_an_error_result_counts_as_failed_and_keeps_its_counts(folder, claude):
    claude(f"print({json.dumps({**RESULT, 'is_error': True, 'result': 'limit'})!r})\n")
    with pytest.raises(LLMCallFailed):
        await ClaudeCLIClient("sonnet").generate_text("x")
    (line,) = _lines(folder)
    assert line["ok"] is False and line["output_tokens"] == 56


def test_the_innermost_purpose_counts_and_is_restored(folder):
    def call():
        usage.record(provider="claude", model="dir/sonnet", seconds=1)

    with usage.purpose("cv"):
        with usage.purpose("job context"):
            call()
        call()
    call()
    assert [line["purpose"] for line in _lines(folder)] == ["job context", "cv", "other"]


def test_summary_adds_up_today_by_purpose_and_by_day(folder):
    folder.mkdir()
    rows = [
        {"t": "2026-11-30T23:59:00+00:00", "purpose": "form step", "model": "sonnet",
         "ok": True, "seconds": 2, "input_tokens": 10, "output_tokens": 1, "cost_usd": 0.01},
        {"t": "2026-12-01T08:00:00+00:00", "purpose": "form step", "model": "sonnet",
         "ok": True, "seconds": 4.5, "cache_read_tokens": 4000, "output_tokens": 90,
         "cost_usd": 0.02},
        {"t": "2026-12-01T08:01:00+00:00", "purpose": "form text", "model": "sonnet",
         "served_model": "claude-sonnet-x", "ok": False, "seconds": 45, "error": "cancelled"},
    ]
    (folder / "calls-2026-11.jsonl").write_text(json.dumps(rows[0]) + "\nnot json\n")
    (folder / "calls-2026-12.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows[1:]))
    now = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
    found = usage.summary(2, now=now).model_dump()
    assert found["today"] == {
        "calls": 2, "failed": 1, "seconds": 49.5, "cost_usd": 0.02, "input_tokens": 0,
        "cache_write_tokens": 0, "cache_read_tokens": 4000, "output_tokens": 90,
    }
    assert [(row["name"], row["calls"]) for row in found["by_purpose"]] == [
        ("form step", 1), ("form text", 1)]
    assert [row["name"] for row in found["by_model"]] == ["claude-sonnet-x", "sonnet"]
    assert [(row["name"], row["calls"]) for row in found["by_day"]] == [
        ("2026-11-30", 1), ("2026-12-01", 2)]
    assert len(found["recent"]) == 3
    assert usage.summary(1, now=now).model_dump()["by_day"] == [
        {"name": "2026-12-01", **found["today"]}]


def test_no_record_yet_gives_an_empty_summary(folder):
    found = usage.summary(7).model_dump()
    assert found["today"]["calls"] == 0 and found["recent"] == [] and found["by_day"] == []


def test_a_record_that_cannot_be_written_does_not_fail_the_call(tmp_path, monkeypatch):
    blocked = tmp_path / "file"
    blocked.write_text("")
    monkeypatch.setattr(usage, "_folder", lambda: blocked / "usage")
    usage.record(provider="claude", model="sonnet", seconds=1)
    assert usage.summary(1).today.calls == 0


async def test_claude_gets_a_short_system_prompt_and_no_prompt_cache(folder, tmp_path, monkeypatch):
    """Measured 2026-12-29: 11,000 tokens a form step with the assistant's prompt, 7,800 so."""
    from backend.llm.providers.cli_agents import CLAUDE_SYSTEM

    seen = tmp_path / "seen.json"
    executable = tmp_path / "claude"
    executable.write_text(
        f"#!{sys.executable}\nimport json, os, sys\nsys.stdin.read()\n"
        f"open({str(seen)!r}, 'a').write(json.dumps({{'argv': sys.argv[1:], "
        "'cache': os.environ.get('DISABLE_PROMPT_CACHING')}) + '\\n')\n"
        f"print({json.dumps(RESULT)!r})\n")
    executable.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path), prepend=":")
    client = ClaudeCLIClient("sonnet")
    await client.generate_text("x")
    await client.complete_json("page", {"type": "object"})
    await client.complete_json("page", {"type": "object"}, system="Fill in the form.")
    calls = [json.loads(raw) for raw in seen.read_text().splitlines()]
    assert [call["cache"] for call in calls] == ["1", "1", "1"]
    prompts = [call["argv"][call["argv"].index("--system-prompt") + 1] for call in calls]
    assert prompts == [CLAUDE_SYSTEM, CLAUDE_SYSTEM, "Fill in the form."]


async def test_the_form_gives_its_instructions_apart_only_to_a_client_that_takes_them():
    from backend.applier.harness import form_model

    class Client:
        model = "m"

        def __init__(self, takes):
            self.takes_system, self.calls = takes, []

        async def complete_json(self, text, schema, image=None, timeout=45, **more):
            self.calls.append((text, more))
            return {"page_kind": "application_form", "operation": "DONE", "target": "none",
                    "value_source": "none"}

    snap = {"url": "https://jobs.example.com", "title": "t", "text": "", "actions": []}
    for takes in (True, False):
        client = Client(takes)
        chain = form_model.ModelChain([client], max_calls=20)
        await chain.step(snap, "apply", [], [], None)
        text, _, _ = form_model.build_question(snap, "apply", [], [], set())
        sent, more = client.calls[0]
        if takes:
            assert more == {"system": form_model._INSTRUCTIONS} and sent.startswith("Goal: ")
            assert form_model._INSTRUCTIONS not in sent
            assert form_model._INSTRUCTIONS + "\n\n" + sent == text
        else:
            assert more == {} and sent == text
