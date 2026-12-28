"""Assisted apply with the form driver, or the older tiers when it is off."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Callable, Optional

from backend.applier import RESULT_AWAITING_USER, RESULT_FAILED
from backend.applier._strategy_common import restricted_tools, run_capped
from backend.applier._strategy_common import (
    FORM_MODEL_STOPPED,
    PHONE_NUMBER_NOTE,
    build_browser,
    is_multi_step_site,
    site_profile_key,
)
from backend.applier.manual_apply import ApplicationResult
from backend.applier.site_policy import BlockedSite, may_automate, owner_message
from backend.browser.chrome import AttachBlocked
from backend.config import settings
from backend.security.sanitizer import sanitize_url

logger = logging.getLogger(__name__)

try:
    from browser_use import Agent, Browser  # type: ignore

    _BROWSER_USE_AVAILABLE = True
except ImportError:
    _BROWSER_USE_AVAILABLE = False
    Agent = None  # type: ignore
    Browser = None  # type: ignore

# T4a: ``_site_key`` removed in favour of the canonical
# :func:`backend.applier.captcha_handler.site_profile_key` (re-exported via
# ``_strategy_common``). See the matching comment in ``auto_apply.py`` and the
# ``site_profile_key`` docstring for why this matters (preflight wrote sessions
# under the underscore form; the old ``_site_key`` looked in a sibling
# directory that never existed and silently logged in as a guest every time).
#
# M1-T6: ``_is_multi_step_site`` and ``_MULTI_STEP_DOMAINS`` moved to
# ``_strategy_common.is_multi_step_site`` (identical copy shared with
# ``auto_apply``).


class AssistedApplyStrategy:
    """Pre-fill the form and leave the browser open for user to review and submit.

    Uses the configured form driver without falling back after it stops.
    Without a form driver, tries Tier 1 (PlaywrightFormFiller.fill_only) for
    simple sites and Tier 2 (browser-use) for multi-step sites.
    """

    def __init__(
        self,
        on_review: Optional[Callable[..., Optional[dict]]] = None,
        on_get_patches: Optional[Callable[[int], dict]] = None,
    ) -> None:
        # Engine callback invoked at apply_review broadcast time so the
        # pending-review snapshot is cached for HTTP re-fetch.
        self._on_review = on_review
        # Engine accessor returning the user's field edits to re-fill before
        # submit (selector→value), threaded down to the Tier-1 form filler.
        self._on_get_patches = on_get_patches

        try:
            from backend.llm.factory import make_llm_client
            from backend.applier.form_filler import PlaywrightFormFiller
            self._form_filler = PlaywrightFormFiller(
                llm_client=make_llm_client(),
                on_review=on_review,
                on_get_patches=on_get_patches,
            )
        except Exception as exc:
            logger.warning("Could not initialise PlaywrightFormFiller: %s — Tier 1 disabled", exc)
            self._form_filler = None  # type: ignore[assignment]

    async def apply(
        self,
        apply_url: str,
        full_name: str = "",
        email: str = "",
        phone: str = "",
        location: str = "",
        additional_answers: str = "",
        cv_pdf: Path | None = None,
        letter_pdf: Path | None = None,
        on_browser: Callable[[Any], None] | None = None,
        request_id: int | None = None,
        linkedin_url: str = "",
        job_id: int | None = None,
        cancel_event=None,
    ) -> ApplicationResult:
        """*on_browser* receives this run's live Tier-2 browser (per run, never
        strategy state: concurrent applies must not see each other's handle)."""
        apply_url = sanitize_url(apply_url)
        if not apply_url:
            return ApplicationResult(
                status="cancelled", method="assisted", message="Invalid apply URL"
            )

        if not may_automate(apply_url):
            return ApplicationResult(
                status=RESULT_FAILED, method="assisted", message=owner_message(apply_url)
            )

        from backend.applier.harness.form_config import form_driver_enabled

        if await form_driver_enabled():
            from backend.applier.engine import ApplicantInfo
            from backend.applier.harness.runner import harness_apply

            result = await harness_apply(
                mode="assisted", apply_url=apply_url, job_id=job_id,
                applicant=ApplicantInfo(
                    full_name=full_name, email=email, phone=phone, location=location,
                    linkedin_url=linkedin_url, additional_answers_json=additional_answers,
                ),
                cv_pdf=cv_pdf, letter_pdf=letter_pdf,
                cancel_event=cancel_event,
                on_review=self._on_review, on_get_patches=self._on_get_patches,
                on_browser=on_browser,
                request_id=request_id,
            )
            if result is not None:
                return result
            return ApplicationResult(
                status=RESULT_FAILED, method="assisted", message=FORM_MODEL_STOPPED,
                next_action_url=apply_url,
            )

        # ── Tier 1: Playwright direct (skip for multi-step sites) ─────────
        form_filler = self._form_filler
        use_tier1 = (
            settings.APPLY_TIER1_ENABLED
            and form_filler is not None
            and not is_multi_step_site(apply_url)
        )

        if use_tier1 and form_filler is not None:
            try:
                filled = await form_filler.fill_only(
                    apply_url=apply_url,
                    full_name=full_name,
                    email=email,
                    phone=phone,
                    location=location,
                    cv_pdf=cv_pdf,
                    letter_pdf=letter_pdf,
                )
                return ApplicationResult(
                    status=RESULT_AWAITING_USER,
                    method="assisted",
                    next_action_url=apply_url,
                    message=(
                        "Form pre-filled. Please review the open browser window "
                        "and submit manually when ready."
                        + (f" {note}" if (note := (filled or {}).get("note")) else "")
                    ),
                )
            except (AttachBlocked, BlockedSite) as exc:
                # Stop here: only the owner can close the dialog or give another link.
                return ApplicationResult(
                    status=RESULT_FAILED, method="assisted", message=str(exc)
                )
            except Exception as exc:
                logger.warning(
                    "[Tier 1] assisted fill failed for %s — falling back to browser-use: %s",
                    apply_url, exc,
                )

        # ── Tier 2: browser-use agent (LLM + Playwright) ──────────────────
        if not _BROWSER_USE_AVAILABLE or Agent is None:
            logger.warning("browser-use not available — falling back to manual open")
            import webbrowser
            webbrowser.open(apply_url)
            return ApplicationResult(
                status=RESULT_AWAITING_USER,
                method="assisted",
                next_action_url=apply_url,
                message=f"browser-use not installed. Opened {apply_url} manually.",
            )

        from backend.llm.factory import make_browser_llm

        try:
            llm = make_browser_llm()
        except ValueError as exc:
            logger.warning("[Tier 2 assisted] %s — Tier 2 disabled", exc)
            return ApplicationResult(
                status=RESULT_AWAITING_USER,
                method="assisted",
                next_action_url=apply_url,
                message="Browser model unavailable. Open the application URL and complete it manually.",
            )

        # Build a detailed task prompt
        task = self._build_fill_task(
            apply_url=apply_url,
            full_name=full_name,
            email=email,
            phone=phone,
            location=location,
            additional_answers=additional_answers,
            cv_pdf=cv_pdf,
            letter_pdf=letter_pdf,
        )

        # T4a: reuse saved session (cookies/auth) from scraping using the
        # canonical key — same as captcha_handler / form_filler — so we
        # read the storage_state file preflight wrote.
        site_key = site_profile_key(apply_url)
        profiles_dir = Path(settings.jobpilot_data_dir) / "browser_profiles"
        state_path = profiles_dir / site_key / "state.json"

        logger.info(
            "[Tier 2 assisted] Starting browser-use for %s state=%s",
            apply_url, state_path,
        )

        browser_kwargs: dict = dict(
            headless=settings.jobpilot_apply_headless,
            keep_alive=True,
            minimum_wait_page_load_time=3.0,
            wait_for_network_idle_page_load_time=15.0,
            disable_security=True,
        )
        if state_path.exists():
            logger.info("[Tier 2 assisted] Loading saved session from %s", state_path)
        else:
            logger.warning("[Tier 2 assisted] No saved session — browser will not be logged in")

        try:
            browser = build_browser(browser_kwargs, state_path, apply_url=apply_url)
        except RuntimeError as exc:  # the container has no browser for the agent
            return ApplicationResult(
                status=RESULT_FAILED, method="assisted", message=str(exc), next_action_url=apply_url
            )
        if on_browser is not None:
            on_browser(browser)
        try:
            file_paths = []
            if cv_pdf and cv_pdf.exists():
                file_paths.append(str(cv_pdf.resolve()))
            if letter_pdf and letter_pdf.exists():
                file_paths.append(str(letter_pdf.resolve()))

            agent = Agent(
                task=task, llm=llm, browser=browser,
                available_file_paths=file_paths or None,
                # W08: no navigation, scripts or file writes while preparing.
                tools=restricted_tools(allow_upload=True),
                # Retry malformed action-JSON (common with local reasoning
                # models) on a fresh client instead of aborting the run.
                fallback_llm=make_browser_llm(),
            )
            await run_capped(agent)
            logger.info("[Tier 2 assisted] Agent completed for %s", apply_url)
            from backend.applier.auto_apply import submitted_during_preparation

            early = await submitted_during_preparation(browser)
            if early is not None:  # W08: the agent clicked submit on its own
                return early.model_copy(update={"method": "assisted"})
        except Exception as exc:
            logger.exception(
                "Assisted apply agent failed for %s: %s", apply_url, exc
            )
            # Review I3: the agent may have clicked submit before it crashed.
            from backend.applier.auto_apply import submitted_during_preparation

            early = await submitted_during_preparation(browser)
            if early is not None:
                return early.model_copy(update={"method": "assisted"})
            # Do NOT return a success "assisted" result — the agent
            # never finished pre-filling, so there is nothing for the
            # user to review. Surface the failure to the caller. This
            # is a crash, not a user/limit cancellation, so the status
            # is RESULT_FAILED (not RESULT_CANCELLED).
            return ApplicationResult(
                status=RESULT_FAILED,
                method="assisted",
                message=(
                    "Assisted apply crashed before form pre-fill completed: "
                    f"{exc}"
                ),
            )

        # Browser stays open — user reviews and submits manually
        return ApplicationResult(
            status=RESULT_AWAITING_USER,
            method="assisted",
            next_action_url=apply_url,
            message=(
                "Form pre-filled via the LLM agent. Please review the open browser "
                "window and submit manually when ready."
            ),
        )

    def _build_fill_task(
        self,
        apply_url: str,
        full_name: str,
        email: str,
        phone: str,
        location: str,
        additional_answers: str,
        cv_pdf: Path | None,
        letter_pdf: Path | None,
    ) -> str:
        """Build the browser-use agent task prompt."""
        is_linkedin = "linkedin.com" in apply_url.lower()

        lines: list[str] = []

        if is_linkedin:
            lines.append(
                "You are on a LinkedIn job page. Your task is to fill the application form.\n\n"
                "STEPS:\n"
                "1. Navigate to the job page URL below.\n"
                "2. Look for an 'Easy Apply' or 'Apply' button and click it.\n"
                "   - If you see a login page, report that login is required and stop.\n"
                "3. A modal/dialog will open with an application form.\n"
                "4. Fill in ALL form fields using the applicant details below.\n"
                "5. If there are multiple pages/steps, click 'Next' to proceed, "
                "filling fields as you go.\n"
                "6. Upload the CV/resume file when you see a file upload field.\n"
                "7. STOP before the final 'Submit application' button. Do NOT submit.\n"
            )
        else:
            lines.append(
                "You are applying for a job. Fill out the application form.\n\n"
                "STEPS:\n"
                "1. Navigate to the job page URL below.\n"
                "2. If there is an 'Apply' button, click it to open the form.\n"
                "3. Fill in ALL form fields using the applicant details below.\n"
                "4. Upload the CV/resume file when you see a file upload field.\n"
                "5. STOP before clicking Submit. Do NOT submit.\n"
            )

        lines.append(f"\nURL: {apply_url}\n")
        lines.append(
            f"\nAPPLICANT DETAILS:\n"
            f"  Full Name: {full_name}\n"
            f"  Email: {email}\n"
            f"  Phone: {phone}\n"
            f"  Location: {location}\n"
            + PHONE_NUMBER_NOTE
        )

        if cv_pdf and cv_pdf.exists():
            lines.append(f"\nCV/Resume file to upload: {cv_pdf.resolve()}\n")
        if letter_pdf and letter_pdf.exists():
            lines.append(f"Cover letter file to upload: {letter_pdf.resolve()}\n")

        if additional_answers:
            try:
                parsed = json.loads(additional_answers)
                if isinstance(parsed, dict) and parsed:
                    lines.append("\nAdditional information for form questions:\n")
                    for k, v in parsed.items():
                        lines.append(f"  {k}: {v}\n")
            except Exception:
                pass

        lines.append(
            "\nIMPORTANT: Do NOT click Submit. Stop after filling all fields.\n"
        )

        return "".join(lines)


__all__ = ["AssistedApplyStrategy"]
