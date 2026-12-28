"""Tier 1 apply: Playwright direct form filler + single LLM call.

Architecture mirrors ScraplingFetcher (scraping Tier 1):
  1. open_context()         — attach to the JobPilot Chrome, or launch a site profile
  2. page.goto(apply_url)
  3. check_and_handle_captcha() — pause for the owner if a challenge shows
  4. _form_content()        — DOM field inventory (markdown skeleton as fallback)
  5. _build_fill_prompt()   — build single LLM prompt
  6. LLM call               — returns JSON field mapping
  7. page.fill() / page.set_input_files()
  8. broadcast apply_review WS
  9. wait confirm/cancel
  10. page.click(submit_selector)
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Optional

from backend.applier.site_policy import refuse_blocked_site
from backend.config import settings
from backend.defaults import (
    MAX_LEN_ADDITIONAL_ANSWERS,
    MAX_LEN_EMAIL,
    MAX_LEN_FULL_NAME,
    MAX_LEN_LOCATION,
    MAX_LEN_PHONE,
)
from backend.security.sanitizer import sanitize_for_prompt

if TYPE_CHECKING:
    from backend.llm.base import LLMClient

logger = logging.getLogger(__name__)

#: W08: correction/re-review rounds before an attempt gives up without submitting.
_MAX_REVIEW_ROUNDS = 5

_MAX_FORM_CHARS = 15_000

# Tags to strip — keep form skeleton only
_NOISE_TAGS = {"script", "style", "nav", "footer", "header", "noscript", "svg", "iframe"}
# Attributes to keep on form elements
_KEEP_ATTRS = {"id", "name", "type", "placeholder", "required", "for", "class", "action", "method"}

#: DOM field inventory as JSON: selector, name, label, type, required. The
#: page markdown it replaces drops ``<input>`` elements, so the LLM had to
#: guess selectors (and often returned an empty mapping).
# ponytail: only fields with an id or a name get a selector (submit buttons
# also by type); anonymous fields are skipped. Upgrade path: emit an
# nth-of-type path for them.
_FIELDS_JS = """() => JSON.stringify(
  [...document.querySelectorAll('input, select, textarea, button')]
  .filter(e => e.type !== 'hidden' && (e.tagName !== 'BUTTON' || e.type === 'submit'))
  .map(e => {
    const tag = e.tagName.toLowerCase();
    const label = (e.labels && e.labels[0] ? e.labels[0].innerText
      : e.getAttribute('aria-label') || e.placeholder || e.innerText || '').trim().slice(0, 120);
    const selector = e.id ? '#' + CSS.escape(e.id)
      : e.name ? tag + '[name="' + CSS.escape(e.name) + '"]'
      : e.type === 'submit' ? tag + '[type=submit]' : null;
    const required = !!e.required || e.getAttribute('aria-required') === 'true';
    return {selector, name: e.name || '', label, type: e.type || tag, required};
  })
  .filter(f => f.selector))"""


async def _publish_review(
    job_id: int, fields: dict, screenshot_b64: str | None, note: str, *, on_review=None
) -> None:
    """Record the snapshot (engine assigns review_id/revision), then broadcast it."""
    snapshot = (
        on_review(job_id, filled_fields=fields, screenshot_b64=screenshot_b64)
        if on_review is not None
        else None
    ) or {}
    try:
        from backend.api.ws import manager as ws_manager  # type: ignore
        from backend.api.ws_models import ApplyReview  # type: ignore

        await ws_manager.broadcast(
            ApplyReview(
                type="apply_review",
                job_id=job_id,
                filled_fields=fields,
                screenshot_base64=screenshot_b64,
                review_id=snapshot.get("review_id"),
                revision=snapshot.get("revision"),
                note=note or None,
            )
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not broadcast apply_review: %s", exc)


class ReviewTimedOut(RuntimeError):
    """Nobody answered the review. The form stays as it is; nothing fills it again."""


async def _wait_decision(confirm_event: asyncio.Event, cancel_event: asyncio.Event) -> bool:
    """True on approval, False on cancel; raises after the review timeout."""
    waiters = [asyncio.ensure_future(confirm_event.wait()), asyncio.ensure_future(cancel_event.wait())]
    try:
        done, _ = await asyncio.wait(waiters, timeout=1800, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for w in waiters:
            w.cancel()
    if not done:
        raise ReviewTimedOut("Confirmation timed out after 30 minutes")
    return confirm_event.is_set() and not cancel_event.is_set()


class PlaywrightFormFiller:
    """Tier 1 apply: direct Playwright DOM manipulation + single LLM call.

    Raises on any unrecoverable error so the caller can fall back to Tier 2.
    """

    def __init__(
        self,
        llm_client: "LLMClient",
        on_review: Optional[Callable[..., Optional[dict]]] = None,
        on_get_patches: Optional[Callable[[int], dict]] = None,
    ) -> None:
        self._llm = llm_client
        # Engine callback invoked at apply_review broadcast time so the
        # pending-review snapshot is cached for HTTP re-fetch.
        self._on_review = on_review
        # Engine accessor returning the user's field edits to re-fill before
        # submit (selector→value). Injected the same way as ``on_review``.
        self._on_get_patches = on_get_patches

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def fill_and_submit(
        self,
        apply_url: str,
        job_id: int,
        full_name: str = "",
        email: str = "",
        phone: str = "",
        location: str = "",
        additional_answers: str = "",
        cv_pdf: Path | None = None,
        letter_pdf: Path | None = None,
        confirm_event: asyncio.Event | None = None,
        cancel_event: asyncio.Event | None = None,
    ) -> dict:
        """Fill form, wait for user review, then submit.

        Returns a dict with keys: status, filled_fields, screenshot_b64.
        Raises on failure so AutoApplyStrategy can fall back to Tier 2.
        """
        from playwright.async_api import async_playwright

        from backend.applier.captcha_handler import (
            check_and_handle_captcha,
            site_profile_key,
        )
        from backend.browser.chrome import dialog_left_open, new_tab, open_context

        site_key = site_profile_key(apply_url)
        profile_dir = Path(settings.jobpilot_data_dir) / "browser_profiles" / site_key
        profile_dir.mkdir(parents=True, exist_ok=True)

        import platform as _platform
        launch_args = [
            "--no-first-run",
        ]
        if _platform.system() == "Windows":
            launch_args.append("--disable-gpu")
        else:
            launch_args.append("--disable-dev-shm-usage")

        pw = await async_playwright().start()
        context = None
        page = None
        attached = False
        try:
            context, attached = await open_context(pw, profile_dir, launch_args)
            page = await new_tab(context)
            await page.goto(apply_url, wait_until="domcontentloaded", timeout=20_000)
            refuse_blocked_site(page.url)

            # Phase 1: inline CAPTCHA check within this browser (no separate window).
            # T4a: forward the cancel_event so the user can short-circuit a
            # long captcha wait without first solving the challenge.
            captcha_handled = await check_and_handle_captcha(
                page, job_id=job_id, cancel_event=cancel_event
            )
            if captcha_handled:
                # If the user cancelled during the captcha wait, exit cleanly
                # with "cancelled" rather than crashing the strategy.
                if cancel_event is not None and cancel_event.is_set():
                    logger.info(
                        "[Tier 1] CAPTCHA wait cancelled by user for job_id=%d", job_id
                    )
                    return {
                        "status": "cancelled",
                        "filled_fields": {},
                        "screenshot_b64": None,
                    }
                # Re-check after resolution — if still blocked, give up.
                from backend.applier.captcha_handler import detect_any_block
                if await detect_any_block(page):
                    raise RuntimeError(f"CAPTCHA on {apply_url} could not be resolved")

            # Phase 2: extract form structure + single LLM call
            form_content = await self._form_content(page)
            prompt = self._build_fill_prompt(
                form_content=form_content,
                full_name=full_name,
                email=email,
                phone=phone,
                location=location,
                additional_answers=additional_answers or None,
                has_cv=cv_pdf is not None and cv_pdf.exists(),
                has_letter=letter_pdf is not None and letter_pdf.exists(),
            )

            raw = await self._llm.generate_text(prompt)
            mapping = self._parse_llm_response(raw)

            # Phase 3: fill fields
            filled_fields: dict[str, str] = {}
            for field in mapping.get("fields", []):
                sel = field.get("selector", "")
                val = field.get("value", "")
                if not sel or not val:
                    continue
                try:
                    await page.fill(sel, val, timeout=3_000)
                    filled_fields[sel] = val
                except Exception as exc:
                    logger.warning("Form fill failed: selector=%r: %s", sel, exc)

            # An empty mapping (unparsable LLM answer, or no selector matched)
            # must never reach review/submit: raise so the caller falls back.
            if not filled_fields:
                raise RuntimeError("no form field could be filled — nothing to submit")

            # Phase 4: file uploads
            if cv_pdf and cv_pdf.exists():
                for fi in mapping.get("file_inputs", []):
                    if fi.get("file") == "cv":
                        try:
                            await page.set_input_files(fi["selector"], str(cv_pdf), timeout=3_000)
                            logger.info("Uploaded CV: %s", cv_pdf)
                        except Exception as exc:
                            logger.warning("CV upload failed: selector=%r: %s", fi["selector"], exc)

            if letter_pdf and letter_pdf.exists():
                for fi in mapping.get("file_inputs", []):
                    if fi.get("file") == "letter":
                        try:
                            await page.set_input_files(fi["selector"], str(letter_pdf), timeout=3_000)
                            logger.info("Uploaded letter: %s", letter_pdf)
                        except Exception as exc:
                            logger.warning("Letter upload failed: selector=%r: %s", fi["selector"], exc)

            # Phases 5–8: review rounds until an approval changes nothing on a
            # page whose values read back; then submit once (W08 / F03).
            return await self._review_and_submit(
                page,
                job_id=job_id,
                mapping=mapping,
                filled_fields=filled_fields,
                documents=[p for p in (cv_pdf, letter_pdf) if p and p.exists()],
                confirm_event=confirm_event,
                cancel_event=cancel_event,
            )

        finally:
            if context:
                try:
                    # Attached: the context is the owner's session. Close our tab only,
                    # and not while the owner still has to answer a dialog in it.
                    if not (attached and await dialog_left_open(page)):
                        await (page.close() if attached else context.close())
                except Exception:
                    pass
            try:
                await pw.stop()
            except Exception:
                pass

    async def _submit_and_verify(self, page, mapping: dict, job_id: int) -> dict:
        """Click submit once, then classify the destination page (W06 / F02).

        Returns ``confirmed`` or ``needs_verification`` with evidence — never
        ``rejected``/failed: once the click was dispatched the attempt keeps
        its slot, so the job cannot be submitted a second time. Never raises
        after the click either (no retry on another tier).
        """
        from backend.applier.verification import page_text, verify_page
        from backend.browser.chrome import dialog_note

        submit_sel = mapping.get("submit_selector", "button[type=submit]")
        before_url = page.url
        before_text = await page_text(page)
        try:
            await page.click(submit_sel, timeout=5_000)
        except Exception as exc:  # noqa: BLE001 — the click may have been dispatched
            logger.warning("[Tier 1] submit click raised for job_id=%d: %s", job_id, exc)
            return {"status": "needs_verification", "evidence": f"submit click raised: {exc}"[:300]}
        logger.info("[Tier 1] Clicked submit for job_id=%d — verifying destination", job_id)
        try:
            await page.wait_for_load_state("networkidle", timeout=10_000)
        except Exception:  # noqa: BLE001 — a slow page is still inspected below
            pass
        check = await verify_page(page, before_url=before_url, before_text=before_text)
        status = "confirmed" if check.outcome == "confirmed" else "needs_verification"
        evidence = " ".join(filter(None, [check.evidence, dialog_note(page)]))
        logger.info("[Tier 1] job_id=%d submission %s: %s", job_id, status, evidence)
        return {"status": status, "evidence": evidence}

    async def _review_and_submit(
        self,
        page,
        *,
        job_id: int,
        mapping: dict,
        filled_fields: dict[str, str],
        documents: list[Path],
        confirm_event: asyncio.Event | None,
        cancel_event: asyncio.Event | None,
    ) -> dict:
        """Review → (correct → re-review)* → checks → submit (W08 / F03).

        Submission happens only after an approval that changed nothing, for a
        snapshot whose field values still read back from the page, on the same
        destination host, with no invalid fields, and with the attached files
        unchanged since the attempt began. Any correction, failed read-back,
        page mutation or redirect starts a new review round instead.
        """
        from urllib.parse import urlsplit

        from backend.applier.verification import PROBE_JS
        from backend.browser.chrome import DIALOG_OPEN, dialog_left_open, owner_answers
        from backend.latex.artifacts import sha256_file

        confirm_event = confirm_event or asyncio.Event()
        cancel_event = cancel_event or asyncio.Event()
        doc_hashes = {p: sha256_file(p) for p in documents}
        fields = dict(filled_fields)
        note = ""
        for _round in range(_MAX_REVIEW_ROUNDS):
            reviewed_host = urlsplit(page.url).hostname
            screenshot_b64 = await self._screenshot(page)
            confirm_event.clear()  # before publishing: an instant approval must not be erased
            await self._publish_review(job_id, fields, screenshot_b64, note)
            with owner_answers(page):
                decided = await self._wait_decision(confirm_event, cancel_event)
            if await dialog_left_open(page):
                # It may be the site's own "Send?": nobody can say that nothing was sent.
                return {"status": "needs_verification", "evidence": DIALOG_OPEN,
                        "filled_fields": fields, "screenshot_b64": screenshot_b64}
            if not decided:
                return {"status": "cancelled", "filled_fields": fields, "screenshot_b64": screenshot_b64}

            patches = (self._on_get_patches(job_id) if self._on_get_patches else None) or {}
            if patches:
                for sel, val in patches.items():
                    try:
                        await page.fill(sel, val, timeout=3_000)
                    except Exception as exc:  # noqa: BLE001 — read-back below decides
                        logger.warning("Correction fill failed: selector=%r: %s", sel, exc)
                fields = await self._read_back(page, fields)
                failed = [s for s, v in patches.items() if fields.get(s) != v]
                note = (
                    f"{len(failed)} correction(s) could not be applied: {', '.join(failed[:5])}"
                    if failed
                    else "Corrections applied — review the result."
                )
                continue

            current = await self._read_back(page, fields)
            if current != fields:
                fields, note = current, "The page changed after your review — check it again."
                continue
            if urlsplit(page.url).hostname != reviewed_host:
                note = f"The page moved to {urlsplit(page.url).hostname} — check it again."
                continue
            try:
                invalid = int(json.loads(await page.evaluate(PROBE_JS)).get("invalid", 0))
            except Exception:  # noqa: BLE001
                invalid = 0
            if invalid:
                note = f"{invalid} field(s) are still invalid or required — fix them first."
                continue
            changed = [p.name for p, h in doc_hashes.items() if not p.exists() or sha256_file(p) != h]
            if changed:
                return {
                    "status": "rejected",
                    "evidence": f"attached document(s) changed after review: {', '.join(changed)} — nothing was submitted",
                    "filled_fields": fields,
                    "screenshot_b64": screenshot_b64,
                }
            outcome = await self._submit_and_verify(page, mapping, job_id)
            return {**outcome, "filled_fields": fields, "screenshot_b64": screenshot_b64}
        return {
            "status": "rejected",
            "evidence": f"no stable approved state after {_MAX_REVIEW_ROUNDS} review rounds — nothing was submitted",
            "filled_fields": fields,
            "screenshot_b64": None,
        }

    @staticmethod
    async def _read_back(page, fields: dict[str, str]) -> dict[str, str]:
        out: dict[str, str] = {}
        for sel, val in fields.items():
            try:
                out[sel] = await page.input_value(sel, timeout=2_000)
            except Exception:  # noqa: BLE001 — not an input we can read: keep what we filled
                out[sel] = val
        return out

    @staticmethod
    async def _screenshot(page) -> str | None:
        try:
            import base64

            return base64.b64encode(await page.screenshot(full_page=False)).decode()
        except Exception:  # noqa: BLE001
            return None

    async def _publish_review(self, job_id: int, fields: dict, screenshot_b64: str | None, note: str) -> None:
        await _publish_review(job_id, fields, screenshot_b64, note, on_review=self._on_review)

    _wait_decision = staticmethod(_wait_decision)

    async def fill_only(
        self,
        apply_url: str,
        full_name: str = "",
        email: str = "",
        phone: str = "",
        location: str = "",
        cv_pdf: Path | None = None,
        letter_pdf: Path | None = None,
    ) -> dict:
        """Fill form fields and stop — for assisted apply (user submits manually).

        Returns dict with status='assisted', filled_fields.
        Raises on failure so AssistedApplyStrategy can fall back to browser-use.
        """
        from playwright.async_api import async_playwright

        from backend.applier.captcha_handler import site_profile_key
        from backend.browser.chrome import dialog_note, hand_over, new_tab, open_context

        site_key = site_profile_key(apply_url)
        profile_dir = Path(settings.jobpilot_data_dir) / "browser_profiles" / site_key
        profile_dir.mkdir(parents=True, exist_ok=True)

        launch_args = [
            "--disable-dev-shm-usage",
        ]

        pw = await async_playwright().start()
        context = None
        page = None
        attached = False
        try:
            context, attached = await open_context(pw, profile_dir, launch_args)
            page = await new_tab(context)
            await page.goto(apply_url, wait_until="domcontentloaded", timeout=20_000)
            refuse_blocked_site(page.url)

            form_content = await self._form_content(page)
            prompt = self._build_fill_prompt(
                form_content=form_content,
                full_name=full_name,
                email=email,
                phone=phone,
                location=location,
                additional_answers=None,
                has_cv=cv_pdf is not None and cv_pdf.exists(),
                has_letter=letter_pdf is not None and letter_pdf.exists(),
            )

            raw = await self._llm.generate_text(prompt)
            mapping = self._parse_llm_response(raw)

            filled_fields: dict[str, str] = {}
            for field in mapping.get("fields", []):
                sel = field.get("selector", "")
                val = field.get("value", "")
                if not sel or not val:
                    continue
                try:
                    await page.fill(sel, val, timeout=3_000)
                    filled_fields[sel] = val
                except Exception as exc:
                    logger.warning("Form fill failed: selector=%r: %s", sel, exc)

            if cv_pdf and cv_pdf.exists():
                for fi in mapping.get("file_inputs", []):
                    if fi.get("file") == "cv":
                        try:
                            await page.set_input_files(fi["selector"], str(cv_pdf), timeout=3_000)
                        except Exception as exc:
                            logger.warning("CV upload failed: selector=%r: %s", fi["selector"], exc)

            if letter_pdf and letter_pdf.exists():
                for fi in mapping.get("file_inputs", []):
                    if fi.get("file") == "letter":
                        try:
                            await page.set_input_files(fi["selector"], str(letter_pdf), timeout=3_000)
                        except Exception as exc:
                            logger.warning("Letter upload failed: selector=%r: %s", fi["selector"], exc)

            logger.info("[Tier 1 assisted] Form pre-filled for %s", apply_url)
            # Keep browser open — user completes submission manually
            context = None  # prevent finally from closing it
            hand_over(page)
            return {
                "status": "assisted", "filled_fields": filled_fields, "note": dialog_note(page),
            }

        finally:
            if context:
                try:
                    # Attached: the context is the owner's session. Close our tab only.
                    await (page.close() if attached else context.close())
                except Exception:
                    pass
            try:
                await pw.stop()
            except Exception:
                pass

    # ------------------------------------------------------------------
    # Pure helpers (testable without browser/LLM)
    # ------------------------------------------------------------------

    async def _form_content(self, page) -> str:
        """The form's fields as a JSON inventory; page markdown only as a fallback."""
        try:
            raw = await page.evaluate(_FIELDS_JS)
            if isinstance(raw, str) and json.loads(raw):
                return "Form fields (JSON, use each `selector` verbatim):\n" + raw[:_MAX_FORM_CHARS]
        except Exception as exc:  # noqa: BLE001 — fall back to the page markdown
            logger.warning("[Tier 1] field inventory failed: %s", exc)
        return self._clean_form_html(await page.content())

    def _clean_form_html(self, html: str) -> str:
        """Strip page HTML to form skeleton only (~15 KB max).

        Same pipeline as ScraplingFetcher._clean_html but scoped to forms.
        """
        try:
            from lxml import etree  # type: ignore
            from lxml.html import fromstring  # type: ignore
            from markdownify import markdownify  # type: ignore
        except ImportError:
            logger.warning("[Tier 1] lxml/markdownify not installed — using raw truncation")
            return html[:_MAX_FORM_CHARS]

        try:
            root = fromstring(html)
        except Exception as exc:
            logger.warning("[Tier 1] HTML parse error: %s", exc)
            return html[:_MAX_FORM_CHARS]

        # Remove noise tags
        for tag in _NOISE_TAGS:
            for elem in root.findall(f".//{tag}"):
                parent = elem.getparent()
                if parent is not None:
                    parent.remove(elem)

        # Strip non-essential attributes
        for elem in root.iter():
            attribs = dict(elem.attrib)
            for attr in attribs:
                if attr not in _KEEP_ATTRS:
                    del elem.attrib[attr]

        try:
            html_str = etree.tostring(root, encoding="unicode", method="html")
            md = markdownify(html_str, heading_style="ATX", strip=["img"])
        except Exception as exc:
            logger.warning("[Tier 1] markdownify failed: %s", exc)
            md = ""

        # markdownify drops void elements like <input> — fall back to cleaned HTML
        if not md or not md.strip():
            try:
                md = etree.tostring(root, encoding="unicode", method="html")
            except Exception:
                md = html[:_MAX_FORM_CHARS]

        md = re.sub(r"\n{3,}", "\n\n", md)
        md = re.sub(r"[ \t]+", " ", md)
        return md[:_MAX_FORM_CHARS]

    def _build_fill_prompt(
        self,
        form_content: str,
        full_name: str,
        email: str,
        phone: str,
        location: str,
        additional_answers: str | None,
        has_cv: bool,
        has_letter: bool,
    ) -> str:
        """Build the single LLM prompt for form field mapping."""
        lines = [
            "You are a job application form analyst.",
            "Analyse the form content below and return a JSON object with instructions",
            "for filling every visible field. Use CSS selectors.",
            "",
            "Applicant details:",
            f"  Name: {sanitize_for_prompt(full_name, MAX_LEN_FULL_NAME, 'full_name')}",
            f"  Email: {sanitize_for_prompt(email, MAX_LEN_EMAIL, 'email')}",
            f"  Phone: {sanitize_for_prompt(phone, MAX_LEN_PHONE, 'phone')}",
            f"  Location: {sanitize_for_prompt(location, MAX_LEN_LOCATION, 'location')}",
        ]

        if additional_answers:
            try:
                parsed = json.loads(additional_answers)
                lines.append("")
                lines.append("Additional answers for custom questions:")
                for k, v in (parsed.items() if isinstance(parsed, dict) else []):
                    sk = sanitize_for_prompt(str(k), MAX_LEN_LOCATION, "answer_key")
                    sv = sanitize_for_prompt(str(v), MAX_LEN_ADDITIONAL_ANSWERS, "answer_value")
                    lines.append(f"  {sk}: {sv}")
            except Exception:
                lines.append(
                    f"  Additional context: "
                    f"{sanitize_for_prompt(additional_answers, 500, 'additional_answers')}"
                )

        file_note = []
        if has_cv:
            file_note.append("CV/resume (file='cv')")
        if has_letter:
            file_note.append("cover letter (file='letter')")
        if file_note:
            lines += ["", f"Files available to upload: {', '.join(file_note)}"]

        lines += [
            "",
            "Return ONLY valid JSON — no markdown, no explanation — with this exact structure:",
            '{',
            '  "fields": [{"selector": "CSS_SELECTOR", "value": "VALUE_TO_FILL"}],',
            '  "file_inputs": [{"selector": "CSS_SELECTOR", "file": "cv_or_letter"}],',
            '  "submit_selector": "CSS_SELECTOR_FOR_SUBMIT_BUTTON"',
            '}',
            "",
            "If a field cannot be identified, omit it. Do not invent selectors.",
            "",
            "Form content:",
            form_content,
        ]
        return "\n".join(lines)

    def _parse_llm_response(self, raw: str) -> dict:
        """Extract and parse JSON from the LLM response.

        Returns a safe default dict on any parse failure.
        """
        default: dict = {"fields": [], "file_inputs": [], "submit_selector": "button[type=submit]"}
        if not raw:
            return default
        # Strip markdown code fences if present
        cleaned = re.sub(r"```(?:json)?\s*", "", raw).strip().rstrip("`").strip()
        # Find first JSON object
        m = re.search(r"\{.*\}", cleaned, re.DOTALL)
        if not m:
            logger.warning("[Tier 1] No JSON found in LLM response")
            return default
        try:
            parsed = json.loads(m.group())
            if not isinstance(parsed, dict):
                return default
            parsed.setdefault("fields", [])
            parsed.setdefault("file_inputs", [])
            parsed.setdefault("submit_selector", "button[type=submit]")
            return parsed
        except json.JSONDecodeError as exc:
            logger.warning("[Tier 1] JSON parse error: %s", exc)
            return default


__all__ = ["PlaywrightFormFiller"]
