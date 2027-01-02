# pyright: strict, reportPrivateUsage=false
"""What a run of the form driver gives back, and how it stops."""

from __future__ import annotations

from contextlib import suppress
from dataclasses import dataclass, field
from typing import Literal, NotRequired, TypedDict
from urllib.parse import urlsplit

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Frame, Page, Request

from .form_model import (
    NOT_LOADED,
    worst_concern,
)
from .page_types import (
    Control,
    Identity,
    Snapshot,
    controls,
)
from .send_guard import (
    StepPlace,
)


#: How the reason of a form begins that JobPilot ended without the owner, and that it did not
#: send. The queue reads it: such a job may be tried once more.
NOT_SENT = "Not sent: "
#: The same where a send cannot be excluded. Such a job is never tried again.
MAYBE_SENT = ("This form may have been sent, so JobPilot does not try it again. "
              "An answer of the employer by e-mail settles it.")


class HarnessBlocked(RuntimeError):
    """The application needs owner input or another application strategy."""

    def __init__(self, message: str, *, result: HarnessResult | None = None):
        super().__init__(message)
        self.result = result


class PostingClosed(HarnessBlocked):
    """The employer's page says that the job is no longer open; this run put nothing in.

    Two readings agree: the form model saw no application form, and code found the sentence.
    """

    def __init__(self, sentence: str, *, result: HarnessResult | None = None):
        super().__init__("the page says that the job is no longer open", result=result)
        self.sentence = sentence


class SiteObjected(HarnessBlocked):
    """The job site objected to its page in the owner's session, before the form was touched."""


class HarnessStuck(HarnessBlocked):
    """The harness exhausted a progress, action, request, or time limit."""


async def used_since(snap: Snapshot) -> bool:
    """Whether anybody used the form since *snap*, at a time when JobPilot pressed nothing.

    True also when that cannot be told: a page of its fields that is another one now may be
    what came after a send.
    """
    def has_fields(index: int) -> bool:
        return any(a["kind"] in {"fill", "select"} and a["frame"] == index
                   for a in controls(snap))

    try:
        for index, (frame, state) in enumerate(zip(snap["_frame_refs"], snap["frames"])):
            if state is None or frame.is_detached() and not has_fields(index):
                continue
            origin, used = await frame.evaluate("""() => {
                const c = window.__jobpilotHarness;
                return [performance.timeOrigin, c ? c.presses + c.submitted : 0];
            }""")
            if origin != state["page_key"][0]:
                if frame.parent_frame is None or has_fields(index):
                    return True
            elif used > state["presses"] + state["submitted"]:
                return True
    except PlaywrightError:
        return True
    return False


@dataclass(frozen=True)
class ReadyReport:
    ready: bool
    missing: list[str]
    invalid: list[str]
    not_read_back: list[str]
    filled: int
    cv: bool | None
    # The button or step that still follows, when this is not the last part of the form.
    next_step: str = ""
    # Optional fields nobody answered: they do not stop the owner, but he should know.
    left_empty: list[str] = field(default_factory=list[str])


#: What stands over a field: see `titles_above`.
type Titles = dict[str, list[str]]


class Typed(TypedDict):
    """A value that JobPilot typed."""

    label: str
    value: str
    source: str | None  # the id of the fact, or "written"
    document: object


class OpenQuestion(TypedDict):
    """A question that waits for the owner."""

    question: str
    options: list[str]
    kind: str
    required: bool
    settled: bool
    note: NotRequired[str]
    beside: NotRequired[str]  # what the page says beside a box that only says "I accept"


class Answer(TypedDict):
    """An answer that JobPilot gave. ``fact_id`` is None for a text that a model wrote."""

    question: str
    options: list[str]
    value: str
    fact_id: str | None
    new: bool  # nobody approved this pairing before
    model: NotRequired[str]
    file: NotRequired[str]
    above: NotRequired[Titles]


def open_question(question: str, *, options: list[str] | None = None, kind: str = "fact",
                  required: bool = True) -> OpenQuestion:
    return OpenQuestion(
        question=question, options=options or [], kind=kind, required=required, settled=False)


class SendWatch:
    """Whether the page or the owner may have sent the form since a moment.

    A press or a submit outside Google's widget counts, and a request that carries the answer
    of the widget: a script can send without either. The statistics of a page do not count.
    """

    def __init__(self, page: Page):
        self.page = page
        self.before: dict[Frame, tuple[float, int, bool]] = {}
        #: The address and body of each request, and whether it only reads; None: not readable.
        self.posted: list[tuple[bytes, bool] | None] = []
        self.answers: set[str] = set()

    @classmethod
    async def start(cls, page: Page) -> SendWatch:
        watch = cls(page)
        for frame in page.frames:
            if not _widget_url(frame.url):
                with suppress(PlaywrightError):  # A frame that goes away now held nothing.
                    watch.before[frame] = await frame.evaluate(_USES)
        page.on("request", watch.note)
        return watch

    def note(self, request: Request) -> None:
        if not _widget_url(request.url):
            read = request.method in ("GET", "HEAD", "OPTIONS")
            # The body of a form with a file cannot always be read here.
            hidden = not read and request.post_data_buffer is None and (
                "multipart" in request.headers.get("content-type", ""))
            self.posted.append(None if hidden else (
                request.url.encode() + b" " + (request.post_data_buffer or b""), read))

    async def sent(self) -> bool:
        for frame, (document, uses, fields) in self.before.items():
            try:
                now, used, _ = await frame.evaluate(_USES)
            except PlaywrightError:
                now, used = None, 0
            # A frame without a field, such as an advert, may load again.
            if (now != document if fields or frame is self.page.main_frame else False) or (
                    now == document and used > uses):
                return True
            with suppress(PlaywrightError):
                self.answers.update(await frame.evaluate(
                    "() => [...document.querySelectorAll('[name=g-recaptcha-response]')]"
                    ".map(e => e.value)"))
        answers = [answer.encode() for answer in self.answers if answer]
        return any(item is None or any(answer in item[0] for answer in answers)
                   or not item[1] and b"g-recaptcha-response" in item[0] for item in self.posted)

    def stop(self) -> None:
        with suppress(KeyError, ValueError):  # Stopped before.
            self.page.remove_listener("request", self.note)


async def watch_press(page: Page, action: Control) -> None:
    """Note a press of this button (or a form sent), for a page that shows no reaction."""
    for frame in page.frames:
        with suppress(PlaywrightError):
            await frame.evaluate("""labels => {
                window.__jobpilotPressed = false;
                const clean = t => String(t||'').replace(/\\s+/g,' ').trim();
                addEventListener('submit', () => { window.__jobpilotPressed = true; }, true);
                addEventListener('click', event => {
                    const e = event.composedPath().find(x => x.matches &&
                        x.matches('button,a,input,[role="button"]'));
                    if (e && labels.includes(clean(e.innerText || e.value || e.ariaLabel)))
                        window.__jobpilotPressed = true;
                }, true);
            }""", [action["label"], action["full_label"]])


async def was_pressed(page: Page, form: Frame | None = None) -> bool:
    """Whether the watched button was pressed. A new document in the frame *form* counts too:
    it may be what follows the press."""
    for frame in {*page.frames, *([form] if form else [])}:
        try:
            pressed = await frame.evaluate("window.__jobpilotPressed ?? null")
        except PlaywrightError:
            return True  # Unreadable: nobody can say that it was not pressed.
        if pressed or pressed is None and frame is form:
            return True
    return False


@dataclass(frozen=True)
class PageBefore:
    """The page before something that may have sent the application."""

    texts: dict[Frame, tuple[str, str | None]]  # the address and text of each frame
    fields: set[str]  # the names of the visible fields
    place: StepPlace | None  # where the step bar stood; None when a press only opened a form
    proven: bool = False  # the step bar said that the button does not send
    link_from: str = ""  # the address of the page, when a plain link was followed


@dataclass(frozen=True)
class Doubt:
    """What may have sent the application, in one value: a press that proves harmless puts the
    value of before back."""

    by: Literal["", "press", "page"] = ""  # a button, or the page by itself after an input
    page: PageBefore | None = None  # while a later page can still settle the doubt
    advance: StepPlace | None = None  # where the step bar stood at JobPilot's last advance
    upload: PageBefore | None = None  # the page before the first file of this step
    reason: str = ""  # what prevented an advance from being verified, without any page text


#: How a run ended: the button that sends is left to the owner (``submit_point``), the site
#: already has the application, the owner is needed, or the form is ready.
type Stop = Literal["ready", "needs_owner", "submit_point", "already_received"]


@dataclass
class HarnessResult:
    stop: Stop
    submit_action: Control | None
    typed: dict[str, Typed]
    needs_you: list[str]
    written: list[str]
    uploads: list[str]
    steps: int
    doubt: Doubt = Doubt()
    clicked: int = 0
    form_gone: bool = False  # the page shows no form at the end
    # The owner pressed the button JobPilot left to them, and the page did not visibly change.
    owner_pressed: bool = False
    press_why: str = ""  # why the last press was left to the owner, in words for the owner
    # Answers the model picked by clicking (dropdown options, radios, checkboxes): shown to the
    # owner for review, since they can be claims ("Right to work: Yes").
    chosen: list[str] = field(default_factory=list[str])
    login_host: str = ""
    login_note: str = ""
    no_form: str = ""  # that the run ended before a form, and where it stood
    open_questions: list[OpenQuestion] = field(default_factory=list[OpenQuestion])
    answers_used: list[Answer] = field(default_factory=list[Answer])
    model: str = ""
    report: ReadyReport | None = None
    site_filled: list[str] = field(default_factory=list[str])
    waiting_for: Literal["", "captcha", "permission"] = ""
    work_seconds: float = 0
    # Without the owner: the notices ticked for him, and the offers left empty.
    accepted_terms: list[str] = field(default_factory=list[str])
    accepted_shown: list[str] = field(default_factory=list[str])  # the same as they stand on the page
    accepted_by_sending: list[str] = field(default_factory=list[str])
    account_terms: list[str] = field(default_factory=list[str])
    left_unticked: list[str] = field(default_factory=list[str])
    # The file names that a step showed somewhere else than in a list of stored files.
    kept_by_site: list[str] = field(default_factory=list[str])  # the site's notice, accepted
    outside_lists: list[str] = field(default_factory=list[str])
    step_words: list[str] = field(default_factory=list[str])  # what the pages say about sending
    # The same by the rule of any page: of the steps on a page that is not of a job site
    # read live and of the frames of another site (`strict_words`, judged so at any send),
    # and of the steps on such a site (`left_words`, judged so when the send is elsewhere).
    strict_words: list[str] = field(default_factory=list[str])
    left_words: list[str] = field(default_factory=list[str])
    # At a look the page was not of a job site read live alone (`other_site`), whether it
    # showed a form, a sign-up or nothing to fill, and whether it could be read; a rule
    # of such a site could have its effect (`site_rules`): a modal dialog stood open on its
    # page at a look, whether the page showed a form then or not; a list of stored files was
    # settled; an upload was proven by its list. A form with both is of two sites, and no
    # rule of one site can vouch for it.
    other_site: bool = False
    site_rules: bool = False
    # A step whose words could not be read, and not because the page was leaving.
    unread: list[str] = field(default_factory=list[str])
    unlisted: list[str] = field(default_factory=list[str])  # values that the page reader does not list
    # The addresses of the applicant's account that a job site put into its own form, as the
    # last step with such a field showed them, each with the texts over its field.
    account_addresses: dict[str, list[str]] = field(default_factory=dict[str, list[str]])
    account_sent: list[str] = field(default_factory=list[str])  # such an address, let through
    # What a step said beside the notice of its job site.
    beside_notice: list[str] = field(default_factory=list[str])
    stored_files: list[str] = field(default_factory=list[str])  # of the lists that are settled
    # Each entry of such a list, as an element of a page; and where each value that nobody
    # was shown stood as a choice of a stored file. JobPilot's own file is excused there only.
    own_entries: set[Identity] = field(default_factory=set[Identity])
    unlisted_at: dict[str, set[Identity]] = field(default_factory=dict[str, set[Identity]])
    # The country lists of phone widgets, as each was last seen: see PageRead.countries.
    countries: dict[str, tuple[str, bool]] = field(default_factory=dict[str, tuple[str, bool]])
    # Pictures of any step that are large enough for a sentence and have no words code can read.
    pictures: list[str] = field(default_factory=list[str])
    # The page as the ready check found it, on and off the screen, and the typed values of
    # earlier steps.
    ready_markers: str = ""
    # What stands above each value that the site filled in, by the text in site_filled.
    above: dict[str, Titles] = field(default_factory=dict[str, Titles])
    page_signature: str = ""  # of the page that autopilot judged; the last look compares it
    passed: list[str] = field(default_factory=list[str])
    # Fields where the page changed or stopped what JobPilot typed: such a form is never ready.
    interrupted: list[str] = field(default_factory=list[str])
    field_issues: dict[str, str] = field(default_factory=dict[str, str])
    # The owner pressed a key or the mouse in the form while a model was asked: maybe he sent it.
    owner_used: bool = False
    # At the ready check; JobPilot presses nothing after it. Page data, so never in a message.
    last_look: Snapshot | None = field(default=None, repr=False)
    # From the automated try at a CAPTCHA until the click that sends.
    send_watch: SendWatch | None = field(default=None, repr=False, compare=False)
    # The steps in a row that changed nothing when the run was stopped for that; 0 otherwise.
    no_progress: int = 0
    # With `verify_forms`, the worst judgement of the form at any step so far, and the step that
    # gave it: "" while no model has judged, "none", or a reason to hold. It never gets better.
    concern: str = ""
    concern_step: int = 0
    # The latest page had not loaded when the model looked: it has still to be judged.
    unjudged: bool = False

    @property
    def maybe_sent(self) -> bool:
        """After this nobody may assume that nothing was sent."""
        return self.doubt.by != ""

    def judged(self, concern: str) -> None:
        """Take in the judgement of one more step: a later "none" takes nothing back."""
        self.unjudged = concern == NOT_LOADED
        if self.unjudged:
            return
        worst = worst_concern(self.concern, concern)
        if worst != self.concern:
            self.concern, self.concern_step = worst, self.steps + 1
_WIDGET_HOSTS = frozenset({"www.google.com", "google.com", "www.recaptcha.net", "recaptcha.net"})


# The document, what was pressed or submitted in it, and whether it holds a field.
_USES = """() => {
    const c = window.__jobpilotHarness;
    return [performance.timeOrigin, c ? c.presses + c.submitted : 0,
            !!document.querySelector('input,select,textarea,button')];
}"""


def _widget_url(url: str) -> bool:
    """Whether this is an address of Google's own reCAPTCHA widget."""
    parts = urlsplit(url)
    return parts.hostname in _WIDGET_HOSTS and parts.path.startswith("/recaptcha/")
