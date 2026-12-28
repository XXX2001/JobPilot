"""The JobPilot Chrome: the dedicated window the owner logs into once per site.

The app only ever attaches to this profile (``$DATA/jobpilot-chrome`` unless the owner chose
another one), never to the owner's everyday Chrome. Logging in is done by hand in the window.
"""

from __future__ import annotations

import asyncio
import json
import urllib.request

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, StrictBool

from backend.applier.site_policy import site_of
from backend.browser import choices
from backend.browser.chrome import (
    AttachBlocked,
    attach,
    chrome_dir,
    ensure_chrome_running,
    running_endpoint,
    show_app,
    signed_in_site_enabled,
)
from backend.config import settings

router = APIRouter(prefix="/api/browser", tags=["browser"], redirect_slashes=False)

# Login pages shown by "open" and by "./jobpilot setup".
LOGIN_PAGES = {
    "linkedin": "https://www.linkedin.com/login",
    "google": "https://accounts.google.com/ServiceLogin?continue=https://mail.google.com/mail/",
    "indeed": "https://secure.indeed.com/auth",
    "wttj": "https://www.welcometothejungle.com/",  # its "Sign in" button is on this page
}
# Session cookies, looked at by name only. Google's serves the account flow and the emailed
# codes. Indeed's name was never compared with a real session. None is known for Welcome to
# the Jungle, so its session is "not known" and never reported as missing.
SESSION_COOKIES = {
    "linkedin": ("https://www.linkedin.com", "li_at"),
    "google": ("https://mail.google.com", "SID"),
    "indeed": ("https://secure.indeed.com", "PPID"),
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


async def _logged_in(port: int, sites=None) -> dict[str, bool]:
    """Whether each site has a session cookie; the values are never kept, shown or logged."""
    from playwright.async_api import async_playwright  # noqa: PLC0415 - heavy, rarely needed

    async with async_playwright() as p:
        browser = await attach(p, f"http://127.0.0.1:{port}")
        context = browser.contexts[0]
        return {
            site: any(c["name"] == name for c in await context.cookies(url))
            for site, (url, name) in SESSION_COOKIES.items()
            if (site in sites if sites is not None
                else site == "google" or signed_in_site_enabled(site))
        }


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
        return {"running": False, "logged_in": {}, **_view_details()}
    try:
        logged_in = await _logged_in(endpoint["port"])
    except AttachBlocked as exc:
        raise _attach_blocked(exc) from exc
    return {"running": True, "logged_in": logged_in, **_view_details()}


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
        logged_in = await _logged_in(endpoint["port"])
    except AttachBlocked as exc:
        raise _attach_blocked(exc) from exc
    missing = {site for site in LOGIN_PAGES if not logged_in.get(site)
               and (site == "google" or signed_in_site_enabled(site))}
    await asyncio.to_thread(open_sign_in_pages, endpoint["port"], missing)
    return {"running": True, "logged_in": logged_in, **_view_details()}
