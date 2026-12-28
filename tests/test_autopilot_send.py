"""Autopilot from the queue to the click: local pages, a scripted model, no network."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio
from sqlalchemy import select

from backend.applier import autopilot, prepare
from backend.applier.engine import ApplicantInfo, ApplicationEngine
from backend.applier.harness import agent, runner
from backend.applier.recorder import sweep_stale_pending
from backend.browser import chrome
from backend.config import settings
from backend.database import AsyncSessionLocal
from backend.models import (
    Application,
    ApplicationEvent,
    AutopilotSetting,
    FormModelSetting,
    OpenQuestion,
    PrepareRequest,
    StoredAnswer,
    UserProfile,
)
from backend.utils.time import naive_utc_now
from tests.test_harness_facts import ScriptedModel
from tests.test_harness_runner import browser, offline, tab  # noqa: F401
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


@pytest_asyncio.fixture(loop_scope="module")
async def auto(tab, monkeypatch):  # noqa: F811
    """The real queue, engine, strategy and form driver on a page of the test."""
    monkeypatch.setattr(settings, "DECISION_MODEL_URL", "")
    monkeypatch.setattr(settings, "jobpilot_auto_submit_enabled", False)
    monkeypatch.setattr(chrome, "ensure_chrome_running", MagicMock())
    monkeypatch.setattr(runner, "UNATTENDED_WAIT_S", 0.2)
    monkeypatch.setattr(agent, "_POLL_SECONDS", 0.05)
    monkeypatch.setattr(autopilot, "opens_at", lambda state, now: None)
    monkeypatch.setattr(prepare, "_stopped", None)
    monkeypatch.setattr(prepare, "find_tab", AsyncMock(return_value=None))
    monkeypatch.setattr("backend.api.applications.application_inputs", AsyncMock(
        return_value=(ApplicantInfo(full_name="Ada Example", email="ada@example.com"), None, None)))
    engine = ApplicationEngine(daily_limit=10)
    app = SimpleNamespace(state=SimpleNamespace(apply_engine=engine))

    async def run(html, steps=FILL, *, facts=(), **options):
        await tab.page.context.route(URL, lambda route: route.fulfill(
            content_type="text/html; charset=utf-8", body=html))
        state.model = ScriptedModel(steps)
        state.model.generate_text = AsyncMock(return_value="I like to build things.")
        monkeypatch.setattr(runner, "form_models", lambda config: [state.model])
        (state.match,) = await seed(URL)
        async with AsyncSessionLocal() as db:
            db.add(UserProfile(id=1, full_name="Ada Example", email="ada@example.com"))
            db.add(FormModelSetting(id=1, mode="claude", confirmed_at=naive_utc_now()))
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
    assert application.status == "needs_verification" and request.status == "needs_owner"
    async with AsyncSessionLocal() as db:
        (same,) = await prepare.enqueue(db, [auto.match], {})
    assert same.id == request.id and same.status == "needs_owner"
    await auto.tick()
    assert (await auto.outcome())[0].status == "needs_verification" and auto.clicks == 1


async def test_a_form_that_is_not_ready_is_not_sent(auto):
    html = form(NAME, "<label>Shoe size <input required></label>")
    application, request = await auto.run(html, [*FILL, ("ASK_OWNER", "Shoe size", "needs_owner")])
    assert application.status == "awaiting_submission" and request.status == "needs_owner"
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
    assert application.status == "awaiting_submission" and request.status == "needs_owner"
    assert auto.clicks == 0 and autopilot.PRESSED not in await events()
    assert 'the field "Last name"' in request.reason and "check this field" in request.reason
    assert await auto.tab.page.locator("[name=first]").input_value() == "Ada"
    assert await auto.tab.page.locator("[name=last]").input_value() == ("E" if pace else "Eample")


async def test_an_answer_the_owner_did_not_word_so_is_not_sent(auto):
    html = form(NAME, "<label>Salary per day <input required></label>")
    monkey = [("TYPE_TEXT", "Salary per day", "answer_1")]
    application, request = await auto.run(html, [*FILL, *monkey], facts=[("Salary", "40000")])
    assert auto.clicks == 0 and application.status == "awaiting_submission"
    assert "check these answers: Salary per day" in request.reason


async def test_a_text_by_the_model_needs_its_own_permission(auto):
    html = form(NAME, "<label>Why do you want this job? <textarea required></textarea></label>")
    steps = [*FILL, ("TYPE_TEXT", "Why do you want this job?", "written_answer")]
    application, request = await auto.run(html, steps)
    assert auto.clicks == 0 and "read the texts JobPilot wrote" in request.reason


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


async def test_without_permission_the_notice_is_the_owners(auto):
    application, _ = await auto.run(form(NAME, NOTICE))
    assert auto.clicks == 0 and application.accepted_terms is None
    assert not await auto.tab.page.locator("#notice").is_checked()


@pytest.mark.parametrize("box", [
    '<label><input type="checkbox" id="x" required> I agree to receive marketing e-mails</label>',
    '<label><input type="checkbox" id="x" required> I certify that my answers are true</label>',
    '<label><input type="checkbox" id="x" required> I have a disability</label>',
    '<label><input type="checkbox" id="x"> I accept the privacy policy</label>',
])
async def test_other_boxes_are_never_ticked(auto, box):
    application, _ = await auto.run(form(NAME, box), accept_terms=True)
    assert auto.clicks == 0 and application.status == "awaiting_submission"
    assert not await auto.tab.page.locator("#x").is_checked()


async def test_a_notice_in_a_shadow_root_is_read_too(auto):
    text = ("<div id=host></div><script>host.attachShadow({mode: 'open'}).innerHTML = "
            "'<p>By sending this form you agree to receive job offers.</p>'</script>")
    _, request = await auto.run(form(NAME, more=text), accept_terms=True)
    assert auto.clicks == 0 and "read this on the page" in request.reason


@pytest.mark.parametrize("allowed", [False, True])
async def test_a_notice_accepted_by_sending_needs_the_permission(auto, allowed):
    text = "<p>By sending this application you agree to our privacy policy.</p>"
    application, request = await auto.run(form(NAME, text), accept_terms=allowed)
    assert auto.clicks == int(allowed), request.reason
    if allowed:
        assert "privacy policy" in application.accepted_terms[0]
    else:
        assert "read this on the page" in request.reason
        assert application.accepted_terms is None


# ── Between the last check and the click ──────────────────────────────────────


@pytest.mark.parametrize("values, words", [
    (dict(paused=True), "paused"), (dict(enabled=False), "paused"),
])
async def test_pause_between_filling_and_the_click_stops_it(auto, monkeypatch, values, words):
    original = runner._left_to_owner

    async def then_paused(*args):
        found = await original(*args)
        await change(**values)
        return found

    monkeypatch.setattr(runner, "_left_to_owner", then_paused)
    application, request = await auto.run(form(NAME))
    assert auto.clicks == 0 and application.status == "awaiting_submission"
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
    assert auto.clicks == 0 and application.status == "awaiting_submission"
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


@pytest.mark.parametrize("picked, terms, given", [
    (True, False, False), (True, True, True), (False, False, True),
])
async def test_an_account_for_a_picked_job_needs_the_terms_permission(
    auto, monkeypatch, picked, terms, given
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
    await auto.run(form(NAME), accept_terms=terms, auto_pick=True)
    # Without the permission no account is opened, by password or by Google. The password is
    # there all the same: signing in to an account on record accepts nothing.
    assert seen[-1] == ("invented-1", given, ["jobs.example.com"])


async def test_without_a_form_model_the_owner_sends(auto, monkeypatch):
    monkeypatch.setattr(settings, "DECISION_MODEL_URL", "http://model.invalid/v1")
    seen = []

    async def apply(**kwargs):
        seen.append((kwargs["mode"].value, kwargs["unattended"]))
        return SimpleNamespace(status="cancelled", message="")

    monkeypatch.setattr(auto.engine, "apply", apply)
    (match,) = await seed(URL)
    async with AsyncSessionLocal() as db:
        db.add(AutopilotSetting(id=1, enabled=True))
        await db.commit()
        await prepare.enqueue(db, [match], {})
    await auto.tick()
    assert seen == [("assisted", False)]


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
    assert auto.clicks == 0 and "check these answers: Country" in request.reason


@pytest.mark.parametrize("label", ["Accept and send", "Save", "Finish"])
async def test_a_button_that_is_not_plainly_a_send_button_is_the_owners(auto, label):
    await auto.run(form(NAME).replace("Send application", label))
    assert auto.clicks == 0


async def test_a_captcha_goes_to_the_owner_and_blocks_the_site(auto):
    html = form(NAME, more="<div class='g-recaptcha' style='width:300px;height:70px'>robot</div>")
    application, request = await auto.run(html)
    assert auto.clicks == 0 and application.status == "awaiting_submission"
    assert "CAPTCHA" in request.reason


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
    assert auto.clicks == 0 and application.status == "awaiting_submission"
    assert application.accepted_terms is None


async def test_what_the_first_step_said_still_counts_at_the_last(auto):
    html = STEPS.replace("<button type=button", "<p>By submitting this application you agree to "
                         "receive marketing.</p><button type=button")
    steps = [*FILL, ("CLICK", "Next", "none"), ("TYPE_TEXT", "Notice period", "answer_1")]
    _, request = await auto.run(html, steps, facts=[("Notice period", "2 months")])
    assert auto.clicks == 0 and "receive marketing" in request.reason


async def test_a_change_below_the_screen_after_the_ready_check_is_seen(auto, monkeypatch):
    left = runner._left_to_owner

    async def changed(*args):
        reasons = await left(*args)
        await auto.tab.page.evaluate("news.checked = true")
        return reasons

    monkeypatch.setattr(runner, "_left_to_owner", changed)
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
    original = runner._left_to_owner

    async def then_closed(*args):
        found = await original(*args)
        monkeypatch.setattr(autopilot, "opens_at", lambda state, now: now)
        return found

    monkeypatch.setattr(runner, "_left_to_owner", then_closed)
    application, request = await auto.run(form(NAME))
    assert auto.clicks == 0 and application.status == "awaiting_submission"
    assert "active hours are over" in request.reason
    assert autopilot.PRESSED not in await events()
