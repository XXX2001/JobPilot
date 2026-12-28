"""Open the application form that LinkedIn and Indeed keep behind a button of the posting.

On any other site such a button stays the owner's, because it could send a stored profile.
On these two it opens a form of several steps that ends with its own "Submit" button.
"""

import asyncio

from playwright.async_api import Error as PlaywrightError

from backend.applier.site_policy import may_automate, refuse_blocked_site, site_of

from . import pace
from .agent import HarnessBlocked, HarnessResult

# (buttons, words the button must have, what shows that the form is open)
_ENTRY = {
    "linkedin": (
        "button.jobs-apply-button",
        r"easy apply|candidature simplifiée|einfach\w* bewerb",
        "[role=dialog] :is(form, input, select, progress, [role=progressbar])",
    ),
    "indeed": (
        "#indeedApplyButton, button[id^='indeedApply'], .ia-IndeedApplyButton button",
        r"apply|postuler|bewerb",
        "form :is(input, select, textarea), main [role=progressbar]",
    ),
}
_ELSEWHERE = r"company site|site de l['’]entreprise|unternehmens(?:web)?s(?:e)?ite"
_OPEN_S = 10


async def open_site_form(page, arrived=None) -> bool:
    """Press the site's own apply button; False when there is none or a form is open already."""
    site = site_of(page.url)
    if site not in _ENTRY or not may_automate(page.url):
        return False
    selector, words, form = _ENTRY[site]
    if await page.locator(form).locator("visible=true").count():
        return False
    button = None
    for candidate in await page.locator(selector).locator("visible=true").all():
        name = await candidate.evaluate(
            "e => (e.getAttribute('aria-label') || '') + ' ' + e.innerText")
        if await candidate.evaluate(
            "(e, [name, yes, no]) => RegExp(yes,'i').test(name) && !RegExp(no,'i').test(name)",
            [name, words, _ELSEWHERE],
        ) and await candidate.is_enabled():
            button = candidate
            break
    if button is None:
        return False
    before, popups = page.url, []

    def opened(tab):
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
                refuse_blocked_site(target)
                if site_of(target) != site:
                    break
                await popups[0].close()
                popups.clear()
                await page.goto(target, wait_until="domcontentloaded", timeout=20_000)
            try:
                if await page.locator(form).locator("visible=true").count():
                    refuse_blocked_site(page.url)
                    if arrived and page.url != before:
                        arrived(page.url)
                    return True
            except PlaywrightError:
                continue  # The page is changing now.
    except PlaywrightError as exc:
        raise _doubt() from exc
    finally:
        page.remove_listener("popup", opened)
    raise _doubt()


def _doubt() -> HarnessBlocked:
    return HarnessBlocked(
        "The site's apply button was pressed and no form opened",
        result=HarnessResult("ready", None, {}, [], [], [], 0, maybe_sent=True),
    )
