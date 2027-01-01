"""Suspend inhibitors keep only their pipe's lifetime, using an isolated stub."""

import asyncio
import importlib
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest


@pytest.fixture
def inhibitor(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    marker = tmp_path / "inhibitor.pid"
    script = bin_dir / "gnome-session-inhibit"
    script.write_text(f"#!{sys.executable}\n" + '''
import os, subprocess, sys
from pathlib import Path
Path(os.environ["INHIBITOR_PID"]).write_text(str(os.getpid()))
assert sys.argv[1:5] == ["--app-id", "jobpilot", "--inhibit", "suspend:idle"]
assert sys.argv[5] == "--reason"
assert sys.argv[-1] == "cat"
subprocess.run([sys.argv[-1]], check=True)
''')
    script.chmod(0o755)
    (bin_dir / "cat").symlink_to(shutil.which("cat"))
    monkeypatch.setenv("PATH", str(bin_dir))
    monkeypatch.setenv("INHIBITOR_PID", str(marker))
    return marker, script


def running(pid):
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except FileNotFoundError:
        return False


async def started(marker):
    for _ in range(200):
        if marker.exists() and marker.read_text():
            return int(marker.read_text())
        await asyncio.sleep(0.01)
    pytest.fail("inhibitor did not start")


async def test_inhibitor_ends_after_error(inhibitor):
    from backend.monitor.awake import stay_awake

    marker, _ = inhibitor
    error = ValueError("body failed")
    with pytest.raises(ValueError, match="body failed") as caught:  # noqa: PT012
        async with stay_awake("Working on a form"):
            pid = await started(marker)
            assert running(pid)
            raise error
    assert caught.value is error
    assert not running(pid)


async def test_the_hold_of_the_active_hours_lasts_until_it_is_not_wanted(inhibitor):
    from backend.monitor.awake import keep_awake

    marker, _ = inhibitor
    await keep_awake(True)
    pid = await started(marker)
    await keep_awake(True)
    assert running(pid) and int(marker.read_text()) == pid  # one hold, not one for each look
    os.kill(pid, signal.SIGKILL)  # the desktop session ended
    marker.unlink()
    while running(pid):
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.1)
    await keep_awake(True)
    again = await started(marker)
    assert again != pid and running(again)
    await keep_awake(False)
    assert not running(again)
    await keep_awake(False)


async def test_inhibitor_ends_on_cancellation(inhibitor):
    from backend.monitor.awake import stay_awake

    marker, _ = inhibitor

    async def work():
        async with stay_awake("Waiting for the owner"):
            await asyncio.Event().wait()

    task = asyncio.create_task(work())
    pid = await started(marker)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not running(pid)


@pytest.mark.parametrize("missing", ["gnome-session-inhibit", "cat"])
async def test_missing_program_does_nothing(inhibitor, missing):
    from backend.monitor.awake import stay_awake

    marker, script = inhibitor
    (script.parent / missing).unlink()
    async with stay_awake("Working"):
        pass
    assert not marker.exists()


async def test_a_program_that_cannot_start_does_not_stop_the_work(inhibitor):
    from backend.monitor.awake import stay_awake

    marker, script = inhibitor
    script.write_text("#!/no/such/shell\n")
    async with stay_awake("Working"):
        done = True
    assert done and not marker.exists()


async def test_stubborn_inhibitor_is_killed(inhibitor):
    from backend.monitor.awake import stay_awake

    marker, script = inhibitor
    script.write_text(f"#!{sys.executable}\n" + '''
import os, time
from pathlib import Path
Path(os.environ["INHIBITOR_PID"]).write_text(str(os.getpid()))
time.sleep(30)
''')
    async with stay_awake("Working"):
        pid = await started(marker)
    assert not running(pid)


def test_inhibitor_ends_when_parent_is_killed(inhibitor):
    importlib.import_module("backend.monitor.awake")
    marker, _ = inhibitor
    code = '''
import asyncio
from backend.monitor.awake import stay_awake
async def main():
    async with stay_awake("Working"):
        await asyncio.Event().wait()
asyncio.run(main())
'''
    with subprocess.Popen([sys.executable, "-c", code], env=os.environ.copy()) as parent:
        pid = None
        try:
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                if marker.exists() and marker.read_text():
                    pid = int(marker.read_text())
                    break
                time.sleep(0.01)
            assert pid is not None
            parent.kill()
            parent.wait(timeout=5)
            while running(pid) and time.monotonic() < deadline:
                time.sleep(0.01)
            assert not running(pid)
        finally:
            if parent.poll() is None:
                parent.kill()
            if pid is not None and running(pid):
                os.kill(pid, signal.SIGKILL)


async def test_cancellation_during_cleanup_is_not_lost(inhibitor):
    from backend.monitor.awake import stay_awake

    marker, script = inhibitor
    script.write_text(f"#!{sys.executable}\n" + """
import os, sys, time
from pathlib import Path
Path(os.environ["INHIBITOR_PID"]).write_text(str(os.getpid()))
sys.stdin.read()
time.sleep(0.5)
""")
    leaving = asyncio.Event()

    async def work():
        try:
            raise ValueError("handled before the work starts")
        except ValueError:
            async with stay_awake("Working"):
                await started(marker)
                leaving.set()

    task = asyncio.create_task(work())
    await leaving.wait()
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    pid = int(marker.read_text())
    for _ in range(200):
        if not running(pid):
            return
        await asyncio.sleep(0.01)
    pytest.fail("the closed pipe did not end the inhibitor")
