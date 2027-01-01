"""The owner acts in one waiting tab from a phone: a link, the tab's picture, the owner's input.

Nothing here reads, solves or answers what the tab shows. The picture goes to the page that
holds the link and nowhere else; the only events sent to the tab are the ones the owner made
on that page, one for one. The link is kept in memory only, never in the database or a log.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import ipaddress
import logging
import re
import secrets
import time
from base64 import b64decode
from datetime import datetime, timedelta
from io import BytesIO
from typing import Any
from urllib.parse import urlsplit

from PIL import Image
from playwright.async_api import Page

from backend.browser import choices
from backend.config import settings
from backend.utils.time import naive_utc_now

logger = logging.getLogger(__name__)

LIFETIME_S = 900  # how long a link works, and how long the form waits for it
TOKEN_BYTES = 32  # 256 random bits
WRONG_MAX = 10  # wrong links of one asker that are checked in one window
WRONG_MAX_ALL = 200  # and of all askers together
WRONG_WINDOW_S = 60
TEXT_MAX = 2000
CDP_TIMEOUT_S = 5
KINDS = ("captcha", "signin", "press")
# A name of a tailnet, in plain letters: another spelling would not be the same host.
_TAILNET_NAME = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+ts\.net")
_PRIVATE = (ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48"))
# The keys the page may send besides text: no Control, Alt or Meta, so no shortcut of the
# browser, no copy and no paste.
KEYS = {
    "Enter": (13, "Enter", "\r"),
    "Backspace": (8, "Backspace", ""),
    "Tab": (9, "Tab", ""),
    "Escape": (27, "Escape", ""),
    "Delete": (46, "Delete", ""),
    "ArrowLeft": (37, "ArrowLeft", ""),
    "ArrowUp": (38, "ArrowUp", ""),
    "ArrowRight": (39, "ArrowRight", ""),
    "ArrowDown": (40, "ArrowDown", ""),
    "Home": (36, "Home", ""),
    "End": (35, "End", ""),
    "PageUp": (33, "PageUp", ""),
    "PageDown": (34, "PageDown", ""),
    " ": (32, "Space", " "),
}
# Shift goes along only where it moves or selects. With Enter it opens a link in a window,
# with Delete it cuts to the clipboard.
SHIFT_KEYS = frozenset(
    {"Tab", "ArrowLeft", "ArrowUp", "ArrowRight", "ArrowDown", "Home", "End"}
)
ADDRESS_RULE = (
    "Use an HTTPS address on your tailnet (a name that ends in .ts.net), or a loopback or "
    "Tailscale address, without a path"
)


# ── The owner's setting ───────────────────────────────────────────────────────


def enabled() -> bool:
    return choices.phone_handover()[0]


def address() -> str:
    """Where a link starts: the owner's address, or this computer only."""
    chosen = choices.phone_handover()[1]
    if chosen and link_problem(chosen) is None:
        return chosen.rstrip("/")
    return f"http://127.0.0.1:{settings.jobpilot_port}"


def private_address(text: str) -> bool:
    """Loopback or the Tailscale range: the only places a phone page may be asked from."""
    try:
        found = ipaddress.ip_address(text.strip().strip("[]"))
    except ValueError:
        return False
    if isinstance(found, ipaddress.IPv6Address) and found.ipv4_mapped:
        found = found.ipv4_mapped
    return found.is_loopback or any(found in network for network in _PRIVATE)


def link_problem(url: str) -> str | None:
    """Why a link may not start with this address. Empty is allowed: this computer only."""
    from backend.applier.harness.form_config import address_problem

    if not url:
        return None
    if address_problem(url, False) is not None:
        return ADDRESS_RULE
    parsed = urlsplit(url)
    host = (parsed.hostname or "").lower()
    if parsed.path not in ("", "/"):
        return ADDRESS_RULE
    if host == "localhost" or private_address(host):
        return None
    if parsed.scheme == "https" and _TAILNET_NAME.fullmatch(host):
        return None
    return ADDRESS_RULE


def refusal(peer, forwarded: str, host: str, hosts, origin: str | None = None) -> str | None:
    """Why a request for the phone page is not served. The one rule for page and socket.

    *peer* is the address the connection came from. *forwarded* is every address a proxy
    wrote in ``X-Forwarded-For`` or ``Forwarded``: it can only refuse a request, never admit
    one. *origin* is given for the socket: the page that opens it must be the phone page.
    """
    if not enabled():
        return "The phone page is switched off"
    if not peer or not private_address(str(peer[0])):
        return "The phone page is served to this computer and to a private network only"
    if any(not private_address(part) for part in forwarded.split(",") if part.strip()):
        return "The phone page is not served to a forwarded address outside a private network"
    chosen = choices.phone_handover()[1]
    own = (urlsplit(chosen).hostname or "").lower() if chosen and not link_problem(chosen) else ""
    if host not in hosts and host != own:
        return "Host not allowed"
    if origin is not None and (urlsplit(origin).hostname or "").lower() != host.strip("[]"):
        return "The socket of the phone page is opened by the phone page only"
    return None


# ── One handover ──────────────────────────────────────────────────────────────


class Handover:
    """One tab that waits for the owner, and the one link that reaches it."""

    def __init__(self, page: Page, kind: str, request_id: int | None):
        token = secrets.token_urlsafe(TOKEN_BYTES)
        self.page, self.kind, self.request_id = page, kind, request_id
        self.digest = _digest(token)
        self.link = f"{address()}/handover#{token}"
        self.until = time.monotonic() + LIFETIME_S
        self.expires_at: datetime = naive_utc_now() + timedelta(seconds=LIFETIME_S)
        self.done = asyncio.Event()  # the owner pressed Done
        self.over = asyncio.Event()  # the link works no more, whatever ended it
        self.opened = False  # the owner's page has shown the tab
        self.viewer: object | None = None  # the page that shows it now
        self.sent = 0  # events passed on to the tab
        self.session: Any = None  # the CDP session of the tab, once it is open
        self.opening = asyncio.Lock()
        self.context_id: str | None = None
        self.stopping: set = set()  # downloads being cancelled
        self.size = (0.0, 0.0)  # of the tab, as the owner's page was last told
        page.once("close", lambda *_: self.end())

    def __repr__(self) -> str:  # Never the link.
        return f"<Handover {self.kind} request={self.request_id}>"

    @property
    def live(self) -> bool:
        return not self.over.is_set() and time.monotonic() < self.until

    @property
    def seconds_left(self) -> float:
        return max(0.0, self.until - time.monotonic())

    def end(self) -> None:
        """The link stops working. Called by Done, by the form going on, and at the end."""
        if not self.over.is_set():
            self.over.set()
            self.viewer = None
            if _live.get(self.page) is self:
                del _live[self.page]
            if self.session is not None:
                asyncio.ensure_future(self._release())
            try:
                self.page.remove_listener("download", self._drop_download)
            except Exception:  # noqa: BLE001 - the tab is closed
                pass

    def finish(self) -> None:
        self.done.set()
        self.end()

    async def wait(self, seconds: float) -> bool:
        """Whether the owner pressed Done, after at most *seconds*."""
        if self.over.is_set():
            if not self.done.is_set():
                await asyncio.sleep(seconds)
        else:
            try:
                await asyncio.wait_for(self.over.wait(), min(seconds, self.seconds_left))
            except asyncio.TimeoutError:
                pass
            if not self.live:
                self.end()
        return self.done.is_set()

    # ── What the owner's page gets and sends ──

    def attach(self) -> object:
        """A new page shows the tab; an older one stops."""
        self.opened = True
        self.viewer = object()
        return self.viewer

    async def _open(self):
        """The channel to the tab. It is made once, and never after the link has ended."""
        async with self.opening:
            if self.session is None and self.live:
                session = await self.page.context.new_cdp_session(self.page)
                try:  # To hear of a download that a press starts in this tab.
                    info = await session.send("Target.getTargetInfo")
                    self.context_id = info["targetInfo"].get("browserContextId")
                    await session.send("Page.enable")
                    session.on("Page.downloadWillBegin", self._stop_download)
                    self.page.on("download", self._drop_download)
                except Exception as exc:  # noqa: BLE001 - the picture and the input still work
                    logger.warning(
                        "Downloads are not stopped during a hand-over: %s", type(exc).__name__
                    )
                self.session = session
            if not self.live:
                if self.session is not None:
                    await self._release()
                raise RuntimeError("The hand-over has ended")
            return self.session

    def _stop_download(self, event) -> None:
        """A press on the phone page stores no file on the computer."""
        if isinstance(event, dict) and event.get("guid"):
            self.stopping.add(task := asyncio.ensure_future(self._cancel(event["guid"])))
            task.add_done_callback(self.stopping.discard)

    def _drop_download(self, download) -> None:
        """A small file can be complete before the cancel arrives: its file is deleted."""
        if self.live:
            self.stopping.add(task := asyncio.ensure_future(self._delete(download)))
            task.add_done_callback(self.stopping.discard)

    async def _delete(self, download) -> None:
        try:
            async with asyncio.timeout(CDP_TIMEOUT_S):
                await download.cancel()  # does nothing when it is complete
                await download.delete()
        except Exception as exc:  # noqa: BLE001 - the tab is closed
            logger.warning("A download during a hand-over was not deleted: %s", type(exc).__name__)

    async def _cancel(self, guid: str) -> None:
        try:
            async with asyncio.timeout(CDP_TIMEOUT_S):
                owner = self.page.context.browser
                assert owner is not None  # A phone link exists only in a connected Chrome.
                browser = await owner.new_browser_cdp_session()
                try:
                    params = {"guid": guid}
                    if self.context_id:
                        params["browserContextId"] = self.context_id
                    await browser.send("Browser.cancelDownload", params)
                finally:
                    await browser.detach()
        except Exception as exc:  # noqa: BLE001 - it may be complete already
            logger.warning("A download during a hand-over was not stopped: %s", type(exc).__name__)

    async def _release(self) -> None:
        session, self.session = self.session, None
        if session is None:
            return
        try:
            async with asyncio.timeout(CDP_TIMEOUT_S):
                await session.detach()
        except Exception:  # noqa: BLE001 - the tab is closed
            pass

    async def frame(self) -> bytes | None:
        """The tab as it looks now, as JPEG. None when the tab gives no picture."""
        if not self.live:
            return None
        try:
            async with asyncio.timeout(CDP_TIMEOUT_S):
                session = await self._open()
                metrics = await session.send("Page.getLayoutMetrics")
                shot = await session.send(
                    "Page.captureScreenshot", {"format": "jpeg", "quality": 60}
                )
            if not self.live:
                return None  # It ended while the picture was taken.
            data = b64decode(shot["data"])
            width, height = Image.open(BytesIO(data)).size
            view = metrics["cssLayoutViewport"]
            # A scroll bar is in the picture and not in the layout width: the axis without
            # one gives the scale.
            scale = min(width / view["clientWidth"], height / view["clientHeight"])
            self.size = (width / scale, height / scale)
            return data
        except Exception as exc:  # noqa: BLE001 - a dialog box, a closed tab, a page that loads
            logger.debug("No picture of the handed-over tab: %s", type(exc).__name__)
            return None

    async def input(self, event) -> bool:
        """Pass one event of the owner on to the tab. False when it is not one JobPilot passes."""
        command = self._command(event)
        if command is None or not self.live:
            return False
        try:
            async with asyncio.timeout(CDP_TIMEOUT_S):
                session = await self._open()
                if not self.live:
                    return False
                await session.send(*command)
        except Exception as exc:  # noqa: BLE001 - the tab is busy or gone
            logger.debug("An owner event did not reach the tab: %s", type(exc).__name__)
            return False
        self.sent += 1
        return True

    def _command(self, event) -> tuple[str, dict] | None:
        """The one browser command for one event: a press, a move, a release, a wheel, a key."""
        if not isinstance(event, dict):
            return None
        kind = event.get("t")
        if kind in ("down", "move", "up", "wheel"):
            point = self._point(event)
            if point is None:
                return None
            held = kind in ("down", "up") or event.get("held") is True
            params: dict = {
                "type": {
                    "down": "mousePressed",
                    "move": "mouseMoved",
                    "up": "mouseReleased",
                    "wheel": "mouseWheel",
                }[kind],
                "x": point[0],
                "y": point[1],
                "button": "left" if held and kind != "wheel" else "none",
                "buttons": 1 if kind == "down" or kind == "move" and held else 0,
            }
            if kind in ("down", "up"):
                params["clickCount"] = 1
            if kind == "wheel":
                delta = [event.get("dx", 0), event.get("dy", 0)]
                if not all(_number(value) and abs(value) <= 5000 for value in delta):
                    return None
                params |= {"deltaX": delta[0], "deltaY": delta[1]}
            return "Input.dispatchMouseEvent", params
        if kind == "text":
            text = event.get("text")
            if not isinstance(text, str) or not text or len(text) > TEXT_MAX:
                return None
            if any(ord(c) < 32 or ord(c) == 127 for c in text):
                return None  # Enter and Tab are keys, not text.
            return "Input.insertText", {"text": text}
        if kind == "key":
            name = event.get("key")
            key = KEYS.get(name) if isinstance(name, str) else None
            if key is None or not isinstance(event.get("down"), bool):
                return None
            code, name, text = key
            params = {
                "type": ("keyDown" if text else "rawKeyDown") if event["down"] else "keyUp",
                "key": event["key"],
                "code": name,
                "windowsVirtualKeyCode": code,
                "modifiers": 8 if event.get("shift") is True and event["key"] in SHIFT_KEYS else 0,
            }
            if text and event["down"]:
                params["text"] = text
            return "Input.dispatchKeyEvent", params
        return None

    def _point(self, event) -> tuple[float, float] | None:
        x, y = event.get("x"), event.get("y")
        width, height = self.size
        if not (width and height and _number(x) and _number(y)):
            return None  # Nothing is passed on before the owner has seen the tab.
        if not (0 <= x <= width and 0 <= y <= height):
            return None
        return float(x), float(y)


def _number(value: str) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value == value


def _digest(token: str) -> bytes:
    return hashlib.sha256(token.encode("utf-8", "replace")).digest()


# ── The links that work now ───────────────────────────────────────────────────

_live: dict = {}  # tab → its handover
_wrong: dict[str, list[float]] = {}  # who asked with a wrong link, and when


async def start(page: Page, kind: str, *, request_id: int | None = None) -> Handover | None:
    """A link for this waiting tab, or None while the owner has the phone page off."""
    if not enabled() or kind not in KINDS:
        return None
    old = _live.get(page)
    if old is not None:
        old.end()
    found = _live[page] = Handover(page, kind, request_id)
    return found


def of(page: Page) -> Handover | None:
    found = _live.get(page)
    return found if found is not None and found.live else None


def of_request(request_id: int) -> Handover | None:
    return next(
        (item for item in _live.values() if item.request_id == request_id and item.live), None
    )


def any_live() -> bool:
    """Whether the owner may be acting in a tab from the phone now."""
    return any(item.live for item in list(_live.values()))


def claim(token, asker: str = "") -> Handover | None:
    """The handover this link opens. A wrong link and an old one get the same answer: None.

    Wrong links are counted for each *asker* (the address the request came from), so that one
    device cannot shut the owner's phone out; all askers together have a larger limit.
    """
    now = time.monotonic()
    for who in list(_wrong):
        _wrong[who] = [at for at in _wrong[who] if now - at < WRONG_WINDOW_S]
        if not _wrong[who]:
            del _wrong[who]
    mine = _wrong.get(asker, ())
    everyone = sum(len(times) for times in _wrong.values())
    if len(mine) >= WRONG_MAX or everyone >= WRONG_MAX_ALL:
        return None
    if not isinstance(token, str) or not enabled():
        return None
    digest, found = _digest(token), None
    for item in list(_live.values()):  # Every one is compared: the time tells nothing.
        if hmac.compare_digest(digest, item.digest) and item.live:
            found = item
    if found is None:
        _wrong.setdefault(asker, []).append(now)
    return found


def end_all() -> None:
    """The owner switched the phone page off: no link works any more."""
    for item in list(_live.values()):
        item.end()
