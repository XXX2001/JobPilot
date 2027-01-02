"""Observe, choose, and execute bounded application steps up to owner review.

Adapted from browser-use/jev-ultrafast, jev_ultrafast/agent.py (MIT License).
https://github.com/browser-use/jev-ultrafast
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import random
import re
import sys
import time
from collections import Counter
from collections.abc import Awaitable, Callable, Collection, Mapping
from contextlib import asynccontextmanager, contextmanager, suppress
from dataclasses import dataclass, field, replace
from dataclasses import fields as dataclass_fields
from pathlib import Path
from typing import Literal, cast
from urllib.parse import urlsplit

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import FileChooser, Frame, Page, Request

from backend.applier import experience, persona, site_policy, verification
from backend.applier.captcha_handler import try_solver
from backend.applier.handover import Handover
from backend.browser.chrome import owner_answers
from backend.latex.letter_file import LetterError, LetterFile

from . import pace, picks
from .account_flow import (
    OPT_IN_WORDS,
    SIGNIN_WORDS,
    SIGNUP_WORDS,
    VERIFY_WORDS,
    AccountError,
    AccountFlow,
    AccountHandoff,
    AccountPage,
    _account_page,
    _writable_frames,
    account_allowed,
    account_control,
    google_click,
    google_host,
    opt_in_click,
    site_host,
    why_no_account,
)
from .controls import (
    ADVANCE_WORD,
    ALL_REQUIRED,
    APPLICATION,
    APPLY,
    ASIDE,
    AUTOFILL,
    BY_HAND,
    CHOICE_ROLES,
    CLEAR_SEND,
    CLOSE,
    CLOSE_BOX,
    CLOSE_CHAT,
    CONSENT,
    COOKIE_ACCEPT,
    COUNTER,
    CV,
    EXAMPLE,
    FILE_ENTRY,
    FILE_LIST,
    FINISHED,
    HELD,
    INTEREST,
    LATER,
    LETTER,
    MARKS_OPTIONAL,
    MAILBOX,
    NAMED_HERE,
    PARTNER,
    PARTNER_FILE,
    NO_STEP,
    NON_SUBMIT_ROLES,
    NOT,
    NOTES,
    ONLY_REQUIRED,
    OPTION_SHOWN,
    PAGE_MARK,
    PLACEHOLDER,
    READ_MORE,
    REVEAL_UPLOAD,
    SEARCH_FIELD,
    SHOW,
    STORED_FILES,
    STORED_PROFILE,
    STRICT_SUBMIT,
    SURVEY,
    TOOK_FILE,
    UNFOLDS,
    UPLOAD,
    UPLOAD_BUTTON,
    UPLOAD_FAILED,
    UPLOAD_LINES,
    UNDER_WAY,
    lines_naming,
    UPLOAD_TARGET,
    WRONG_VALUE,
    about_cookies,
    advance_only,
    append_once,
    as_button,
    captcha_open,
    check_this_field,
    click_labels,
    document_for,
    entries_named,
    given_value,
    goes_on,
    good_news,
    letter_alone,
    link_words,
    markers,
    matches_words,
    name_of,
    on_node,
    target_of,
    typed_and_shown,
    value_kept,
)
from .entry_guard import EntryGuard
from .execute import (
    ChoiceRefused,
    InputInterrupted,
    StalePage,
    act,
    attach,
    enter_text,
    kept_in_front,
    note_work,
)
from .form_model import (
    CallLimit,
    Fact,
    FormModelError,
    ModelChain,
    Step,
    _answers,
    _group,
    _normal,
    _option_text,
    _owner_control,
    _question,
    control_key,
    declares_by_pressing,
    declines_disclosure,
    guesses_title,
    leaves_a_choice,
    owner_only,
    in_cookie_layer,
    plain_identity,
    refusal_rank,
    refused_lines,
    refuses,
    sends_by_assent,
    statement,
    supports,
    supports_box,
    ticks_all,
    withholds,
    yes_no,
)
from .marks import black_out, draw_marks
from .outcome import (
    Answer,
    Doubt,
    HarnessBlocked,
    HarnessResult,
    HarnessStuck,
    OpenQuestion,
    PageBefore,
    PostingClosed,
    ReadyReport,
    SendWatch,
    Stop,
    open_question,
    was_pressed,
    watch_press,
    used_since,
)
from .page_types import (
    Action,
    Control,
    Identity,
    Key,
    PageButton,
    PastStep,
    Reading,
    Refused,
    Snapshot,
    Target,
    Upload,
    UploadTarget,
    as_click,
    controls,
    frame_state,
    identity_of,
    with_actions,
)
from .phone import (
    UNCHOSEN,
    Number,
    abroad,
    asks_country,
    choose_country,
    choose_in_box,
    code_beside,
    component,
    fits,
    is_number,
    national,
    no_country,
    selected_country,
    wrong_country,
    wrong_under,
)
from .ready import LIST_VALUE, check_ready, on_show
from .send_guard import (
    StepPlace,
    another_step_follows,
    field_keys,
    moved_on,
    step_changed,
    step_evidence,
    step_place,
    watch_step,
)
from .snapshot import ADVANCE_PATTERN, SUBMIT_PATTERN, fresh, match_option, observe
from .stranger import MARK, PRESSABLE, Here, here
from .trace import StepTrace
from .unattended import (
    ADS,
    account_asks_more,
    comes_with_applying,
    dialog_open,
    for_the_site,
    hides_more,
    kept_words,
    names_outside_lists,
    of_two_sites,
    only_affirms,
    optional_offer,
    page_texts,
    proven,
    read_step,
    required_terms,
    same_value,
    stands_in_the_ad,
    step_lines,
    ticked_offer,
    titles_above,
)
from .writing import TEXT_CHARS, Text, TextWanted

logger = logging.getLogger(__name__)
#: How long a page that could not be read gets to load before it is read once more.
_READ_AGAIN_MS = 5_000
_POLL_SECONDS = 5
MAX_COMPLETION_SCROLLS = 20
#: A page that changes or stops what is typed into this many fields of a form is the owner's.
MAX_INTERRUPTED_FIELDS = 3
#: Steps in a row that change neither the page nor what JobPilot holds, before the owner gets it.
MAX_IDLE_STEPS = 4
_ACCOUNT_GOAL = (
    "Complete this isolated account form to {}. Password and verification inputs are handled by "
    "code. Fill the other profile fields, then click the sign-in, create-account or verify-code "
    "control. Leave marketing, newsletter and job alert opt-ins unticked. After leaving this "
    "account form, resume the application goal: ")
NO_PROGRESS = "no progress"
LAST_STEP = "the page shows no step after it"
HANDOFF_TIMEOUT_S = 600
_LAST_READ_S = 10
_LINK_ENDED_POLLS = 4  # reads of the page after a phone link has ended
_ADVANCE_WAIT_S = 10
_ADVANCE_POLL_S = 0.1
#: How long the page gets to show a file that went in through its upload button.
_UPLOAD_SHOWN_S = 8.0
_SAME_FILE_MAX = 10  # how often a form gets the same document, whatever its pages do
MAX_UNFOLDS = 3
_UNFOLD_WAIT_S = 0.3  # for a request that a script sends a moment after the press
# How long a form may take to appear after the press of its button: 16 looks, half a second each.
_ENTRY_LOOKS, _ENTRY_WAIT_S = 16, 0.5
# Whether pressing it reads an address that holds what stands in the fields of its form: the
# guard lets reads pass.
_CARRIES = r"""const f=e.form;
    if (!f || e.type==='button' || (e.getAttribute('formmethod') || f.method).toLowerCase()!=='get') return false;
    return [...f.elements].some(a=>a.name && a!==e && !a.disabled && !['hidden','submit','button'].includes(a.type) &&
        (['checkbox','radio'].includes(a.type) ? a.checked : String(a.value||'').trim()));"""
# A press on this button sends its form with a POST.
_POSTS = """return !!e.form && e.type==='submit' &&
    (e.getAttribute('formmethod') || e.form.method).toLowerCase()==='post';"""
# Visible POST buttons and, after refusing a banner, ordinary Apply links and buttons.
# place, name, and whether it is below the screen. Another job has a link of its own.
_ENTRIES = r"""(all, afterBanner) => {
    const other=/similar|similaire|\bautres? (?:offre|poste|emploi|job)|\bother (?:job|position|opening|role)|related|recomm[ae]nd|ähnlich|weitere (?:stellen|jobs)/i;
    const heading=[...document.querySelectorAll('h1,h2,h3,h4,h5,h6,[role=heading]')].find(
        h=>h.checkVisibility() && other.test(h.textContent));
    return all.flatMap((e,i)=>!e.checkVisibility() || e.matches(':disabled') ||
        !(e=>{""" + _POSTS + r"""})(e) && !(afterBanner && /^(?:apply|postuler|bewerben|candidater)\b/i.test(
            (e.innerText || e.value || e.getAttribute('aria-label') || '').trim())) ||
        heading && heading.compareDocumentPosition(e) & Node.DOCUMENT_POSITION_FOLLOWING ? [] :
        [[i, (e.innerText || e.value || e.getAttribute('aria-label') || '').trim(), e.getBoundingClientRect().bottom > innerHeight]]);
}"""
MAX_ENTRIES = 2  # a page that changes its address at each press is not pressed for ever
CLOSES_NOTICE = re.compile(r"close|dismiss|fermer|schlie(?:\u00df|ss)en|[\u00d7\u2715x]", re.I)
_MAY_HAVE_SENT = "The page may have sent the application while JobPilot filled it in"


def build_goal(
    job_title: str,
    company: str,
    full_name: str,
    email: str,
    phone: str,
    location: str,
    linkedin_url: str,
) -> str:
    linkedin = f", LinkedIn {linkedin_url}" if linkedin_url else ""
    return (
        f"Fill in this job application for {job_title} at {company} as {full_name}, "
        f"email {email}, phone {phone}, location {location}{linkedin}. "
        "Attach the CV when asked. Do not submit the application: "
        "when every field you can fill is filled, choose DONE."
    )


async def _close_quietly(tab: Page) -> None:
    try:
        await tab.close()
    except PlaywrightError:
        pass  # It is closed already.


def human_pause(changed: bool) -> float:
    """People do not act at a fixed pace; the pause also lets a new page finish loading."""
    median = 4 if changed else 1.4
    return min(3 * median, max(0.4 * median, random.lognormvariate(0, 0.45) * median))


_CAPTCHA_TRY_S = 150  # the one automated try, all its rounds together
_CAPTCHA_SETTLE_S = 2.0  # a script of the widget may send the form just after the answer

#: What the page showed before a step: its step bar, and the address and text of each frame.
type Baseline = tuple[tuple[str, Frame, StepPlace], dict[Frame, tuple[str, str | None]]]


@dataclass(frozen=True, kw_only=True)
class Setup:
    """What a run is given: the applicant, the documents, and what it may do by itself."""

    chain: ModelChain
    account_flow: AccountFlow
    goal: str = ""
    job_id: int | None = None
    company: str = ""
    cv_text: str = ""
    ad: str = ""  # the text of the posting
    job_countries: frozenset[str] = frozenset()
    #: Grows during the run: the send check proves an answer by the same facts.
    facts: list[Fact] = field(default_factory=list[Fact])
    #: The caller's own dictionary: a letter that JobPilot writes is added to it.
    documents: dict[str, Path] = field(default_factory=dict[str, Path])
    may_type: Callable[[str], bool] = lambda url: True
    writer: Callable[[TextWanted], Awaitable[Text]] | None = None
    writer_failed_seconds: Callable[[], float] = lambda: 0
    #: Typesets a written letter (its text) to a file: an object with `path` and `text`.
    letter_file: Callable[[str], Awaitable[LetterFile]] | None = None
    #: Whether the owner approved an answer before (question, options, fact, value).
    known: Callable[[str, list[str], Fact, str], Awaitable[bool]] | None = None
    #: Answers a question from the papers, after a second look; None leaves it to the owner.
    infer: Callable[[str, list[str], str | None], Awaitable[Fact | None]] | None = None
    #: Whether nothing but the CAPTCHA keeps the form from being sent; *label*: a button that waits.
    may_solve: Callable[[HarnessResult, str], Awaitable[bool]] | None = None
    notify: Callable[[str, str], Awaitable[None]] | None = None
    arrived: Callable[[str], None] | None = None
    #: Where a button of the job page (page, mark) leads a visitor who is signed in
    #: nowhere, or ""; None when no search found the job.
    stranger: Callable[[Here, str], Awaitable[str]] | None = None
    #: Makes the phone link of a wait (page, kind); None when the owner has it switched off.
    open_phone: Callable[[Page, str], Awaitable[Handover | None]] | None = None
    pause: Callable[[bool], float] | None = None
    trace: StepTrace | None = None
    cancel_event: asyncio.Event | None = None
    max_actions: int = 60
    work_seconds: float = 300
    handoff_s: float | None = None
    unattended: bool = False  # nobody reviews this form
    #: JobPilot chose this job itself: nobody presses or answers anything in the tab either.
    alone: bool = False
    accept_terms: bool = False
    #: The Full level ticks a box that only declares having read a notice or the terms.
    declare_notices: bool = False
    #: The Full level verifies each form and holds any on which one step raised a concern.
    verify_forms: bool = False


@dataclass(frozen=True)
class Attached:
    """What JobPilot knows of an input for files that is done with."""

    kind: str = ""  # "" for one that JobPilot leaves alone: it sends the form with the file
    file: str = ""
    lines: tuple[str, ...] = ()  # what the page said beside it before the file went in
    named: tuple[str, ...] = ()  # the lines that named the file before


@dataclass
class Asked:
    """How many fields of a step asked for one document, and how many got it.

    A page may draw its inputs anew after each file, or load itself again: the inputs are
    others then, the number of fields is the same.
    """

    step: int
    fields: int
    last: Attached
    given: int = 0
    repeated: bool = False
    inputs: set[Identity] = field(default_factory=set[Identity])
    names: set[str] = field(default_factory=set[str])
    served: set[str] = field(default_factory=set[str])  # the names of those that got it


def field_name(upload: Upload) -> str:
    """Its own name, without what a page counts in it: "CV (1 of 20 files)"."""
    return re.sub(r"\d+", "#", upload["own"])


@dataclass
class _Run:
    page: Page
    setup: Setup
    account: AccountPage | None = None
    result: HarnessResult = field(
        default_factory=lambda: HarnessResult("ready", None, {}, [], [], [], 0)
    )
    history: list[PastStep] = field(default_factory=list[PastStep])
    page_kind: str = ""  # what the model called the page at its last step
    previous: str | None = None  # the page before the last step, until the next look measures it
    unchanged: int = 0  # steps in a row that left what is on the screen as it was
    excluded: set[Identity] = field(default_factory=set[Identity])
    skipped_clicks: set[Identity] = field(default_factory=set[Identity])
    unfolded: set[Identity] = field(default_factory=set[Identity])  # "Read more" pressed on a page without a form
    completion_scrolls: int = 0
    attached: dict[Identity, Attached] = field(default_factory=dict[Identity, Attached])
    asked: dict[str, Asked] = field(default_factory=dict[str, Asked])  # by document
    form_step: int = 0  # how many steps of the form are behind us
    given_files: Counter[str] = field(default_factory=Counter[str])  # how often each went in
    choosers: list[asyncio.Task[None]] = field(default_factory=list[asyncio.Task[None]])
    #: Upload buttons that JobPilot pressed itself, and the names of the files that went in.
    late_chooser: bool = False  # an upload button was pressed and no chooser came in time
    pressed_uploads: set[Identity] = field(default_factory=set[Identity])
    revealed_uploads: list[str] = field(default_factory=list[str])
    #: Addresses of "Apply" links that were opened instead of pressed.
    followed: set[str] = field(default_factory=set[str])
    #: "Apply" buttons of a page without a form that were pressed once, with sending cut off.
    entries: set[tuple[str, str]] = field(default_factory=set[tuple[str, str]])
    shown_entries: set[str] = field(default_factory=set[str])  # addresses, see `show_entry`
    strangers: set[tuple[str, str]] = field(default_factory=set[tuple[str, str]])  # pressed in another browser
    led: str = ""  # the page that such a press led to
    guard: EntryGuard | None = None  # refuses what such a press would send
    after_banner: tuple[str, object] | None = None
    choice_beside: bool = False  # the cookie notice just read offers more than to accept it
    refusals: list[Identity] = field(default_factory=list[Identity])  # pressed on notices over the page
    own_files: set[str] = field(default_factory=set[str])
    # The sets of choices that an upload of JobPilot went to: the first list that is settled
    # after an upload. A list of another set that shows the same name later is another list.
    own_lists: set[tuple[Frame, object]] = field(default_factory=set[tuple[Frame, object]])
    await_list: bool = False
    own_chosen: bool = False  # a file that JobPilot uploaded is a chosen one, at the last look
    # The list of stored files as it stood when JobPilot pressed the upload button: its
    # choices, and the names of those that the site had chosen.
    listed_at_upload: set[Identity] = field(default_factory=set[Identity])
    # Where a stored file was seen chosen out of sight: by name, the choices that showed it.
    unlisted_at: dict[str, set[Identity]] = field(default_factory=dict[str, set[Identity]])
    clicked_toggles: set[Identity] = field(default_factory=set[Identity])
    chats_closed: set[str] = field(default_factory=set[str])  # addresses, see `close_chat`
    unticked: set[Identity] = field(default_factory=set[Identity])  # the offers that came ticked and were unticked
    shown_offers: set[Identity] = field(default_factory=set[Identity])  # brought into view to be unticked
    accepted: dict[Identity, tuple[object, ...]] = field(default_factory=dict[Identity, tuple[object, ...]])  # what an accepted box said, see `box_says`
    accepted_once: set[tuple[object, ...]] = field(default_factory=set[tuple[object, ...]])  # the boxes pressed, by what they say
    popups: list[tuple[Page, float]] = field(default_factory=list[tuple[Page, float]])  # (tab, when) for every tab this page opened
    watching_popups: bool = False
    pressed_when: float = 0  # when JobPilot last pressed a control of the form model's choice
    chose_field: bool = False
    chooser_document: str | None = "cv"
    upload_press: bool = False  # the open chooser is the answer to `upload_by_button`'s press
    timeout: asyncio.Timeout | None = None
    skipped: set[str] = field(default_factory=set[str])
    # The phone fields whose country JobPilot chose once: a page that puts its own back is
    # not asked again.
    pending_codes: dict[Identity, tuple[Number, str, OpenQuestion]] = field(
        default_factory=dict[Identity, tuple[Number, str, OpenQuestion]])
    reviewing: tuple[PageBefore, float] | None = None
    countries_chosen: set[str] = field(default_factory=set[str])
    #: Search boxes whose list JobPilot opened once: the second time they are the owner's.
    searched: set[Identity] = field(default_factory=set[Identity])
    #: Empty required fields that were brought into view once, before a step was left.
    revealed: set[Identity] = field(default_factory=set[Identity])
    #: The fields that the page refused when the step was to be left, with what they held then.
    refused: dict[Identity, object] = field(default_factory=dict[Identity, object])
    corrected: bool = False  # the fields that the page refused were given back to the model once
    questions: dict[Key, tuple[Snapshot, Control, OpenQuestion]] = field(default_factory=dict[Key, tuple[Snapshot, Control, OpenQuestion]])
    answers: dict[Key, tuple[int, str | None]] = field(default_factory=dict[Key, tuple[int, str | None]])
    blocking: list[OpenQuestion] = field(default_factory=list[OpenQuestion])  # required questions the owner answers first
    to_check: list[OpenQuestion] = field(default_factory=list[OpenQuestion])  # fields the page changed: the owner presses on
    models: list[str] = field(default_factory=list[str])
    inferred: set[Key] = field(default_factory=set[Key])  # questions that were given to it once
    entered: tuple[Snapshot, Control | Upload, str, str | None] | None = None  # the page just before the last value JobPilot gave
    cities: set[Identity] = field(default_factory=set[Identity])
    read_back: dict[Identity, tuple[str, str, str]] = field(default_factory=dict[Identity, tuple[str, str, str]])
    filled_fields: set[Key] = field(default_factory=set[Key])
    answer_nodes: dict[Key, Identity] = field(default_factory=dict[Key, Identity])
    site_values: dict[Identity, tuple[str, bool]] = field(default_factory=dict[Identity, tuple[str, bool]])
    ready_fields: dict[Identity, tuple[Snapshot, Reading, bool]] = field(default_factory=dict[Identity, tuple[Snapshot, Reading, bool]])
    ready_snapshot: Snapshot | None = None
    problems: list[Identity] = field(default_factory=list[Identity])
    asked_empty: set[Key] = field(default_factory=set[Key])  # questions whose field was empty when asked
    passed: set[Identity] = field(default_factory=set[Identity])  # values given on a step that is behind us
    account_fields: dict[Identity, str] = field(default_factory=dict[Identity, str])  # typed on an account page
    last_problems: frozenset[Identity] | None = None
    tried_buttons: set[Identity] = field(default_factory=set[Identity])
    statements: set[Key] = field(default_factory=set[Key])  # groups of boxes that are separate questions
    going_on: bool = False  # this part is done: press its button instead of asking the model
    notes: dict[Identity, set[str]] = field(default_factory=dict[Identity, set[str]])  # texts beside a field before its value went in
    uploaded_at: float = 0
    arrival_host: str | None = None
    paused_step: int = -1
    last_page: tuple[object, ...] | None = None
    advance_pause: bool = False
    started_at: float = field(default_factory=time.monotonic)
    off_seconds: float = 0
    off_depth: int = 0
    captcha_tried: bool = False
    phone: Handover | None = None  # the link of the wait that is going on
    left_optional: dict[Key, str] = field(default_factory=dict[Key, str])  # optional empty fields no fact answers
    text_model: str = ""  # the model that wrote the last text, when the writer says it
    idle: int = 0  # steps in a row that changed neither the page nor what JobPilot holds
    halted: bool = False  # stopped for no progress: code ends the form without the model
    deepest: dict[int, float] = field(default_factory=dict[int, float])  # how far down each frame has been scrolled
    seen: set[Identity] = field(default_factory=set[Identity])  # every control that an observation has shown
    mark: tuple[object, ...] | None = None  # the page and the run as the last step left them
    acted: bool = False  # a step was chosen since the mark was taken
    wrote_letter: bool = False  # the letter document is one that JobPilot wrote on this form
    letter_refused: str = ""  # why JobPilot wrote no letter file; it is tried once on a form
    last_step: Step | None = None  # the model's answer behind the step being noted
    pause_seconds: float = 0  # pauses of a person's pace since the last noted step
    pace_mark: float = 0

    async def may_enter(self, frame: Frame):
        """What precedes every value that code puts into the page."""
        if await self.setup.account_flow.detect(self.page) is None:
            self.setup.account_flow.application_started = True
        self.allow_input(frame)

    def allow_input(self, frame: Frame):
        self.note_arrival()
        self.open_guard()
        self.arrival_host = None
        while frame.parent_frame is not None and frame.url in {"about:blank", "about:srcdoc"}:
            frame = frame.parent_frame
        if not self.setup.may_type(frame.url):
            host = site_host(frame.url) or frame.url
            self.result.waiting_for = "permission"
            raise HarnessBlocked(f"Owner permission is needed before entering data on {host}.")

    async def note_dialog(self):
        """Note that a modal dialog stands open on a page that is read by its dialog."""
        if not self.result.site_rules and await dialog_open(self.page):
            self.result.site_rules = True

    async def note_site(self):
        """Note at every look whether the page is of a job site read live alone."""
        if not self.result.other_site and (
                site_policy.stood_elsewhere(self.page) or await of_two_sites(self.page)):
            self.result.other_site = True

    async def titles(self, frame: Frame, node: int):
        """The titles above a field; with a dialog open they are those of the dialog alone."""
        found = await titles_above(frame, node)
        await self.note_dialog()
        return found

    async def note_above(self, entry: Answer, frame: Frame, node: int):
        """Keep the titles above an answer that nobody will review."""
        if self.setup.unattended:
            try:
                # A duty of the job that stands over the first field names nobody.
                above = await self.titles(frame, node)
                entry["above"] = {where: [line for line in lines if not stands_in_the_ad(
                    line, self.setup.ad)] for where, lines in above.items()}
            except PlaywrightError:
                # The choice opened another page: what stood above it is not known.
                entry["above"] = {"inside": ["unknown"]}

    def add_persona_facts(self, snap: Snapshot):
        """A fact for each usual question on the page that the stored answers settle."""
        asked: dict[Key, tuple[str, list[str] | None, str]] = {}
        for action in controls(snap):
            question, label = _question(action), action.get("full_label") or ""
            choice = action.get("role") in {"radio", "option", "menuitemradio"} or (
                action.get("role") == "button" and yes_no(label))
            if action["kind"] in {"fill", "select"}:
                # Under "May you work here?" a field "If not, explain" asks something else.
                if question and label and label != action.get("role") and (
                        _normal(label) != _normal(question)):
                    continue
                question = question or label
            elif not choice or not question:
                continue
            _, options, _ = asked.setdefault(self.question_key(snap, action), (
                question, None if action["kind"] == "fill" else [],
                f"{label} {action.get('full_nearby') or action.get('nearby', '')}"))
            if options is None:
                continue
            if action["kind"] == "select" and not options:
                options.append(action.get("current_value", ""))  # it is not offered again
            options.append(_option_text(action) if action["kind"] == "select" else label)
        for question, options, around in asked.values():
            fact = persona.answer(question, self.setup.facts, options, around=around,
                                  countries=self.setup.job_countries)
            if fact:
                self.setup.facts.append(fact)

    async def observation(self):
        ADS[self.page] = self.setup.ad
        snap = await observe(self.page, values=[f.value for f in self.setup.facts],
                             lists=self.account is None)
        await self.note_site()
        if self.account is None:
            # Into the list of the caller: the send check proves the answer by the same fact.
            for action in controls(snap):
                fact = action["kind"] == "fill" and experience.answer(
                    _question(action) or action.get("full_label", ""), self.setup.facts, self.setup.cv_text)
                if fact and all(f.id != fact.id for f in self.setup.facts):
                    self.setup.facts.append(fact)
            self.add_persona_facts(snap)
        # What the page reader itself narrowed: the page may be another one by now.
        if any(state and state.get("narrowed") for state in snap["frames"]):
            self.result.site_rules = True
        await self.note_dialog()
        # Neither the challenge nor its text box is a fact question.
        for index, frame in enumerate(snap['_frame_refs']):
            if snap['frames'][index] is None:
                continue
            try:
                nodes = await frame.evaluate(r"""() => {
                    const c=window.__jobpilotHarness;
                    return [...c.nodes].filter(([node,e])=>e.isConnected && (
                        /recaptcha|hcaptcha|turnstile|arkoselabs|funcaptcha|geetest/i
                        .test(location.href) ||
                        c.closest(e,'.g-recaptcha,.h-captcha,.cf-turnstile') ||
                        new RegExp("captcha|characters you see|caractères de l['’]image|" +
                            "recopiez le code|Zeichen im Bild", 'i')
                        .test([e.name,e.id,e.ariaLabel,
                            ...[...(e.labels||[])].map(l=>l.innerText)].join(' '))
                    )).map(([node])=>node);
                }""")
            except PlaywrightError:
                continue  # It is loading another page; the freshness checks see that.
            for node in nodes:
                identity = identity_of(snap, {'frame': index, 'node': node})
                self.excluded.add(identity)
                self.skipped_clicks.add(identity)
        # The switches of a cookie notice are no questions of the form, for nobody.
        for action in controls(snap):
            if (action.get("role") in CHOICE_ROLES and not action.get("required")
                    and in_cookie_layer(action)):
                self.excluded.add(identity_of(snap, action))
                self.skipped_clicks.add(identity_of(snap, action))
        self.keep_redrawn(snap)
        await self.keep_own_files(snap)
        # A text field is listed twice: to type in, and to open.
        texts = {identity_of(snap, a) for a in controls(snap) if a['kind'] == 'fill'}
        for action in controls(snap):
            if not action.get('prefilled') or action.get('box') in snap['private_boxes']:
                continue
            if self.account is not None:
                continue  # A sign-up page: its terms are kept apart, and it sends no application.
            identity = identity_of(snap, action)
            if identity in self.read_back or identity in self.excluded:
                continue
            value = action.get('current_value', action.get('value', ''))
            if action.get('role') in CHOICE_ROLES or (
                action.get('role') == 'button' and 'expanded' not in action
            ):
                value = action.get('full_label') or action['label']
            if value:
                await self.site_value(
                    identity, f'{name_of(action)}: {value}', identity in texts)
        if self.account is None:
            # A site's job search box is never part of the application (live: FANUC's
            # "Rechercher par lieu" got the owner's city), nor its sign-in box.
            self.excluded.update(identity_of(snap, a) for a in controls(snap) if a.get("around"))
            for action in controls(snap):
                if (
                    ("nearby" in action or "group" in action)
                    and action.get("role") not in {
                        "option", "menuitem", "menuitemradio", "gridcell"
                    }
                    and _owner_control(action)
                    and identity_of(snap, action) not in self.excluded
                ):
                    await self.leave_question(snap, action)
                    if self.setup.unattended:
                        self.leave_offer(snap, action)
            if self.setup.unattended and self.shows_form(snap):
                await self.read_conditions()
        return snap

    def box_says(self, action: Control) -> tuple[object, ...]:
        """What tells a box from another one with the same label: its links and the words around it."""
        return (action.get("role"), name_of(action), *click_labels(action),
                *link_words(action), action.get("full_nearby", ""))

    def says_no_more(self, action: Control, accepted: tuple[object, ...]) -> bool:
        """Whether a box is the accepted one: the same words and links, and around it no word
        that was not there. "This field is required" goes when it is ticked."""
        *said, near = self.box_says(action)
        *before, around = accepted
        words = re.compile(r"[^\W\d_]+")
        return said == before and set(words.findall(_normal(str(near)))) <= set(
            words.findall(_normal(str(around))))

    def keep_redrawn(self, snap: Snapshot):
        """A choice of JobPilot that the page drew again is still that choice.

        A page made of components replaces a question after a choice (live: the element of a
        radio was another one a moment after the click). The new element is the old control
        when the old one is gone and exactly one control of the same document has its role,
        its name and its words, and shows the choice. Drawn again without the choice, it is a
        new question.
        """
        shown = {identity_of(snap, a): a for a in controls(snap)}
        for old, (kind, value, name) in list(self.read_back.items()):
            if kind != "choice" or old in shown or len(old) != 3:
                continue
            twins = [
                (identity, a) for identity, a in shown.items()
                if identity[:2] == old[:2] and identity not in self.read_back
                and identity not in self.excluded
                and a.get("role") in CHOICE_ROLES and a.get("checked") == "true"
                and name_of(a) == name and value in click_labels(a)
            ]
            if len(twins) != 1:
                continue
            new, action = twins[0]
            if old in self.accepted:
                if not self.says_no_more(action, self.accepted[old]):
                    continue  # Other links or words around it: a new question.
                self.accepted[new] = self.accepted[old]
            self.read_back[new] = self.read_back.pop(old)
            if old in self.clicked_toggles:
                self.clicked_toggles.add(new)
            for key, identity in list(self.answer_nodes.items()):
                if identity == old:
                    del self.answer_nodes[key]
                    self.answer_nodes[self.answer_key(snap, action)] = new
                    if key in self.filled_fields:
                        self.filled_fields.add(self.answer_key(snap, action))
                    if key in self.answers:
                        self.answers.setdefault(self.answer_key(snap, action), self.answers[key])
            for key, (seen, asked, entry) in list(self.questions.items()):
                at = identity_of(seen, asked)
                if at == old:
                    self.questions.setdefault(self.question_key(snap, action),
                                              (snap, action, entry))
                elif (at[:2] == old[:2] and at not in shown and name_of(asked) == name
                        and old in self.accepted
                        and self.says_no_more(cast(Control, asked), self.accepted[old])):
                    entry["settled"] = True  # Seen empty between the press and the new drawing.

    def kept(self, value: str, shown: str | bool):
        """Nobody reviews an unattended form: what the page made of a value must be the value."""
        return isinstance(shown, str) and (
            same_value if self.setup.unattended else value_kept)(value, shown)

    async def site_value(self, identity: Identity, text: str, counts: bool):
        self.site_values[identity] = text, counts
        if self.setup.unattended and text not in self.result.above:
            try:
                self.result.above[text] = await self.titles(identity[0], identity[2])
            except PlaywrightError as exc:
                raise StalePage('The page moved while it was read') from exc

    async def judge_account_page(self):
        """Without a review, an account may cost its terms and privacy notice, and nothing else."""
        if self.setup.unattended and (more := await account_asks_more(self.page)):
            self.result.login_host = self.setup.account_flow.clean(site_host(self.page.url))
            self.result.login_note = self.setup.account_flow.clean(
                "read this on the page first: " + "; ".join(more)[:300])
            raise HarnessBlocked("The sign-up page asks for more than its terms.",
                                 result=self.result)

    async def loaded(self):
        """When each frame got its document: the same list means that no page was left."""
        try:
            return [await frame.evaluate("performance.timeOrigin") for frame in self.page.frames]
        except PlaywrightError:
            return None

    async def read_conditions(self):
        """Note what this step says about sending: at the end the step is gone."""
        before = await self.loaded()
        try:
            read = await read_step(self.page, self.setup.facts)
        except PlaywrightError:
            # Either the page is leaving, or the reader fails on this page (a field named as a
            # property of its form breaks it). The words of the error do not tell which: a
            # script of the page writes them too. So the page gets the time to load and is read
            # once more; a second failure means that what the step said is lost for good.
            try:
                await self.page.wait_for_load_state("domcontentloaded", timeout=_READ_AGAIN_MS)
                read = await read_step(self.page, self.setup.facts)
                if before and before == await self.loaded():
                    # Nothing left: what made the reader fail may have changed the page too.
                    append_once(self.result.unread, urlsplit(self.page.url).hostname or "a page")
            except PlaywrightError:
                append_once(self.result.unread, urlsplit(self.page.url).hostname or "a page")
                return
        # Also what stands behind a modal dialog and is judged: the next step may not show it.
        if read.mixed or not site_policy.dialog_form(self.page.url):
            self.result.other_site = True
        measured = not self.result.other_site
        if read.narrowed:
            self.result.site_rules = True
        kept, always, elsewhere = step_lines(read, measured)
        for lines, found in ((self.result.step_words, kept), (self.result.strict_words, always),
                             (self.result.left_words, elsewhere)):
            for line in found:
                append_once(lines, line)
        # A file name that a step shows outside a list of stored files is no entry of one.
        for name in names_outside_lists(read.words, read.listed):
            append_once(self.result.outside_lists, name)
        for name in read.unlisted:
            append_once(self.result.unlisted, name)
        for frame, document, node, name in read.unlisted_files:
            self.unlisted_at.setdefault(name, set()).add((frame, document, node))
            self.result.unlisted_at.setdefault(name, set()).add((frame, document, node))
        # The notice of a job site is the last thing that a step says, on every step.
        for piece in read.beside_notice or ():
            append_once(self.result.beside_notice, piece)
        if read.addresses:
            self.result.account_addresses = read.addresses
        # A widget sets its country when the number is typed: the last look at it counts.
        self.result.countries.update(read.countries)
        for name in read.pictures:
            append_once(self.result.pictures, name)

    def leave_offer(self, snap: Snapshot, action: Control):
        """An optional box for news or a talent pool stays empty, and needs nobody."""
        entry = self.questions.get(self.question_key(snap, action), (None, None, None))[2]
        if entry is None or entry["settled"]:
            return
        if offer := optional_offer(action):
            entry["settled"] = True
            append_once(self.result.left_unticked, offer)

    async def show_ticked_offer(self) -> bool:
        """Bring an offer that came ticked into view, once: the next look unticks it.

        Live 2026-12-30: the box stood below the fold of a one-page form. Only the ready check,
        which reads the whole form, saw it, and the form went to the owner over it.
        """
        if not self.setup.unattended or self.account is not None:
            return False
        for identity, (_, action, covered) in self.ready_fields.items():
            if covered or identity in self.clicked_toggles or identity in self.shown_offers or (
                    not ticked_offer(cast(Control, action), self.setup.company)):
                continue
            self.shown_offers.add(identity)
            if await on_node(identity, SHOW):
                return True
        return False

    async def untick_offers(self, snap: Snapshot):
        """An optional offer that came ticked is unticked, once: it stays empty.

        Seen live 2026-12-29: "Follow <company> to stay up to date with their page" came ticked
        on the last step of a job board's form, and the form, complete otherwise, waited for the
        owner. A box that JobPilot or the form model pressed is not touched again.
        """
        if not self.setup.unattended or self.account is not None:
            return False
        for action in controls(snap):
            words = ticked_offer(action, self.setup.company)
            if not words:
                continue
            identity = identity_of(snap, action)
            if identity in self.unticked:
                # The page ticked it again: it is not "left unticked", and it is the owner's.
                if words in self.result.left_unticked:
                    self.result.left_unticked.remove(words)
                    entry = self.questions.get(
                        self.question_key(snap, action), (None, None, None))[2]
                    if entry is not None:
                        entry["settled"] = False
                    append_once(self.result.needs_you, words)
                    await self.note("leave", words, "the page ticked it again: left to the owner")
                continue
            if identity in self.clicked_toggles:
                continue
            if not await self.press_box(snap, action, self.unticked.add):
                return True  # Still ticked: the owner's.
            self.site_values.pop(identity, None)
            append_once(self.result.left_unticked, words)
            await self.note("leave", words, "unticked: it came ticked")
            await self.stop_if_sent()
            self.took_step("click", action["label"])
            return True
        return False

    async def close_chat(self, snap: Snapshot) -> bool:
        """Close a chat window that lies over the page, once for an address.

        Live 2027-01-02: it covered the "Apply" link of a posting. The run scrolled around it for
        six minutes and never saw the link. Only a button that names the chat, and sends nothing.
        """
        if self.account is not None or self.page.url in self.chats_closed:
            return False
        for action in controls(snap):
            labels = [label.strip() for label in click_labels(action) if label.strip()]
            if (action["kind"] != "click" or action.get("role") != "button" or action.get("submits")
                    or not any(CLOSE_CHAT.fullmatch(label) for label in labels)
                    or not all(CLOSE_CHAT.fullmatch(label) or CLOSE_BOX.fullmatch(label)
                               for label in labels)):
                continue
            self.chats_closed.add(self.page.url)
            await self.require_fresh(snap, action)
            self.check_limits()
            await act(self.page, snap, action)
            await self.stop_if_sent()
            self.took_step("click", action["label"])
            await self.note("click", action["label"], "ok")
            return True
        return False

    async def press_box(self, snap: Snapshot, action: Control, remember: Callable[[Identity], object],
    ) -> bool:
        """Press a box by code, once; *remember* keeps its identity before the press.

        False when the page did not take the press: then the box is the owner's.
        """
        identity = identity_of(snap, action)
        await self.require_fresh(snap, action)
        self.check_limits()
        self.allow_input(snap["_frame_refs"][action["frame"]])
        self.setup.account_flow.application_started = True
        self.clicked_toggles.add(identity)
        remember(identity)
        await self.note_input(snap, action)
        self.result.clicked += 1
        try:
            await act(self.page, snap, action)
        except ChoiceRefused:
            return False
        return True

    async def accept_terms(self, snap: Snapshot, *, verified: bool = False) -> bool:
        """Tick one required notice, when the owner allowed it. Whether a box was pressed.

        Code alone ticks what it can vet. What it holds (`hides_more`) is ticked only with
        *verified*: the verifier (`verify_forms`) has judged this page and raised no concern on
        it or on any step before it, and the floor inside `hides_more(verified=True)` finds
        nothing of money, opt-in, a data pool, a declaration of fact or an obligation beside the
        notice. What the floor finds, no model can release.
        """
        setup, result = self.setup, self.result
        if not setup.unattended or self.account is not None or not (
                setup.verify_forms and result.concern == "none" and not result.unjudged
                if verified else setup.accept_terms or setup.declare_notices):
            return False
        for action in controls(snap):
            words = required_terms(
                cast(Control, {**action, "required": True}) if comes_with_applying(action)
                else action, setup.company,
                declare=setup.declare_notices, accept=setup.accept_terms)
            identity = words and identity_of(snap, action)
            # One press per box: a box that comes back unticked after it is the owner's.
            said = self.box_says(action)
            if not words or identity in self.clicked_toggles or said in self.accepted_once:
                continue
            entry = self.questions.get(self.question_key(snap, action), (None, None, None))[2]
            if entry is None or entry["settled"]:
                continue
            frame, declare = snap["_frame_refs"][action["frame"]], setup.declare_notices
            if await hides_more(frame, action, setup.company, declare=declare) != verified or (
                    verified and await hides_more(
                        frame, action, setup.company, declare=declare, verified=True)):
                continue

            def remember(identity: Identity, action: Control = action,
                         said: tuple[object, ...] = said):
                self.accepted[identity] = said
                self.accepted_once.add(said)
                self.chose_field = True

            if not await self.press_box(snap, action, remember):
                return True  # Still open: the owner's.
            # Before anything else can fail: this was accepted in his name.
            append_once(result.accepted_terms, kept_words(action, words))
            for text in (*page_texts(action), words):
                append_once(result.accepted_shown, text)
            self.remember(snap, action, _option_text(action))
            entry["settled"] = True
            await self.note("accept", entry["question"],
                            "accepted for the owner" + (" (verified)" if verified else ""))
            if await self.left_page(snap, action):
                self.suspect("press")
            await self.stop_if_sent()
            self.took_step("click", action["label"])
            return True
        return False

    def members(self, snap: Snapshot, key: Key):
        """The controls of one question."""
        return [a for a in controls(snap)
                if self.question_key(snap, a) == key]

    def question_key(self, snap: Snapshot, action: Reading):
        identity = identity_of(snap, action)
        group = _group(action)
        if (owner := action.get("owner")) is not None:  # an entry of the list of a search box
            return (*identity[:2], owner)
        if action.get("role") in {"option", "menuitem", "menuitemradio"} and _question(action):
            owners = {identity_of(snap, a) for a in controls(snap)
                      if a.get("frame") == action["frame"]
                      and (a.get("role") == "combobox" or "expanded" in a)
                      and a.get("full_label") == _question(action)}
            if len(owners) == 1:
                return next(iter(owners))
            group = (action["frame"], "list", _question(action))
        if group is not None and (*identity[:2], group) in self.statements:
            group = None
        return (*identity[:2], group or identity[2])

    async def question_data(self, snap: Snapshot, action: Control):
        # The page reader names an unlabelled field after its role.
        label = action.get("full_label") or action.get("label", "")
        around = action.get("full_nearby") or action.get("nearby", "")
        question = (label if statement(action) else _question(action)) or (
            "" if label.removeprefix("Open ") == action.get("role") else label) or (
            around or label
        )
        options = []
        if action["kind"] == "select":
            frame = snap["_frame_refs"][action["frame"]]
            options = await frame.evaluate(
                "node => [...(window.__jobpilotHarness?.nodes.get(node)?.options || [])]"
                ".map(o => o.label)", action["node"],
            )
        elif _group(action) is not None or action.get("role") in {
            "option", "menuitem", "menuitemradio"
        }:
            options = list(dict.fromkeys(
                a.get("full_label") or a["label"]
                for a in self.members(snap, self.question_key(snap, action))
                if a.get("role") == action.get("role")))
        return action.get("list_question") or question, options

    async def leave_question(self, snap: Snapshot, action: Control):
        if statement(action) and _group(action) is not None:
            # Boxes under each other, each with its own words: the owner is asked for every one.
            index = identity_of(snap, action)[:2]
            if (*index, _group(action)) not in self.statements:
                self.statements.add((*index, _group(action)))
                for member in controls(snap):
                    if (_group(member) == _group(action)
                            and member["node"] != action["node"]):
                        await self.leave_question(snap, member)
        key = self.question_key(snap, action)
        if ticks_all(action):
            self.skipped.add(control_key(snap, action))
            return  # It asks nothing by itself; the boxes below it do.
        if key not in self.questions:
            question, options = await self.question_data(snap, action)
            entry = open_question(question, options=options, kind=_owner_control(action) or "fact",
                                  required=bool(action.get("required")))
            if only_affirms(question):
                entry["beside"] = " ".join(
                    (action.get("full_nearby") or action.get("nearby", "")).split())[:300]
            self.questions[key] = (snap, action, entry)
            if identity_of(snap, action) in self.accepted:
                # Drawn again after it was accepted, and now listed under its own words (live
                # 2027-01-01: the consent of one step was open again at the last one).
                entry["settled"] = True
                return
            self.result.open_questions.append(entry)
            if await self.unanswered(snap, action):
                self.asked_empty.add(key)
            # "Yes" alone would tell the owner nothing.
            append_once(self.result.needs_you, question)
        else:
            self.questions[key][2]["required"] |= bool(action.get("required"))
        self.skipped.update(control_key(snap, a) for a in self.members(snap, key))

    async def optional_empty(self, snap: Snapshot, action: Control):
        """Whether this is an empty field that the page does not require and no fact answers.

        Such a field stays empty and needs nobody: only a text field or a list, never a box, a
        yes/no choice or anything that only the owner may answer.
        """
        key = self.question_key(snap, action)
        if self.account is not None or key in self.questions:
            return False
        members = self.members(snap, key)
        if not any(a["kind"] in {"fill", "select"} for a in members) or any(
            a.get("required") or a.get("invalid") or a.get("submits") or _owner_control(a)
            or a.get("role") in CHOICE_ROLES or identity_of(snap, a) in self.read_back
            for a in members
        ):
            return False
        return not await self.page_requires(snap, members) and (
            await self.unanswered(snap, action) is True)

    async def page_requires(self, snap: Snapshot, members: list[Control]) -> bool:
        """Whether the page says that this field needs an answer; True also in doubt."""
        frame = snap["_frame_refs"][members[0]["frame"]]
        try:
            return await frame.evaluate(
                r"""([nodes, all, unmarked]) => { const c=window.__jobpilotHarness;
                    // "All fields below are mandatory", with no word about a mark.
                    const text=document.body ? document.body.innerText : '';
                    if(text.split(/[.!?\n]+/).some(s => new RegExp(all,'i').test(s) &&
                        !/\*|ast[ée]ris|marqu|marked|signal|suivi|\bstars?\b|stern|gekennzeichnet/i.test(s)))
                        return true;
                    if(text.split(/[.!?\n]+/).some(s => new RegExp(unmarked,'i').test(s))) return true;
                    return nodes.some(node => { const e=c?.nodes.get(node);
                        if(!e?.isConnected || c.required(e) || e.matches(':invalid')) return true;
                        // A mark drawn as a picture in the field's own label cannot be read.
                        const named=[...(e.labels||[]), e.closest('label'),
                            ...(e.getAttribute('aria-labelledby')||'').split(/\s+/)
                                .map(id => id && document.getElementById(id))].filter(Boolean);
                        return named.some(l => l.querySelector('img,svg,i[class]')); }); }""",
                [[a["node"] for a in members], ALL_REQUIRED, MARKS_OPTIONAL])
        except PlaywrightError:
            return True

    async def withhold(self, snap: Snapshot, members: list[Control]) -> bool:
        """Choose "I prefer not to say", where a private question offers it."""
        found = [a for a in members if withholds(_option_text(a))]
        if not any(_owner_control(a) == "sensitive" for a in members):
            return False
        if not found and any(a.get("required") for a in members):
            for choice in members:
                if (choice["kind"] == "select" or choice.get("role") == "radio") and (
                        _normal(_option_text(choice)) in {"no", "non"}):
                    asked, options = await self.question_data(snap, choice)
                    if declines_disclosure(asked, _option_text(choice)) and any(
                            _normal(o) in {"yes", "oui"} for o in options):
                        found.append(choice)
        if len(found) != 1:
            return False
        action = found[0]
        question, _ = await self.question_data(snap, action)
        fact = Fact("withheld_" + hashlib.sha256(question.encode()).hexdigest()[:12],
                    question.strip().rstrip(" *:"), _option_text(action))
        self.setup.facts[:] = [f for f in self.setup.facts if f.id != fact.id] + [fact]
        operation = "SELECT" if action["kind"] == "select" else "CLICK"
        step = Step(self.page_kind, operation, action, fact.value, fact.id, False, "", 0)
        if action["kind"] == "select":
            await self.select(snap, action, step)
        else:
            if not await self.press_box(snap, action, lambda _: None):
                return False
            await self.record_answer(snap, action, step, fact.value)
            await self.stop_if_sent()
        await self.note("leave", question, "chose not to say")
        return True

    async def do_without(self, snap: Snapshot, action: Control) -> bool:
        """Leave a control alone for good, when nobody is asked and the form can do without it.

        A control that asks nothing is passed by. A question may stay empty when the page does
        not require it: for a choice, the page must mark others as required, so that the missing
        mark says something, or the box must serve the site and not the application.
        """
        key = self.question_key(snap, action)
        if not self.setup.unattended or self.account is not None:
            return False
        members = self.members(snap, key) or [action]
        if any(a.get("submits") for a in members):
            return False
        if await self.withhold(snap, members):
            why = "a private question: the applicant does not say"
        elif not any(a["kind"] != "click" or _answers(a) or a.get("role") == "combobox"
                     or "expanded" in a for a in members):
            why = "it asks nothing"
        elif any(a.get("required") or a.get("invalid") or comes_with_applying(a)
                 for a in members) or await self.page_requires(snap, members):
            return False
        elif any(_answers(a) for a in members) and not all(
                a.get("role") in {"checkbox", "switch"} and for_the_site(a) for a in members) and not any(
                a.get("required") for a in [*controls(snap), *snap.get("beyond", ())]):
            return False
        elif await self.unanswered(snap, action) is not True:
            return False  # The page put something there, or cannot be read.
        else:
            why = "left empty: not required, and no paper answers it"
        if key in self.questions:
            self.questions[key][2]["settled"] = True
        self.skipped.update(control_key(snap, a) for a in members)
        self.took_step("ask", f"Left alone: {action['label']}", skipped=True)
        await self.note("leave", name_of(action).removeprefix("Open "), why)
        return True

    async def spare_owner(self, snap: Snapshot) -> bool:
        """Settle one private or consent question that the form can do without, if there is one.

        The page reader leaves each of them to the owner as soon as it sees it.
        """
        for action in controls(snap) if self.setup.unattended else []:
            entry = self.questions.get(self.question_key(snap, action), (None, None, None))[2]
            if entry is not None and not entry["settled"] and "note" not in entry and (
                    _owner_control(action) and await self.do_without(snap, action)):
                return True
        return False

    async def give_up(self, snap: Snapshot, action: Control) -> None:
        """No value went into this field: the form does without it, or it is an open question."""
        if not await self.do_without(snap, action):
            await self.leave_question(snap, action)

    async def proved_anew(self, snap: Snapshot, action: Control, step: Step) -> bool:
        """Whether a stored answer to another question waits for a second look at this one.

        The send check proves an answer by its words alone. The model found a stored answer that
        fits in its judgement only, so the papers are asked for an answer to this very question;
        True when there is one, or when the field stays empty instead. It never says
        anything else than the stored answer of the owner: then that one stays, and the send
        check holds the form.
        """
        fact = self.fact(step)
        if (fact is None or not self.setup.unattended or self.setup.infer is None
                or self.account is not None or step.operation not in {"TYPE_TEXT", "SELECT", "CLICK"}
                or self.question_key(snap, action) in self.inferred
                or asks_country(name_of(action))):
            return False
        question, options = await self.question_data(snap, action)
        value = fact.value if step.operation == "TYPE_TEXT" else _option_text(action)
        if (proven(question, value, fact) or is_number(value)
                or await self.approved(question, options, fact, value)):
            return False
        return await self.infer_answer(
            snap, action, like=None if fact.by_jobpilot else value
        ) or await self.do_without(snap, action)

    async def ask_owner(self, snap: Snapshot, action: Control, *, no_fact: bool = False):
        """Leave a question to the owner.

        `no_fact`: the model itself found no fact for it. Only then may an optional empty field
        stay empty without a question; a value that code refused still goes to the owner.
        """
        if no_fact and await self.optional_empty(snap, action):
            key = self.question_key(snap, action)
            self.left_optional[key] = name_of(action)
            self.skipped.update(control_key(snap, a) for a in self.members(snap, key))
            self.took_step("ask", f"Left empty (optional): {action['label']}", skipped=True)
            await self.note("leave", name_of(action).removeprefix("Open "),
                            "left empty: optional, no stored value")
            return
        if await self.infer_answer(snap, action) or await self.do_without(snap, action):
            return
        await self.leave_question(snap, action)
        self.took_step("ask", f"Left for the owner: {action['label']}", skipped=True)
        await self.note("ask", target_of(action).removeprefix("Open "), "left for the owner")

    async def infer_answer(self, snap: Snapshot, action: Control, *, like: str | None = None):
        """Give a question without a fact to the papers once; True: the model now has a fact.

        *like*: what an answer of the owner says here. Only the same answer counts."""
        key = self.question_key(snap, action)
        if (self.setup.infer is None or self.account is not None or key in self.inferred
                or key in self.questions or _owner_control(action) or action.get("submits")
                or statement(action) or not (action["kind"] != "click" or _answers(action)
                                             or "expanded" in action)
                or action.get("role") in {"checkbox", "switch"} and not _question(action)):
            return False
        self.inferred.add(key)
        question, options = await self.question_data(snap, action)
        if persona.asks_home(question) and not persona.home_context(
                question, await self.titles(snap["_frame_refs"][action["frame"]], action["node"])):
            return False
        with self.off_clock():
            fact = await self.setup.infer(question, options, like)
        await self.note("infer", question, "answered from the CV, after a second look"
                        if fact else "no answer that holds: it is the owner's")
        if fact is None:
            return False
        self.setup.facts[:] = [f for f in self.setup.facts if f.id != fact.id] + [fact]
        self.took_step("ask", f"A fact was found for: {action['label']}", skipped=True)
        return True

    async def note(
        self, kind: str, target: str = "", result: str = "ok", *, value: str | None = None,
        changed: bool | None = None,
    ) -> None:
        """One line of the trace: what the step was, never what it entered."""
        if self.setup.trace is None:
            return
        step, self.last_step = self.last_step, None
        spent = pace.spent(self.page)
        paced, self.pace_mark = spent - self.pace_mark + self.pause_seconds, spent
        self.pause_seconds = 0
        await self.setup.trace.add(
            kind, target, result,
            step=self.result.steps,
            value_len=len(value) if value is not None else None,
            model=step.model if step else None,
            prompt_tokens=step.prompt_tokens if step else None,
            answer_tokens=step.answer_tokens if step else None,
            concern=step.concern if step and self.setup.verify_forms else None,
            model_s=round(step.latency_ms / 1000, 2) if step else None,
            pace_s=round(paced, 2),
            work_s=round(max(0, time.monotonic() - self.started_at - self.off_seconds), 1),
            page_changed=changed,
        )

    async def progress_mark(self, snap: Snapshot):
        """The page without its scroll position, and what JobPilot holds of this form."""
        pages: list[tuple[int, int] | None] = []
        for index, frame in enumerate(snap["_frame_refs"]):
            try:
                count, digest, scrolled = await frame.evaluate(PAGE_MARK)
            except PlaywrightError:
                pages.append(None)  # It is loading: that is a change.
                continue
            pages.append((count, digest))
            # Scrolling into a part never shown before is progress; going back over it is not.
            self.deepest[index] = max(self.deepest.get(index, 0), scrolled)
        self.seen.update(identity_of(snap, a) for a in controls(snap))
        result = self.result
        return (tuple(pages), tuple(sorted(self.deepest.items())), len(self.seen),
                self.page.url, len(self.page.context.pages),
                tuple((key, len(item.get("value", ""))) for key, item in result.typed.items()),
                tuple(result.uploads), len(result.answers_used), len(result.chosen),
                tuple(bool(q.get("settled")) for q in result.open_questions),
                len(self.skipped), len(self.left_optional), len(self.excluded),
                len(self.skipped_clicks), len(result.interrupted), len(result.accepted_terms),
                self.account is not None, self.setup.chain.position)

    def answer_key(self, snap: Snapshot, action: Reading):
        # Several boxes of one question can all be ticked.
        return identity_of(snap, action) if action.get("role") in {"checkbox", "switch"} else (
            self.question_key(snap, action)
        )

    def given(self, snap: Snapshot, action: Control):
        """Whether a second click would undo this answer."""
        if action.get("role") in {"checkbox", "switch"}:
            return action.get("checked") == "true"
        index, _ = self.answers.get(self.answer_key(snap, action), (None, None))
        return action.get("role") == "button" and index is not None and (
            self.result.answers_used[index]["value"] == _option_text(action)
        )

    def fact(self, step: Step):
        return next((f for f in self.setup.facts if f.id == step.fact_id), None)

    async def approved(self, question: str, options: list[str], fact: Fact, value: str):
        """Whether the owner has already agreed to this answer to this very question."""
        return self.setup.known is not None and await self.setup.known(question, options, fact, value)

    def states(self, value: str):
        """Whether a fact says just this value. "Yes" alone tells nothing."""
        return not yes_no(value) and any(
            match_option([value], fact.value) == 0 for fact in self.setup.facts)

    def suspect(self, by: Literal["press", "page"], **keep: PageBefore | None) -> None:
        """From here on the application may have been sent; a page never hides an earlier press."""
        doubt = self.result.doubt
        self.result.doubt = replace(doubt, by=by if by == "press" else doubt.by or by, **keep)

    def note_site_values(self):
        self.result.site_filled = list(dict.fromkeys(
            value for value, _ in self.site_values.values()))

    async def unsupported(self, snap: Snapshot, action: Control, fact: Fact):
        """A yes/no answer or a ticked box whose fact speaks of something else."""
        option = _option_text(action)
        if guesses_title(option, fact):
            question, options = await self.question_data(snap, action)
            return not await self.approved(question, options, fact, option)
        box = action.get("role") in {"checkbox", "switch"}
        if box and action.get("group_size") != 1 and not yes_no(option):
            # Boxes of one group are separate statements: each needs its own proof.
            label = action.get("full_label") or option
            if supports_box(label, fact):
                return False
            question, options = await self.question_data(snap, action)
            return not await self.approved(question, options, fact, option)
        if not yes_no(option) and not box:
            return False
        question, options = await self.question_data(snap, action)
        around = action.get("full_nearby") or action.get("nearby", "")
        return not supports(f"{question} {around} {action.get('full_label', '')}", fact) and (
            not await self.approved(question, options, fact, option)
        )

    async def note_input(self, snap: Snapshot, action: Control | Upload):
        """Remember the page before a value goes in; an account form is not the application."""
        frame = snap["_frame_refs"][action["frame"]]
        identity = identity_of(snap, action)
        if identity not in self.notes:
            self.notes[identity] = {note["text"] for note in await frame.evaluate(
                f"node => {{ const e=window.__jobpilotHarness?.nodes.get(node); "
                f"return e ? ({NOTES})(e) : []; }}", action["node"])}
        self.entered = None if self.account else (
            snap, action, self.page.url, await verification.page_text(frame)
        )

    async def sent_by_input(self):
        """Whether the page may have sent the form because JobPilot typed, chose or attached.

        A script can send from any input event and leaves no trace in the page beforehand. A new
        page after a choice or a CV can also be the next part of the form, so that only marks
        the run: it may then never end as if nothing had been sent.
        """
        if self.entered is None:
            return False
        snap, action, url, text = self.entered
        frame, state = snap["_frame_refs"][action["frame"]], frame_state(snap, action["frame"])
        sent = False
        try:
            document, submitted = await frame.evaluate(
                "[performance.timeOrigin, window.__jobpilotHarness?.submitted || 0]"
            )
            same = document == state["page_key"][0]
            sent = same and submitted > state["submitted"]
        except PlaywrightError:
            same = False
        if not same:
            # Typing never opens the next part of a form.
            sent = action.get("kind") == "fill"
        if not same or self.page.url != url:
            doubted = self.result.maybe_sent
            self.suspect("page")
            if not doubted:
                # This may also have been the next part of the form: a later step can show that.
                with suppress(PlaywrightError):  # The page is changing now: the doubt stays.
                    self.suspect("page", page=await self.page_before(
                        place=await step_place(self.page.main_frame)))
        if not sent and frame in self.page.frames:
            check = await verification.verify_page(frame, before_url=url, before_text=text)
            sent = check.outcome == "confirmed"
        if sent:
            self.suspect("page", page=None)
        return sent

    async def stop_if_sent(self):
        if await self.sent_by_input():
            raise HarnessBlocked(_MAY_HAVE_SENT)

    async def record_answer(self, snap: Snapshot, action: Control, step: Step, value: str,
                            data: tuple[str, list[str]] | None = None):
        key = self.answer_key(snap, action)
        question, options = data or await self.question_data(snap, action)
        fact = self.fact(step)
        entry = Answer(question=question, options=options, value=value,
                     fact_id=None if step.written else step.fact_id,
                     new=fact is None or not (
                         step.operation == "TYPE_TEXT" and plain_identity(question, fact)
                         or await self.approved(question, options, fact, value)
                     ))
        if step.written and self.text_model:
            entry["model"] = self.text_model
        # An option can be drawn anywhere: its list stands under the title.
        await self.note_above(entry, snap["_frame_refs"][action["frame"]],
                              key[2] if isinstance(key[2], int) else action["node"])
        chosen = f"{question}: {value}" if step.operation != "TYPE_TEXT" else None
        if key in self.answers:
            index, old = self.answers[key]
            self.result.answers_used[index] = entry
            if old in self.result.chosen:
                self.result.chosen.remove(old)
        else:
            index = len(self.result.answers_used)
            self.result.answers_used.append(entry)
        self.answers[key] = index, chosen
        if chosen:
            self.result.chosen.append(chosen)
        self.remember(snap, action, value)

    def remember(self, snap: Snapshot, action: Control, value: str):
        identity = identity_of(snap, action)
        key = self.answer_key(snap, action)
        kind = action['kind']
        if kind == 'click':
            kind = ('option' if action.get('role') in {'option', 'menuitem', 'menuitemradio'}
                    else 'choice')
        if action.get('list_question'):
            kind = 'button'
        elif action.get('picker'):
            kind = 'option'  # The box shows its chosen entry; its own text is a search.
        if kind == 'option' and isinstance(key[2], int):
            identity = cast(Identity, key)
        old = self.answer_nodes.get(key)
        if old is not None:
            self.read_back.pop(old, None)
        self.answer_nodes[key] = identity
        self.read_back[identity] = kind, value, action.get("list_question") or name_of(action)
        self.filled_fields.add(key)
        self.site_values.pop(identity, None)
        for member in controls(snap):
            if self.answer_key(snap, member) == key:
                self.site_values.pop(identity_of(snap, member), None)

    async def selection_kept(self, snap: Snapshot, action: Control):
        # Without an answer the choice opened another page.
        return await on_node(identity_of(snap, action), "return e.value===arg", action["value"]) in {
            None, True}

    async def unanswered(self, snap: Snapshot, action: Reading) -> bool:
        frame = snap["_frame_refs"][action["frame"]]
        if frame not in self.page.frames:
            return False
        members = [a["node"] for a in [*controls(snap), *snap.get("beyond", ())]
                   if self.question_key(snap, a) == self.question_key(snap, action)]
        state = await frame.evaluate(
            """({node, document, members, required}) => {
                const c=window.__jobpilotHarness;
                let e=c?.nodes.get(node);
                if (c?.entries?.get(e)?.isConnected) e=c.entries.get(e);
                if (performance.timeOrigin!==document || !e?.isConnected || !c.usable(e) ||
                    e.matches(':disabled') || c.closest(e,'[inert],[aria-disabled="true"]'))
                    return false;
                const box=c.picker?.(e);
                if (box) return !box.chosen.length;
                if (e.type==='radio' && !e.name) return !e.checked;
                if (e.type==='radio') return ![...e.getRootNode().querySelectorAll('input')]
                    .some(a=>a.type==='radio' && a.name===e.name && a.form===e.form && a.checked);
                if (e.type==='checkbox') return !(e.checked || !e.required && members.some(
                    node=>c.nodes.get(node)?.checked));
                // Nobody chose the first entry of a required list: it may be its prompt.
                if (e.tagName==='SELECT' && required && e.value && e.selectedIndex===0 &&
                    !c.touched.has(e)) return [e.selectedOptions[0].label];
                const group=c.closest(e,'[role="radiogroup"]');
                if (group) return !group.querySelector('[aria-checked="true"]');
                if (e.hasAttribute('aria-checked')) return e.getAttribute('aria-checked')!=='true';
                if (e.hasAttribute('aria-pressed')) return !members.some(node=>{
                    const a=c.nodes.get(node);
                    return a?.isConnected && a.getAttribute('aria-pressed')==='true';
                });
                return !(e.value || (e.isContentEditable && e.innerText));
            }""", {"node": action["node"], "document": identity_of(snap, action)[1],
                   "members": members, "required": bool(action.get("required"))},
        )
        return not self.states(cast(str, state[0])) if isinstance(state, list) else bool(state)

    async def settle_answered(self):
        """The owner may answer in the tab at any time."""
        for key, (snap, action, entry) in self.questions.items():
            identity = identity_of(snap, action)
            if entry["settled"] or key not in self.asked_empty or (
                    identity[0] not in self.page.frames):
                continue
            if await on_node(identity, "return c.usable(e) && !e.matches(':disabled')") and (
                    not await self.unanswered(snap, action)):
                entry["settled"] = True

    async def upload_failed(self, identity: Identity, emptied: bool = False):
        """What the page has written beside the input since the file went in, if it refuses it.

        ``emptied``: the page took the file out of the input. Then only its name in a list of
        files shows that it was kept, and a name inside a sentence may be part of an error.
        """
        upload = self.attached.get(identity)
        if upload is None or not upload.file:
            return ""
        name = upload.file
        lines = [*await self.lines_beside(identity), *await lines_naming(identity[0], name)]
        for line in lines:
            said = re.sub(re.escape(name), " ", line, flags=re.I)
            if line not in upload.lines and line not in upload.named and (
                UPLOAD_FAILED.search(said) and (emptied or not AUTOFILL.search(said))
                or emptied and said != line
                and len(re.findall(r"[^\W\d_]+", FILE_LIST.sub(" ", said))) > 2
                and (NOT.search(said) or not TOOK_FILE.search(said))
            ):
                return line[:200]
        return ""

    async def complaints(self, readings: Mapping[Identity, tuple[Snapshot, Reading, bool]],
                         named: Collection[Identity]) -> list[str]:
        """Errors the page writes beside its fields, as far as no attribute says them."""
        found: list[str] = []
        frames: dict[tuple[Frame, object], dict[int, str]] = {}
        for identity, (_, action, covered) in readings.items():
            if not covered and identity not in named and (
                action.get("kind") in {"fill", "select"} or action.get("role") in {
                    "radio", "checkbox", "switch", "combobox"}):
                frames.setdefault(identity[:2], {})[identity[2]] = name_of(action)
        for (frame, document), names in frames.items():
            notes = await frame.evaluate(f"""([document,nodes]) =>
                performance.timeOrigin!==document ? [] : nodes.map(node => {{
                    const e=window.__jobpilotHarness?.nodes.get(node);
                    return e?.isConnected ? ({NOTES})(e) : [];
                }})""", [document, list(names)])
            for (node, name), texts in zip(names.items(), notes):
                before = self.notes.get((frame, document, node))
                for note in texts:
                    text = note["text"]
                    new = before is not None and text not in before
                    if (note["bad"] or new and (note["red"] or WRONG_VALUE.search(
                        EXAMPLE.sub("", text)
                    ))) and not (
                        good_news(text) or COUNTER.search(text) or text == name
                        or ONLY_REQUIRED.search(text)
                    ):
                        append_once(found, f"{name}: {text[:160]}")
        return found

    async def what_follows(self, buttons: list[tuple[Frame, PageButton]], frames: list[Frame]):
        """Name what still follows this part of the form, or "" on its last part."""
        sends = any(self.sends(as_button(b)) for _, b in buttons if not b["aside"])
        # The counter and the step bar come first, whatever the button is called.
        places = [await step_place(frame) for frame in frames]
        step = next(filter(None, [place.follows(sends) for place in places]), "")
        # Many bars stand at 75 % on the last of four steps, so that a plain "Send" wins there.
        if not any(CLEAR_SEND.search(b["label"]) for _, b in buttons if not b["aside"]):
            step = step or next((place.progress for place in places if place.progress), "")
        ahead = [(f, b) for f, b in buttons if not b["aside"] and goes_on(as_button(b))]
        for frame, button in reversed(ahead):
            if step or not sends or frame in self.page.frames and await self.step_follows(
                    {"frame": self.page.frames.index(frame), "node": button["node"]}):
                return button["label"]
        if step or sends or any(b["sends"] and not b["aside"] for _, b in buttons):
            return step
        # No button is known to send: the last one below the fields may open another part.
        unknown = [b for _, b in buttons if b["below"] and not (
            b["aside"] or b["link"] or b["expands"]) and b["label"] and not any(
            pattern.search(b["label"]) for pattern in (NO_STEP, UPLOAD, ASIDE, LATER, CLOSE))
            and not about_cookies(as_button(b)) and not refuses(as_button(b))]
        return unknown[-1]["label"] if unknown else ""

    def sends(self, action: Control):
        """A button that sends the application, judged by its words."""
        return action.get("role") == "button" and matches_words(action, SUBMIT_PATTERN) and (
            not self.advances(action) and not matches_words(action, LATER))

    async def next_button(self, snap: Snapshot):
        """The button to press when every field of this part of the form is done."""
        offered = self.offered(snap)["actions"]
        found = [a for a in offered if a["kind"] == "click" and a.get("role") in {"button", "link"}
                 and goes_on(a) and not about_cookies(a) and not refuses(a)
                 and identity_of(snap, a) not in self.tried_buttons]
        exact = [a for a in found if advance_only(a)] or found
        # A page with a send button is a last page unless its own step bar says otherwise.
        if any(a["kind"] == "click" and self.sends(a) for a in offered):
            exact = [a for a in exact if await self.step_follows(a)]
        return exact[-1] if exact else None

    async def upload_shown(self, identity: Identity):
        """Many sites empty the file input after an upload and show the name of the file.

        A name that stood there before the upload, of an older file, shows nothing.
        """
        upload = self.attached.get(identity)
        if upload is None or not upload.file:
            return False
        new = Counter(await lines_naming(identity[0], upload.file)) - Counter(upload.named)
        return any(not UNDER_WAY.search(line) for line in new)

    async def required_questions(self) -> list[OpenQuestion]:
        pending: list[OpenQuestion] = []
        for snap, action, entry in self.questions.values():
            if entry["required"] and not entry["settled"] and await self.unanswered(snap, action):
                pending.append(entry)
        return pending

    def others_file(self, action: Action, settled: bool) -> bool:
        """An entry of a list of stored files that the form model has nothing to do with.

        Live 2026-12-30: the CV of the job was uploaded and chosen, and the model then chose an
        old stored one. Which file goes is known: code uploads it, and where the site lists it
        and does not choose it, only the entry of that name is left to choose.
        """
        if action["kind"] != "click" or action.get("role") not in {"radio", "button", "link"}:
            return False
        entry = FILE_ENTRY.fullmatch(" ".join((action.get("full_label") or "").split()))
        return entry is not None and (settled or action["role"] == "link"
                                or entry["name"] not in self.own_files)

    def offered(self, snap: Snapshot):
        # On review the model still sees the answers. Going back to edit
        # them is not one of its operations. All fields are still checked.
        if self.setup.unattended and self.form_step and re.search(
                r"review your application|récapitulatif de votre candidature|bewerbung überprüfen",
                snap.get("text", ""), re.I):
            snap = with_actions(snap, (a for a in snap["actions"] if not (
                a["kind"] == "click" and a.get("role") == "button" and not _answers(a)
                and re.match(r"(?:edit|modifier|bearbeiten)\b", a["label"], re.I))))
        if self.setup.documents.get("cv") and (
                self.own_files or site_policy.dialog_form(self.page.url)):
            snap = with_actions(snap, (
                a for a in snap["actions"] if not self.others_file(a, self.own_chosen)))
        return with_actions(snap, (a for a in snap["actions"] if not (
            a["kind"] == "fill" and identity_of(snap, a) in self.excluded
        ) and not (
            a["kind"] == "click" and a.get("form_box") and any(click_labels(a)) and all(
                CLOSE_BOX.fullmatch(label) for label in click_labels(a) if label)
        ) and not (
            a["kind"] == "click" and (identity_of(snap, a) in self.skipped_clicks or (
                a["label"].startswith("Open ") and a.get("role") != "combobox"
                and identity_of(snap, a) in self.excluded
            ))
        )))

    async def picture_allowed(self, snap: Snapshot):
        if self.account or any(state is None for state in snap["frames"]):
            return False
        for frame in self.page.frames:
            host = site_host(frame.url)
            if google_host(frame.url) or re.search(
                r"(?:^|\.)(?:outlook|live|office|yahoo|proton|protonmail|icloud|gmx|gmail|"
                r"microsoft|microsoftonline|apple)\.|(?:^|\.)web\.de$|^(?:mail|webmail)\.", host,
            ):
                return False
        # Strict detection propagates unreadable frames instead of authorizing a picture.
        if await _account_page(self.page, strict=True) is not None:
            return False
        fields = {(a["frame"], a["node"]) for a in controls(snap)
                  if a["kind"] in {"fill", "select"} and a.get("box") not in snap["private_boxes"]}
        # Email-first sign-in and code pages are no account form for the automation.
        signs_in = any(
            a["kind"] == "click" and a.get("role") == "button"
            and any(words.fullmatch(label) for label in click_labels(a)
                    for words in (SIGNIN_WORDS, SIGNUP_WORDS, VERIFY_WORDS))
            for a in controls(snap)
        )
        return not ((snap["private_boxes"] or signs_in) and len(fields) <= 1
                    or snap["private_boxes"] and signs_in)

    def picture_key(self, snap: Snapshot):
        return (snap["private_boxes"], [
            (identity_of(snap, {"frame": a["frame"], "node": a["node"]}), a.get("box"))
            for a in snap["actions"] if "node" in a
        ], snap["fingerprint"])

    async def picture(self, snap: Snapshot):
        for _ in range(3):
            try:
                if not await self.picture_allowed(snap):
                    return snap, self.offered(snap), None
                png = await self.page.screenshot(type="png", scale="css", timeout=10_000)
                current = await self.observation()
                if self.picture_key(snap) == self.picture_key(current):
                    offered = self.offered(current)
                    png = black_out(png, current["private_boxes"], scale=1)
                    return current, offered, draw_marks(png, offered, scale=1)
                snap = current
            except PlaywrightError:
                return snap, self.offered(snap), None
        raise StalePage("Page moved while taking its picture")

    def sending(self, snap: Snapshot):
        return any(map(self.sends_form, controls(snap)))

    @staticmethod
    def sends_form(action: Control):
        """A button that sends its form, and says so."""
        return bool(action["kind"] == "click" and action.get("submits")
                    and matches_words(action, SUBMIT_PATTERN) and not advance_only(action))

    async def model_step(self, snap: Snapshot, offered: Snapshot, goal: str,
                         image: bytes | None) -> tuple[str, Step]:
        """The model's next step, and the operation that code allows of it."""
        if MAILBOX.search(site_host(self.page.url)):
            raise HarnessBlocked("The tab shows a mailbox; its text is not sent to a model")
        final = self.account is None and (
            self.sending(snap)
            or bool(self.result.typed or self.result.uploads or self.chose_field)
            and await self.form_complete(snap)
        )
        try:
            provider = self.setup.chain.position
            started = time.monotonic()
            with self.off_clock():
                step = await self.setup.chain.step(offered, goal, [
                    f for f in self.setup.facts if not experience.is_list(f)], self.history, image,
                                             skipped=frozenset(self.skipped), final=final)
            changed = provider != self.setup.chain.position
            self.charge(step.latency_ms / 1000 if changed else time.monotonic() - started)
            if not self.result.owner_used:
                self.result.owner_used = await self.pressed_since(snap)
        except CallLimit as exc:
            self.result.owner_used |= await used_since(snap)
            raise HarnessStuck(str(exc)) from exc
        except asyncio.CancelledError:  # The time is up, or the request was closed.
            self.result.owner_used |= await used_since(snap)
            raise
        except FormModelError as exc:
            self.result.owner_used |= await used_since(snap)
            for found in self.setup.chain.raised if self.setup.verify_forms else ():
                self.result.judged(found)
            raise HarnessBlocked(str(exc)) from exc
        append_once(self.models, step.model)
        self.result.model = ", ".join(self.models)
        # The verifier judges the page at every step, and each step is of the same form: one
        # concern counts to the end. Off, no judgement is kept and none is asked for later.
        if self.setup.verify_forms:
            self.result.judged(step.concern)
        action, operation = step.action, step.operation
        fact = self.fact(step)
        choosing = operation == "SELECT" or operation == "CLICK" and action and _answers(action)
        if action and operation in {"TYPE_TEXT", "SELECT", "CLICK"} and (
            self.account is None and _owner_control(action)
            or operation == "TYPE_TEXT" and (
                fact is None and not step.written
                or self.account is None and action.get("submits")
            )
            or choosing and (fact is None or await self.unsupported(snap, action, fact))
        ):
            operation = "ASK_OWNER"
        return operation, step

    async def pressed_since(self, snap: Snapshot) -> bool:
        """Whether a key or the mouse was pressed in the page since *snap*. JobPilot itself
        presses nothing while a model is asked."""
        try:
            for frame, state in zip(snap["_frame_refs"], snap["frames"]):
                if state and state["presses"] < await frame.evaluate(
                    "window.__jobpilotHarness?.presses ?? 0"
                ):
                    return True
        except PlaywrightError:
            pass  # The page went on by itself, or was closed: it is read again.
        return False

    def handoff_key(self, snap: Snapshot):
        return (snap["url"], tuple(s["page_key"][0] if s else None for s in snap["frames"]),
                frozenset((a["kind"], a["label"]) for a in snap["actions"]))

    def check_limits(self):
        if self.setup.cancel_event is not None and self.setup.cancel_event.is_set():
            raise HarnessBlocked("Application cancelled")
        if self.result.steps >= self.setup.max_actions:
            raise HarnessStuck("Reached the action limit")

    async def require_fresh(self, snap: Snapshot, action: Control | None = None):
        if not await fresh(self.page, snap, action):
            raise StalePage("Page changed since the decision. Observe again.")

    def note_arrival(self):
        if self.arrival_host is not None and site_host(self.page.url) != self.arrival_host:
            if self.setup.arrived:
                self.setup.arrived(self.page.url)
            self.arrival_host = None

    def watch_popups(self):
        if not self.watching_popups:
            self.watching_popups = True
            self.page.on("popup", lambda tab: self.popups.append((tab, time.monotonic())))

    async def one_tab(self):
        """A form stays in its own tab: what a press opened in another tab is opened here.

        A job page often opens the employer's form in a new tab (live 2026-12-29: the press
        was repeated, two tabs were left open, and the run stopped). The tab that came within
        ten seconds of JobPilot's own press is closed and its address is opened in this tab,
        so that every rule for arriving on a page holds. Any other tab is left alone: the
        owner may have opened it.
        """
        self.watch_popups()
        opened, self.popups = self.popups, []
        mine = [tab for tab, when in opened if 0 <= when - self.pressed_when <= 10]
        for tab in mine[1:]:
            await _close_quietly(tab)
        if not mine:
            return
        tab = mine[0]
        address = ""
        for _ in range(30):
            address = "" if tab.is_closed() else tab.url
            if address.startswith(("http://", "https://")) or tab.is_closed():
                break
            await asyncio.sleep(0.1)
        await _close_quietly(tab)
        if not address.startswith(("http://", "https://")):
            return
        try:
            await self.page.goto(address, wait_until="domcontentloaded", timeout=30_000)
        except PlaywrightError:
            return  # The page did not load: the next look sees where this tab stands.
        await self.note("entry", "the page that the press opened in another tab",
                        "opened in this tab")

    async def before_read(self):
        self.watch_popups()
        self.note_arrival()
        if self.paused_step == self.result.steps:
            await self.one_tab()
            self.note_arrival()
            return
        key = self.page.url, None
        try:
            key = self.page.url, await self.page.evaluate("performance.timeOrigin")
        except PlaywrightError:
            pass  # The page is changing now.
        if self.setup.pause:
            with self.off_clock():
                seconds = max(0, self.setup.pause(self.advance_pause or key != self.last_page))
                self.pause_seconds += seconds
                await asyncio.sleep(seconds)
        self.paused_step, self.last_page = self.result.steps, key
        self.advance_pause = False
        await self.one_tab()
        self.note_arrival()

    async def cookie_refusal(self, snap: Snapshot, action: Control):
        """The control of the same banner that refuses, or only closes, instead of accepting."""
        self.choice_beside = False
        settings = bool(re.fullmatch(r"cookies? settings", _normal(action["full_label"])))
        if not about_cookies(action) or not (settings or COOKIE_ACCEPT.search(action["full_label"])):
            return None
        found = await snap['_frame_refs'][action['frame']].evaluate(r"""node => {
            const c=window.__jobpilotHarness, e=c.nodes.get(node), found=new Map();
            for(let p=e.parentElement;p && !p.matches('body,html');p=p.parentElement) {
                if(p.querySelector('input:not([type=hidden]):not([type=button])'+
                    ':not([type=submit]),textarea,select,[role=combobox]')) break;
                for(const a of p.querySelectorAll('button,a[href],input[type=button],[role=button]'))
                    if(a!==e && c.usable(a) && !a.matches(':disabled') && !found.has(a))
                        found.set(a, [c.ids.get(a), c.guard(a)?.[2] || a.innerText || '']);
                if(p.matches('dialog,[role=dialog],[role=alertdialog]')) break;
                // Here is the banner's own text: what stands further out belongs to the page.
                if(/cookie|traceur/i.test(p.innerText.replace(e.innerText,''))) break;
            }
            return [...found.values()];
        }""", action['node'])
        ranked = []
        for at, (node, name) in enumerate(found):
            rank = refusal_rank(name)
            if rank is None and CLOSES_NOTICE.fullmatch(name.strip()):
                rank = 3
            if rank is not None and node:
                ranked.append((rank, at, node))
        node = min(ranked)[2] if ranked else None
        self.choice_beside = leaves_a_choice(action, [name for _, name in found])
        return next((a for a in snap['actions'] if a['kind'] == 'click' and a.get('node') == node
                     and a['frame'] == action['frame'] and not a.get('submits')
                     and not matches_words(a, SUBMIT_PATTERN)
                     and (not settings or refuses(a) and action.get("layer") == a.get("layer"))), None)

    def filechooser(self, chooser: FileChooser):
        if self.phone is not None:
            return  # The owner acts from the phone page: JobPilot attaches nothing meanwhile.
        self.choosers.append(
            asyncio.create_task(self.answer_chooser(chooser, self.chooser_document))
        )

    async def answer_chooser(self, chooser: FileChooser, opening_document: str | None):
        target = await chooser.element.evaluate(UPLOAD_TARGET)
        # The opening control is a better fallback than a shared parent's text.
        kind = self.document_for(cast(UploadTarget, {**target, "nearby_text": ""}), default=opening_document)
        frame = await chooser.element.owner_frame()
        assert frame is not None  # An element in the page stands in a frame.
        await self.may_enter(frame)
        if target["submits"]:
            raise HarnessBlocked("Attaching a file sends this form: attach it yourself")
        # A file input that stands in the page; one that a script made for the press stands
        # nowhere, and the press of its button counted already. So it did for an input that the
        # site keeps under the body, shown to nobody and in no form (live 2026-12-30): it is
        # the tool of the button in the dialog, not a field of the page behind it.
        if not (self.upload_press and site_policy.by_dialog(frame)
                and await chooser.element.evaluate(
                    "e => e.parentNode===document.body && !e.form && !e.checkVisibility()")):
            await note_work(self.page, chooser.element)
        await chooser.set_files(self.setup.documents[kind] if kind else [], timeout=1000)
        if kind is None:
            raise HarnessBlocked("No document available for the file chooser")
        append_once(self.result.uploads, kind)

    async def drain_choosers(self):
        if self.choosers:
            pending, self.choosers = self.choosers, []
            await asyncio.gather(*pending)

    async def pending_uploads(self, snap: Snapshot):
        empty: dict[str, list[Upload]] = {}
        for upload in snap["uploads"]:
            identity = identity_of(snap, upload)
            if identity in self.attached:
                continue
            if upload["filled"]:
                for asked in self.asked.values():
                    if identity in asked.inputs:  # The site copied the file into this field.
                        asked.fields -= 1
                        self.attached[identity] = asked.last
                continue
            frame = snap["_frame_refs"][upload["frame"]]
            # Snapshot upload labels may include a shared parent's text. Read the
            # input's own accessible name before considering any nearby fallback.
            target = await frame.evaluate(
                f"node => {{ const e = window.__jobpilotHarness?.nodes.get(node); "
                f"return e?.isConnected ? ({UPLOAD_TARGET})(e) : null; }}",
                upload["node"],
            )
            if target is None:
                raise StalePage("Upload changed since observation")
            if target["submits"]:
                self.attached[identity] = Attached()
                append_once(self.result.needs_you, upload["label"])
                continue
            kind = self.document_for(target, single_upload=len(snap["uploads"]) == 1)
            if kind is None and self.writes_letter(target):
                kind = "letter"
            if kind:
                empty.setdefault(kind, []).append(upload)
        return [(upload, kind) for kind, uploads in empty.items()
                for upload in await self.still_asking(snap, kind, uploads)]

    async def still_asking(self, snap: Snapshot, kind: str, empty: list[Upload]) -> list[Upload]:
        """Those of the empty inputs that still need the document; the others are done with.

        Live 2027-01-01: a page put a new input in the place of the old one after each file, and
        got the CV 57 times.
        """
        asked = self.asked.get(kind)
        if asked is None:
            return empty
        file, beside = asked.last.file, set[Identity]()
        for upload in empty:
            identity = identity_of(snap, upload)
            if any(file in line for line in await self.lines_beside(identity)):
                beside.add(identity)
        if asked.step != self.form_step:
            # A later step asks again, unless it shows the file in the field.
            waiting = [u for u in empty if identity_of(snap, u) not in beside]
        else:
            # "Replace CV" after "CV" names the file beside it, another field does not.
            new = {field_name(u) for u in empty if u["own"] and identity_of(snap, u) not in beside}
            asked.fields += len(new - asked.names)
            asked.names |= new
            waiting = sorted(empty, key=lambda u: (
                identity_of(snap, u) in beside, field_name(u) in asked.served,
                identity_of(snap, u) not in asked.inputs,
            ))[:max(0, asked.fields - asked.given)]
            if not waiting and not await self.upload_settled(
                    [identity_of(snap, u) for u in empty], asked.last) and not asked.repeated:
                asked.repeated = True
                asked.fields += 1
                waiting = empty[:1]
        if self.given_files[kind] >= _SAME_FILE_MAX:
            waiting = []
        for upload in empty:
            identity = identity_of(snap, upload)
            if upload in waiting:
                self.attached.pop(identity, None)
            elif len(waiting) == 0 or identity in beside:
                self.attached[identity] = asked.last
        return waiting

    async def upload_settled(self, inputs: list[Identity], last: Attached) -> bool:
        """Whether the page names the file or refuses it, within the time an upload may take."""
        for identity in inputs:
            self.attached[identity] = last
        while True:
            for identity in inputs:
                if await self.upload_shown(identity) or await self.upload_failed(
                        identity, emptied=True):
                    return True
            waited = time.monotonic() - self.uploaded_at
            busy = [line for line in await lines_naming(inputs[0][0], last.file)
                    if UNDER_WAY.search(line)]
            if waited > _UPLOAD_SHOWN_S * (4 if busy else 1):
                return False
            await asyncio.sleep(0.25)

    @staticmethod
    async def lines_beside(identity: Identity) -> list[str]:
        return await identity[0].evaluate(
            f"node => ({UPLOAD_LINES})(window.__jobpilotHarness.nodes.get(node))", identity[2])

    def document_for(self, target: UploadTarget, *, default: str | bool | None = False,
                     single_upload: bool = False):
        """The document that an upload gets, of those at hand."""
        kind = document_for(target, self.setup.documents, default=default,
                            single_upload=single_upload)
        if kind == "letter" and self.wrote_letter and not letter_alone(target):
            return None  # What JobPilot wrote goes only where a letter alone is asked.
        return kind

    def writes_letter(self, target: UploadTarget):
        """Whether JobPilot writes the letter this upload asks for: the page requires it, none
        was given, a model can write one, and no earlier try on this form failed. A letter
        upload that the page does not require stays empty, as an optional field without a
        fact does."""
        return bool(
            self.setup.letter_file is not None and self.setup.writer is not None
            and not self.setup.documents.get("letter") and not self.letter_refused
            and target.get("required") and letter_alone(target)
        )

    async def write_letter(self, snap: Snapshot, upload: Upload):
        """Write the letter that an upload asks for and make it the letter document.

        It is a written text like one typed into a field: the owner reads it in the report, and
        autopilot sends it only with the permission for texts. Without a text, or without a
        valid one-page file of it, the reason is kept and the upload stays for the owner.
        """
        label = self.setup.account_flow.clean(upload["label"])
        made, text = None, await self.written_text(snap, upload, file=True)
        if not text:
            self.letter_refused = "the CV and profile did not give a text"
        else:
            assert self.setup.letter_file is not None
            try:
                made = await self.setup.letter_file(text)
            except Exception as exc:  # noqa: BLE001 - no letter file never stops a form
                self.letter_refused = (
                    isinstance(exc, LetterError) and str(exc)) or "the file could not be made"
                logger.warning("No letter file: %s", type(exc).__name__)
        if made is None:
            await self.note("write", label, f"no letter file: {self.letter_refused}")
            return
        # The page shows the name of the file beside this label, never the text: with the name
        # in the question, a summary line "label: file name" is not read as another answer.
        entry = Answer(question=f"{label} (file {made.path.name})", options=[],
                           value=made.text, fact_id=None, new=True, file=made.path.name)
        if self.text_model:
            entry["model"] = self.text_model
        await self.note_above(entry, snap["_frame_refs"][upload["frame"]], upload["node"])
        # The text is on record before the file can be attached: never one without the other.
        self.result.answers_used.append(entry)
        append_once(self.result.written, label)
        self.setup.documents["letter"], self.wrote_letter = made.path, True
        await self.note("write", label, "letter file made", value=made.text)

    async def upload_documents(self, snap: Snapshot):
        changed = False
        while True:
            pending = await self.pending_uploads(snap)
            if not pending:
                return changed
            candidate, kind = pending[0]
            self.check_limits()
            if kind not in self.setup.documents:
                # The page had the time of a model call to change: it is read again, and so is
                # the list of what to attach, with the letter in it or without.
                await self.write_letter(snap, candidate)
                changed, snap = True, await self.observation()
                continue
            await self.may_enter(snap["_frame_refs"][candidate["frame"]])
            await self.note_input(snap, candidate)
            if self.result.doubt.upload is None:
                self.result.doubt = replace(self.result.doubt, upload=await self.page_before(
                    place=await step_place(self.page.main_frame)))
            identity, file = identity_of(snap, candidate), self.setup.documents[kind].name
            record = Attached(kind, file, tuple(await self.lines_beside(identity)),
                              tuple(await lines_naming(identity[0], file)))
            await attach(self.page, snap, candidate, self.setup.documents[kind])
            self.uploaded_at = time.monotonic()
            self.given_files[kind] += 1
            self.attached[identity] = record
            asked = self.asked.get(kind)
            if asked is None or asked.step != self.form_step:
                fields = [upload for upload, document in pending if document == kind]
                asked = self.asked[kind] = Asked(
                    self.form_step, len(fields), record,
                    inputs={identity_of(snap, upload) for upload in fields},
                    names={field_name(upload) for upload in fields})
            asked.last, asked.given = record, asked.given + 1
            if candidate["own"]:
                asked.served.add(field_name(candidate))
            append_once(self.result.uploads, kind)
            await self.stop_if_sent()
            self.took_step("upload", candidate["label"], changed=True)
            await self.note("upload", kind, "attached", changed=True)
            changed = True
            snap = await self.observation()

    async def upload_by_button(self, snap: Snapshot):
        """Attach a document through the page's own upload button, where no file input is.

        Seen live 2026-12-29: the CV step of a job board's own form offers the files that the
        site stores and a button "Upload resume"; the page holds no file input. The CV of this
        job never went in, and the site's choice was left to the owner. The button is pressed
        by code, as a file input is filled by code: only on a form, only for a document that is
        at hand and not attached yet, only when exactly one button asks for it, and once.
        """
        if self.late_chooser or not self.form_context(snap):
            return False
        for kind, words, other in (("cv", CV, LETTER), ("letter", LETTER, CV)):
            if kind not in self.setup.documents or kind in self.result.uploads:
                continue
            buttons = [
                a for a in controls(snap)
                if a["kind"] == "click" and a.get("role") == "button"
                and not a.get("submits") and not a.get("opens_page") and not self.sends(a)
                and UPLOAD_BUTTON.search(a["full_label"]) and words.search(a["full_label"])
                and not other.search(a["full_label"]) and not self.partners_way(a)
            ]
            if buttons:
                # Seen: a later step of JobPilot may scroll it away again, and then it is
                # looked for again. The limit is for a page that never brings it into view.
                self.revealed_uploads = [k for k in self.revealed_uploads if k != kind]
            if not buttons and self.revealed_uploads.count(kind) < 2:
                # Looked for in the page itself, at every look: the step of the files may come
                # late in the form. Scrolled to at most twice; the next look lists it.
                for index, frame in enumerate(snap["_frame_refs"]):
                    if snap["frames"][index] is None:
                        continue
                    try:
                        wanted = [UPLOAD_BUTTON.pattern, words.pattern, other.pattern]
                        if await frame.evaluate(
                                REVEAL_UPLOAD, [*wanted, site_policy.by_dialog(frame)]):
                            self.revealed_uploads.append(kind)
                            await self.note_dialog()
                            return True
                    except PlaywrightError:
                        continue
            if len(buttons) != 1 or identity_of(snap, buttons[0]) in self.pressed_uploads:
                continue
            action = buttons[0]
            self.check_limits()
            # Counted as pressed only once the page is known to be the one that was looked at:
            # a page that changed in between gets its press at the next look (live 2026-12-30).
            await self.require_fresh(snap, action)
            self.pressed_uploads.add(identity_of(snap, action))
            name = self.setup.documents[kind].name
            # A stored file may bear the same name, and a page may name the file in an error:
            # where the page lists stored files, the upload must add an entry to that list.
            before = await self.page.main_frame.evaluate(NAMED_HERE, name)
            listed = await self.page.main_frame.evaluate(STORED_FILES)
            if self.page.main_frame in snap["_frame_refs"]:
                index = snap["_frame_refs"].index(self.page.main_frame)
                if snap["frames"][index] is not None:
                    self.listed_at_upload |= {identity_of(
                        snap, {"frame": index, "node": entry["node"]}) for entry in listed}
            self.chooser_document, self.upload_press = kind, True
            try:
                self.pressed_when = time.monotonic()
                await act(self.page, snap, action, answer=True)  # an upload is work on the form
                for _ in range(20):  # The chooser opens a moment after the press.
                    if self.choosers:
                        break
                    await asyncio.sleep(0.1)
                await self.drain_choosers()
            except StalePage:
                # The page changed while JobPilot read it at its human pace: nothing was
                # pressed, and the button gets its press at the next look.
                if not self.choosers and kind not in self.result.uploads:
                    self.pressed_uploads.discard(identity_of(snap, action))
                raise
            finally:
                self.chooser_document, self.upload_press = "cv", False
            await self.stop_if_sent()
            self.took_step("upload", action["label"], changed=True)
            if kind not in self.result.uploads:
                await self.note("upload", kind, "the button opened no file chooser")
                # A chooser that opens late gets this document, so no other button is pressed.
                self.late_chooser, self.chooser_document = True, kind
                return True
            self.uploaded_at = time.monotonic()
            shown = False
            for _ in range(int(_UPLOAD_SHOWN_S / 0.25)):
                files = await self.page.main_frame.evaluate(STORED_FILES)
                # By the entries of a list only on the form of a job site that was read
                # live. Elsewhere the page must show the name once more, as before: an
                # entry may bear a name that nobody is shown.
                if (listed or files) and site_policy.by_dialog(self.page.main_frame):
                    shown = entries_named(files, name) == entries_named(listed, name) + 1
                    self.result.site_rules = self.result.site_rules or shown
                else:
                    shown = await self.page.main_frame.evaluate(NAMED_HERE, name) > before
                if shown:
                    break
                await asyncio.sleep(0.25)
            if shown:
                self.own_files.add(name)
                self.await_list = True
            await self.note("upload", kind, "attached through the page's button" if shown else
                            "given to the page's button; the page does not show it", changed=True)
            return True
        return False

    async def keep_own_files(self, snap: Snapshot):
        """A list of stored files is settled once the file JobPilot uploaded is the chosen one.

        The other files of the list are the site's, not a question for the form model, and the
        chosen one is no value "filled by the site". With another file chosen, or two, nothing
        is claimed and the list stays as any choice that the site made. The list is read in the
        page: it may stand in a scrolling box, with the chosen file out of sight.
        """
        if not self.own_files:
            return
        self.own_chosen = False
        for index, frame in enumerate(snap["_frame_refs"]):
            state = snap["frames"][index]
            if state is None:
                continue
            try:
                files = await frame.evaluate(STORED_FILES)
            except PlaywrightError:
                continue  # It is loading another page; the freshness checks see that.
            chosen = [entry for entry in files if entry["checked"]]
            self.own_chosen |= any(entry["name"] in self.own_files for entry in chosen)
            if len(chosen) != 1 or chosen[0]["name"] not in self.own_files:
                continue
            if entries_named(files, chosen[0]["name"]) != 1:
                continue  # Two files of that name: which one is chosen cannot be told.
            group = frame, chosen[0]["group"]
            if self.await_list:
                self.own_lists.add(group)
                self.await_list = False
            elif group not in self.own_lists:
                continue  # Not the list that the upload went to.
            names = {entry["name"] for entry in files}
            listed: set[Identity] = set()
            for entry in files:
                identity = frame, state["page_key"][0], entry["node"]
                listed.add(identity)
                self.excluded.add(identity)
                self.skipped_clicks.add(identity)
                self.site_values.pop(identity, None)
            for action in controls(snap):
                if action["kind"] != "click" or action["frame"] != index:
                    continue
                identity = identity_of(snap, action)
                if identity not in listed and any(
                        name in action.get("full_label", "") for name in names):
                    self.skipped_clicks.add(identity)  # The card of a file, or its download link.
            own = frame, state["page_key"][0], chosen[0]["node"]
            if own not in self.read_back:
                self.read_back[own] = "choice", chosen[0]["name"], chosen[0]["name"]
            # What follows excuses the other files of the list. Only on the own form of a
            # job site that was read live: elsewhere a stored file that a page lists holds
            # the form, as it did before lists were read.
            if not site_policy.by_dialog(frame):
                continue
            # The site may draw the list again: what an element of before showed went with it.
            # Only a choice of the list as it stood at the upload: a file that the site chose
            # in another list, on this step or an earlier one, stays the site's choice.
            for identity, (value, _) in list(self.site_values.items()):
                if identity in self.listed_at_upload and any(
                        value == f"{name}: {name}" for name in names):
                    self.site_values.pop(identity)
            self.result.site_rules = True
            for name in sorted(names):
                append_once(self.result.stored_files, name)
            self.result.own_entries |= listed
            # The file that the site had chosen there was counted as a value nobody was
            # shown, while the list stood so: only where every choice that showed it so was
            # one of that list. The same name chosen in another list stays what it was.
            was = {name for name in names if self.unlisted_at.get(name)
                   and self.unlisted_at[name] <= self.listed_at_upload}
            self.result.unlisted[:] = [n for n in self.result.unlisted if n not in was]

    def charge(self, seconds: float):
        """Count the useful part of a model call; a provider that failed costs no work time."""
        self.off_seconds -= seconds
        if self.timeout is not None and (until := self.timeout.when()) is not None:
            deadline = until - seconds
            self.timeout.reschedule(deadline)
            if deadline <= asyncio.get_running_loop().time():
                raise HarnessStuck("Harness work time limit reached")

    @contextmanager
    def off_clock(self):
        outer = self.off_depth == 0
        self.off_depth += 1
        started, deadline = time.monotonic(), self.timeout.when() if self.timeout else None
        remaining = deadline and deadline - asyncio.get_running_loop().time()
        if outer and self.timeout is not None:
            self.timeout.reschedule(None)
        try:
            yield
        finally:
            self.off_depth -= 1
            if outer:
                self.off_seconds += time.monotonic() - started
                if self.timeout is not None and not self.timeout.expired():
                    self.timeout.reschedule(asyncio.get_running_loop().time() + remaining
                                            if remaining is not None else None)

    @contextmanager
    def owner_time(self):
        with self.off_clock(), owner_answers(self.page):
            yield

    @asynccontextmanager
    async def phone_link(self, kind: str):
        """A link for the owner's phone while this wait lasts; None when it is switched off.

        From here to the owner's Done no model is asked, and JobPilot does nothing in the tab.
        """
        phone = None
        if self.setup.open_phone is not None:
            try:
                phone = await self.setup.open_phone(self.page, kind)
            except Exception as exc:  # noqa: BLE001 - the wait goes on without a link
                logger.warning("No phone link for this wait: %s", type(exc).__name__)
        self.phone = phone
        try:
            yield phone
        finally:
            self.phone = None
            if phone is not None:
                phone.end()

    def owner_wait_s(self, phone: Handover | None):
        """How long the owner has: with a phone link, as long as the link works.

        A few pauses more, so that a page the owner changed without pressing Done is read once.
        """
        seconds = self.setup.handoff_s or HANDOFF_TIMEOUT_S
        if phone is None:
            return seconds
        return max(seconds, phone.seconds_left + _LINK_ENDED_POLLS * _POLL_SECONDS)

    async def owner_pause(self, phone: Handover | None):
        """One pause of a wait. True when the owner pressed Done on the phone page."""
        if phone is None:
            await asyncio.sleep(_POLL_SECONDS)
            return False
        if await phone.wait(_POLL_SECONDS):
            return True
        if self.page.is_closed():
            raise HarnessBlocked("Application tab closed during owner hand-off")
        return False

    def only_captcha(self, report: ReadyReport) -> bool:
        """Whether an open CAPTCHA is all that this form lacks. A send button may wait for it."""
        rest = [m for m in report.missing if m != "CAPTCHA" and m != self.waiting_button(report)]
        return ("CAPTCHA" in report.missing and not rest and not report.invalid
                and not report.not_read_back and not report.next_step
                and report.cv is not False and not self.result.maybe_sent)

    @staticmethod
    def waiting_button(report: ReadyReport) -> str:
        return next((m for m in report.missing if m.endswith('" is still disabled')), "")

    async def solve_captcha(self, report: ReadyReport) -> bool:
        """One automated try, as the last thing before JobPilot sends the form by itself.

        Only when ``may_solve`` says that nothing else holds the form: the widget's own script
        may send it. So whatever is pressed, submitted or posted meanwhile, by that script or by
        the owner, counts as a send. After a failed try the CAPTCHA is the owner's.
        """
        if self.setup.may_solve is None or self.captcha_tried or not self.only_captcha(report):
            return False
        label = self.waiting_button(report).split('"')[1:2]
        if not await self.setup.may_solve(self.result, label[0] if label else ""):
            return False
        self.captcha_tried = True
        # It goes on after the try, until the click: the widget's script may send a little later.
        watch = self.result.send_watch = await SendWatch.start(self.page)
        with self.off_clock(), suppress(TimeoutError):
            async with asyncio.timeout(_CAPTCHA_TRY_S):
                watch.answers.add(await try_solver(self.page, self.setup.job_id))
        solved = any(watch.answers)
        await asyncio.sleep(_CAPTCHA_SETTLE_S)
        if await watch.sent():
            self.suspect("page")
            raise HarnessBlocked(_MAY_HAVE_SENT)
        # The page says whether it is done, not the solver.
        solved = solved and not await captcha_open(self.page)
        await self.note("check", "captcha", "solved" if solved else "left to the owner")
        return solved

    async def handoff(self, kind: str, note: str = ""):
        async with self.phone_link("signin" if kind == "login_wall" else "captcha") as phone:
            watch = await SendWatch.start(self.page) if (
                kind == "captcha" and self.result.typed) else None
            try:
                await self.owner_handoff(kind, note, phone)
            finally:
                if watch is not None:
                    watch.stop()
                    # He may have pressed more than the CAPTCHA.
                    self.result.owner_used |= await watch.sent()

    async def owner_handoff(self, kind: str, note: str, phone: Handover | None):
        self.open_guard()
        self.entered = None
        self.idle, self.mark, self.acted = 0, None, False  # The owner's turn is no idle step.
        await self.note("owner", "sign-in" if kind == "login_wall" else "captcha", "waiting")
        # The end of the wait is read from the page, never asked of a model.
        baseline = self.handoff_key(await self.observation())
        challenge = kind == "captcha" and await captcha_open(self.page)
        closed = 0
        host = self.setup.account_flow.clean(site_host(self.setup.account_flow.login_url or self.page.url))
        if kind == "login_wall":
            self.result.login_host = host
            self.result.login_note = self.setup.account_flow.clean(note)
        try:
            with self.owner_time():
                async with asyncio.timeout(self.owner_wait_s(phone)):
                    if self.setup.notify is not None:
                        await self.setup.notify(
                            "login" if kind == "login_wall" else "captcha",
                            f"{'Sign-in needed' if kind == 'login_wall' else 'Captcha'} on {host}"
                            + (f": {self.setup.account_flow.clean(note)}" if note else ""),
                        )
                    while True:
                        self.check_limits()
                        if await self.owner_pause(phone):
                            # Done: the loop reads the page again, as after any hand-over.
                            self.result.login_host = self.result.login_note = ""
                            return
                        if phone is not None and phone.opened and phone.live:
                            continue  # The owner is in the tab: nothing is read until Done.
                        if google_host(self.page.url) or (
                                await self.setup.account_flow.detect(self.page) is not None):
                            continue
                        snap = await self.observation()
                        if kind == "login_wall" and snap["private_boxes"]:
                            continue
                        if challenge:
                            closed = 0 if await captcha_open(self.page) else closed + 1
                        if self.handoff_key(snap) != baseline or closed >= 2:
                            self.result.login_host = self.result.login_note = ""
                            return
        except TimeoutError as exc:
            if kind == "captcha":
                self.result.waiting_for = "captcha"
            raise HarnessBlocked("Owner hand-off timed out") from exc

    async def page_baseline(self, action: Control) -> Baseline:
        """What the page shows before an advance click, by JobPilot or by the owner."""
        watch = await watch_step(self.page, action)
        return watch, {
            frame: (frame.url, await verification.page_text(frame)) for frame in self.page.frames
        }

    async def advanced(self, watch: tuple[str, Frame, StepPlace]):
        """Whether a clicked advance control led anywhere within the allowed time."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + _ADVANCE_WAIT_S
        while True:
            self.check_limits()
            try:
                if await step_changed(self.page, watch):
                    return True
            except PlaywrightError:
                if self.page.is_closed():
                    raise
            if loop.time() >= deadline:
                return False
            await asyncio.sleep(_ADVANCE_POLL_S)

    async def page_before(self, texts: dict[Frame, tuple[str, str | None]] | None = None,
                          place: StepPlace | None = None, proven: bool = False, link_from: str = ""):
        """The page before something that may send, so that a later page can settle the doubt."""
        if texts is None:
            texts = {frame: (frame.url, await verification.page_text(frame))
                     for frame in self.page.frames}
        return PageBefore(texts, await field_keys(self.page), place, proven, link_from)

    async def sent_by_upload(self):
        """Mark the run when the page thanks, or drops the whole form, after a file went in.

        A script can send the form with the file and leaves no submit event behind.
        """
        before = self.result.doubt.upload
        if before is None or self.result.maybe_sent:
            return
        fields = {key for key in before.fields if json.loads(key)[0] != "file"}
        sent = bool(fields) and not fields & await field_keys(self.page)
        for frame in self.page.frames:
            _, old = before.texts.get(frame, ("", ""))
            text = await verification.page_text(frame) or ""
            sent |= any(
                len(line) <= 120 and line not in (old or "") and FINISHED.search(line)
                and (APPLICATION.search(line) or not re.search(r"\bcv\b|résumé|resume|lebenslauf|"
                                                                r"files?\b|fichier|datei", line, re.I))
                and not any(a.file and a.file in line for a in self.attached.values())
                for line in text.splitlines())
        if sent:
            self.suspect("page", page=before, upload=None)

    def review_activity(self, request: Request):
        if request.method not in {"GET", "HEAD", "OPTIONS"} or request.is_navigation_request():
            self.reviewing = None

    async def final_review(self, snap: Snapshot, press: PageBefore) -> bool:
        """A missing step bar can be replaced by a *new* named review in the same
        dialog. Only after a guarded Review click with no intervening write.
        """
        if (not self.reviewing or self.reviewing[0] is not press or self.result.owner_used
                or self.result.owner_pressed or self.result.doubt.by != "press"):
            return False
        frame = self.page.main_frame
        before_url, text = press.texts.get(frame, ("", None))
        if (not text or before_url != frame.url or re.search(
                r"review your application|récapitulatif de votre candidature|bewerbung überprüfen",
                text, re.I)):
            return False
        buttons = [a for a in controls(snap) if a["kind"] == "click" and self.sends(a)]
        if len(buttons) != 1 or buttons[0]["frame"] != 0:
            return False
        shown = await on_node(identity_of(snap, buttons[0]), r"""
            const dialog=e.closest('dialog,[role=dialog],[aria-modal=true]');
            const label=(e.innerText || e.getAttribute('aria-label') || '').trim();
            return performance.timeOrigin===arg && !c.submitted && dialog && c.usable(e) &&
              !e.matches(':disabled,[aria-disabled=true]') &&
              /^(?:submit application|envoyer (?:ma |la )?candidature|bewerbung absenden)$/i.test(label) &&
              [...dialog.querySelectorAll('h1,h2,h3,h4,[role=heading]')].some(h=>
                c.usable(h) && /^(?:review your application|récapitulatif de votre candidature|bewerbung überprüfen)$/i
                  .test(h.innerText.trim()));
        """, self.reviewing[1])
        return bool(shown and self.reviewing)

    async def settle_press(self, snap: Snapshot):
        """Drop the doubt when the page shows that the last press sent nothing.

        A moved step bar alone may be the recruitment process, and a new field alone may be on
        a thank-you page. After a step two signs are needed: the bar and a new field, or, when
        the bar had proved the button harmless, a button that sends and one of the two. A button
        that names the application is such a sign too: nobody sends it twice.
        """
        press = self.result.doubt.page
        if press is None or self.account is not None or self.result.doubt.reason == "new possible confirmation text":
            return
        for frame in self.page.frames:
            url, text = press.texts.get(frame, (snap["url"], None))
            check = await verification.verify_page(frame, before_url=url, before_text=text)
            if check.outcome == "confirmed":
                self.result.doubt = replace(self.result.doubt, page=None, reason="confirmation seen")
                return
            after = await verification.page_text(frame) or ""
            # A review may repeat the applicant's entire letter, including its
            # closing thanks. Never suppress the verifier above, a fragment,
            # a second copy, or anything on another page or in another frame.
            if (press.proven and press.place and frame in press.texts and frame.url == url
                    and (re.search(r"review your application|récapitulatif de votre candidature|bewerbung überprüfen",
                                   after, re.I) or any(
                        a["kind"] == "click" and self.sends(a)
                        and snap["_frame_refs"][a["frame"]] == frame for a in controls(snap)))):
                for key in self.result.passed:
                    field = self.result.typed.get(key)
                    if not field or field["source"] != "written" or not key.startswith(
                            f"{snap['_frame_refs'].index(frame)}:"):
                        continue
                    value = field["value"].strip()
                    if len(value) >= 60 and FINISHED.search(value):
                        after = ("\n" + after + "\n").replace(f"\n{value}\n", "\n", 1)
            if any(len(line) <= 120 and line not in (text or "") and FINISHED.search(line)
                   for line in after.splitlines()):
                self.result.doubt = replace(self.result.doubt, reason="new possible confirmation text")
                return
        more = bool(await field_keys(self.page) - press.fields)
        if press.place is None:
            settled = more or bool(press.link_from) and (
                self.page.url.split("#")[0] != press.link_from.split("#")[0])
        else:
            places = [await step_place(frame) for frame in self.page.frames]
            moved = any(moved_on(press.place, place) for place in places)
            sends = [a["label"] for a in controls(snap) if a["kind"] == "click"
                     and self.sends(a) and not SURVEY.search(a["label"])]
            # On a last step without a button that sends, there is nothing left to send.
            settled = (sends or not any(place.last() for place in places)) and more + moved + bool(
                sends and (press.proven or any(map(APPLICATION.search, sends)))) >= 2
            if not settled and sends and await self.final_review(snap, press):
                await self.note("check", "Review", "new review and final button after navigation within the form")
                settled = True
            if not settled:
                reason = f"step changed={moved}, new field={more}, send button={bool(sends)}"
                self.result.doubt = replace(self.result.doubt, reason=reason)
        if settled:
            self.result.doubt = replace(self.result.doubt, by="", page=None, reason="")

    def own_fields(self) -> list[Reading]:
        """The fields of the application form that the last ready check still found."""
        answered = {*self.read_back, *self.attached, *self.answer_nodes.values(), *(
            identity_of(snap, action) for snap, action, _ in self.questions.values())}
        own = [a for identity, (_, a, _) in self.ready_fields.items() if identity in answered]
        if len(own) == 1 and re.search(r"mail|newsletter", name_of(own[0]), re.I):
            return []  # The newsletter of a thank-you page.
        return own

    async def empty_required(self, snap: Snapshot):
        """Whether a required field of this step, which JobPilot could fill, is still empty."""
        for action in controls(snap):
            if action.get("required") and (
                self.question_key(snap, action) not in self.questions
            ) and (action["kind"] in {"fill", "select"} or action.get("role") == "radio") and (
                action.get("role") != "combobox" and "expanded" not in action
            ) and await self.unanswered(snap, action):
                return True
        return False

    async def gaps(self, snap: Snapshot) -> list[tuple[Identity, Reading] | None]:
        """The required fields of this step that are empty, also those out of view.

        A field that is left to the owner is not among them: its question keeps the step. A
        field that the page refused counts until it holds something else. On the own form of a
        job site that was read live, the older look at the visible part decides.
        """
        if self.account is not None:
            return []
        if site_policy.dialog_form(self.page.url):
            return [None] if await self.empty_required(snap) else []
        found: list[tuple[Identity, Reading] | None] = []
        keys: set[Key] = set()
        for action in [*controls(snap), *snap.get("beyond", ())]:
            if not (
                action.get("kind") in {"fill", "select", "unlisted"}
                or action.get("role") in CHOICE_ROLES | {"combobox"}
                or action.get("role") == "button" and "nearby" in action
            ):
                continue
            identity = identity_of(snap, action)
            if not action.get("required") and identity not in self.refused:
                continue
            key = self.question_key(snap, action)
            if key in keys or key in self.questions or control_key(snap, action) in self.skipped:
                continue
            keys.add(key)
            if await self.is_empty(snap, action) or identity in self.refused and (
                    self.refused[identity] == await self.held_value(identity)):
                found.append((identity, action))
        return found

    async def is_empty(self, snap: Snapshot, action: Reading) -> bool:
        """Whether a field shows no answer, judged by the page and not by who gave it."""
        if action.get("kind") == "unlisted":
            return True
        value = action.get("current_value", action.get("value")) or ""
        if action.get("kind") == "select" and PLACEHOLDER.search(value):
            return True
        if not await self.unanswered(snap, action):
            return False
        if action.get("role") != "combobox" and "expanded" not in action or (
                action.get("kind") == "select" or action.get("picker")):
            return True
        if action.get("role") not in CHOICE_ROLES and value and not PLACEHOLDER.search(value):
            return False  # A drawn list shows its choice as its own words.
        frame, _, node = identity_of(snap, action)
        if await frame.evaluate(
                f"node => ({LIST_VALUE})(window.__jobpilotHarness.nodes.get(node))", node):
            return False
        index, _ = self.answers.get(self.question_key(snap, action), (None, None))
        return index is None or not await frame.evaluate(
            f"([node,value]) => ({OPTION_SHOWN})(window.__jobpilotHarness.nodes.get(node),value)",
            [node, self.result.answers_used[index]["value"]])

    async def held_value(self, identity: Identity):
        """What a field holds now, in a form that can be compared; None when it is gone."""
        return await on_node(identity, """
                const set=e.type==='radio' && e.name ? [...e.getRootNode().querySelectorAll(
                    'input[type=radio]')].filter(r=>r.name===e.name && r.form===e.form) : [e];
                return JSON.stringify([c.picker?.(e)?.chosen ?? null, set.map(r=>[r.checked===true,
                    r.getAttribute('aria-checked'), r.getAttribute('aria-pressed')]),
                    ['radio','checkbox'].includes(e.type) ? '' : e.value ?? '',
                    'value' in e && e.value ? '' : e.innerText || '']);""")

    async def show_field(self, identity: Identity) -> bool:
        """Bring a field into view and let the model work on it again."""
        self.excluded.discard(identity)
        self.skipped_clicks.discard(identity)
        return bool(await on_node(identity, "e = c.anchor(e);" + SHOW))

    async def reveal(self, snap: Snapshot, gaps: list[tuple[Identity, Reading] | None]) -> bool:
        """Before a step is left: bring an empty required field into view, once for a field.

        Live 2026-12-30: "Next" was pressed with a required field below the visible part. The
        next look lists the field, and it is answered, or becomes a question for the owner.
        """
        beyond = {identity_of(snap, a) for a in snap.get("beyond", ())}
        for gap in gaps:
            if gap is None or gap[0] not in beyond or gap[0] in self.revealed:
                continue
            identity, action = gap
            self.revealed.add(identity)
            if not await self.show_field(identity):
                continue
            self.going_on, self.paused_step = False, -1
            self.took_step("check", f"Not finished. still empty: {name_of(action)}",
                           skipped=True, counts=False)
            await self.note("check", name_of(action), "a required field out of view is empty")
            return True
        return False

    async def marks(self) -> set[Identity] | None:
        """The fields that the page marks as wrong now; None when a frame cannot be read."""
        found: set[Identity] = set()
        try:
            for frame in self.page.frames:
                document, nodes = await frame.evaluate(
                    "() => [performance.timeOrigin, "
                    "(window.__jobpilotHarness?.refusedFields?.() || []).map(f => f.node)]")
                found |= {(frame, document, node) for node in nodes}
        except PlaywrightError:
            return None
        return found

    async def refused_step(self, snap: Snapshot, action: Control,
                           before: dict[Frame, tuple[str, str | None]],
                           marked: set[Identity] | None) -> list[tuple[Identity, Refused]]:
        """The fields that the page marks as wrong on a step that is surely not the last one.

        Then a press of its button sent nothing: the page says what is wrong, on the same
        step, and its step bar still shows that another step follows. Empty in any doubt.
        *before*: the address and text of each frame before the press. *marked*: the fields
        that were marked before it. A mark that stood there already says nothing about this
        press, so one of them must be new.
        """
        if self.account is not None or marked is None or (
                site_policy.dialog_form(self.page.url)):
            return []
        try:
            if await self.left_page(snap, action):
                return []
            frame = snap["_frame_refs"][action["frame"]]
            place = await step_place(frame, action["node"])
            if place.last() or not await self.step_follows(action):
                return []
            found: list[tuple[Identity, Refused]] = []
            for index, current in enumerate(snap["_frame_refs"]):
                if current not in self.page.frames:
                    return []
                url, text = before.get(current, (current.url, None))
                check = await verification.verify_page(
                    current, before_url=url, before_text=text)
                if check.outcome == "confirmed":
                    return []
                state = snap["frames"][index]
                if state is None or not await on_show(current):
                    continue
                found += [((current, state["page_key"][0], item["node"]), item)
                          for item in await current.evaluate(
                              "() => window.__jobpilotHarness?.refusedFields?.() || []")]
            return found if any(identity not in marked for identity, _ in found) else []
        except PlaywrightError:
            return []  # The page is changing: nobody can say that it refused the step.

    async def give_back(self, refused: list[tuple[Identity, Refused]]) -> bool:
        """Let the model answer once more what the page refused; False when nothing is left."""
        if self.corrected:
            return False
        left = {}
        for key, (seen, asked, entry) in self.questions.items():
            left[key] = left[identity_of(seen, asked)] = entry
        mine = [(identity, item) for identity, item in refused if identity not in left]
        if not mine:
            return False
        for identity, _ in refused:
            if identity in left:  # The page wants an answer: the step waits for the owner's.
                left[identity]["required"] = True
        self.corrected = True
        for identity, _ in mine:
            self.excluded.discard(identity)
            self.skipped_clicks.discard(identity)
            self.searched.discard(identity)
            self.refused[identity] = await self.held_value(identity)
        self.took_step("check", "The page did not go on. Wrong or empty: " + "; ".join(
            f"{item['name']}{': ' + item['error'] if item['error'] else ''}"
            for _, item in mine)[:600], skipped=True, counts=False)
        await self.note("check", ", ".join(item["name"] for _, item in mine),
                        "the page refused the step for these fields")
        await self.show_field(mine[0][0])
        self.paused_step = -1
        return True

    async def leave_refused(self, refused: list[tuple[Identity, Refused]]) -> str:
        """Each refused field becomes a question for the owner, with the words of the page."""
        self.blocking = []
        for identity, item in refused:
            await self.show_field(identity)
            snap = await self.observation()
            action = next((a for a in controls(snap)
                           if identity_of(snap, a) == identity), None)
            entry = None
            if action is not None:
                await self.leave_question(snap, action)
                entry = self.questions.get(self.question_key(snap, action), (None,) * 3)[2]
            if entry is None:
                entry = open_question(item["name"])
                self.result.open_questions.append(entry)
                append_once(self.result.needs_you, item["name"])
            entry["settled"] = False
            if item["error"]:
                entry.setdefault("note", item["error"])
            append_once(self.blocking, entry)
        return "the page refuses this step: " + "; ".join(
            f'"{item["name"]}"' + (f" ({item['error']})" if item["error"] else "")
            for _, item in refused)[:400]

    async def owner_advance(self, snap: Snapshot, action: Control,
                            baseline: Baseline | None = None, again: bool = False) -> str:
        """Wait for the owner's press: "confirmed", "changed", or anything else at the limit.

        A press can send the application without any visible change, so the evidence stays
        set in every case: the runner must never fill the same form again.
        """
        self.open_guard()
        doubted = self.result.maybe_sent
        self.suspect("press", upload=None)
        self.result.report = None  # Of an earlier check.
        self.entered = None
        self.idle, self.mark, self.acted = 0, None, False  # The owner's turn is no idle step.
        if baseline is not None:
            self.result.press_why = "JobPilot pressed it and the step did not move on"
        await self.note("owner", target_of(action), "waiting for the owner's press" + (
            f": {self.result.press_why}" if self.result.press_why else ""))
        identity = identity_of(snap, action)
        with self.owner_time():
            initialized = False

            async def poll():
                self.check_limits()
                if self.page.is_closed():
                    raise HarnessBlocked("Application tab closed during owner advance")
                for frame in self.page.frames:
                    url, text = before.get(frame, (watch[0], None))
                    check = await verification.verify_page(frame, before_url=url, before_text=text)
                    if check.outcome == "confirmed":
                        return "confirmed"
                try:
                    return "changed" if await step_changed(self.page, watch) else "unchanged"
                except PlaywrightError:
                    if self.page.is_closed():
                        raise HarnessBlocked("Application tab closed during owner advance")
                    return "unreadable"

            async def last_read():
                try:
                    async with asyncio.timeout(_LAST_READ_S):
                        outcome = await poll()
                        if outcome == "unchanged":
                            # JobPilot's own press counts too: it may have sent the form.
                            self.result.owner_pressed = (
                                baseline is not None or await was_pressed(self.page))
                            current = await self.observation()
                            self.result.submit_action = next(
                                (a for a in controls(current) if a["kind"] == "click"
                                 and identity_of(current, a) == identity), action,
                            )
                        if outcome == "changed":
                            for question in self.blocking:
                                question["settled"] = True
                        return outcome
                except TimeoutError:
                    return "unreadable"

            try:
                async with asyncio.timeout(self.setup.handoff_s or HANDOFF_TIMEOUT_S) as timeout:
                    watch, before = baseline or await self.page_baseline(action)
                    initialized = True
                    if not doubted:
                        self.suspect("press", page=await self.page_before(before, watch[2]))
                    await watch_press(self.page, action)
                    async with self.phone_link("press") as phone:
                        if phone is not None:
                            timeout.reschedule(
                                asyncio.get_running_loop().time() + self.owner_wait_s(phone))
                        if self.setup.notify is not None:
                            label = self.setup.account_flow.clean(action["label"])
                            host = self.setup.account_flow.clean(site_host(self.page.url))
                            await self.setup.notify(
                                "advance",
                                f'JobPilot pressed "{label}" on {host} and the page did not '
                                "react. Look at the open tab before you press it again"
                                if baseline else
                                f'JobPilot pressed "{label}" on {host} and the step did not '
                                "change. Look at the open tab before you press it again; "
                                "JobPilot continues after it" if again else
                                ("Answer the open questions, then press" if self.blocking
                                 else "Press")
                                + f' "{label}" on {host} in the open tab; '
                                'JobPilot continues after it',
                            )
                        done = False
                        while True:
                            # While the owner is in the tab from the phone, nothing is read.
                            if done or phone is None or not (phone.opened and phone.live):
                                outcome = await poll()
                                if outcome in {"confirmed", "changed"}:
                                    if outcome == "changed":
                                        self.paused_step = -1
                                        self.advance_pause = True
                                        self.pass_step()
                                        for question in self.blocking:
                                            question["settled"] = True
                                    return outcome
                                if done:  # Done, and the step is the same: as at the limit.
                                    return await last_read()
                            done = await self.owner_pause(phone)
            except TimeoutError:
                if not timeout.expired():
                    raise
                if not initialized:
                    return "unreadable"
                return await last_read()

    def pass_step(self):
        """The values given so far are behind us; their fields may be gone."""
        self.passed.update(self.read_back)
        # A long earlier step may have scrolled further than this whole step.
        self.deepest.clear()
        self.form_step += 1
        self.corrected = False
        self.refused.clear()
        self.result.passed = list(self.result.typed)

    async def left_page(self, snap: Snapshot, action: Control):
        if self.page.url != snap["url"]:
            return True
        frame = snap["_frame_refs"][action["frame"]]
        document = frame_state(snap, action["frame"])["page_key"][0]
        try:
            return await frame.evaluate("performance.timeOrigin") != document
        except PlaywrightError:
            return True

    def form_context(self, snap: Snapshot, page_kind: str = "", *, around: bool = False):
        """Whether this is an application form; without the model's word, by its fields alone.

        The sign-in box, the job search and the language list of the site are none of them,
        unless *around*.
        """
        return bool(
            page_kind == "application_form"
            or self.result.typed
            or self.result.uploads
            or self.chose_field
            or snap["uploads"]
            or any(
                (around or not a.get("around")) and (
                    a["kind"] in {"fill", "select"}
                    or a["kind"] == "click" and a.get("role") in CHOICE_ROLES)
                for a in controls(snap)
            )
        )

    async def form_complete(self, snap: Snapshot):
        if snap.get("covered"):
            return False
        for action in controls(snap):
            key = self.question_key(snap, action)
            if (control_key(snap, action) in self.skipped or key in self.questions
                    or key in self.answers):
                continue
            if action["kind"] == "fill":
                if identity_of(snap, action) not in self.excluded and not action.get("value"):
                    return False
            elif action.get("required") and (
                action["kind"] == "select" or action.get("role") == "radio"
            ) and not action.get("prefilled") and await self.unanswered(snap, action):
                return False
        return not await self.pending_uploads(snap)

    async def scroll_for_more(self, snap: Snapshot) -> bool:
        """Only on-screen fields are observed, so a form is never complete while it can scroll.

        Live Greenhouse: the model chose DONE with the screening questions still below the fold.
        """
        if self.completion_scrolls >= MAX_COMPLETION_SCROLLS:
            return False
        scroll = next(
            (
                a
                for a in snap["actions"]
                # Rank 2 is a list of buttons outside any form: it cannot hide a missing field.
                if a["kind"] == "scroll" and a.get("delta", 0) > 0 and a.get("rank", 0) < 2
            ),
            None,
        )
        if scroll is None:
            return False
        if await act(self.page, snap, scroll) is False:
            return False
        self.paused_step = -1
        self.completion_scrolls += 1
        await self.note("scroll", "Scroll down", "looked for more of the form", changed=True)
        # A review page holds only text and "Edit" buttons, over many screens (live 2027-01-01:
        # eight screens, each with a call to the model).
        below = await self.observation()
        # Several buttons beside one question are its answers.
        asks = Counter(text for a in controls(below) if re.search(r"[?*]", text := a.get("surround", "")))
        if not below["uploads"] and not any(
                a["kind"] != "click" or a.get("role") not in {"button", "link"}
                or self.sends_form(a) or _answers(a) or a.get("nearby") or "expanded" in a
                or asks[a.get("surround", "")] > 1 for a in controls(below)):
            await self.scroll_for_more(below)
        return True

    def advances(self, action: Control):
        if about_cookies(action) and refusal_rank(action.get("full_label", "")) is not None:
            # "Continuer sans accepter" (live 2027-01-02): held as the next step of a form that
            # was still empty, the banner stayed in front of the fields.
            return False
        return self.account is None and not refuses(action) and (
            any(ADVANCE_PATTERN.fullmatch(label) for label in click_labels(action))
            or action.get("role") not in CHOICE_ROLES | {"option", "menuitemradio", "combobox"}
            and matches_words(action, ADVANCE_WORD)
        )

    def may_send_profile(self, action: Control):
        """On a page without fields, "Apply" may open a form or send a stored profile at once.

        Only a plain link to another page is known to open something.
        """
        if self.account is not None or about_cookies(action) or self.advances(action):
            return False
        if matches_words(action, SUBMIT_PATTERN) and matches_words(action, STORED_PROFILE):
            return True
        # No list of words for "send my profile" is complete, so every other button is the
        # owner's. Closing a box is harmless.
        return not (action.get("opens_page") or not action.get("submits") and all(
            CLOSE.fullmatch(label) for label in click_labels(action) if label))

    def text_around(self, snap: Snapshot, index: int):
        """The text of a frame and of the pages it stands in."""
        texts: list[str] = []
        frame: Frame | None = snap["_frame_refs"][index]
        while frame is not None:
            state = snap["frames"][snap["_frame_refs"].index(frame)] if (
                frame in snap["_frame_refs"]) else None
            texts.append((state or {}).get("text", ""))
            frame = frame.parent_frame
        return "\n".join(texts)

    def opens_form(self, action: Control):
        """A link of a posting that says "Postuler" opens the form, as "Apply" does."""
        return bool(self.account is None and action.get("opens_page")
                    and matches_words(action, APPLY))

    async def follow_link(self, snap: Snapshot, action: Control):
        """Open the form by the address of an "Apply" link that the owner would have to press.

        On a page without fields, "Apply" is pressed only when it is a plain link: a script on
        the press could send a stored profile. Seen live 2026-12-29: on the job page of a large
        applicant system that control is a link to the form's page, and the page's framework
        puts a script on every link. Its address is opened instead, in the same tab: that is
        what a plain link does, and no script of the page runs. Once for an address.
        """
        address = action.get("link_to")
        if not (
            self.account is None and address and not action.get("opens_menu") and address not in self.followed
            and not action.get("submit_type") and not self.form_context(snap, around=True)
            and matches_words(action, APPLY) and not matches_words(action, STORED_PROFILE)
            and not about_cookies(action)
        ):
            return False
        self.followed.add(address)
        await self.require_fresh(snap, action)
        self.check_limits()
        return await self.open_address(address, action["label"], "opened by the address of the link")

    async def open_address(self, address: str, label: str, how: str) -> bool:
        """Load the page of the form in this tab, with a plain read."""
        self.arrival_host = site_host(self.page.url)
        try:
            await self.page.goto(address, wait_until="domcontentloaded")
        except PlaywrightError:
            return False  # The owner's press, as before.
        await self.stop_if_sent()
        self.took_step("click", label, changed=True)
        await self.note("entry", label, how, changed=True)
        return True

    async def as_stranger(self, label: str, tab: Here | None, mark: str) -> bool:
        """Open the form at the address where the button leads a visitor who is signed in nowhere.

        Live 2027-01-01: the job pages of two systems answer "Postuler" only to a POST. Here it
        stays refused, because the site may know the applicant. Another browser, which holds
        nothing of his, presses the button once (see `stranger`).
        """
        ask = self.setup.stranger
        if ask is None or tab is None or (tab.address, label) in self.strangers or (
                len(self.strangers) >= MAX_ENTRIES):
            return False
        self.strangers.add((tab.address, label))
        address = await ask(tab, mark)
        if not address:
            await self.note("entry", label, "no form was reached from another browser, signed out")
            return False
        opened = await self.open_address(address, label, "opened where it leads any visitor")
        self.led = self.page.url if opened else ""
        return opened

    async def press_entry(self, snap: Snapshot, action: Control, *, beside_files: bool = False):
        """Press the "Apply" button of a job page while nothing can leave (see `EntryGuard`).

        Live 2027-01-01: two employer pages waited for the owner at a button that only opened
        the form. Never on a site where the applicant has an account, and twice in a run.
        """
        label, start = action.get("full_label", ""), self.page.url
        if (start, label) in self.entries:
            self.held("JobPilot pressed it with sending cut off, and no form came")
            return False
        if not (
            self.account is None and action.get("role") in {"button", "link"}
            # One field is a newsletter or a sign-in, not the form.
            and not self.form_started() and (self.guard is None or self.guard.shut)
            and (beside_files or not snap["uploads"] and self.fields_of(snap) <= 1)
            and len(self.entries) < MAX_ENTRIES
            and matches_words(action, APPLY) and not matches_words(action, STORED_PROFILE)
            and not about_cookies(action) and not self.result.maybe_sent
            and start.startswith(("http://", "https://"))
            and site_policy.site_of(start) in {"known_system", "other"}
        ):
            return False
        flow, identity = self.setup.account_flow, identity_of(snap, action)
        # After a sign-in of this run the address may be the applicant's own.
        tab, mark = None, ""
        if self.setup.stranger and not (beside_files or flow.key or action["frame"]):
            tab, mark = await here(self.page), await on_node(identity, f"return JSON.stringify({MARK})")
        if (action.get("link_to") or await on_node(identity, _POSTS)) and (
                await self.as_stranger(action["label"], tab, mark)):
            return True
        site = flow.registry.site_key(start)
        if flow.key == site or await flow.registry.find_account(site) is not None:
            return False
        await self.require_fresh(snap, action)
        self.check_limits()
        guard = self.guard = self.guard or await EntryGuard.start(self.page)
        if guard is None or await guard.worker():
            return False
        if await on_node(identity, _CARRIES):
            return False
        # Only the automatic run may discard its tab. Preserve the signed-out
        # route when it has not yet been tried.
        discardable = (self.setup.alone and self.setup.unattended and not beside_files
                       and not self.entries and not guard.cut and not flow.key and not self.site_values
                       and not self.result.owner_used and not self.result.open_questions
                       and (not self.setup.stranger or (start, label) in self.strangers)
                       and await guard.bare_posting())
        before = self.fields_of(snap)
        self.arrival_host, opened = site_host(start), False
        try:
            self.pressed_when = time.monotonic()
            await act(self.page, snap, action)
            self.entries.add((start, label))
            self.result.clicked += 1
            for _ in range(_ENTRY_LOOKS):
                await asyncio.sleep(_ENTRY_WAIT_S)
                if len(self.page.context.pages) > len(guard.others) + 1:
                    await self.one_tab()
                with suppress(PlaywrightError, StalePage):  # The page is changing now.
                    fields = self.fields_of(await observe(self.page, lists=False))
                    # The sign-up page behind "by hand" may hold fewer fields than the ways had.
                    if fields > before or beside_files and fields and self.page.url != start:
                        opened = True
                        break
            if opened and self.setup.alone and self.setup.unattended and guard.held():
                # Even a hidden file input can look like a new form. Opening the
                # guard to fill it would release a delayed retry of the blocked
                # send. This run cannot send safely. Keep the possible-send hold.
                await guard.retire()
                self.took_step("click", action["label"], changed=True)
                self.held("a field appeared while sending was blocked, the page was discarded")
                await self.note("entry", action["label"], self.result.press_why, changed=True)
                return True
            if not opened and guard.cut:
                if (discardable and guard.held() > 1 and self.page.url == start
                        and not self.form_started() and not self.result.maybe_sent
                        and await guard.discard()):
                    self.took_step("click", action["label"], changed=False)
                    self.held("no form opened, all requests were blocked and the page was discarded")
                    await self.note("entry", action["label"], self.result.press_why, changed=False)
                    return True
                # The page may thank for what never left, or try again: the job page comes back.
                await self.load_again(start)
                if guard.held() and await self.as_stranger(action["label"], tab, mark):
                    return True
                append_once(self.result.needs_you, f'"{action["label"]}": JobPilot pressed it '
                             "with sending cut off and no form came" + (
                                 "" if guard.doubt() else ". Nothing was sent by that"))
        except StalePage:
            raise  # Nothing was pressed.
        except BaseException:
            self.suspect("page")
            raise
        if site_host(self.page.url) == self.arrival_host:
            self.arrival_host = None
        self.took_step("click", action["label"], changed=opened)
        outcome = "opened the form" if opened else "opened no form"
        await self.note("entry", action["label"],
                        f"{outcome}, with sending cut off ({guard.held()} non-statistics requests blocked)",
                        changed=opened)
        return True

    async def by_hand(self) -> bool:
        """Choose "by hand" on a page that offers several ways into the form.

        Live 2027-01-01: such a page shows a sign-in box, "From my device", a partner's way and
        "Apply manually". Its sign-in box was taken for the form. The way by hand is the one
        whose effect is known: it opens the empty form, or the page that opens an account.
        """
        if (self.account is not None or self.form_started() or len(self.entries) >= MAX_ENTRIES
                or self.guard is not None and not self.guard.shut):
            return False
        snap = await observe(self.page, lists=False)
        ways = [a for a in controls(snap) if a.get("role") in {"button", "link"}
                and matches_words(a, APPLY) and matches_words(a, BY_HAND)
                and not matches_words(a, PARTNER_FILE)
                and (self.page.url, a["full_label"]) not in self.entries]
        return bool(
            len(ways) == 1 and snap["private_boxes"] and self.fields_of(snap) == len(snap["uploads"])
            and await self.press_entry(snap, ways[0], beside_files=True))

    async def after_refusal(self, url: str, document: object) -> None:
        """A banner can dismiss, navigate or reload before the posting renders.
        Look again before asking for a decision. Never replay the press.
        """
        state = "no entry seen yet"
        for _ in range(12):
            if self.page.is_closed():
                break
            with suppress(PlaywrightError):  # Navigation can destroy the execution context.
                if await self.page.locator("input[type=email]:visible, input[type=file], "
                                           "input[type=password]:visible, textarea:visible").count():
                    state = "fields appeared"
                    break
                if await self.show_entry(after_banner=True):
                    state = "apply control found"
                    break
            await asyncio.sleep(0.2)
        change = "address changed" if self.page.url != url else "same address"
        with suppress(PlaywrightError):
            if self.page.url == url and await self.page.evaluate("performance.timeOrigin") != document:
                change = "page reloaded"
        await self.note("entry", "After cookie refusal", f"{change}, {state}")

    async def show_entry(self, *, after_banner: bool = False) -> bool:
        """Bring an "Apply" button into view that stands outside the screen, once.

        The form model sees the screen only, and says that it is done above the button.
        """
        if (self.account is not None or self.form_started() or self.result.maybe_sent
                or self.page.url in self.shown_entries):
            return False
        names: list[tuple[int, str, bool]] = await self.page.locator(PRESSABLE).evaluate_all(_ENTRIES, after_banner)
        ways = [(place, name, below) for place, name, below in names
                if APPLY.search(name) and not STORED_PROFILE.search(name)]
        # One above and one below the text belong to this job, more are a list of jobs.
        if not 0 < len(ways) <= (1 if after_banner else 2) or len({name for _, name, _ in ways}) > 1:
            return False
        if not all(below for _, _, below in ways):
            return after_banner  # Already visible. The model still decides what to do.
        place, name, _ = ways[0]
        self.shown_entries.add(self.page.url)
        try:
            await self.page.locator(PRESSABLE).nth(place).evaluate(
                "e => e.scrollIntoView({block:'center',behavior:'instant'})")
        except PlaywrightError:
            return False  # The page drew this part again.
        self.took_step("scroll", "Scroll down", changed=True)
        await self.note("scroll", name, "brought into view", changed=True)
        return True

    async def load_again(self, url: str):
        """Drop what the page holds back, and show it as it was."""
        with suppress(PlaywrightError):
            await self.page.goto("about:blank")
            held = self.guard.held() if self.guard else 0
            await self.page.goto(url, wait_until="domcontentloaded")
            if self.guard is not None:
                self.guard.renewed = self.guard.held() == held

    def form_started(self):
        return bool(self.result.typed or self.result.uploads or self.chose_field)

    def open_guard(self):
        """The form is being filled in, it is the owner's turn, or the run ends."""
        if self.guard is not None and self.guard.shut and self.guard.open():
            self.suspect("page")
            self.result.doubt = replace(self.result.doubt, reason=self.guard.reason())

    @staticmethod
    def fields_of(snap: Snapshot):
        return len(snap["uploads"]) + len({
            (a["frame"], a["node"]) for a in controls(snap)
            if a["kind"] in {"fill", "select"} and not a.get("around")})

    async def step_follows(self, action: Target) -> bool:
        return another_step_follows(await step_evidence(self.page, action))

    def partners_way(self, action: Control) -> bool:
        """A way through another company's account; that company's own site is no such case."""
        return action.get("role") in {"button", "link"} and (
            not _answers(action) and matches_words(action, PARTNER)
            or matches_words(action, UPLOAD) and matches_words(action, PARTNER_FILE)) and (
            site_policy.site_of(self.page.url) in {"known_system", "other"})

    def held(self, why: str):
        """The press is the owner's, and the trace and the owner are told why."""
        self.result.press_why = why
        return "submit_point"

    async def click_stop(self, snap: Snapshot, action: Control) -> str | None:
        """None when JobPilot may press it; "skip"; "ready" when the form is done; or the
        "submit_point", where the press is the owner's."""
        self.result.press_why = ""
        label = action["full_label"].strip()
        if self.account is not None:
            # Check both the accessible name and the full visible text. Labels with
            # application verbs cannot borrow an account control's allowed name.
            labels = [label for label in click_labels(action) if label]
            if any(OPT_IN_WORDS.search(label) for label in labels):
                return "skip"
            if action.get("role") in {"checkbox", "switch"} and action.get("checked") == "true":
                return "skip"
            if labels and all(
                SIGNIN_WORDS.fullmatch(s) or SIGNUP_WORDS.fullmatch(s) for s in labels
            ):
                return None
            # Verification verbs are safe only with one code input on the whole page.
            if self.account.code_only and labels and all(
                VERIFY_WORDS.fullmatch(s) for s in labels
            ):
                return None
        elif sends_by_assent(action):
            return self.held("pressing it agrees to something")
        elif self.partners_way(action):
            return "skip"
        elif refuses(action):
            # A guard may stop what the press sends. Then the notice stays, and is left alone.
            self.refusals.append(identity_of(snap, action))
            return None if self.refusals.count(self.refusals[-1]) <= 2 else "skip"
        if (about_cookies(action) and not action.get('submits')
            and not matches_words(action, SUBMIT_PATTERN) and COOKIE_ACCEPT.search(label)):
            # "Accept and continue" of a banner moves no form on. A notice with a choice beside
            # it is not accepted: it is refused there, or left alone.
            return "skip" if self.choice_beside and refusal_rank(label) is None else None
        on_form = self.form_context(snap, self.page_kind)
        identity = identity_of(snap, action)
        if self.account is None and not on_form and not action.get("submits") and (
                READ_MORE.fullmatch(label)):
            # It unfolds a part of the page, and the form may stand in that part. Each such
            # control is pressed once, and a few of them at most: a posting has many.
            # "Learn more" and "View all" lead to another page: only a button that unfolds.
            if (not UNFOLDS.fullmatch(label) or action.get("role") == "link"
                    or action.get("opens_page") or identity in self.unfolded
                    or len(self.unfolded) >= MAX_UNFOLDS):
                return "skip"
            self.unfolded.add(identity)
            return None
        strict = matches_words(action, STRICT_SUBMIT) and (on_form or not self.opens_form(action))
        if on_form and not advance_only(action):
            # Broad application verbs cannot hide behind an additional strict word
            # ("Apply and confirm"). Strict-only field names use the identity below.
            if any(
                not STRICT_SUBMIT.fullmatch(match.group())
                for label in click_labels(action)
                for match in SUBMIT_PATTERN.finditer(label)
            ):
                return self.held("it sends the form") if strict else "ready"
        # Open-field actions share their node with a fill action. Check these
        # before strict words: opening "Confirm email" does not submit a form.
        if any(a["kind"] == "fill" and identity_of(snap, a) == identity for a in controls(snap)):
            if self.account is None and action.get("submits"):
                return "skip"  # Leaving the field again could send the form.
            if action.get("role") == "combobox" and not action.get("submits"):
                return None
            return "skip" if identity in self.excluded or action.get("value") else None
        if strict:
            return self.held("it sends the form")
        role = action.get("role")
        advance = any(ADVANCE_PATTERN.fullmatch(label) for label in click_labels(action))
        moves = self.advances(action)
        # A page without a field may be the last step of a form filled earlier.
        if self.account is None and (advance or not on_form and moves) and (
                not await self.step_follows(action)):
            return self.held(LAST_STEP)
        if self.account is None and (advance or moves) and declares_by_pressing(
                action, self.text_around(snap, action["frame"])):
            # The agreement is the owner's: he presses, JobPilot goes on.
            return self.held("pressing it agrees to something")
        if not on_form:
            if not self.may_send_profile(action):
                return None
            # "Share" or "All jobs" that only runs a script is not worth the owner's time.
            aside = action.get("role") == "link" and not action.get("submits") and (
                not matches_words(action, INTEREST) and not matches_words(action, STORED_PROFILE))
            return "skip" if aside else self.held("it may send a stored profile")
        if not action.get("submits") and not moves and (
            "nearby" in action and "expanded" in action or _answers(action)
        ):
            return "skip" if self.given(snap, action) else None
        # A button without a type sends its form, whatever its label says. A cookie banner's
        # own form holds no fields.
        if self.account is None and not about_cookies(action) and (
            action.get("submits") and not moves
            or CONSENT.fullmatch(label) and not CLOSE.fullmatch(label)
            and role not in CHOICE_ROLES
        ):
            return "skip"
        if not label and role == "button" or (
                role in {"checkbox", "switch"} and identity in self.clicked_toggles):
            return "skip"
        known = (advance_only(action) or role in NON_SUBMIT_ROLES or UPLOAD.search(label)
                 or CONSENT.fullmatch(label))
        if known or self.account is None and goes_on(action):
            # "Continue without cover letter" and "Save and next" move on too; an answer with
            # such a word does not.
            return None if known and not moves or await self.step_follows(action) else (
                self.held(LAST_STEP))
        # Default-deny: an unknown control on a form is never clicked. While fields remain it
        # is skipped (live Greenhouse: "Enter manually" ended the run with half the form empty).
        return "skip"

    def shows_form(self, snap: Snapshot):
        return bool(snap["uploads"] or snap["covered"] or any(
            a["kind"] in {"fill", "select"} or a["kind"] == "click" and (
                a.get("role") in CHOICE_ROLES or a.get("submits") or self.advances(a)
            ) for a in controls(snap)
        ))

    async def finish(
        self, snap: Snapshot, stop: Stop = "ready", action: Control | None = None,
        last: bool = False,
    ) -> HarnessResult | None:
        """The result for the owner, or None when the run goes on.

        *last*: the run made no progress, so a form that is not ready goes to the owner now,
        without another try at its open fields.
        """
        result = self.result
        if stop == "ready" and await self.next_button(snap) is not None and (
                not await self.gaps(snap)):
            self.going_on = True
            return None
        sending = [a for a in controls(snap) if self.sends_form(a)]
        submit = action or (sending[0] if len(sending) == 1 else None)
        identity = submit and identity_of(snap, submit)
        if submit and result.doubt.page and result.doubt.page.proven:
            await self.settle_press(snap)  # The final button may only now have scrolled into view.
        result.report = None
        report = await check_ready(self)
        current = await self.observation()
        assert self.ready_snapshot is not None  # `check_ready` took it.
        if current['fingerprint'] != self.ready_snapshot['fingerprint']:
            raise StalePage('The page changed after the ready check')
        result.report, result.ready_markers = report, markers(current)
        result.form_gone = not self.shows_form(current) or self.result.maybe_sent and not self.own_fields()
        result.submit_action = next((a for a in current['actions'] if a['kind'] == 'click'
                                     and identity_of(current, a) == identity), None)
        if stop == "ready" and not result.form_gone and await self.solve_captcha(report):
            # Read again: the button that sends may have waited for the answer.
            return await self.finish(await self.observation(), stop, action, last)
        if not last and await self.show_ticked_offer():
            return None
        problems = frozenset(self.problems)
        if not report.ready and problems and problems != self.last_problems and not last:
            self.last_problems = problems
            self.excluded -= problems
            self.skipped_clicks -= problems
            await on_node(self.problems[0], SHOW)
            open_now = [(word, labels) for word, labels in (
                ("still empty", report.missing), ("not valid", report.invalid),
                ("changed after filling", report.not_read_back)) if labels]
            self.took_step("check", "Not finished. " + "; ".join(
                f"{word}: {', '.join(labels)}" for word, labels in open_now),
                skipped=True, counts=False)
            await self.note("check", "Ready check", "not finished: " + ", ".join(
                f"{len(labels)} {word}" for word, labels in open_now))
            return None
        result.stop = "needs_owner" if stop == "ready" and not report.ready else stop
        status = "ready" if report.ready else "not ready"
        if result.maybe_sent and result.doubt.reason:
            status += " (possible send: " + result.doubt.reason + ")"
        await self.note("check", "Ready check", status)
        return result

    async def written_text(self, snap: Snapshot, action: Control | Upload, *, file: bool = False) -> str:
        """The text for a field, or with *file* the longer text of a letter sent as a file."""
        setup, clean = self.setup, self.setup.account_flow.clean
        if setup.writer is None:
            return ""
        frame_text = clean(frame_state(snap, action["frame"])["text"])
        label = clean(action["label"])
        start = max(0, frame_text.find(label) - 500)
        started, failed = time.monotonic(), setup.writer_failed_seconds()
        with self.off_clock():
            got = await setup.writer(TextWanted(
                label, frame_text[start : start + 1500], as_file=file))
        self.charge(time.monotonic() - started - (setup.writer_failed_seconds() - failed))
        self.text_model = got.model
        # A letter file is not cut here: one that is too long gives no file.
        return got.text.strip() if file else got.text.strip()[:TEXT_CHARS]

    async def shown(self, snap: Snapshot, action: Control):
        """What a field holds now; None when it is gone."""
        return await on_node(identity_of(snap, action), HELD)

    async def country_chosen(self, snap: Snapshot, action: Control, number: Number) -> bool:
        """Choose the country of a stored phone number in the list beside its field.

        Once for a field, and never on a sign-up page. The list is opened by code: for the
        model its button is an unknown control, and a click on it is skipped.
        """
        name, frame = name_of(action), snap["_frame_refs"][action["frame"]]
        if self.account is not None or name in self.countries_chosen:
            return False
        self.countries_chosen.add(name)
        self.allow_input(frame)
        if not site_policy.dialog_form(self.page.url):
            await self.note_input(snap, action)  # A script behind the list can send the form.
        chosen, control = await choose_country(self.page, frame, action["node"], number)
        await self.stop_if_sent()
        if chosen and control is not None:
            # The list is JobPilot's from here on: no value of the site, nothing for the model.
            identity = frame, identity_of(snap, action)[1], control
            self.site_values.pop(identity, None)
            self.excluded.add(identity)
        await self.note("click", f"Country of {name}", "ok" if chosen else
                        "could not verify the selected dial code before typing")
        return chosen

    async def recheck_codes(self, snap: Snapshot):
        """A delayed selection can repair a mismatch *before* typing. Never clear a
        failed read-back, accept a number typed elsewhere or transfer proof to a new field.
        """
        for action in controls(snap):
            identity = frame, _, node = identity_of(snap, action)
            if action["kind"] != "fill" or identity not in self.pending_codes:
                continue
            number, reason, hold = self.pending_codes[identity]
            name = name_of(action)
            if self.result.field_issues.get(name) != reason:
                continue
            if action.get("picker"):
                selected = await on_node(identity, "return c.picker(e)?.chosen")
                if not selected or len(selected) != 1 or picks.country_of(number)(selected) != 0:
                    continue
                self.read_back[identity] = "option", selected[0], name
                self.site_values.pop(identity, None)
            else:
                beside = await code_beside(frame, node)
                if (not beside or not beside[1] or not fits(beside[0], number)
                        or not await selected_country(frame, node, number)
                        or await self.shown(snap, action) != ""):
                    continue
                self.excluded.discard(identity)
            del self.pending_codes[identity], self.result.field_issues[name]
            self.result.interrupted.remove(name)
            hold["settled"] = True
            key = self.question_key(snap, action)
            self.skipped.discard(control_key(snap, action))
            if key in self.questions:
                entry = self.questions[key][2]
                entry["settled"] = True
                if entry["question"] in self.result.needs_you:
                    self.result.needs_you.remove(entry["question"])
            await self.note("check", name, "selected dial code verified")

    async def recheck_lists(self):
        """Do not leave a step on which a script reset or replaced a list."""
        for identity, (kind, value, name) in list(self.read_back.items()):
            if identity in self.passed:
                continue
            if identity in self.cities and await on_node(identity, HELD) != value:
                self.changed_field(identity, name, "the selected city has changed")
            elif kind == "button" and not await on_node(
                    identity, "return c.buttonShows(e,...arg)", [name, value]):
                self.changed_field(identity, name, "the list no longer shows the chosen answer")

    def changed_field(self, identity: Identity, name: str, reason: str):
        self.read_back.pop(identity)
        self.result.field_issues[name] = reason
        append_once(self.result.interrupted, name)
        self.to_check.append(open_question(check_this_field(name, reason)))

    async def recheck_phones(self, snap: Snapshot):
        """Before a step is left: each phone number still stands under the code of its country.

        The field loses the focus first, as it does when the button is pressed: a widget may
        set its country then, and a step that is gone cannot be read again.
        """
        fields = {identity_of(snap, a): a for a in controls(snap) if a["kind"] == "fill"}
        for identity, (kind, value, name) in list(self.read_back.items()):
            action = fields.get(identity)
            if kind != "fill" or not is_number(value):
                continue
            frame, _, node = identity
            if action is None:
                # Out of view: its country can stand in a field of its own that changed since.
                if identity in self.passed or site_policy.dialog_form(self.page.url) or (
                        frame not in self.page.frames):
                    continue
                shown = await on_node(identity, HELD)
                if shown is not None and (wrong := await wrong_under(frame, node, value, shown)):
                    self.changed_field(identity, name, wrong)
                continue
            await frame.evaluate("""() => {
                let e=document.activeElement;
                while (e?.shadowRoot?.activeElement) e=e.shadowRoot.activeElement;
                if (e?.matches('input,textarea')) e.blur();
            }""")
            await asyncio.sleep(0.1)
            shown = await self.shown(snap, action) or ""
            if wrong := await wrong_under(frame, node, value, shown):
                await self.check_field(snap, action, typed=value, note=wrong)

    async def check_field(
        self, snap: Snapshot, action: Control, interrupted: InputInterrupted | None = None,
        typed: str | None = None,
        note: str | None = None, *, waiting_for: Number | None = None,
    ):
        """The page changed or stopped what JobPilot typed here: the owner looks at this field.

        The open question keeps the question as the page asks it, with what was typed and
        what the page shows: its name alone would not tell the owner why it waits for him.
        *note* says it instead, when something else is wrong with the field.

        Nothing more is typed into it, the form is never reported ready, JobPilot does not
        press on from its step, and the other fields go on. The run stops when the page does
        this to several fields, or keeps something in front of the field after it took the
        focus. A sign-up form goes to the owner at once: a wrong value there opens a wrong account.
        """
        name = name_of(action)
        if self.account is not None:
            raise AccountHandoff(
                (f'Check the field "{name}": {note}. Then' if note else
                 f'The page changed what JobPilot typed into the field "{name}". Check it and')
                + " complete sign-in in the open tab")
        identity = identity_of(snap, action)
        self.result.typed.pop(f"{action['frame']}:{action['node']}", None)
        self.filled_fields.discard(self.answer_key(snap, action))
        self.read_back.pop(identity, None)  # The ready check does not hand it back to the model.
        self.excluded.add(identity)
        await self.leave_question(snap, action)
        entry = self.questions.get(self.question_key(snap, action), (None, None, None))[2]
        if entry is not None and "note" not in entry:
            if note:
                entry["note"] = note
            elif typed is not None:
                entry["note"] = typed_and_shown(typed, await self.shown(snap, action))
        if name in self.result.interrupted:
            return None, False  # The page drew the field again: it is the same field.
        self.result.interrupted.append(name)
        if note:
            self.result.field_issues[name] = note
        self.to_check.append(open_question(check_this_field(name, note)))
        if waiting_for and note:
            self.pending_codes[identity] = waiting_for, note, self.to_check[-1]
        if interrupted is not None:
            await self.stop_if_sent()
        if len(self.result.interrupted) >= MAX_INTERRUPTED_FIELDS:
            names = ", ".join(f'"{name}"' for name in self.result.interrupted)
            raise HarnessStuck(
                "The page changed or stopped what JobPilot typed into "
                f"{len(self.result.interrupted)} fields ({names}): check these fields")
        if interrupted is not None and interrupted.focus_taken and await kept_in_front(
                snap, action):
            raise HarnessBlocked(str(interrupted))
        return None, False  # The page did this, not the model: it is no step without effect.

    async def fill(self, snap: Snapshot, action: Control, step: Step):
        """Type a value; what went in (or None), and whether anything was typed."""
        fact = self.fact(step)
        value = (await self.written_text(snap, action) if step.written
                 else fact.value if fact is not None else "")
        await self.require_fresh(snap)
        if self.account is None and action.get("submits"):
            value = ""  # Typing here sends the form.
        if not value:
            await self.give_up(snap, action)
            self.excluded.add(identity_of(snap, action))
            return None, False
        if self.account is None:
            if name_of(action) in self.result.interrupted:
                return await self.check_field(snap, action)  # Drawn again: still the owner's.
            if action.get("picker"):
                return await self.fill_list(snap, action, step, value)
        frame, text = snap["_frame_refs"][action["frame"]], value
        number = abroad(value)
        city = (fact is not None and fact.id == "profile_location" and self.account is None
                and plain_identity((await self.question_data(snap, action))[0], fact)
                and await on_node(identity_of(snap, action), "return !!c.cityBox(e)"))
        if city:
            text = value.partition(",")[0].strip()
        widget = is_number(value) and await component(frame, action["node"]) is not None
        if widget:
            if number is None:
                return await self.check_field(snap, action, note=no_country(UNCHOSEN, value))
            text = f"+{number.country_code}{national(number)}"
        beside = await code_beside(frame, action["node"]) if not widget and is_number(value) else None
        if beside and number is None:
            # Nothing says that the number is one of the country that the page shows.
            return await self.check_field(snap, action, note=no_country(beside[0], value))
        if number is not None and beside and beside[1]:
            # The page shows a dialling code as text beside the field: the field goes on after
            # that code. Under another country's code the number would be another.
            if not fits(beside[0], number):
                if await self.country_chosen(snap, action, number):
                    raise StalePage("The country of the phone number was chosen")
                return await self.check_field(snap, action, note=wrong_country(beside[0], value),
                                              waiting_for=number)
            text = national(number)
        executed = action.get("current_value", action.get("value", "")) != text
        if executed or city:
            await self.may_enter(frame)
            await self.note_input(snap, action)
            try:
                await act(self.page, snap, action, text,
                          national_digits=national(number) if widget and number else "")
            except InputInterrupted as exc:
                return await self.check_field(snap, action, exc, typed=value)
        stored = value
        if city:
            await self.stop_if_sent()
            chosen = await self.choose_city(frame, action["node"], value)
            await self.stop_if_sent()
            if chosen == "" and await self.do_without(snap, action):
                self.excluded.add(identity_of(snap, action))
                return None, False
            if not chosen:
                return await self.check_field(snap, action, note="no unique city and country was confirmed")
            value = chosen
        typed = f"{action['frame']}:{action['node']}"
        if typed in self.result.passed:
            self.result.passed.remove(typed)
        if self.account is not None:
            self.account_fields[identity_of(snap, action)] = typed
        self.result.typed[typed] = {
            "label": action["label"],
            "value": value,
            "source": "written" if step.written else step.fact_id,
            # Another page counts its fields from the start again.
            "document": identity_of(snap, action)[1],
        }
        self.remember(snap, action, value)
        await self.stop_if_sent()
        accepted = await self.shown(snap, action) or ""
        wrong = await wrong_under(frame, action["node"], value, accepted)
        if wrong:
            # A widget may set its country a moment after the number went in.
            await asyncio.sleep(0.3)
            accepted = await self.shown(snap, action) or ""
            wrong = await wrong_under(frame, action["node"], value, accepted)
        if wrong or not self.kept(value, accepted):
            return await self.check_field(snap, action, typed=value, note=wrong)
        if number and beside and (item := await selected_country(frame, action["node"], number)):
            code_node, country = item
            code_key = frame, identity_of(snap, action)[1], code_node
            self.read_back[code_key] = "option", country, f"Country of {name_of(action)}"
            self.site_values.pop(code_key, None)
            self.excluded.add(code_key)
        await self.record_answer(snap, action, step, stored)
        if city:
            self.cities.add(identity_of(snap, action))
            # The fact proves the city/country. Read back the entire selected label, region included.
            self.remember(snap, action, value)
        if step.written:
            append_once(self.result.written, action["label"])
        self.excluded.add(identity_of(snap, action))
        return value, executed

    async def choose_city(self, frame: Frame, node: int, location: str) -> str | None:
        control = await picks.node_handle(frame, node)
        if control is None:
            return None
        try:
            menu = await picks.button_list(self.page, frame, control)
            if (not menu and not self.result.owner_used
                    and (alternate := persona.alternate_city_query(location, self.setup.facts))
                    and await control.evaluate("""(e,text) => e.isConnected && e.value===text &&
                        e.matches(':focus') && !window.__jobpilotHarness.openList(e)""",
                                               location.partition(",")[0].strip())):
                await self.stop_if_sent()
                await enter_text(self.page, control, alternate)
                await self.stop_if_sent()
                menu = await picks.button_list(self.page, frame, control)
            options = [name for name, _ in menu.entries] if menu else []
            value = persona.city_suggestion(options, location, self.setup.facts)
            if value and menu and not await menu.choose(self.page, frame, value):
                return None  # An attempted choice must be proved, even on an optional field.
            # A search with no choice may be left out only if the page itself
            # clears the search and closes the list, and the field is optional.
            value = value or ""
            await control.evaluate("e => e.blur()")
            await asyncio.sleep(0.15)
            return value if await control.evaluate("""(e,text) => e.isConnected && e.value===text &&
                !window.__jobpilotHarness.openList(e)""", value) else None
        except (StalePage, PlaywrightError, InputInterrupted):
            return None
        finally:
            await control.dispose()

    async def fill_list(self, snap: Snapshot, action: Control, step: Step, value: str):
        """Answer a field that searches a list: only an entry that the page shows as chosen counts.

        Code chooses the one entry that equals the stored value, and in the list of a phone's
        countries the one of the stored number. Otherwise the list stays open, and the next
        look offers its entries to the model. The second time the field goes to the owner.
        """
        identity = identity_of(snap, action)
        frame, _, node = identity
        control = await picks.node_handle(frame, node)
        if control is None:
            raise StalePage("Target no longer exists. Observe again.")
        name = name_of(action)
        self.excluded.add(identity)
        country = asks_country(name)
        shown = await picks.chosen(control)
        if country:
            stored = {fact.value.strip(): number for fact in self.setup.facts if is_number(fact.value)
                      and (number := abroad(fact.value)) is not None}
            numbers = {(number.country_code, national(number)): (text, number)
                       for text, number in stored.items()}
            if len(numbers) != 1 or name in self.countries_chosen:
                await self.give_up(snap, action)
                return None, False
            (text, number), = numbers.values()
            chosen = picks.country_of(number)(shown) == 0 and len(shown) == 1
            if not chosen:
                self.countries_chosen.add(name)
                await self.start_list(snap, action)
                chosen = await choose_in_box(self.page, frame, control, number)
                await self.stop_if_sent()
            if not chosen:
                beside = " ".join(await picks.chosen(control))
                code = next(iter(re.findall(r"\+ ?(\d{1,3})\b", beside)), UNCHOSEN)
                return await self.check_field(snap, action, note=wrong_country(code, text), waiting_for=number)
            # As for the list beside a number (`country_chosen`): it is no answer of its own.
            self.site_values.pop(identity, None)
            return value, True
        if len(shown) == 1 and picks.same(shown[0], value):
            self.chose_field = True
            await self.record_answer(snap, action, replace(step, operation="SELECT"), shown[0])
            return value, False
        fact = self.fact(step)
        if step.written or shown or identity in self.searched:
            # Another entry is chosen already, or the list was opened before without an answer.
            await self.give_up(snap, action)
            return None, False
        self.searched.add(identity)
        await self.start_list(snap, action)
        # "Yes" needs a fact on the same subject: the model answers with the entry itself.
        alone = fact is not None and not yes_no(value) and not guesses_title(value, fact)
        try:
            got = await picks.pick(
                self.page, frame, control,
                picks.entry_of(value) if alone else picks.none_of_them, text=value)
        except InputInterrupted as exc:
            return await self.check_field(snap, action, exc, typed=value)
        await self.stop_if_sent()
        if got.chosen:
            await picks.close(self.page, control)
            await self.record_answer(
                snap, action, replace(step, operation="SELECT"), got.chosen)
        elif not got.opened:
            await self.give_up(snap, action)
            return None, False
        return value, True

    async def list_fact(self, question: str, options: list[str]) -> Fact | None:
        """Prefer an exact stored answer. Otherwise use the usual evidence and review."""
        asked = _normal(question).rstrip(" *:")
        matches = [f for f in self.setup.facts
                   if asked == _normal(f.meaning).rstrip(" *:") and proven(question, f.value, f)
                   and match_option(options, f.value) is not None]
        if matches:
            return matches[0] if len({f.value for f in matches}) == 1 else None
        if not options or self.setup.infer is None:
            return None
        with self.off_clock():
            fact = await self.setup.infer(question, options, None)
        await self.note("infer", question, "answered from the whole list" if fact
                        else "no supported answer in the list")
        return fact

    async def answer_list(self, snap: Snapshot, action: Control, question: str):
        """Finish a button list in the opening turn, before another action can abandon it."""
        identity = frame, _, node = identity_of(snap, action)
        control = await picks.node_handle(frame, node)
        if control is None:
            raise StalePage("The list button disappeared")
        self.skipped_clicks.add(identity)
        pressed = False
        previous: list[str] = []
        try:
            for _ in range(3):  # A category can open another list.
                menu = await picks.button_list(self.page, frame, control)
                if menu is None:
                    break
                options = [text for text, _ in menu.entries if not PLACEHOLDER.search(text)]
                if not options or options == previous:
                    break
                previous = options
                guard = await on_node(identity, "return [c.guard(e),c.presses,c.listQuestion(e)]")
                if not guard or not guard[0] or guard[2] != question:
                    break
                if persona.asks_home(question) and not persona.home_context(
                        question, await self.titles(frame, node)):
                    break
                fact = await self.list_fact(question, options)
                await self.stop_if_sent()
                self.check_limits()
                current = await on_node(identity, "return [c.guard(e),c.presses,c.listQuestion(e)]")
                if current != guard:
                    self.result.owner_used |= bool(current and current[1] != guard[1])
                    break
                if fact is None or (place := match_option(options, fact.value)) is None:
                    break
                value = options[place]
                if (owner_only(value) or guesses_title(value, fact)
                        or not proven(question, value, fact)):
                    break
                await self.start_list(snap, action)
                if not await menu.choose(self.page, frame, value):
                    break
                pressed = True
                await self.stop_if_sent()
                if await picks.taken(control, [value]) and await on_node(
                        identity, "return c.buttonShows(e,...arg)", [question, value]):
                    self.setup.facts[:] = [f for f in self.setup.facts if f.id != fact.id] + [fact]
                    step = Step(self.page_kind, "SELECT", action, value, fact.id, False, "", 0)
                    await self.record_answer(snap, action, step, value, (question, options))
                    await self.note("select", question, "selection verified", value=value)
                    return
                if await picks.chosen(control) != [action["value"]]:
                    break  # The button shows a different answer, no further click.
        except StalePage:
            # The button was already opened. Do not retry an abandoned
            # question as a fresh action, even when its popup disappeared.
            pass
        finally:
            if not self.result.owner_used and await on_node(identity, "return c.listQuestion(e)") == question:
                await picks.close(self.page, control)
            await control.dispose()
            await self.stop_if_sent()
        if pressed:
            await self.check_field(snap, action, note="the list did not show the chosen answer")
        elif not action.get("prefilled"):
            await self.give_up(snap, action)

    async def start_list(self, snap: Snapshot, action: Control):
        """What precedes any input, for a list that code opens and answers by itself."""
        await self.may_enter(snap["_frame_refs"][action["frame"]])
        self.chose_field = True
        await self.note_input(snap, action)

    async def entry_taken(self, snap: Snapshot, action: Control) -> str | None:
        """What a search box shows as chosen after a press on an entry of its list.

        "" when the entry only opened a further part of the list; None when neither happened.
        """
        if (owner := action.get("owner")) is None:
            return None
        control = await picks.node_handle(
            snap["_frame_refs"][action["frame"]], owner)
        if control is None:
            return None
        if chosen := await picks.taken(control, click_labels(action)):
            await picks.close(self.page, control)
            return chosen
        return "" if await picks.is_open(control) else None

    async def run(self) -> HarnessResult:
        stale = 0
        while True:
            self.check_limits()
            try:
                result = await self.turn()
                if result is not None:
                    return result
                stale = 0
                if self.previous is None:  # No step to measure: the count starts again.
                    self.unchanged = 0
            except PlaywrightError:
                await self.sent_by_input()  # The input may have replaced the page.
                raise
            except StalePage as exc:
                stale += 1
                if stale >= 3:
                    raise HarnessStuck("Three consecutive stale decisions") from exc
            except AccountError as exc:
                await self.handoff("login_wall", str(exc))
                stale, self.unchanged, self.previous = 0, 0, None

    async def turn(self) -> HarnessResult | None:
        """One look at the page and one step on it; a result when the run ends here."""
        setup, flow = self.setup, self.setup.account_flow
        await self.before_read()
        await self.stop_if_sent()  # Some scripts send a moment after the input.
        if self.after_banner is not None:
            before, self.after_banner = self.after_banner, None
            await self.after_refusal(*before)
        if await self.by_hand() or await self.account_step():
            self.previous = None
            return None
        snap = await self.observation()
        await self.sent_by_upload()
        await self.settle_press(snap)
        if self.account is None:
            await flow.observe_application(snap)
            if self.pending_codes and not self.result.owner_used:
                await self.recheck_codes(snap)
        self.excluded.update(
            identity_of(snap, a) for a in controls(snap) if a["kind"] == "fill" and (
                a.get("role") == "searchbox" and not a.get("picker")
                or SEARCH_FIELD.search(a.get("label", ""))))
        if self.repeated(snap):
            if (not self.account and self.form_context(snap, self.page_kind)
                    and await self.form_complete(snap)):
                if await self.scroll_for_more(snap):
                    return None
                await self.require_fresh(snap)
                return await self.finish(snap)
            if self.unchanged >= 3:
                raise HarnessStuck(self.no_form() or "Three unchanged steps made no progress")
        if await self.close_chat(snap) or await self.accept_terms(snap) or await self.untick_offers(snap) or (
                await self.spare_owner(snap)):
            return None
        await self.count_idle(snap)
        if flow.google_failed:
            for candidate in controls(snap):
                if candidate["kind"] == "click" and await google_click(snap, candidate):
                    self.skipped_clicks.add(identity_of(snap, candidate))
        if self.account is None:
            if snap["uploads"] and await self.upload_documents(snap):
                snap = await self.observation()
            # Two documents, and a pass may only bring a hidden button into view.
            for _ in range(4):
                if not await self.upload_by_button(snap):
                    break
                snap = await self.observation()
        # Country is often filled with the posting's country. A model looking for
        # empty fields skips it. Use the same guarded click and facts as any list.
        if (setup.unattended and setup.infer and not self.account
                and self.form_context(snap, self.page_kind) and not site_policy.dialog_form(self.page.url)):
            for candidate in controls(self.offered(snap)):
                question = candidate.get("list_question", "")
                if (candidate["kind"] == "click" and candidate.get("prefilled")
                        and persona.asks_home(question) and not candidate.get("submits")
                        and identity_of(snap, candidate) not in self.answers
                        and persona.home_context(question, await self.titles(
                            snap["_frame_refs"][candidate["frame"]], candidate["node"]))):
                    self.skipped_clicks.add(identity_of(snap, candidate))
                    return await self.click(snap, candidate, None)
        step, offered = None, self.offered(snap)
        if (self.going_on or self.halted) and self.account is None and self.page_kind:
            operation, action, kind = "DONE", None, self.page_kind
        else:
            snap, offered, image = await self.picture(snap)
            goal = setup.goal
            if self.account:
                goal = _ACCOUNT_GOAL.format("sign in" if flow.mode == "signin" else "sign up") + goal
            operation, step = await self.model_step(snap, offered, goal, image)
            action, kind = step.action, step.page_kind
            self.last_step, self.acted = step, True
            # Only now is this page judged: a box that code alone would leave may be ticked.
            if await self.accept_terms(snap, verified=True):
                return None
        await self.stop_if_sent()  # A delayed script had the time of the model's answer.
        # For a question only this control matters: nothing is typed.
        await self.require_fresh(
            snap, as_click(action) if action and operation == "ASK_OWNER" else action)
        self.page_kind = kind
        fields = {(a["frame"], a["node"]) for a in controls(snap)
                  if a["kind"] in {"fill", "select"}}
        if kind == "login_wall" and self.account is None and (
                snap["private_boxes"] or len(fields) < 2) or kind == "captcha" and (
                # A badge on a usable form blocks nothing (live Greenhouse).
                not fields or await captcha_open(self.page)):
            if kind == "login_wall" and await self.way_to_account(snap):
                return None
            await self.handoff(kind, await why_no_account(self.page) if kind == "login_wall" else "")
            return None
        if kind == "application_received" and not fields and not self.sending(snap):
            if self.page.url == self.led:  # Signed out, this was a form: the read may have sent it.
                self.suspect("page")
                raise HarnessBlocked("The page of the form says that an application was received")
            self.result.stop = "already_received"
            return self.result
        on_form = self.form_context(snap, kind)
        if (not fields and not on_form and not self.account and not self.result.maybe_sent
                and (kind == "error" or operation == "DONE")):
            said = verification.closed_posting(await verification.page_text(self.page))
            if said:
                await self.note("closed", said[:80], "the job is no longer open")
                raise PostingClosed(said)
        if operation == "DONE":
            if self.account:
                await self.handoff("login_wall", "Complete sign-in in the open tab")
                return None
            if not on_form:
                if await self.show_entry():
                    return None
                raise HarnessBlocked(self.no_form() or "DONE outside an application form")
            if await self.scroll_for_more(snap):
                return None
            self.going_on = False
            # After a halt code presses nothing that the model did not ask for, and the form is
            # the owner's when it is not ready.
            gaps = [] if self.halted else await self.gaps(snap)
            if await self.reveal(snap, gaps):
                return None
            # What is empty here cannot be seen any more after the next step.
            action = None if self.halted or gaps else await self.next_button(snap)
            if action is None:
                result = await self.finish(snap, last=self.halted)
                self.halted = False
                return result
            self.tried_buttons.add(identity_of(snap, action))
            operation = "CLICK"
        if action is None or action not in offered["actions"]:
            raise HarnessBlocked("The decision has no observed target")
        if step is not None and operation != "ASK_OWNER" and (
                await self.proved_anew(snap, action, step)):
            return None
        match operation:
            case "ASK_OWNER":
                assert step is not None
                await self.ask_owner(snap, action, no_fact=step.operation == "ASK_OWNER")
                return None
            case "CLICK":
                return await self.click(snap, action, step)
            case "TYPE_TEXT":
                assert step is not None
                text, executed = await self.fill(snap, action, step)
                await self.acted_on(snap, action, text=text, skipped=not executed)
            case "SELECT":
                assert step is not None
                if not await self.select(snap, action, step):
                    return None
                await self.acted_on(snap, action)
            case "WAIT":
                for _ in range(10):
                    await asyncio.sleep(0.5)
                    if not await fresh(self.page, snap):
                        break
                await self.acted_on(snap, action)
            case _:  # a scroll
                self.pressed_when = time.monotonic()
                await act(self.page, snap, action)
                await self.acted_on(snap, action)
        return None

    async def account_step(self) -> bool:
        """Read whether this is an account page; True when code did a step on it."""
        flow = self.setup.account_flow
        if self.result.uploads:
            flow.application_started = True
        if await flow.detect(self.page) is not None:
            for frame in await _writable_frames(self.page):
                self.allow_input(frame)
            await self.judge_account_page()
        self.account, terms, changed = await flow.prepare(self.page)
        self.result.login_host = flow.clean(site_host(self.page.url)) if self.account else ""
        if not self.account:
            self.result.login_note = ""
            # What went into the account page is no field of the form, also in one document.
            for identity, key in self.account_fields.items():
                self.result.typed.pop(key, None)
                self.read_back.pop(identity, None)
            self.account_fields.clear()
            self.chose_field = self.chose_field and flow.application_started
        for term in terms:
            append_once(self.result.chosen, term)
            append_once(self.result.account_terms, term)
        self.result.steps += changed
        return changed

    async def way_to_account(self, snap: Snapshot) -> bool:
        """Press "Sign in with e-mail" or "Create account" on a page that shows no password yet.

        With sending cut off, as in `press_entry`: "Register" on the page of a job may also send a
        stored profile. A page that asks for a password after it knows nobody who could apply, so
        what it held back was no application (live pages post as they change). When the press
        showed neither that nor a new page, the old one is loaded again and the form ends there.
        """
        flow = self.setup.account_flow
        if self.form_started() or self.result.maybe_sent or snap["private_boxes"]:
            return False
        start, guard = self.page.url, self.guard or await EntryGuard.start(self.page)
        if guard is None or not guard.shut:
            return False
        self.guard, held = guard, guard.held()
        document = await self.page.evaluate("performance.timeOrigin")
        self.pressed_when = time.monotonic()
        if not (pressed := await flow.press_way(self.page)):
            return False
        self.result.clicked += 1
        await asyncio.sleep(_ENTRY_WAIT_S)
        if guard.held() > held:
            if (await self.page.evaluate("performance.timeOrigin") == document
                    and await _account_page(self.page) is None):
                await self.load_again(start)
                await self.note("click", pressed, "opened no account page, with sending cut off")
                return False
            guard.renewed = True
        self.took_step("click", pressed, changed=True)
        await self.note("click", pressed, "ok")
        self.previous = None
        return True

    def repeated(self, snap: Snapshot) -> bool:
        """Measure the last step by the page; True when two in a row changed nothing."""
        previous, self.previous = self.previous, None
        if previous is None:
            return False
        last, changed = self.history[-1], snap["fingerprint"] != previous
        last["page_changed"] = changed
        if self.setup.trace is not None:
            self.setup.trace.page_changed(changed)
        if not changed and (pressed := last["click_id"]) is not None:
            # An "Open <field>" click that changed nothing is not offered again (live: "Open City"
            # on a combobox that opens only on typing was repeated).
            self.skipped_clicks.add(pressed)
        unchanged = self.unchanged = 0 if changed or last["skipped"] else self.unchanged + 1
        if unchanged:
            model = self.setup.chain.model
            self.setup.chain.no_effect()
            if self.setup.chain.model != model:
                self.unchanged = 0
        return unchanged >= 2

    async def count_idle(self, snap: Snapshot):
        """Stop the model after some steps that left the page and the run as they were.

        Scrolling up and down changes what is on the screen, not the form, so this is counted
        apart from the screen.
        """
        mark = await self.progress_mark(snap)
        if mark != self.mark:
            self.mark, self.idle = mark, 0
            if self.acted:  # A step of the model changed something: the halt is over.
                self.result.no_progress, self.halted = 0, False
        elif self.acted:
            self.idle += 1
        self.acted = False
        if self.account is not None:
            self.idle = 0  # An account page has its own rules and its own limits.
        if self.idle < MAX_IDLE_STEPS:
            return
        self.idle = 0
        await self.note("stop", "", f"{NO_PROGRESS}: {MAX_IDLE_STEPS} steps changed "
                        "neither the page nor the form")
        # The same halt twice, or a page that is no form: nothing more to try.
        if self.result.no_progress or not self.page_kind or (
                not self.form_context(snap, self.page_kind)):
            raise HarnessStuck(self.no_form() or (
                f"No progress: {MAX_IDLE_STEPS} steps in a row changed nothing"))
        # From here code goes on as after DONE, without the model.
        self.result.no_progress, self.halted = MAX_IDLE_STEPS, True

    def took_step(self, kind: str, label: str, *, text: str | None = None,
                  changed: bool | None = None, skipped: bool = False,
                  click_id: Identity | None = None, counts: bool = True) -> None:
        """Keep a step for the model's next question."""
        self.result.steps += counts
        self.history.append(PastStep(action=label, kind=kind, text=text, page_changed=changed,
                                     skipped=skipped, click_id=click_id))

    def no_form(self) -> str:
        """That no form was reached and where the run stood, when nothing was put in or asked."""
        result = self.result
        if (self.form_started() or self.account is not None or result.open_questions
                or result.site_filled or result.maybe_sent or result.waiting_for
                or result.login_host):
            return ""
        last = next((step["action"] for step in reversed(self.history)
                     if step["kind"] in {"click", "select"}), "")
        host = self.guard.host if self.guard and self.guard.retired else site_host(self.page.url)
        return f"no application form was reached on {host}" + (
            f' (last seen: "{last[:80]}")' if last else "")

    async def acted_on(
        self, snap: Snapshot, action: Control, *, text: str | None = None, skipped: bool = False,
    ) -> None:
        """The end of a step whose effect the next look measures."""
        opens = action["kind"] == "click" and action["label"].startswith("Open ")
        self.took_step(action["kind"], action["label"], text=text, skipped=skipped,
                       click_id=identity_of(snap, action) if opens else None)
        await self.note(action["kind"], target_of(action), "skipped" if skipped else "ok",
                        value=None if skipped else given_value(action, text))
        self.previous = snap["fingerprint"]

    async def select(self, snap: Snapshot, action: Control, step: Step) -> bool:
        """Choose an entry of a native list; False when the field went to the owner."""
        if action.get("submits"):
            await self.ask_owner(snap, action)
            return False
        await self.start_list(snap, action)
        data = await self.question_data(snap, action)  # The choice may replace the page.
        self.pressed_when = time.monotonic()
        await act(self.page, snap, action)
        if await self.selection_kept(snap, action):
            await self.record_answer(snap, action, step, _option_text(action), data)
        else:
            await self.leave_question(snap, action)
        await self.stop_if_sent()
        return True

    async def click(self, snap: Snapshot, action: Control, step: Step | None) -> HarnessResult | None:
        """Judge a click, then press it, skip it or leave it to the owner."""
        flow = self.setup.account_flow
        refusal = await self.cookie_refusal(snap, action)
        action = refusal or action
        # Recheck isolation immediately before relaxing the click guard.
        self.account = await flow.detect(self.page) if (
            self.account and account_allowed(self.page.url) and not flow.application_started
            and not flow.application_seen and not self.result.uploads) else None
        if self.account and not await account_control(
                snap, action, code_only=self.account.code_only):
            self.account = None
        if self.account is None and _owner_control(action):
            await self.ask_owner(snap, action)
            return None
        on_form = self.form_context(snap, self.page_kind)
        moves = self.advances(action)
        advancing = moves and refusal is None
        if refusal is not None:
            stop = None
        elif self.account and await opt_in_click(snap, action):
            stop = "skip"
        else:
            stop = await self.click_stop(snap, action)
        if (stop == "submit_point" or stop == "ready" and not self.form_context(snap)) and (
                await self.follow_link(snap, action) or await self.press_entry(snap, action)):
            if self.guard and self.guard.retired:
                self.result.stop, self.result.submit_action = "submit_point", action
                return self.result
            return None
        if self.account is None and action.get("submits") and not moves and _answers(action):
            stop = "submit_point"  # The choice itself would send the form.
        if _answers(action) and stop and not self.given(snap, action):
            await self.ask_owner(snap, action)
            return None
        self.blocking, again = [], False
        if advancing:
            if gaps := await self.gaps(snap):
                return None if await self.reveal(snap, gaps) else await self.finish(snap)
            await self.recheck_phones(snap)
            await self.recheck_lists()
            # A field the page changed keeps its step for the owner, like a question.
            self.blocking = [e for e in self.to_check if not e["settled"]] + (
                await self.required_questions())
            if self.blocking:
                stop = self.held("this step has something for you: " + ", ".join(
                    entry["question"] for entry in self.blocking)[:300])
            elif stop is None and (at := self.result.doubt.advance) is not None:
                again = not moved_on(at, await step_place(
                    snap["_frame_refs"][action["frame"]], action["node"]))
                if again:
                    stop = self.held("JobPilot pressed it before and the step did not move on")
        kind = document_for(cast(UploadTarget, action), self.setup.documents, default=True)
        skipped = bool(UPLOAD.search(action["full_label"])) and kind in self.result.uploads
        if stop == "skip":
            if (not self.account and on_form and await self.form_complete(snap)
                    and not await self.scroll_for_more(snap)):
                await self.require_fresh(snap, action)
                if action.get("role") != "button" or self.form_context(snap, around=True) or (
                        READ_MORE.fullmatch(action["label"])):
                    return await self.finish(snap)
                # No form here: the button may open or send one.
                stop = self.held("no form is here: it may open one or send one")
            else:
                stop, skipped = None, True
        if stop:
            await self.require_fresh(snap, action)
            return await (self.finish(snap) if stop == "ready"
                          else self.owner_point(snap, action, again))
        if skipped:
            self.skipped_clicks.add(identity_of(snap, action))
            await self.acted_on(snap, action, skipped=True)
            return None
        cookies = refusal is not None or about_cookies(action) or (
            self.account is None and refuses(action))
        return await self.press(
            snap, action, step, document=kind, advancing=advancing, on_form=on_form,
            # Until a form appears, a press on a page without one may have sent something,
            # whatever the button is called.
            blind=self.account is None and not on_form and not cookies,
            submits=bool(action.get("submits")) and not cookies)

    async def owner_point(self, snap: Snapshot, action: Control, again: bool) -> HarnessResult | None:
        """The press is the owner's: the end of a form, or a wait on an earlier step."""
        self.result.stop, self.result.submit_action = "submit_point", action
        # Without a submit word, the stop is an advance button without proof; on a page without
        # a form, "Postuler" opens one or sends a stored profile.
        if matches_words(action, STRICT_SUBMIT) and not (
                self.account is None and not self.form_context(snap, around=True)):
            return await self.finish(snap, "submit_point", action)
        if self.setup.alone:
            return self.result  # Nobody will press it.
        outcome = await self.owner_advance(snap, action, again=again)
        if outcome != "changed":
            if outcome == "confirmed":
                self.result.stop = "already_received"
            return self.result
        self.tried_buttons.clear()
        self.result.stop, self.result.submit_action = "ready", None
        self.took_step("click", action["label"], changed=True, counts=False)
        return None

    async def press(
        self, snap: Snapshot, action: Control, step: Step | None, *, document: str | None,
        advancing: bool, on_form: bool, blind: bool, submits: bool,
    ) -> HarnessResult | None:
        """Press a control and keep what the press proves, or what it leaves in doubt."""
        result, identity = self.result, identity_of(snap, action)
        frame = snap["_frame_refs"][action["frame"]]
        answers, uploads = _answers(action), bool(UPLOAD.search(action["full_label"]))
        if self.account:
            self.open_guard()
            await self.setup.account_flow.before_click(self.page, action, self.account)
        if answers:
            self.allow_input(frame)
            if self.account is None:
                self.setup.account_flow.application_started = True
            self.chose_field = True
        # Input may succeed even when navigation or settling raises: the evidence comes first.
        before, doubted = result.doubt, self.result.maybe_sent
        result.clicked += 1
        if submits or advancing:
            self.suspect("press")
        elif blind and not doubted:
            self.suspect("page")
        # "Read more" is the one press allowed on a page without a form. It counts as harmless
        # only when the browser sent nothing at all while it was pressed.
        unfold = blind and not doubted and identity in self.unfolded
        self.chooser_document, self.advance_pause = document, advancing
        self.arrival_host = site_host(self.page.url) if (
            not (result.typed or result.uploads or self.chose_field or on_form)
            and action.get("opens_page")
            and (matches_words(action, SUBMIT_PATTERN) or matches_words(action, INTEREST))) else None
        baseline = marked = None
        if advancing:
            baseline, marked = await self.page_baseline(action), await self.marks()
            result.doubt = replace(  # From here on the fields may change.
                result.doubt, upload=None, advance=await step_place(frame, action["node"]))
        if self.result.maybe_sent and not doubted and (advancing or blind or self.account is not None):
            result.doubt = replace(result.doubt, page=await self.page_before(
                place=result.doubt.advance if advancing else None, proven=True,
                link_from=self.page.url if blind and action.get("opens_page") else ""))
        if (advancing and not submits and not doubted and result.doubt.page and result.doubt.advance
                and self.setup.unattended and frame == self.page.main_frame
                and re.fullmatch(r"review|vérifier|überprüfen", action["label"].strip(), re.I)):
            self.reviewing = result.doubt.page, await frame.evaluate("performance.timeOrigin")
        self.entered = None
        question = action.get("list_question", "")
        listing = (question and self.setup.infer is not None
                   and self.setup.unattended and not self.account and on_form
                   and not (answers or uploads or advancing or submits or action.get("submits"))
                   and not owner_only(question) and identity not in self.answers
                   and identity not in self.questions and not site_policy.dialog_form(self.page.url))
        if listing:
            await on_node(identity, "c.rememberLists(); return true")
        if answers or uploads or listing:
            await self.note_input(snap, action)
        requests: list[Request] = []
        tabs = len(self.page.context.pages)

        def heard(request: Request):
            requests.append(request)

        if unfold:
            self.page.context.on("request", heard)
        try:
            self.pressed_when = time.monotonic()
            # A press that answers or uploads is work on the form.
            await act(self.page, snap, action, answer=answers or uploads)
            await self.drain_choosers()
            if unfold:
                await asyncio.sleep(_UNFOLD_WAIT_S)
                if not requests and len(self.page.context.pages) == tabs and (
                        result.doubt.by == "page"):
                    result.doubt = before
        except ChoiceRefused:
            await self.ask_owner(snap, action)
            return None
        except StalePage:
            # Nothing was clicked: the page changed before the press. Counted as one, the next
            # look would leave the button to the owner as "pressed before" (live 2026-12-30, on
            # the first step of a form).
            result.doubt = before
            result.clicked -= 1
            raise
        except Exception:
            if answers:
                assert step is not None
                await self.record_answer(snap, action, step, _option_text(action))
            raise
        finally:
            self.chooser_document = "cv"
            if unfold:
                self.page.context.remove_listener("request", heard)
        if (refuses(action) and not self.account and not self.form_context(snap)
                and not result.maybe_sent and not self.entries):
            self.after_banner = snap["url"], frame_state(snap, 0)["page_key"][0]
        if dismissed := refused_lines(action):
            # Only past steps. Read everything that remains on the page again.
            for history in (result.step_words, result.strict_words, result.left_words):
                history[:] = [line for line in history if _normal(line) not in dismissed]
        if listing:
            await self.stop_if_sent()
            await self.answer_list(snap, action, question)
        if answers:
            answer = _option_text(action) if action.get("owner") is None else (
                await self.entry_taken(snap, action))
            if answer is None:  # Pressed, and the box shows nothing of it: no answer.
                await self.stop_if_sent()
                await self.ask_owner(snap, action)
                return None
            if answer:  # Otherwise the entry opened a further part of its list.
                assert step is not None  # Code presses no answer without a step of the model.
                await self.record_answer(snap, action, step, answer)
                if await self.left_page(snap, action):
                    self.suspect("press")  # A script behind the choice may have sent the form.
            await self.stop_if_sent()
        if advancing:
            assert baseline is not None  # It was taken before the press.
            if not await self.advanced(baseline[0]):
                return await self.no_advance(snap, action, before, baseline, marked)
            self.pass_step()
            self.tried_buttons.clear()
        if action.get("role") in {"checkbox", "switch"}:
            self.clicked_toggles.add(identity)
        await self.acted_on(snap, action)
        return None

    async def no_advance(
        self, snap: Snapshot, action: Control, before: Doubt, baseline: Baseline,
        marked: set[Identity] | None,
    ) -> HarnessResult | None:
        """The step stayed after a press. The page may still be working on it: never press twice."""
        self.took_step("click", action["label"], changed=False)
        refused = await self.refused_step(snap, action, baseline[1], marked)
        if refused:
            # The page says what is wrong, on a step that is not the last: the press sent
            # nothing, and may be made again once.
            self.result.doubt = replace(before, upload=None)
            self.tried_buttons.discard(identity_of(snap, action))
            self.going_on = False
            if await self.give_back(refused):
                return None
            self.held(await self.leave_refused(refused))
            if self.setup.alone:
                self.result.stop, self.result.submit_action = "submit_point", action
                return self.result
        outcome = await self.owner_advance(snap, action, None if refused else baseline)
        if outcome != "changed":
            self.result.stop = "already_received" if outcome == "confirmed" else "submit_point"
            self.result.submit_action = self.result.submit_action or action
            return self.result
        self.tried_buttons.clear()
        self.result.submit_action = None
        self.history[-1]["page_changed"] = True
        return None


async def run_harness(page: Page, setup: Setup) -> HarnessResult:
    """Fill the form that *page* shows; the caller's page and context stay open."""
    run = _Run(page, setup)
    clean, cancel, ended = setup.account_flow.clean, setup.cancel_event, "stopped"
    tasks: list[asyncio.Task[HarnessResult | bool]] = []

    async def bounded_run():
        # Keep the timeout in the worker task so handoff can restore it during
        # cancellation before the timeout context exits.
        async with asyncio.timeout(setup.work_seconds) as timeout:
            run.timeout = timeout
            return await run.run()

    try:
        page.on("filechooser", run.filechooser)
        page.on("request", run.review_activity)
        try:
            tasks.append(asyncio.create_task(bounded_run()))
            if cancel is not None:
                tasks.append(asyncio.create_task(cancel.wait()))
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            if cancel is not None and cancel.is_set():
                raise HarnessBlocked("Application cancelled")
            tasks[0].result()  # Raises what stopped the run.
            ended = run.result.stop
            return run.result
        finally:
            page.remove_listener("filechooser", run.filechooser)
            page.remove_listener("request", run.review_activity)
            if run.guard is not None:
                run.open_guard()
                await run.guard.stop()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await asyncio.gather(*run.choosers, return_exceptions=True)
    except TimeoutError as exc:
        ended = "work time limit reached"
        raise HarnessStuck("Harness wall-clock time limit reached", result=run.result) from exc
    except Exception as exc:
        safe = clean(str(exc))
        if not isinstance(exc, HarnessBlocked) or safe != str(exc):
            # Without its cause when that cause repeats what may not be told.
            raise HarnessBlocked(safe, result=run.result) from (
                exc if safe == str(exc) else None)
        exc.result = run.result
        raise
    finally:
        result = run.result
        result.work_seconds = max(0, time.monotonic() - run.started_at - run.off_seconds)
        run.note_site_values()
        result.no_form = run.no_form()
        if result.no_form and setup.account_flow is not None and setup.account_flow.beside_account:
            # The sign-up took a CV or a name, and no form came after it: the page that follows
            # may thank for an application in words that JobPilot does not know.
            run.suspect("press")
        if setup.trace is not None:
            # The class of an error only: its text can hold what the page or the owner wrote.
            failure = sys.exc_info()[1]
            if failure is not None and ended == "stopped":
                ended = "stopped: " + (
                    str(failure) if isinstance(failure, HarnessStuck) else type(failure).__name__)
                if type(failure) is HarnessBlocked and failure.__cause__ is not None:
                    ended += " (" + type(failure.__cause__).__name__ + ")"
            try:
                detail = " (possible send: " + result.doubt.reason + ")" if (
                    result.maybe_sent and result.doubt.reason) else ""
                await asyncio.shield(run.note("end", "", ended + detail))
                await asyncio.shield(setup.trace.flush())
            except Exception:  # noqa: BLE001 - the end of the trace stops nothing
                pass
        if (report := result.report) is not None:
            result.report = replace(report, missing=clean(report.missing),
                                    invalid=clean(report.invalid),
                                    not_read_back=clean(report.not_read_back))
        for item in dataclass_fields(result):
            setattr(result, item.name, clean(getattr(result, item.name)))
        if ended == result.stop and result.report is not None:
            result.last_look = run.ready_snapshot
