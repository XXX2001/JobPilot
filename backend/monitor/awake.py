"""Suspend inhibition scoped to active work."""

import asyncio
import shutil
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress


@asynccontextmanager
async def stay_awake(reason: str) -> AsyncIterator[None]:
    """Hold for one form, one shortlist run or one owner wait, never longer.

    The reason must not name an employer: other programs can read it.
    """
    process = None
    if shutil.which("gnome-session-inhibit") and shutil.which("cat"):
        with suppress(OSError):  # a comfort: the work goes on without it
            # cat exits on pipe EOF even if we are killed; --inhibit-only would orphan the hold.
            process = await asyncio.create_subprocess_exec(
                "gnome-session-inhibit", "--app-id", "jobpilot", "--inhibit", "suspend",
                "--reason", reason, "cat", stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            )
    try:
        yield
    finally:
        if process is not None:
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
