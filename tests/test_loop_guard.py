"""A piece of work that never ends stops itself, and nothing else."""

import asyncio
import re
import signal
import time

import pytest

from backend.utils import loop_guard as guard


def endless():
    _text = "the words of a page"
    while True:
        re.search("x", "y" * 1000)


@pytest.fixture
def quick(monkeypatch, tmp_path):
    """A short limit, and this file counts as code of JobPilot."""
    monkeypatch.setattr(guard, "LIMIT_S", 0.3)
    monkeypatch.setattr(guard, "_BEAT_S", 0.05)
    monkeypatch.setattr(guard, "_OURS", __file__.rsplit("/", 1)[0])


async def test_endless_work_is_ended_and_the_others_go_on(quick, caplog):
    beats = []

    async def other():
        while True:
            beats.append(time.monotonic())
            await asyncio.sleep(0.05)

    async def form():
        await asyncio.sleep(0)
        endless()

    async with guard.loop_guard():
        running = asyncio.create_task(other())
        with pytest.raises(guard.LoopBlocked, match="test_loop_guard.py:"):
            await asyncio.create_task(form())
        seen = len(beats)
        await asyncio.sleep(0.2)
        assert len(beats) > seen
        running.cancel()
    assert "endless" in caplog.text and "the words of a page" not in caplog.text


async def test_work_that_catches_the_first_stop_is_stopped_again(quick):
    stopped = []
    async with guard.loop_guard():
        for _ in range(2):
            try:
                endless()
            except RuntimeError as exc:
                stopped.append(exc)
    assert len(stopped) == 2


async def test_a_slow_answer_is_no_blocked_loop_and_the_timer_ends_with_the_guard(quick):
    before = signal.getsignal(signal.SIGALRM)
    async with guard.loop_guard():
        await asyncio.sleep(0.7)  # longer than the limit, but the loop runs
    assert signal.getitimer(signal.ITIMER_REAL) == (0.0, 0.0)
    assert signal.getsignal(signal.SIGALRM) is before


async def test_code_of_others_is_not_stopped(quick, monkeypatch):
    monkeypatch.setattr(guard, "_OURS", "/nowhere")
    async with guard.loop_guard():
        end = time.monotonic() + 0.7
        while time.monotonic() < end:
            pass
    assert time.monotonic() >= end
