"""Run the browser harness before the existing application tiers, with owner review."""

import asyncio
import copy
import json
import logging
import platform
import re
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from playwright.async_api import Error as PlaywrightError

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
from backend.applier.form_filler import (
    _MAX_REVIEW_ROUNDS,
    PlaywrightFormFiller,
    _publish_review,
    _wait_decision,
)
from backend.applier.manual_apply import ApplicationResult, ResultMethod
from backend.applier.site_policy import (
    BlockedSite,
    may_type_here,
    off_linkedin,
    refuse_blocked_site,
    site_of,
    unwrap_linkedin_redirect,
)
from backend.applier.verification import page_text, verify_page
from backend.browser.choices import SITES
from backend.browser.chrome import DIALOG_OPEN, dialog_left_open, owner_answers
from backend.browser.sessions import NAMES
from backend.config import settings
from backend.database import AsyncSessionLocal
from backend.latex.artifacts import resolve_base_source, sha256_file
from backend.latex.letter_file import make_letter_file
from backend.llm import usage
from backend.llm.chain import LETTER_TOKENS, TEXT_TOKENS, WritingChain
from backend.llm.factory import make_llm_client
from backend.models.assist import PrepareRequest
from backend.monitor.awake import stay_awake
from backend.utils.time import naive_utc_now

from . import accounts, mailbox, pace
from .account_flow import AccountFlow, account_page, site_host
from .agent import (
    _CLEAR_SEND,
    _MAY_HAVE_SENT,
    MAX_IDLE_STEPS,
    NO_PROGRESS,
    HarnessBlocked,
    HarnessResult,
    PostingClosed,
    build_goal,
    check_this_field,
    human_pause,
    markers,
    profile_slots,
    run_harness,
    saved_question,
)
from .decide import DecisionError, SystemOneClient
from .execute import act
from .form_config import LOCAL_ONLY_HINT, load_form_config, usable_models
from .form_model import CONCERNS, ModelChain
from .infer import infer
from .phone import wrong_under
from .site_entry import open_site_form, site_button
from .snapshot import StalePage, fresh, observe
from .trace import StepTrace
from .unattended import (
    accepted_by_sending,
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
    written,
)
from .writing import TEXT_CHARS, clip, writing_prompt

logger = logging.getLogger(__name__)
_NOT_SENT = object()
MAY_BE_SENT = "The page may have sent the application after the CAPTCHA was answered."
PAGE_CHANGED = (
    "The page changed after the last check, so JobPilot did not send the form. "
    "Review and submit in the open tab."
)
#: Unattended, a page that waits for the owner goes to him after this time, and the queue goes on.
UNATTENDED_WAIT_S = 60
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
    const a = [...document.querySelectorAll('a[href]')].find(e =>
        /^https?:/.test(e.href) && e.href.split('#')[0] !== location.href.split('#')[0] &&
        e.getClientRects().length && verb.test(e.innerText.trim()));
    if (!a) return null;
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


async def _follow_offsite_apply(page, arrived=None) -> None:
    """From a job posting, open its application form before the harness starts.

    The harness never clicks a link that reads like "Apply", so without this it stops
    on the posting with nothing filled (live runs 2026-11-15: LinkedIn to contactrh.com,
    then FANUC's SuccessFactors posting to its apply page). Links are followed with a
    plain GET (page.goto), never a click, so no page script runs and nothing is sent.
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
        sent = HarnessResult("ready", None, {}, [], [], [], 0, maybe_sent=True)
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


async def _job_context(job_id):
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


async def _job_countries(db, job_id) -> frozenset[str]:
    """Where the job is, for a question on "the country of this job"."""
    from sqlalchemy import select

    from backend.models.job import Job, JobMatch

    return persona.job_countries(await db.scalar(
        select(Job.location).join(JobMatch).where(JobMatch.id == job_id)))


async def _writing_context(job_id) -> dict:
    """What a written text takes from the shortlist and from the owner's writing choices."""
    from sqlalchemy import select

    from backend.models.job import JobMatch
    from backend.models.user import UserProfile

    found: dict = dict(voice=None, below_b2=False, triage_reason="", triage_missing=[])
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


def _trace_sink(folder: Path, request_id):
    """Write each step to the attempt's steps.jsonl and keep the request's count up to date."""
    path, count = folder / "steps.jsonl", [0]

    async def sink(line):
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


async def _note_attempt(folder: Path, request_id) -> None:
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


def _plain(exc) -> str:
    """The reason without the browser library's own log, which tells the owner nothing."""
    said = str(exc).split("Call log:")[0]
    return "The page did not open" if said.startswith("Page.goto:") else said


class _DecisionClient:
    """Transport errors enter the loop's blocked path, which preserves its result."""

    def __init__(self):
        self.client = SystemOneClient(
            settings.DECISION_MODEL_URL,
            api_key=settings.DECISION_MODEL_API_KEY.get_secret_value(),
            model=settings.DECISION_MODEL_NAME,
        )
        self.model = self.client.model

    async def post(self, body):
        try:
            return await self.client.post(body)
        except DecisionError as exc:
            # RequestTooLong must reach decide() for its single smaller retry.
            from .decide import RequestTooLong

            if isinstance(exc, RequestTooLong):
                raise
            raise HarnessBlocked(str(exc)) from exc

    async def aclose(self):
        await self.client.aclose()


def _summary(result):
    answered = {q["question"] for q in result.open_questions if q.get("settled")}
    accepted = [*result.accepted_terms, *result.accepted_by_sending]
    return " ".join(
        f"{label}: {', '.join(values) or 'none'}."
        for label, values in (
            ("Filled", [item["label"] for item in result.typed.values()]),
            ("Generated answers", result.written),
            ("Chosen", getattr(result, "chosen", [])),
            ("Left for you", [q for q in result.needs_you if q not in answered]),
            ("Filled by the site", result.site_filled),
            *([("Accepted for you", accepted)] if accepted else []),
            *([("Left unticked", result.left_unticked)] if result.left_unticked else []),
            *([("Notice of the site, accepted", result.kept_by_site)]
              if result.kept_by_site else []),
            ("New answers to check", [f"{a['question']}: {a['value']}"
                                      for a in result.answers_used if a.get('new')]),
        )
    )


def _key(action):
    return f"{action['frame']}:{action['node']}"


def _identity(snap, action):
    index = action["frame"]
    return (snap["_frame_refs"][index], snap["frames"][index]["page_key"][0], action["node"])


def _origin(url):
    parsed = urlsplit(url)
    return parsed.scheme, parsed.hostname, parsed.port


def _read_only(page, frame):
    while frame.parent_frame is not None and frame.url in {"about:blank", "about:srcdoc"}:
        frame = frame.parent_frame
    return _origin(frame.url) != _origin(page.url)


async def _read_back(bindings):
    values = {}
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


async def _invalid_fields(snap, *, unreadable=None):
    """Check forms in every frame; unreadable frames also block submission."""
    invalid = False
    for frame in snap["_frame_refs"]:
        try:
            if await frame.evaluate(
                """() => {
                    const invalid = root => !!root.querySelector('form :invalid') ||
                        [...root.querySelectorAll('*')].some(e =>
                            e.shadowRoot && invalid(e.shadowRoot));
                    return invalid(document);
                }"""
            ):
                invalid = True
        except Exception as exc:
            logger.warning("Could not read harness frame during validation: %s", exc)
            invalid = True
            if unreadable is not None:
                unreadable.append(frame)
    return invalid


async def _still_unsent(page, snap, action, bindings, reviewed):
    """Whether the approved form is still there, unchanged, with its submit button ready.

    A blocked click only proves that JobPilot did not send the form. The owner or a page
    script may have sent it since the approval, so anything else counts as possibly sent.
    """
    if page.url != snap["url"] or await _read_back(bindings) != reviewed:
        return False
    frame, document, node = _identity(snap, action)
    return await frame.evaluate(
        """([document, node, text, value]) => {
            const c = window.__jobpilotHarness, e = c?.nodes.get(node);
            const plain = s => (s || '').replace(/\\s+/g, ' ').trim().toLowerCase();
            return performance.timeOrigin === document && !!e?.isConnected &&
                !e.matches(':disabled') && !c.closest(e, '[aria-disabled="true"],[aria-busy="true"]') &&
                plain(e.innerText) === plain(text) &&
                ('value' in e ? String(e.value) : '') === value;
        }""",
        [document, node, action["full_text"], action["value"]],
    )


async def _submit(
    page, snap, action, *, bindings, reviewed, clean=lambda value: value, chain=None,
    pressed=None,
):
    """Every outcome after dispatch is final, including a click that raises."""
    from playwright.async_api import TimeoutError as PlaywrightTimeoutError

    from backend.applier.verification import page_text

    try:
        before_text = await page_text(page)
        try:
            await act(page, snap, action)
        except StalePage:
            if action["kind"] != "click":
                raise
            check = await verify_page(page, before_url=snap["url"], before_text=before_text)
            if check.outcome == "confirmed":
                return RESULT_CONFIRMED, check.evidence
            if not await _still_unsent(page, snap, action, bindings, reviewed):
                return RESULT_NEEDS_VERIFICATION, (
                    "JobPilot did not click submit, but the page changed after your approval. "
                    "Check the open tab before applying again."
                )
            return _NOT_SENT, (
                "The submit button could not be clicked; nothing was sent. "
                "Review and approve again."
            )
        if pressed is not None:
            await pressed()
        try:
            await page.wait_for_load_state("networkidle", timeout=10_000)
        except PlaywrightTimeoutError:
            pass  # A slow destination still needs verification.
        check = await verify_page(page, before_url=snap["url"], before_text=before_text)
        # A page that sends in the background shows its answer a moment later (live
        # 2026-12-29: a one-page form went to its "success" address after this first look,
        # and a sent application was recorded as "check the site").
        waited = 0.0
        while check.outcome == "unknown" and waited < CONFIRMATION_WAIT_S:
            await asyncio.sleep(_CONFIRMATION_LOOK_S)
            waited += _CONFIRMATION_LOOK_S
            check = await verify_page(page, before_url=snap["url"], before_text=before_text)
        if check.outcome == "confirmed":
            return RESULT_CONFIRMED, check.evidence
        # Only what code reads on the page confirms a send; no model's judgement does.
        return RESULT_NEEDS_VERIFICATION, check.evidence
    except Exception as exc:
        return RESULT_NEEDS_VERIFICATION, f"Submission interrupted: {exc}"[:300]


def _doubts(result, state) -> list[str]:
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


def _finding(result) -> str:
    """What the form model found wrong with the form, or "". It is asked only with the check on."""
    if getattr(result, "concern", "") not in CONCERNS:
        return ""
    return (f"the form may not be a normal application ({result.concern}, seen at step "
            f"{result.concern_step})")


def _warning(result) -> str:
    """The same as a sentence, for a form that goes to the owner because the run stopped."""
    found = _finding(result)
    return f"Careful: {found}. " if found else ""


async def _left_to_owner(
    page, result, facts, state, company, title="", site="", files=(),
) -> list[str]:
    """Why autopilot may not send a form that is ready. Notes what sending it accepts.

    *site*: the job site whose stored profile goes with the application, if it is one.
    *files*: the names of the documents JobPilot attached.
    """
    reasons = []
    if result.owner_used:
        reasons.append("you used this form while JobPilot filled it: look whether it was sent")
    reasons.extend(_doubts(result, state))
    if site and not state.site_profile:
        reasons.append(f"your {NAMES[site]} profile goes with this application")
    if result.account_terms and not (
        state.accept_terms and all(notice_only(term, company) for term in result.account_terms)
    ):
        reasons.append("the new account accepted terms: " + ", ".join(result.account_terms)[:300])
    # Whose card stands above the first fields: only on the form of a job site read live.
    name = next((f.value for f in facts if f.id == "profile_full_name"), "") if (
        site_policy.dialog_form(page.url) and not result.other_site) else ""
    beside: list[str] = []
    if questions := unproven(result, facts, f"{title} {company}", name=name, why=beside):
        reasons.append("check these answers: " + ", ".join(questions) + (
            ' (the page says beside them: "' + '", "'.join(beside)[:300] + '")' if beside else ""))
    texts = written(result)
    if texts and not state.send_written:
        reasons.append("read the texts JobPilot wrote: " + ", ".join(texts))
    settled = {q["question"] for q in result.open_questions if q.get("settled")}
    if left := [q for q in result.needs_you if q not in settled]:
        reasons.append("left for you: " + ", ".join(left))
    submit = result.submit_action
    label = f"{submit.get('full_label', '')} {submit.get('full_text', '')}"
    if not _CLEAR_SEND.search(label) or not only_sends(label):
        reasons.append(f'look at the button "{submit["label"]}"')
    try:
        read = await read_page(page, facts)
    except Exception:  # noqa: BLE001 - an unread page may hold any condition
        return [*reasons, "a part of the page could not be read"]
    if read.closed:
        reasons.append("a part of the page could not be read")
    result.page_signature = read.signature
    # A box that was left or made empty is read once more, in the page: it can tick it again.
    if again := ticked_again(result.left_unticked, [*read.ticked, *read.ticked_also]):
        for words in again:
            result.left_unticked.remove(words)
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
    if result.unread:
        reasons.append("a step of this form could not be read, on " + ", ".join(result.unread))
    if not measured and (result.site_rules or read.narrowed):
        reasons.append(
            "a part of this form stands on a job site and a part elsewhere: JobPilot reads "
            "such a form in full only where the whole form is of one site")
    settled = result.stored_files if measured else []
    mine = set(files) if settled else set()
    at_end: dict = {}
    for frame, document, node, name in read.unlisted_files:
        at_end.setdefault(name, set()).add((frame, document, node))

    def own(name, where) -> bool:
        return name in mine and bool(where) and where <= result.own_entries

    if hidden := list(dict.fromkeys([
        *(name for name in result.unlisted if not own(name, result.unlisted_at.get(name))),
        *(name for name in read.unlisted if not own(name, at_end.get(name))), *countries,
    ])):
        reasons.append("check what the page filled in: " + ", ".join(hidden)[:300])
    # Words in a picture are words that nobody read: code cannot say what they ask.
    if pictures := list(dict.fromkeys([*result.pictures, *read.pictures])):
        reasons.append(
            "a picture on the page has no text description, read it: " + ", ".join(pictures)[:300])
    # Also what an earlier step said.
    boxes = [*result.accepted_terms, *result.accepted_shown, *result.left_unticked]
    with_profile = bool(site and state.site_profile)
    # Behind a modal dialog, what speaks of applying is judged as the form's own words are.
    beyond = read.beyond
    texts = [*result.step_words, *read.words, *beyond]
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
    result.kept_by_site = [] if more else notice
    if kept := [line for line in kept if line not in result.kept_by_site]:
        reasons.append("the site sends a document or profile it holds: " + "; ".join(kept)[:300])
    if more:
        reasons.append("after the notice of the site stands: " + "; ".join(more)[:300])
    if other := contradicts(
        read.words, [(a["question"], a["value"]) for a in result.answers_used], facts, read.rows
    ):
        reasons.append("the page shows another answer: " + "; ".join(other)[:300])
    accepted = list(dict.fromkeys([
        *accepted_by_sending(texts, boxes, measured=measured),
        *accepted_by_sending(strict, boxes)]))
    if accepted and not (
        state.accept_terms and all(notice_only(sentence, company) for sentence in accepted)
    ):
        # Only the words beside a permitted notice: the owner looks for these.
        reasons.append("read this on the page: " + "; ".join(
            s for s in accepted if not (state.accept_terms and notice_only(s, company)))[:500])
    elif not reasons:
        result.accepted_by_sending = accepted
    return reasons


async def _sent_meanwhile(result) -> bool:
    """Whether the form may be sent already, since JobPilot tried its CAPTCHA."""
    return result.send_watch is not None and await result.send_watch.sent()


async def _review(
    page, result, *, job_id, documents, confirm_event, cancel_event, on_review, on_get_patches,
    clean=lambda value: value, chain=None, gate=None, pressed=None,
):
    """Check the filled form again and press the button that sends it, once.

    The owner's approval starts the checks. Without him, *gate* is asked last, just before the
    click, and says why not. Whatever changed since the ready check then goes to him: only he can
    look at a page a second time.
    """
    confirm_event = confirm_event or asyncio.Event()
    cancel_event = cancel_event or asyncio.Event()
    doc_hashes = {p: sha256_file(p) for p in documents}
    snap = await observe(page)
    submit = result.submit_action
    # Pin the actual document and node, not just an index that navigation can reuse.
    if submit not in snap["actions"]:
        return (
            RESULT_AWAITING_USER,
            "The submit control changed; review and submit in the open tab.",
        )
    submit_identity = _identity(snap, submit)
    bindings, labels, here = {}, {}, {}
    for key, item in result.typed.items():
        index, node = map(int, key.split(":"))
        if index < len(snap["frames"]) and snap["frames"][index] is not None and (
            item.get("document") in (None, snap["frames"][index]["page_key"][0])
        ):
            bindings[key] = _identity(snap, {"frame": index, "node": node})
            labels[key], here[key] = item["label"], item["value"]
    # Also offer fields left empty, so the owner can supply missing facts.
    for action in snap["actions"]:
        if action["kind"] == "fill":
            bindings[_key(action)] = _identity(snap, action)
            labels[_key(action)] = action["label"]
    fields = await _read_back(bindings)
    # A field of an earlier step may be gone from the page; it was read when it was filled.
    for key in set(result.passed) - set(fields):
        bindings.pop(key, None)
        labels.pop(key, None)
    # A phone number beside a dialling code of another country would be sent as another number.
    for key, value in here.items():
        if key in fields and (wrong := await wrong_under(
                bindings[key][0], bindings[key][2], value, fields[key])):
            return RESULT_AWAITING_USER, f'Check the field "{labels[key]}": {wrong}.'
    if gate is not None and (
        markers(snap) != result.ready_markers
        or any(key in fields and not same_value(value, fields[key]) for key, value in here.items())
    ):
        return RESULT_AWAITING_USER, PAGE_CHANGED
    read_only = {key for key, (frame, _, _) in bindings.items() if _read_only(page, frame)}
    inventory = "; ".join(
        f"{key}: {label}{' (read-only)' if key in read_only else ''}"
        for key, label in labels.items()
    )

    async def unreadable_review(fields):
        note = "Some reviewed fields are no longer readable; check the open tab."
        if gate is not None:
            return RESULT_AWAITING_USER, note
        await _publish_review(
            job_id,
            clean(fields),
            await PlaywrightFormFiller._screenshot(page),
            clean(f"{_summary(result)} Fields: {inventory}. {note}"),
            on_review=on_review,
        )
        return RESULT_AWAITING_USER, note

    note = ""
    for _round in range(_MAX_REVIEW_ROUNDS):
        if gate is not None and _round:
            return RESULT_AWAITING_USER, note or PAGE_CHANGED
        reviewed = await observe(page)
        if gate is None:
            confirm_event.clear()
            await _publish_review(
                job_id,
                clean(fields),
                await PlaywrightFormFiller._screenshot(page),
                clean(f"{_summary(result)} Fields: {inventory}. {note}".strip()),
                on_review=on_review,
            )
            try:
                with owner_answers(page):
                    decided = await _wait_decision(confirm_event, cancel_event)
                if not decided:
                    return RESULT_CANCELLED, "Cancelled by user."
            except RuntimeError as exc:
                return RESULT_CANCELLED, str(exc)
        if await dialog_left_open(page):
            return RESULT_AWAITING_USER, DIALOG_OPEN
        patches = (on_get_patches(job_id) if on_get_patches and gate is None else None) or {}
        if patches:
            failed = []
            for key, value in patches.items():
                current = await observe(page)
                action = next(
                    (a for a in current["actions"] if a["kind"] == "fill" and _key(a) == key), None
                )
                if (
                    key in read_only
                    or action is None
                    or bindings.get(key) != _identity(current, action)
                ):
                    failed.append(key)
                    continue
                try:
                    await act(page, current, action, value)
                except Exception:
                    failed.append(key)
            fields = await _read_back(bindings)
            # A corrected phone number is judged like one that JobPilot typed.
            for key, value in patches.items():
                if key in fields and key in bindings and (wrong := await wrong_under(
                        bindings[key][0], bindings[key][2], value, fields[key])):
                    return RESULT_AWAITING_USER, f'Check the field "{labels[key]}": {wrong}.'
            failed.extend(k for k, v in patches.items() if fields.get(k) != v and k not in failed)
            note = (
                f"Corrections could not be applied: {', '.join(failed)}."
                if failed
                else "Corrections applied — review the result."
            )
            continue
        current = await _read_back(bindings)
        if set(current) != set(bindings):
            return await unreadable_review(current)
        if current != fields or not await fresh(page, reviewed):
            fields, note = current, "The page changed after your review — check it again."
            continue
        snap = await observe(page)
        action = next(
            (
                a
                for a in snap["actions"]
                if a["kind"] == "click" and _identity(snap, a) == submit_identity
            ),
            None,
        )
        if action is None:
            try:
                unsent = submit_identity == _identity(snap, submit) and await _still_unsent(
                    page, snap, submit, bindings, current
                )
            except Exception:
                unsent = False
            return RESULT_AWAITING_USER, (
                # Still there, so something covers it: a covered control is not listed.
                "The submit button is covered and could not be clicked; nothing was sent. "
                "Review and submit in the open tab."
                if unsent else "The submit control changed; review and submit in the open tab."
            )
        unreadable = []
        invalid = await _invalid_fields(snap, unreadable=unreadable)
        if unreadable:
            return await unreadable_review(
                {key: value for key, value in current.items() if bindings[key][0] not in unreadable}
            )
        if invalid:
            note = "Required or invalid fields remain — fix them before approving."
            continue
        changed = [
            p.name for p, digest in doc_hashes.items() if not p.exists() or sha256_file(p) != digest
        ]
        if changed:
            return (
                RESULT_FAILED,
                f"Attached document(s) changed after review: {', '.join(changed)}.",
            )
        if cancel_event.is_set():
            return RESULT_CANCELLED, "Cancelled by user."
        if gate is not None:
            # Whatever takes time comes first, so that the click follows the last look at once.
            await pace.read(page, snap.get("text", ""))
            if box := action.get("box"):
                await pace.move_mouse(page, box[0] + box[2] / 2, box[1] + box[3] / 2)
            if stopped := await gate():
                return RESULT_AWAITING_USER, f"JobPilot did not send this form: {stopped}."
            if cancel_event.is_set():  # He closed the request during the lines above.
                return RESULT_CANCELLED, "Cancelled by user."
            last = await read_page(page)
            if (
                last.closed or last.signature != result.page_signature
                or not await fresh(page, snap, action) or await _read_back(bindings) != current
            ):
                return RESULT_AWAITING_USER, PAGE_CHANGED
            if await _sent_meanwhile(result):
                return RESULT_NEEDS_VERIFICATION, MAY_BE_SENT
        status, message = await _submit(
            page, snap, action, bindings=bindings, reviewed=current, clean=clean, chain=chain,
            pressed=pressed,
        )
        if status is _NOT_SENT:
            fields, note = await _read_back(bindings), message
            if _round == _MAX_REVIEW_ROUNDS - 1:
                return RESULT_AWAITING_USER, (
                    "The submit button could not be clicked; nothing was sent. "
                    "Review and submit in the open tab."
                )
            continue
        return status, message
    return RESULT_FAILED, f"No stable approved state after {_MAX_REVIEW_ROUNDS} review rounds."


def _owner_message(result):
    if getattr(result, 'no_progress', 0) == MAX_IDLE_STEPS:
        result = copy.copy(result)
        halted, result.no_progress = result.no_progress, 0
        return (f'JobPilot stopped: {NO_PROGRESS} ({halted} steps in a row changed neither the '
                'page nor the form). ' + _owner_message(result))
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
    if report is not None and report.ready:
        return 'Review the open tab and submit manually when ready. ' + empty + _summary(result)
    reasons = []
    if report is not None and (result.clicked_submit or result.maybe_sent):
        reasons.append(('a button pressed earlier' if result.clicked_submit else 'the page')
                       + ' may already have sent the application: look for a confirmation or an e-mail before you send it')
    questions = [q['question'] for q in result.open_questions if not q.get('settled')]
    # Named here, not only by the report: it may be older than the field the page changed.
    checks = [check_this_field(name) for name in result.interrupted]
    if report is not None:
        if not report.filled:
            reasons.append('nothing was filled')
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
        reasons.append('nothing was filled')
    reasons.extend(checks)
    if questions:
        reasons.append('questions for you: ' + ', '.join(questions))
    if result.submit_action and (report is None or result.form_gone):
        reasons.append(f'press "{result.submit_action["label"]}"' + (
            f" ({result.press_why})"
            if getattr(result, "press_why", "") and result.stop == "submit_point" else ""))
    detail = '; '.join(reasons or ['check the remaining fields'])
    return 'Finish the form in the open tab: ' + detail + '. ' + empty + _summary(result)


def _put_in(result):
    """Whether the tab holds work of this run that the owner should finish, not start again."""
    return bool(result is not None and (
        result.typed or result.chosen or result.uploads or result.open_questions
        or result.interrupted))


async def _untouched(page, chain, result) -> bool:
    """Whether nobody has used this form since the first question about it.

    The owner can fill and send it in the tab while a model is being asked, and a page can look
    the same afterwards. JobPilot has pressed nothing here, so any press or submit is his.
    """
    if (chain is None or chain.seen is None or result is None or _put_in(result)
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


async def _mark_closed(match_id) -> None:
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


async def _save_request(request_id, outcome, state):
    if request_id is None:
        return
    result = state.get('result')
    status = ('ready' if result and result.report and result.report.ready else 'needs_owner') if (
        outcome.status == RESULT_AWAITING_USER
    ) else 'needs_owner' if outcome.status == RESULT_NEEDS_VERIFICATION else (
        'closed' if outcome.status in {RESULT_CONFIRMED, RESULT_CANCELLED} else 'failed')
    try:
        async with AsyncSessionLocal() as db:
            row = await db.get(PrepareRequest, request_id)
            if row is not None:
                row.status, row.reason = status, outcome.message
                row.model = result.model if result else None
                row.steps = result.steps if result else 0
                row.seconds = result.work_seconds if result else 0
                # All of them, each with its own "new": the screen folds the known ones.
                row.new_answers = [
                    {key: value for key, value in answer.items() if key != 'above'}
                    for answer in result.answers_used] if result else []
                closed = status == 'failed' and state.get('closed')
                row.target_id = None if closed else state.get('target_id')
                row.reached_hosts = sorted(state.get('reached') or ()) or None
                row.finished_at = naive_utc_now()
                await db.commit()
        if result:
            # What sending accepts counts only when JobPilot may have sent the form.
            await autopilot.note_accepted(request_id, [
                *result.account_terms, *result.accepted_terms,
                *([*result.accepted_by_sending, *result.kept_by_site] if outcome.status in {
                    RESULT_CONFIRMED, RESULT_NEEDS_VERIFICATION} else []),
            ])
    except Exception as exc:
        logger.warning('Could not save preparation: %s', type(exc).__name__)


async def _note_tab(page, state):
    """Keep the tab's identity from the start: after a crash it is the only way to find it."""
    if not state or state.get('wanted') is None:
        return
    try:
        session = await page.context.new_cdp_session(page)
        try:
            info = await session.send('Target.getTargetInfo')
        finally:
            await session.detach()
        state['target_id'] = info['targetInfo']['targetId']
        async with AsyncSessionLocal() as db:
            row = await db.get(PrepareRequest, state['wanted'])
            if row is not None:
                row.target_id = state['target_id']
                await db.commit()
    except Exception as exc:
        logger.warning('Could not save the tab: %s', type(exc).__name__)


async def _note_blocked(state):
    from backend.applier.prepare import note_blocked

    if state and state.get('wanted') is not None:
        try:
            await note_blocked(state['wanted'])
        except Exception as exc:
            logger.warning('Could not save the refusal of the site: %s', type(exc).__name__)


# Anyone who knows the topic can read a phone alert: it names no site, employer or button.
_ALERTS = {
    'login': ('Login needed', 'A form needs you to sign in. Open the JobPilot Chrome.'),
    'captcha': ('Captcha', 'A form asks for a CAPTCHA. Open the JobPilot Chrome.'),
    'advance': ('Your click is needed',
                'A form waits for you. Look at its tab in the JobPilot Chrome.'),
}


async def harness_apply(*, request_id: int | None = None, **kwargs) -> ApplicationResult | None:
    config = await load_form_config()
    if config.mode == 'off' and not settings.DECISION_MODEL_URL:
        return None
    local, models, state, note = None, [], {'wanted': request_id}, ''
    async with stay_awake('JobPilot is filling a form'):
        try:
            try:
                models, refused = usable_models(config)
                if refused:
                    note = f'The local model was not used: {refused}. '
            except ValueError as exc:
                outcome = ApplicationResult(
                    status=RESULT_FAILED, method=kwargs['mode'], message=str(exc))
            else:
                problem = ''
                if config.mode in {'local', 'auto'} and not refused:
                    local = models[0]
                    try:
                        if config.model not in await local.served_models():
                            problem = 'The configured model is not offered by the server'
                    except Exception as exc:
                        problem = re.sub(r'\b\w+://\S+|\b(?:\d{1,3}\.){3}\d{1,3}\S*',
                                         '[address]', str(exc)) or type(exc).__name__
                    if problem and config.mode == 'auto':
                        models = models[1:]
                        note = 'The local model was not used: ' + problem + '. '
                if problem and config.mode == 'local':
                    outcome = ApplicationResult(
                        status=RESULT_FAILED, method=kwargs['mode'],
                        message=f"{problem.rstrip('.')}. {LOCAL_ONLY_HINT}")
                else:
                    outcome = await _harness_apply(**kwargs, models=models, state=state)
                if note:
                    outcome.message = note + outcome.message
            await _save_request(request_id, outcome, state)
            return outcome
        except asyncio.CancelledError:
            # JobPilot is closing: the row must not say "filling" for ever.
            await asyncio.shield(_save_request(request_id, ApplicationResult(
                status=RESULT_FAILED, method=kwargs['mode'], message='interrupted'), state))
            raise
        finally:
            if local is not None:
                try:
                    await local._client.close()
                except Exception as exc:
                    logger.warning('Could not close form client: %s', type(exc).__name__)


async def _harness_apply(
    *,
    mode: ResultMethod,
    apply_url: str,
    job_id: int | None,
    applicant,
    cv_pdf: Path | None,
    letter_pdf: Path | None,
    confirm_event=None,
    cancel_event=None,
    on_review=None,
    on_get_patches=None,
    on_browser=None,
    models=(),
    state=None,
    unattended=False,
) -> ApplicationResult:
    """Always give the owner an outcome: no older form filler runs after this one."""
    from playwright.async_api import async_playwright

    from backend.applier.captcha_handler import site_profile_key
    from backend.browser.chrome import (
        AttachBlocked,
        dialog_note,
        hand_over,
        new_tab,
        open_context,
    )

    pw = context = page = client = None
    attached = keep_open = started = False
    result = None
    chain = None
    reached = set()
    if state is not None:
        state['reached'] = reached  # Saved with the request: mail of this system is its mail.

    def arrived(url):
        refuse_blocked_site(url)
        host = urlsplit(url).hostname
        if host:
            reached.add(host)

    async def known(question, options, fact, option):
        async with AsyncSessionLocal() as db:
            return await answers.is_known(db, question, options, fact, option)

    async def infer_answer(question, options):
        value = await infer(writing, question, options, cv_text=cv_text, facts=facts,
                            company=company)
        if value is None:
            return None
        async with AsyncSessionLocal() as db:
            return await answers.keep_inferred(db, question, value)

    account_flow = AccountFlow(password=None, email=applicant.email, company="")

    def signin_result(host, note="", so_far=None):
        return ApplicationResult(
            status=RESULT_AWAITING_USER,
            method=mode,
            next_action_url=account_flow.clean(page.url if page is not None else apply_url),
            message=account_flow.clean(
                f"{_warning(so_far)}Sign-in needed on {host}" + (f": {note}" if note else "")),
        )

    def dialog_result():
        # The owner's turn ended with the dialog still open: it may be the site's "Send?".
        assert page is not None
        return ApplicationResult(
            status=RESULT_NEEDS_VERIFICATION if result is None or result.clicked_submit
            or result.maybe_sent else RESULT_AWAITING_USER,
            method=mode,
            next_action_url=account_flow.clean(page.url),
            evidence="a dialog box was still open in the tab",
            message=f"{DIALOG_OPEN} {_warning(result)}".rstrip(),
        )

    try:
        refuse_blocked_site(apply_url)
        title, company, cv_text = await _job_context(job_id)
        request_id = state.get("wanted") if state else None
        auto, picked, cv_note = autopilot.Autopilot(), False, ""
        if request_id is not None:
            async with AsyncSessionLocal() as db:
                auto = await autopilot.load(db)
                row = await db.get(PrepareRequest, request_id)
                picked = bool(row and row.auto_picked)
                cv_note = str(getattr(row, "cv_note", "") or "") if row else ""
        # Only a form model names the fact behind each answer.
        unattended = unattended and auto.on and bool(models)
        # A new account accepts the terms of its site; without that permission the owner signs in.
        # The permission belongs to the Send level: at Prepare the owner signs in.
        # Signing in to an account on record accepts nothing, so the password is always there.
        new_accounts = not picked or auto.on and auto.accept_terms
        password = await accounts.job_site_password()
        if host := urlsplit(apply_url).hostname:
            reached.add(host)
        account_flow = AccountFlow(
            password=password, email=applicant.email, company=company,
            registry=accounts, mailbox=mailbox, new_accounts=new_accounts, hosts=reached,
        )
        chain = ModelChain(models, max_calls=settings.FORM_MODEL_CALLS,
                           clean=account_flow.clean) if models else None
        async with AsyncSessionLocal() as db:
            facts = await answers.load_facts(db, company=company)
            countries = await _job_countries(db, job_id)
        try:
            extra = json.loads(applicant.additional_answers_json or "{}")
        except (ValueError, TypeError):
            extra = {}
        extra = (
            {str(k): str(v) for k, v in extra.items() if v is not None}
            if isinstance(extra, dict)
            else {}
        )
        values = (
            applicant.full_name,
            applicant.email,
            applicant.phone,
            applicant.location,
            applicant.linkedin_url,
        )
        slots = profile_slots(*values, extra)
        writer = None
        context_for_text = await _writing_context(job_id)
        folder = attempt_folder(cv_pdf)
        await _note_attempt(folder, request_id)
        trace = StepTrace(
            _trace_sink(folder, request_id),
            clean=account_flow.clean,
            # The owner's name is in "Continue as ...": its parts are values too.
            private=[*values, *(applicant.full_name or "").split(), *extra.values(),
                     *(fact.value for fact in facts)],
        )
        if cv_pdf is not None:
            await trace.add("cv", "", cv_note or "attached as selected")
        # The same models as the form, in the same order: the local one first, then Claude.
        writing = WritingChain(
            models, clean=account_flow.clean,
            first=lambda: chain.position if chain else 0,
            allow=lambda: chain.count_call() if chain else True,
        )
        try:
            llm = None if chain else make_llm_client()
        except ValueError:
            pass  # Profile filling works without any writing model.
        else:

            async def writer(field):
                # A letter that goes along as a file may be longer than a typed text.
                as_file = bool(field.get("file"))
                prompt = writing_prompt(
                    letter_file=as_file,
                    question=field["label"],
                    page_text=field.get("page_text", ""),
                    title=title,
                    company=company,
                    cv_text=cv_text,
                    facts={fact.meaning: fact.value for fact in facts
                           if not experience.is_list(fact)} if chain else
                    {description: value for description, value in slots.values() if value},
                    **context_for_text,
                )
                setattr(writer, "model", "")
                try:
                    with usage.purpose("form text"):
                        if chain:
                            answer = (await writing.generate_text(
                                prompt, max_tokens=LETTER_TOKENS if as_file else TEXT_TOKENS,
                            ) or "").strip()
                        else:
                            answer = (await llm.generate_text(prompt) or "").strip()
                except Exception as exc:
                    if chain:
                        logger.warning('Form writer failed: %s', type(exc).__name__)
                        await trace.add("write", field["label"], "no model wrote")
                    else:
                        logger.warning("Writing model failed for field %r: %s", field["label"], exc)
                    return ""
                normalized = answer.casefold()
                if normalized in {"none", "", '""', "''"} or normalized.startswith(
                    ("i don't have", "i do not have", "i cannot", "je ne dispose pas", "as an ai")
                ):
                    answer = ""
                # The form takes no more: end on a sentence, not in a word. A letter file is
                # never cut: one that is too long gives no file.
                answer = answer if as_file else clip(answer, TEXT_CHARS)
                if chain:
                    used = writing.usage or (None, None)
                    setattr(writer, "model", writing.model if answer else "")
                    await trace.add(
                        "write", field["label"],
                        "written" if answer else "not written: the CV and profile do not answer it",
                        value_len=len(answer), model=writing.model,
                        prompt_tokens=used[0], answer_tokens=used[1],
                        model_s=round(writing.seconds, 2))
                return answer

            setattr(writer, "model", "")

        async def letter_file(text):
            """The written letter as a one-page PDF in the attempt's folder, beside the CV."""
            return await make_letter_file(
                text, folder=folder, full_name=applicant.full_name or "",
                email=applicant.email or "", phone=applicant.phone or "",
                city=applicant.location or "", company=company)

        profile_dir = (
            Path(settings.jobpilot_data_dir) / "browser_profiles" / site_profile_key(apply_url)
        )
        profile_dir.mkdir(parents=True, exist_ok=True)
        args = [
            "--no-first-run",
        ]
        args.append(
            "--disable-gpu" if platform.system() == "Windows" else "--disable-dev-shm-usage"
        )
        pw = await async_playwright().start()
        context, attached = await open_context(pw, profile_dir, args)
        page = await new_tab(context)
        site_policy.watch(page)  # before the first address: every page of this tab counts
        await _note_tab(page, state)
        response = await page.goto(apply_url, wait_until="domcontentloaded", timeout=20_000)
        if response is not None and response.status in {403, 429}:
            await _note_blocked(state)
        refuse_blocked_site(page.url)  # A redirect alone does not make its host a known one.
        await _follow_offsite_apply(page, arrived)
        # LinkedIn and Indeed keep their form behind the posting's own apply button.
        try:
            if await open_site_form(page, arrived):
                await trace.add("entry", "the site's apply button", "form opened")
        except HarnessBlocked:
            await trace.add("entry", "the site's apply button", "pressed, no form seen")
            await trace.flush()
            raise

        async def notify(kind, message):
            from backend.api.ws import manager
            from backend.api.ws_models import CaptchaDetected, LoginRequired, Status
            from backend.monitor.notify import notify_text

            if kind == "captcha":
                await _note_blocked(state)
            try:
                site = account_flow.clean(
                    urlsplit(page.url).hostname or site_profile_key(apply_url)
                )
                message = account_flow.clean(message)
                if kind == "captcha":
                    frame = CaptchaDetected(site=site, job_id=job_id, message=message)
                elif kind != "login":
                    # "Press Next yourself" is no sign-in: the screen shows the sentence itself.
                    frame = Status(message=message)
                else:
                    frame = LoginRequired(
                        site=site,
                        browser_window_title=account_flow.clean(await page.title()),
                    )
                await manager.broadcast(frame)
            except Exception as exc:
                logger.warning(
                    "Could not broadcast harness hand-off: %s", account_flow.clean(str(exc))
                )
            if settings.NTFY_URL:
                title, text = _ALERTS.get(kind, _ALERTS["captcha"])
                phone = handover.of(page)
                # The link goes to the owner's alert address only, never to a screen or a log.
                await notify_text(
                    title,
                    f"{text} Or do it from your phone: {phone.link}" if phone else text,
                    click=phone.link if phone else "",
                )

        documents = {
            kind: path
            for kind, path in (("cv", cv_pdf), ("letter", letter_pdf))
            if path is not None and path.is_file()
        }
        client = None if chain else _DecisionClient()

        def sent_result():
            return ApplicationResult(
                status=RESULT_NEEDS_VERIFICATION, method=mode, evidence=MAY_BE_SENT,
                message=f"{MAY_BE_SENT} Look at the open tab before applying again.",
                next_action_url=account_flow.clean(page.url))

        async def may_solve(draft, label) -> bool:
            """Whether every check before a send passes but the open CAPTCHA. On a copy: the
            same checks run once more after it."""
            probe = copy.copy(draft)
            for name, value in vars(draft).items():
                if isinstance(value, (list, dict, set)):
                    setattr(probe, name, copy.copy(value))
            if probe.submit_action is None and label:
                probe.submit_action = {"label": label, "full_label": label}
            if probe.submit_action is None or probe.interrupted or probe.no_progress or (
                    cancel_event is not None and cancel_event.is_set()):
                return False
            site = next((s for s in (site_of(page.url), site_of(apply_url)) if s in SITES), "")
            if await _left_to_owner(page, probe, facts, auto, company, title, site,
                                    [path.name for path in documents.values()]):
                return False
            return not await autopilot.before_click(
                request_id, written=bool(written(probe)), site_profile=bool(site),
                accepted=[*probe.accepted_terms, *probe.accepted_by_sending, *probe.kept_by_site],
                verified=auto.verify_forms, record=False)

        started = True
        result = await run_harness(
            page,
            goal=build_goal(title, company, *values),
            slots=slots,
            documents=documents,
            writer=writer,
            client=client,
            job_id=job_id,
            cancel_event=cancel_event,
            max_actions=settings.HARNESS_MAX_ACTIONS,
            notify=notify,
            account_flow=account_flow,
            chain=chain,
            facts=facts,
            known=known,
            infer=infer_answer if chain else None,
            cv_text=cv_text,
            may_type=lambda url: may_type_here(url, apply_url=apply_url, reached=reached),
            arrived=arrived,
            pause=human_pause,
            writer_failed_seconds=lambda: writing.failed_seconds,
            work_seconds=settings.FORM_WORK_SECONDS,
            unattended=unattended,
            accept_terms=auto.accept_terms,
            declare_notices=auto.declare_notices,
            verify_forms=auto.verify_forms,
            company=company,
            job_countries=countries,
            handoff_s=UNATTENDED_WAIT_S if unattended else None,
            may_solve=may_solve if unattended else None,
            open_phone=lambda tab, kind: handover.start(
                tab, kind, request_id=(state or {}).get("wanted")),
            trace=trace,
            letter_file=letter_file if writer is not None else None,
        )
        if await dialog_left_open(page):
            keep_open = True
            return dialog_result()
        if result.login_host:
            keep_open = True
            return signin_result(result.login_host, result.login_note, result)
        if result.stop == "already_received":
            evidence = (
                "page shows a confirmation after your click"
                if not result.clicked and result.clicked_submit
                else "page already shows a confirmation"
                if not result.clicked
                else "page shows a confirmation after a preparation click"
            )
            return ApplicationResult(
                status=RESULT_NEEDS_VERIFICATION,
                method=mode,
                evidence=evidence,
                message="Check the site before applying again.",
            )
        if result.owner_pressed or (
            result.clicked_submit or result.maybe_sent
        ) and result.form_gone:
            keep_open = True
            return ApplicationResult(
                status=RESULT_NEEDS_VERIFICATION,
                method=mode,
                evidence="the button was pressed and the page did not change"
                if result.owner_pressed else "the form is gone after a step that may have sent it",
                message=_warning(result)
                + "Submission cannot be ruled out. Look at the open tab before applying again.",
                next_action_url=account_flow.clean(page.url),
            )
        if cancel_event is not None and cancel_event.is_set():
            return ApplicationResult(
                status=RESULT_CANCELLED, method=mode, message="Cancelled by user."
            )
        if await _sent_meanwhile(result):
            keep_open = True
            return sent_result()
        for_owner = (
            mode == "assisted"
            or result.waiting_for
            or chain is not None and not (result.report and result.report.ready)
            or result.submit_action is None
            or result.interrupted  # The page changed a value: JobPilot does not send it.
            or result.no_progress  # The model never said the form was done: the owner looks.
        )
        if not for_owner and not unattended:
            async with AsyncSessionLocal() as db:
                for_owner = not await autopilot.may_press_send(db)
        site = next((s for s in (site_of(page.url), site_of(apply_url)) if s in SITES), "")
        reasons = [] if for_owner or not unattended else await _left_to_owner(
            page, result, facts, auto, company, title, site,
            [path.name for path in documents.values()])
        if for_owner or reasons:
            keep_open = True
            held = f"JobPilot did not send it by itself: {'; '.join(reasons)}. " if reasons else ""
            # A form that is the owner's anyway still tells what the model found wrong with it.
            held = held or _warning(result)
            return ApplicationResult(
                status=RESULT_AWAITING_USER,
                method=mode,
                next_action_url=account_flow.clean(page.url),
                message=account_flow.clean(
                    f"{held}{_owner_message(result)} {dialog_note(page)}".rstrip()
                ),
            )
        # The site's notice is accepted too: withdrawn permission holds the click.
        accepted = [*result.accepted_terms, *result.accepted_by_sending, *result.kept_by_site]
        texts = bool(written(result))

        async def gate():
            return await autopilot.before_click(
                request_id, accepted=accepted, written=texts, site_profile=bool(site),
                verified=auto.verify_forms)

        async def pressed():
            await autopilot.note_pressed(request_id)

        status, evidence = await _review(
            page,
            result,
            job_id=job_id,
            documents=list(documents.values()),
            confirm_event=confirm_event,
            cancel_event=cancel_event,
            on_review=on_review,
            on_get_patches=on_get_patches,
            clean=account_flow.clean,
            chain=chain,
            gate=gate if unattended else None,
            pressed=pressed if unattended else None,
        )
        if status == RESULT_AWAITING_USER and await _sent_meanwhile(result):
            keep_open = True
            return sent_result()
        evidence = f"{evidence} {dialog_note(page)}".rstrip()
        keep_open = status in {RESULT_AWAITING_USER, RESULT_NEEDS_VERIFICATION}
        return ApplicationResult(
            status=status,
            method=mode,
            evidence=account_flow.clean(evidence),
            # Nobody saw what was sent: the row says it.
            message=account_flow.clean(
                f"{evidence} {_summary(result)}" if unattended else evidence),
            next_action_url=account_flow.clean(page.url) if keep_open else "",
        )
    except AttachBlocked as exc:
        # The other tiers would use the same Chrome; only the owner can close the dialog.
        return ApplicationResult(status=RESULT_FAILED, method=mode, message=str(exc))
    except Exception as exc:
        partial = result = getattr(exc, "result", None) or result
        if started and page is not None and await dialog_left_open(page):
            keep_open = True
            return dialog_result()
        if (partial is not None and (partial.clicked_submit or partial.maybe_sent)) or (
            started and partial is None
        ):
            left = page if page is not None and not page.is_closed() else None
            keep_open = left is not None  # the owner looks there
            waiting = _owner_message(partial) if partial is not None and partial.waiting_for else ""
            reason = " ".join(account_flow.clean(_plain(exc)).split())[:300]
            return ApplicationResult(
                status=RESULT_NEEDS_VERIFICATION,
                method=mode,
                evidence=account_flow.clean(f"Harness interrupted: {exc}")[:300],
                message="Submission cannot be ruled out — check the site before applying again. "
                + ("The tab stays open. " if keep_open else "")
                + account_flow.clean(f"JobPilot stopped: {reason.rstrip('.')}. "
                                     f"{_warning(partial)}{waiting}").strip(),
                next_action_url=account_flow.clean(left.url) if left is not None else "",
            )
        if cancel_event is not None and cancel_event.is_set():
            return ApplicationResult(
                status=RESULT_CANCELLED, method=mode, message="Cancelled by user."
            )
        if isinstance(exc, PostingClosed) and not _put_in(partial):
            await _mark_closed(job_id)
            return ApplicationResult(
                status=RESULT_FAILED, method=mode, next_action_url=apply_url,
                evidence=POSTING_CLOSED,
                message=account_flow.clean(
                    "The employer's page says that this job is no longer open: "
                    f"\"{exc.sentence[:200]}\" Nothing was sent, and the job leaves your lists."),
            )
        host = getattr(partial, "login_host", "")
        if not host and page is not None and not page.is_closed():
            try:
                if await account_flow.detect(page):
                    host = site_host(page.url)
            except Exception:
                pass
        if host:
            keep_open = True
            return signin_result(host, getattr(partial, "login_note", ""), partial)
        if partial is not None and partial.waiting_for:
            keep_open = True
            return ApplicationResult(status=RESULT_AWAITING_USER, method=mode,
                                     next_action_url=account_flow.clean(page.url),
                                     message=account_flow.clean(
                                         f'{exc} {_warning(partial)}{_owner_message(partial)}'))
        reason = " ".join(account_flow.clean(_plain(exc)).split())[:300]
        logger.warning("Harness stopped before a possible submit: %s",
                       type(exc).__name__ if chain else reason)
        # What is filled stays there for the owner. A form that JobPilot started by itself and
        # that nobody touched is closed, so that it can be tried again.
        keep_open = started and not (
            (unattended or picked) and await _untouched(page, chain, partial))
        if started and page is not None and not page.is_closed() and _put_in(partial):
            return ApplicationResult(
                status=RESULT_AWAITING_USER, method=mode,
                next_action_url=account_flow.clean(page.url),
                message=account_flow.clean(
                    f"JobPilot stopped before anything was sent: {reason.rstrip('.')}. "
                    f"{_warning(partial)}{_owner_message(partial)}"),
            )
        return ApplicationResult(
            status=RESULT_FAILED, method=mode, next_action_url=apply_url,
            message=str(exc) if isinstance(exc, BlockedSite) else (
                f"The form model stopped before anything was sent: {reason.rstrip('.')}. "
                + _warning(partial)
                + ("The tab stays open. " if keep_open and page and not page.is_closed() else "")
                + "Try again or complete the application at the link."
            ),
        )
    finally:
        if result is not None and result.send_watch is not None:
            result.send_watch.stop()
        if state is not None:
            state['result'] = result
        if result is not None and job_id is not None:
            try:
                async with AsyncSessionLocal() as db:
                    await answers.save_open(db, job_id, [
                        {**q, 'question': saved_question(q)}
                        for q in result.open_questions if not q.get('settled')])
            except Exception as exc:
                logger.warning('Could not save open questions: %s', type(exc).__name__)
        if client is not None:
            try:
                await client.aclose()
            except Exception:
                pass
        if keep_open and page is not None:
            hand_over(page)
        if context is not None and not keep_open:
            try:
                # A tab that the owner closed proves nothing: he may have sent the form.
                ours = page is not None and not page.is_closed()
                if not attached:
                    await context.close()
                elif page is not None:
                    await page.close()
                if state is not None and ours:
                    state['closed'] = True
            except Exception:
                pass
        if pw is not None:
            if keep_open and not attached:
                _OPEN_BROWSERS.append((pw, context, page))
                if state and state.get('target_id'):
                    OWN_TABS[state['target_id']] = page
            else:
                try:
                    await pw.stop()
                except Exception:
                    pass
