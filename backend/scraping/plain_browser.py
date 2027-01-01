# pyright: reportPrivateUsage=false
"""Open the pages of a site that the owner added: signed out, in a Chromium of JobPilot's own.

It starts for one visit and keeps nothing: no cookie, no sign-in, no history. It gives its own
name (HeadlessChrome), and it loads pages of the one site only. A page reaches public addresses
only (``public_net.py``), never this computer or the home network, and it opens no second tab.
Nothing is clicked. On the first visit a word of the owner can be typed into the search box of the
site, to learn the address of a search (``first_visit.py``).
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from playwright.async_api import BrowserContext, Page, Response, Route, async_playwright
from playwright.async_api import Error as PlaywrightError

from backend.browser import quiet
from backend.scraping import blocks, budget, public_net
from backend.scraping.chrome_reader import (
    Gone,
    NoAnswer,
    Objection,
    _arrive,
    _check_answer,
    _same_posting,
)
from backend.scraping.scrapling_fetcher import SiteBlocked

VISIT_TIMEOUT_S = 90.0
STILL_S = 2.5  # the text has to stay the same this long
DRAWN_WITHIN_S = 25.0
MOVED_WITHIN_S = 8.0  # after Enter, for the address of the search
_POLL_S = 0.5
_ONE_AT_A_TIME = asyncio.Lock()
# The form around a text box, in words. Without a form, what the box says of itself.
_FORM_OF = """box => {
  const form = box.form, all = form ? [form, ...form.elements] : [box];
  const around = box.closest('[role=search], search');
  const names = ['id', 'name', 'action', 'class', 'placeholder', 'aria-label', 'title', 'value'];
  return {
    personal: !!form?.querySelector('input[type=email], input[type=password], input[type=file],'
      + 'input[type=tel], input[name*=email i], input[autocomplete=email], textarea'),
    search: !!around || box.type === 'search' || box.getAttribute('role') === 'searchbox',
    get: !!form?.hasAttribute('action') && form.method === 'get',
    words: (all.flatMap(part => names.map(name => part.getAttribute(name) || '')).join(' ')
      + ' ' + (form?.innerText || '')).slice(0, 20000),
  };
}"""
_SIGNS_UP = re.compile(
    r"e-?mail|alert|subscri|newsletter|abonne|notif|benachricht|suscri|iscriv|register|sign[- ]?up"
    r"|job[- ]?agent|talent[- ]?(?:pool|community|network)|s'inscrire|inscription",
    re.IGNORECASE)
_SEARCHES = re.compile(
    r"search|recherch|trouver|keyword|mots?[- ]?cl|\bsuch(?:e|en|begriff)?\b(?! as)|stichw"
    r"|busca|cerca|ricerca|zoek|pesquis|s[øö]k|\bfind\b|\bquery\b|αναζ", re.IGNORECASE)
_IS_TEXT_BOX = "box => box.matches('input:not([type]), input[type=text], input[type=search]')"


class LeadsAway(NoAnswer):
    """The page leads to a site that may not be opened."""

    def __init__(self, address: str) -> None:
        super().__init__("the page leads to another site")
        self.address = address


@dataclass(frozen=True)
class Shown:
    url: str
    html: str


@dataclass(frozen=True)
class Typed:
    """A word of the owner, for the text box at this XPath."""

    box: str
    word: str


@asynccontextmanager
async def open_browser() -> AsyncIterator[BrowserContext]:
    """One at a time: each takes some hundred megabytes."""
    async with _ONE_AT_A_TIME, public_net.proxy() as way_out, async_playwright() as playwright:
        # Without the bypass rule, Chromium asks this computer itself and not the proxy.
        browser = await playwright.chromium.launch(
            headless=True, proxy={"server": way_out, "bypass": "<-loopback>"},
            args=["--force-webrtc-ip-handling-policy=disable_non_proxied_udp"])
        try:
            yield await browser.new_context(service_workers="block", accept_downloads=False)
        finally:
            await browser.close()


def same_site(asked: str, other: str) -> bool:
    """Whether ``other`` is a page of the site of ``asked``, at the usual port."""
    try:
        port, same = urlsplit(other).port, budget.site_key(asked) == budget.site_key(other)
    except ValueError:
        return False
    return same and port in (None, 80, 443) and urlsplit(other).scheme in ("https", "http")


def on_sites(hosts: list[str], url: str) -> bool:
    return any(same_site(f"https://{host}/", url) for host in hosts)


async def _keep_in(context: BrowserContext, page: Page) -> None:
    """Fail every page in another tab."""

    async def judge(route: Route) -> None:
        request = route.request
        try:
            fine = not request.is_navigation_request() or request.frame.page == page
        except PlaywrightError:  # a tab that is only being opened has no frame yet
            fine = False
        await (route.continue_() if fine else route.abort())

    await context.route("**/*", judge)


async def _drawn(page: Page, turned_away: Callable[[], str]) -> None:
    """Wait until the text of the page no longer grows."""
    clock = asyncio.get_running_loop().time
    end, size, since = clock() + DRAWN_WITHIN_S, 0, clock()
    while clock() < end and not turned_away():
        try:
            now = int(await page.evaluate("(document.body?.innerText || '').length"))
        except PlaywrightError:
            now = 0  # the page is still loading, or it moved
        if now != size:
            size, since = now, clock()
        if size and clock() - since >= STILL_S:
            return
        await asyncio.sleep(_POLL_S)


def _no_job_search(form: dict[str, Any]) -> str:
    """Why Enter is not pressed in this text box: it submits the form that holds the box."""
    if form["personal"] or _SIGNS_UP.search(form["words"]):
        return "its form signs up for something, or asks for an address"
    if not (form["search"] or form["get"] or _SEARCHES.search(form["words"])):
        return "its form does not say that it is a search"
    return ""


async def _search(page: Page, words: list[Typed]) -> None:
    """Type the words and press Enter in the box of the first, then wait for a new address."""
    before, first = page.url, page.locator(f"xpath={words[0].box}").first
    for typed in reversed(words):
        box = page.locator(f"xpath={typed.box}").first
        if not await box.evaluate(_IS_TEXT_BOX, timeout=5_000):
            raise NoAnswer("the search box of the site was not found")
        if (why := _no_job_search(await box.evaluate(_FORM_OF, timeout=5_000))):
            raise NoAnswer(why)
        await box.fill(typed.word, timeout=5_000)
    await first.press("Enter", timeout=5_000)
    for _ in range(int(MOVED_WITHIN_S / _POLL_S)):
        if page.url != before:
            return
        await asyncio.sleep(_POLL_S)


def _answers_of(page: Page) -> list[Response]:
    """Fills with the answers to the pages that this tab asks for, not to what is inside them."""
    answers: list[Response] = []

    def note(response: Response) -> None:
        with suppress(PlaywrightError):
            if response.request.is_navigation_request() and response.frame == page.main_frame:
                answers.append(response)

    page.on("response", note)
    return answers


async def visit(
    context: BrowserContext, url: str, words: list[Typed] | None = None,
    may_open: Callable[[str], bool] | None = None,
) -> Shown:
    """The page at ``url``, or the page that a search for ``words`` leads to. ``may_open``: where
    they may lead; None is the site of ``url``. Raises ``Objection`` when the site objects,
    ``LeadsAway``, ``Gone`` and ``NoAnswer``."""

    def stays(asked: str, other: str) -> bool:
        return may_open(other) if may_open else same_site(asked, other)

    try:
        async with asyncio.timeout(VISIT_TIMEOUT_S), quiet.own_tab(context) as page:
            await _keep_in(context, page)
            turned_away = await _arrive(context, page, url, stays)
            await _drawn(page, turned_away)
            if words:
                answers = _answers_of(page)
                await _search(page, words)
                await _drawn(page, turned_away)
                if answers and not turned_away():
                    _check_answer(answers[-1], page.url)
            if address := turned_away():
                raise LeadsAway(address)
            if block := blocks.of(page.url, await page.title()):
                raise Objection(block)
            return Shown(page.url, await page.content())
    except (TimeoutError, PlaywrightError) as exc:
        raise NoAnswer(type(exc).__name__) from None


async def fetch_page(url: str, kind: budget.Kind = "search") -> str:
    """One page of an added site, inside the budget of the site; "" when it is gone. Raises
    ``budget.BudgetWait`` when it may not be asked now and ``SiteBlocked`` when it objects."""
    ticket = await budget.reserve(url, kind)
    try:
        async with open_browser() as context:
            shown = await visit(context, url)
    except Objection as exc:
        await budget.settle(ticket, refused=True, retry_after=exc.retry_after, note=exc.note)
        raise SiteBlocked(f"the site showed {exc.note}") from None
    except Gone:
        await budget.settle(ticket, refused=False, note="gone")
        return ""
    except Exception:
        await budget.settle(ticket, refused=False, note="no answer", answered=False)
        raise
    await budget.settle(ticket, refused=False, note="read")
    return shown.html if kind == "search" or _same_posting(url, shown.url) else ""


async def objected(url: str, kind: budget.Kind = "search") -> SiteBlocked:
    """The page that was just read turned out to be a notice: leave the site alone."""
    await budget.settle(
        budget.Ticket(budget.site_key(url), 0.0, kind), refused=True, note="a notice")
    return SiteBlocked("the site showed a notice")
