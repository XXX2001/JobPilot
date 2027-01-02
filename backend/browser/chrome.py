# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false
# pyright: reportUnknownArgumentType=false
# Playwright returns what Chrome says as a bare dict.
"""One long-lived genuine Chrome on a dedicated profile, attached to over CDP.

ensure_chrome_running(data_dir) -> {"port", "ws"}, idempotent
close_chrome(ws): graceful CDP Browser.close, flushes cookies
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import socket
import subprocess
import time
import urllib.request
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from http.client import HTTPException
from pathlib import Path
from typing import TYPE_CHECKING, TypedDict, cast
from weakref import WeakKeyDictionary, WeakSet

from backend.browser import bookmarks, choices

if TYPE_CHECKING:
    from playwright.async_api import Browser, BrowserContext, CDPSession, Dialog, Page, Playwright

logger = logging.getLogger(__name__)

CONTAINER_CHROME_UNAVAILABLE = (
    "The JobPilot Chrome in the container is not answering. "
    "Check container logs and docker/README.md; only the supervisor may start it."
)



def find_chrome() -> str:
    """A genuine Chrome: on PATH, else in the macOS application folders."""
    # ponytail: Linux and macOS; the Windows install paths when someone runs there.
    for name in ("google-chrome", "google-chrome-stable"):
        if path := shutil.which(name):
            return path
    for base in (Path("/Applications"), Path.home() / "Applications"):
        app = base / "Google Chrome.app/Contents/MacOS/Google Chrome"
        if os.access(app, os.X_OK):
            return str(app)
    return "google-chrome"


CHROME = find_chrome()
START_SECONDS = 20
FLAGS = [
    "--remote-debugging-port={port}",  # 0 = Chrome picks a free port, written to DevToolsActivePort
    "--no-first-run",
    "--no-default-browser-check",
]


class AttachBlocked(RuntimeError):
    """The JobPilot Chrome is running but did not answer, usually because of an open dialog."""

    def __init__(self, message: str = (
        "Chrome did not answer. Close the open dialog box in the JobPilot Chrome, then try again."
    )) -> None:
        super().__init__(message)


async def attach(pw: Playwright, endpoint: str, *, timeout_s: float = 10) -> Browser:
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
    except TimeoutError as exc:
        # Only our deadline cancels the task; other connection errors must propagate.
        if not connection.cancelled():
            raise
        raise AttachBlocked() from exc

    for context in browser.contexts:
        context.on("dialog", _leave_open)
        _attached.add(context)
    return browser


#: Contexts of a Chrome that the owner may be using now.
_attached: WeakSet[BrowserContext] = WeakSet()


def _leave_open(dialog: Dialog) -> None:
    """Having a listener prevents Playwright from dismissing the owner's dialog."""


@dataclass
class _Tab:
    """One of JobPilot's own tabs, with the popups it opened."""

    said: list[str] = field(default_factory=list[str])  # in dialogs that JobPilot closed
    owner_turns: int = 0  # above 0: the owner uses it
    owner_dialog: bool = False  # it showed a dialog on their turn


_tabs: WeakKeyDictionary[Page, _Tab] = WeakKeyDictionary()
DIALOG_OPEN = "Close the open dialog box in the JobPilot tab, then finish the application there."


async def _on_dialog(dialog: Dialog) -> None:
    """Refuse a dialog while JobPilot drives the tab: left open, it freezes the tab.

    "Leave this page?" is accepted, or JobPilot could not move on.
    """
    if dialog.page is None:
        return
    tab = _tab(dialog.page)
    if tab.owner_turns:
        tab.owner_dialog = True
        return
    if dialog.message:
        tab.said.append(dialog.message[:200])
    try:
        await (dialog.accept() if dialog.type == "beforeunload" else dialog.dismiss())
    except Exception as exc:  # noqa: BLE001 - the tab or the dialog is already gone
        logger.debug("Could not close a page dialog: %s", exc)


def _tab(page: Page) -> _Tab:
    return _tabs.setdefault(page, _Tab())


def dialog_note(page: Page) -> str:
    """What the page said in dialogs that JobPilot closed; empty when there were none."""
    messages = list(dict.fromkeys(_tab(page).said))
    return f"The page showed: {'; '.join(messages)}." if messages else ""


def hand_over(page: Page) -> None:
    """The owner uses JobPilot's tab from now on: dialogs such as "Send?" are theirs."""
    _tab(page).owner_turns += 1


async def dialog_left_open(page: Page) -> bool:
    """Whether a dialog from the owner's turn is still open: every read of the tab would wait.

    It is not closed here, because it can be the owner's own "Send?".
    """
    if not _tab(page).owner_dialog or page.is_closed():
        return False
    try:
        await asyncio.wait_for(page.evaluate("1"), timeout=2)
    except TimeoutError:
        return True
    except Exception as exc:  # noqa: BLE001 - a page that navigates does answer
        logger.debug("The tab moves on: %s", type(exc).__name__)
    _tab(page).owner_dialog = False
    return False


@contextmanager
def owner_answers(page: Page) -> Iterator[None]:
    """The same as hand_over(), for the time that JobPilot waits for the owner."""
    hand_over(page)
    try:
        yield
    finally:
        _tab(page).owner_turns -= 1


async def new_tab(context: BrowserContext) -> Page:
    """Open JobPilot's own tab, usable while its window is covered or minimised.

    attach() leaves Chrome's defaults alone, so a hidden tab draws no frames and a click
    in it times out. Focus emulation is switched on for this tab only, never the owner's.
    The same holds for a tab that a page opened from it. Dialogs there are closed at once,
    because nobody else would: see dialog_note(), owner_answers() and hand_over().
    """
    page = await _background_page(context) if context in _attached else await context.new_page()
    await _drive(page)
    return page


async def _background_page(context: BrowserContext) -> Page:
    """A tab that opens behind the one the owner is looking at, and raises no window."""
    opened: asyncio.Queue[Page] = asyncio.Queue()
    context.on("page", opened.put_nowait)
    assert context.browser is not None  # an attached context has its Chrome
    session = await context.browser.new_browser_cdp_session()
    target = ""
    page = None
    try:
        async with asyncio.timeout(15):
            target = str((await session.send(
                "Target.createTarget", {"url": "about:blank", "background": True}))["targetId"])
            while True:  # The owner can open a tab at the same moment.
                candidate = await opened.get()
                own = await context.new_cdp_session(candidate)
                info = await own.send("Target.getTargetInfo")
                await own.detach()
                if info["targetInfo"]["targetId"] == target:
                    page = candidate
                    return page
    finally:
        context.remove_listener("page", opened.put_nowait)
        if target and page is None:
            await session.send("Target.closeTarget", {"targetId": target})
        await session.detach()


async def _drive(page: Page) -> None:
    async def drive_popup(popup: Page) -> None:
        _tabs[popup] = _tab(page)
        await _drive(popup)

    page.on("dialog", _on_dialog)
    page.on("popup", drive_popup)
    context = page.context
    try:
        session = await context.new_cdp_session(page)
        await session.send("Emulation.setFocusEmulationEnabled", {"enabled": True})
    except Exception as exc:  # noqa: BLE001 - the tab still works while it is visible
        logger.warning("The JobPilot tab must stay visible: %s", exc)


async def watch_shared_workers(session: CDPSession, found: Callable[[object], None]) -> None:
    """Report existing and new shared workers, which Playwright's Page.workers omits."""
    session.on("Target.targetCreated", found)
    await session.send("Target.setDiscoverTargets", {
        "discover": True, "filter": [{"type": "shared_worker"}, {"exclude": True}],
    })


def signed_in_site_enabled(site: str) -> bool:
    """True when the owner switched on JobPilot's use of *site* in their own session."""
    return site in choices.signed_in_sites()


class Endpoint(TypedDict):
    port: int
    ws: str


def _probe(port: int) -> dict[str, object] | None:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=1) as response:
            answer = json.load(response)
    except (OSError, ValueError, HTTPException):
        return None
    return cast(dict[str, object], answer) if isinstance(answer, dict) else None


def _active(data_dir: Path) -> Endpoint | None:
    """Endpoint recorded by *this profile's* Chrome, verified live.

    Safe against a stale file and a reused port.
    """
    try:
        port_s, ws_path = (data_dir / "DevToolsActivePort").read_text().split()[:2]
        port = int(port_s)
    except (OSError, ValueError):
        return None
    ws = (_probe(port) or {}).get("webSocketDebuggerUrl")
    return {"port": port, "ws": ws} if isinstance(ws, str) and ws.endswith(ws_path) else None


def ensure_chrome_running(
    data_dir: Path, port: int = 0, extra_args: Sequence[str] = ()
) -> Endpoint:
    from backend.config import settings

    # Includes callers such as show_app: the supervisor alone owns container Chrome.
    if settings.JOBPILOT_CHROME_VIEW_URL:
        if ep := running_endpoint():
            return ep
        raise RuntimeError(CONTAINER_CHROME_UNAVAILABLE)
    data_dir = data_dir.resolve()
    _check_profile(data_dir)  # Before the first file is written there or beside it.
    if ep := _active(data_dir):
        return ep
    data_dir.parent.mkdir(parents=True, exist_ok=True)
    with _one_start(data_dir):  # A run, the launcher and the app can ask at the same moment.
        if ep := _active(data_dir):
            return ep
        _check_profile(data_dir)
        return _launch(data_dir, port, extra_args)


def open_plain_window(
    data_dir: Path, urls: Sequence[str], bookmark: str = ""
) -> subprocess.Popen[bytes]:
    """The same profile in a Chrome with no remote-control port, for signing in by hand.

    Google refuses a sign-in in a Chrome that a program can control. Nothing is attached to
    this window and no automation flag is passed. It raises while another Chrome holds the
    profile. The caller waits for the window to close.
    """
    data_dir = data_dir.resolve()
    _check_profile(data_dir)
    with _one_start(data_dir):
        if _active(data_dir) or my_chrome_pids(data_dir):
            raise RuntimeError("The JobPilot Chrome is still open. Close its window, "
                               "then run ./jobpilot setup again.")
        _clear_stale_lock(data_dir)
        (data_dir / "DevToolsActivePort").unlink(missing_ok=True)
        if bookmark:
            bookmarks.add_bookmark(data_dir, bookmark)
        # Its own session: Ctrl+C in the terminal must not end it while you type.
        return subprocess.Popen(
            [CHROME, f"--user-data-dir={data_dir}", *urls], stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
        )


def _check_profile(data_dir: Path) -> None:
    """The check of ``--chrome-profile``, again: the stored path or its folder may have changed."""
    try:
        choices.check_profile(data_dir)
    except ValueError as exc:
        raise RuntimeError(
            f"{exc} JobPilot changed nothing there and started no Chrome. Choose the folder "
            "with ./jobpilot start --chrome-profile PATH") from None


@contextmanager
def _one_start(data_dir: Path) -> Iterator[None]:
    try:
        import fcntl
    except ImportError:  # Windows
        yield
        return
    with (data_dir.parent / f".{data_dir.name}.start").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _launch(data_dir: Path, port: int, extra_args: Sequence[str]) -> Endpoint:
    _clear_stale_lock(data_dir)
    data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(data_dir, 0o700)
    (data_dir / choices.MARKER).touch()
    (data_dir / "DevToolsActivePort").unlink(missing_ok=True)
    args = [
        CHROME,
        f"--user-data-dir={data_dir}",
        *(f.format(port=port) for f in FLAGS),
        *extra_args,
        "about:blank",
    ]
    with (data_dir.parent / f"{data_dir.name}.chrome.log").open("ab") as log:
        # own session: Chrome outlives the Python process that started it
        proc = subprocess.Popen(
            args, stdout=log, stderr=log, stdin=subprocess.DEVNULL, start_new_session=True
        )
    deadline = time.time() + START_SECONDS
    while time.time() < deadline:
        if ep := _active(data_dir):
            return ep
        if proc.poll() is not None:
            raise RuntimeError(f"Chrome exited with {proc.returncode}; see {log.name}")
        time.sleep(0.2)
    raise TimeoutError("DevTools endpoint did not come up")


def close_chrome(ws: str) -> None:
    """Browser.close over CDP: a clean shutdown that flushes the cookie DB.

    SIGTERM may not.
    """
    from websockets.exceptions import ConnectionClosed
    from websockets.sync.client import connect

    with connect(ws, max_size=None) as c:
        c.send(json.dumps({"id": 1, "method": "Browser.close"}))
        with suppress(TimeoutError, ConnectionClosed):
            c.recv(timeout=5)


def _clear_stale_lock(data_dir: Path) -> None:
    """Remove what a dead Chrome left in the profile; in any doubt leave it and tell the owner."""
    if not Path("/proc").is_dir():
        return  # Nobody can tell here whether that Chrome lives: Chrome checks it itself.
    lock = data_dir / "SingletonLock"
    if pids := my_chrome_pids(data_dir, main=True):
        raise RuntimeError(
            f"Chrome pid {pids[0]} owns {data_dir} without a debug port; close it first"
        )
    if os.path.lexists(lock):
        # Its target is "<host>-<pid>": Chrome decides by it too.
        host, _, pid = (os.readlink(lock) if lock.is_symlink() else "").rpartition("-")
        if not host or not pid.isdecimal():
            raise RuntimeError(f"{lock} does not name its Chrome. Close every Chrome that uses "
                               "this folder, delete this file and try again")
        if host != socket.gethostname():
            raise RuntimeError(
                f"{data_dir} was last used by a Chrome on {host}. If none runs there now, "
                f"delete {lock} and try again"
            )
        if _alive(int(pid)):
            raise RuntimeError(
                f"{lock} names process {pid}, and that process runs. If it is a Chrome, close it "
                f"first. If it is another program, delete {lock} and try again"
            )
    for name in ("SingletonLock", "SingletonSocket", "SingletonCookie"):
        (data_dir / name).unlink(missing_ok=True)


def _alive(pid: int) -> bool:
    """Whether this process runs. One that ended stays a zombie until its parent reads its end."""
    try:
        state = Path(f"/proc/{pid}/stat").read_text(errors="replace").rpartition(")")[2].split()[0]
    except FileNotFoundError:
        return False
    except (OSError, IndexError):
        return True
    return state not in {"Z", "X"}


def _uses(pid: int, data_dir: Path, *, main: bool = False) -> bool:
    """Whether this process is a Chrome on this profile, also when started by its short path.

    A Chrome that crashed stays in /proc until its parent reads its end; it has no command.
    """
    try:
        words = Path(f"/proc/{pid}/cmdline").read_bytes().decode(errors="replace")
        folder = Path(f"/proc/{pid}/cwd").resolve()
    except OSError:
        return False
    if main and "--type=" in words:
        return False
    found = re.search(r"--user-data-dir=([^\0]+?)(?=\0| --|\s*$)", words)
    if not found:
        return False
    # Chrome rewrites its command line with spaces between the words, and a page address can
    # follow the folder: the longest part that is a folder counts.
    whole = named = found[1]
    while not (folder / named).is_dir():
        if " " not in named:
            named = whole
            break
        named = named.rpartition(" ")[0]
    return (folder / named).resolve() == data_dir


def my_chrome_pids(data_dir: Path, *, main: bool = False) -> list[int]:
    """Chrome processes on *this* data dir only (never the owner's); ``main``: no helpers."""
    data_dir, proc = data_dir.resolve(), Path("/proc")
    if not proc.is_dir():
        return _lock_holder(data_dir)
    return [int(p.name) for p in proc.iterdir()
            if p.name.isdigit() and _uses(int(p.name), data_dir, main=main)]


def _lock_holder(data_dir: Path) -> list[int]:
    """Without /proc (macOS): the live process that the profile's SingletonLock names."""
    try:
        host, _, pid = os.readlink(data_dir / "SingletonLock").rpartition("-")
        if host != socket.gethostname() or int(pid) <= 0:
            return []
        os.kill(int(pid), 0)
    except (OSError, ValueError):
        return []
    return [int(pid)]


def wait_gone(data_dir: Path, timeout: float = 15) -> bool:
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


def running_endpoint() -> Endpoint | None:
    """The JobPilot Chrome's CDP endpoint when it is running; never starts it."""
    from backend.config import settings

    # Allow a busy supervised Chrome up to ~5 s (3 one-second probes + 2 pauses).
    # Native callers keep their existing single-probe behavior.
    attempts = 3 if settings.JOBPILOT_CHROME_VIEW_URL else 1
    for attempt in range(attempts):
        profile = chrome_dir()
        try:
            if not settings.JOBPILOT_CHROME_VIEW_URL:
                choices.check_profile(profile)  # It may have changed since it was chosen.
        except ValueError as exc:
            logger.warning("The chosen Chrome profile is not used: %s", exc)
            return None
        if endpoint := _active(profile):
            return endpoint
        if attempt < attempts - 1:
            time.sleep(1)
    return None


async def open_context(
    pw: Playwright, profile_dir: Path, args: list[str]
) -> tuple[BrowserContext, bool]:
    """(context, attached) for an apply run.

    The JobPilot Chrome, started when it is not running: ``attached`` is True and the
    context is the owner's logged-in session, so the caller closes its own page, never the
    context. Containers fail closed when the supervised Chrome is unavailable. Only where no
    Google Chrome is installed, a site without the owner's sign-in gets a profile of its own.
    """
    from backend.applier.site_policy import site_of
    from backend.config import settings

    site = site_of("https://" + profile_dir.name.replace("_", "."))
    endpoint = running_endpoint()
    if endpoint is None and settings.JOBPILOT_CHROME_VIEW_URL:
        raise RuntimeError(CONTAINER_CHROME_UNAVAILABLE)
    if endpoint is None and (site in choices.SITES or shutil.which(CHROME)):
        endpoint = await asyncio.to_thread(_start_for_run)
    if endpoint is not None:
        browser = await attach(pw, f"http://127.0.0.1:{endpoint['port']}")
        context = browser.contexts[0]
        if site in choices.SITES:
            await _need_session(context, site)
        return context, True
    context = await pw.chromium.launch_persistent_context(
        user_data_dir=profile_dir.as_posix(), headless=False, args=args
    )
    return context, False


def _start_for_run() -> Endpoint:
    if not shutil.which(CHROME):
        raise RuntimeError("Google Chrome is not installed, so there is no JobPilot Chrome")
    return ensure_chrome_running(chrome_dir())


async def _need_session(context: BrowserContext, site: str) -> None:
    """Stop before a page is opened when the owner is signed out of this site."""
    from backend.applier.site_policy import BlockedSite
    from backend.browser import sessions

    state = await sessions.session_state(context, site)
    await sessions.note_state(site, state)
    if state == "signed_out":
        raise BlockedSite(sessions.gone(site) + ".")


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
    except Exception as exc:  # noqa: BLE001 - no Chrome, no display: not fatal
        logger.warning("The JobPilot Chrome could not show the app: %s", exc)
        return False
