"""Keep the computer awake during active work, and during the active hours of automation."""

import asyncio
import logging
import shutil
from asyncio.subprocess import DEVNULL, PIPE, Process
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

logger = logging.getLogger(__name__)


async def _hold(reason: str) -> Process | None:
    """A program that holds off suspend until its input closes; None where there is none.

    "idle" as well as "suspend": a power saver that runs as root is not stopped by a "suspend"
    hold, and one that looks for a busy desktop asks for "idle" (measured 2027-01-01).
    The reason must not name an employer: other programs can read it.
    """
    if shutil.which("gnome-session-inhibit") and shutil.which("cat"):
        with suppress(OSError):  # a comfort: the work goes on without it
            # cat exits on pipe EOF even if we are killed; --inhibit-only would orphan the hold.
            return await asyncio.create_subprocess_exec(
                "gnome-session-inhibit", "--app-id", "jobpilot", "--inhibit", "suspend:idle",
                "--reason", reason, "cat", stdin=PIPE, stdout=DEVNULL, stderr=DEVNULL,
            )
    return None


async def _release(process: Process) -> None:
    if process.stdin is not None:
        process.stdin.close()
    try:
        with suppress(TimeoutError):
            await asyncio.wait_for(process.wait(), 2)
    finally:  # also when we are cancelled while waiting
        if process.returncode is None:
            with suppress(ProcessLookupError):
                process.kill()
            await process.wait()


@asynccontextmanager
async def stay_awake(reason: str) -> AsyncIterator[None]:
    """Hold for one form, one shortlist run or one owner wait, never longer."""
    process = await _hold(reason)
    try:
        yield
    finally:
        if process is not None:
            await _release(process)


_kept: Process | None = None


async def keep_awake(wanted: bool) -> None:
    """Hold from the first call with True to the next one with False: the computer must not
    sleep in the wait between two forms. It ends with JobPilot, like :func:`stay_awake`."""
    global _kept
    if _kept is not None and _kept.returncode is not None:
        logger.warning("The hold on sleep ended with %s; it is asked for again", _kept.returncode)
        _kept = None
    if wanted and _kept is None:
        _kept = await _hold("JobPilot works during its active hours")
    elif not wanted and _kept is not None:
        process, _kept = _kept, None
        await _release(process)
