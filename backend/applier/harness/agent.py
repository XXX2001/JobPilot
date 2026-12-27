"""Observe, choose, and execute bounded application steps up to owner review.

Adapted from browser-use/jev-ultrafast, jev_ultrafast/agent.py (MIT License).
https://github.com/browser-use/jev-ultrafast
"""

import asyncio
import re
from collections.abc import Awaitable, Callable, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, fields, replace
from pathlib import Path

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page

from backend.applier import verification
from backend.applier.captcha_handler import check_and_handle_captcha
from backend.browser.chrome import owner_answers

from .account_flow import (
    OPT_IN_WORDS,
    SIGNIN_WORDS,
    SIGNUP_WORDS,
    VERIFY_WORDS,
    AccountError,
    AccountFlow,
    AccountPage,
    _account_page,
    _writable_frames,
    account_allowed,
    account_control,
    google_click,
    google_host,
    opt_in_click,
    site_host,
)
from .decide import Decision, DecisionError, RequestTooLong, classify_page, decide, pick_slot
from .execute import ChoiceRefused, StalePage, act, attach
from .form_model import (
    CallLimit,
    Fact,
    FormModelError,
    ModelChain,
    _about_cookies,
    _answers,
    _group,
    _option_text,
    _owner_control,
    _question,
    control_key,
    declares_by_pressing,
    owner_only,
    plain_identity,
    sends_by_assent,
    supports,
    yes_no,
)
from .marks import black_out, draw_marks
from .send_guard import another_step_follows, step_changed, step_evidence, watch_step
from .snapshot import ADVANCE_PATTERN, SUBMIT_PATTERN, fresh, observe

_POLL_SECONDS = 5
_MAX_REQUESTS = 120
MAX_COMPLETION_SCROLLS = 20
HANDOFF_TIMEOUT_S = 600
_LAST_READ_S = 10
_ADVANCE_WAIT_S = 10
_ADVANCE_POLL_S = 0.1
_STRICT_SUBMIT = re.compile(
    r"submit|send|envoyer|soumettre|finish|complete|terminer|bewerben|absenden|"
    r"einreichen|abschicken|postule|postulez|candidater|valider|déposer|transmettre|confirm|"
    r"enviar|invia|verzenden|solliciteren",
    re.IGNORECASE,
)
_UPLOAD = re.compile(
    r"\b(?:attach|upload|resume|résumé|cv|curriculum|cover|lettre|motivation)\b", re.I
)
_ADVANCE_WORD = re.compile(
    r"\b(?:next|continue|continuer|suivante?|weiter|review|proceed|poursuivre|fortfahren)\b", re.I
)
_LETTER = re.compile(r"\b(?:cover|lettre|motivation)\b", re.I)
_CV = re.compile(r"\b(?:resume|résumé|cv|curriculum)\b", re.I)
_CONSENT = re.compile(
    r"^(?:accept(?: cookies)?|agree|got it|close|dismiss|accepter|j'accepte|fermer|"
    r"tout accepter|alle akzeptieren|schließen)$",
    re.I,
)
# Closing something accepts nothing; the other words above do.
_CLOSE = re.compile(r"^(?:got it|close|dismiss|fermer|schließen)$", re.I)
# On a page without a form, one press of such a control can send a stored profile.
_INTEREST = re.compile(r"\b(?:interested|intéressée?|interessiert)\b", re.I)
_STORED_PROFILE = re.compile(
    r"\b(?:quick|easy|express|instant|rapide|simplifiée?|schnell\w*|(?:one|1)[\s-]?click|en (?:un|1) clic|"
    r"saved|stored|enregistrée?|gespeichert\w*|with|avec|mit|profil\w*)\b", re.I
)
_MAILBOX = re.compile(r"^(?:mail|webmail|outlook|messagerie)\.|(?:^|\.)outlook\.", re.I)
_MAY_HAVE_SENT = "The page may have sent the application while JobPilot filled it in"
_NON_SUBMIT_ROLES = {
    "checkbox",
    "radio",
    "option",
    "combobox",
    "switch",
    "tab",
    "menuitem",
    "menuitemradio",
    "gridcell",
}
_CHOICE_ROLES = {"radio", "checkbox", "switch"}
_SEARCH_FIELD = re.compile(
    r"\b(?:search|rechercher?|recherche par|suche|suchen|keywords?|mot-clé|mots-clés)\b", re.I
)
_UPLOAD_TARGET = """e => ({
    label: window.__jobpilotHarness?.guard(e, true)?.[2] || '',
    submits: !!window.__jobpilotHarness?.guard(e, true)?.[14],
    name: e.name || '', input_id: e.id || '', accept: e.accept || '',
    nearby_text: e.parentElement?.innerText || ''
})"""


class HarnessBlocked(RuntimeError):
    """The application needs owner input or another application strategy."""

    def __init__(self, message, *, result=None):
        super().__init__(message)
        self.result = result


class HarnessStuck(HarnessBlocked):
    """The harness exhausted a progress, action, request, or time limit."""


def profile_slots(
    full_name: str,
    email: str,
    phone: str,
    location: str,
    linkedin_url: str,
    extra: dict[str, str],
) -> dict[str, tuple[str, str]]:
    names = full_name.split()
    values = {
        "first_name": names[0] if names else "",
        "last_name": " ".join(names[1:]),
        "full_name": full_name,
        "email": email,
        "phone": phone,
        "location": location,
        "linkedin_url": linkedin_url,
    }
    slots = {
        key: (f"{key.replace('_', ' ')}: {value}", value)
        for key, value in values.items()
        if value.strip()
    }
    # Separate IDs preserve additional answers even when a key names a standard slot.
    slots.update(
        {
            f"extra_{index}": (f"{key}: {value}", value)
            for index, (key, value) in enumerate(extra.items())
            if value.strip()
        }
    )
    slots["needs_written_answer"] = ("Write an answer using only the stored CV and profile.", "")
    slots["leave_empty"] = ("No stored value answers this field; leave it for the owner.", "")
    return slots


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


@dataclass
class HarnessResult:
    stop: str
    submit_action: dict | None
    typed: dict[str, dict]
    needs_you: list[str]
    written: list[str]
    uploads: list[str]
    steps: int
    clicked_submit: bool = False
    clicked: int = 0
    # The page may have sent the form by itself when a value went in, or shows no form at the end:
    # after either of these, or a click that submits, nobody may assume that nothing was sent.
    maybe_sent: bool = False
    form_gone: bool = False
    # The owner pressed the button JobPilot left to them, and the page did not visibly change.
    owner_pressed: bool = False
    # Answers the model picked by clicking (dropdown options, radios, checkboxes): shown to the
    # owner for review, since they can be claims ("Right to work: Yes").
    chosen: list[str] = field(default_factory=list)
    login_host: str = ""
    login_note: str = ""
    open_questions: list[dict] = field(default_factory=list)
    answers_used: list[dict] = field(default_factory=list)
    model: str = ""


class _LimitedClient:
    def __init__(self, client, clean=lambda value: value):
        self.client = client
        self.model = client.model
        self.requests = 0
        self.clean = clean

    async def post(self, body):
        if self.requests >= _MAX_REQUESTS:
            raise HarnessStuck("Reached the model request limit")
        self.requests += 1
        return await self.client.post(self.clean(body))


def _identity(snap, action):
    index = action["frame"]
    # Node IDs restart on navigation; a new document must get new fill opportunities.
    return (snap["_frame_refs"][index], snap["frames"][index]["page_key"][0], action["node"])


def _document(target, documents, *, default=False, single_upload=False):
    own = " ".join(
        target.get(key, "") for key in ("full_label", "label", "name", "input_id")
    ).strip()
    # Treat identifier separators as word boundaries (e.g. cover_letter).
    hint = (own or target.get("nearby_text", "").strip()).replace("_", " ")
    letter, cv = bool(_LETTER.search(hint)), bool(_CV.search(hint))
    if letter and cv:
        return None  # Shared nearby text does not identify either input.
    if letter:
        kind = "letter"
    elif (
        cv
        or default
        or (
            single_upload
            and not hint
            and re.search(r"pdf|word|\.doc", target.get("accept", ""), re.I)
        )
    ):
        kind = default if isinstance(default, str) and not cv else "cv"
    else:
        return None
    return kind if documents.get(kind) else None


def _append_once(items, value):
    if value not in items:
        items.append(value)


def _kept(value, shown):
    """Whether a field shows what was typed; a page may format it, not shorten or replace it."""
    typed, shown = (re.sub(r"[\W_]", "", text).casefold() for text in (value, shown))
    if not typed:
        return bool(shown)
    # "+33 6..." may become "06...".
    return typed in shown or typed.isdigit() and len(typed) >= 9 and shown[-9:] == typed[-9:]


def _click_labels(action):
    return (action["full_label"].strip(), action.get("full_text", "").strip())


def _matches(action, pattern):
    return any(pattern.search(label) for label in _click_labels(action))


def about_cookies(action):
    return _about_cookies(" ".join(_click_labels(action)), action)


def _advance_only(action):
    labels = [label for label in _click_labels(action) if label]
    return bool(labels) and all(ADVANCE_PATTERN.fullmatch(label) for label in labels)


@dataclass
class _Run:
    page: Page
    goal: str
    slots: dict
    documents: dict[str, Path]
    writer: Callable[[dict], Awaitable[str | None]] | None
    client: _LimitedClient | None
    job_id: int | None
    cancel_event: asyncio.Event | None
    max_actions: int
    notify: Callable[[str, str], Awaitable[None]] | None
    account_flow: AccountFlow
    account: AccountPage | None = None
    result: HarnessResult = field(
        default_factory=lambda: HarnessResult("ready", None, {}, [], [], [], 0)
    )
    history: list = field(default_factory=list)
    excluded: set = field(default_factory=set)
    skipped_clicks: set = field(default_factory=set)
    completion_scrolls: int = 0
    attached: set = field(default_factory=set)
    choosers: list = field(default_factory=list)
    clicked_toggles: set = field(default_factory=set)
    chose_field: bool = False
    chooser_document: str | None = "cv"
    timeout: asyncio.Timeout | None = None
    chain: ModelChain | None = None
    facts: Sequence[Fact] = ()
    may_type: Callable[[str], bool] = lambda url: True
    skipped: set = field(default_factory=set)
    questions: dict = field(default_factory=dict)
    answers: dict = field(default_factory=dict)
    blocking: list = field(default_factory=list)  # required questions the owner answers first
    models: list = field(default_factory=list)
    known: Callable[[str, list, Fact, str], Awaitable[bool]] | None = None
    entered: tuple | None = None  # the page just before the last value JobPilot gave

    def allow_input(self, frame):
        while frame.parent_frame is not None and frame.url in {"about:blank", "about:srcdoc"}:
            frame = frame.parent_frame
        if not self.may_type(frame.url):
            host = site_host(frame.url) or frame.url
            raise HarnessBlocked(f"Owner permission is needed before entering data on {host}.")

    async def observation(self):
        snap = await observe(self.page, values=[f.value for f in self.facts]) if self.chain else (
            await observe(self.page)
        )
        if self.chain and self.account is None:
            for action in snap["actions"]:
                if (
                    ("nearby" in action or "group" in action)
                    and action.get("role") not in {
                        "option", "menuitem", "menuitemradio", "gridcell"
                    }
                    and _owner_control(action)
                ):
                    await self.leave_question(snap, action)
        return snap

    def question_key(self, snap, action):
        identity = _identity(snap, action)
        group = _group(action)
        if action.get("role") in {"option", "menuitem", "menuitemradio"} and _question(action):
            owners = {_identity(snap, a) for a in snap["actions"]
                      if a.get("frame") == action["frame"]
                      and (a.get("role") == "combobox" or "expanded" in a)
                      and a.get("full_label") == _question(action)}
            if len(owners) == 1:
                return next(iter(owners))
            group = (action["frame"], "list", _question(action))
        return (*identity[:2], group or identity[2])

    async def question_data(self, snap, action):
        # The page reader names an unlabelled field after its role.
        label = action.get("full_label") or action.get("label", "")
        around = action.get("full_nearby") or action.get("nearby", "")
        question = _question(action) or (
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
                a.get("full_label") or a["label"] for a in snap["actions"]
                if a.get("node") is not None
                and a.get("role") == action.get("role")
                and self.question_key(snap, a) == self.question_key(snap, action)
            ))
        return question, options

    async def leave_question(self, snap, action):
        key = self.question_key(snap, action)
        if key not in self.questions:
            question, options = await self.question_data(snap, action)
            entry = dict(question=question, options=options, kind=_owner_control(action) or "fact",
                         required=bool(action.get("required")), settled=False)
            self.result.open_questions.append(entry)
            self.questions[key] = (snap, action, entry)
            # "Yes" alone would tell the owner nothing.
            _append_once(self.result.needs_you, question)
        else:
            self.questions[key][2]["required"] |= bool(action.get("required"))
        for member in snap["actions"]:
            if member.get("node") is not None and self.question_key(snap, member) == key:
                self.skipped.add(control_key(snap, member))

    async def ask_owner(self, snap, action):
        await self.leave_question(snap, action)
        self.result.steps += 1
        self.history.append(dict(kind="ask", action=f"Left for the owner: {action['label']}",
                                 skipped=True, page_changed=None))

    def answer_key(self, snap, action):
        # Several boxes of one question can all be ticked.
        return _identity(snap, action) if action.get("role") in {"checkbox", "switch"} else (
            self.question_key(snap, action)
        )

    def given(self, snap, action):
        """Whether a second click would undo this answer."""
        if action.get("role") in {"checkbox", "switch"}:
            return action.get("checked") == "true"
        index, _ = self.answers.get(self.answer_key(snap, action), (None, None))
        return action.get("role") == "button" and index is not None and (
            self.result.answers_used[index]["value"] == _option_text(action)
        )

    def fact(self, step):
        return next((f for f in self.facts if f.id == step.fact_id), None)

    async def approved(self, question, options, fact, value):
        """Whether the owner has already agreed to this answer to this very question."""
        return self.known is not None and await self.known(question, options, fact, value)

    async def unsupported(self, snap, action, fact):
        """A yes/no answer whose fact speaks of something else than the question."""
        option = _option_text(action)
        if not yes_no(option) and not (
            action.get("role") in {"checkbox", "switch"} and action.get("group_size") == 1
        ):
            return False
        question, options = await self.question_data(snap, action)
        around = action.get("full_nearby") or action.get("nearby", "")
        return not supports(f"{question} {around} {action.get('full_label', '')}", fact) and (
            not await self.approved(question, options, fact, option)
        )

    async def note_input(self, snap, action):
        """Remember the page before a value goes in; an account form is not the application."""
        frame = snap["_frame_refs"][action["frame"]]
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
        frame, state = snap["_frame_refs"][action["frame"]], snap["frames"][action["frame"]]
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
            sent = self.chain is not None and action.get("kind") == "fill"
        if not same or self.page.url != url:
            self.result.maybe_sent = True
        if not sent and frame in self.page.frames:
            check = await verification.verify_page(frame, before_url=url, before_text=text)
            sent = check.outcome == "confirmed"
        if sent:
            self.result.maybe_sent = True
        return sent

    async def stop_if_sent(self):
        if await self.sent_by_input():
            raise HarnessBlocked(_MAY_HAVE_SENT)

    async def record_answer(self, snap, action, step, value, data=None):
        key = self.answer_key(snap, action)
        question, options = data or await self.question_data(snap, action)
        fact = self.fact(step)
        entry = dict(question=question, options=options, value=value,
                     fact_id=None if step.written else step.fact_id,
                     new=fact is None or not (
                         step.operation == "TYPE_TEXT" and plain_identity(question, fact)
                         or await self.approved(question, options, fact, value)
                     ))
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

    async def selection_kept(self, snap, action):
        try:
            return await snap["_frame_refs"][action["frame"]].evaluate(
                """([node, value]) => {
                    const e=window.__jobpilotHarness?.nodes.get(node);
                    return !e?.isConnected || e.value===value;
                }""", [action["node"], action["value"]],
            )
        except PlaywrightError:
            return True  # The choice opened another page.

    async def unanswered(self, snap, action):
        frame = snap["_frame_refs"][action["frame"]]
        if frame not in self.page.frames:
            return False
        members = [a["node"] for a in snap["actions"] if a.get("node") is not None
                   and self.question_key(snap, a) == self.question_key(snap, action)]
        return await frame.evaluate(
            """({node, document, members}) => {
                const c=window.__jobpilotHarness, e=c?.nodes.get(node);
                if (performance.timeOrigin!==document || !e?.isConnected || !c.usable(e) ||
                    e.matches(':disabled') || c.closest(e,'[inert],[aria-disabled="true"]'))
                    return false;
                if (e.type==='radio' && !e.name) return !e.checked;
                if (e.type==='radio') return ![...e.getRootNode().querySelectorAll('input')]
                    .some(a=>a.type==='radio' && a.name===e.name && a.form===e.form && a.checked);
                if (e.type==='checkbox') return !e.checked;
                const group=c.closest(e,'[role="radiogroup"]');
                if (group) return !group.querySelector('[aria-checked="true"]');
                if (e.hasAttribute('aria-checked')) return e.getAttribute('aria-checked')!=='true';
                if (e.hasAttribute('aria-pressed')) return !members.some(node=>{
                    const a=c.nodes.get(node);
                    return a?.isConnected && a.getAttribute('aria-pressed')==='true';
                });
                return !(e.value || (e.isContentEditable && e.innerText));
            }""", {"node": action["node"], "document": _identity(snap, action)[1],
                   "members": members},
        )

    async def required_questions(self):
        pending = []
        for snap, action, entry in self.questions.values():
            if entry["required"] and not entry["settled"] and await self.unanswered(snap, action):
                pending.append(entry)
        return pending

    def offered(self, snap):
        return {**snap, "actions": [a for a in snap["actions"] if not (
            a["kind"] == "fill" and _identity(snap, a) in self.excluded
        ) and not (
            a["kind"] == "click" and (_identity(snap, a) in self.skipped_clicks or (
                self.chain and a["label"].startswith("Open ") and a.get("role") != "combobox"
                and _identity(snap, a) in self.excluded
            ))
        )]}

    async def picture_allowed(self, snap):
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
        fields = {(a["frame"], a["node"]) for a in snap["actions"]
                  if a["kind"] in {"fill", "select"} and a.get("box") not in snap["private_boxes"]}
        # Email-first sign-in and code pages are no account form for the automation.
        signs_in = any(
            a["kind"] == "click" and a.get("role") == "button"
            and any(words.fullmatch(label) for label in _click_labels(a)
                    for words in (SIGNIN_WORDS, SIGNUP_WORDS, VERIFY_WORDS))
            for a in snap["actions"]
        )
        return not ((snap["private_boxes"] or signs_in) and len(fields) <= 1
                    or snap["private_boxes"] and signs_in)

    def picture_key(self, snap):
        return (snap["private_boxes"], [
            (_identity(snap, a), a.get("box")) for a in snap["actions"] if "node" in a
        ], snap["fingerprint"])

    async def picture(self, snap):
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

    def sending(self, snap):
        return any(a["kind"] == "click" and a.get("submits") and _matches(a, SUBMIT_PATTERN)
                   and not _advance_only(a) for a in snap["actions"])

    async def model_decision(self, snap, offered, goal, image):
        if _MAILBOX.search(site_host(self.page.url)):
            raise HarnessBlocked("The tab shows a mailbox; its text is not sent to a model")
        final = self.account is None and (
            self.sending(snap)
            or bool(self.result.typed or self.result.uploads or self.chose_field)
            and await self.form_complete(snap)
        )
        try:
            step = await self.chain.step(offered, goal, self.facts, self.history, image,
                                         skipped=frozenset(self.skipped), final=final)
        except CallLimit as exc:
            raise HarnessStuck(str(exc)) from exc
        except FormModelError as exc:
            raise HarnessBlocked(str(exc)) from exc
        _append_once(self.models, step.model)
        self.result.model = ", ".join(self.models)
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
        return Decision(operation, action, step.page_kind, 1.0, None, 0, 1.0, 1.0,
                        step.latency_ms), step

    def handoff_key(self, snap):
        return (snap["url"], tuple(s["page_key"][0] if s else None for s in snap["frames"]),
                frozenset((a["kind"], a["label"]) for a in snap["actions"]))

    def check_limits(self):
        if self.cancel_event is not None and self.cancel_event.is_set():
            raise HarnessBlocked("Application cancelled")
        if self.result.steps >= self.max_actions:
            raise HarnessStuck("Reached the action limit")

    async def require_fresh(self, snap, action=None):
        if not await fresh(self.page, snap, action):
            raise StalePage("Page changed since the decision. Observe again.")

    def filechooser(self, chooser):
        self.choosers.append(
            asyncio.create_task(self.answer_chooser(chooser, self.chooser_document))
        )

    async def answer_chooser(self, chooser, opening_document):
        target = await chooser.element.evaluate(_UPLOAD_TARGET)
        # The opening control is a better fallback than a shared parent's text.
        kind = _document({**target, "nearby_text": ""}, self.documents, default=opening_document)
        if await self.account_flow.detect(self.page) is None:
            self.account_flow.application_started = True
        self.allow_input(await chooser.element.owner_frame())
        if target["submits"]:
            raise HarnessBlocked("Attaching a file sends this form: attach it yourself")
        await chooser.set_files(self.documents[kind] if kind else [], timeout=1000)
        if kind is None:
            raise HarnessBlocked("No document available for the file chooser")
        _append_once(self.result.uploads, kind)

    async def drain_choosers(self):
        if self.choosers:
            pending, self.choosers = self.choosers, []
            await asyncio.gather(*pending)

    async def pending_uploads(self, snap):
        pending = []
        for upload in snap["uploads"]:
            if upload["filled"] or _identity(snap, upload) in self.attached:
                continue
            frame = snap["_frame_refs"][upload["frame"]]
            # Snapshot upload labels may include a shared parent's text. Read the
            # input's own accessible name before considering any nearby fallback.
            target = await frame.evaluate(
                f"node => {{ const e = window.__jobpilotHarness?.nodes.get(node); "
                f"return e?.isConnected ? ({_UPLOAD_TARGET})(e) : null; }}",
                upload["node"],
            )
            if target is None:
                raise StalePage("Upload changed since observation")
            if target["submits"]:
                self.attached.add(_identity(snap, upload))
                _append_once(self.result.needs_you, upload["label"])
                continue
            kind = _document(target, self.documents, single_upload=len(snap["uploads"]) == 1)
            if kind:
                pending.append((upload, kind))
        return pending

    async def upload_documents(self, snap):
        changed = False
        while True:
            pending = await self.pending_uploads(snap)
            if not pending:
                return changed
            candidate, kind = pending[0]
            self.check_limits()
            if await self.account_flow.detect(self.page) is None:
                self.account_flow.application_started = True
            self.allow_input(snap["_frame_refs"][candidate["frame"]])
            await self.note_input(snap, candidate)
            await attach(self.page, snap, candidate, self.documents[kind])
            self.attached.add(_identity(snap, candidate))
            _append_once(self.result.uploads, kind)
            await self.stop_if_sent()
            self.result.steps += 1
            self.history.append(
                {"action": candidate["label"], "kind": "upload", "page_changed": True}
            )
            changed = True
            snap = await self.observation()

    @contextmanager
    def owner_time(self):
        loop = asyncio.get_running_loop()
        deadline = self.timeout.when() if self.timeout is not None else None
        remaining = deadline - loop.time() if deadline is not None else None
        if self.timeout is not None:
            self.timeout.reschedule(None)
        try:
            with owner_answers(self.page):  # dialogs such as "Send?" are the owner's
                yield
        finally:
            if self.timeout is not None:
                self.timeout.reschedule(loop.time() + remaining if remaining is not None else None)

    async def handoff(self, kind, note=""):
        self.entered = None
        baseline = self.handoff_key(await self.observation()) if self.chain else None
        host = self.account_flow.clean(site_host(self.account_flow.login_url or self.page.url))
        if kind == "login_wall":
            self.result.login_host = host
            self.result.login_note = self.account_flow.clean(note)
        try:
            with self.owner_time():
                async with asyncio.timeout(HANDOFF_TIMEOUT_S):
                    if kind == "captcha" and await check_and_handle_captcha(
                        self.page, job_id=self.job_id, cancel_event=self.cancel_event
                    ):
                        return
                    if self.notify is not None:
                        await self.notify(
                            "login" if kind == "login_wall" else "captcha",
                            f"{'Sign-in needed' if kind == 'login_wall' else 'Captcha'} on {host}"
                            + (f": {self.account_flow.clean(note)}" if note else ""),
                        )
                    while True:
                        self.check_limits()
                        await asyncio.sleep(_POLL_SECONDS)
                        if google_host(self.page.url):
                            continue
                        if (
                            kind == "login_wall"
                            and await self.account_flow.detect(self.page) is not None
                        ):
                            continue
                        snap = await self.observation()
                        if self.chain:
                            if kind == "login_wall" and snap["private_boxes"]:
                                continue
                            if await self.account_flow.detect(self.page) is not None:
                                continue
                            if self.handoff_key(snap) != baseline:
                                self.result.login_host = self.result.login_note = ""
                                return
                            continue
                        # Owner time and page-kind-only polls are outside run budgets.
                        current, p = await classify_page(
                            self.client.client, self.account_flow.clean(snap["text"])
                        )
                        if current != kind or p < 0.6:
                            self.result.login_host = self.result.login_note = ""
                            return
        except TimeoutError as exc:
            raise HarnessBlocked("Owner hand-off timed out") from exc

    async def page_baseline(self, action):
        """What the page shows before an advance click, by JobPilot or by the owner."""
        watch = await watch_step(self.page, action)
        return watch, {
            frame: (frame.url, await verification.page_text(frame)) for frame in self.page.frames
        }

    async def advanced(self, watch):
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

    async def owner_advance(self, snap, action, baseline=None):
        """Wait for the owner's press: "confirmed", "changed", or anything else at the limit.

        A press can send the application without any visible change, so the evidence stays
        set in every case: the runner must never fill the same form again.
        """
        self.result.clicked_submit = True
        self.entered = None
        identity = _identity(snap, action)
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

            try:
                async with asyncio.timeout(HANDOFF_TIMEOUT_S) as timeout:
                    watch, before = baseline or await self.page_baseline(action)
                    initialized = True
                    await self.watch_press(action)
                    if self.notify is not None:
                        label = self.account_flow.clean(action["label"])
                        host = self.account_flow.clean(site_host(self.page.url))
                        await self.notify(
                            "advance",
                            ("Answer the open questions, then press" if self.blocking else "Press")
                            + f' "{label}" on {host} in the open tab; '
                            'JobPilot continues after it',
                        )
                    while True:
                        outcome = await poll()
                        if outcome in {"confirmed", "changed"}:
                            if outcome == "changed":
                                for question in self.blocking:
                                    question["settled"] = True
                            return outcome
                        await asyncio.sleep(_POLL_SECONDS)
            except TimeoutError:
                if not timeout.expired():
                    raise
                if not initialized:
                    return "unreadable"
                try:
                    async with asyncio.timeout(_LAST_READ_S):
                        outcome = await poll()
                        if outcome == "unchanged":
                            self.result.owner_pressed = await self.was_pressed()
                            current = await self.observation()
                            self.result.submit_action = next(
                                (a for a in current["actions"] if a["kind"] == "click"
                                 and _identity(current, a) == identity), action,
                            )
                        if outcome == "changed":
                            for question in self.blocking:
                                question["settled"] = True
                        return outcome
                except TimeoutError:
                    return "unreadable"

    async def watch_press(self, action):
        """Note a press of this button (or a form sent), for a page that shows no reaction."""
        for frame in self.page.frames:
            try:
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
            except PlaywrightError:
                continue

    async def was_pressed(self):
        for frame in self.page.frames:
            try:
                if await frame.evaluate("window.__jobpilotPressed === true"):
                    return True
            except PlaywrightError:
                return True  # Unreadable: nobody can say that it was not pressed.
        return False

    async def left_page(self, snap, action):
        if self.page.url != snap["url"]:
            return True
        frame = snap["_frame_refs"][action["frame"]]
        document = snap["frames"][action["frame"]]["page_key"][0]
        try:
            return await frame.evaluate("performance.timeOrigin") != document
        except PlaywrightError:
            return True

    def form_context(self, snap, decision):
        return bool(
            (decision.page_kind == "application_form" and decision.page_kind_p >= 0.5)
            or self.result.typed
            or self.result.uploads
            or self.chose_field
            or snap["uploads"]
            or any(
                a["kind"] in {"fill", "select"}
                or (a["kind"] == "click" and a.get("role") in _CHOICE_ROLES)
                for a in snap["actions"]
            )
        )

    async def form_complete(self, snap):
        if snap.get("covered"):
            return False
        if self.chain:
            for action in snap["actions"]:
                if action.get("node") is None:
                    continue
                key = self.question_key(snap, action)
                if (control_key(snap, action) in self.skipped or key in self.questions
                    or key in self.answers):
                    continue
                if action["kind"] == "fill":
                    if _identity(snap, action) not in self.excluded and not action.get("value"):
                        return False
                elif action.get("required") and (
                    action["kind"] == "select" or action.get("role") == "radio"
                ) and not action.get("prefilled") and await self.unanswered(snap, action):
                    return False
            return not await self.pending_uploads(snap)
        return not any(
            a["kind"] == "fill" and _identity(snap, a) not in self.excluded for a in snap["actions"]
        ) and not await self.pending_uploads(snap)

    async def scroll_for_more(self, snap) -> bool:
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
        self.completion_scrolls += 1
        return True

    def advances(self, action):
        return self.account is None and (
            any(ADVANCE_PATTERN.fullmatch(label) for label in _click_labels(action))
            or action.get("role") not in _CHOICE_ROLES | {"option", "menuitemradio", "combobox"}
            and _matches(action, _ADVANCE_WORD)
        )

    def may_send_profile(self, action):
        """On a page without fields, "Apply" may open a form or send a stored profile at once.

        Only a plain link to another page is known to open something.
        """
        if self.account is not None or about_cookies(action) or self.advances(action):
            return False
        if _matches(action, SUBMIT_PATTERN) and _matches(action, _STORED_PROFILE):
            return True
        if self.chain is None:
            # The older decision path opens forms with such buttons; it ends as "needs
            # verification" when no form follows.
            return bool(action.get("submit_type"))
        if not (action.get("submits") or _matches(action, SUBMIT_PATTERN)
                or _matches(action, _INTEREST)):
            return False
        return not action.get("opens_page")

    async def click_stop(self, snap, decision):
        action = decision.action
        label = action["full_label"].strip()
        if self.account is not None:
            # Check both the accessible name and the full visible text. Labels with
            # application verbs cannot borrow an account control's allowed name.
            labels = [label for label in _click_labels(action) if label]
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
            return "submit_point"
        on_form = self.form_context(snap, decision)
        identity = _identity(snap, action)
        strict = _matches(action, _STRICT_SUBMIT)
        if on_form and not _advance_only(action):
            # Broad application verbs cannot hide behind an additional strict word
            # ("Apply and confirm"). Strict-only field names use the identity below.
            if any(
                not _STRICT_SUBMIT.fullmatch(match.group())
                for label in _click_labels(action)
                for match in SUBMIT_PATTERN.finditer(label)
            ):
                return "submit_point" if strict else "ready"
        # Open-field actions share their node with a fill action. Check these
        # before strict words: opening "Confirm email" does not submit a form.
        if any(a["kind"] == "fill" and _identity(snap, a) == identity for a in snap["actions"]):
            if self.account is None and action.get("submits"):
                return "skip"  # Leaving the field again could send the form.
            if self.chain and action.get("role") == "combobox" and not action.get("submits"):
                return None
            return "skip" if identity in self.excluded or action.get("value") else None
        if strict:
            return "submit_point"
        role = action.get("role")
        advance = any(ADVANCE_PATTERN.fullmatch(label) for label in _click_labels(action))
        if (
            # A page without a field may be the last step of a form filled earlier.
            self.account is None and (advance or not on_form and self.advances(action))
            and not another_step_follows(await step_evidence(self.page, action))
        ):
            return "submit_point"
        if self.account is None and (advance or self.advances(action)) and declares_by_pressing(
            action, snap["frames"][action["frame"]]["text"]
        ):
            return "submit_point"  # The agreement is the owner's: he presses, JobPilot goes on.
        if not on_form:
            return "submit_point" if self.may_send_profile(action) else None
        if self.chain and not action.get("submits") and not self.advances(action) and (
            "nearby" in action and "expanded" in action or _answers(action)
        ):
            return "skip" if self.given(snap, action) else None
        # A button without a type sends its form, whatever its label says. A cookie banner's
        # own form holds no fields.
        if (
            self.account is None and action.get("submits") and not self.advances(action)
            and not about_cookies(action)
        ):
            return "skip"
        if (
            self.account is None and _CONSENT.fullmatch(label) and not _CLOSE.fullmatch(label)
            and role not in _CHOICE_ROLES and not about_cookies(action)
        ):
            return "skip"
        if not label.strip() and action.get("role") == "button":
            return "skip"
        if action.get("role") in {"checkbox", "switch"} and identity in self.clicked_toggles:
            return "skip"
        if (
            _advance_only(action)
            or action.get("role") in _NON_SUBMIT_ROLES
            or _UPLOAD.search(label)
            or _CONSENT.fullmatch(label)
        ):
            # "Continue without cover letter" moves on too; an answer with such a word does not.
            if self.advances(action) and not another_step_follows(
                await step_evidence(self.page, action)
            ):
                return "submit_point"
            return None
        # Default-deny: an unknown control on a form is never clicked. While fields remain it
        # is skipped (live Greenhouse: "Enter manually" ended the run with half the form empty).
        return "skip"

    def shows_form(self, snap):
        return bool(snap["uploads"] or snap["covered"] or any(
            a["kind"] in {"fill", "select"} or a["kind"] == "click" and (
                a.get("role") in _CHOICE_ROLES or a.get("submits") or self.advances(a)
            ) for a in snap["actions"]
        ))

    def ready(self, snap, decision):
        self.result.form_gone = not self.shows_form(snap)
        self.result.stop = "ready"
        self.result.submit_action = self.submit_for_done(snap, decision)
        return self.result

    def submit_for_done(self, snap, decision):
        chosen = decision.submit_action
        # submit_target always names some click; trust it only for a submitting control.
        if (
            chosen is not None
            and decision.submit_p >= 0.3
            and (chosen.get("submits") or _matches(chosen, SUBMIT_PATTERN))
        ):
            return chosen
        candidates = [
            action
            for action in snap["actions"]
            if action["kind"] == "click"
            and action.get("submits")
            and _matches(action, SUBMIT_PATTERN)
            and not _advance_only(action)
        ]
        return candidates[0] if len(candidates) == 1 else None

    async def written_text(self, snap, action):
        if self.writer is None:
            return ""
        frame_text = self.account_flow.clean(snap["frames"][action["frame"]]["text"])
        label = self.account_flow.clean(action["label"])
        start = max(0, frame_text.find(label) - 500)
        value = await self.writer(
            {
                "label": label,
                "page_text": frame_text[start : start + 1500],
                "page_title": self.account_flow.clean(snap["title"]),
                "goal": self.goal,
                "job_id": self.job_id,
                "profile": {key: value for key, (_, value) in self.slots.items() if value},
            }
        )
        value = (value or "").strip()[:1200]
        return value

    async def fill(self, snap, action, step=None):
        executed = False
        if step is not None:
            source = "written" if step.written else step.fact_id
            value = await self.written_text(snap, action) if step.written else next(
                f.value for f in self.facts if f.id == step.fact_id
            )
        else:
            criteria = {key: description for key, (description, _) in self.slots.items()}
            slot, p = await pick_slot(self.client, action, snap["title"], criteria)
            value = self.slots.get(slot, ("", ""))[1] if p >= 0.5 else ""
            source = slot
            if slot == "needs_written_answer" and p >= 0.5 and self.writer is not None:
                value = await self.written_text(snap, action)
                source = "written"
        await self.require_fresh(snap)
        if self.account is None and action.get("submits"):
            value = ""  # Typing here sends the form.
        if not value:
            if step is not None:
                await self.leave_question(snap, action)
            else:
                _append_once(self.result.needs_you, action["label"])
        else:
            if action.get("current_value", action.get("value", "")) != value:
                if await self.account_flow.detect(self.page) is None:
                    self.account_flow.application_started = True
                self.allow_input(snap["_frame_refs"][action["frame"]])
                await self.note_input(snap, action)
                await act(self.page, snap, action, value)
                executed = True
            self.result.typed[f"{action['frame']}:{action['node']}"] = {
                "label": action["label"],
                "value": value,
                "source": source,
            }
            await self.stop_if_sent()
            if step is not None:
                frame = snap["_frame_refs"][action["frame"]]
                accepted = await frame.evaluate(
                    "node => { const e=window.__jobpilotHarness?.nodes.get(node); "
                    "return e?.value || (e?.isContentEditable && e.innerText) || ''; }",
                    action["node"],
                )
                if not _kept(value, accepted):
                    self.result.typed.pop(f"{action['frame']}:{action['node']}", None)
                    await self.leave_question(snap, action)
                    return value, False
                await self.record_answer(snap, action, step, value)
            if source == "written":
                _append_once(self.result.written, action["label"])
        self.excluded.add(_identity(snap, action))
        return value or None, executed

    async def run(self):
        stale, unchanged = 0, 0
        previous = None
        last_decision = None
        while True:
            self.check_limits()
            try:
                await self.stop_if_sent()  # Some scripts send a moment after the input.
                if self.result.uploads:
                    self.account_flow.application_started = True
                if await self.account_flow.detect(self.page) is not None:
                    for frame in await _writable_frames(self.page):
                        self.allow_input(frame)
                self.account, terms, changed = await self.account_flow.prepare(self.page)
                self.result.login_host = (
                    self.account_flow.clean(site_host(self.page.url)) if self.account else ""
                )
                if not self.account:
                    self.result.login_note = ""
                for term in terms:
                    _append_once(self.result.chosen, term)
                if changed:
                    self.result.steps += 1
                    stale, unchanged = 0, 0
                    previous = None
                    continue
                snap = await self.observation()
                if self.account is None:
                    await self.account_flow.observe_application(snap)
                # A site's job search box is never part of the application (live: FANUC's
                # "Rechercher par lieu" got the owner's city).
                self.excluded.update(
                    _identity(snap, a)
                    for a in snap["actions"]
                    if a["kind"] == "fill"
                    and (a.get("role") == "searchbox" or _SEARCH_FIELD.search(a.get("label", "")))
                )
                if previous is not None:
                    changed = snap["fingerprint"] != previous and not self.history[-1].get(
                        "ineffective", False
                    )
                    self.history[-1]["page_changed"] = changed
                    if not changed and self.history[-1].get("click_id") is not None:
                        # An "Open <field>" click that changed nothing is not offered again (live
                        # OpenJev repeated "Open City" on a combobox that opens only on typing);
                        # other no-op clicks still count toward the stuck limit.
                        self.skipped_clicks.add(self.history[-1]["click_id"])
                    unchanged = (
                        unchanged + 1
                        if not changed
                        and (self.chain or self.history[-1]["kind"] != "wait")
                        and not self.history[-1].get("skipped")
                        else 0
                    )
                    previous = None
                    no_progress = unchanged
                    if self.chain and unchanged:
                        model = self.chain.model
                        self.chain.no_effect()
                        if self.chain.model != model:
                            unchanged = 0
                    if no_progress >= (2 if self.chain else 3):
                        if (
                            not self.account
                            and self.form_context(snap, last_decision)
                            and await self.form_complete(snap)
                        ):
                            if await self.scroll_for_more(snap):
                                unchanged = 0
                                continue
                            await self.require_fresh(snap)
                            return self.ready(snap, last_decision)
                        if unchanged >= 3:
                            raise HarnessStuck("Three unchanged steps made no progress")
                if self.account_flow.google_failed:
                    for candidate in snap["actions"]:
                        if candidate["kind"] == "click" and await google_click(snap, candidate):
                            self.skipped_clicks.add(_identity(snap, candidate))
                if self.chain and self.account is None and snap["uploads"]:
                    if await self.upload_documents(snap):
                        snap = await self.observation()
                        stale = unchanged = 0
                offered, image = self.offered(snap), None
                if self.chain:
                    snap, offered, image = await self.picture(snap)
                decision_goal = self.goal
                if self.account:
                    mode = "sign in" if self.account_flow.mode == "signin" else "sign up"
                    decision_goal = (
                        f"Complete this isolated account form to {mode}. "
                        "Password and verification inputs are handled by code. Fill the other "
                        "profile fields, then click the sign-in, create-account or verify-code "
                        "control. Leave marketing, newsletter and job alert opt-ins unticked. "
                        "After leaving this account form, resume the application goal: " + self.goal
                    )
                step = None
                if self.chain:
                    decision, step = await self.model_decision(snap, offered, decision_goal, image)
                else:
                    decision = await decide(self.client, offered, decision_goal, self.history)
                action = decision.action
                await self.stop_if_sent()  # A delayed script had the time of the model's answer.
                if decision.operation == "ASK_OWNER":
                    # Only this control matters: nothing is typed.
                    await self.require_fresh(snap, {**action, "kind": "click"})
                else:
                    await self.require_fresh(snap, action)
                last_decision = decision
                # A reCAPTCHA badge on a usable form is not a blocking captcha (live Greenhouse
                # was classed "captcha" while its fields were fillable): hand off only when the
                # page offers nothing to fill or choose.
                fillable = bool(self.result.typed or self.result.uploads) or any(
                    a["kind"] in ("fill", "select") for a in offered["actions"]
                )
                login = decision.page_kind == "login_wall" and self.account is None
                received = decision.page_kind == "application_received"
                if self.chain:
                    fields = {(a["frame"], a["node"]) for a in snap["actions"]
                              if a["kind"] in {"fill", "select"}}
                    fillable = bool(fields)
                    login = login and (bool(snap["private_boxes"]) or len(fields) < 2)
                    received = received and not fields and not self.sending(snap)
                if (login or decision.page_kind == "captcha" and not fillable
                    ) and decision.page_kind_p >= 0.6:
                    await self.handoff(decision.page_kind)
                    stale, unchanged = 0, 0
                    continue
                if received and decision.page_kind_p >= 0.8:
                    self.result.stop = "already_received"
                    return self.result
                on_form = self.form_context(snap, decision)
                if not self.chain and on_form and await self.upload_documents(snap):
                    stale, unchanged = 0, 0
                    continue  # Upload events may have changed fields or navigated; decide again.
                if decision.operation == "DONE":
                    if self.account:
                        await self.handoff("login_wall", "Complete sign-in in the open tab")
                        continue
                    if not on_form:
                        raise HarnessBlocked("DONE outside an application form")
                    if await self.scroll_for_more(snap):
                        continue
                    advances = [a for a in offered["actions"]
                                if a["kind"] == "click" and _advance_only(a)]
                    if not self.chain or len(advances) != 1:
                        return self.ready(snap, decision)
                    action = advances[0]
                    decision = replace(decision, operation="CLICK", action=action)
                if (
                    not self.chain and decision.operation == "WAIT" and not self.account
                    and on_form and await self.form_complete(snap)
                ):
                    if await self.scroll_for_more(snap):
                        continue
                    await self.require_fresh(snap)
                    return self.ready(snap, decision)
                if decision.operation == "BLOCKED":
                    raise HarnessBlocked("The decision model cannot progress")
                if action is None or action not in offered["actions"]:
                    raise DecisionError("Decision has no observed target")
                if decision.operation == "ASK_OWNER":
                    await self.ask_owner(snap, action)
                    previous = None
                    continue
                text = None
                skipped = ineffective = False
                if decision.operation == "CLICK":
                    # Recheck isolation immediately before relaxing the click guard.
                    self.account = (
                        await self.account_flow.detect(self.page)
                        if self.account and account_allowed(self.page.url)
                        and not self.account_flow.application_started
                        and not self.account_flow.application_seen and not self.result.uploads
                        else None
                    )
                    if self.account and not await account_control(
                        snap, action, code_only=self.account.code_only
                    ):
                        self.account = None
                    if self.account is None and (
                        _owner_control(action) if self.chain
                        else action.get("role") in {"checkbox", "switch"} and owner_only(" ".join((
                            _question(action), action.get("full_label", ""),
                            action.get("full_nearby", ""),
                        )))
                    ):
                        await self.ask_owner(snap, action)
                        previous = None
                        continue
                    stop = (
                        "skip" if self.account and await opt_in_click(snap, action)
                        else await self.click_stop(snap, decision)
                    )
                    if self.chain and self.account is None and action.get("submits") and (
                        not self.advances(action) and _answers(action)
                    ):
                        stop = "submit_point"  # The choice itself would send the form.
                    if self.chain and _answers(action) and stop and not self.given(snap, action):
                        await self.ask_owner(snap, action)
                        previous = None
                        continue
                    self.blocking = await self.required_questions() if (
                        self.chain and self.advances(action)
                    ) else []
                    if self.blocking:
                        stop = "submit_point"
                    if stop == "skip":
                        if (
                            not self.account and await self.form_complete(snap)
                            and not await self.scroll_for_more(snap)
                        ):
                            await self.require_fresh(snap, action)
                            return self.ready(snap, decision)
                        self.skipped_clicks.add(_identity(snap, action))
                        stop, skipped = None, True
                    if stop:
                        await self.require_fresh(snap, action)
                        if stop == "ready":
                            return self.ready(snap, decision)
                        self.result.stop, self.result.submit_action = stop, action
                        # Without a submit word, the stop is an advance button without proof.
                        if stop == "submit_point" and not _matches(action, _STRICT_SUBMIT):
                            outcome = await self.owner_advance(snap, action)
                            if outcome == "changed":
                                self.result.stop, self.result.submit_action = "ready", None
                                self.history.append({
                                    "action": action["label"], "kind": "click", "text": None,
                                    "page_changed": True, "skipped": False, "click_id": None,
                                })
                                previous = None
                                stale = unchanged = 0
                                continue
                            if outcome == "confirmed":
                                self.result.stop = "already_received"
                        return self.result
                    kind = _document(action, self.documents, default=True)
                    if skipped:
                        pass
                    elif _UPLOAD.search(action["full_label"]) and kind in self.result.uploads:
                        self.skipped_clicks.add(_identity(snap, action))
                        skipped = True
                    else:
                        if self.account:
                            await self.account_flow.before_click(self.page, action, self.account)
                        if action.get("role") in _CHOICE_ROLES | {"option", "menuitemradio"} or (
                            _answers(action)
                        ):
                            self.allow_input(snap["_frame_refs"][action["frame"]])
                        # Input may succeed even when navigation/settling raises.
                        self.result.clicked += 1
                        # Preserve evidence for the runner's no-fallback-after-submit rule.
                        if action.get("submits"):
                            self.result.clicked_submit = True
                        if action.get("role") in _CHOICE_ROLES or self.chain and _answers(action):
                            self.chose_field = True
                        chosen = None
                        if action.get("role") in _CHOICE_ROLES | {"option", "menuitemradio"}:
                            if self.account is None:
                                self.account_flow.application_started = True
                            last = self.history[-1] if self.history else {}
                            # The question is the field the previous step really opened.
                            opened = (
                                last.get("action", "").startswith("Open ")
                                and last.get("page_changed")
                                and not last.get("skipped")
                            )
                            question = last["action"].removeprefix("Open ") if opened else ""
                            chosen = (
                                f"{question}: {action['label']}" if question else action["label"]
                            )
                        self.chooser_document = kind
                        advancing = self.advances(action)
                        baseline = await self.page_baseline(action) if advancing else None
                        self.entered = None
                        if chosen or _answers(action) or _UPLOAD.search(action["full_label"]):
                            await self.note_input(snap, action)
                        try:
                            await act(self.page, snap, action)
                            await self.drain_choosers()
                        except ChoiceRefused:
                            if self.chain:
                                await self.ask_owner(snap, action)
                                previous = None
                                continue
                            # Clicked: the page may still tick it, so the owner must look.
                            _append_once(self.result.needs_you, chosen or action["label"])
                            raise
                        except StalePage:
                            raise  # Nothing was clicked.
                        except Exception:
                            if self.chain and _answers(action):
                                await self.record_answer(snap, action, step, _option_text(action))
                            elif chosen:
                                self.result.chosen.append(chosen)
                            raise
                        finally:
                            self.chooser_document = "cv"
                        if self.chain and _answers(action):
                            await self.record_answer(snap, action, step, _option_text(action))
                            chosen = _option_text(action)
                        elif chosen:
                            self.result.chosen.append(chosen)
                        if chosen:
                            if await self.left_page(snap, action):
                                # A script behind the choice may have sent the form.
                                self.result.clicked_submit = True
                            await self.stop_if_sent()
                        if advancing and not await self.advanced(baseline[0]):
                            # The page may still be working on the click: never press twice.
                            self.result.steps += 1
                            self.history.append({
                                "action": action["label"], "kind": "click", "text": None,
                                "page_changed": False, "skipped": False, "click_id": None,
                            })
                            outcome = await self.owner_advance(snap, action, baseline)
                            if outcome != "changed":
                                self.result.stop = (
                                    "already_received" if outcome == "confirmed"
                                    else "submit_point"
                                )
                                self.result.submit_action = (
                                    self.result.submit_action or action
                                )
                                return self.result
                            self.result.submit_action = None
                            self.history[-1]["page_changed"] = True
                            previous = None
                            stale = unchanged = 0
                            continue
                        if action.get("role") in {"checkbox", "switch"}:
                            self.clicked_toggles.add(_identity(snap, action))
                elif decision.operation == "TYPE_TEXT":
                    text, executed = await self.fill(snap, action, step)
                    skipped = not executed
                    if self.chain and text and control_key(snap, action) in self.skipped:
                        skipped, ineffective = False, True  # The field refused its value.
                elif self.chain and decision.operation == "WAIT":
                    for _ in range(10):
                        await asyncio.sleep(0.5)
                        if not await fresh(self.page, snap):
                            break
                else:
                    if action["kind"] == "select":
                        if action.get("submits"):
                            if self.chain:
                                await self.ask_owner(snap, action)
                                previous = None
                                continue
                            return self.ready(snap, decision)
                        self.allow_input(snap["_frame_refs"][action["frame"]])
                        if await self.account_flow.detect(self.page) is None:
                            self.account_flow.application_started = True
                        self.chose_field = True
                        await self.note_input(snap, action)
                    choosing = self.chain and action["kind"] == "select"
                    # Read before the choice: it may replace the page.
                    data = await self.question_data(snap, action) if choosing else None
                    await act(self.page, snap, action)
                    if choosing and await self.selection_kept(snap, action):
                        await self.record_answer(snap, action, step, _option_text(action), data)
                    elif choosing:
                        await self.leave_question(snap, action)
                    if action["kind"] == "select":
                        await self.stop_if_sent()
                self.result.steps += 1
                self.history.append(
                    {
                        "action": action["label"],
                        "kind": action["kind"],
                        "text": text,
                        "page_changed": None,
                        "skipped": skipped,
                        "ineffective": ineffective,
                        # not sent to the model: decide.build_request whitelists history keys
                        "click_id": _identity(snap, action)
                        if action["kind"] == "click" and action["label"].startswith("Open ")
                        else None,
                    }
                )
                previous = snap["fingerprint"]
                stale = 0
            except PlaywrightError:
                await self.sent_by_input()  # The input may have replaced the page.
                raise
            except StalePage as exc:
                stale += 1
                if stale >= 3:
                    raise HarnessStuck("Three consecutive stale decisions") from exc
            except AccountError as exc:
                await self.handoff("login_wall", str(exc))
                stale, unchanged = 0, 0
                previous = None


async def run_harness(
    page,
    *,
    goal: str,
    slots: dict,
    documents: dict[str, Path],
    writer: Callable[[dict], Awaitable[str | None]] | None,
    client,
    job_id: int | None,
    cancel_event: asyncio.Event | None = None,
    max_actions: int = 60,
    notify: Callable[[str, str], Awaitable[None]] | None = None,
    wall_clock_s: float = 300,
    account_flow: AccountFlow | None = None,
    chain: ModelChain | None = None,
    facts: Sequence[Fact] = (),
    may_type: Callable[[str], bool] = lambda url: True,
    work_seconds: float | None = None,
    known: Callable[[str, list, Fact, str], Awaitable[bool]] | None = None,
) -> HarnessResult:
    """Consume and close the decision client; leave the caller's page and context open.

    ``known`` tells whether the owner approved an answer before (question, options, fact, value).
    """
    account_flow = account_flow or AccountFlow(
        password=None, email=slots.get("email", ("", ""))[1], company=""
    )
    run = _Run(
        page,
        goal,
        slots,
        documents,
        writer,
        _LimitedClient(client, account_flow.clean) if chain is None else None,
        job_id,
        cancel_event,
        max_actions,
        notify,
        account_flow,
        chain=chain,
        facts=facts,
        may_type=may_type,
        known=known,
    )
    tasks = []

    async def bounded_run():
        # Keep the timeout in the worker task so handoff can restore it during
        # cancellation before the timeout context exits.
        seconds = wall_clock_s if work_seconds is None else work_seconds
        async with asyncio.timeout(seconds) as timeout:
            run.timeout = timeout
            return await run.run()

    try:
        try:
            page.on("filechooser", run.filechooser)
            if cancel_event is None:
                return await bounded_run()
            work = asyncio.create_task(bounded_run())
            cancelled = asyncio.create_task(cancel_event.wait())
            tasks = [work, cancelled]
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            if cancelled in done:
                raise HarnessBlocked("Application cancelled")
            return work.result()
        finally:
            page.remove_listener("filechooser", run.filechooser)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await asyncio.gather(*run.choosers, return_exceptions=True)
            if client is not None:
                await client.aclose()
    except RequestTooLong as exc:
        raise HarnessBlocked(
            "Decision request is still too long after shrinking", result=run.result
        ) from exc
    except TimeoutError as exc:
        raise HarnessStuck("Harness wall-clock time limit reached", result=run.result) from exc
    except HarnessBlocked as exc:
        if account_flow.clean(str(exc)) != str(exc):
            raise HarnessBlocked(account_flow.clean(str(exc)), result=run.result) from None
        exc.result = run.result
        raise
    except asyncio.CancelledError as exc:
        exc.result = run.result
        raise
    except Exception as exc:
        safe = account_flow.clean(str(exc))
        if safe != str(exc):
            raise HarnessBlocked(safe, result=run.result) from None
        raise HarnessBlocked(safe, result=run.result) from exc
    finally:
        for item in fields(run.result):
            setattr(run.result, item.name, account_flow.clean(getattr(run.result, item.name)))
