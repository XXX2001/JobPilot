"""Whether the JobPilot Chrome holds a session for a site. Cookie values are never kept."""

from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING, Literal

from backend.browser import choices

if TYPE_CHECKING:
    from playwright.async_api import BrowserContext

logger = logging.getLogger(__name__)

State = Literal["signed_in", "signed_out", "unknown"]
NAMES = {"google": "Google", "linkedin": "LinkedIn", "indeed": "Indeed",
         "wttj": "Welcome to the Jungle"}
# Session cookies, looked at by name and expiry only. Google's serves the account flow and the
# emailed codes. None is known for Welcome to the Jungle.
SESSION_COOKIES = {
    "linkedin": ("https://www.linkedin.com", "li_at"),
    "google": ("https://mail.google.com", "SID"),
    "indeed": ("https://secure.indeed.com", "PPID"),
}
# Indeed's name was never compared with a real session: its absence proves nothing.
_UNPROVEN = {"indeed"}


async def has_cookie(context: BrowserContext, site: str) -> bool:
    url, name = SESSION_COOKIES[site]
    now = time.time()
    return any(c.get("name") == name and not 0 <= c.get("expires", -1) <= now
               for c in await context.cookies(url))


async def session_state(context: BrowserContext, site: str) -> State:
    if site not in SESSION_COOKIES:
        return "unknown"
    if await has_cookie(context, site):
        return "signed_in"
    return "unknown" if site in _UNPROVEN else "signed_out"


def gone(site: str) -> str:
    return (f"{NAMES[site]} is paused: the JobPilot Chrome is signed out of it. "
            "Run ./jobpilot setup and sign in there, then JobPilot goes on")


def objected(site: str, note: str) -> str:
    """*note*: what the site showed, from ``backend/scraping/chrome_reader.py``."""
    return (f"{NAMES[site]} objected to a page that JobPilot opened in your session ({note}). "
            "JobPilot opens nothing there for a day")


async def note_state(site: str, state: State) -> None:
    """Tell the owner once when a session is gone; the site goes on when it is back."""
    paused = choices.paused_sites()
    if state == "signed_out" and site not in paused:
        choices.remember_paused(paused | {site})
        logger.warning("%s", gone(site))
        from backend.api.ws import broadcast_status
        from backend.monitor.notify import notify_text

        await broadcast_status(gone(site) + ".")
        # Anyone who knows the ntfy topic can read an alert: it names no site.
        await notify_text("JobPilot: sign-in needed",
                          "A job site signed you out. It is paused until you sign in again with "
                          "./jobpilot setup.")
    elif state == "signed_in" and site in paused:
        choices.remember_paused(paused - {site})
