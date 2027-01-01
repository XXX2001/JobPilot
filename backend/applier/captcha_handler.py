# pyright: strict
"""The automated try at a CAPTCHA, and the browser profile of a site."""

from __future__ import annotations

import logging
from urllib.parse import urlparse

from playwright.async_api import Page

from backend.applier.recaptcha_inpage.decisions import model_reachable
from backend.applier.recaptcha_inpage.solver import solve
from backend.config import settings

logger = logging.getLogger(__name__)


def site_profile_key(url: str) -> str:
    """The folder of a site under ``data/browser_profiles``, such as "jobs_indeed_com"."""
    return (urlparse(url).hostname or "unknown").removeprefix("www.").replace(".", "_")


async def try_solver(page: Page, job_id: int | None = None) -> str:
    """The answer of one automated try at a reCAPTCHA v2, or "". It never raises.

    It runs only when the owner left it on and a model is set that answers. Every other
    CAPTCHA is the owner's.
    """
    from backend.api.ws import manager
    from backend.api.ws_models import CaptchaResolved

    if not (settings.captcha_solver_enabled and settings.captcha_model_url):
        return ""
    try:
        widgets = page.locator(".g-recaptcha, iframe[src*='recaptcha'], iframe[title='reCAPTCHA']")
        if not await widgets.filter(visible=True).count():
            return ""
        if not await model_reachable(
                settings.captcha_model_url,
                timeout_s=settings.captcha_model_health_timeout_seconds):
            logger.info("The model of the CAPTCHA does not answer")
            return ""
        if answer := await solve(page):
            await manager.broadcast(CaptchaResolved(job_id=job_id))
        return answer
    except Exception:  # noqa: BLE001 - the owner can still do it
        logger.warning("The automated try at a CAPTCHA failed", exc_info=True)
        return ""
