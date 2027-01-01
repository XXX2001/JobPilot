"""Lets nothing out of the browser between the press of an "Apply" button and the first value.

On a page without a form such a button mostly opens the form, and it could send a stored profile.
Nobody can tell by its name, so every request that is not a plain read is refused until the form
is being filled in, or until it is the owner's turn. The other tabs of the owner are not touched.
"""

from __future__ import annotations

from collections import Counter
from contextlib import suppress

from playwright.async_api import Error as PlaywrightError

from .account_flow import site_host

_READS = {"GET", "HEAD", "OPTIONS"}
# What these get is statistics or a video, never an application.
_STATISTICS = (
    "google-analytics.com", "analytics.google.com", "googletagmanager.com", "doubleclick.net",
    "googleapis.com", "google.com", "youtube.com", "facebook.com", "facebook.net", "clarity.ms",
    "hotjar.com", "hotjar.io", "sentry.io", "segment.io", "segment.com", "datadoghq.com",
    "datadoghq.eu", "dynatrace.com", "nr-data.net", "matomo.cloud", "linkedin.com", "bing.com",
)


class EntryGuard:
    def __init__(self, page):
        self.page, self.host = page, site_host(page.url)
        self.others = [tab for tab in page.context.pages if tab is not page]
        self.cut: Counter[str] = Counter()
        self.unknown = False  # something left that may have been ours
        self.renewed = False  # the page was loaded again: what it held back is gone
        self.shut = True

    @classmethod
    async def start(cls, page) -> EntryGuard | None:
        """None: a service worker of the site sends by itself, and the guard cannot see it all."""
        try:
            if await page.evaluate("async () => !!(await navigator.serviceWorker"
                                   "?.getRegistrations())?.length"):
                return None
        except PlaywrightError:
            return None
        guard = cls(page)
        await page.context.route("**/*", guard._judge)
        page.on("websocket", guard._connected)
        return guard

    def open(self, form: bool) -> bool:
        """Let requests pass from now on. True: an application may leave, or has left.

        A single refused request beside a *form* is the count of a visit; a second try is not,
        and without a form the page may still be waiting to try again.
        """
        self.shut = False
        return self.unknown or any(
            count > 1 or not (form or self.renewed) for address, count in self.cut.items()
            if not _statistics(address))

    async def stop(self) -> None:
        with suppress(PlaywrightError):
            await self.page.context.unroute("**/*", self._judge)
        with suppress(KeyError, ValueError):
            self.page.remove_listener("websocket", self._connected)

    def _connected(self, _socket) -> None:
        self.unknown |= self.shut  # It can carry anything, and no request shows it.

    async def _judge(self, route) -> None:
        request = route.request
        if not self.shut or request.method in _READS or not await self._ours(request):
            await route.fallback()
            return
        self.cut[request.url.split("?")[0]] += 1
        # Any other reason puts an error page in the place of the job page.
        await route.abort("aborted")

    async def _ours(self, request) -> bool:
        worker = request.service_worker
        if worker is not None:
            return site_host(worker.url) == self.host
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


def _statistics(address: str) -> bool:
    host = site_host(address)
    return any(host == known or host.endswith("." + known) for known in _STATISTICS)
