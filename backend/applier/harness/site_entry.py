# pyright: strict, reportPrivateUsage=false
"""Open the application form that LinkedIn and Indeed keep behind a button of the posting.

On any other site such a button stays the owner's, because it could send a stored profile.
On these two it opens a form of several steps that ends with its own "Submit" button.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from contextlib import suppress

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page

from backend.applier.site_policy import BlockedSite, may_automate, refuse_blocked_site, site_of

from . import pace
from .outcome import Doubt, HarnessBlocked, HarnessResult

# Fields of the page around the form, such as the job search, are not the application.
_FIELD = (":is(input:not([type=hidden]), select, textarea, progress, [role=progressbar])"
          ":not(:is(header, nav, [role=search]) *)")
# A chat window is a dialog with a form too: the title or a progress bar tells them apart.
# LinkedIn's form is a native <dialog> without a role (live 2026-12-29).
_DIALOG = (":is([role=dialog], dialog):has(:is(h1, h2, h3):text-matches('apply|postuler|candidat|bewerb', "
           f"'i'), progress, [role=progressbar]) {_FIELD}")
# (buttons, words the button must have, address of the site's form when it has one of its own)
_ENTRY = {
    "linkedin": (
        # LinkedIn's class names change with each interface: the button is known by its name.
        "button",
        r"easy apply|candidature simplifiée|einfach\w* bewerb",
        None,
    ),
    "indeed": (
        "#indeedApplyButton, button[id^='indeedApply'], .ia-IndeedApplyButton button",
        r"apply|postuler|bewerb",
        re.compile(r"^https://smartapply\.indeed\.com/|/indeedapply/"),
    ),
}
_ELSEWHERE = r"company site|site de l['’]entreprise|unternehmens(?:web)?s(?:e)?ite"
_OPEN_S = 10


async def _form_open(page: Page, address: re.Pattern[str] | None) -> bool:
    """Whether the application form itself is shown, not only some form of the page."""
    own_page = address is not None and address.search(page.url.partition("?")[0])
    return bool(await page.locator(_FIELD if own_page else _DIALOG).locator("visible=true").count())


async def site_button(page: Page):
    """The site's own apply button on this page, or None: visible, enabled, named as such."""
    site = site_of(page.url)
    if site not in _ENTRY:
        return None
    selector, words, _ = _ENTRY[site]
    for candidate in await page.locator(selector).locator("visible=true").all():
        try:
            named = await candidate.evaluate(
                "(e, [yes, no]) => { const name = (e.getAttribute('aria-label') || '') + ' ' "
                "+ e.innerText; return RegExp(yes,'i').test(name) && !RegExp(no,'i').test(name) }",
                [words, _ELSEWHERE],
            )
            if named and await candidate.is_enabled():
                return candidate
        except PlaywrightError:
            continue  # The page drew this part again: the next one is looked at.
    return None


async def open_site_form(page: Page, arrived: Callable[[str], None] | None = None) -> bool:
    """Press the site's own apply button; False when there is none or a form is open already."""
    site = site_of(page.url)
    if site not in _ENTRY or not may_automate(page.url):
        return False
    address = _ENTRY[site][2]
    if await _form_open(page, address):
        return False
    button = await site_button(page)
    if button is None:
        return False
    before = page.url
    popups: list[Page] = []

    def opened(tab: Page) -> None:
        popups.append(tab)

    page.on("popup", opened)
    try:
        await button.click(timeout=5_000, trial=True)  # Fails here when it cannot be clicked.
        if box := await button.bounding_box():
            await pace.move_mouse(page, box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        await button.click(timeout=5_000)
        for _ in range(_OPEN_S * 5):
            await asyncio.sleep(0.2)
            if popups and popups[0].url.startswith("http"):
                # JobPilot works in one tab: show the form there.
                target = popups[0].url
                await popups.pop(0).close()
                refuse_blocked_site(target)
                if site_of(target) != site:
                    break
                await page.goto(target, wait_until="domcontentloaded", timeout=20_000)
            try:
                if await _form_open(page, address):
                    refuse_blocked_site(page.url)
                    if arrived and page.url != before:
                        arrived(page.url)
                    return True
            except PlaywrightError:
                continue  # The page is changing now.
    except (PlaywrightError, BlockedSite) as exc:
        raise _doubt() from exc  # The press counts, also when it led to a site not used.
    finally:
        page.remove_listener("popup", opened)
        for tab in popups:
            with suppress(PlaywrightError):
                await tab.close()
    raise _doubt()


def _doubt() -> HarnessBlocked:
    return HarnessBlocked(
        "The site's apply button was pressed and no form opened",
        result=HarnessResult("ready", None, {}, [], [], [], 0, doubt=Doubt("page")),
    )
