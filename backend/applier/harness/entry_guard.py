# pyright: strict, reportPrivateUsage=false
"""Lets nothing out of the browser between the press of an "Apply" button and the first value.

On a page without a form such a button mostly opens the form, and it could send a stored profile.
Nobody can tell by its name, so every request that is not a plain read is refused until the form
is being filled in, or until it is the owner's turn. The other tabs of the owner are not touched.
"""

from __future__ import annotations

from collections import Counter
from contextlib import suppress
from urllib.parse import urlsplit

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page, Request, Route, WebSocket

from .account_flow import site_host

_READS = {"GET", "HEAD", "OPTIONS"}
# Hosts that take nothing but statistics or a video. A general one, such as google.com or
# googleapis.com, also takes applications (Apps Script, Firestore) and is not among them.
_COUNTERS = (
    "google-analytics.com", "analytics.google.com", "googletagmanager.com", "doubleclick.net",
    "jnn-pa.googleapis.com", "youtube.com", "clarity.ms", "hotjar.com", "hotjar.io", "sentry.io",
    "segment.io", "datadoghq.com", "datadoghq.eu", "dynatrace.com", "nr-data.net",
    "matomo.cloud", "px.ads.linkedin.com", "bat.bing.com",
)
# The same on the site's own host (live 2027-01-01: "/pageview").
_COUNTS = {
    "pageview", "pageviews", "page_view", "collect", "analytics", "log_event", "beacon",
    "telemetry", "metrics", "rum", "recaptcha", "cookies", "cookie-policy", "cookie-consent",
}


class EntryGuard:
    def __init__(self, page: Page):
        self.page, self.host = page, site_host(page.url)
        self.others = [tab for tab in page.context.pages if tab is not page]
        self.cut: Counter[str] = Counter()
        self.unknown = False  # something left that may have been ours
        # The requests of the page that are no plain reads, and those that the route has judged:
        # what was heard and never judged has left.
        self.heard: set[Request] = set()
        self.judged: set[Request] = set()
        self.renewed = False  # the page was loaded again: what it held back is gone
        self.shut = True

    @classmethod
    async def start(cls, page: Page) -> EntryGuard | None:
        """None: a service worker of the site sends by itself, and the guard cannot see it all."""
        guard = cls(page)
        if await guard.worker():
            return None
        await page.context.route("**/*", guard._judge)
        page.context.on("request", guard._heard)
        page.on("websocket", guard._connected)
        return guard

    async def worker(self) -> bool:
        """Whether the page has a service worker, or does not say so."""
        try:
            return await self.page.evaluate("async () => !!(await navigator.serviceWorker"
                                            "?.getRegistrations())?.length")
        except PlaywrightError:
            return True

    def open(self) -> bool:
        """Let requests pass from now on. True: an application may leave, or has left.

        What was refused may be tried again, also beside a form. Only a page that was loaded
        again, and then asked for nothing, has given it up.
        """
        self.shut = False
        return self.doubt()

    def held(self) -> int:
        """How many requests it refused that were more than statistics."""
        return sum(count for address, count in self.cut.items() if not _counts(address))

    def doubt(self) -> bool:
        return bool(self.reason())

    def reason(self) -> str:
        """Only what the guard knows. No addresses, request contents or guesses."""
        if self.unknown:
            return "a connection could not be checked"
        if any(not _counts(request.url) for request in self.heard - self.judged):
            return "a request bypassed the entry guard"
        if any(count > 1 for address, count in self.cut.items() if not _counts(address)):
            return "a blocked request was repeated and may be retried"
        if not self.renewed and self.held():
            return "the page can still retry a blocked request"
        return ""

    async def stop(self) -> None:
        with suppress(PlaywrightError):
            await self.page.context.unroute("**/*", self._judge)
        with suppress(KeyError, ValueError):
            self.page.remove_listener("websocket", self._connected)
            self.page.context.remove_listener("request", self._heard)

    def _connected(self, _socket: WebSocket) -> None:
        self.unknown |= self.shut  # It can carry anything, and no request shows it.

    def _heard(self, request: Request) -> None:
        """A page that is being left can send past the route: a beacon, mostly of statistics."""
        if self.shut and request.method not in _READS:
            worker = request.service_worker
            with suppress(PlaywrightError):
                source = request.frame.page if worker is None else worker
                if source in self.others or source is not self.page and (
                        site_host(source.url) != self.host):
                    return  # The owner's.
            self.heard.add(request)

    async def _judge(self, route: Route) -> None:
        request = route.request
        self.judged.add(request)
        if not self.shut or request.method in _READS or not await self._ours(request):
            await route.fallback()
            return
        self.cut[request.url.split("?")[0]] += 1
        # Any other reason puts an error page in the place of the job page.
        await route.abort("aborted")

    async def _ours(self, request: Request) -> bool:
        worker = request.service_worker
        if worker is not None:
            return site_host(worker.url) in {self.host, site_host(self.page.url)}
        try:
            tab = request.frame.page
        except PlaywrightError:
            tab = None  # The first request of a new tab has no frame yet.
        if tab is self.page:
            return True
        if tab in self.others:
            return False
        with suppress(PlaywrightError):
            if tab is not None and await tab.opener() is self.page:
                return True
        origin = request.headers.get("origin") or request.headers.get("referer") or ""
        if site_host(origin) == self.host:
            return True
        if not site_host(origin):
            self.unknown = True  # The owner's new tab or ours: it goes out, and it counts.
        return False


def _counts(address: str) -> bool:
    host, path = site_host(address), urlsplit(address).path.casefold()
    return not _COUNTS.isdisjoint(path.split("/")) or any(
        host == known or host.endswith("." + known) for known in _COUNTERS)
