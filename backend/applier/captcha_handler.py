"""CAPTCHA and Cloudflare block detection + manual-pause handler.

Detects common CAPTCHA elements AND Cloudflare "Request Blocked" / challenge
pages.  Broadcasts a WS notification to the user and polls until the block is
resolved manually in the browser window.  After resolution the browser's
storage state (cookies + localStorage) is persisted so subsequent visits to
the same domain skip repeated CAPTCHAs.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from urllib.parse import urlparse

from backend.config import settings as _settings  # noqa: E402

logger = logging.getLogger(__name__)

SESSIONS_DIR = Path(_settings.jobpilot_data_dir) / "browser_sessions"
PROFILES_DIR = Path(_settings.jobpilot_data_dir) / "browser_profiles"

# ── Selector-based detection ────────────────────────────────────────────────
_CAPTCHA_SELECTORS = [
    # Google reCAPTCHA
    ".g-recaptcha",
    "iframe[src*='recaptcha']",
    # hCaptcha
    ".h-captcha",
    "iframe[src*='hcaptcha']",
    # Cloudflare Turnstile / challenge
    "#challenge-running",
    "#cf-challenge-running",
    ".cf-turnstile",
    "iframe[src*='challenges.cloudflare.com']",
    "#turnstile-wrapper",
    # Generic
    "[data-sitekey]",
    ".captcha-solver",
    "#captcha",
    ".antibot",
]

# ── Title / text-based detection (Cloudflare block pages) ───────────────────
_BLOCK_TITLE_FRAGMENTS = [
    "just a moment",
    "attention required",
    "request blocked",
    "access denied",
    "verify you are human",
    "checking your browser",
    "confirm you're not a robot",
    "one more step",
    "please wait",
    "security check",
]


def site_profile_key(url: str) -> str:
    """Return the canonical browser-profile directory key for *url*.

    This key is used as the subdirectory name under
    ``data/browser_profiles/{site_profile_key}/`` to locate the persistent
    Playwright profile and the ``state.json`` storage snapshot that
    ``browser_use`` consumes via ``storage_state=``.

    Format: lowercase hostname with leading ``www.`` stripped and dots
    replaced by underscores (e.g. ``"linkedin_com"``,
    ``"jobs_indeed_com"``).

    NOTE — T4a: previously two helpers existed —
    ``captcha_handler._domain_key`` (returned ``"linkedin_com"``) and
    ``auto_apply._site_key`` / ``assisted_apply._site_key`` (returned
    ``"linkedin"`` — just the first label). The preflight always saved
    sessions under the ``_domain_key`` form, so the ``_site_key``
    callsites in Tier 2 looked in the wrong directory and never picked
    up the saved login. This function is the single source of truth.
    """
    hostname = urlparse(url).hostname or "unknown"
    if hostname.startswith("www."):
        hostname = hostname[4:]
    return hostname.replace(".", "_")


# Back-compat alias — internal callers (and existing tests) may still
# import ``_domain_key`` from this module. Keep both names pointing at
# the same function so we do not break either.
_domain_key = site_profile_key


def get_session_path(url: str) -> Path:
    """Return the storage-state file path for a domain.

    New canonical location: data/browser_profiles/{site}/state.json
    Falls back to old data/browser_sessions/{site}_state.json if the
    profile dir doesn't exist yet (backward compatibility).
    """
    site_key = _domain_key(url)
    new_path = PROFILES_DIR / site_key / "state.json"
    old_path = SESSIONS_DIR / f"{site_key}_state.json"
    # Prefer new profile dir; fall back to old flat file
    if new_path.exists() or not old_path.exists():
        return new_path
    return old_path


async def save_session(page) -> None:
    """Persist the browser context's storage state for the page's domain."""
    from backend.browser.chrome import running_endpoint

    if running_endpoint() is not None:
        # Attached to the owner's Chrome: it keeps its own logins, and a dump would
        # copy every site's cookies into a plain file.
        return
    try:
        path = get_session_path(page.url)
        path.parent.mkdir(parents=True, exist_ok=True)
        context = page.context
        await context.storage_state(path=path.resolve().as_posix())
        logger.info("Saved browser session for %s → %s", page.url, path)
    except Exception as exc:
        logger.debug("Could not save session after CAPTCHA: %s", exc)


async def detect_captcha(page) -> bool:
    """Check if a CAPTCHA widget is visible on the page."""
    for selector in _CAPTCHA_SELECTORS:
        try:
            element = await page.query_selector(selector)
            if element:
                visible = await element.is_visible()
                if visible:
                    logger.info("CAPTCHA detected via selector: %s", selector)
                    return True
        except Exception:
            continue
    return False


async def detect_block_page(page) -> bool:
    """Check if the page is a Cloudflare / bot-detection block page.

    Uses the page title and a small body-text sample to detect common
    "Request Blocked", "Just a moment…", and similar challenge pages.
    """
    try:
        title = (await page.title() or "").lower()
        for fragment in _BLOCK_TITLE_FRAGMENTS:
            if fragment in title:
                logger.info("Block page detected via title: '%s'", title)
                return True
    except Exception:
        pass

    # Check a snippet of visible body text (first 500 chars)
    try:
        body_text = await page.evaluate(
            "() => (document.body?.innerText || '').slice(0, 500).toLowerCase()"
        )
        for fragment in _BLOCK_TITLE_FRAGMENTS:
            if fragment in body_text:
                logger.info("Block page detected via body text containing '%s'", fragment)
                return True
    except Exception:
        pass

    return False


async def detect_any_block(page) -> bool:
    """Return True if either a CAPTCHA widget or a block page is detected."""
    return await detect_captcha(page) or await detect_block_page(page)


async def wait_for_captcha_resolution(
    page,
    job_id: int | None = None,
    poll_interval: float = 2.0,
    timeout: float = 300.0,
    cancel_event: asyncio.Event | None = None,
) -> bool:
    """Broadcast CAPTCHA/block notification and poll until resolved or timeout.

    Returns True if resolved, False on timeout *or* on user cancellation.

    T4a: ``cancel_event`` lets the apply-flow short-circuit the poll if the
    user clicks "Cancel" in the UI while the browser is paused on a
    captcha page. Without it the user has to first solve the captcha
    before their cancel takes effect — see deep-dive §12 SEV-1.
    """
    try:
        from backend.api.ws import manager as ws_manager
        from backend.api.ws_models import CaptchaDetected, CaptchaResolved
    except ImportError:
        logger.warning("WS manager not available for CAPTCHA notification")
        return False

    site = urlparse(page.url).hostname or "unknown"

    await ws_manager.broadcast(
        CaptchaDetected(
            site=site,
            job_id=job_id,
            message=f"CAPTCHA / block detected on {site} — please solve it in the browser window",
        )
    )

    try:  # the owner may be away from the page: push to the phone too
        from backend.monitor.notify import notify_text

        # No site name: it often is the employer's.
        await notify_text("Captcha: your turn", "Solve the check in the JobPilot window")
    except Exception:  # noqa: BLE001 - a push that fails must not stop the wait
        logger.warning("Captcha push failed", exc_info=True)

    elapsed = 0.0
    while elapsed < timeout:
        # Honour user cancellation immediately — do not wait for the next
        # poll interval and do not require the user to solve the captcha
        # first.
        if cancel_event is not None and cancel_event.is_set():
            logger.info("Captcha wait cancelled by user on %s after %.1fs", site, elapsed)
            await ws_manager.broadcast(CaptchaResolved(job_id=job_id))
            return False

        # Sleep in small slices so a cancel arriving mid-interval is
        # acted on within ~0.5s rather than after a full ``poll_interval``.
        slept = 0.0
        slice_s = 0.5
        while slept < poll_interval:
            this_slice = min(slice_s, poll_interval - slept)
            await asyncio.sleep(this_slice)
            slept += this_slice
            if cancel_event is not None and cancel_event.is_set():
                logger.info(
                    "Captcha wait cancelled by user on %s mid-poll after %.1fs",
                    site,
                    elapsed + slept,
                )
                await ws_manager.broadcast(CaptchaResolved(job_id=job_id))
                return False
        elapsed += poll_interval

        if not await detect_any_block(page):
            logger.info("Block resolved on %s after %.1fs", site, elapsed)
            await ws_manager.broadcast(CaptchaResolved(job_id=job_id))
            await save_session(page)
            return True

    logger.warning("Block resolution timed out on %s after %.1fs", site, timeout)
    await ws_manager.broadcast(CaptchaResolved(job_id=job_id))
    return False


async def _has_recaptcha(page) -> bool:
    """True when a reCAPTCHA v2 widget is on the page — the only kind the in-page
    solver handles. Cloudflare and hCaptcha blocks go to the human path."""
    for selector in (".g-recaptcha", "iframe[src*='recaptcha']", 'iframe[title="reCAPTCHA"]'):
        try:
            element = await page.query_selector(selector)
            if element and await element.is_visible():
                return True
        except Exception:
            continue
    return False


async def _try_inpage_solve(page, job_id: int | None = None) -> str:
    """Attempt an automated in-page reCAPTCHA solve. Returns the token, or
    "" without one; never raises, so any failure falls through to the human wait.

    A fast reachability pre-check means a down model host returns at once instead
    of paying the per-request solve timeout.
    """
    try:
        if not await _has_recaptcha(page):
            return ""
        from backend.applier.recaptcha_inpage import model_reachable, solve_recaptcha_in_page

        if not await model_reachable(
            _settings.captcha_model_url,
            timeout_s=_settings.captcha_model_health_timeout_seconds,
        ):
            logger.info("Captcha model unreachable (pre-check); using the human path")
            return ""

        token = await solve_recaptcha_in_page(
            page,
            model_url=_settings.captcha_model_url,
            model_name=_settings.captcha_model_name,
            api_key=_settings.captcha_model_api_key.get_secret_value(),
            model_timeout_s=_settings.captcha_model_timeout_seconds,
            max_rounds=_settings.captcha_max_rounds,
            pace=_settings.captcha_solver_pace,
            method=_settings.captcha_method,
            method_4x4=_settings.captcha_method_4x4,
            band_low=_settings.captcha_band_low,
            band_high=_settings.captcha_band_high,
            tile_threshold=_settings.captcha_tile_threshold,
            min_overlap=_settings.captcha_min_overlap,
            box_pad=_settings.captcha_box_pad,
            per_tile_concurrency=_settings.captcha_per_tile_concurrency,
            logger=logger,
        )
    except Exception:  # noqa: BLE001 - never let the solver break the human path
        logger.warning("In-page captcha solve raised; falling back to human", exc_info=True)
        return ""
    if not token:
        return ""
    # Solved: mirror the human success path — announce resolved + persist.
    try:
        from backend.api.ws import manager as ws_manager
        from backend.api.ws_models import CaptchaResolved

        await ws_manager.broadcast(CaptchaResolved(job_id=job_id))
    except ImportError:
        logger.warning("WS manager not available for CAPTCHA notification")
    await save_session(page)
    logger.info(
        "reCAPTCHA on %s solved automatically in-page",
        urlparse(page.url).hostname or "unknown",
    )
    return token


async def try_solver(page, job_id: int | None = None) -> str:
    """The answer of one automated try, or "". Only when the owner left it on and a model is
    set. Never raises."""
    if not (_settings.captcha_solver_enabled and _settings.captcha_model_url):
        return ""
    return await _try_inpage_solve(page, job_id=job_id)


async def check_and_handle_captcha(
    page,
    job_id: int | None = None,
    cancel_event: asyncio.Event | None = None,
) -> bool:
    """Convenience: detect + handle in one call.

    Returns True if a CAPTCHA/block was found and handled.

    T4a: ``cancel_event`` is forwarded to
    :func:`wait_for_captcha_resolution` so the user can cancel out of a
    long captcha wait without first solving it.
    """
    if await detect_any_block(page):
        from backend.browser.chrome import owner_answers

        # In-page-first: try to solve a reCAPTCHA automatically inside JobPilot's
        # own page before pausing for the human. Gated on the flag so that, when
        # off (or with no model configured), the path below is exactly today's.
        if await try_solver(page, job_id):
            return True
        # Could not solve automatically: fall through to the human wait below.

        with owner_answers(page):
            return await wait_for_captcha_resolution(page, job_id=job_id, cancel_event=cancel_event)
    return False
