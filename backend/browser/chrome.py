"""One long-lived genuine Chrome on a dedicated profile, attached to over CDP.

ensure_chrome_running(data_dir) -> {"port", "ws", "pid"}, idempotent
close_chrome(ws): graceful CDP Browser.close, flushes cookies
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import subprocess
import time
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING
from weakref import WeakKeyDictionary

from backend.browser import choices

if TYPE_CHECKING:
    from playwright.async_api import Browser, Page

logger = logging.getLogger(__name__)

CONTAINER_CHROME_UNAVAILABLE = (
    "The JobPilot Chrome in the container is not answering. "
    "Check container logs and docker/README.md; only the supervisor may start it."
)

# ponytail: a genuine Chrome on PATH. Windows and macOS install paths when someone runs there.
CHROME = shutil.which("google-chrome") or shutil.which("google-chrome-stable") or "google-chrome"
FLAGS = [
    "--remote-debugging-port={port}",  # 0 = Chrome picks a free port, written to DevToolsActivePort
    "--no-first-run",
    "--no-default-browser-check",
]


class AttachBlocked(RuntimeError):
    """The JobPilot Chrome is running but did not answer, usually because of an open dialog."""

    def __init__(self, message: str = (
        "Chrome did not answer. Close the open dialog box in the JobPilot Chrome, then try again."
    )):
        super().__init__(message)


async def attach(pw, endpoint: str, *, timeout_s: float = 10) -> Browser:
    """Attach without changing the owner's downloads or answering their dialogs.

    Playwright offers no way to listen before it is connected, so a dialog that opens
    during the fraction of a second of the attach itself can still be dismissed.
    """
    from playwright.async_api import TimeoutError as PlaywrightTimeoutError

    connection = asyncio.create_task(
        pw.chromium.connect_over_cdp(endpoint, timeout=timeout_s * 1000, no_defaults=True)
    )
    try:
        # An open dialog can also stall past Playwright's own connection timeout.
        browser = await asyncio.wait_for(connection, timeout=timeout_s + 2)
    except PlaywrightTimeoutError as exc:
        raise AttachBlocked() from exc
    except asyncio.TimeoutError as exc:
        # Only our deadline cancels the task; other connection errors must propagate.
        if not connection.cancelled():
            raise
        raise AttachBlocked() from exc

    for context in browser.contexts:
        context.on("dialog", _leave_open)
    return browser


def _leave_open(dialog):
    """Having a listener prevents Playwright from dismissing the owner's dialog."""


# JobPilot's own tabs: what their dialogs said, whose turn it is (above 0: the owner's), and
# the tab that opened a popup, which follows the same turn.
_dialogs: WeakKeyDictionary = WeakKeyDictionary()
_owner_turns: WeakKeyDictionary = WeakKeyDictionary()
_openers: WeakKeyDictionary = WeakKeyDictionary()
_owner_dialogs: WeakKeyDictionary = WeakKeyDictionary()  # tabs that showed one on their turn
DIALOG_OPEN = "Close the open dialog box in the JobPilot tab, then finish the application there."


async def _on_dialog(dialog) -> None:
    """Refuse a dialog while JobPilot drives the tab: left open, it freezes the tab.

    "Leave this page?" is accepted, or JobPilot could not move on.
    """
    page = dialog.page
    tab = _openers.get(page, page)
    if tab is None:
        return
    if _owner_turns.get(tab):
        _owner_dialogs[tab] = True
        return
    if dialog.message:
        _dialogs.setdefault(tab, []).append(dialog.message[:200])
    try:
        await (dialog.accept() if dialog.type == "beforeunload" else dialog.dismiss())
    except Exception as exc:  # noqa: BLE001 - the tab or the dialog is already gone
        logger.debug("Could not close a page dialog: %s", exc)


def dialog_note(page) -> str:
    """What the page said in dialogs that JobPilot closed; empty when there were none."""
    messages = list(dict.fromkeys(_dialogs.get(page, ())))
    return f"The page showed: {'; '.join(messages)}." if messages else ""


def hand_over(page) -> None:
    """The owner uses JobPilot's tab from now on: dialogs such as "Send?" are theirs."""
    _owner_turns[page] = _owner_turns.get(page, 0) + 1


async def dialog_left_open(page) -> bool:
    """Whether a dialog from the owner's turn is still open: every read of the tab would wait.

    It is not closed here, because it can be the owner's own "Send?".
    """
    if not _owner_dialogs.get(page) or page.is_closed():
        return False
    try:
        await asyncio.wait_for(page.evaluate("1"), timeout=2)
    except asyncio.TimeoutError:
        return True
    except Exception:  # noqa: BLE001 - a page that navigates does answer
        pass
    _owner_dialogs.pop(page, None)
    return False


@contextmanager
def owner_answers(page):
    """The same as hand_over(), for the time that JobPilot waits for the owner."""
    hand_over(page)
    try:
        yield
    finally:
        _owner_turns[page] -= 1


async def new_tab(context) -> Page:
    """Open JobPilot's own tab, usable while its window is covered or minimised.

    attach() leaves Chrome's defaults alone, so a hidden tab draws no frames and a click
    in it times out. Focus emulation is switched on for this tab only, never the owner's.
    The same holds for a tab that a page opened from it. Dialogs there are closed at once,
    because nobody else would: see dialog_note(), owner_answers() and hand_over().
    """
    page = await context.new_page()
    await _drive(page)
    return page


async def _drive(page) -> None:
    async def drive_popup(popup):
        _openers[popup] = _openers.get(page, page)
        await _drive(popup)

    page.on("dialog", _on_dialog)
    page.on("popup", drive_popup)
    context = page.context
    try:
        session = await context.new_cdp_session(page)
        await session.send("Emulation.setFocusEmulationEnabled", {"enabled": True})
    except Exception as exc:  # noqa: BLE001 - the tab still works while it is visible
        logger.warning("The JobPilot tab must stay visible: %s", exc)


def signed_in_site_enabled(site: str) -> bool:
    """True when the owner switched on JobPilot's use of *site* in their own session."""
    return site in choices.signed_in_sites()


def _probe(port: int) -> dict | None:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=1) as response:
            return json.load(response)
    except Exception:
        return None


def _active(data_dir: Path) -> dict | None:
    """Endpoint recorded by *this profile's* Chrome, verified live.

    Safe against a stale file and a reused port.
    """
    try:
        port_s, ws_path = (data_dir / "DevToolsActivePort").read_text().split()[:2]
        port = int(port_s)
    except (OSError, ValueError):
        return None
    v = _probe(port)
    if (
        isinstance(v, dict)
        and isinstance(v.get("webSocketDebuggerUrl"), str)
        and v["webSocketDebuggerUrl"].endswith(ws_path)
        and isinstance(v.get("Browser"), str)
    ):
        return {
            "port": port,
            "ws": v["webSocketDebuggerUrl"],
            "version": v["Browser"],
        }
    return None


def ensure_chrome_running(data_dir, port: int = 0, extra_args=(), timeout: float = 20) -> dict:
    from backend.config import settings

    # Includes callers such as show_app: the supervisor alone owns container Chrome.
    if settings.JOBPILOT_CHROME_VIEW_URL:
        if ep := running_endpoint():
            return ep | {"reused": True}
        raise RuntimeError(CONTAINER_CHROME_UNAVAILABLE)
    data_dir = Path(data_dir).resolve()
    if choices.is_everyday_profile(data_dir):
        raise RuntimeError(f"{data_dir}: {choices.EVERYDAY_PROFILE}")
    if ep := _active(data_dir):
        return ep | {"reused": True}
    lock = data_dir / "SingletonLock"
    if lock.is_symlink():  # target is "<host>-<pid>"
        pid = int(os.readlink(lock).rsplit("-", 1)[1])
        if _runs(pid):
            raise RuntimeError(
                f"Chrome pid {pid} owns {data_dir} without a debug port; close it first"
            )
    data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(data_dir, 0o700)
    (data_dir / "DevToolsActivePort").unlink(missing_ok=True)
    args = [
        CHROME,
        f"--user-data-dir={data_dir}",
        *(f.format(port=port) for f in FLAGS),
        *extra_args,
        "about:blank",
    ]
    log = open(data_dir.parent / f"{data_dir.name}.chrome.log", "ab")
    # own session: Chrome outlives the Python process that started it
    proc = subprocess.Popen(
        args, stdout=log, stderr=log, stdin=subprocess.DEVNULL, start_new_session=True
    )
    deadline = time.time() + timeout
    while time.time() < deadline:
        if ep := _active(data_dir):
            return ep | {"reused": False, "pid": proc.pid}
        if proc.poll() is not None:
            raise RuntimeError(f"Chrome exited with {proc.returncode}; see {log.name}")
        time.sleep(0.2)
    raise TimeoutError("DevTools endpoint did not come up")


def close_chrome(ws: str) -> None:
    """Browser.close over CDP: a clean shutdown that flushes the cookie DB.

    SIGTERM may not.
    """
    from websockets.sync.client import connect

    with connect(ws, max_size=None) as c:
        c.send(json.dumps({"id": 1, "method": "Browser.close"}))
        try:
            c.recv(timeout=5)
        except Exception:
            pass


def _runs(pid: int) -> bool:
    """A Chrome that crashed stays in /proc until its parent reads its end; it has no command."""
    try:
        return bool(Path(f"/proc/{pid}/cmdline").read_bytes())
    except OSError:
        return False


def my_chrome_pids(data_dir) -> list[int]:
    """Chrome processes started on *this* data dir only (never the owner's)."""
    needle = f"--user-data-dir={Path(data_dir).resolve()}".encode()
    out = []
    for p in Path("/proc").iterdir():
        if p.name.isdigit():
            try:
                if needle in (p / "cmdline").read_bytes():
                    out.append(int(p.name))
            except OSError:
                pass
    return out


def wait_gone(data_dir, timeout=15) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if not my_chrome_pids(data_dir):
            return True
        time.sleep(0.2)
    return False


def chrome_dir() -> Path:
    """The dedicated JobPilot profile. Never the owner's own Chrome.

    ``./jobpilot start --chrome-profile`` chooses another folder; a container has only one.
    """
    from backend.config import settings

    if not settings.JOBPILOT_CHROME_VIEW_URL and (chosen := choices.chrome_profile()):
        return chosen
    return Path(settings.jobpilot_data_dir).resolve() / "jobpilot-chrome"


def running_endpoint() -> dict | None:
    """The JobPilot Chrome's CDP endpoint when it is running; never starts it."""
    from backend.config import settings

    # Allow a busy supervised Chrome up to ~5 s (3 one-second probes + 2 pauses).
    # Native callers keep their existing single-probe behavior.
    attempts = 3 if settings.JOBPILOT_CHROME_VIEW_URL else 1
    for attempt in range(attempts):
        profile = chrome_dir()
        # The chosen folder may have become a link to another one since it was checked.
        if not choices.is_everyday_profile(profile) and (endpoint := _active(profile)):
            return endpoint
        if attempt < attempts - 1:
            time.sleep(1)
    return None


async def open_context(pw, profile_dir: Path, args: list[str]):
    """(context, attached) for an apply run.

    The running JobPilot Chrome when there is one: ``attached`` is True and the context
    is the owner's logged-in session, so the caller closes its own page, never the
    context. Native installs may launch a per-site Playwright profile; containers
    fail closed when the supervised Chrome is unavailable.
    """
    from backend.config import settings

    endpoint = running_endpoint()
    if endpoint is not None:
        browser = await attach(pw, f"http://127.0.0.1:{endpoint['port']}")
        return browser.contexts[0], True
    if settings.JOBPILOT_CHROME_VIEW_URL:
        raise RuntimeError(CONTAINER_CHROME_UNAVAILABLE)
    context = await pw.chromium.launch_persistent_context(
        user_data_dir=profile_dir.as_posix(), headless=False, args=args
    )
    return context, False


def show_app(app_url: str) -> bool:
    """Open the JobPilot page in the JobPilot Chrome (starting it), or focus its tab.

    One window then holds the app, the owner's job-site logins and the job tabs.
    False when Chrome cannot be started: the caller falls back to the default browser.
    """
    try:
        port = ensure_chrome_running(chrome_dir())["port"]
        base = f"http://127.0.0.1:{port}/json"
        tabs = json.load(urllib.request.urlopen(f"{base}/list", timeout=5))
        mine = next((t for t in tabs if t.get("url", "").startswith(app_url)), None)
        target = f"{base}/activate/{mine['id']}" if mine else f"{base}/new?{app_url}"
        request = urllib.request.Request(target, method="GET" if mine else "PUT")
        urllib.request.urlopen(request, timeout=5).read()
        return True
    except Exception:  # noqa: BLE001 - no Chrome, no display: not fatal
        return False
