"""Autopilot from the queue to the click: local pages, a scripted model, no network."""

import asyncio
import json
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio
from sqlalchemy import select

from backend.applier import autopilot, prepare, site_policy
from backend.applier.engine import ApplicantInfo, ApplicationEngine
from backend.applier.harness import agent, form_config, runner
from backend.applier.recorder import sweep_stale_pending
from backend.browser import chrome
from backend.config import settings
from backend.database import AsyncSessionLocal
from backend.llm.base import LLMRateLimitError
from backend.models import (
    Application,
    ApplicationEvent,
    AutopilotSetting,
    FormModelSetting,
    JobMatch,
    OpenQuestion,
    PrepareRequest,
    StoredAnswer,
    UserProfile,
)
from backend.utils.time import naive_utc_now
from tests.test_harness_facts import ScriptedModel
from tests.test_harness_runner import browser, offline, tab  # noqa: F401
from tests.test_harness_snapshot import TERMS, TERMS_WORDS, asked, linked
from tests.test_prepare import rows, seed

pytestmark = pytest.mark.asyncio(loop_scope="module")
URL = "https://jobs.example.com/apply"
NAME = '<label>First name <input name="first" required></label>'
NOTICE = '<label><input type="checkbox" id="notice" required> I accept the privacy policy</label>'
NEWS = '<label><input type="checkbox" id="news"> Send me the newsletter and job alerts</label>'
SEND = '<button id="submit">Send application</button>'
FILL = [("TYPE_TEXT", "First name", "profile_first_name")]


def form(*parts, after="Thank you for applying!", more=""):
    done = f"document.body.innerHTML='<p>{after}</p>'"
    return (f'<form onsubmit="event.preventDefault(); {done}">' + "".join(parts) + SEND
            + f"</form>{more}")


def judging(model, *concerns):
    """Let a scripted model judge its pages: one concern for each answer, the last one from then
    on. None leaves the concern out of the answer."""
    ahead, inner, model.judged = list(concerns), model.complete_json, []

    async def complete_json(*args, **kwargs):
        concern = ahead.pop(0) if len(ahead) > 1 else ahead[0]
        model.judged.append(concern)
        answer = await inner(*args, **kwargs)
        return answer if concern is None else {**answer, "concern": concern}

    model.complete_json = complete_json
    return model


@pytest_asyncio.fixture(loop_scope="module")
async def auto(tab, monkeypatch):  # noqa: F811
    """The real queue, engine, strategy and form driver on a page of the test."""
    monkeypatch.setattr(settings, "jobpilot_auto_submit_enabled", False)
    monkeypatch.setattr(chrome, "ensure_chrome_running", MagicMock())
    monkeypatch.setattr(runner, "ALONE_WAIT_S", 0.2)
    # Inspect the actual fields just before the runner closes the tab.
    close = tab.page.close

    async def inspect_then_close(*args, **kwargs):
        if not tab.page.is_closed():
            state.final = await tab.page.evaluate("""() => ({
                checks: Object.fromEntries([...document.querySelectorAll('input[type=checkbox]')]
                    .map(e => [e.id, e.checked])),
                radio: [...document.querySelectorAll('input[type=radio]')].map(e => e.checked),
                fields: Object.fromEntries([...document.querySelectorAll('input')].map(e => [e.name, e.value])),
                chosen: document.querySelector('#chosen')?.innerText, sends: window.sends || 0,
                resume: typeof window.picked === 'function' ? window.picked() : null
            })""")
        await close(*args, **kwargs)

    monkeypatch.setattr(tab.page, "close", inspect_then_close)
    monkeypatch.setattr(agent, "_POLL_SECONDS", 0.05)
    monkeypatch.setattr(autopilot, "opens_at", lambda state, now: None)
    monkeypatch.setattr(prepare, "_stopped", None)
    monkeypatch.setattr(prepare, "find_tab", AsyncMock(return_value=None))
    monkeypatch.setattr("backend.api.applications.application_inputs", AsyncMock(
        return_value=(ApplicantInfo(full_name="Ada Example", email="ada@example.com"), None, None)))
    engine = ApplicationEngine(daily_limit=10)
    app = SimpleNamespace(state=SimpleNamespace(apply_engine=engine))

    async def run(html, steps=FILL, *, facts=(), concern="none", models=(), mode="claude",
                  **options):
        """*concern*: what the model says of each page, one word or a list (see `judging`)."""
        await tab.page.context.route(URL, lambda route: route.fulfill(
            content_type="text/html; charset=utf-8", body=html))
        state.model = ScriptedModel(steps)
        state.model.generate_text = AsyncMock(return_value="I like to build things.")
        judging(state.model, *(concern if isinstance(concern, list) else [concern]))
        monkeypatch.setattr(
            form_config, "form_models", lambda config: list(models) or [state.model])
        (state.match,) = await seed(URL)
        async with AsyncSessionLocal() as db:
            db.add(UserProfile(id=1, full_name="Ada Example", email="ada@example.com"))
            db.add(FormModelSetting(
                id=1, mode=mode, confirmed_at=naive_utc_now(),
                **({} if mode == "claude" else dict(url="https://m.invalid/v1", model="local"))))
            db.add(AutopilotSetting(id=1, **({"enabled": True} | options)))
            for meaning, value in facts:
                db.add(StoredAnswer(
                    meaning=meaning, value=value, answer_class="fact", source="owner"))
            await db.commit()
            await prepare.enqueue(db, [state.match], {})
        async with asyncio.timeout(40):
            await prepare._tick(app)
        return await outcome()

    async def outcome():
        (request,) = await rows()
        assert request.application_id, (request.status, request.reason, prepare._stopped)
        (application,) = await rows(Application)
        state.clicks = len(tab.clicks)
        return application, request

    state = SimpleNamespace(run=run, outcome=outcome, tick=lambda: prepare._tick(app),
                            tab=tab, engine=engine)
    return state


async def change(**values):
    async with AsyncSessionLocal() as db:
        row = await db.get(AutopilotSetting, 1)
        for name, value in values.items():
            setattr(row, name, value)
        await db.commit()


async def events():
    return [event.event_type for event in await rows(ApplicationEvent)]


async def test_a_ready_form_is_sent_once_and_needs_the_confirmation(auto):
    application, request = await auto.run(form(NAME))
    assert (application.status, application.confirmation_source) == ("applied", "destination")
    assert application.method == "auto" and request.status == "closed" and auto.clicks == 1
    assert autopilot.PRESSED in await events()


def silent(steps=(), first=None):
    """A model that takes *steps*, then never answers; *first* happens while it is asked."""
    model = ScriptedModel([*steps, *[LLMRateLimitError("limit reached")] * 9])
    answer, left = model.complete_json, [len(steps)]

    async def complete_json(*args, **kwargs):
        left[0] -= 1
        if left[0] == -1 and first is not None:
            await first()
        return await answer(*args, **kwargs)

    model.complete_json = complete_json
    return model


RESETS = """<form onsubmit="event.preventDefault(); send(this)">""" + NAME + """
<button id=submit>Send application</button></form><script>
function send(form) { window.sends = (window.sends || 0) + 1; form.reset(); }</script>"""
BY_SCRIPT = RESETS.replace("<button id=submit>", "<button id=submit type=button onclick='send(this.form)'>")


@pytest.mark.parametrize("html", [form(NAME), RESETS, BY_SCRIPT], ids=["thanks", "resets", "script"])
@pytest.mark.parametrize("steps", [[], [("WAIT",)]], ids=["silent", "answered"])
async def test_a_form_the_owner_sent_himself_is_never_retried(auto, html, steps):
    """Sent during a silent call, or during one that is answered: the next look sees the end."""
    page, calls = auto.tab.page, []

    async def owner():
        await page.fill("[name=first]", "Ada")
        await page.click("#submit")

    model = silent(steps, first=None if steps else owner)
    if steps:
        answer = model.complete_json

        async def complete_json(*args, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                await owner()
            return await answer(*args, **kwargs)

        model.complete_json = complete_json
    _, request = await auto.run(html, models=[model])
    async with AsyncSessionLocal() as db:
        (await db.get(PrepareRequest, request.id)).finished_at -= timedelta(hours=2)
        await db.commit()
        assert request.target_id is None and await autopilot._retryable(db) == set(), request.reason


@pytest.mark.parametrize("html", [RESETS, BY_SCRIPT], ids=["resets", "script"])
async def test_a_form_the_owner_sent_himself_is_not_sent_again(auto, html):
    page, asked_before = auto.tab.page, []
    model = ScriptedModel([("WAIT",), *FILL])
    answer = model.complete_json

    async def complete_json(*args, **kwargs):
        if not asked_before:
            await page.fill("[name=first]", "Ada")
            await page.click("#submit")
        asked_before.append(1)
        return await answer(*args, **kwargs)

    model.complete_json = complete_json
    application, request = await auto.run(html, models=[model])
    assert auto.final["sends"] == 1, request.reason
    assert application.status == "needs_verification" and "may have been sent" in request.reason


async def test_a_request_closed_just_before_the_click_is_not_sent(auto, monkeypatch):
    real, closed = runner.pace.move_mouse, []

    async def move_mouse(page, x, y):
        async with AsyncSessionLocal() as db:
            row = (await db.scalars(select(PrepareRequest))).one()
            if not closed and row.status == "filling" and row.application_id:
                closed.append(1)
                await prepare.close(db, row, auto.engine)
        return await real(page, x, y)

    monkeypatch.setattr(runner.pace, "move_mouse", move_mouse)
    application, _ = await auto.run(form(NAME))
    assert closed and auto.clicks == 0 and application.status == "cancelled"


@pytest.mark.parametrize("act", ["types", "sends", "sends and closes", "closes"])
async def test_a_tab_the_owner_used_while_the_model_was_silent_is_never_retried(auto, act):
    """The last two leave no page to read: only a tab that JobPilot closed itself is safe."""
    page = auto.tab.page

    async def owner():
        if act != "closes":
            await page.fill("[name=first]", "Ada")
        if "sends" in act:
            await page.click("#submit")
        if "closes" in act:
            await page.close()

    application, request = await auto.run(form(NAME), models=[silent(first=owner)])
    assert page.is_closed() and application.status == "needs_verification"
    if act == "types":
        assert auto.final["fields"]["first"] == "Ada"
    async with AsyncSessionLocal() as db:
        for row in await db.scalars(select(PrepareRequest)):
            row.finished_at -= timedelta(hours=2)
        await db.commit()
        assert await autopilot._retryable(db) == set(), request.reason


async def test_an_empty_form_that_no_model_could_fill_is_closed_and_can_be_retried(auto):
    application, request = await auto.run(form(NAME), models=[silent()])
    assert (application.status, request.status) == ("cancelled", "failed"), request.reason
    assert prepare.NO_ANSWER in request.reason and "tab stays open" not in request.reason
    assert request.target_id is None and request.finished_at is not None and auto.clicks == 0
    assert (await events())[-1] == "attempt_failed"
    async with AsyncSessionLocal() as db:
        (await db.get(PrepareRequest, request.id)).finished_at -= timedelta(hours=2)
        await db.commit()
        assert len(await autopilot._retryable(db)) == 1


PREPARE = dict(enabled=False, stage="prepare")


@pytest.fixture
def by_itself(auto, monkeypatch):
    """The job of the form is one that JobPilot picked."""
    enqueue = prepare.enqueue
    monkeypatch.setattr(prepare, "enqueue", lambda db, ids, links: enqueue(
        db, ids, links, auto_picked=True))
    monkeypatch.setattr(autopilot, "_wanted", AsyncMock(side_effect=lambda db: {auto.match: 1}))


async def test_prepare_fills_a_picked_form_and_never_sends_it(auto, by_itself):
    everything = dict.fromkeys(autopilot.OPTIONS, True)
    application, request = await auto.run(form(NAME), **everything, **PREPARE)
    assert (application.status, request.status) == ("awaiting_submission", "ready")
    assert auto.clicks == 0 and await auto.tab.page.input_value("[name=first]") == "Ada"


async def test_prepare_closes_a_picked_form_that_no_model_could_fill(auto, by_itself):
    _, request = await auto.run(form(NAME), models=[silent()], **PREPARE)
    assert (request.status, request.target_id) == ("failed", None), request.reason


async def test_a_level_lowered_while_the_cv_is_made_opens_no_form(auto, by_itself, monkeypatch):
    from backend.applier import tailor

    real = tailor.choose_cv

    async def choose_cv(*args):
        await change(stage="off")
        return await real(*args)

    monkeypatch.setattr(tailor, "choose_cv", choose_cv)
    with pytest.raises(AssertionError):  # No application: nothing was opened.
        await auto.run(form(NAME), **PREPARE)
    (request,) = await rows()
    assert (request.status, request.application_id) == ("queued", None)


@pytest.mark.parametrize("option", [dict(enabled=False), dict(paused=True)])
async def test_off_or_paused_leaves_the_form_to_the_owner(auto, option):
    application, request = await auto.run(form(NAME), **option)
    assert application.status == "awaiting_submission" and request.status == "ready"
    assert application.method == "assisted" and auto.clicks == 0


async def test_the_run_switch_sends_like_the_stored_confirmation(auto, monkeypatch):
    monkeypatch.setattr(settings, "jobpilot_autopilot", True)
    application, _ = await auto.run(form(NAME), enabled=False)
    assert application.status == "applied" and auto.clicks == 1


async def test_no_confirmation_on_the_page_is_never_sent_again(auto):
    application, request = await auto.run(form(NAME, after="Please wait"))
    assert application.status == "needs_verification" and request.status == "failed"
    async with AsyncSessionLocal() as db:
        with pytest.raises(prepare.Refused):
            await prepare.enqueue(db, [auto.match], {})
    await auto.tick()
    assert (await auto.outcome())[0].status == "needs_verification" and auto.clicks == 1


async def test_a_form_that_is_not_ready_is_not_sent(auto):
    html = form(NAME, "<label>Shoe size <input required></label>")
    application, request = await auto.run(html, [*FILL, ("ASK_OWNER", "Shoe size", "needs_owner")])
    assert application.status == "cancelled" and request.status == "failed"
    assert auto.clicks == 0 and autopilot.PRESSED not in await events()


@pytest.mark.parametrize("pace", [0, 1])
async def test_a_field_the_page_rewrites_holds_the_form_and_the_rest_is_filled(
        auto, monkeypatch, pace):
    """With and without a person's pace: the field goes to the owner, the form is not sent."""
    monkeypatch.setattr(settings, "INPUT_PACE", pace)
    last = ('<label>Last name <input name="last" '
            'oninput="this.value=this.value.replace(/x/g,\'\')"></label>')
    application, request = await auto.run(
        form(last, NAME), [("TYPE_TEXT", "Last name", "profile_last_name"), *FILL])
    assert application.status == "cancelled" and request.status == "failed"
    assert auto.clicks == 0 and autopilot.PRESSED not in await events()
    assert 'the field "Last name"' in request.reason and "check this field" not in request.reason
    assert auto.final["fields"]["first"] == "Ada"
    assert auto.final["fields"]["last"] == ("E" if pace else "Eample")


async def test_an_answer_the_owner_did_not_word_so_is_not_sent(auto):
    html = form(NAME, "<label>Salary per day <input required></label>")
    monkey = [("TYPE_TEXT", "Salary per day", "answer_1")]
    application, request = await auto.run(html, [*FILL, *monkey], facts=[("Salary", "40000")])
    assert auto.clicks == 0 and application.status == "cancelled"
    assert "no stored answer proves the answer to: Salary per day" in request.reason


async def test_a_text_by_the_model_needs_its_own_permission(auto):
    html = form(NAME, "<label>Why do you want this job? <textarea required></textarea></label>")
    steps = [*FILL, ("TYPE_TEXT", "Why do you want this job?", "written_answer")]
    application, request = await auto.run(html, steps)
    assert auto.clicks == 0 and "JobPilot may not send texts that it wrote" in request.reason


async def test_a_permitted_text_is_sent_and_stays_readable(auto):
    html = form(NAME, "<label>Why do you want this job? <textarea required></textarea></label>")
    steps = [*FILL, ("TYPE_TEXT", "Why do you want this job?", "written_answer")]
    application, request = await auto.run(html, steps, send_written=True)
    assert auto.clicks == 1 and application.status == "applied"
    assert "I like to build things." in request.reason


# ── Notices and offers ────────────────────────────────────────────────────────


async def test_a_required_notice_is_ticked_with_permission_and_recorded(auto):
    page, boxes = auto.tab.page, []
    await page.expose_function("recordBoxes", lambda values: boxes.append(values))
    await page.add_init_script(
        "window.addEventListener('submit', () => window.recordBoxes("
        "['notice', 'news'].map(id => document.getElementById(id).checked)), true)")
    application, _ = await auto.run(form(NAME, NOTICE, NEWS), accept_terms=True)
    assert application.status == "applied" and auto.clicks == 1
    assert application.accepted_terms == ["I accept the privacy policy"]
    assert boxes == [[True, False]]


FOLLOW = ('<label><input type="checkbox" id="follow" checked> '
          "Follow Invented Robotics to stay up to date with their page</label>")


async def test_an_offer_that_came_ticked_is_unticked_and_the_form_is_sent(auto):
    """Seen live 2026-12-29: a form that was complete waited for the owner over this box."""
    page, boxes = auto.tab.page, []
    await page.expose_function("recordFollow", lambda value: boxes.append(value))
    await page.add_init_script(
        "window.addEventListener('submit', () => window.recordFollow("
        "document.getElementById('follow')?.checked), true)")
    application, request = await auto.run(form(NAME, FOLLOW))
    assert application.status == "applied" and auto.clicks == 1
    assert boxes == [False]
    assert "Left unticked: Follow Invented Robotics to stay up to date with their page" in (
        request.reason)


async def sent_with(auto, box):
    """Record what the box holds when the form is sent; [] while the form waits."""
    boxes = []
    await auto.tab.page.expose_function("recordBox", lambda value: boxes.append(value))
    await auto.tab.page.add_init_script(
        "window.addEventListener('submit', () => window.recordBox("
        f"document.getElementById('{box}')?.checked), true)")
    return boxes


CITY = ('<form onsubmit="event.preventDefault()"><label>E-mail <input name="email" required>'
        "</label></form>")


def confirmed(onopen="", inside=CITY):
    """A form on the page whose "Next" opens a modal dialog, and the dialog's button sends it."""
    return (
        '<form id="page" onsubmit="event.preventDefault(); '
        "document.body.innerHTML='<p>Thank you for applying!</p>'\">"
        f'<p id="bar">Step 1 of 3</p>{NAME}{FOLLOW}<button type="button" id="go">Next</button>'
        f'</form><dialog id="d"><h2>Ready?</h2><p>Step 3 of 3</p>{inside}'
        '<button type="button" id="submit" onclick="'
        "document.getElementById('page').requestSubmit()\">Submit application</button></dialog>"
        "<script>document.getElementById('go').onclick = () => { "
        "document.getElementById('bar').remove(); "
        f"document.getElementById('d').showModal(); {onopen} }}</script>")


NEXT = [*FILL, ("CLICK", "Next", "none"), ("TYPE_TEXT", "E-mail", "profile_email")]
# The page replaces its form by a copy: the fields that JobPilot filled are gone.
AGAIN = "const p = document.getElementById('page'); p.replaceWith(p.cloneNode(true)); "
LINKED = ('<label><input type="checkbox" id="follow" checked> Subscribe to our '
          '<a href="#n">newsletter</a>.</label>')


@pytest.fixture
def by_dialog(monkeypatch):
    """The pages of this test stand for a job site whose form is read by its dialog."""
    monkeypatch.setattr(site_policy, "dialog_form", lambda url: True)


async def test_a_form_whose_last_step_is_a_modal_dialog_is_sent(auto, by_dialog):
    boxes = await sent_with(auto, "follow")
    application, request = await auto.run(confirmed(), NEXT)
    assert application.status == "applied" and boxes == [False], request.reason


@pytest.mark.parametrize("onopen", ["", "document.getElementById('page').insertAdjacentHTML("
                                        "'beforeend', '<div role=radiogroup aria-label=Visa><div "
                                        "role=radio tabindex=0 aria-checked=true>No</div></div>')"])
async def test_on_a_site_that_was_not_read_live_a_modal_dialog_changes_nothing(auto, onopen):
    """Proven by a sixth review: there the page reader hid what stood behind the dialog, and
    an answer that the site gave there went out. Now every page of such a site is read and
    listed as before: the fields under the dialog are covered, and the form waits."""
    boxes = await sent_with(auto, "follow")
    application, request = await auto.run(confirmed(onopen), NEXT)
    assert boxes == [] and auto.clicks == 0 and application.status != "applied"
    assert "covered" in request.reason


@pytest.mark.parametrize("onopen, reason", [
    # Proven by a review: all of these were sent, the box ticked and reported as left unticked.
    ("document.getElementById('follow').checked = true", "Follow Invented Robotics"),
    ("setTimeout(() => { document.getElementById('follow').checked = true }, 500)",
     "Follow Invented Robotics"),
    ("document.getElementById('page').insertAdjacentHTML('beforeend', "
     "'<input type=hidden name=marketing_consent value=yes>')", "marketing_consent"),
    ("document.getElementById('page').insertAdjacentHTML('beforeend', "
     "'<p>Your CV will be shared with our partner companies.</p>')", "partner companies"),
    ("document.getElementById('page').insertAdjacentHTML('beforeend', '<label><input "
     "type=checkbox checked> Share my CV with partner companies</label>')", "partner companies"),
    ("document.getElementById('page').insertAdjacentHTML('beforeend', "
     "'<p>Resume: old_cv_2019.pdf</p>')", "old_cv_2019.pdf"),
    # Proven by a fourth review: the page draws its form again when the dialog opens.
    (AGAIN + "document.getElementById('page').insertAdjacentHTML('beforeend', "
     "'<input type=hidden name=marketing_consent value=yes>')", "marketing_consent"),
    (AGAIN + "document.getElementById('page').insertAdjacentHTML('beforeend', "
     "'<p>You join our talent pool and receive marketing messages.</p>')", "talent pool"),
    # The step with the fields is gone: a summary stands behind the dialog, with another name.
    ("document.querySelector('#page input[type=text], #page input:not([type])').closest('label')"
     ".outerHTML = '<p>First name: Robert</p>'", "the page shows another answer"),
])
@pytest.mark.serial  # the page ticks a box a moment after another event
async def test_the_form_behind_its_confirming_dialog_is_read_like_any_form(
    auto, by_dialog, onopen, reason
):
    boxes = await sent_with(auto, "follow")
    application, request = await auto.run(confirmed(onopen), NEXT)
    assert boxes == [] and auto.clicks == 0 and application.status != "applied"
    # A box that is ticked after the check is held by the last look; the report is of before.
    late = any(f"The page changed after {when}" in request.reason
               for when in ("the last check", "your review"))
    assert reason in request.reason or late and "setTimeout" in onopen
    assert late or "Left unticked: Follow Invented Robotics" not in request.reason or (
        "Follow" not in reason)


# Named by its `aria-label` for the page reader, and by its label in the page.
NAMED = ('<input type="checkbox" id="follow" checked aria-label="Subscribe to our newsletter">'
         '<label for="follow">E-mail</label>')


@pytest.mark.parametrize("box", [LINKED, NAMED])
@pytest.mark.serial  # the page ticks a box a moment after another event
async def test_a_box_with_a_link_that_a_page_drawn_again_ticks_again_is_not_sent(
    auto, by_dialog, box
):
    """Proven by a fourth and a fifth review: sent ticked, and reported as left unticked."""
    boxes = await sent_with(auto, "follow")
    html = confirmed(AGAIN + "document.getElementById('follow').checked = true")
    assert FOLLOW in html
    application, request = await auto.run(html.replace(FOLLOW, box), NEXT)
    assert boxes == [] and auto.clicks == 0 and application.status != "applied"
    assert "Left unticked" not in request.reason


@pytest.mark.parametrize("label", [
    "Send me news about this job", "Receive offers from this employer by email",
    "Recevoir votre offre d'emploi par e-mail",
    "Receive job alerts weekly instead of daily", "Newsletter seltener erhalten",
    "Follow the company page anonymously", "Receive the offer letter by e-mail",
    "Receive alerts when the employer replies", "Send me news about this position",
    "Follow the instructions on this page",
])
async def test_a_ticked_box_with_a_word_the_rule_does_not_know_stays_ticked(auto, label):
    """Proven by a review: each of these was unticked, and the form sent without it."""
    boxes = await sent_with(auto, "follow")
    box = f'<label><input type="checkbox" id="follow" checked> {label}</label>'
    application, request = await auto.run(form(NAME, box))
    assert boxes in ([], [True]), request.reason
    assert "Left unticked" not in request.reason


@pytest.mark.parametrize("delay", [0, 400, 1500])
@pytest.mark.serial  # the page ticks a box a moment after another event
async def test_an_offer_that_the_page_ticks_again_is_never_sent_ticked(auto, delay):
    """It goes to the owner, and it is not reported as left unticked."""
    boxes = await sent_with(auto, "follow")
    again = ("<script>document.getElementById('follow').addEventListener('change', e => "
             f"setTimeout(() => {{ e.target.checked = true; }}, {delay}), {{once: true}})</script>")
    application, request = await auto.run(form(NAME, FOLLOW, more=again))
    assert boxes in ([], [False])
    if not boxes:
        assert auto.clicks == 0 and application.status != "applied"
        assert "Follow Invented Robotics" in request.reason
        assert "Left unticked: Follow Invented Robotics" not in request.reason
    assert delay == 1500 or not boxes  # only a tick after the send is too late to be seen
    if delay == 0:  # seen by the form driver at its next look
        assert "no answer for: Follow Invented Robotics" in request.reason


@pytest.mark.serial  # the page ticks a box a moment after another event
async def test_an_offer_ticked_again_while_the_form_is_filled_is_handed_over_by_the_driver(auto):
    again = ("<script>document.getElementById('follow').addEventListener('change', e => "
             "setTimeout(() => { e.target.checked = true; }, 150), {once: true})</script>")
    _, request = await auto.run(form(NAME, FOLLOW, more=again))
    newest = max((Path(settings.jobpilot_data_dir) / "attempts").glob("*/steps.jsonl"),
                 key=lambda path: path.stat().st_mtime)
    steps = [json.loads(line) for line in newest.read_text().splitlines()]
    assert [step["result"] for step in steps if step["kind"] == "leave"] == [
        "unticked: it came ticked", "the page ticked it again: left to the owner"]
    assert "Left unticked" not in request.reason


@pytest.mark.parametrize("spacer", ["", "<div style='height:3000px'></div>"])
async def test_an_offer_ticked_again_after_the_last_look_is_read_back_before_the_send(
    auto, monkeypatch, spacer
):
    """Between the driver's last look and the send check nobody else reads the box. It is
    read in the page: with the button on screen the box may stand far above it."""
    boxes, real = await sent_with(auto, "follow"), runner.read_page

    async def ticked_before_the_check(page, facts=()):
        await page.evaluate("document.getElementById('follow').checked = true")
        return await real(page, facts)

    monkeypatch.setattr(runner, "read_page", ticked_before_the_check)
    application, request = await auto.run(form(NAME, FOLLOW, spacer))
    assert boxes == [] and auto.clicks == 0 and application.status != "applied"
    assert "the page ticked this again: Follow Invented Robotics" in request.reason
    assert "Left unticked: Follow Invented Robotics" not in request.reason


@pytest.mark.parametrize("words", [
    "Opt me out of marketing emails", "Turn off job alerts",
    "Follow the status of my application by e-mail",
    "Receive fewer marketing emails", "Follow our code of conduct",
])
async def test_a_ticked_box_that_takes_nothing_on_stays_ticked(auto, words):
    """Unticking it would enrol the owner, or take the news of the application away."""
    boxes = await sent_with(auto, "follow")
    kept = f'<label><input type="checkbox" id="follow" checked> {words}</label>'
    _, request = await auto.run(form(NAME, kept))
    assert boxes == [True] or auto.final["checks"]["follow"]
    assert "unticked" not in (request.reason or "").lower()


async def test_a_press_of_the_model_on_an_offer_is_not_carried_out(auto):
    """So no box that the model ticked can be among those that JobPilot unticks."""
    boxes = await sent_with(auto, "news")
    steps = [*FILL, ("CLICK", "Send me the newsletter and job alerts", "none")]
    application, _ = await auto.run(form(NAME, NEWS), steps)
    assert application.status == "applied" and boxes == [False]


async def test_a_ticked_box_that_is_no_offer_stays_as_the_site_set_it(auto):
    kept = '<label><input type="checkbox" id="follow" checked> Keep my CV for two years</label>'
    await auto.run(form(NAME, kept))
    assert auto.final["checks"]["follow"]


async def test_without_permission_the_notice_is_the_owners(auto):
    application, _ = await auto.run(form(NAME, NOTICE))
    assert auto.clicks == 0 and application.accepted_terms is None
    assert not auto.final["checks"]["notice"]


@pytest.mark.parametrize("box", [
    '<label><input type="checkbox" id="x" required> I agree to receive marketing e-mails</label>',
    '<label><input type="checkbox" id="x" required> I certify that my answers are true</label>',
    '<label><input type="checkbox" id="x" required> I have a disability</label>',
    '<label><input type="checkbox" id="x"> I accept the privacy policy</label>',
])
async def test_other_boxes_are_never_ticked(auto, box):
    application, _ = await auto.run(form(NAME, box), accept_terms=True)
    assert auto.clicks == 0 and application.status == "cancelled"
    assert not auto.final["checks"]["x"]


async def test_a_notice_in_a_shadow_root_is_read_too(auto):
    text = ("<div id=host></div><script>host.attachShadow({mode: 'open'}).innerHTML = "
            "'<p>By sending this form you agree to receive job offers.</p>'</script>")
    _, request = await auto.run(form(NAME, more=text), accept_terms=True)
    assert auto.clicks == 0 and "the page says" in request.reason


@pytest.mark.parametrize("allowed", [False, True])
async def test_a_notice_accepted_by_sending_needs_the_permission(auto, allowed):
    text = "<p>By sending this application you agree to our privacy policy.</p>"
    application, request = await auto.run(form(NAME, text), accept_terms=allowed)
    assert auto.clicks == int(allowed), request.reason
    if allowed:
        assert "privacy policy" in application.accepted_terms[0]
    else:
        assert "the page says" in request.reason
        assert application.accepted_terms is None


# ── A required question whose one answer is "yes" ─────────────────────────────

FR_TERMS = "https://example.com/fr/terms"
FR_PRIVACY = "https://example.com/fr/privacy-policy"


@pytest.mark.parametrize("wait, status", [(5.0, "applied"), (0.2, "needs_verification")])
@pytest.mark.serial  # races against a limit or a delay of under two seconds
async def test_a_confirmation_that_comes_a_moment_after_the_send_is_waited_for(
    auto, monkeypatch, wait, status
):
    """Seen live 2026-12-29: the form sent in the background and showed "success" later.
    The application was sent and was recorded as one to check."""
    late = ("<form onsubmit=\"event.preventDefault(); setTimeout(() => { "
            "document.body.innerHTML = '<p>Merci, votre candidature a bien été prise en "
            "compte</p>' }, 1200)\">" + NAME + SEND + "</form>")
    monkeypatch.setattr(runner, "CONFIRMATION_WAIT_S", wait)
    application, request = await auto.run(late)
    assert application.status == status and auto.clicks == 1, request.reason


async def test_a_job_that_the_employer_closed_leaves_the_lists(auto):
    """Seen live 2026-12-29: the employer's page said that the job was gone. The request
    asked the owner to try again, and the job stayed in "Apply first"."""
    gone = "<h1>Emplois</h1><p>Nous n'avons pas réussi à trouver cette offre</p>"
    application, request = await auto.run(gone, [("WAIT", "error")])
    assert request.status == "failed" and "no longer open" in request.reason, request.reason
    assert "Nothing was sent" in request.reason and "trouver cette offre" in request.reason
    (match,) = await rows(JobMatch)
    assert match.triage == "closed" and auto.clicks == 0
    assert application.status == "cancelled"


def accepted_in_trace():
    """What the trace of the newest attempt says was accepted in the owner's name."""
    newest = max((Path(settings.jobpilot_data_dir) / "attempts").glob("*/steps.jsonl"),
                 key=lambda path: path.stat().st_mtime)
    steps = [json.loads(line) for line in newest.read_text().splitlines()]
    return [(step["target"], step["result"]) for step in steps if step["kind"] == "accept"]


async def test_the_one_yes_to_the_terms_of_who_runs_the_form_is_given_and_recorded(auto):
    page, answers = auto.tab.page, []
    await page.expose_function("recordAnswers", lambda values: answers.append(values))
    await page.add_init_script(
        "window.addEventListener('submit', () => window.recordAnswers("
        "[...document.querySelectorAll('input[type=radio]')].map(e => e.checked)), true)")
    html = form(NAME, asked(TERMS, "Oui"), asked("Travail de nuit ?", "Oui", "Non", name="n",
                                                 mark=""))
    application, request = await auto.run(html, accept_terms=True)
    assert application.status == "applied" and auto.clicks == 1, request.reason
    # The words as the page shows them, the answer, and where the links lead.
    assert application.accepted_terms == [
        f"{TERMS_WORDS} Oui (CGU: {FR_TERMS}, Politique de confidentialité: {FR_PRIVACY})"]
    assert answers == [[True, False, False]]
    # What was accepted in the owner's name has a line of its own in the trace.
    assert accepted_in_trace() == [
        (TERMS_WORDS.replace("EXAMPLE", "[value]"), "accepted for the owner")]


@pytest.mark.parametrize("snippet, reason", [
    # A count of alerts or messages: only the counter of the job site that was read live is
    # nobody's, and there only where no line above gives it to the applicant.
    ("<h3>Included in your application</h3><p>10 alerts</p>", "10 alerts"),
    ("<p>10 alerts</p><p>Every week, by e-mail</p>", "10 alerts"),
    ("<h3>Applicant package</h3><ul><li>20 messages</li><li>10 alerts</li></ul>", "10 alerts"),
    ("<h3>Your application package</h3><p>3 new messages</p><p>1 alert</p>", "1 alert"),
    # A range of amounts with the period after each of them reads as pay on that site only.
    ("<h3>Candidate service</h3><p>1,000 EUR/yr - 2,000 EUR/yr</p>", "1,000"),
    ("<p>With this application you choose</p><p>$1,000/mo - $1,500/mo</p>", "1,000"),
])
async def test_on_another_site_a_count_and_a_range_of_amounts_hold_the_form_as_before(
    auto, snippet, reason
):
    """Proven by a seventh review: each of these was sent, and the code before held it."""
    application, request = await auto.run(form(NAME, snippet))
    assert auto.clicks == 0 and application.status != "applied", request.reason
    assert reason in request.reason


#: What a page made of components does after a choice: the question is drawn again, the
#: answer kept. The control that was pressed is no longer in the page.
DRAWN_AGAIN = """<script>document.addEventListener('change', event => {
  const old = event.target.closest('fieldset'); if (!old) return;
  setTimeout(() => { const twin = old.cloneNode(true);
    old.querySelectorAll('input').forEach((e, at) => {
      twin.querySelectorAll('input')[at].checked = e.checked; });
    old.replaceWith(twin); }, 400);
}, true)</script>"""


@pytest.mark.serial  # races against a limit or a delay of under two seconds
async def test_a_question_drawn_again_after_the_yes_is_not_asked_a_second_time(auto):
    """Seen live 2026-12-29: the accepted question came back as open and as filled by the site."""
    html = form(NAME, asked(TERMS, "Oui")) + DRAWN_AGAIN
    application, request = await auto.run(html, accept_terms=True)
    # The page draws the question again by a timer. Where that falls between the check and
    # the click, the last look holds the form: nothing is sent, and nothing is asked again.
    late = "changed after the last check" in (request.reason or "")
    assert late and auto.clicks == 0 or (
        application.status == "applied" and auto.clicks == 1), request.reason
    assert late or application.accepted_terms == [
        f"{TERMS_WORDS} Oui (CGU: {FR_TERMS}, Politique de confidentialité: {FR_PRIVACY})"]
    assert await rows(OpenQuestion) == []


async def test_a_question_drawn_again_without_its_answer_is_the_owners(auto):
    html = form(NAME, asked(TERMS, "Oui")) + DRAWN_AGAIN.replace("= e.checked", "= false")
    application, request = await auto.run(html, accept_terms=True)
    assert application.status != "applied" and auto.clicks == 0, request.reason
    # Pressed once: a box that the page unticks again is not pressed a second time.
    assert len(accepted_in_trace()) == 1
    await asyncio.sleep(0.6)
    assert auto.final["radio"] == [False]


async def test_a_question_drawn_again_with_another_link_is_the_owners(auto):
    swapped = DRAWN_AGAIN.replace(
        "old.replaceWith(twin);",
        "twin.querySelectorAll('a')[0].href = 'https://example.com/fr/other'; "
        "old.replaceWith(twin);")
    application, request = await auto.run(form(NAME, asked(TERMS, "Oui")) + swapped,
                                          accept_terms=True)
    assert application.status != "applied" and auto.clicks == 0, request.reason


@pytest.mark.parametrize("question, answer, kept", [
    ("Do you agree to the " + linked("Terms", "https://example.com/terms") + " and the "
     + linked("Privacy Policy", "https://example.com/privacy") + " of EXAMPLE?", "Yes",
     "Do you agree to the Terms and the Privacy Policy of EXAMPLE? Yes "
     "(Terms: https://example.com/terms, Privacy Policy: https://example.com/privacy)"),
    ("Sind Sie mit den " + linked("AGB", "https://example.com/de/agb") + " und der "
     + linked("Datenschutzerklärung", "https://example.com/de/datenschutz")
     + " von EXAMPLE einverstanden?", "Ja",
     "Sind Sie mit den AGB und der Datenschutzerklärung von EXAMPLE einverstanden? Ja "
     "(AGB: https://example.com/de/agb, Datenschutzerklärung: https://example.com/de/datenschutz)"),
])
async def test_the_same_question_in_english_and_german(auto, question, answer, kept):
    application, request = await auto.run(form(NAME, asked(question, answer)), accept_terms=True)
    assert application.status == "applied" and auto.clicks == 1, request.reason
    assert application.accepted_terms == [kept]


@pytest.mark.parametrize("markup", [
    # Alone in its step, under the heading of the step.
    "<h3>Questions supplémentaires</h3>" + asked(TERMS, "Oui"),
    # The name of the party in a tag of its own: the reader puts a space before the "?".
    asked(TERMS.replace("de EXAMPLE?", "de <b>EXAMPLE</b>?"), "Oui"),
    # A link that says how it opens, in the language of the site.
    asked(TERMS.replace('aria-label="Open ', 'aria-label="Ouvrir '), "Oui"),
    asked(TERMS.replace(' target="_blank"', ' title="Opens in a new window"'), "Oui"),
    # A title that names the notice, and the acceptance as the one answer.
    asked(linked("Terms", "https://example.com/terms") + " and "
          + linked("Privacy Policy", "https://example.com/privacy") + " of EXAMPLE", "I agree"),
    # What stands after the question asks nothing.
    asked(TERMS, "Oui") + "<p>* Champ obligatoire</p>",
    asked(TERMS, "Oui").replace("</fieldset>", '<div id="error-q"></div></fieldset>'),
    # The next field has a question of its own.
    asked(TERMS, "Oui") + asked("Travail de nuit ?", "Non merci", "Oui", name="n", mark=""),
])
async def test_the_one_yes_is_given_where_the_page_says_no_more(auto, markup):
    application, request = await auto.run(form(markup), [], accept_terms=True)
    assert application.status == "applied" and auto.clicks == 1, request.reason
    assert len(application.accepted_terms) == 1


async def test_without_permission_the_question_is_the_owners_and_reads_like_the_page(auto):
    application, _ = await auto.run(form(NAME, asked(TERMS, "Oui")))
    assert auto.clicks == 0 and application.accepted_terms is None
    assert auto.final["radio"] == [False]
    assert await rows(OpenQuestion) == []
    assert TERMS_WORDS in application.notes


PARTNERS = ("Êtes-vous d'accord avec les " + linked("CGU", FR_TERMS)
            + " de EXAMPLE et le partage de vos données avec nos partenaires ?")


def renamed(markup):
    """The same question, whose second answer belongs to another set of radio buttons."""
    head, _, tail = markup.rpartition('name="radio-q"')
    return head + 'name="radio-other"' + tail


@pytest.mark.parametrize("markup", [
    # Two answers, or another one than a plain yes: a question.
    asked(TERMS, "Oui", "Non"),
    renamed(asked(TERMS, "Oui", "Non")),
    asked(TERMS, "Non"),
    asked(TERMS, "OK"),
    # Not required.
    asked(TERMS, "Oui", mark=""),
    # One "yes" that also shares data, orders news, joins a talent pool, or declares.
    asked(PARTNERS, "Oui"),
    asked("Êtes-vous d'accord avec les " + linked("CGU", FR_TERMS)
          + " de EXAMPLE et pour recevoir notre newsletter ?", "Oui"),
    asked("Êtes-vous d'accord avec les " + linked("CGU", FR_TERMS)
          + " de EXAMPLE et pour rejoindre notre vivier de talents ?", "Oui"),
    asked("Je certifie l'exactitude de mes réponses et j'accepte les "
          + linked("CGU", FR_TERMS) + " de EXAMPLE", "Oui"),
    # The words of the question form about something else.
    asked("Do you agree to relocate?", "Yes"),
    asked("Êtes-vous d'accord pour que vos données soient transmises à nos partenaires ?", "Oui"),
    # A name that no link leads to: not in the address, in its path, or without any link.
    asked(TERMS.replace("EXAMPLE", "TALENTIA"), "Oui"),
    asked("Êtes-vous d'accord avec les " + linked("CGU", "https://example.com/talentia/terms")
          + " de TALENTIA ?", "Oui"),
    asked("Êtes-vous d'accord avec les CGU et la Politique de confidentialité de EXAMPLE ?",
          "Oui"),
    # What the page shows beside the question, and a title that says more than the name.
    asked(TERMS, "Oui") + "<p>Vous recevrez aussi notre newsletter.</p>",
    asked(TERMS, "Oui").replace(" *</p>", " et le partage de vos données ? *</p>", 1),
    asked(TERMS, "Oui").replace("<p>Oui</p>", "<p>Oui</p><p>y compris nos partenaires</p>"),
    # A link that tells a reader more than it shows.
    asked(TERMS.replace("Open " + FR_TERMS, "CGU et offres de nos partenaires"), "Oui"),
    # Another answer that is no radio button: in the group, right after it, or the next field.
    asked(TERMS, "Oui").replace("</fieldset>", '<button type="button">Non</button></fieldset>'),
    asked(TERMS, "Oui") + '<span onclick="1">Non</span>',
    asked(TERMS, "Oui") + '<div role="button" tabindex="0">Non</div>',
    asked(TERMS, "Oui") + "<select><option>Oui<option>Non</select>",
    asked(TERMS, "Oui") + '<div><input type="radio" name="other" id="o"><label for="o">Non'
                          "</label></div>",
    # Words that only the page shows: a tooltip, a style sheet, a description, a sentence.
    asked(TERMS, "Oui").replace('<div id="q">', '<div id="q" title="et la revente de votre CV">'),
    "<style>#q::after{content:' et la revente de votre CV'}</style>" + asked(TERMS, "Oui"),
    asked(TERMS, "Oui").replace('aria-labelledby="q"', 'aria-labelledby="q" aria-describedby="d"')
    + '<p id="d" hidden>et la revente de votre CV</p>',
    asked(TERMS, "Oui") + "<p>Votre réponse vaut engagement de mobilité géographique.</p>",
    asked(TERMS, "Oui").replace("<div><p>", '<div><p title="et la revente de votre CV">', 1),
    # The same, said with the words of a notice alone, and a declaration among them.
    asked(TERMS, "Oui") + "<p>et l'utilisation de vos données personnelles pour les finalités "
                          "de nos services</p>",
    asked(TERMS, "Oui").replace(
        "<p>Oui</p>", "<p>Oui</p><p>Je confirme les données personnelles de cette candidature</p>"),
    # Another answer in other words than "Non", with nothing between.
    asked(TERMS, "Oui") + '<div><input type="radio" name="other" id="o"><label for="o">'
                          "Je refuse</label></div>",
    asked(TERMS, "Oui") + '<button type="button">Non merci</button>',
    asked(TERMS, "Oui") + '<button type="button" aria-label="Decline"><i></i></button>',
    # The same inside a shadow root.
    "<div id=host></div><script>document.getElementById('host').attachShadow({mode:'open'})"
    ".innerHTML=" + json.dumps(
        asked(TERMS, "Oui") + '<div><div><input id="o" type="radio" name="other">'
        '<label for="o"></label></div><div><p>Non</p></div></div>') + "</script>",
    # The title that the owner sees leads elsewhere than the name that a reader hears.
    asked(TERMS, "Oui").replace(
        "<p>" + TERMS, "<p>" + TERMS.replace(linked("CGU", FR_TERMS),
                                             linked("CGU", "https://talentia.com/terms")), 1),
    # A name that only the address makes one, where it is what is asked.
    asked("Do you agree to the " + linked("Terms", "https://sale.com/terms")
          + " and the Sale of your personal data?", "Yes"),
    asked("Do you consent to the use of your personal data by EXAMPLE under the "
          + linked("privacy policy", "https://example.com/privacy") + "?", "Yes"),
])
async def test_any_other_question_with_a_yes_stays_the_owners(auto, markup):
    application, request = await auto.run(form(NAME, markup), accept_terms=True)
    assert auto.clicks == 0 and application.status == "cancelled", request.reason
    assert application.accepted_terms is None
    assert not any(auto.final["radio"])


async def test_a_box_names_who_runs_its_linked_pages_and_keeps_where_they_lead(auto):
    box = ('<label><input type="checkbox" id="notice" required> I accept the '
           '<a href="https://example.com/terms">Terms of Use</a> and the '
           '<a href="https://example.com/privacy">Privacy Policy</a> of EXAMPLE</label>')
    application, request = await auto.run(form(NAME, box), accept_terms=True)
    assert application.status == "applied" and auto.clicks == 1, request.reason
    assert application.accepted_terms == [
        "I accept the Terms of Use and the Privacy Policy of EXAMPLE "
        "(Terms of Use: https://example.com/terms, Privacy Policy: https://example.com/privacy)"]


# ── The notice of a small form: the data of this application, used for it ─────

USED = "J'accepte que mes données soient utilisées par l'entreprise pour traiter ma candidature"


def required_box(words):
    return f'<label><input type="checkbox" id="x" required> {words}</label>'


@pytest.mark.parametrize("words", [
    USED + ".",
    "I agree that my data is used by the company to process my application",
    "Ich bin damit einverstanden, dass meine Daten zur Bearbeitung meiner Bewerbung verwendet "
    "werden",
])
async def test_a_box_for_the_data_of_this_application_is_ticked_and_recorded(auto, words):
    application, request = await auto.run(form(NAME, required_box(words)), accept_terms=True)
    assert application.status == "applied" and auto.clicks == 1, request.reason
    assert application.accepted_terms == [words]


async def test_the_box_for_the_data_under_a_heading_and_with_a_hint_is_ticked(auto):
    block = ("<fieldset><legend>Protection des données</legend>" + required_box(USED + ".")
             + "<p>Champ obligatoire</p></fieldset>")
    application, request = await auto.run(form(NAME, block), accept_terms=True)
    assert application.status == "applied" and auto.clicks == 1, request.reason
    assert application.accepted_terms == ["Protection des données " + USED + "."]


@pytest.mark.parametrize("words", [
    USED + " et pour me proposer d'autres offres.",
    "I agree that my data is used by the company to process my application and shared with "
    "partners",
    USED + " pendant 2 ans dans notre vivier.",
    "J'accepte que mes données soient utilisées par l'entreprise à des fins de prospection.",
    USED + " et pour les services de la société",
    "I agree that my data is used by the company and by recruiting services to process my "
    "application",
])
async def test_a_box_for_more_than_this_application_is_the_owners(auto, words):
    application, _ = await auto.run(form(NAME, required_box(words)), accept_terms=True)
    assert auto.clicks == 0 and application.accepted_terms is None
    assert not auto.final["checks"]["x"]


async def test_without_permission_the_box_for_the_data_is_the_owners(auto):
    application, _ = await auto.run(form(NAME, required_box(USED + ".")))
    assert auto.clicks == 0 and application.accepted_terms is None
    assert not auto.final["checks"]["x"]


@pytest.mark.parametrize("link", [
    '<a href="https://example.com/privacy" aria-label="privacy policy and marketing terms">'
    "privacy policy</a>",
    '<a href="https://example.com/privacy" aria-labelledby="h">privacy policy</a>'
    '<span id="h" hidden>privacy policy and resale of my CV</span>',
    '<a href="https://example.com/privacy" aria-describedby="h">privacy policy</a>'
    '<span id="h" hidden>and resale of my CV</span>',
    '<a href="https://sale.com/terms">Terms</a> and the Sale of my personal data',
    "privacy policy " + "".join(
        f'<a href="https://example.com/{n}">page {n}</a> ' for n in range(21)),
    '<a href="https://example.com/privacy" title="and the newsletter">privacy policy</a>',
    '<a href="https://talentia.com/privacy">privacy policy</a> of EXAMPLE',
])
async def test_a_box_whose_link_says_more_or_leads_elsewhere_is_the_owners(auto, link):
    box = f'<label><input type="checkbox" id="x" required> I accept the {link}</label>'
    application, _ = await auto.run(form(NAME, box), accept_terms=True)
    assert auto.clicks == 0 and application.accepted_terms is None
    assert not auto.final["checks"]["x"]


@pytest.mark.parametrize("link", [
    '<a href="https://example.com/privacy" title="Opens in a new window">privacy policy</a>',
    '<a href="https://example.com/privacy" title="Privacy policy of Example">privacy policy</a>',
])
async def test_a_box_whose_link_says_how_it_opens_or_what_it_is_stays_a_notice(auto, link):
    box = f'<label><input type="checkbox" id="x" required> I accept the {link}</label>'
    application, request = await auto.run(form(NAME, box), accept_terms=True)
    assert application.status == "applied" and auto.clicks == 1, request.reason
    assert application.accepted_terms == [
        "I accept the privacy policy (privacy policy: https://example.com/privacy)"]


# ── The Full level: a box that only declares having read a notice ─────────────
DECLARE = "Vous déclarez avoir lu et accepté la politique de confidentialité."


def declare_box(statement, yes="J'accepte"):
    """A bare affirmation box whose declaration stands beside it, not in its own label."""
    return (f'<p id="d">{statement}</p>'
            f'<label><input type="checkbox" id="x" required aria-describedby="d"> {yes}</label>')


async def test_a_declaration_as_the_box_label_is_ticked_at_the_full_level(auto):
    # A required box that submitted was necessarily ticked; the page is gone after the send.
    application, request = await auto.run(form(NAME, required_box(DECLARE)), declare_notices=True)
    assert application.status == "applied" and auto.clicks == 1, request.reason
    assert application.accepted_terms == [DECLARE]


async def test_a_declaration_beside_a_bare_yes_is_ticked_at_the_full_level(auto):
    # The live Eurofins shape: a "J'accepte" box with the declaration as its description.
    application, request = await auto.run(form(NAME, declare_box(DECLARE)), declare_notices=True)
    assert application.status == "applied" and auto.clicks == 1, request.reason
    assert application.accepted_terms and DECLARE in application.accepted_terms[0]


async def test_a_declaration_without_the_full_level_stays_the_owners(auto):
    # accept_terms alone does not tick a declaration: it is the Full level's own permission.
    application, _ = await auto.run(form(NAME, declare_box(DECLARE)), accept_terms=True)
    assert auto.clicks == 0 and application.accepted_terms is None
    assert not auto.final["checks"]["x"]


@pytest.mark.parametrize("statement", [
    "Je déclare que mes réponses sont exactes et sincères.",
    "I declare that I have no criminal record.",
    "I declare that I have read and accepted the terms and to receive marketing offers.",
    "Je déclare avoir pris connaissance de la politique et accepter le partage avec nos "
    "partenaires.",
])
async def test_a_declaration_of_a_fact_or_of_more_is_the_owners_at_the_full_level(auto, statement):
    application, _ = await auto.run(form(NAME, declare_box(statement)), declare_notices=True)
    assert auto.clicks == 0 and application.accepted_terms is None
    assert not auto.final["checks"]["x"]


# ── Between the last check and the click ──────────────────────────────────────


@pytest.mark.parametrize("values, words", [
    (dict(paused=True), "paused"), (dict(enabled=False), "paused"),
])
async def test_pause_between_filling_and_the_click_stops_it(auto, monkeypatch, values, words):
    original = runner.check_send

    async def then_paused(*args):
        found = await original(*args)
        await change(**values)
        return found

    monkeypatch.setattr(runner, "check_send", then_paused)
    application, request = await auto.run(form(NAME))
    assert auto.clicks == 0 and application.status == "cancelled"
    assert words in request.reason and autopilot.PRESSED not in await events()


async def test_a_permission_withdrawn_while_filling_stops_it(auto, monkeypatch):
    original = autopilot.before_click

    async def withdrawn(*args, **kwargs):
        await change(accept_terms=False)
        return await original(*args, **kwargs)

    monkeypatch.setattr(autopilot, "before_click", withdrawn)
    await auto.run(form(NAME, NOTICE), accept_terms=True)
    assert auto.clicks == 0


@pytest.mark.parametrize("script", [
    "document.querySelector('input').value = 'Eve'",
    "document.querySelector('form').insertAdjacentHTML('afterbegin', '<input required>')",
    "document.querySelector('#submit').textContent = 'Send and subscribe'",
])
async def test_a_page_that_changes_before_the_click_is_not_sent(auto, monkeypatch, script):
    original = autopilot.before_click

    async def meanwhile(*args, **kwargs):
        said = await original(*args, **kwargs)
        await auto.tab.page.evaluate(script)
        return said

    monkeypatch.setattr(autopilot, "before_click", meanwhile)
    application, request = await auto.run(form(NAME))
    assert auto.clicks == 0 and application.status == "cancelled"
    assert "changed after the last check" in request.reason


async def test_a_restart_during_the_send_does_not_send_again(auto, monkeypatch):
    async def cut(*args, **kwargs):
        raise asyncio.CancelledError

    monkeypatch.setattr(runner, "_submit", cut)
    with pytest.raises(asyncio.CancelledError):
        await auto.run(form(NAME))
    async with AsyncSessionLocal() as db:
        await sweep_stale_pending(db)
        await prepare.mark_interrupted(db)
        autopilot_would = await autopilot.candidates(db)
    application, request = await auto.outcome()
    assert application.status == "needs_verification" and request.status == "failed"
    await auto.tick()
    assert autopilot_would == [] and auto.clicks == 0 and len(await rows()) == 1


# ── Accounts, waits, older setups ─────────────────────────────────────────────


@pytest.mark.parametrize("picked, terms, given, level", [
    (True, False, False, {}), (True, True, True, {}),
    (False, False, False, {}),  # At Send nobody is there either, whoever picked the job.
    (False, True, True, {}),
    (True, True, False, PREPARE),  # The permission belongs to the Send level.
])
async def test_an_account_for_a_picked_job_needs_the_terms_permission(
    auto, monkeypatch, picked, terms, given, level
):
    monkeypatch.setattr(runner.accounts, "job_site_password", AsyncMock(return_value="invented-1"))
    seen = []
    flow = runner.AccountFlow
    monkeypatch.setattr(runner, "AccountFlow", lambda **kwargs: (
        seen.append((kwargs["password"], kwargs.get("new_accounts", True),
                     sorted(kwargs.get("hosts", ())))), flow(**kwargs))[1])
    enqueue = prepare.enqueue
    monkeypatch.setattr(prepare, "enqueue", lambda db, ids, links: enqueue(
        db, ids, links, auto_picked=picked))
    monkeypatch.setattr(autopilot, "_wanted", AsyncMock(side_effect=lambda db: {auto.match: 1}))
    await auto.run(form(NAME), accept_terms=terms, auto_pick=True, **level)
    # Without the permission no account is opened, by password or by Google. The password is
    # there all the same: signing in to an account on record accepts nothing.
    assert seen[-1] == ("invented-1", given, ["jobs.example.com"])


async def test_without_a_form_model_the_form_keeps_its_place(auto, monkeypatch):
    apply = AsyncMock()
    monkeypatch.setattr(auto.engine, "apply", apply)
    (match,) = await seed(URL)
    async with AsyncSessionLocal() as db:
        db.add(AutopilotSetting(id=1, enabled=True))
        await db.commit()
        await prepare.enqueue(db, [match], {})
    await auto.tick()
    (request,) = await rows()
    apply.assert_not_awaited()
    assert request.status == "queued" and prepare._stopped.reason == "form_model"


async def test_the_limit_of_a_new_day_is_checked_before_the_click():
    from datetime import timedelta

    from backend.models import SearchSettings

    first, second = await seed(URL, URL + "/2")
    async with AsyncSessionLocal() as db:
        db.add(AutopilotSetting(id=1, enabled=True))
        db.add(SearchSettings(id=1, keywords={}, daily_limit=1))
        old = naive_utc_now() - timedelta(days=1)
        application = Application(job_match_id=first, method="auto", status="pending",
                                  applied_at=old, quota_reserved_at=old, created_at=old)
        db.add(application)
        db.add(Application(job_match_id=second, method="auto", status="applied",
                           applied_at=naive_utc_now(), quota_reserved_at=naive_utc_now()))
        await db.flush()
        request = PrepareRequest(job_match_id=first, application_id=application.id, apply_url=URL,
                                 host="jobs.example.com", status="filling")
        db.add(request)
        await db.commit()
    assert "limit" in await autopilot.before_click(request.id, accepted=[], written=False)
    assert await events() == []
    async with AsyncSessionLocal() as db:
        assert list(await db.scalars(select(OpenQuestion))) == []


async def test_a_todays_reservation_does_not_hide_another_application_today(monkeypatch):
    from backend.models import SearchSettings

    monkeypatch.setattr(autopilot, "opens_at", lambda state, now: None)
    first, second = await seed(URL, URL + "/2")
    async with AsyncSessionLocal() as db:
        db.add(AutopilotSetting(id=1, enabled=True))
        db.add(SearchSettings(id=1, keywords={}, daily_limit=1))
        application = Application(job_match_id=first, method="auto", status="pending",
                                  quota_reserved_at=naive_utc_now())
        db.add(application)
        db.add(Application(job_match_id=second, method="auto", status="applied",
                           applied_at=naive_utc_now(), quota_reserved_at=naive_utc_now()))
        await db.flush()
        request = PrepareRequest(job_match_id=first, application_id=application.id, apply_url=URL,
                                 host="jobs.example.com", status="filling")
        db.add(request)
        await db.commit()
    assert await autopilot.before_click(request.id, accepted=[], written=False) == \
        "today's limit of applications is reached"


# ── Several steps, buttons and choices ────────────────────────────────────────

STEPS = """<form onsubmit="event.preventDefault(); STEP"><p id=bar>Step 1 of 3</p><div id=one>
<label>First name <input required></label><button type=button onclick="
bar.textContent='Step 3 of 3'; one.remove(); two.hidden=false">Next</button></div>
<div id=two hidden><label>Notice period <input id=notice></label>
<button id=submit>Send application</button></div></form>""".replace(
    "STEP", "document.body.innerHTML='<p>Thank you for applying!</p>'")


async def test_a_form_of_two_steps_is_sent_although_the_first_one_is_gone(auto):
    steps = [*FILL, ("CLICK", "Next", "none"), ("TYPE_TEXT", "Notice period", "answer_1")]
    application, request = await auto.run(STEPS, steps, facts=[("Notice period", "2 months")])
    assert auto.clicks == 1, request.reason
    assert application.status == "applied"


async def test_a_value_of_the_site_that_nobody_stored_goes_to_the_owner(auto):
    html = form(NAME, "<label>Country <select><option>Spain</option><option>Italy</option>"
                      "</select></label>".replace("<option>S", "<option selected>S"))
    _, request = await auto.run(html)
    assert auto.clicks == 0 and "no stored answer proves the answer to: Country" in request.reason


@pytest.mark.parametrize("label", ["Accept and send", "Save", "Finish"])
async def test_a_button_that_is_not_plainly_a_send_button_is_the_owners(auto, label):
    await auto.run(form(NAME).replace("Send application", label))
    assert auto.clicks == 0


async def test_a_captcha_goes_to_the_owner_and_blocks_the_site(auto):
    html = form(NAME, more="<div class='g-recaptcha' style='width:300px;height:70px'>robot</div>")
    application, request = await auto.run(html)
    assert auto.clicks == 0 and application.status == "cancelled"
    assert "CAPTCHA" in request.reason


ROBOT = ("<div class='g-recaptcha' style='width:300px;height:70px'>robot</div>"
         "<textarea name='g-recaptcha-response' hidden></textarea>")


ANSWER = "document.querySelector('[name=g-recaptcha-response]').value = 'answer';"


def solver(monkeypatch, script="", *, answers=True):
    """The automated try, replaced: it writes the answer as the widget does, then *script*."""
    async def answer(page, _job_id=None):
        if answers:
            await page.evaluate("() => {" + ANSWER + script + "}")
        return "answer" if answers else ""

    tried = AsyncMock(side_effect=answer)
    monkeypatch.setattr(agent, "try_solver", tried)
    return tried


async def test_a_captcha_that_the_solver_answers_does_not_hold_the_form(auto, monkeypatch):
    tried = solver(monkeypatch)
    await auto.run(form(NAME, more=ROBOT))
    assert auto.clicks == 1 and tried.await_count == 1


async def test_the_statistics_of_a_page_during_the_try_are_not_a_send(auto, monkeypatch):
    solver(monkeypatch, "document.body.append(document.createElement('iframe'));"
           "fetch('/stats', {method: 'POST', body: 'google.com/recaptcha/api2'}).catch(() => 0);")
    await auto.run(form(NAME, more=ROBOT))
    assert auto.clicks == 1


@pytest.mark.parametrize("presses", [False, True])
async def test_a_form_that_the_owner_sent_with_its_captcha_is_not_sent_again(
    auto, monkeypatch, presses
):
    monkeypatch.setattr(runner, "ALONE_WAIT_S", 2)
    done = []

    async def owner(page, _job_id=None):
        if not done:
            done.append(True)
            await auto.tab.page.evaluate("() => {" + ANSWER + "}")
            if presses:
                await auto.tab.page.click("#submit")

        return "answer"

    monkeypatch.setattr(agent, "try_solver", owner)
    quiet = ("<form onsubmit='event.preventDefault(); window.sends=(window.sends||0)+1'>"
             + NAME + ROBOT + SEND + "</form>")
    _, request = await auto.run(quiet)
    assert done and auto.final["sends"] == 1, request.reason


async def test_a_form_that_is_sent_between_the_captcha_and_the_click_is_not_sent_again(
    auto, monkeypatch
):
    solver(monkeypatch)
    check = autopilot.before_click

    async def late(*args, **kwargs):
        stopped = await check(*args, **kwargs)
        if kwargs.get("record", True):  # the last question before the click
            await auto.tab.page.evaluate("document.querySelector('form').requestSubmit()")
        return stopped

    monkeypatch.setattr(autopilot, "before_click", late)
    quiet = ("<form onsubmit='event.preventDefault(); window.sends=(window.sends||0)+1'>"
             + NAME + ROBOT + SEND + "</form>")
    _application, request = await auto.run(quiet)
    assert auto.final["sends"] == 1 and auto.clicks == 0
    assert "may have sent" in request.reason


async def test_a_send_button_that_waits_for_the_captcha_is_pressed_after_it(auto, monkeypatch):
    solver(monkeypatch, "document.querySelector('#submit').disabled = false;")
    await auto.run(form(NAME, more=ROBOT).replace('id="submit"', 'id="submit" disabled'))
    assert auto.clicks == 1


async def test_a_captcha_answer_that_ended_before_the_send_holds_the_form(auto, monkeypatch):
    solver(monkeypatch)
    read = runner.check_send

    async def late(page, *args, **kwargs):
        reasons = await read(page, *args, **kwargs)
        await page.evaluate("document.querySelector('[name=g-recaptcha-response]').value = ''")
        return reasons

    monkeypatch.setattr(runner, "check_send", late)
    _application, request = await auto.run(form(NAME, more=ROBOT))
    assert auto.clicks == 0 and "The page changed after the last check" in request.reason


async def test_the_solver_tries_once_and_then_the_captcha_is_the_owners(auto, monkeypatch):
    tried = solver(monkeypatch, answers=False)
    _application, request = await auto.run(form(NAME, more=ROBOT))
    assert auto.clicks == 0 and tried.await_count == 1 and "CAPTCHA" in request.reason


@pytest.mark.parametrize("html, options", [
    (form(NAME, more=ROBOT), {"enabled": False}),
    # Held for its words: the widget's script could send it.
    (form(NAME, "<p>By submitting this form you will receive our newsletter.</p>", more=ROBOT), {}),
    (form(NAME, "<label>Salary <input required></label>", more=ROBOT), {}),
])
async def test_the_solver_never_touches_a_form_that_jobpilot_may_not_send(
    auto, monkeypatch, html, options
):
    tried = solver(monkeypatch)
    await auto.run(html, **options)
    assert auto.clicks == 0 and tried.await_count == 0


@pytest.mark.parametrize("script", [
    "document.querySelector('form').requestSubmit();",  # the widget's own callback sends
    # It sends without a submit, and the widget is gone or empty afterwards.
    "fetch('/apply', {method: 'POST', body: '{\"token\": \"answer\"}'}).catch(() => 0);"
    "document.querySelectorAll('.g-recaptcha, [name]').forEach(e => e.remove());",
    "fetch('/apply?token=answer').catch(() => 0);",
    "setTimeout(() => document.querySelector('form').requestSubmit(), 1500);",
])
async def test_a_form_that_is_sent_during_the_try_is_not_sent_again(auto, monkeypatch, script):
    solver(monkeypatch, script)
    page = ("<form onsubmit='event.preventDefault(); window.sends=(window.sends||0)+1'>"
            "<p id=bar>Step 1 of 3</p><div id=one><label>First name <input required></label>"
            "<button type=button onclick=\"bar.textContent='Step 3 of 3'; one.remove(); "
            "two.hidden=false\">Next</button></div><div id=two hidden>"
            "<p>Please review your application.</p>" + ROBOT + SEND + "</div></form>")
    _application, request = await auto.run(page, [*FILL, ("CLICK", "Next", "none")])
    assert auto.final["sends"] <= 1 and auto.clicks == 0
    assert "may have sent" in request.reason


@pytest.mark.parametrize("html, option", [
    # Joining something by sending, or by the button.
    (form(NAME, "<p>By submitting this form you will receive our newsletter.</p>"), {}),
    (form(NAME, "<p>By applying you join our talent pool.</p>"), {}),
    (form(NAME, "<p>En envoyant ce formulaire, vous recevrez nos offres.</p>"), {}),
    (form(NAME, "<p>Mit dem Absenden erhalten Sie unseren Newsletter.</p>"), {}),
    (form(NAME).replace("Send application", "Submit application and join our talent pool"), {}),
    (form(NAME).replace(
        'id="submit"', 'id="submit" title="By clicking you agree to marketing"'), {}),
    # A declaration without a box.
    (form(NAME, "<p>I certify that the information above is true and complete.</p>"), {}),
    (form(NAME, "<p>Je certifie sur l'honneur l'exactitude des informations.</p>"), {}),
    # Boxes that ask for more than a notice, in their label or around it.
    (form(NAME, "<label><input type=checkbox required> I consent to the processing of my personal "
                "data for any purpose</label>"), dict(accept_terms=True)),
    (form(NAME, '<label><input type=checkbox required aria-label="I accept the privacy policy"> '
                "I accept the privacy policy and marketing</label>"), dict(accept_terms=True)),
    (form(NAME, "<div><label><input type=checkbox required> I accept the privacy policy</label>"
                "<p>This includes sharing your CV with partner companies.</p></div>"),
     dict(accept_terms=True)),
    # Values that nobody was shown.
    (form(NAME, '<label>Start date <input type=date value="2020-01-01"></label>'), {}),
    (form(NAME, "<label>Salary <input type=range value=70></label>"), {}),
    (form(NAME, "<input type=checkbox name=newsletter checked style='display:none'>"
                "<span>Send me the newsletter</span>"), {}),
    (form(NAME, "<div style='position:relative'><input type=checkbox checked style='opacity:0;"
                "position:absolute;width:1px;height:1px'><span>Send me news</span></div>"), {}),
])
async def test_what_the_page_adds_goes_to_the_owner(auto, html, option):
    application, _ = await auto.run(html, **option)
    assert auto.clicks == 0 and application.status == "cancelled"
    assert application.accepted_terms is None


async def test_what_the_first_step_said_still_counts_at_the_last(auto):
    html = STEPS.replace("<button type=button", "<p>By submitting this application you agree to "
                         "receive marketing.</p><button type=button")
    steps = [*FILL, ("CLICK", "Next", "none"), ("TYPE_TEXT", "Notice period", "answer_1")]
    _, request = await auto.run(html, steps, facts=[("Notice period", "2 months")])
    assert auto.clicks == 0 and "receive marketing" in request.reason


async def test_a_change_below_the_screen_after_the_ready_check_is_seen(auto, monkeypatch):
    left = runner.check_send

    async def changed(*args):
        reasons = await left(*args)
        await auto.tab.page.evaluate("news.checked = true")
        return reasons

    monkeypatch.setattr(runner, "check_send", changed)
    await auto.run(form(NAME) + "<div style='height:2500px'></div>" + NEWS)
    assert auto.clicks == 0


async def test_terms_of_a_form_that_was_not_sent_are_not_recorded(auto, monkeypatch):
    gate = autopilot.before_click

    async def changed(*args, **kwargs):
        reason = await gate(*args, **kwargs)
        await auto.tab.page.evaluate("document.querySelector('input').value = 'Eve'")
        return reason

    monkeypatch.setattr(autopilot, "before_click", changed)
    text = "<p>By sending this application you agree to our privacy policy.</p>"
    application, _ = await auto.run(form(NAME, text), accept_terms=True)
    assert auto.clicks == 0 and application.accepted_terms is None


async def test_a_form_that_is_ready_after_the_active_hours_is_not_sent(auto, monkeypatch):
    """The hours are read again just before the click, not only when the form starts."""
    original = runner.check_send

    async def then_closed(*args):
        found = await original(*args)
        monkeypatch.setattr(autopilot, "opens_at", lambda state, now: now)
        return found

    monkeypatch.setattr(runner, "check_send", then_closed)
    application, request = await auto.run(form(NAME))
    assert auto.clicks == 0 and application.status == "cancelled"
    assert "active hours are over" in request.reason
    assert autopilot.PRESSED not in await events()


@pytest.mark.parametrize("extra, sent", [("", True), (NEWS, True),
                                          ("<p>By applying you join our talent pool.</p>", False)])
async def test_an_idle_model_does_not_veto_a_verified_complete_form(auto, monkeypatch, extra, sent):
    original = runner.run_harness

    async def idle(*args, **kwargs):
        result = await original(*args, **kwargs)
        assert result.report.ready
        result.no_progress = agent.MAX_IDLE_STEPS
        return result

    monkeypatch.setattr(runner, "run_harness", idle)
    application, request = await auto.run(form(NAME, extra))
    assert auto.clicks == int(sent), request.reason
    assert (application.status == "applied") is sent
    if not sent:
        assert "talent pool" in request.reason
