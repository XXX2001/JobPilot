"""Nothing that runs on the event loop may stop the whole program.

Live 2027-01-02: the text of one form kept a function busy for half an hour. The time limits of
the form could not end it, because they run on the same event loop, and neither the other jobs
nor the web page got an answer. Here a timer of the system looks from outside: when the loop did
not run for LIMIT_S seconds, the code that holds it is told off with an exception, in the place
where it is, and the log names that place. A form ends there as with any other error.
"""

import asyncio
import contextlib
import logging
import signal
import threading
from collections.abc import AsyncIterator
from pathlib import Path
from types import FrameType

logger = logging.getLogger(__name__)

LIMIT_S = 30.0
_BEAT_S = 1.0
_OURS = str(Path(__file__).resolve().parents[1])


class LoopBlocked(RuntimeError):
    """This code kept the event loop busy for too long and was stopped."""


def _places(frame: FrameType | None) -> list[str]:
    """Where JobPilot's own code stands, from the inside out. No values: a text is private."""
    found: list[str] = []
    while frame is not None:
        code = frame.f_code
        if code.co_filename.startswith(_OURS) and code.co_filename != __file__:
            found.append(f"{Path(code.co_filename).name}:{frame.f_lineno} {code.co_name}")
        frame = frame.f_back
    return found


def _stop(_signal: int, frame: FrameType | None) -> None:
    if places := _places(frame):
        logger.error(
            "The event loop stood still for %.0f s in: %s", LIMIT_S, " < ".join(places[:8]))
        raise LoopBlocked(
            f"JobPilot stopped its own work on this page after {LIMIT_S:.0f} s ({places[0]})")


@contextlib.asynccontextmanager
async def loop_guard() -> AsyncIterator[None]:
    """Watch the running event loop. Only where the system has such a timer, and only for the
    loop of the main thread: the signal reaches no other one."""
    if not hasattr(signal, "setitimer") or (
            threading.current_thread() is not threading.main_thread()):
        yield
        return

    def arm() -> None:
        # Again after the first time: what was told off may go on with something as slow.
        signal.setitimer(signal.ITIMER_REAL, LIMIT_S, LIMIT_S)

    async def beat() -> None:
        while True:
            arm()
            await asyncio.sleep(_BEAT_S)

    before = signal.signal(signal.SIGALRM, _stop)
    arm()
    beating = asyncio.create_task(beat())
    try:
        yield
    finally:
        beating.cancel()
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, before)
