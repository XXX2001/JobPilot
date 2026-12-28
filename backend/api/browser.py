"""The JobPilot Chrome: the dedicated window the owner logs into once per site.

The app only ever attaches to this profile (``$DATA/jobpilot-chrome`` unless the owner chose
another one), never to the owner's everyday Chrome. Logging in is done by hand in the window.
"""

from __future__ import annotations

import asyncio
import json
import time
import urllib.request

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, StrictBool

from backend.api.deps import DBSession
from backend.applier.site_policy import site_of
from backend.browser import choices, sessions
from backend.browser.chrome import (
    AttachBlocked,
    attach,
    chrome_dir,
    ensure_chrome_running,
    new_tab,
    running_endpoint,
    show_app,
    signed_in_site_enabled,
)
from backend.config import settings
from backend.models.user import UserProfile

router = APIRouter(prefix="/api/browser", tags=["browser"], redirect_slashes=False)

# Login pages shown by "open" and by "./jobpilot setup".
LOGIN_PAGES = {
    "linkedin": "https://www.linkedin.com/login",
    "google": "https://accounts.google.com/ServiceLogin?continue=https://mail.google.com/mail/",
    "indeed": "https://secure.indeed.com/auth",
    "wttj": "https://www.welcometothejungle.com/",  # its "Sign in" button is on this page
}


def _view_details() -> dict[str, str]:
    if settings.JOBPILOT_CHROME_VIEW_URL:
        return {
            "view_url": settings.JOBPILOT_CHROME_VIEW_URL,
            "view_password_hint": "data/chrome-view.password",
        }
    return {}


def _attach_blocked(exc: AttachBlocked) -> HTTPException:
    detail = str(exc)
    if settings.JOBPILOT_CHROME_VIEW_URL:  # in Docker the dialog can only be closed there
        detail += f" The Chrome view is at {settings.JOBPILOT_CHROME_VIEW_URL}"
    return HTTPException(status_code=503, detail=detail)


def _open_tab(port: int, url: str) -> None:
    request = urllib.request.Request(f"http://127.0.0.1:{port}/json/new?{url}", method="PUT")
    json.load(urllib.request.urlopen(request, timeout=5))


def _open_sites(port: int) -> set[str]:
    """The sites that already have a tab, so that none is opened twice."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=5) as response:
            urls = [str(tab.get("url", "")) for tab in json.load(response)
                    if tab.get("type") == "page"]
    except (OSError, ValueError, AttributeError):
        return set()
    google = ("https://accounts.google.com/", "https://mail.google.com/")
    return {"google" if url.startswith(google) else site_of(url) for url in urls}


def open_sign_in_pages(port: int, sites) -> list[str]:
    """One tab for each site that has none yet; returns the sites a tab was opened for."""
    present = _open_sites(port)
    opened = [site for site in LOGIN_PAGES if site in sites and site not in present]
    for site in opened:
        _open_tab(port, LOGIN_PAGES[site])
    return opened


async def _sessions(port: int) -> dict[str, str]:
    """Signed in, signed out or unknown, for Google and the three sites."""
    from playwright.async_api import async_playwright  # noqa: PLC0415 - heavy, rarely needed

    async with async_playwright() as p:
        browser = await attach(p, f"http://127.0.0.1:{port}")
        context = browser.contexts[0]
        found = {site: await sessions.session_state(context, site) for site in sessions.NAMES}
        for site in choices.SITES:  # A new sign-in ends a pause here too.
            if found[site] == "signed_in":
                await sessions.note_state(site, found[site])
        return found


async def _mailbox(port: int, email: str) -> str:
    """``same``, ``other`` or ``unknown``: the mail feeds name their account; no mail is opened."""
    from playwright.async_api import async_playwright  # noqa: PLC0415 - heavy, rarely needed

    from backend.applier.harness import mailbox

    if not email:
        return "unknown"
    try:
        async with async_playwright() as p, asyncio.timeout(30):
            context = (await attach(p, f"http://127.0.0.1:{port}")).contexts[0]
            if not await mailbox.google_session(context):
                return "unknown"
            page = await new_tab(context)
            try:
                # The same search that reading a code uses, so the answer is about that mailbox.
                found = await mailbox._find_account(page, email, asyncio.Event())
            finally:
                await page.close()
    except mailbox.SignInNeeded:
        return "other"
    except Exception:  # noqa: BLE001 - any doubt is "unknown"; the text may name an address
        return "unknown"
    return "unknown" if found is None else "same"


# The answer for one address, kept for a while: the dashboard asks on every visit.
_mailbox_seen: dict[str, tuple[float, str]] = {}
_MAILBOX_KEEP_S = 600


@router.get("/mailbox")
async def mailbox_of_forms(db: DBSession):
    """Whether forms give the address of the mailbox that JobPilot reads."""
    profile = await db.get(UserProfile, 1)
    email = (profile.email or "").strip() if profile else ""
    await db.close()  # Gmail can take a while.
    state = "unknown"
    if email and (endpoint := await asyncio.to_thread(running_endpoint)):
        at, state = _mailbox_seen.get(email, (0.0, "unknown"))
        if not at or time.monotonic() - at > _MAILBOX_KEEP_S:
            state = await _mailbox(endpoint["port"], email)
            if state != "unknown":
                _mailbox_seen.clear()
                _mailbox_seen[email] = (time.monotonic(), state)
    return {"state": state, "email": email or None}


def _logged_in(found: dict[str, str]) -> dict[str, bool]:
    """The sites in use whose session can be seen."""
    return {site: found[site] == "signed_in" for site in sessions.SESSION_COOKIES
            if site == "google" or signed_in_site_enabled(site)}


@router.post("/show-app")
async def show_app_here(request: Request):
    """Open (or focus) this app's page in the JobPilot Chrome."""
    if not await asyncio.to_thread(show_app, str(request.base_url).rstrip("/")):
        raise HTTPException(status_code=503, detail="The JobPilot Chrome did not start")
    return {"running": True}


@router.get("/signed-in-sites")
async def signed_in_sites() -> dict[str, bool]:
    """Which sites JobPilot may open in the owner's session: see browser/choices.py."""
    return {site: signed_in_site_enabled(site) for site in choices.SITES}


class SiteSwitches(BaseModel):
    """The switches to change; a site left out keeps its state."""

    model_config = ConfigDict(extra="forbid")
    linkedin: StrictBool | None = None
    indeed: StrictBool | None = None
    wttj: StrictBool | None = None


@router.put("/signed-in-sites")
async def set_signed_in_sites(body: SiteSwitches) -> dict[str, bool]:
    """The owner's switches in Settings. They count at once and are remembered."""
    changes = body.model_dump(exclude_none=True)
    choices.remember_sites(
        site for site in choices.SITES if changes.get(site, signed_in_site_enabled(site))
    )
    return await signed_in_sites()


@router.get("/status")
async def browser_status():
    """Whether the JobPilot Chrome is running and which sites hold a session in it."""
    endpoint = await asyncio.to_thread(running_endpoint)
    if endpoint is None:
        return {"running": False, "logged_in": {}, "sessions": {}, **_view_details()}
    try:
        found = await _sessions(endpoint["port"])
    except AttachBlocked as exc:
        raise _attach_blocked(exc) from exc
    return {"running": True, "logged_in": _logged_in(found), "sessions": found, **_view_details()}


@router.post("/open")
async def open_browser():
    """Start the JobPilot Chrome (if needed) and show the login pages not yet signed in."""
    if settings.JOBPILOT_CHROME_VIEW_URL:
        # Only the container supervisor owns Chrome's lifecycle and sandbox flags.
        endpoint = await asyncio.to_thread(running_endpoint)
        if endpoint is None:
            raise HTTPException(
                status_code=503,
                detail="Container Chrome is unavailable. See container logs and docker/README.md.",
            )
    else:
        try:
            endpoint = await asyncio.to_thread(ensure_chrome_running, chrome_dir())
        except (RuntimeError, TimeoutError, OSError) as exc:
            raise HTTPException(status_code=503, detail=f"Chrome did not start: {exc}") from exc
    try:
        found = await _sessions(endpoint["port"])
    except AttachBlocked as exc:
        raise _attach_blocked(exc) from exc
    logged_in = _logged_in(found)
    missing = {site for site in LOGIN_PAGES if not logged_in.get(site)
               and (site == "google" or signed_in_site_enabled(site))}
    await asyncio.to_thread(open_sign_in_pages, endpoint["port"], missing)
    return {"running": True, "logged_in": logged_in, "sessions": found, **_view_details()}
