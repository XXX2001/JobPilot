"""Run the form driver for one application, then review or send the filled form."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import platform
import re
import uuid
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple, TypedDict, assert_never
from urllib.parse import urlsplit

from playwright.async_api import BrowserContext, Frame, Page, Playwright
from playwright.async_api import Error as PlaywrightError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.applier import (
    RESULT_AWAITING_USER,
    RESULT_CANCELLED,
    RESULT_CONFIRMED,
    RESULT_FAILED,
    RESULT_NEEDS_VERIFICATION,
    answers,
    autopilot,
    experience,
    handover,
    persona,
    site_policy,
)
from backend.applier.autopilot import Autopilot
from backend.applier.manual_apply import (
    SENT_PERHAPS,
    ApplicationResult,
    ResultMethod,
    ResultStatus,
)
from backend.applier.review import MAX_REVIEW_ROUNDS, Attempt, ReviewTimedOut
from backend.applier.site_policy import (
    BlockedSite,
    may_type_here,
    off_linkedin,
    refuse_blocked_site,
    site_of,
    unwrap_linkedin_redirect,
)
from backend.applier.verification import classify_page, page_text, verify_page
from backend.browser.choices import SITES
from backend.browser.chrome import DIALOG_OPEN, dialog_left_open, dialog_note, owner_answers
from backend.browser.sessions import NAMES, objected
from backend.config import settings
from backend.database import AsyncSessionLocal
from backend.latex.artifacts import resolve_base_source, sha256_file
from backend.latex.letter_file import make_letter_file
from backend.llm import usage
from backend.llm.chain import LETTER_TOKENS, TEXT_TOKENS, WritingChain
from backend.matching.cv_parser import readable
from backend.matching.prefs import load_prefs
from backend.models.assist import PrepareRequest, StoredAnswer
from backend.monitor.awake import stay_awake
from backend.monitor.judge import given
from backend.scraping import budget
from backend.scraping.chrome_reader import ONE_STOP, objection_on, objections
from backend.security.sanitizer import sanitize_url
from backend.utils.time import naive_utc_now

from . import accounts, mailbox, pace, stranger
from .account_flow import AccountFlow, account_page, site_host
from .agent import (
    _MAY_HAVE_SENT,
    MAX_IDLE_STEPS,
    NO_PROGRESS,
    Setup,
    build_goal,
    human_pause,
    run_harness,
)
from .controls import CLEAR_SEND, check_this_field, markers, saved_question
from .execute import act
from .form_config import LOCAL_ONLY_HINT, FormModelConfig, load_form_config, usable_models
from .form_model import CONCERNS, NO_ANSWER, Fact, ModelChain, _normal, plain_identity
from .denials import asks_application
from .infer import WITH_THEM, Papers, company_names, group_employment, heard_of_it, infer
from .outcome import (
    MAYBE_SENT,
    NOT_SENT,
    Doubt,
    HarnessBlocked,
    HarnessResult,
    PostingClosed,
    SiteObjected,
    was_pressed,
    watch_press,
    used_since,
)
from .page_types import Control, Identity, Snapshot, controls, identity_of
from .entry_guard import watch_entry
from .phone import device_type, wrong_under
from .second_look import Marked, harmless
from .site_entry import open_site_form, site_button
from .snapshot import StalePage, fresh, observe
from .trace import StepTrace
from .unattended import (
    accepted_by_sending,
    account_address,
    beside_the_notice,
    contradicts,
    kept_by_the_site,
    lines_apart,
    names_outside_lists,
    notice_only,
    only_sends,
    own_page,
    read_page,
    same_value,
    site_notice,
    ticked_again,
    unproven,
    unproven_countries,
    withheld,
    written,
)
from .writing import TEXT_CHARS, Text, TextWanted, clip, writing_prompt

if TYPE_CHECKING:
    from backend.applier.engine import ApplicantInfo

logger = logging.getLogger(__name__)
MAYBE_BY_OWNER = (
    "The form may have been sent in the tab meanwhile. Look on the job site before applying again.")
MAY_BE_SENT = "The page may have sent the application after the CAPTCHA was answered."
PAGE_CHANGED = (
    "The page changed after the last check, so JobPilot did not send the form. "
    "Review and submit in the open tab."
)
#: A check page can pass by itself after a few seconds.
ALONE_WAIT_S = 20
#: How long the page is read again for its confirmation after a send, and how often.
CONFIRMATION_WAIT_S = 20.0
_CONFIRMATION_LOOK_S = 0.5

#: How many times, one second apart, a LinkedIn posting is looked at for its way to apply.
_LINKEDIN_LOOKS = 8

# LinkedIn wraps offsite apply links ("Apply on company website") in a redirect page.
_LINKEDIN_OFFSITE_APPLY = """() => {
    const a = [...document.querySelectorAll('a[href]')].find(e =>
        /\\/(safety\\/go|redir\\/redirect)\\/?\\?/.test(e.href) &&
        /apply|postul|candidat/i.test(e.innerText + ' ' + (e.getAttribute('aria-label') || '')));
    return a ? a.href : null;
}"""

# Since late 2026 the posting shows a button without an address ("Apply on company website");
# the data of the page names the employer's address under this key (live 2026-12-30). A posting
# with LinkedIn's own form does not carry the key.
_LINKEDIN_OFFSITE_DATA = """() => {
    const found = new Set();
    for (const script of document.querySelectorAll('script:not([src])'))
        for (const m of script.textContent.matchAll(
                /"offsiteApplyUrl"\\s*:\\s*("(?:[^"\\\\]|\\\\.)*")/g))
            try { found.add(JSON.parse(m[1])); } catch (error) { found.add(''); }
    return [...found];
}"""

_LINKEDIN_OFFSITE_BUTTON = """() => [
    ...document.querySelectorAll('button,[role=button]')].some(e => {
    const name = (e.getAttribute('aria-label') || '') + ' ' + e.innerText;
    return !e.disabled && e.checkVisibility({checkVisibilityCSS: true}) &&
        /apply|postul|candidat|bewerb/i.test(name) &&
        /company (?:web)?site|site (?:web )?de l['’]entreprise|unternehmens(?:web)?se?ite/i
        .test(name); })"""
# The line by which LinkedIn closes a posting, alone in its element and in no list or side
# column (cards of similar jobs), on a page with no sign of a way to apply, of an application
# already sent or of a sign-in. Any doubt leaves the posting to the form driver, as before.
_LINKEDIN_CLOSED = """() => {
    const shown = e => e.checkVisibility({checkVisibilityCSS: true});
    if ([...document.querySelectorAll('input[type=password]')].some(shown)) return null;
    const controls = [...document.querySelectorAll('button,[role=button]')].filter(shown);
    if (controls.some(e => e.disabled || /appl[iy]|postul|candidat|bewerb|solicit|candidar/i
        .test((e.getAttribute('aria-label') || '') + ' ' + e.innerText))) return null;
    const lines = document.body.innerText.split('\\n').map(l => l.trim());
    const done = new RegExp(
        '^(?:applied\\\\b|application (?:sent|submitted)|candidature envoyée|' +
        'vous avez postulé|beworben)', 'i');
    if (lines.some(l => done.test(l))) return null;
    const line = new RegExp(
        '^(?:(?:no longer|not currently) accepting applications|' +
        "n['’]accepte plus (?:de )?candidatures?|ne reçoit plus de candidatures?)[.]?$", 'i');
    const said = [...document.querySelectorAll('body *')].find(e => shown(e) &&
        !e.children.length && line.test(e.textContent.trim()) &&
        !e.closest('aside,[role=complementary],li,[role=listitem],a'));
    return said ? said.textContent.trim() : null;
}"""


# A posting page's link to its application form: the whole link text is an apply verb.
_POSTING_APPLY_LINK = """() => {
    const verb = new RegExp(
        String.raw`^\\W*(apply( now| online| for this (job|position))?|` +
        String.raw`postuler( maintenant| en ligne| à cette offre| à ce poste)?|` +
        String.raw`je suis intéressé(?:e|\\(e\\))?|i(?:['’]m| am) interested|` +
        String.raw`je postule|candidater|(jetzt )?bewerben)\\W*$`, 'i');
    // A menu can request its choices by POST. Leave it to the guarded entry path.
    const links = [...document.querySelectorAll('a[href]')];
    if (links.some(e => e.matches('[aria-haspopup=true][aria-expanded],[aria-haspopup=menu]') &&
        e.getClientRects().length && /^(?:apply|postuler|bewerben|candidater)\\b/i.test(e.innerText.trim())))
        return null;
    const a = links.find(e =>
        /^https?:/.test(e.href) && e.href.split('#')[0] !== location.href.split('#')[0] &&
        e.getClientRects().length && verb.test(e.innerText.trim()));
    if (!a || a.matches('[aria-haspopup=true][aria-expanded],[aria-haspopup=menu]')) return null;
    // Such a link can send a stored profile at once: it is the owner's.
    if (/\\b(saved|stored|enregistrée?|gespeichert\\w*)\\s+(profile?|resume|cv|lebenslauf)|\\b(one|1|un)[ -]?cli(ck|c)\\b|\\b(quick|easy) apply\\b|candidature (rapide|simplifiée)/i
        .test(document.body.innerText)) return null;
    for (let e = a; e; e = e.parentElement)
        if (/submit|fetch|send|post\\s*\\(|xmlhttp/i.test(e.getAttribute('onclick') || '')) return null;
    document.querySelectorAll('[data-jobpilot-apply]').forEach(e => e.removeAttribute('data-jobpilot-apply'));
    a.setAttribute('data-jobpilot-apply', '');
    a.removeAttribute('target');  // stay in the harness's tab
    return a.href;
}"""
_MAX_POSTING_HOPS = 3
# Whether the page holds an application form, not just a job-search box or alert widget
# (live: career.fanuc.eu's "Rechercher par mot-clé / lieu" and a job-alert number field).
_HAS_APPLICATION_FIELDS = """() => {
    const searchy = e => !!e.closest('form[role=search], [role=search], form[action*="search" i]') ||
        /search|recherch|suche|keyword|^q$|location/i.test(
            [e.name, e.id, e.placeholder, e.getAttribute('aria-label')].join(' '));
    const fields = [...document.querySelectorAll('input, textarea, select')]
        .filter(e => (e.type === 'file' || e.getClientRects().length) && !e.disabled && !searchy(e));
    if (fields.some(e => ['email', 'tel', 'file'].includes(e.type) || e.tagName === 'TEXTAREA')) return true;
    return fields.filter(e => e.tagName === 'SELECT' || e.type === 'text').length >= 2;
}"""


def _is_linkedin(url: str) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    return host == "linkedin.com" or host.endswith(".linkedin.com")


async def _follow_offsite_apply(
    page: Page, arrived: Callable[[str], None] | None = None,
    public: Callable[[str], None] | None = None,
) -> None:
    """From a job posting, open its application form before the harness starts.

    The harness never clicks a link that reads like "Apply", so without this it stops
    on the posting with nothing filled (live runs 2026-11-15: LinkedIn to contactrh.com,
    then FANUC's SuccessFactors posting to its apply page). Links are followed with a
    a GET from LinkedIn. On an employer posting a link can run a script, so the
    press counts as a possible send until its effect is known.
    *public* gets the employer's address as the posting names it, before any redirect.
    """
    refuse_blocked_site(page.url)
    if _is_linkedin(page.url):
        href, offsite, own = None, False, False
        for _ in range(_LINKEDIN_LOOKS):  # the top card renders after domcontentloaded
            href = await page.evaluate(_LINKEDIN_OFFSITE_APPLY)
            own = await site_button(page) is not None
            offsite = not href and not own and await page.evaluate(_LINKEDIN_OFFSITE_BUTTON)
            if href or own or offsite:
                break
            await page.wait_for_timeout(1000)
        target = unwrap_linkedin_redirect(href) if href else None
        if offsite:
            # Only beside the button that says so: the data may name an address on a posting
            # that was applied to or closed. Two addresses would be two postings.
            named = await page.evaluate(_LINKEDIN_OFFSITE_DATA)
            if len(named) == 1:
                target = off_linkedin(named[0])
                if named[0].startswith("https://www.linkedin.com/"):
                    target = unwrap_linkedin_redirect(named[0])
        if not href and not own and not offsite:
            said = await page.evaluate(_LINKEDIN_CLOSED)
            if said:
                raise PostingClosed(said)
        if not target:
            return  # Easy Apply (or nothing to follow): the harness starts on LinkedIn
        refuse_blocked_site(target)
        logger.info("LinkedIn posting applies offsite; opening %s", urlsplit(target).hostname)
        await page.goto(target, wait_until="domcontentloaded", timeout=20_000)
        refuse_blocked_site(page.url)
        if site_of(page.url) == "linkedin":
            # A short link or a redirect to another posting: its form is for another job.
            raise HarnessBlocked("The employer's link leads back to LinkedIn, to another page")
        if arrived:
            arrived(page.url)
        if public:
            public(target)
    for _ in range(_MAX_POSTING_HOPS):
        if await page.evaluate(_HAS_APPLICATION_FIELDS) or await account_page(page):
            return  # a form is here
        href = await page.evaluate(_POSTING_APPLY_LINK)
        if not href:
            return
        refuse_blocked_site(href)
        if _is_linkedin(href):
            return
        # Click, not goto: ATS apply buttons often open their sign-in/apply dialog by script
        # (live: SuccessFactors "dialogApplyBtn"; a direct GET bounced to the home page).
        # A script behind the link could still send a stored profile, so from the click on
        # nobody may say that nothing was sent unless another page or a form follows.
        logger.info("Posting page; opening its apply link %s", urlsplit(href).path)
        before, text = page.url, await page_text(page)
        link = page.locator("[data-jobpilot-apply]").first
        await link.click(timeout=5_000, trial=True)  # Fails here when it cannot be clicked.
        sent = HarnessResult("ready", None, {}, [], [], [], 0, doubt=Doubt("page"))
        try:
            await link.click(timeout=5_000)
        except Exception as exc:
            raise HarnessBlocked(_MAY_HAVE_SENT, result=sent) from exc
        try:
            await page.wait_for_load_state("domcontentloaded", timeout=10_000)
        except Exception:  # noqa: BLE001 - a dialog opens without any navigation
            pass
        try:
            await page.wait_for_timeout(1500)
            verified = await verify_page(page, before_url=before, before_text=text)
        except Exception as exc:  # The click happened; what it did is not known.
            raise HarnessBlocked(_MAY_HAVE_SENT, result=sent) from exc
        refuse_blocked_site(page.url)
        if verified.outcome == "confirmed":
            raise HarnessBlocked(_MAY_HAVE_SENT, result=sent)
        if arrived:
            arrived(page.url)
        if page.url == before:
            # A dialog that opened in place is the harness's. Nothing new to see proves nothing.
            if await page_text(page) == text and not await page.evaluate(_HAS_APPLICATION_FIELDS):
                raise HarnessBlocked(_MAY_HAVE_SENT, result=sent)
            return


# Launched browsers handed to the owner need their Playwright connection to stay alive.
_OPEN_BROWSERS = []
# Their tabs by target id: the JobPilot Chrome does not know them.
OWN_TABS = {}


async def _job_context(job_id: int | None):
    """job_id is a JobMatch id; CV source follows the batch/tailoring pipeline."""
    from sqlalchemy import select

    from backend.database import AsyncSessionLocal
    from backend.models.job import Job, JobMatch
    from backend.models.user import UserProfile

    async with AsyncSessionLocal() as db:
        job = (
            (
                await db.execute(select(Job).join(JobMatch).where(JobMatch.id == job_id))
            ).scalar_one_or_none()
            if job_id is not None
            else None
        )
        profile = await db.get(UserProfile, 1)
    source = resolve_base_source(
        profile.base_cv_path if profile else None, Path(settings.jobpilot_data_dir), "*.tex"
    )
    try:
        cv_text = source.read_text(encoding="utf-8") if source else ""
    except (OSError, UnicodeError):
        cv_text = ""
    return (job.title if job else "", job.company if job else "", cv_text)


async def _found_by_search(db: AsyncSession, job_id: int | None, url: str) -> bool:
    """Whether a search found this address: everybody gets it. One that the owner gave may be his
    own, as the link of an invitation is."""
    from sqlalchemy import select

    from backend.models.job import Job, JobMatch

    row = (await db.execute(select(Job.apply_url, Job.url).join(JobMatch).where(
        JobMatch.id == job_id))).first()
    return row is not None and url in {sanitize_url(link) for link in row if link}


async def _posting(db: AsyncSession, job_id: int | None) -> tuple[frozenset[str], str, str]:
    """The countries of the job, for a question on "the country of this job", its text, and the
    job site where it was found, by name."""
    from sqlalchemy import select

    from backend.models.job import Job, JobMatch

    row = (await db.execute(select(Job.location, Job.description, Job.url).join(JobMatch).where(
        JobMatch.id == job_id))).first()
    return persona.job_countries(row.location if row else None), (
        f"{row.description or ''}\n\n{row.location or ''}" if row else ""), NAMES.get(site_of(row.url or "") if row else "", "")


class _WritingContext(TypedDict):
    voice: str | None
    below_b2: bool
    triage_reason: str
    triage_missing: list[str]


async def _writing_context(job_id: int | None) -> _WritingContext:
    """What a written text takes from the shortlist and from the owner's writing choices."""
    from sqlalchemy import select

    from backend.models.job import JobMatch
    from backend.models.user import UserProfile

    found = _WritingContext(
        voice=None, below_b2=False, triage_reason="", triage_missing=[])
    try:
        async with AsyncSessionLocal() as db:
            profile = await db.get(UserProfile, 1)
            match = (await db.execute(
                select(JobMatch).where(JobMatch.id == job_id)
            )).scalar_one_or_none() if job_id is not None else None
        if profile is not None:
            found.update(voice=profile.text_voice, below_b2=bool(profile.write_below_b2))
        if match is not None:
            missing = match.triage_missing if isinstance(match.triage_missing, list) else []
            found.update(triage_reason=match.triage_reason or "",
                         triage_missing=[str(item) for item in missing])
    except Exception as exc:  # noqa: BLE001 - a text is written without them
        logger.warning("Could not read the writing choices: %s", type(exc).__name__)
    return found


def attempt_folder(cv_pdf: Path | None) -> Path:
    """The folder of this attempt: the one that holds the attached CV, or a new one."""
    attempts = Path(settings.jobpilot_data_dir) / "attempts"
    if cv_pdf is not None and cv_pdf.parent.parent == attempts:
        return cv_pdf.parent
    folder = attempts / uuid.uuid4().hex[:12]
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _trace_sink(
    folder: Path, request_id: int | None,
) -> Callable[[dict[str, object]], Awaitable[None]]:
    """Write each step to the attempt's steps.jsonl and keep the request's count up to date."""
    path, count = folder / "steps.jsonl", [0]

    async def sink(line: dict[str, Any]) -> None:
        count[0] += 1
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"n": count[0], **line}, ensure_ascii=False) + "\n")
        if request_id is None:
            return
        async with AsyncSessionLocal() as db:
            row = await db.get(PrepareRequest, request_id)
            if row is not None and row.status == "filling":
                row.steps = int(line.get("step") or row.steps or 0)
                row.seconds = float(line.get("work_s") or row.seconds or 0)
                await db.commit()

    return sink


async def _note_attempt(folder: Path, request_id: int | None) -> None:
    if request_id is None:
        return
    try:
        async with AsyncSessionLocal() as db:
            row = await db.get(PrepareRequest, request_id)
            if row is not None:
                row.attempt_id = folder.name
                await db.commit()
    except Exception as exc:  # noqa: BLE001 - the form is filled without it
        logger.warning("Could not save the attempt of a request: %s", type(exc).__name__)


def _plain(exc: BaseException) -> str:
    """The reason without the browser library's own log, which tells the owner nothing."""
    said = str(exc).split("Call log:")[0]
    return "The page did not open" if said.startswith("Page.goto:") else said


def _summary(result: HarnessResult):
    answered = {q["question"] for q in result.open_questions if q.get("settled")}
    accepted = [*result.accepted_terms, *result.accepted_by_sending]
    return " ".join(
        f"{label}: {', '.join(values) or 'none'}."
        for label, values in (
            ("Filled", [item["label"] for item in result.typed.values()]),
            ("Generated answers", result.written),
            ("Chosen", result.chosen),
            ("Left for you", [q for q in result.needs_you if q not in answered]),
            ("Filled by the site", result.site_filled),
            *([("Address of the account on the site, sent with the form", result.account_sent)]
              if result.account_sent else []),
            *([("Accepted for you", accepted)] if accepted else []),
            *([("Left unticked", result.left_unticked)] if result.left_unticked else []),
            *([("Notice of the site, accepted", result.kept_by_site)]
              if result.kept_by_site else []),
            ("New answers to check", [f"{a['question']}: {a['value']}"
                                      for a in result.answers_used if a.get('new')]),
        )
    )


def _key(action: Control):
    return f"{action['frame']}:{action['node']}"


def _origin(url: str):
    parsed = urlsplit(url)
    return parsed.scheme, parsed.hostname, parsed.port


def _read_only(page: Page, frame: Frame):
    while frame.parent_frame is not None and frame.url in {"about:blank", "about:srcdoc"}:
        frame = frame.parent_frame
    return _origin(frame.url) != _origin(page.url)


async def _read_back(bindings: dict[str, Identity]) -> dict[str, str]:
    values: dict[str, str] = {}
    for key, (frame, document, node) in bindings.items():
        try:
            value = await frame.evaluate(
                """([document, node]) => {
                    const c = window.__jobpilotHarness, e = c?.nodes.get(node);
                    if (performance.timeOrigin !== document || !e?.isConnected ||
                        ['password', 'file', 'hidden'].includes(e.type)) return null;
                    return 'value' in e ? String(e.value) : e.innerText;
                }""",
                [document, node],
            )
            if value is not None:
                values[key] = value
        except Exception:
            pass  # Missing/read-failed fields cannot satisfy the approval read-back.
    return values


async def _invalid_fields(snap: Snapshot) -> tuple[bool, list[Frame]]:
    """Whether any frame holds an invalid field, and the frames that could not be read."""
    invalid = False
    unreadable: list[Frame] = []
    for frame in snap["_frame_refs"]:
        try:
            invalid |= await frame.evaluate(
                """() => {
                    const invalid = root => !!root.querySelector('form :invalid') ||
                        [...root.querySelectorAll('*')].some(e =>
                            e.shadowRoot && invalid(e.shadowRoot));
                    return invalid(document);
                }""")
        except Exception as exc:
            logger.warning("Could not read a frame during validation: %s", type(exc).__name__)
            unreadable.append(frame)
    return invalid, unreadable


async def _still_unsent(
    page: Page, snap: Snapshot, action: Control, bindings: dict[str, Identity],
    reviewed: dict[str, str],
) -> bool:
    """Whether the approved form is still there, unchanged, with its submit button ready.

    A blocked click only proves that JobPilot did not send the form. The owner or a page
    script may have sent it since the approval, so anything else counts as possibly sent.
    """
    if page.url != snap["url"] or await _read_back(bindings) != reviewed:
        return False
    frame, document, node = identity_of(snap, action)
    return await frame.evaluate(
        """([document, node, text, value]) => {
            const c = window.__jobpilotHarness, e = c?.nodes.get(node);
            const plain = s => (s || '').replace(/\\s+/g, ' ').trim().toLowerCase();
            return performance.timeOrigin === document && !!e?.isConnected &&
                !e.matches(':disabled') && !c.closest(e, '[aria-disabled="true"],[aria-busy="true"]') &&
                plain(e.innerText) === plain(text) &&
                ('value' in e ? String(e.value) : '') === value;
        }""",
        [document, node, action.get("full_text", ""), action["value"]],
    )


class _Ended(NamedTuple):
    """The review is over: JobPilot presses nothing more."""

    status: ResultStatus
    said: str


class _LookAgain(NamedTuple):
    """Nothing was sent, and the form is not the one that was approved."""

    said: str


async def _submit(
    page: Page, snap: Snapshot, action: Control, *, bindings: dict[str, Identity],
    reviewed: dict[str, str], pressed: Callable[[], Awaitable[None]] | None = None,
) -> _Ended | _LookAgain:
    """Every outcome after dispatch is final, including a click that raises."""
    from playwright.async_api import TimeoutError as PlaywrightTimeoutError

    try:
        before_text = await page_text(page)

        async def look():
            return await verify_page(page, before_url=snap["url"], before_text=before_text)

        try:
            await act(page, snap, action)
        except StalePage:
            check = await look()
            if check.outcome == "confirmed":
                return _Ended(RESULT_CONFIRMED, check.evidence)
            if await _still_unsent(page, snap, action, bindings, reviewed):
                return _LookAgain("The submit button could not be clicked; nothing was sent.")
            return _Ended(
                RESULT_NEEDS_VERIFICATION,
                "JobPilot did not click submit, but the page changed after your approval. "
                "Check the open tab before applying again.")
        if pressed is not None:
            await pressed()
        with suppress(PlaywrightTimeoutError):  # A slow destination still needs verification.
            await page.wait_for_load_state("networkidle", timeout=10_000)
        check = await look()
        # A page that sends in the background shows its answer a moment later (live
        # 2026-12-29: a one-page form went to its "success" address after this first look,
        # and a sent application was recorded as "check the site").
        waited = 0.0
        while check.outcome == "unknown" and waited < CONFIRMATION_WAIT_S:
            await asyncio.sleep(_CONFIRMATION_LOOK_S)
            waited += _CONFIRMATION_LOOK_S
            check = await look()
        # Only what code reads on the page confirms a send; no model's judgement does.
        return _Ended(
            RESULT_CONFIRMED if check.outcome == "confirmed" else RESULT_NEEDS_VERIFICATION,
            check.evidence)
    except Exception as exc:
        return _Ended(RESULT_NEEDS_VERIFICATION, f"Submission interrupted: {exc}"[:300])


def _doubts(result: HarnessResult, state: Autopilot) -> list[str]:
    """The form model's judgement as a reason to hold, beside every check of the code.

    It is that of the whole form: the worst of its steps. Only "none" passes, and a form that
    nobody judged is not one without a concern.
    """
    if not state.verify_forms:
        return []
    if found := _finding(result):
        return [f"{found}: review the open tab"]
    if not result.concern:
        return ["the form model gave no judgement of this form"]
    return ["the last page had not loaded when the form model judged it"] if result.unjudged else []


def _finding(result: HarnessResult | None) -> str:
    """What the form model found wrong with the form, or "". It is asked only with the check on."""
    if result is None or result.concern not in CONCERNS:
        return ""
    return (f"the form may not be a normal application ({result.concern}, seen at step "
            f"{result.concern_step})")


def _warning(result: HarnessResult | None) -> str:
    """The same as a sentence, for a form that goes to the owner because the run stopped."""
    found = _finding(result)
    return f"Careful: {found}. " if found else ""


@dataclass(frozen=True)
class SendCheck:
    """What stands against a send without the owner, and what such a send accepts for him."""

    reasons: list[str] = field(default_factory=list[str])
    signature: str = ""  # the page that was judged
    accepted: list[str] = field(default_factory=list[str])  # sentences that the send itself accepts
    notices: list[str] = field(default_factory=list[str])  # of the job site, on what it keeps
    ticked_again: list[str] = field(default_factory=list[str])
    account: list[str] = field(default_factory=list[str])  # the addresses that the site put in
    #: What holds the form only by its words: each reason of that kind, with what to judge.
    doubts: dict[str, list[Marked]] = field(default_factory=dict[str, list[Marked]])
    words: str = ""  # what the page says

    def note(self, result: HarnessResult) -> None:
        result.page_signature = self.signature
        result.accepted_by_sending, result.kept_by_site = self.accepted, self.notices
        result.account_sent = self.account
        for words in self.ticked_again:
            result.left_unticked.remove(words)


_WHO = [Fact("", meaning, "") for meaning in ("email", "full name", "first name", "last name")]


async def check_send(
    page: Page, result: HarnessResult, facts: list[Fact], state: Autopilot,
    company: str, title: str = "", site: str = "", files: Sequence[str] = (),
    harmless: Collection[Marked] = (),
) -> SendCheck:
    """Why autopilot may not send a form that is ready, and what sending it accepts.

    *site*: the job site whose stored profile goes with the application, if it is one.
    *files*: the names of the documents JobPilot attached.
    *harmless*: what a second look found to bind nobody (`second_look`).
    """
    reasons: list[str] = []
    doubts: dict[str, list[Marked]] = {}
    if result.owner_used:
        reasons.append("you used this form while JobPilot filled it: look whether it was sent")
    whole = Marked("the page as a whole: is it the usual application form of an employer for one job?")
    if not (result.concern == "unsure" and whole in harmless):
        reasons.extend(held := _doubts(result, state))
        if held and result.concern == "unsure":
            doubts[held[0]] = [whole]
    if site and not state.site_profile:
        reasons.append(f"your {NAMES[site]} profile goes with this application")
    if result.account_terms and not (
        state.accept_terms and all(notice_only(term, company) for term in result.account_terms)
    ):
        reasons.append("the new account accepted terms: " + ", ".join(result.account_terms)[:300])
    texts = written(result)
    if texts and not state.send_written:
        reasons.append("read the texts JobPilot wrote: " + ", ".join(texts))
    settled = {q["question"] for q in result.open_questions if q.get("settled")}
    if left := [q for q in result.needs_you if q not in settled]:
        reasons.append("left for you: " + ", ".join(left))
    submit = result.submit_action
    assert submit is not None
    label = f"{submit.get('full_label', '')} {submit.get('full_text', '')}"
    if not CLEAR_SEND.search(label) or not only_sends(label):
        button = Marked(f'the button that sends the form says: "{submit["label"]}"')
        if button not in harmless:
            reasons.append(f'look at the button "{submit["label"]}"')
            doubts[reasons[-1]] = [button]
    try:
        read = await read_page(page, facts)
    except Exception:  # noqa: BLE001 - an unread page may hold any condition
        return SendCheck([*reasons, "a part of the page could not be read"])
    if read.closed:
        reasons.append("a part of the page could not be read")
    # A box that was left or made empty is read once more, in the page: it can tick it again.
    again = ticked_again(result.left_unticked, [*read.ticked, *read.ticked_also])
    if again:
        reasons.append("the page ticked this again: " + ", ".join(again)[:300])
    # The country of a phone widget counts as it was last seen, on this page or an earlier one.
    countries = unproven_countries({**result.countries, **read.countries})
    # JobPilot's own file is a choice of a list of stored files only where such a list was
    # settled: the upload added an entry there, and that entry is the chosen one.
    # Not by its name: only where each choice that showed it so is an entry of such a list.
    # And only on the own page of a job site that was read live: elsewhere a stored file
    # that a page lists holds the form, a count is judged by its words, and a pay range has
    # its period once.
    # And only for a form that is of that site alone: every step and the send stand on its
    # own page, with no frame of another site shown. A form of two sites on which a rule of
    # the job site already had its effect cannot be judged again: it goes to the owner.
    measured = (site_policy.dialog_form(page.url) and not read.mixed
                and not result.other_site and not site_policy.stood_elsewhere(page))
    # The addresses of the signed-in account that the site itself put into its own form. Not
    # where JobPilot answered who the applicant is: then the form holds its own answer.
    account = [Fact("site_account_email", "email", address) for address in dict.fromkeys(
        address for address, over in (read.addresses or result.account_addresses).items()
        if account_address(over, title, company))] if measured and site and not any(
            plain_identity(a["question"], who) for a in result.answers_used for who in _WHO) else []
    # Whose card stands above the first fields: only on the form of a job site read live.
    name = next((f.value for f in facts if f.id == "profile_full_name"), "") if (
        site_policy.dialog_form(page.url) and not result.other_site) else ""
    beside: list[str] = []
    questions = unproven(result, [*facts, *account], f"{title} {company}", name=name, why=beside)
    # Where each answer is proven but for a heading over the field: what does that heading say?
    over = [Marked(f'over the field "{question}" stands: {said}')
            for question in questions for said in beside]
    if over and not unproven(
            _without_headings(result), [*facts, *account], f"{title} {company}", name=name):
        if all(doubt in harmless for doubt in over):
            questions = []
    else:
        over = []
    if questions:
        reasons.append("check these answers: " + ", ".join(questions) + (
            ' (the page says beside them: "' + '", "'.join(beside)[:300] + '")' if beside else ""))
        if over:
            doubts[reasons[-1]] = over
    if result.unread:
        reasons.append("a step of this form could not be read, on " + ", ".join(result.unread))
    if not measured and (result.site_rules or read.narrowed):
        reasons.append(
            "a part of this form stands on a job site and a part elsewhere: JobPilot reads "
            "such a form in full only where the whole form is of one site")
    settled = result.stored_files if measured else []
    mine: set[str] = set(files) if settled else set()
    at_end: dict[str, set[Identity]] = {}
    for frame, document, node, name in read.unlisted_files:
        at_end.setdefault(name, set()).add((frame, document, node))

    def own(name: str, where: set[Identity] | None) -> bool:
        return bool(name in mine and where and where <= result.own_entries)

    def preset(name: str) -> Marked:
        return Marked(f'a value that the page set by itself, out of sight, in: "{name}"')

    if hidden := [name for name in dict.fromkeys([
        *(name for name in result.unlisted if not own(name, result.unlisted_at.get(name))),
        *(name for name in read.unlisted if not own(name, at_end.get(name))), *countries,
    ]) if preset(name) not in harmless]:
        reasons.append("check what the page filled in: " + ", ".join(hidden)[:300])
        # A country or a stored file is a fact to prove. Of any other value the name is judged.
        if not {*countries, *result.unlisted_at, *at_end} & {*hidden}:
            doubts[reasons[-1]] = [preset(name) for name in hidden]
    # Words in a picture are words that nobody read: code cannot say what they ask.
    if pictures := [name for name in dict.fromkeys([*result.pictures, *read.pictures])
                    if Marked(f"a picture: {name}", name) not in harmless]:
        reasons.append(
            "a picture on the page has no text description, read it: " + ", ".join(pictures)[:300])
        doubts[reasons[-1]] = [Marked(f"a picture: {name}", name) for name in pictures]
    # Also what an earlier step said.
    boxes = [*result.accepted_terms, *result.accepted_shown,
             *(a["question"] for a in result.answers_used if withheld(a)
               and a["value"].casefold() in {"non", "no"}),
             *(words for words in result.left_unticked if words not in again)]
    with_profile = bool(site and state.site_profile)
    # Behind a modal dialog, what speaks of applying is judged as the form's own words are.
    beyond = read.beyond
    texts = [*result.step_words, *read.consent_words(), *beyond]
    # Judged by the rule of any page: what a step said on another kind of page than the
    # page of the send, and what a frame of another site says on a page of the job site.
    other = lines_apart(result.strict_words, result.left_words, measured)
    steps = list(dict.fromkeys([*result.step_words, *other]))
    strict = [*other, *(read.apart if measured else [])]
    # A stored file is an entry of a list only where no page showed its name elsewhere.
    outside = {*result.outside_lists, *names_outside_lists(read.words, read.listed)}
    kept = [
        *kept_by_the_site(steps, files, profile=with_profile,
                          listed=settled, outside=outside),
        # A form of one page has the list beside the button that sends.
        *kept_by_the_site([*read.words, *beyond], files, profile=with_profile,
                          listed=settled, outside=outside, stored=settled),
    ]
    # The job site's own notice of what it keeps, word for word: under both permissions of
    # the owner it is accepted, and shown to him as such.
    # Only on a page of that site itself, not on an employer's form that is reached from it.
    # And only on a form that is of that site alone: a frame or a step of another site may
    # say the same words about what it keeps itself.
    noticed = bool(site and own_page(page.url) == site and state.site_profile
                   and state.accept_terms
                   and (measured or not site_policy.dialog_form(page.url)))
    notice = list(dict.fromkeys(line for line in kept if noticed and site_notice(line, site)))
    # It is accepted as the last thing that the form says, on this step and on each one
    # before it: what follows it or is drawn beside it continues it.
    shown = read.beside_notice
    more = list(dict.fromkeys([*result.beside_notice, *(
        shown if shown is not None else ["the notice of the site, which is not shown as a text"]
    )])) if notice else []
    notice = [] if more else notice
    if kept := [line for line in kept if line not in notice and Marked(line) not in harmless]:
        # Of a line that is partly the notice first what is not of it: that is why it holds.
        said = [beside_the_notice(line, site) if noticed else [] for line in kept]
        reasons.append("the site sends a document or profile it holds: " + "; ".join(
            f'"{". ".join(other)}" in: {line}' if other and other != beside_the_notice(line, "")
            else line
            for other, line in zip(said, kept, strict=True))[:300])
        doubts[reasons[-1]] = [Marked(line) for line in kept]
    if more:
        reasons.append("after the notice of the site stands: " + "; ".join(more)[:300])
    # Where the site put the address of the account in, the page may show that one.
    if other := contradicts(
        read.words, [(a["question"], a["value"]) for a in result.answers_used],
        [*facts, *account], read.rows, measured=measured
    ):
        reasons.append("the page shows another answer: " + "; ".join(other)[:300])
    accepted = list(dict.fromkeys([
        *accepted_by_sending(texts, boxes, measured=measured),
        *accepted_by_sending(strict, boxes)]))
    accepted = [said for said in accepted if Marked(said) not in harmless]
    if accepted and not (
        state.accept_terms and all(notice_only(sentence, company) for sentence in accepted)
    ):
        # Only the words beside a permitted notice: the owner looks for these.
        held = [s for s in accepted if not (state.accept_terms and notice_only(s, company))]
        reasons.append("read this on the page: " + "; ".join(held)[:500])
        doubts[reasons[-1]] = [Marked(said) for said in held]
    return SendCheck(reasons, read.signature, [] if reasons else accepted, notice, again,
                     [] if reasons else [fact.value for fact in account], doubts,
                     "\n".join(read.words) if doubts else "")


def _without_headings(result: HarnessResult) -> HarnessResult:
    """The same form as if no title stood over its fields."""
    bare = replace(result, answers_used=[
        {**entry, "above": {}} for entry in result.answers_used])
    return bare


async def _sent_meanwhile(result: HarnessResult) -> bool:
    """Whether the form may be sent already, since JobPilot tried its CAPTCHA."""
    return result.send_watch is not None and await result.send_watch.sent()


#: Takes the secrets of an account out of a text, or out of each text of a mapping.
type Clean = Callable[[Any], Any]


async def _review(
    page: Page, result: HarnessResult, *, attempt: Attempt, documents: Collection[Path],
    clean: Clean = lambda value: value, gate: Callable[[], Awaitable[str]] | None = None,
    pressed: Callable[[], Awaitable[None]] | None = None,
) -> _Ended:
    """Check the filled form again and press the button that sends it, once.

    The owner's approval starts the checks. Without him, *gate* is asked last, just before the
    click, and says why not. Whatever changed since the ready check then goes to him: only he can
    look at a page a second time.
    """
    review = _Review(page, result, attempt, clean, gate, pressed,
                     {path: sha256_file(path) for path in documents})
    if stopped := await review.start():
        return stopped
    return await (review.with_owner() if gate is None else review.alone())


@dataclass
class _Review:
    """The filled form as it was last read, and the button that sends it."""

    page: Page
    result: HarnessResult
    attempt: Attempt
    clean: Clean
    gate: Callable[[], Awaitable[str]] | None
    pressed: Callable[[], Awaitable[None]] | None
    hashes: dict[Path, str]
    submit: Identity | None = None  # the exact control, not an index that navigation can reuse
    bindings: dict[str, Identity] = field(default_factory=dict[str, Identity])
    labels: dict[str, str] = field(default_factory=dict[str, str])
    fields: dict[str, str] = field(default_factory=dict[str, str])
    read_only: set[str] = field(default_factory=set[str])

    async def start(self) -> _Ended | None:
        """Bind every field that was filled, and the empty ones: the owner may fill them."""
        result, snap = self.result, await observe(self.page)
        if result.submit_action is None or result.submit_action not in snap["actions"]:
            return _Ended(RESULT_AWAITING_USER,
                          "The submit control changed; review and submit in the open tab.")
        self.submit = identity_of(snap, result.submit_action)
        typed: dict[str, str] = {}
        for key, item in result.typed.items():
            index, node = map(int, key.split(":"))
            state = snap["frames"][index] if index < len(snap["frames"]) else None
            if state is not None and item.get("document") in (None, state["page_key"][0]):
                self.bindings[key] = identity_of(snap, {"frame": index, "node": node})
                self.labels[key], typed[key] = item["label"], item["value"]
        for action in controls(snap):
            if action["kind"] == "fill":
                self.bindings[_key(action)] = identity_of(snap, action)
                self.labels[_key(action)] = action["label"]
        self.fields = await _read_back(self.bindings)
        # A field of an earlier step may be gone from the page; it was read when it was filled.
        for key in set(result.passed) - set(self.fields):
            self.bindings.pop(key, None)
            self.labels.pop(key, None)
        if wrong := await self.wrong_number(typed):
            return wrong
        if self.gate is not None and (markers(snap) != result.ready_markers or any(
                key in self.fields and not same_value(value, self.fields[key])
                for key, value in typed.items())):
            return _Ended(RESULT_AWAITING_USER, PAGE_CHANGED)
        self.read_only = {
            key for key, (frame, _, _) in self.bindings.items() if _read_only(self.page, frame)}
        return None

    async def wrong_number(self, values: Mapping[str, str]) -> _Ended | None:
        """A phone number beside another country's code would be sent as another number."""
        for key, value in values.items():
            if key in self.fields and key in self.bindings:
                frame, _, node = self.bindings[key]
                if wrong := await wrong_under(frame, node, value, self.fields[key]):
                    return _Ended(
                        RESULT_AWAITING_USER, f'Check the field "{self.labels[key]}": {wrong}.')
        return None

    async def show(self, fields: Mapping[str, str], note: str = "") -> None:
        inventory = "; ".join(
            f"{key}: {label}{' (read-only)' if key in self.read_only else ''}"
            for key, label in self.labels.items())
        await self.attempt.publish(self.page, self.clean(fields), self.clean(
            f"{_summary(self.result)} Fields: {inventory}. {note}".strip()))

    async def alone(self) -> _Ended:
        reviewed = await observe(self.page)
        if await dialog_left_open(self.page):
            return _Ended(RESULT_AWAITING_USER, DIALOG_OPEN)
        end = await self.press(reviewed)
        return end if isinstance(end, _Ended) else _Ended(RESULT_AWAITING_USER, end.said)

    async def with_owner(self) -> _Ended:
        note = ""
        assert self.submit is not None and self.result.submit_action is not None
        await watch_press(self.page, self.result.submit_action)
        for _ in range(MAX_REVIEW_ROUNDS):
            reviewed = await observe(self.page)
            await self.show(self.fields, note)
            try:
                with owner_answers(self.page):
                    approved, why = await self.attempt.approved(), "Cancelled by user."
            except ReviewTimedOut as exc:
                approved, why = False, str(exc)
            if not approved:
                # He may have pressed the button in the tab himself.
                if await was_pressed(self.page, self.submit[0]):
                    return _Ended(RESULT_NEEDS_VERIFICATION, MAYBE_BY_OWNER)
                return _Ended(RESULT_CANCELLED, why)
            if await dialog_left_open(self.page):
                return _Ended(RESULT_AWAITING_USER, DIALOG_OPEN)
            if patches := self.attempt.corrections:
                end = await self.correct(patches)
            else:
                end = await self.press(reviewed)
            if isinstance(end, _Ended):
                return end
            note = end.said
            self.fields = await _read_back(self.bindings)
        return _Ended(RESULT_AWAITING_USER, f"{note} Review and submit in the open tab.")

    async def correct(self, patches: Mapping[str, str]) -> _Ended | _LookAgain:
        """Type the owner's corrections; he approves the form with them once more."""
        failed: list[str] = []
        for key, value in patches.items():
            current = await observe(self.page)
            action = next((a for a in controls(current)
                           if a["kind"] == "fill" and _key(a) == key), None)
            if (key in self.read_only or action is None
                    or self.bindings.get(key) != identity_of(current, action)):
                failed.append(key)
                continue
            try:
                await act(self.page, current, action, value)
            except Exception:
                failed.append(key)
        self.fields = await _read_back(self.bindings)
        if wrong := await self.wrong_number(patches):
            return wrong
        failed += [k for k, v in patches.items() if self.fields.get(k) != v and k not in failed]
        return _LookAgain(f"Corrections could not be applied: {', '.join(failed)}." if failed
                          else "Corrections applied — review the result.")

    async def unreadable(self, fields: Mapping[str, str]) -> _Ended:
        note = "Some reviewed fields are no longer readable; check the open tab."
        if self.gate is None:
            await self.show(fields, note)
        return _Ended(RESULT_AWAITING_USER, note)

    async def press(self, reviewed: Snapshot) -> _Ended | _LookAgain:
        """Send the form when it is, to the last field, the one that was approved."""
        page = self.page
        current = await _read_back(self.bindings)
        if set(current) != set(self.bindings):
            return await self.unreadable(current)
        if current != self.fields or not await fresh(page, reviewed):
            return _LookAgain("The page changed after your review — check it again.")
        snap = await observe(page)
        action = next((a for a in controls(snap) if a["kind"] == "click"
                       and identity_of(snap, a) == self.submit), None)
        if action is None:
            submit, unsent = self.result.submit_action, False
            with suppress(Exception):
                unsent = submit is not None and self.submit == identity_of(snap, submit) and await _still_unsent(
                    page, snap, submit, self.bindings, current)
            return _Ended(RESULT_AWAITING_USER, (
                # Still there, so something covers it: a covered control is not listed.
                "The submit button is covered and could not be clicked; nothing was sent. "
                "Review and submit in the open tab."
                if unsent else "The submit control changed; review and submit in the open tab."))
        invalid, unreadable = await _invalid_fields(snap)
        if unreadable:
            return await self.unreadable({
                key: value for key, value in current.items()
                if self.bindings[key][0] not in unreadable})
        if invalid:
            return _LookAgain("Required or invalid fields remain — fix them before approving.")
        if changed := [path.name for path, digest in self.hashes.items()
                       if not path.exists() or sha256_file(path) != digest]:
            return _Ended(RESULT_FAILED,
                          f"Attached document(s) changed after review: {', '.join(changed)}.")
        if self.attempt.cancel.is_set():
            return _Ended(RESULT_CANCELLED, "Cancelled by user.")
        if self.gate is not None and (stopped := await self.last_look(snap, action, current)):
            return stopped
        return await _submit(page, snap, action, bindings=self.bindings, reviewed=current,
                             pressed=self.pressed)

    async def last_look(self, snap: Snapshot, action: Control,
                        current: dict[str, str]) -> _Ended | None:
        """Without the owner: a person's pace, his permission, and the page once more."""
        # Whatever takes time comes first, so that the click follows the last look at once.
        await pace.read(self.page, snap.get("text", ""))
        if box := action.get("box"):
            await pace.move_mouse(self.page, box[0] + box[2] / 2, box[1] + box[3] / 2)
        assert self.gate is not None
        if stopped := await self.gate():
            return _Ended(RESULT_AWAITING_USER, f"JobPilot did not send this form: {stopped}.")
        if self.attempt.cancel.is_set():  # He closed the request during the lines above.
            return _Ended(RESULT_CANCELLED, "Cancelled by user.")
        last = await read_page(self.page)
        if (last.closed or last.signature != self.result.page_signature
                or not await fresh(self.page, snap, action)
                or await _read_back(self.bindings) != current):
            return _Ended(RESULT_AWAITING_USER, PAGE_CHANGED)
        # A widget can change the dial code without changing the input text.
        if wrong := await self.wrong_number({key: item["value"] for key, item in self.result.typed.items()
                                            if key not in self.result.passed}):
            return wrong
        if await _sent_meanwhile(self.result):
            return _Ended(RESULT_NEEDS_VERIFICATION, MAY_BE_SENT)
        return None


def _owner_message(result: HarnessResult) -> str:
    if result.no_progress == MAX_IDLE_STEPS:
        return (f'JobPilot stopped: {NO_PROGRESS} ({MAX_IDLE_STEPS} steps in a row changed '
                'neither the page nor the form). '
                + _owner_message(replace(result, no_progress=0)))
    if result.waiting_for == 'captcha':
        return 'Complete the CAPTCHA in the open tab. ' + _summary(result)
    if result.waiting_for == 'permission':
        return (
            'JobPilot did not enter your data there. Fill this form yourself in the open tab, or, '
            'if you trust the site, save its address as the application link and start again. '
            + _summary(result))
    report = result.report
    empty = ('Left empty (optional): ' + ', '.join(report.left_empty) + '. '
             if report is not None and report.left_empty else '')
    if report is not None and report.ready and not result.maybe_sent:
        return 'Review the open tab and submit manually when ready. ' + empty + _summary(result)
    reasons: list[str] = []
    uncertain = result.maybe_sent and (report is not None or bool(result.doubt.reason))
    if uncertain:
        reasons.append(('a button pressed earlier' if result.doubt.by == 'press' else 'the page')
                       + f' {SENT_PERHAPS}')
        if result.doubt.reason:
            reasons.append(result.doubt.reason)
    questions = [q['question'] for q in result.open_questions if not q.get('settled')]
    # Named here, not only by the report: it may be older than the field the page changed.
    checks = [check_this_field(name, result.field_issues.get(name)) for name in result.interrupted]
    if report is not None:
        if not report.filled:
            reasons.append(result.no_form or 'nothing was filled')
        missing = [name for name in report.missing if name not in questions + checks]
        for label, values in [('still open', missing), ('not valid', report.invalid),
                              ('changed after filling', report.not_read_back)]:
            if values:
                reasons.append(label + ': ' + ', '.join(values))
        if report.cv is False:
            reasons.append('CV not attached')
        if report.next_step:
            reasons.append(f'more steps follow: "{report.next_step}"')
    elif not (result.typed or result.answers_used or result.uploads or result.site_filled):
        reasons.append(result.no_form or 'nothing was filled')
    reasons.extend(checks)
    if questions:
        reasons.append('questions for you: ' + ', '.join(questions))
    if result.submit_action and not uncertain and (report is None or result.form_gone):
        reasons.append(f'press "{result.submit_action["label"]}"' + (
            f" ({result.press_why})"
            if result.press_why and result.stop == "submit_point" else ""))
    detail = '; '.join(reasons or ['check the remaining fields'])
    if uncertain:
        return 'Check the open tab and your e-mail before doing anything else. ' + detail + '. ' + _summary(result)
    return 'Finish the form in the open tab: ' + detail + '. ' + empty + _summary(result)


# The send check speaks to an owner who looks at the tab. Of a closed form it only tells why.
_TOLD = (
    ("check these answers: ", "no stored answer proves the answer to: "),
    ("left for you: ", "no answer for: "),
    ("read this on the page first: ", "the page says: "),
    ("read this on the page: ", "the page says: "),
    ("read the texts JobPilot wrote: ", "JobPilot may not send texts that it wrote: "),
    ("look at the button ", "it is not clear what this button sends: "),
    ("check what the page filled in: ", "the page filled in what no stored answer proves: "),
    (", read it: ", ": "), (": review the open tab", ""),
    ("; review and submit in the open tab", ""), ("Review and submit in the open tab.", ""),
    ("; check the open tab", ""), ("JobPilot did not send this form: ", ""),
    ("The page changed after your review — check it again.", "The page changed."),
    (" — fix them before approving", ""),
    (": check this field", ""),
    (": choose the country of the number and check the field", ""),
    (": fill this field, and store the number with its country code", ""),
    (", check the field and its country", ""),
    (" Check the open tab before applying again.", ""),
    (" Look on the job site before applying again.", ""),
)


# The sentence or the end of one that asks somebody to go on by hand.
_FOR_OWNER = re.compile(
    r"(?:^|(?<=[.:])|(?<=, )|;)[^.:;]*\b(?:open tab|your mailbox|Settings|your existing browser)\b[^.]*\.?", re.I)


def _told(said: str) -> str:
    for asks, told in _TOLD:
        said = said.replace(asks, told)
    return said.strip()


async def forget_refuted(inferred: dict[int, str], why: str) -> None:
    """An answer of JobPilot that the send check did not let through is kept for no form."""
    said = _normal(why)
    async with AsyncSessionLocal() as db:
        for number, question in inferred.items():
            if _normal(question) in said and (row := await db.get(StoredAnswer, number)) and (
                    row.source in answers.GIVEN_BY_JOBPILOT):
                await db.delete(row)
        await db.commit()


def why_unsent(result: HarnessResult | None, held: Sequence[str]) -> str:
    """Why a form that nobody will finish was not sent, in words that ask for nothing."""
    if result is None:
        return ""
    if result.login_host:
        return f"{result.login_host} asks for a sign-in" + (
            f" ({note})" if (note := _told(_FOR_OWNER.sub("", result.login_note))) else "")
    if result.waiting_for == "captcha":
        return "the site asks for a CAPTCHA that JobPilot does not solve"
    if result.waiting_for == "permission":
        return "the form stands on a site that JobPilot does not know, so no data was entered"
    if result.no_form and not held and not _finding(result):
        button = result.submit_action and f'"{result.submit_action["label"]}"'
        return result.no_form + (
            f"; {button}: {result.press_why}" if button and result.press_why else "")
    reasons: list[str] = []
    if result.maybe_sent and result.doubt.reason:
        reasons.append(result.doubt.reason)
    reasons += map(_told, held)
    if found := _finding(result):
        reasons.append(found)
    report = result.report
    asked = [q["question"] for q in result.open_questions if not q.get("settled")]
    if left := [name for name in asked if not any(name in reason for reason in reasons)]:
        reasons.append("no answer for: " + ", ".join(left))
        if beside := [words for q in result.open_questions if not q.get("settled")
                      and q["question"] in left and (words := q.get("beside"))]:
            reasons.append('beside the box the page says: "' + '", "'.join(beside)[:400] + '"')
    reasons += [check_this_field(name, result.field_issues.get(name)) for name in result.interrupted]
    if report is not None:
        for said, names in (("empty", report.missing), ("not valid", report.invalid),
                            ("the page changed", report.not_read_back)):
            if names := [name for name in names if name not in asked and not any(
                    name in reason for reason in reasons)]:
                reasons.append(f"{said}: " + ", ".join(names))
        if report.cv is False:
            reasons.append("the CV could not be attached")
    if not reasons and result.press_why and result.submit_action:
        reasons.append(f'"{result.submit_action["label"]}": {result.press_why}')
    if result.no_progress and not reasons:
        reasons.append(f"{NO_PROGRESS}: {MAX_IDLE_STEPS} steps in a row changed nothing")
    return _told("; ".join(dict.fromkeys(reasons)))


def _put_in(result: HarnessResult) -> bool:
    """Whether the tab holds work of this run that the owner should finish, not start again."""
    return bool(result.typed or result.chosen or result.uploads or result.open_questions
                or result.interrupted)


async def _untouched(page: Page, chain: ModelChain, result: HarnessResult | None) -> bool:
    """Whether nobody has used this form since the first question about it.

    The owner can fill and send it in the tab while a model is being asked, and a page can look
    the same afterwards. JobPilot has pressed nothing here, so any press or submit is his.
    """
    if (chain.seen is None or result is None or _put_in(result)
            or result.clicked or result.site_filled or not await fresh(page, chain.seen)):
        return False
    try:
        now = [await frame.evaluate("""() => {
            const c = window.__jobpilotHarness;
            return [performance.timeOrigin, c ? c.presses + c.submitted : 0];
        }""") for frame in page.frames]
    except PlaywrightError:
        return False
    return (not page.is_closed() and [origin for origin, _ in now] == chain.documents
            and not any(used for _, used in now))


#: The evidence of a result that ended because the employer's page says the job is gone.
POSTING_CLOSED = "posting_closed"


async def _mark_closed(match_id: int | None) -> None:
    """The job leaves "Apply first" and "Maybe", as when the monitor finds its posting closed."""
    from sqlalchemy import select, update

    from backend.models.job import JobMatch
    from backend.monitor.poller import CLOSED_REASON

    if match_id is None:
        return
    try:
        async with AsyncSessionLocal() as db:
            job = select(JobMatch.job_id).where(JobMatch.id == match_id).scalar_subquery()
            await db.execute(
                update(JobMatch)
                .where(JobMatch.job_id == job, JobMatch.status == "new")
                .values(triage="closed", triage_reason=CLOSED_REASON))
            await db.commit()
    except Exception as exc:  # noqa: BLE001 — the run's own result does not depend on it
        logger.warning("Could not mark the job as closed: %s", type(exc).__name__)


@dataclass
class RequestState:
    """What the saved request learns of its form, also when the run is cut short."""

    wanted: int | None = None
    reached: set[str] = field(default_factory=set[str])  # the hosts: mail of these is its mail
    target_id: str | None = None
    closed: bool = False  # JobPilot closed the tab itself
    result: HarnessResult | None = None
    alone: bool = False  # nothing of it waits for the owner


async def _keep_receipt(state: RequestState, evidence: str) -> None:
    """The tab closes before the engine records the result. Bridge that crash window."""
    if state.wanted is None or not evidence:
        return
    try:
        async with AsyncSessionLocal() as db:
            row = await db.get(PrepareRequest, state.wanted)
            if row and row.status == "filling" and row.application_id:
                row.receipt_baseline = {**(row.receipt_baseline or {}),
                                        "application": row.application_id, "observed": evidence[:300]}
                await db.commit()
    except Exception as exc:
        # The ordinary recorder still has the result.
        logger.warning("Could not checkpoint the receipt: %s", type(exc).__name__)


async def _save_request(outcome: ApplicationResult, state: RequestState) -> None:
    if state.wanted is None:
        return
    result = state.result
    match outcome.status:
        case 'awaiting_user_submission':
            ready = result is not None and result.report is not None and result.report.ready
            status = 'ready' if ready else 'needs_owner'
        case 'needs_verification':
            status = 'failed' if state.alone else 'needs_owner'
        case 'confirmed' | 'cancelled':
            status = 'closed'
        case 'failed':
            status = 'failed'
        case _:
            assert_never(outcome.status)
    try:
        async with AsyncSessionLocal() as db:
            row = await db.get(PrepareRequest, state.wanted)
            if row is not None:
                row.status, row.reason = status, outcome.message
                row.form_complete = bool(result and result.report and result.report.ready)
                row.model = result.model if result else None
                row.steps = result.steps if result else 0
                row.seconds = result.work_seconds if result else 0
                # All of them, each with its own "new": the screen folds the known ones.
                row.new_answers = [
                    {key: value for key, value in answer.items() if key != 'above'}
                    for answer in result.answers_used] if result else []
                row.target_id = (
                    None if status == 'failed' and state.closed else state.target_id)
                row.reached_hosts = sorted(state.reached) or None
                row.finished_at = naive_utc_now()
                await db.commit()
        if result:
            # What sending accepts counts only when JobPilot may have sent the form.
            await autopilot.note_accepted(state.wanted, [
                *result.account_terms, *result.accepted_terms,
                *([*result.accepted_by_sending, *result.kept_by_site]
                  if outcome.status in {RESULT_CONFIRMED, RESULT_NEEDS_VERIFICATION} else [])])
    except Exception as exc:
        logger.warning('Could not save preparation: %s', type(exc).__name__)


async def _note_tab(page: Page, state: RequestState) -> None:
    """Keep the tab's identity from the start: after a crash it is the only way to find it."""
    if state.wanted is None:
        return
    try:
        session = await page.context.new_cdp_session(page)
        try:
            info = await session.send('Target.getTargetInfo')
        finally:
            await session.detach()
        state.target_id = info['targetInfo']['targetId']
        async with AsyncSessionLocal() as db:
            row = await db.get(PrepareRequest, state.wanted)
            if row is not None:
                row.target_id = state.target_id
                await db.commit()
    except Exception as exc:
        logger.warning('Could not save the tab: %s', type(exc).__name__)


async def _note_blocked(state: RequestState, url: str) -> None:
    from backend.applier.prepare import note_blocked

    if state.wanted is not None:
        try:
            await note_blocked(state.wanted, url)
        except Exception as exc:
            logger.warning('Could not save the refusal of the site: %s', type(exc).__name__)


async def _saved(write: Callable[[], Awaitable[None]], what: str) -> None:
    """A note for the next forms and reads. A database that is busy does not end this form."""
    for left in (2, 1, 0):
        try:
            return await write()
        except Exception as exc:
            logger.warning('Could not save %s: %s', what, type(exc).__name__)
        if left:
            await asyncio.sleep(1)


# Anyone who knows the topic can read a phone alert: it names no site, employer or button.
_ALERTS = {
    'login': ('Login needed', 'A form needs you to sign in. Open the JobPilot Chrome.'),
    'captcha': ('Captcha', 'A form asks for a CAPTCHA. Open the JobPilot Chrome.'),
    'advance': ('Your click is needed',
                'A form waits for you. Look at its tab in the JobPilot Chrome.'),
}


async def _ready_models(config: FormModelConfig) -> tuple[list[object], str]:
    """The models to ask, and why the local one is not among them. ValueError: none may be."""
    models, refused = usable_models(config)
    if config.mode in {'local', 'auto'} and not refused:
        try:
            if config.model not in await models[0].served_models():
                refused = 'The configured model is not offered by the server'
        except Exception as exc:
            refused = re.sub(r'\b\w+://\S+|\b(?:\d{1,3}\.){3}\d{1,3}\S*',
                             '[address]', str(exc)) or type(exc).__name__
        if refused:
            await _close_model(models.pop(0))
        if refused and config.mode == 'local':
            raise ValueError(f"{refused.rstrip('.')}. {LOCAL_ONLY_HINT}")
    return models, f'The local model was not used: {refused}. ' if refused else ''


async def _close_model(model: object) -> None:
    if (client := getattr(model, '_client', None)) is not None:  # Claude has none.
        try:
            await client.close()
        except Exception as exc:
            logger.warning('Could not close form client: %s', type(exc).__name__)


async def harness_apply(
    *, request_id: int | None = None, mode: ResultMethod, apply_url: str, job_id: int | None,
    applicant: ApplicantInfo, cv_pdf: Path | None, letter_pdf: Path | None, attempt: Attempt,
    unattended: bool = False,
) -> ApplicationResult | None:
    """Fill one form and say what became of it; None when no form model is chosen."""
    state, models = RequestState(request_id), []
    async with stay_awake('JobPilot is filling a form'):
        try:
            try:
                config = await load_form_config()
                if config.mode == 'off':
                    return None
                models, note = await _ready_models(config)
            except Exception as exc:  # Nothing is open yet.
                return ApplicationResult(status=RESULT_FAILED, method=mode, message=(
                    str(exc) if isinstance(exc, ValueError) else
                    f"JobPilot could not start: {type(exc).__name__}. Nothing was opened."))
            outcome = await Filling(
                mode=mode, apply_url=apply_url, match_id=job_id, applicant=applicant,
                cv_pdf=cv_pdf, letter_pdf=letter_pdf, attempt=attempt, models=models,
                state=state, unattended=unattended).run()
            # The start of the reason says whether the job may be tried again.
            outcome.message = (f"{outcome.message} {note}".strip() if outcome.message.startswith(
                (NOT_SENT, MAYBE_SENT)) else note + outcome.message)
            await _save_request(outcome, state)
            return outcome
        except asyncio.CancelledError:
            # JobPilot is closing: the row must not say "filling" for ever.
            await asyncio.shield(_save_request(ApplicationResult(
                status=RESULT_FAILED, method=mode, message='interrupted'), state))
            raise
        finally:
            for model in models:
                await _close_model(model)


@dataclass
class Filling:
    """One form, from its address to the outcome that the owner reads.

    It always gives an outcome: nothing else tries this form after it.
    """

    mode: ResultMethod
    apply_url: str
    match_id: int | None
    applicant: ApplicantInfo
    cv_pdf: Path | None
    letter_pdf: Path | None
    attempt: Attempt
    models: list[Any]
    state: RequestState
    unattended: bool = False

    page: Page | None = None
    context: BrowserContext | None = None
    playwright: Playwright | None = None
    attached: bool = False  # the browser is the owner's Chrome, not one that was started here
    started: bool = False  # the form driver had the page
    keep_open: bool = False
    picked: bool = False  # the night queue chose this job
    held: list[str] = field(default_factory=list[str])  # what the send check found
    stop_reason: str = ""  # what ended the form driver early
    inferred: dict[int, str] = field(default_factory=dict[int, str])  # stored answers of JobPilot, with their question
    public: str = ""  # the job page as the search or its posting named it, "" for the owner's own link
    chain: ModelChain = field(init=False)
    result: HarnessResult | None = None

    def __post_init__(self) -> None:
        self.flow = AccountFlow(password=None, email=self.applicant.email, company="")

    # ── The one way from the address to the outcome ──────────────────────────

    async def run(self) -> ApplicationResult:
        from backend.browser.chrome import AttachBlocked

        try:
            refuse_blocked_site(self.apply_url)
            await self.load()
            page = await self.open()
            self.started = True
            self.result = await run_harness(page, self.setup())
            return await self.without_owner(await self.finished(page, self.result))
        except AttachBlocked as exc:  # Only the owner can close the dialog.
            return self.outcome(RESULT_FAILED, str(exc), keep=False)
        except Exception as exc:
            self.result = getattr(exc, "result", None) or self.result
            return await self.without_owner(await self.stopped(exc, self.result))
        finally:
            await self.close()

    @property
    def alone(self) -> bool:
        """Every queued Send run finishes here, whoever selected the job."""
        return self.unattended

    async def without_owner(self, ended: ApplicationResult) -> ApplicationResult:
        """A form that nobody will finish ends here, sent or not sent, and its tab is closed.

        Only where nothing can have been sent is the job free again. Whoever used the tab, and
        a page that shows a confirmation, leave a doubt, and then it is never tried again.
        """
        if not self.alone or not (self.keep_open or ended.status in {
                RESULT_AWAITING_USER, RESULT_NEEDS_VERIFICATION}):
            return ended
        self.keep_open, page, result = False, self.page, self.result
        doubt = ended.maybe_sent or result is not None and bool(
            result.maybe_sent or result.owner_used or result.owner_pressed
            or result.last_look is not None and await used_since(result.last_look))
        if not doubt and page is not None:
            try:
                text = await page_text(page)
                doubt = text is None or classify_page(
                    text=text, invalid_count=0, url=page.url).outcome == "confirmed"
            except Exception:  # noqa: BLE001 - a page that cannot be read proves nothing
                doubt = True
        # A ready report describes the form before the final gate. If that
        # gate subsequently refused the click, its evidence is the actual cause.
        refused = _told(ended.evidence) if result and result.report and result.report.ready else ""
        why = self.flow.clean(refused or why_unsent(result, self.held) or self.stop_reason
                              or _told(ended.evidence) or "the form could not be finished")
        if NO_ANSWER in (self.stop_reason or "") and NO_ANSWER not in why:
            # No fault of the form: the queue waits for the model, and the job keeps its try.
            why = f"{NO_ANSWER} {why}"
        await forget_refuted(self.inferred, why)
        if doubt:
            return ApplicationResult(
                status=RESULT_NEEDS_VERIFICATION, method=self.mode, next_action_url=self.apply_url,
                message=f"{MAYBE_SENT} {_told(ended.evidence) or why}".strip()[:600],
                evidence=ended.evidence or "a step of this form may have sent it")
        return ApplicationResult(
            status=RESULT_FAILED, method=self.mode, next_action_url=self.apply_url,
            message=f"{NOT_SENT}{why.rstrip(' .')}."[:2400])

    def outcome(
        self, status: ResultStatus, message: str, *, evidence: str = "", keep: bool, url: str = "",
    ) -> ApplicationResult:
        """*keep*: the tab stays open, for the owner. *url*: where he goes on without it."""
        maybe_sent = self.result is not None and self.result.maybe_sent
        if maybe_sent and status in {RESULT_CANCELLED, RESULT_FAILED}:
            # Both say that nothing was sent, and let the job be tried again.
            status, keep = RESULT_NEEDS_VERIFICATION, True
        tab = self.page if self.page is not None and not self.page.is_closed() else None
        self.keep_open = keep and tab is not None
        return ApplicationResult(
            status=status, method=self.mode, message=self.flow.clean(message).strip(),
            evidence=self.flow.clean(evidence),
            # The address of a tab that the owner closed is still known.
            next_action_url=self.flow.clean(
                self.page.url if self.page is not None else self.apply_url) if keep else url,
            maybe_sent=maybe_sent,
        )

    # ── What the form driver is given ────────────────────────────────────────

    async def load(self) -> None:
        """The job, the owner's facts and his permissions, from the database."""
        self.title, self.company, source = await _job_context(self.match_id)
        self.cv_text = readable(source)
        self.auto, cv_note = autopilot.Autopilot(), ""
        if self.state.wanted is not None:
            async with AsyncSessionLocal() as db:
                self.auto = await autopilot.load(db)
                row = await db.get(PrepareRequest, self.state.wanted)
                if row is not None:
                    self.picked, cv_note = bool(row.auto_picked), row.cv_note or ""
        if self.unattended and not self.auto.on:
            raise HarnessBlocked("Autopilot was paused or switched off before the form opened.")
        self.state.alone = self.alone
        if host := urlsplit(self.apply_url).hostname:
            self.state.reached.add(host)
        self.flow = AccountFlow(
            # Signing in to an account on record accepts nothing: the password is always there.
            password=await accounts.job_site_password(),
            email=self.applicant.email, company=self.company, registry=accounts, mailbox=mailbox,
            # A new account accepts the terms of its site. That permission belongs to the Send
            # level: at Prepare the owner signs in.
            new_accounts=not (self.picked or self.unattended) or self.auto.on and self.auto.accept_terms,
            hosts=self.state.reached,
        )
        #: What the last check found by its words, and what of it a second look let pass.
        self.looked: set[Marked] = set()
        self.harmless: set[Marked] = set()
        self.chain = ModelChain(
            self.models, max_calls=settings.FORM_MODEL_CALLS, clean=self.flow.clean)
        # The same models as the form, in the same order: the local one first, then Claude.
        self.writing = WritingChain(
            self.models, clean=self.flow.clean, first=lambda: self.chain.position,
            allow=self.chain.count_call)
        async with AsyncSessionLocal() as db:
            self.facts = await answers.load_facts(db, company=self.company)
            self.countries, self.posting, self.board = await _posting(db, self.match_id)
            self.public = self.apply_url if await _found_by_search(
                db, self.match_id, self.apply_url) else ""
            prefs = await load_prefs(db)
            self.looks_for = json.dumps(
                {"places": prefs.filters.locations, "remote only": prefs.filters.remote_only,
                 **given(prefs.criteria)}, ensure_ascii=False)
        self.text_context = await _writing_context(self.match_id)
        self.folder = attempt_folder(self.cv_pdf)
        await _note_attempt(self.folder, self.state.wanted)
        self.documents = {
            kind: path for kind, path in (("cv", self.cv_pdf), ("letter", self.letter_pdf))
            if path is not None and path.is_file()}
        try:
            extra = json.loads(self.applicant.additional_answers_json or "{}")
        except ValueError:
            extra = {}
        about = self.applicant
        self.trace = StepTrace(
            _trace_sink(self.folder, self.state.wanted),
            clean=self.flow.clean,
            private=[
                about.full_name, about.email, about.phone, about.location, about.linkedin_url,
                # The owner's name is in "Continue as ...": its parts are values too.
                *about.full_name.split(), *(fact.value for fact in self.facts),
                *(str(v) for v in (extra.values() if isinstance(extra, dict) else ()) if v)],
        )
        if self.cv_pdf is not None:
            await self.trace.add("cv", "", cv_note or "attached as selected")

    async def open(self) -> Page:
        """Open the posting and, where there is one, the form behind its apply button."""
        from playwright.async_api import async_playwright

        from backend.applier.captcha_handler import site_profile_key
        from backend.browser.chrome import new_tab, open_context

        profile_dir = (Path(settings.jobpilot_data_dir) / "browser_profiles"
                       / site_profile_key(self.apply_url))
        profile_dir.mkdir(parents=True, exist_ok=True)
        self.playwright = await async_playwright().start()
        self.context, self.attached = await open_context(self.playwright, profile_dir, [
            "--no-first-run",
            "--disable-gpu" if platform.system() == "Windows" else "--disable-dev-shm-usage"])
        page = self.page = await new_tab(self.context)
        watch_entry(page)
        site_policy.watch(page)  # before the first address: every page of this tab counts
        await _note_tab(page, self.state)
        if (site := site_of(self.apply_url)) in ONE_STOP:
            # The reader can have met an objection since this form was let through.
            if stop := (await objections()).get(site):
                raise SiteObjected(objected(site, stop.note) + ".")
            await _saved(lambda: budget.form_visit(f"{site}.com"), "the visit of the site")
        response = await page.goto(
            self.apply_url, wait_until="domcontentloaded", timeout=20_000)
        status = response.status if response is not None else 200
        await self.stop_if_objected(page, status)
        if status in {403, 429}:
            await _note_blocked(self.state, page.url)
        refuse_blocked_site(page.url)  # A redirect alone does not make its host a known one.
        try:
            pressed = await self.to_form(page)
        except (HarnessBlocked, PlaywrightError) as exc:
            if getattr(exc, "result", None) is None:
                await self.stop_if_objected(page)
            else:  # A press counts as a possible send, whatever the page shows after it.
                await self.note_objection(page)
            raise
        await self.stop_if_objected(page, pressed=pressed)
        return page

    async def to_form(self, page: Page) -> bool:
        """From the posting to its form, where the page names one way; True after a press of the
        site's own apply button."""
        await _follow_offsite_apply(page, self.arrived, self.named)
        # LinkedIn and Indeed keep their form behind the posting's own apply button.
        try:
            pressed = await open_site_form(page, self.arrived)
            if pressed:
                await self.trace.add("entry", "the site's apply button", "form opened")
        except HarnessBlocked:
            await self.trace.add("entry", "the site's apply button", "pressed, no form seen")
            await self.trace.flush()
            raise
        return pressed

    async def note_objection(self, page: Page, status: int = 200) -> str:
        """What a site that JobPilot reads in the owner's session objects with on this page, in
        words, else "". The reader and the other forms stop too."""
        if (site := site_of(page.url)) not in ONE_STOP:
            return ""
        if note := await objection_on(page, status):
            await _saved(
                lambda: budget.form_refused(f"{site}.com", note), "the refusal of the site")
        return note

    async def stop_if_objected(
        self, page: Page, status: int = 200, *, pressed: bool = False,
    ) -> None:
        """*pressed*: the site's apply button was pressed, so its form counts as maybe sent."""
        if note := await self.note_objection(page, status):
            await self.trace.add("entry", "the job site's page", f"objection: {note}")
            await self.trace.flush()
            raise SiteObjected(
                objected(site_of(page.url), note) + ".", result=HarnessResult(
                    "ready", None, {}, [], [], [], 0, doubt=Doubt("page")) if pressed else None)

    def setup(self) -> Setup:
        about, auto = self.applicant, self.auto
        return Setup(
            chain=self.chain, account_flow=self.flow, facts=self.facts, documents=self.documents,
            goal=build_goal(self.title, self.company, about.full_name, about.email, about.phone,
                            about.location, about.linkedin_url),
            job_id=self.match_id, company=self.company, cv_text=self.cv_text, ad=self.posting,
            job_countries=self.countries,
            may_type=lambda url: may_type_here(
                url, apply_url=self.apply_url, reached=self.state.reached),
            writer=self.write, writer_failed_seconds=lambda: self.writing.failed_seconds,
            letter_file=self.letter_file, known=self.known, infer=self.infer_answer,
            may_solve=self.may_solve if self.unattended else None,
            stranger=partial(stranger.leads_to, self.public) if self.public else None,
            notify=self.notify, arrived=self.arrived, pause=human_pause, trace=self.trace,
            open_phone=None if self.alone else (
                lambda tab, kind: handover.start(tab, kind, request_id=self.state.wanted)),
            cancel_event=self.attempt.cancel, max_actions=settings.HARNESS_MAX_ACTIONS,
            work_seconds=settings.FORM_WORK_SECONDS,
            handoff_s=ALONE_WAIT_S if self.alone else None,
            unattended=self.unattended, alone=self.alone, accept_terms=auto.accept_terms,
            declare_notices=auto.declare_notices, verify_forms=auto.verify_forms,
        )

    def named(self, url: str) -> None:
        self.public = self.public and url

    def arrived(self, url: str) -> None:
        refuse_blocked_site(url)
        if host := urlsplit(url).hostname:
            self.state.reached.add(host)

    async def known(self, question: str, options: list[str], fact: Fact, option: str) -> bool:
        async with AsyncSessionLocal() as db:
            return await answers.is_known(db, question, options, fact, option)

    async def applied_before(self) -> bool:
        """Whether the tracker holds an application to this employer, sent or perhaps sent."""
        async with AsyncSessionLocal() as db:
            names = await answers.employers_applied_to(db)
        ours = company_names(self.company)
        # An application whose employer is not on record can be one to this employer.
        return not ours or any(not name or any(own.search(_normal(name)) for own in ours)
                               for name in names)

    async def infer_answer(
        self, question: str, options: list[str], like: str | None = None,
    ) -> Fact | None:
        # What holds for this one posting is shown with the application and not kept.
        once = Fact("once_" + hashlib.sha256(question.encode()).hexdigest()[:12],
                    question.strip().rstrip(" *:"), "", by_jobpilot=True)
        if like is None and (place := heard_of_it(question, options, self.board)):
            return replace(once, value=place)
        if options and like is None and persona.asks_home(question):
            home = persona.home_country(options, self.applicant.location or "", self.facts)
            return replace(once, value=home) if home else None
        if options and like is None and _normal(question).rstrip(" *:") == "phone device type":
            device = device_type(options, self.applicant.phone or "")
            return replace(once, value=device) if device else None
        found = await infer(self.writing, question, options, Papers(
            self.cv_text, self.facts, self.posting, self.company, self.looks_for,
            await self.applied_before() if asks_application(question) else None))
        if found is None or like is not None and _normal(found.value) != _normal(like):
            return None
        if found.basis == "posting":
            return replace(once, value=found.value)
        theirs = group_employment(question) or WITH_THEM.search(_normal(question)) or answers.of_one_employer(
            question, options, found.value, self.company)
        async with AsyncSessionLocal() as db:
            kept = await answers.keep_inferred(
                db, question, found.value, company=self.company if theirs else None,
                source=answers.DEFAULT if found.basis == "willing" else answers.INFERRED)
        if kept is not None:
            self.inferred[int(kept.id.removeprefix("answer_"))] = question.strip().rstrip(" *:")
        return kept

    async def write(self, wanted: TextWanted) -> Text:
        """A text for the form. A letter that goes along as a file may be longer."""
        prompt = writing_prompt(
            letter_file=wanted.as_file, question=wanted.question, page_text=wanted.page_text,
            title=self.title, company=self.company, cv_text=self.cv_text,
            facts={fact.meaning: fact.value for fact in self.facts
                   if not experience.is_list(fact)},
            **self.text_context)
        try:
            with usage.purpose("form text"):
                answer = (await self.writing.generate_text(
                    prompt, max_tokens=LETTER_TOKENS if wanted.as_file else TEXT_TOKENS,
                ) or "").strip()
        except Exception as exc:
            logger.warning('Form writer failed: %s', type(exc).__name__)
            await self.trace.add("write", wanted.question, "no model wrote")
            return Text()
        said = answer.casefold()
        if said in {"none", '""', "''"} or said.startswith(
                ("i don't have", "i do not have", "i cannot", "je ne dispose pas", "as an ai")):
            answer = ""
        # The form takes no more: end on a sentence, not in a word. A letter file is never cut:
        # one that is too long gives no file.
        answer = answer if wanted.as_file else clip(answer, TEXT_CHARS)
        prompt_tokens, answer_tokens = self.writing.usage or (None, None)
        await self.trace.add(
            "write", wanted.question,
            "written" if answer else "not written: the CV and profile do not answer it",
            value_len=len(answer), model=self.writing.model, prompt_tokens=prompt_tokens,
            answer_tokens=answer_tokens, model_s=round(self.writing.seconds, 2))
        return Text(answer, self.writing.model if answer else "")

    async def letter_file(self, text: str):
        """The written letter as a one-page PDF in the attempt's folder, beside the CV."""
        about = self.applicant
        return await make_letter_file(
            text, folder=self.folder, full_name=about.full_name, email=about.email,
            phone=about.phone, city=about.location, company=self.company)

    async def notify(self, kind: str, message: str) -> None:
        from backend.api.ws import manager
        from backend.api.ws_models import CaptchaDetected, LoginRequired, Status
        from backend.monitor.notify import notify_text

        page, clean = self.page, self.flow.clean
        assert page is not None
        if kind == "captcha":
            await _note_blocked(self.state, page.url)
        await self.note_objection(page)  # The page says it, not the model that called for help.
        if self.alone:
            return
        try:
            site, message = clean(urlsplit(page.url).hostname or ""), clean(message)
            match kind:
                case "captcha":
                    frame = CaptchaDetected(site=site, job_id=self.match_id, message=message)
                case "login":
                    frame = LoginRequired(
                        site=site, browser_window_title=clean(await page.title()))
                case _:  # "Press Next yourself" is no sign-in: the screen shows the sentence.
                    frame = Status(message=message)
            await manager.broadcast(frame)
        except Exception as exc:
            logger.warning("Could not broadcast harness hand-off: %s", clean(str(exc)))
        if settings.NTFY_URL:
            title, text = _ALERTS.get(kind, _ALERTS["captcha"])
            phone = handover.of(page)
            # The link goes to the owner's alert address only, never to a screen or a log.
            await notify_text(
                title, f"{text} Or do it from your phone: {phone.link}" if phone else text,
                click=phone.link if phone else "")

    # ── Whether JobPilot may send it ─────────────────────────────────────────

    @property
    def site(self) -> str:
        """The job site whose stored profile goes with the application, if it is one."""
        assert self.page is not None
        return next((s for s in (site_of(self.page.url), site_of(self.apply_url))
                     if s in SITES), "")

    async def check(self, draft: HarnessResult) -> SendCheck:
        page = self.page
        assert page is not None

        async def look() -> SendCheck:
            return await check_send(
                page, draft, self.facts, self.auto, self.company, self.title, self.site,
                [path.name for path in self.documents.values()], self.harmless)

        found = await look()
        # Once per line, and only where nothing else holds the form.
        new = [doubt for held in found.doubts.values() for doubt in held if doubt not in self.looked]
        if not self.unattended or not new or any(
                reason not in found.doubts for reason in found.reasons):
            return found
        self.looked.update(new)
        self.harmless |= await harmless(
            page, new, found.words, self.models, self.chain.count_call)
        return await look()

    async def permitted(self, result: HarnessResult, check: SendCheck, *, record: bool) -> str:
        """The owner's permissions and the limits of today, read at this moment."""
        baseline = None
        if record and self.page is not None and self.state.target_id:
            from backend.applier.prepare import host_of
            from backend.applier.verification import receipt_baseline

            text = await page_text(self.page)
            if text is None:
                return "the page could not be read before sending"
            baseline = receipt_baseline(self.state.target_id, host_of(self.page.url), text)
        return await autopilot.before_click(
            self.state.wanted, baseline=baseline, written=bool(written(result)), site_profile=bool(self.site),
            # The site's notice is accepted too: withdrawn permission holds the click.
            accepted=[*result.accepted_terms, *check.accepted, *check.notices],
            verified=self.auto.verify_forms, record=record)

    async def may_solve(self, draft: HarnessResult, label: str) -> bool:
        """Whether every check before a send passes but the open CAPTCHA. All run again after."""
        if draft.submit_action is None and label:
            draft = replace(draft, submit_action={"label": label, "full_label": label})
        if draft.submit_action is None or draft.interrupted or draft.no_progress or (
                self.attempt.cancel.is_set()):
            return False
        check = await self.check(draft)
        return not check.reasons and not await self.permitted(draft, check, record=False)

    # ── The outcome ──────────────────────────────────────────────────────────

    def dialog_result(self) -> ApplicationResult:
        """The owner's turn ended with the dialog still open: it may be the site's "Send?"."""
        doubt = self.result is None or self.result.maybe_sent
        return self.outcome(
            RESULT_NEEDS_VERIFICATION if doubt else RESULT_AWAITING_USER,
            f"{DIALOG_OPEN} {_warning(self.result)}", keep=True,
            evidence="a dialog box was still open in the tab")

    def signin_result(self, host: str) -> ApplicationResult:
        note = self.result.login_note if self.result else ""
        return self.outcome(
            RESULT_AWAITING_USER, keep=True,
            message=f"{_warning(self.result)}Sign-in needed on {host}"
            + (f": {note}" if note else ""))

    def sent_result(self) -> ApplicationResult:
        return self.outcome(
            RESULT_NEEDS_VERIFICATION, keep=True, evidence=MAY_BE_SENT,
            message=f"{MAY_BE_SENT} Look at the open tab before applying again.")

    async def finished(self, page: Page, result: HarnessResult) -> ApplicationResult:
        """The form driver ended: send the form, or say what the owner has to do."""
        if await dialog_left_open(page):
            return self.dialog_result()
        if result.login_host:
            return self.signin_result(result.login_host)
        if result.stop == "already_received":
            return self.outcome(
                RESULT_NEEDS_VERIFICATION, "Check the site before applying again.", keep=False,
                evidence="page shows a confirmation after a preparation click" if result.clicked
                else "page shows a confirmation after your click" if result.maybe_sent
                else "page already shows a confirmation")
        check = SendCheck()
        cancelled = self.attempt.cancel.is_set()
        if (self.unattended and result.maybe_sent and result.submit_action is not None
                and result.report and result.report.filled and not result.report.next_step
                and not (cancelled or result.owner_pressed or result.owner_used)):
            # An unresolved press stays held. Report additional obstacles while
            # the review is still on screen, without authorising a send.
            check = await self.check(result)
            self.held = check.reasons
        if result.owner_pressed or result.maybe_sent and (result.form_gone or cancelled):
            return self.outcome(
                RESULT_NEEDS_VERIFICATION, keep=True,
                evidence="the button was pressed and the page did not change"
                if result.owner_pressed else why_unsent(result, check.reasons)
                or "a step of this form may have sent it",
                message=_warning(result)
                + "Submission cannot be ruled out. Look at the open tab before applying again.")
        if cancelled:
            return self.outcome(RESULT_CANCELLED, "Cancelled by user.", keep=False)
        if await _sent_meanwhile(result):
            return self.sent_result()
        for_owner = (
            self.mode == "assisted" or result.waiting_for or result.submit_action is None
            or result.maybe_sent or not (result.report and result.report.ready)
            or result.interrupted  # The page changed a value: JobPilot does not send it.
            or result.no_progress and not self.unattended)  # At Send the full ready and send checks decide.
        if not for_owner and not self.unattended:
            async with AsyncSessionLocal() as db:
                for_owner = not await autopilot.may_press_send(db)
        if not for_owner and self.unattended:
            check = await self.check(result)
            check.note(result)
            self.held = check.reasons
        if for_owner or check.reasons:
            held = (f"JobPilot did not send it by itself: {'; '.join(check.reasons)}. "
                    if check.reasons else "")
            return self.outcome(
                RESULT_AWAITING_USER, keep=True,
                # A form that is the owner's anyway still tells what the model found wrong.
                message=f"{held or _warning(result)}{_owner_message(result)} {dialog_note(page)}")

        async def gate() -> str:
            return await self.permitted(result, check, record=True)

        async def pressed() -> None:
            await autopilot.note_pressed(self.state.wanted)

        status, evidence = await _review(
            page, result, attempt=self.attempt, documents=list(self.documents.values()),
            clean=self.flow.clean, gate=gate if self.unattended else None,
            pressed=pressed if self.unattended else None)
        if status == RESULT_AWAITING_USER and await _sent_meanwhile(result):
            return self.sent_result()
        if status == RESULT_CONFIRMED and self.unattended:
            await _keep_receipt(self.state, self.flow.clean(evidence))
        evidence = f"{evidence} {dialog_note(page)}".rstrip()
        return self.outcome(
            status, keep=status in {RESULT_AWAITING_USER, RESULT_NEEDS_VERIFICATION},
            evidence=evidence,
            # Nobody saw what was sent: the row says it.
            message=f"{evidence} {_summary(result)}" if self.unattended else evidence)

    async def stopped(self, exc: Exception, partial: HarnessResult | None) -> ApplicationResult:
        """Something ended the run early. What may have been sent comes before all else."""
        page = self.page if self.page is not None and not self.page.is_closed() else None
        if self.started and page is not None and await dialog_left_open(page):
            return self.dialog_result()
        reason = " ".join(self.flow.clean(_plain(exc)).split())[:300].rstrip('.')
        self.stop_reason = reason
        open_tab = "The tab stays open. " if page is not None else ""
        if (self.started and (partial is None or page is None)) or (partial and partial.maybe_sent):
            waiting = _owner_message(partial) if partial is not None and partial.waiting_for else ""
            return self.outcome(
                RESULT_NEEDS_VERIFICATION, keep=True,
                evidence=self.flow.clean(f"Harness interrupted: {exc}")[:300],
                message="Submission cannot be ruled out — check the site before applying again. "
                f"{open_tab}JobPilot stopped: {reason}. {_warning(partial)}{waiting}")
        if self.attempt.cancel.is_set():
            return self.outcome(RESULT_CANCELLED, "Cancelled by user.", keep=False)
        if isinstance(exc, SiteObjected):
            return self.outcome(RESULT_FAILED, str(exc), keep=False, url=self.apply_url)
        if isinstance(exc, PostingClosed) and not (partial and _put_in(partial)):
            await _mark_closed(self.match_id)
            return self.outcome(
                RESULT_FAILED, keep=False, url=self.apply_url, evidence=POSTING_CLOSED,
                message="The employer's page says that this job is no longer open: "
                f"\"{exc.sentence[:200]}\" Nothing was sent, and the job leaves your lists.")
        if host := (partial.login_host if partial else "") or await self.login_host(page):
            return self.signin_result(host)
        if partial is not None and partial.waiting_for:
            return self.outcome(
                RESULT_AWAITING_USER, keep=True,
                message=f'{exc} {_warning(partial)}{_owner_message(partial)}')
        logger.warning("Harness stopped before a possible submit: %s", type(exc).__name__)
        if self.started and page is not None and partial is not None and _put_in(partial):
            return self.outcome(
                RESULT_AWAITING_USER, keep=True,
                message=f"JobPilot stopped before anything was sent: {reason}. "
                f"{_warning(partial)}{_owner_message(partial)}")
        # A form that JobPilot started by itself and that nobody touched is closed, so that it
        # can be tried again. Any other tab stays for the owner.
        keep = self.started and not (
            (self.unattended or self.picked) and page is not None
            and await _untouched(page, self.chain, partial))
        if self.alone:
            if keep and NO_ANSWER in reason:
                return self.outcome(
                    RESULT_NEEDS_VERIFICATION, keep=False,
                    evidence="the unattended form changed while the model was unavailable",
                    message=reason)
            return self.outcome(RESULT_FAILED, keep=keep,
                                message=str(exc) if isinstance(exc, BlockedSite) else reason)
        outcome = self.outcome(
            RESULT_FAILED, keep=keep,
            message=str(exc) if isinstance(exc, BlockedSite) else
            f"The form model stopped before anything was sent: {reason}. {_warning(partial)}"
            f"{open_tab if keep else ''}Try again or complete the application at the link.")
        outcome.next_action_url = self.apply_url
        return outcome

    async def login_host(self, page: Page | None) -> str:
        """The host of the sign-in page on which the run ended, or ""."""
        try:
            return site_host(page.url) if page and await self.flow.detect(page) else ""
        except Exception:  # noqa: BLE001 - a page that cannot be read is not a sign-in page
            return ""

    async def close(self) -> None:
        """Save what stays open, and close the tab or leave it to the owner."""
        from backend.browser.chrome import hand_over

        page, result = self.page, self.result
        self.state.result = result
        if result is not None:
            if result.send_watch is not None:
                result.send_watch.stop()
            if self.match_id is not None:
                try:
                    async with AsyncSessionLocal() as db:
                        # Nobody is asked about a form that is closed: its reason names them.
                        await answers.save_open(db, self.match_id, [] if self.alone else [
                            {**q, 'question': saved_question(q)}
                            for q in result.open_questions if not q.get('settled')])
                except Exception as exc:
                    logger.warning('Could not save open questions: %s', type(exc).__name__)
        if self.keep_open and page is not None:
            hand_over(page)
            if not self.attached:
                _OPEN_BROWSERS.append((self.playwright, self.context, page))
                if self.state.target_id:
                    OWN_TABS[self.state.target_id] = page
                return  # A browser that was started here lives as long as its connection.
        elif self.context is not None:
            with suppress(Exception):
                # A tab that the owner closed proves nothing: he may have sent the form.
                ours = page is not None and not page.is_closed()
                if not self.attached:
                    await self.context.close()
                elif page is not None:
                    await page.close()
                self.state.closed = ours
        if self.playwright is not None:
            with suppress(Exception):
                await self.playwright.stop()
