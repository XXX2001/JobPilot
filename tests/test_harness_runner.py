"""One form from its address to its outcome, with local Chromium pages and no network calls."""

import asyncio
import inspect
import json
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from playwright.async_api import TimeoutError as PlaywrightTimeoutError
from playwright.async_api import async_playwright

from backend.applier.engine import ApplicantInfo
from backend.applier.harness import accounts, agent, form_config, runner
from backend.applier.harness.form_config import FormModelConfig
from backend.applier.harness.form_model import Fact
from backend.applier.harness.outcome import (
    Doubt,
    HarnessBlocked,
    HarnessResult,
    ReadyReport,
)
from backend.applier.harness.snapshot import observe
from backend.applier.harness.writing import TextWanted
from backend.applier.review import Attempt, ReviewTimedOut
from backend.browser.chrome import AttachBlocked
from backend.config import settings
from backend.database import AsyncSessionLocal
from backend.models.job import Job, JobMatch
from tests.form_driver import PROFILE_FACTS, ScriptedClient, step
from tests.test_harness_facts import ScriptedModel

FIXTURES = Path(__file__).parent / "fixtures/harness"
URL = "https://jobs.example.com/apply"
FORM_MODELS = form_config.form_models
pytestmark = pytest.mark.asyncio(loop_scope="module")


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    @asynccontextmanager
    async def awake(reason):
        yield

    monkeypatch.setattr(runner, "stay_awake", awake)
    monkeypatch.setattr(runner, "human_pause", lambda changed: 0)
    monkeypatch.setattr("backend.api.ws.manager.broadcast", AsyncMock())
    monkeypatch.setattr("backend.monitor.notify.notify_text", AsyncMock())


@pytest.fixture(autouse=True)
def applicant(monkeypatch):
    """Only for this file: the facts of the applicant, and a model that has nothing to do."""
    monkeypatch.setattr(settings, "jobpilot_auto_submit_enabled", True)
    monkeypatch.setattr(runner.answers, "load_facts", AsyncMock(return_value=[
        Fact(key, key.replace("_", " "), value) for key, value in PROFILE_FACTS.items()]))
    use_model(monkeypatch)


def use_model(monkeypatch, model=None):
    """The form is filled by *model* alone; without one, by a model that has nothing to do."""
    model = model or ScriptedClient([])
    monkeypatch.setattr(runner, "load_form_config", AsyncMock(
        return_value=FormModelConfig("claude", "", "", False)))
    monkeypatch.setattr(form_config, "form_models", lambda config: [model])
    return model


@pytest_asyncio.fixture(scope="module")
async def browser():
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        yield browser
        await browser.close()


@pytest_asyncio.fixture(loop_scope="module")
async def tab(browser, monkeypatch, tmp_path):
    policy = runner.may_type_here
    monkeypatch.setattr(runner, "may_type_here", lambda url, **kwargs:
                        url.startswith("file:") or policy(url, **kwargs))
    context = await browser.new_context()
    page = await context.new_page()
    await context.route("http://**/*", lambda route: route.abort())
    await context.route("https://**/*", lambda route: route.abort())
    state = SimpleNamespace(page=page, attached=True, launches=[], clicks=[], closed=AsyncMock())
    state.cv = tmp_path / "cv.pdf"
    state.cv.write_bytes(b"%PDF fixture")
    await page.expose_function("recordSubmit", lambda: state.clicks.append(1))
    await page.add_init_script("""document.addEventListener('click', e => {
        if (e.target.id === 'submit') window.recordSubmit();
    }, true)""")
    state.pw = SimpleNamespace(stop=AsyncMock())
    monkeypatch.setattr(
        "playwright.async_api.async_playwright",
        lambda: SimpleNamespace(start=AsyncMock(return_value=state.pw)),
    )

    async def open_context(pw, profile_dir, args):
        state.launches.append((profile_dir, args))
        state.context = SimpleNamespace(new_page=AsyncMock(return_value=page), close=state.closed)
        return state.context, state.attached

    monkeypatch.setattr("backend.browser.chrome.open_context", open_context)
    yield state
    await context.close()


def ready(**kwargs):
    return HarnessResult("ready", None, {}, [], [], [], 0, **kwargs)


async def apply(tab, *, mode="assisted", fixture="greenhouse.html", url="", job_id=None,
                cv_pdf=None, attempt=None, **kwargs):
    async with asyncio.timeout(15):
        return await runner.harness_apply(
            mode=mode, apply_url=url or (FIXTURES / fixture).resolve().as_uri(), job_id=job_id,
            applicant=ApplicantInfo(
                full_name="Ada Lovelace", email="ada@example.com", phone="0123456789",
                location="Paris", linkedin_url="https://example.com/ada"),
            cv_pdf=cv_pdf or (tab.cv if mode == "auto" else None), letter_pdf=None,
            attempt=attempt or Attempt(), **kwargs)


FILLED = [step("TYPE_TEXT", label)
          for label in ("First Name", "Last Name", "Email", "Phone", "Location")]


def script(monkeypatch, *steps, slots=None):
    return use_model(monkeypatch, ScriptedClient(steps or FILLED, slots=slots))


class Owner(Attempt):
    """The owner before a filled form: *answer* gets each review that he is shown.

    It returns his corrections, and None when he cancels.
    """

    def __init__(self, answer=lambda fields: {}):
        super().__init__(match_id=42)
        self.answer, self.shown, self.notes = answer, [], []

    async def publish(self, page, fields, note):
        await super().publish(page, fields, note)
        self.shown.append(dict(fields))
        self.notes.append(note)

    async def approved(self):
        said = self.answer(self.shown[-1])
        said = await said if inspect.isawaitable(said) else said
        if said is None:
            self.stop()
        else:
            self.approve(said)
        return await super().approved()


@pytest.fixture
def account(monkeypatch):
    """A job site on which the applicant has an account."""
    monkeypatch.setattr(accounts, "job_site_password", AsyncMock(return_value="secret-987!"))
    monkeypatch.setattr(accounts, "find_account", AsyncMock(return_value=object()))
    monkeypatch.setattr(accounts, "new_accounts_today", AsyncMock(return_value=0))
    monkeypatch.setattr(accounts, "record_account", AsyncMock())
    return accounts


async def serve(tab, body, **others):
    """jobs.example.com answers with *body*, or with the page named for the end of the address."""
    async def page(route):
        name = route.request.url.rsplit("/", 1)[-1]
        await route.fulfill(content_type="text/html; charset=utf-8", body=others.get(name, body))

    await tab.page.context.route("https://jobs.example.com/**", page)


# ── What stops a run before the form ──────────────────────────────────────────


async def test_no_form_model_means_no_attempt(monkeypatch, tab):
    monkeypatch.setattr(runner, "load_form_config", AsyncMock(
        return_value=FormModelConfig("off", "", "", False)))
    assert await apply(tab) is None and not tab.launches


@pytest.mark.parametrize("mode, url, said", [
    ("local", "", "not offered"), ("auto", "", "not offered"),
    ("local", "http://model.example.test/v1", "needs confirmation"),
    ("auto", "http://model.example.test/v1", ""),
])
async def test_a_local_model_that_cannot_be_used(monkeypatch, tab, mode, url, said):
    """"Local" stops before the form and says why; "Automatic" goes on with Claude."""
    monkeypatch.setattr(runner, "load_form_config", AsyncMock(
        return_value=FormModelConfig(mode, url, "chosen", False)))
    local = SimpleNamespace(model="chosen", served_models=AsyncMock(return_value=["other"]),
                            _client=SimpleNamespace(close=AsyncMock()))
    monkeypatch.setattr(form_config, "form_models", FORM_MODELS if url else lambda config: [
        local, *([ScriptedClient([])] if mode == "auto" else [])])
    used = []

    async def harness(page, given):
        used.extend(model.model for model in given.chain._models)
        return ready()

    monkeypatch.setattr(runner, "run_harness", harness)
    outcome = await apply(tab)
    assert said in outcome.message
    if mode == "local":
        assert outcome.status == "failed" and not tab.launches
        assert url or "choose Automatic" in outcome.message
    else:
        assert used == ["scripted" if not url else "sonnet"]
        assert "local model was not used" in outcome.message
    assert local._client.close.await_count == (not url)


# ── An approval of the owner ─────────────────────────────────────────────────


async def test_an_approval_clicks_submit_once_and_verifies(monkeypatch, tab):
    script(monkeypatch)
    owner = Owner()
    outcome = await apply(tab, mode="auto", job_id=42, attempt=owner)
    assert outcome.status == "confirmed" and outcome.maybe_sent, outcome.message
    assert len(owner.shown) == 1 and tab.clicks == [1]
    assert "received.html" in tab.page.url or tab.page.is_closed()
    tab.closed.assert_not_awaited()  # the attached context belongs to the owner


async def test_a_cancelled_review_never_clicks(monkeypatch, tab):
    script(monkeypatch)
    owner = Owner(lambda fields: None)
    outcome = await apply(tab, mode="auto", job_id=42, attempt=owner)
    assert outcome.status == "cancelled" and not outcome.maybe_sent
    assert tab.clicks == [] and len(owner.shown) == 1


async def test_a_correction_is_typed_and_shown_again(monkeypatch, tab):
    script(monkeypatch)

    def correct(fields):
        wrong = {k: "corrected@example.com" for k, v in fields.items() if v == "ada@example.com"}
        return wrong if len(owner.shown) == 1 else {}

    owner = Owner(correct)
    outcome = await apply(tab, mode="auto", job_id=42, attempt=owner)
    assert outcome.status == "confirmed" and tab.clicks == [1]
    assert len(owner.shown) == 2 and "corrected@example.com" in owner.shown[-1].values()


@pytest.mark.parametrize("ended", ["cancelled", "timed out", "tab closed"])
async def test_a_press_of_the_owner_during_the_review_is_not_forgotten(monkeypatch, tab, ended):
    """He sent it in the tab and then closed the review: the job must not be free again."""
    script(monkeypatch)

    async def presses(fields):
        await tab.page.locator("#submit").click()
        if ended == "tab closed":
            await tab.page.close()
        if ended == "timed out":
            raise ReviewTimedOut("Confirmation timed out after 30 minutes")

    outcome = await apply(tab, mode="auto", job_id=42, attempt=Owner(presses))
    assert outcome.status == "needs_verification" and outcome.maybe_sent


async def test_a_review_that_ends_without_a_press_frees_the_job(monkeypatch, tab):
    script(monkeypatch)

    async def looks(fields):
        await tab.page.locator("#email").click()

    outcome = await apply(tab, mode="auto", job_id=42, attempt=Owner(looks))
    assert outcome.status == "cancelled" and not outcome.maybe_sent


@pytest.mark.parametrize("fault, words", [
    ("settings", "Nothing was opened"), ("dialog", "Close the open dialog box")])
async def test_what_fails_before_a_page_is_open_is_no_doubt(monkeypatch, tab, fault, words):
    script(monkeypatch)
    if fault == "settings":
        monkeypatch.setattr(runner, "load_form_config", AsyncMock(side_effect=OSError("locked")))
    else:
        monkeypatch.setattr("backend.browser.chrome.open_context",
                            AsyncMock(side_effect=AttachBlocked()))
    outcome = await apply(tab, mode="auto", job_id=42)
    assert outcome.status == "failed" and words in outcome.message and not outcome.maybe_sent


@pytest.mark.parametrize("change", [
    "email.value='changed@example.com'", "replaceFirstName()",
    "submit.replaceWith(submit.cloneNode(true))", "email.value='invalid'", "the CV",
    "location.hash='#another-step'"])
async def test_a_form_that_changed_since_the_review_is_not_sent(
        monkeypatch, tab, change):
    script(monkeypatch, step("WAIT"), *FILLED)

    async def meanwhile(fields):
        if len(owner.shown) > 1:
            return None
        if change == "the CV":
            tab.cv.write_bytes(b"%PDF changed")
        else:
            await tab.page.evaluate("code => { const email = document.querySelector('#email'), "
                                    "submit = document.querySelector('#submit'); eval(code); }",
                                    change)
        return {}

    owner = Owner(meanwhile)
    outcome = await apply(tab, mode="auto", job_id=42, attempt=owner)
    assert outcome.status in {"cancelled", "failed", "awaiting_user_submission"}
    assert tab.clicks == [] and owner.shown
    if "changed@" in change:
        assert "changed@example.com" in owner.shown[-1].values()


@pytest.mark.parametrize("after", ["another step", "a receipt in a frame", "lost page"])
async def test_after_the_click_only_a_receipt_on_the_page_confirms(monkeypatch, tab, after):
    script(monkeypatch)
    monkeypatch.setattr(runner, "CONFIRMATION_WAIT_S", 0)
    if after == "lost page":
        monkeypatch.setattr(runner, "verify_page", AsyncMock(side_effect=RuntimeError(after)))

    async def prepare(fields):
        await tab.page.evaluate("""framed => document.querySelector('form')
            .addEventListener('submit', event => {
                event.preventDefault();
                if (framed) document.body.innerHTML = '<iframe srcdoc="<p>Receipt</p>"></iframe>';
                else document.querySelector('h1').textContent = 'Another form step';
            })""", after == "a receipt in a frame")
        return {}

    outcome = await apply(tab, mode="auto", job_id=42, attempt=Owner(prepare))
    assert outcome.status == "needs_verification" and outcome.maybe_sent and tab.clicks == [1]


async def test_fields_of_another_site_are_shown_but_not_corrected(monkeypatch, tab):
    host = (FIXTURES / "iframe_host.html").read_text().replace(
        'src="iframe_form.html"', 'src="https://example.lever.co/iframe_form.html"')
    form = (FIXTURES / "iframe_form.html").read_text()
    await serve(tab, host)
    await tab.page.route("https://example.lever.co/iframe_form.html", lambda route: route.fulfill(
        body=form, content_type="text/html"))
    script(monkeypatch, step("TYPE_TEXT", "First Name"), step("TYPE_TEXT", "Email"))

    def correct(fields):
        if len(owner.shown) > 1:
            return None
        return {k: "never@example.com" for k, v in fields.items() if v == "ada@example.com"}

    owner = Owner(correct)
    outcome = await apply(tab, url=URL, mode="auto", job_id=42, attempt=owner)
    assert outcome.status == "cancelled" and len(owner.shown) == 2
    assert "ada@example.com" in owner.shown[-1].values()
    assert "never@example.com" not in owner.shown[-1].values()
    assert "read-only" in owner.notes[0] and "could not be applied" in owner.notes[1]


@pytest.mark.parametrize("wait_times_out", [False, True])
async def test_the_page_settles_before_it_is_verified(monkeypatch, tab, wait_times_out):
    script(monkeypatch)
    events = []
    click, load = runner.act, tab.page.wait_for_load_state

    async def submit(*args, **kwargs):
        await click(*args, **kwargs)
        events.append("click")

    async def wait(state, **kwargs):
        if state != "networkidle":
            return await load(state, **kwargs)
        events.append("wait")
        if wait_times_out:
            raise PlaywrightTimeoutError("still loading")

    async def verify(page, *, before_url, before_text):
        events.append("verify")
        assert "Apply for Software Engineer" in before_text
        return SimpleNamespace(outcome="confirmed", evidence="received")

    monkeypatch.setattr(runner, "act", submit)
    monkeypatch.setattr(tab.page, "wait_for_load_state", wait)
    monkeypatch.setattr(runner, "verify_page", verify)
    outcome = await apply(tab, mode="auto", job_id=42, attempt=Owner())
    assert outcome.status == "confirmed" and events == ["click", "wait", "verify"]


async def submit_form(tab, body):
    """A form of its own in the tab, and the result of a run that filled it."""
    await tab.page.context.route("https://example.com/form", lambda route: route.fulfill(
        content_type="text/html", body=body))
    await tab.page.goto("https://example.com/form")
    snap = await observe(tab.page)
    result = ready()
    result.submit_action = next(a for a in snap["actions"] if a["label"] == "Submit application")
    return result


SUBMIT_FORM = '''<form onsubmit="event.preventDefault();window.sent++">
    <label>Email<input value="candidate@example.com"></label>
    <button>Submit application</button></form>
    <div id="cover" hidden style="position:fixed;inset:0;background:white;z-index:10"></div>
    <script>window.sent=0</script>'''


async def test_a_frame_that_goes_away_during_the_review_stops_the_send(monkeypatch, tab):
    result = await submit_form(
        tab, SUBMIT_FORM + "<iframe srcdoc='<form><label>Name <input value=Ada></label></form>'>"
        "</iframe>")
    await tab.page.frame_locator("iframe").locator("input").wait_for()

    async def detach(fields):
        await tab.page.locator("iframe").evaluate("e => e.remove()")
        return {}

    owner = Owner(detach)
    status, said = await runner._review(tab.page, result, attempt=owner, documents=[])
    assert status == "awaiting_user_submission" and "no longer readable" in said
    assert "no longer readable" in owner.notes[-1] and await tab.page.evaluate("sent") == 0
    assert not any(key.startswith("1:") for key in owner.shown[-1])


@pytest.mark.parametrize("failure", ["covered", "hidden", "always covered", "observe", "mouse"])
async def test_a_failed_click_is_tried_again_only_after_a_new_review(tab, monkeypatch, failure):
    from playwright.async_api import Error as PlaywrightError

    from backend.applier.harness.snapshot import StalePage

    page, real_act, real_observe, clicks = tab.page, runner.act, runner.observe, []
    result = await submit_form(tab, SUBMIT_FORM)

    async def approve(fields):
        if failure == "covered" and len(owner.shown) == 2:
            assert await page.evaluate("sent") == 0
            await page.locator("#cover").evaluate("e => e.hidden=true")
        return {}

    async def click(page, snap, action):
        clicks.append(len(owner.shown))
        first = len(clicks) == 1
        if failure == "always covered" or first and failure == "covered":
            await page.locator("#cover").evaluate("e => e.hidden=false")
        if first and failure == "hidden":
            await page.locator("button").evaluate("e => e.hidden=true")
        try:
            return await real_act(page, snap, action)
        finally:
            if failure == "hidden":
                await page.locator("button").evaluate("e => e.hidden=false")

    async def look(page):
        if failure == "observe" and await page.evaluate("sent"):
            raise StalePage("Observation failed after the click")
        return await real_observe(page)

    if failure == "mouse":
        monkeypatch.setattr(page.mouse, "click", AsyncMock(
            side_effect=PlaywrightError("Mouse dispatch failed")))
    monkeypatch.setattr(runner, "act", click)
    monkeypatch.setattr(runner, "observe", look)
    monkeypatch.setattr(runner, "MAX_REVIEW_ROUNDS", 2)
    monkeypatch.setattr(runner, "CONFIRMATION_WAIT_S", 0)
    monkeypatch.setattr(page, "wait_for_load_state", AsyncMock())
    owner = Owner(approve)
    status, said = await runner._review(page, result, attempt=owner, documents=[])
    retry = failure in {"covered", "hidden", "always covered"}
    assert len(owner.shown) == (2 if retry else 1)
    # A button that is still covered is no longer listed: the second approval clicks nothing.
    assert clicks == ([1, 2] if failure in {"covered", "hidden"} else [1])
    assert await page.evaluate("sent") == (failure not in {"always covered", "mouse"})
    if failure == "always covered":
        assert status == "awaiting_user_submission" and "nothing was sent" in said
    else:
        assert status == "needs_verification"
    assert not retry or "nothing was sent" in owner.notes[-1]


@pytest.mark.parametrize("change, expected", [
    ("form.outerHTML='Thank you for applying'", "confirmed"),
    ("form.remove()", "needs_verification"),
    ("document.querySelector('input').value=''", "needs_verification"),
    ("button.textContent='Sending...'", "needs_verification"),
    ("button.disabled=true", "needs_verification"),
    ("history.pushState(null,'','/done')", "needs_verification"),
])
async def test_form_sent_by_someone_else_before_the_click_is_not_called_unsent(
    tab, monkeypatch, change, expected
):
    """The owner clicks submit in the visible tab between the approval and JobPilot's click."""
    result, real_act = await submit_form(tab, SUBMIT_FORM), runner.act

    async def click(page, snap, action):
        await page.evaluate("""change => {
            const form = document.querySelector('form'), button = form.querySelector('button');
            document.body.append(Object.assign(document.createElement('p'),
                {textContent: 'Please wait'}));
            eval(change);
        }""", change)
        return await real_act(page, snap, action)

    monkeypatch.setattr(runner, "act", click)
    owner = Owner()
    status, _ = await runner._review(tab.page, result, attempt=owner, documents=[])
    assert status == expected and len(owner.shown) == 1


# ── A run that stops ─────────────────────────────────────────────────────────


async def test_a_stop_before_any_input_says_so(monkeypatch, tab):
    script(monkeypatch, RuntimeError("server down"))
    outcome = await apply(tab)
    assert outcome.status == "failed" and not outcome.maybe_sent
    assert "stopped before anything was sent" in outcome.message
    assert "server down" in outcome.message and not tab.page.is_closed()


async def test_an_error_without_a_result_is_verified(monkeypatch, tab):
    monkeypatch.setattr(runner, "run_harness", AsyncMock(side_effect=ValueError("bad")))
    assert (await apply(tab)).status == "needs_verification"


async def test_a_cancel_does_not_hide_a_possible_send(monkeypatch, tab):
    attempt = Attempt()

    async def harness(page, given):
        attempt.stop()
        raise HarnessBlocked("stopped", result=ready(doubt=Doubt("press")))

    monkeypatch.setattr(runner, "run_harness", harness)
    outcome = await apply(tab, attempt=attempt)
    assert outcome.status == "needs_verification" and outcome.maybe_sent


@pytest.mark.parametrize("failure", ["model", "password"])
async def test_a_sign_in_that_fails_is_the_owners(monkeypatch, tab, account, failure, caplog):
    from playwright.async_api import Error as PlaywrightError
    from playwright.async_api import Locator

    from backend.api.ws import manager
    from backend.monitor.notify import notify_text

    secret = await account.job_site_password()
    monkeypatch.setattr(settings, "NTFY_URL", "https://ntfy.invalid/topic")
    await serve(tab, (FIXTURES / "account_signin.html").read_text().replace(
        "<title>Sign in</title>", f"<title>{secret}</title>"))
    if failure == "password":
        monkeypatch.setattr(Locator, "fill", AsyncMock(side_effect=PlaywrightError(secret)))
        monkeypatch.setattr(agent, "HANDOFF_TIMEOUT_S", 0.02)
    else:
        script(monkeypatch, RuntimeError("server down"))
    outcome = await apply(tab, url=URL, job_id=42)
    assert outcome.status == "awaiting_user_submission" and not tab.page.is_closed()
    assert "Sign-in needed on jobs.example.com" in outcome.message
    if failure == "password":
        manager.broadcast.assert_awaited_once()
        notify_text.assert_awaited_once()
    assert secret not in (repr(outcome) + caplog.text + repr(manager.broadcast.await_args_list)
                          + repr(notify_text.await_args_list))


async def test_an_error_during_a_sign_in_press_is_verified(monkeypatch, tab, account):
    await serve(tab, (FIXTURES / "account_signin.html").read_text())
    script(monkeypatch, step("TYPE_TEXT", "Email", page_kind="login_wall"),
           step("CLICK", "Connexion", page_kind="login_wall"))
    act = agent.act

    async def failing_act(page, snap, action, text=None, **how):
        await act(page, snap, action, text, **how)
        if action["kind"] == "click":
            raise RuntimeError("settling failed")

    monkeypatch.setattr(agent, "act", failing_act)
    assert (await apply(tab, url=URL)).status == "needs_verification"


@pytest.mark.parametrize("failure", ["during the wait", "after the change"])
async def test_an_error_after_the_owners_press_is_verified(monkeypatch, tab, failure):
    from backend.api.ws import manager

    await serve(tab, '''<label>Email<input></label><button type=button onclick="
        document.body.innerHTML='<label>Phone<input></label>'">Next</button>''')
    script(monkeypatch, step("CLICK", "Next"), RuntimeError("server down"))

    async def owner(frame):
        assert frame.message.startswith('Press "Next" on jobs.example.com')
        await tab.page.locator("button").click()
        if failure == "during the wait":
            raise RuntimeError("Owner page became unreadable")

    manager.broadcast.side_effect = owner
    monkeypatch.setattr(agent, "_POLL_SECONDS", 0.01)
    monkeypatch.setattr(agent, "HANDOFF_TIMEOUT_S", 0.5)
    assert (await apply(tab, url=URL)).status == "needs_verification"
    manager.broadcast.assert_awaited_once()


# ── The texts that JobPilot writes ───────────────────────────────────────────


async def test_the_writer_gets_the_job_the_cv_and_the_facts(monkeypatch, tab, tmp_path):
    model = use_model(monkeypatch)
    model.generate_text = AsyncMock(return_value="An explanation for review.")
    monkeypatch.setattr(runner, "_job_context", AsyncMock(
        return_value=("Compiler Engineer", "Example", "Ada builds compilers.")))
    given_goal = []

    async def harness(page, given):
        given_goal.append(given.goal)
        wanted = TextWanted("Why?", "x" * 2000, as_file=False)
        assert (await given.writer(wanted)).text == "An explanation for review."
        assert given.chain.calls == 1
        given.chain._calls = settings.FORM_MODEL_CALLS - 10
        assert not (await given.writer(wanted)).text  # the calls that are left are the form's
        return ready()

    monkeypatch.setattr(runner, "run_harness", harness)
    await apply(tab, job_id=42)
    assert "Compiler Engineer at Example" in given_goal[0]
    assert "LinkedIn https://example.com/ada" in given_goal[0]
    model.generate_text.assert_awaited_once()
    prompt = model.generate_text.await_args.args[0]
    for text in ("Ada builds compilers.", "Compiler Engineer", "Example", "Why?", "0123456789",
                 "language of the question", "exactly NONE"):
        assert text in prompt
    assert "x" * 1501 not in prompt


@pytest.mark.parametrize("response", [
    "  none\n", "", '""', "I don't have the required visa details.",
    "Je ne dispose pas de ces informations.", "As an AI, I cannot determine eligibility.",
    TimeoutError("writer timed out"),
])
async def test_what_the_writer_cannot_answer_is_left_to_the_owner(
    monkeypatch, tab, caplog, response
):
    slow = isinstance(response, Exception)
    await serve(tab, "<form><label>Hobbies <textarea id=hobbies></textarea></label><label>Motivation "
                "<textarea id=motivation></textarea></label><label>First Name <input id=first>"
                "</label></form>")
    model = script(monkeypatch, step("TYPE_TEXT", "Hobbies"), step("TYPE_TEXT", "Motivation"),
                   step("TYPE_TEXT", "First Name"), slots={
                       "Hobbies": "needs_written_answer", "Motivation": "needs_written_answer"})
    model.generate_text = AsyncMock(side_effect=[
        response, "I build compilers.", "I build compilers."])
    outcome = await apply(tab, url=URL)
    assert outcome.status == "awaiting_user_submission"
    values = [await tab.page.input_value(f) for f in ("#hobbies", "#motivation", "#first")]
    assert values == ["", "I build compilers.", "Ada"], outcome.message
    assert "Left for you: Hobbies." in outcome.message
    assert "Generated answers: Motivation." in outcome.message
    assert not slow or "TimeoutError" in caplog.text and "Hobbies" not in caplog.text


async def test_the_time_of_a_failed_writer_is_reported(monkeypatch, tab):
    model, spent = use_model(monkeypatch), []

    async def slow(prompt, **kwargs):
        await asyncio.sleep(0.05)
        raise TimeoutError

    model.generate_text = slow

    async def harness(page, given):
        assert not (await given.writer(TextWanted("Why?", "", as_file=False))).text
        spent.append(given.writer_failed_seconds())
        return ready()

    monkeypatch.setattr(runner, "run_harness", harness)
    await apply(tab)
    assert spent[0] >= 0.05


# ── The rest of the way ──────────────────────────────────────────────────────


@pytest.mark.parametrize("said, shown", [
    ("Page.goto: Timeout 20000ms exceeded.\nCall log:\n  - navigating", "The page did not open"),
    ("Locator.click: Target closed\nCall log:\n  - waiting", "Locator.click: Target closed"),
    ("stuck", "stuck"),
])
def test_reason_has_no_browser_log(said, shown):
    assert runner._plain(RuntimeError(said)).strip() == shown


@pytest.mark.parametrize("attached", [True, False])
async def test_assisted_leaves_tab_open_and_lists_generated_and_missing_fields(
    monkeypatch, tab, attached
):
    retained = []
    monkeypatch.setattr(runner, "_OPEN_BROWSERS", retained, raising=False)
    tab.attached = attached
    result = ready()
    result.typed = {"0:1": {"label": "First Name", "value": "Ada", "source": "first_name"}}
    result.written, result.needs_you = ["Motivation"], ["Visa"]
    monkeypatch.setattr(runner, "run_harness", AsyncMock(return_value=result))
    outcome = await apply(tab)
    assert outcome.status == "awaiting_user_submission"
    assert all(label in outcome.message for label in ("First Name", "Motivation", "Visa"))
    assert not tab.page.is_closed()
    tab.closed.assert_not_awaited()
    if attached:
        tab.pw.stop.assert_awaited_once()
        assert retained == []
    else:
        tab.pw.stop.assert_not_awaited()
        assert retained == [(tab.pw, tab.context, tab.page)]
    profile, args = tab.launches[0]
    assert profile.parent.name == "browser_profiles"
    assert "--no-first-run" in args and "--disable-infobars" not in args


@pytest.mark.parametrize("kind", ["login", "captcha", "advance"])
async def test_handoff_broadcasts_matching_frame_and_ntfy(monkeypatch, tab, kind):
    from backend.api.ws import manager
    from backend.monitor import notify

    monkeypatch.setattr(settings, "NTFY_URL", "https://ntfy.invalid/topic")

    async def harness(page, given):
        await given.notify(kind, f"{kind} on jobs.example.com")
        return ready()

    monkeypatch.setattr(runner, "run_harness", harness)
    await apply(tab, job_id=42)
    manager.broadcast.assert_awaited_once()
    frame = manager.broadcast.await_args.args[0]
    # A button to press is no sign-in: the screen gets the sentence itself.
    assert frame.type == {"login": "login_required", "captcha": "captcha_detected",
                          "advance": "status"}[kind]
    if kind == "advance":
        assert frame.message == "advance on jobs.example.com"
    if kind == "captcha":
        assert frame.job_id == 42
        assert frame.message == "captcha on jobs.example.com"
    notify.notify_text.assert_awaited_once()
    title, text = notify.notify_text.await_args.args
    assert title == {"login": "Login needed", "captcha": "Captcha",
                     "advance": "Your click is needed"}[kind]
    assert "example" not in text  # the host often is the employer's name


async def test_auto_no_submit_node_leaves_tab_for_owner(monkeypatch, tab):
    script(monkeypatch, step("DONE"))
    outcome = await apply(tab, mode="auto", fixture="aria_dropdown.html")
    assert outcome.status == "awaiting_user_submission" and not tab.page.is_closed()


async def test_already_received_is_needs_verification(monkeypatch, tab):
    result = ready()
    result.stop = "already_received"
    monkeypatch.setattr(runner, "run_harness", AsyncMock(return_value=result))
    outcome = await apply(tab)
    assert outcome.status == "needs_verification"
    assert "page already shows a confirmation" in outcome.evidence


@pytest.mark.parametrize("hop", ["first", "apply_link"])
async def test_redirect_to_a_blocked_site_stops_before_the_model(monkeypatch, tab, hop):
    """A shortened or company link can lead to a site JobPilot does not use."""
    asked = AsyncMock()
    monkeypatch.setattr(runner, "run_harness", asked)
    site = {"first": "www.linkedin.com", "apply_link": "fr.indeed.com"}[hop]
    blocked = f"https://{site}/jobs/view/1"

    async def serve(route):
        url = route.request.url
        if url == "https://short.example/a" and hop == "first":
            await route.fulfill(status=200, content_type="text/html",
                                body=f"<script>location.replace({blocked!r})</script>")
        elif "short.example" in url:
            await route.fulfill(content_type="text/html", body=f"<a href='{blocked}'>Apply</a>")
        else:
            await route.fulfill(content_type="text/html", body="<form><input></form>")

    await tab.page.context.unroute_all()
    await tab.page.context.route("**/*", serve)
    if hop == "first":
        goto = tab.page.goto

        async def follow(url, **kwargs):
            await goto(url, **kwargs)
            await tab.page.wait_for_url(blocked)

        monkeypatch.setattr(tab.page, "goto", follow)
    async with asyncio.timeout(20):
        outcome = await apply(tab, url="https://short.example/a")
    asked.assert_not_awaited()
    assert outcome.status == "failed" and "stopped before" not in outcome.message
    assert ("LinkedIn" if hop == "first" else "Indeed") in outcome.message


@pytest.mark.parametrize("gone,raised,status", [
    (True, False, "needs_verification"), (False, False, "awaiting_user_submission"),
    (False, True, "needs_verification"),
])
async def test_a_step_that_may_have_sent_is_verified(monkeypatch, tab, gone, raised, status):
    result = ready(doubt=Doubt("page"), form_gone=gone)
    monkeypatch.setattr(runner, "run_harness", AsyncMock(
        side_effect=HarnessBlocked("may have sent", result=result) if raised else None,
        return_value=result))
    outcome = await apply(tab)
    assert outcome.status == status and not tab.page.is_closed()


@pytest.mark.parametrize("maybe,status", [
    (False, "awaiting_user_submission"), (True, "needs_verification")])
async def test_dialog_left_open_is_reported_and_kept(monkeypatch, tab, maybe, status):
    monkeypatch.setattr(runner, "run_harness", AsyncMock(return_value=ready(doubt=Doubt("page" if maybe else ""))))
    monkeypatch.setattr(runner, "dialog_left_open", AsyncMock(return_value=True))
    outcome = await apply(tab)
    assert outcome.status == status and "dialog box" in outcome.message
    assert not tab.page.is_closed()


async def test_auto_feature_gate_keeps_tab_open_without_click(monkeypatch, tab):
    script(monkeypatch)
    monkeypatch.setattr(settings, "jobpilot_auto_submit_enabled", False)
    outcome = await apply(tab, mode="auto")
    assert outcome.status == "awaiting_user_submission" and not tab.page.is_closed()
    assert tab.clicks == []


@pytest.mark.parametrize("in_frame", [False, True])
@pytest.mark.parametrize(
    ("markup", "invalid"),
    [
        ('<input required><form><input value="Ada" required></form>', False),
        ('<div aria-invalid="true"></div><form><input value="Ada" required></form>', False),
        ("<form><input required></form>", True),
        ('<form><input type="email" value="invalid"></form>', True),
    ],
)
async def test_invalid_fields_only_checks_controls_in_forms(tab, in_frame, markup, invalid):
    await tab.page.set_content('<iframe srcdoc="<p>Frame</p>"></iframe>' if in_frame else markup)
    if in_frame:
        await tab.page.frame_locator("iframe").locator("p").wait_for()
        await tab.page.frames[1].set_content(markup)
    assert await runner._invalid_fields({"_frame_refs": tab.page.frames}) == (invalid, [])


@pytest.mark.parametrize(
    ("href", "expected"),
    [
        (
            "https://www.linkedin.com/safety/go/?url=https%3A%2F%2Facme%2Econtactrh%2Ecom%2Fjobs%2F1&urlhash=x",
            "https://acme.contactrh.com/jobs/1",
        ),
        (
            "https://www.linkedin.com/redir/redirect?url=https%3A%2F%2Fjobs.acme.io%2Fa",
            "https://jobs.acme.io/a",
        ),
        ("https://www.linkedin.com/safety/go/?url=https%3A%2F%2Fwww.linkedin.com%2Ffeed", None),
        ("https://www.linkedin.com/safety/go/?url=javascript%3Aalert(1)", None),
        ("https://www.linkedin.com/safety/go/", None),
    ],
)
def test_unwrap_linkedin_redirect(href, expected):
    assert runner.unwrap_linkedin_redirect(href) == expected


async def test_linkedin_offsite_apply_opens_company_page(browser, monkeypatch):
    monkeypatch.setitem(settings.__dict__, "SIGNED_IN_SITES", ("linkedin",))
    context = await browser.new_context()
    page = await context.new_page()
    posting = (
        '<a href="https://www.linkedin.com/safety/go/?url=https%3A%2F%2Fjobs.acme.io%2Fapply" '
        'target="_blank" aria-label="Apply on company website">Apply</a>'
        '<a href="https://www.linkedin.com/safety/go/?url=https%3A%2F%2Facme.io">Acme website</a>'
    )

    pages = {
        "https://jobs.acme.io/apply": (
            '<form action="https://jobs.acme.io/search/">'
            '<input name="q" aria-label="Rechercher par mot-clé">'
            '<input name="locationsearch" aria-label="Rechercher par lieu"></form>'
            '<a href="https://jobs.acme.io/careers">Emplois &amp; candidature</a>'
            '<a href="https://jobs.acme.io/apply/form">Postuler »</a>'
        ),
        "https://jobs.acme.io/apply/form": '<label>Email <input type="email" name="email"></label>',
        "https://jobs.acme.io/other": (
            '<a href="https://jobs.acme.io/careers">Emplois &amp; candidature</a>'
        ),
    }

    async def serve(route):
        url = route.request.url
        body = posting if "linkedin.com/jobs" in url else pages.get(url, "<h1>other</h1>")
        await route.fulfill(content_type="text/html", body=body)

    await context.route("https://**/*", serve)
    await page.goto("https://www.linkedin.com/jobs/view/1/")
    await runner._follow_offsite_apply(page)
    # LinkedIn -> company posting -> its "Postuler" link; the nav link is never followed.
    assert page.url == "https://jobs.acme.io/apply/form"
    await runner._follow_offsite_apply(page)  # a form is here: stays put
    assert page.url == "https://jobs.acme.io/apply/form"
    await page.goto("https://jobs.acme.io/other")
    await runner._follow_offsite_apply(page)  # no apply verb link: stays put
    assert page.url == "https://jobs.acme.io/other"
    await context.close()


@pytest.mark.parametrize(
    "google",
    [
        "<button>Sign in with Google</button>",
        '<iframe src="https://accounts.google.com/gsi/iframe/select"></iframe>',
    ],
)
async def test_google_widgets_do_not_stop_offsite_posting_hops(browser, google):
    context = await browser.new_context()
    page = await context.new_page()

    async def serve(route):
        html = (
            google + '<h1>Engineer</h1><a href="https://jobs.example.com/form">Apply</a>'
            if route.request.url.endswith("/posting")
            else "<label>Email<input type=email></label>"
        )
        await route.fulfill(body=html, content_type="text/html")

    try:
        await context.route("**/*", serve)
        await page.goto("https://jobs.example.com/posting")
        await runner._follow_offsite_apply(page)
        assert page.url == "https://jobs.example.com/form"
    finally:
        await context.close()


async def test_get_signin_password_is_redacted_from_next_action_url(monkeypatch, tab):
    from urllib.parse import quote_plus

    from backend.applier.harness import accounts

    password = "Secret / + é?&!"
    monkeypatch.setattr(accounts, "job_site_password", AsyncMock(return_value=password))
    monkeypatch.setattr(accounts, "find_account", AsyncMock(return_value=object()))
    monkeypatch.setattr(accounts, "record_account", AsyncMock())

    async def serve(route):
        body = (
            FIXTURES
            / (
                "account_probe_get_signin.html"
                if route.request.url == URL
                else "account_probe_after.html"
            )
        ).read_text()
        await route.fulfill(body=body, content_type="text/html")

    await tab.page.context.route("https://jobs.example.com/**", serve)
    script(monkeypatch, step("TYPE_TEXT", "Email"), step("CLICK", "Sign in"), step("CLICK", "Postuler"))
    result = await apply(tab, url=URL)
    assert result.status == "awaiting_user_submission"
    assert "pwd=" + quote_plus(password) in tab.page.url
    assert "pwd=[redacted]" in result.next_action_url
    assert password not in repr(result) and quote_plus(password) not in repr(result)


async def test_signup_valider_stops_for_owner_even_in_auto_mode(monkeypatch, tab):
    from backend.applier.harness import accounts

    monkeypatch.setattr(
        accounts, "job_site_password", AsyncMock(return_value="account-secret-987!")
    )
    monkeypatch.setattr(accounts, "find_account", AsyncMock(return_value=None))
    monkeypatch.setattr(accounts, "new_accounts_today", AsyncMock(return_value=0))
    monkeypatch.setattr(accounts, "record_account", AsyncMock())
    await tab.page.context.route(
        "https://jobs.example.com/**",
        lambda route: route.fulfill(
            body=(FIXTURES / "account_signup.html")
            .read_text()
            .replace(
                "<button>Créer un compte</button>",
                "<button>Valider</button>",
            ),
            content_type="text/html",
        ),
    )
    script(monkeypatch, step("TYPE_TEXT", "Email"), step("CLICK", "Valider"))
    outcome = await apply(tab, url=URL, mode="auto")
    assert outcome.status == "awaiting_user_submission"
    assert "Sign-in needed on jobs.example.com" in outcome.message
    assert tab.page.url == URL and not tab.page.is_closed()
    accounts.record_account.assert_not_awaited()


@pytest.mark.parametrize("extra,handler,outcome", [
    ("<p>Apply with your saved profile</p>", "", "left"),
    ("", ' onclick="sendProfile();return false"', "left"),
    ("", " data-quiet", "sent"),
])
async def test_apply_link_that_can_send_a_profile(browser, extra, handler, outcome):
    context = await browser.new_context()
    page = await context.new_page()
    await context.route("**/*", lambda route: route.fulfill(content_type="text/html", body=(
        f"<h1>Engineer</h1>{extra}<a href='https://jobs.example.com/form'{handler}>Apply now</a>"
        "<script>window.count=0;function sendProfile(){count++;"
        "document.body.append('Thank you for your application')}"
        "document.querySelector('[data-quiet]')?.addEventListener('click',"
        "e=>{e.preventDefault();sendProfile()})</script>")))
    try:
        await page.goto("https://jobs.example.com/posting")
        if outcome == "left":
            await runner._follow_offsite_apply(page)
            assert await page.evaluate("count") == 0
        else:
            with pytest.raises(HarnessBlocked, match="may have sent") as error:
                await runner._follow_offsite_apply(page)
            assert error.value.result.maybe_sent and await page.evaluate("count") == 1
    finally:
        await context.close()


async def test_owner_press_without_reaction_needs_verification(monkeypatch, tab):
    monkeypatch.setattr(runner, "run_harness", AsyncMock(
        return_value=ready(doubt=Doubt("press"), owner_pressed=True)))
    outcome = await apply(tab)
    assert outcome.status == "needs_verification" and not tab.page.is_closed()


async def test_facts_known_policy_and_arrived_reach_harness(monkeypatch, tab):
    from backend.applier.harness.form_model import Fact

    facts = [Fact('name', 'Full name', 'Robin Example')]
    monkeypatch.setattr(runner.answers, 'load_facts', AsyncMock(return_value=facts))
    monkeypatch.setattr(runner.answers, 'is_known', AsyncMock(return_value=True))
    captured = []

    async def harness(page, given):
        captured.append(given)
        assert await given.known('Name', [], facts[0], 'Robin Example')
        assert not given.may_type('https://other.invalid/form')
        given.arrived('https://other.invalid/form')
        assert given.may_type('https://other.invalid/form')
        return ready()

    monkeypatch.setattr(runner, 'run_harness', harness)
    await apply(tab)
    assert captured[0].facts == facts
    assert captured[0].pause(False) == 0
    runner.answers.is_known.assert_awaited_once()


@pytest.mark.parametrize('error', [False, True])
async def test_open_questions_saved_on_success_and_error(monkeypatch, tab, error):
    pending = dict(question='Availability?', options=[], kind='fact')
    partial = ready(open_questions=[pending, {**pending, 'settled': True}])
    save = AsyncMock()
    monkeypatch.setattr(runner.answers, 'save_open', save)
    monkeypatch.setattr(runner, 'run_harness', AsyncMock(
        return_value=partial,
        side_effect=HarnessBlocked('stopped', result=partial) if error else None))
    await apply(tab, job_id=42)
    assert save.await_args.args[1:] == (42, [pending])


async def test_not_ready_message_names_reasons(monkeypatch, tab):
    partial = ready(report=ReadyReport(False, ['Name'], ['Count'], ['City'], 0, False),
                    site_filled=['Work location: Remote'],
                    answers_used=[dict(question='Availability', value='Yes', new=True)])
    monkeypatch.setattr(runner, 'run_harness', AsyncMock(return_value=partial))
    outcome = await apply(tab)
    assert 'Review the open tab' not in outcome.message
    for text in ['Finish the form', 'nothing was filled', 'still open: Name', 'not valid: Count',
                 'changed after filling: City', 'CV not attached', 'Filled by the site',
                 'New answers to check']:
        assert text in outcome.message


async def test_real_policy_blocks_unknown_host(monkeypatch, tab):
    from backend.applier.site_policy import may_type_here

    monkeypatch.setattr(runner, 'may_type_here', may_type_here)
    await tab.page.context.route('https://jobs.example.com/**', lambda route: route.fulfill(
        content_type='text/html', body='<iframe src="https://other.invalid/form"></iframe>'))
    await tab.page.context.route('https://other.invalid/**', lambda route: route.fulfill(
        content_type='text/html', body='<label>Email<input></label>'))
    script(monkeypatch, step('TYPE_TEXT', 'Email'))
    outcome = await apply(tab, url=URL)
    assert outcome.status == 'awaiting_user_submission' and not tab.page.is_closed()
    # The owner is told what he can do today: no screen can allow a host.
    assert 'other.invalid' in outcome.message
    assert 'Fill this form yourself in the open tab' in outcome.message
    assert 'save its address as the application link' in outcome.message
    assert await tab.page.frames[1].locator('input').input_value() == ''


async def test_request_row_saved(monkeypatch, tab):
    from backend.models.assist import PrepareRequest

    async with AsyncSessionLocal() as db:
        job = Job(title='Engineer', company='Example', url=URL, dedup_hash='ready-request')
        db.add(job)
        await db.flush()
        match = JobMatch(job_id=job.id, score=1)
        db.add(match)
        await db.flush()
        request = PrepareRequest(job_match_id=match.id, apply_url=URL, host='jobs.example.com',
                                 status='filling')
        db.add(request)
        await db.commit()
        request_id = request.id
    answers = [dict(question='Availability', value='Yes', new=True),
               dict(question='First name', value='Mira', new=False)]
    partial = ready(report=ReadyReport(True, [], [], [], 1, None), model='scripted',
                    answers_used=answers, work_seconds=2.5)
    partial.steps = 3
    monkeypatch.setattr(runner, 'run_harness', AsyncMock(return_value=partial))
    await apply(tab, request_id=request_id)
    async with AsyncSessionLocal() as db:
        row = await db.get(PrepareRequest, request_id)
        assert row.status == 'ready' and row.model == 'scripted'
        assert row.steps == 3 and row.seconds == 2.5 and row.new_answers == answers
        assert row.finished_at and row.target_id


async def test_tab_and_refusal_are_saved_while_the_form_is_filled(monkeypatch, tab):
    """After a crash only the saved tab tells which filled form is still open."""
    from sqlalchemy import select

    from backend.models import Application, ApplicationEvent, PrepareRequest

    async with AsyncSessionLocal() as db:
        job = Job(title='Engineer', company='Example', url=URL, dedup_hash='early-tab')
        db.add(job)
        await db.flush()
        match = JobMatch(job_id=job.id, score=1)
        db.add(match)
        await db.flush()
        application = Application(job_match_id=match.id, method='assisted', status='pending')
        db.add(application)
        await db.flush()
        request = PrepareRequest(job_match_id=match.id, apply_url=URL, host='jobs.example.com',
                                 status='filling', application_id=application.id)
        db.add(request)
        await db.commit()

    async def harness(page, given):
        async with AsyncSessionLocal() as db:
            row = await db.get(PrepareRequest, request.id)
            assert row.status == 'filling' and row.target_id
        await given.notify('captcha', 'Captcha on jobs.example.com')
        return ready()

    monkeypatch.setattr(runner, 'run_harness', harness)
    await apply(tab, request_id=request.id)
    async with AsyncSessionLocal() as db:
        events = list(await db.scalars(select(ApplicationEvent)))
        assert [event.event_type for event in events] == ['site_blocked'] * 2
        assert events[0].application_id == application.id


@pytest.mark.parametrize('label', ["Je suis intéressé(e)", "Je suis intéressé", "I'm interested",
                                  "I’m interested", "I am interested", "Postuler à ce poste"])
async def test_interested_link_reaches_application(browser, label):
    context = await browser.new_context()
    page = await context.new_page()
    urls = []
    await context.route('**/*', lambda route: route.fulfill(
        content_type='text/html; charset=utf-8', body=(
        f'<a href="https://form.invalid/start">{label}</a>'
        if route.request.url.endswith('/posting')
        else '<label>Email<input type=email></label>')))
    try:
        await page.goto('https://posting.invalid/posting')
        await runner._follow_offsite_apply(page, urls.append)
        assert page.url == 'https://form.invalid/start' and urls == [page.url]
    finally:
        await context.close()


async def test_chain_auto_never_reviews_unready_form(monkeypatch, tab):
    use_model(monkeypatch)
    partial = ready(report=ReadyReport(False, ['Name'], [], [], 0, None))
    partial.submit_action = {'label': 'Send'}
    monkeypatch.setattr(runner, 'run_harness', AsyncMock(return_value=partial))
    review_form = AsyncMock(side_effect=AssertionError('unready form'))
    monkeypatch.setattr(runner, '_review', review_form)
    outcome = await apply(tab, mode='auto')
    assert outcome.status == 'awaiting_user_submission'
    review_form.assert_not_awaited()


async def test_unreadable_page_after_apply_click_keeps_the_doubt(browser, monkeypatch):
    context = await browser.new_context()
    page = await context.new_page()
    await context.route('**/*', lambda route: route.fulfill(
        content_type='text/html; charset=utf-8',
        body='<a href="https://form.invalid/start">Apply now</a>'))
    monkeypatch.setattr(runner, 'verify_page', AsyncMock(side_effect=RuntimeError('detached')))
    try:
        await page.goto('https://posting.invalid/posting')
        with pytest.raises(HarnessBlocked) as error:
            await runner._follow_offsite_apply(page)
        assert error.value.result.maybe_sent
    finally:
        await context.close()


async def test_redirect_alone_does_not_open_a_new_host(monkeypatch, tab):
    from backend.applier.site_policy import may_type_here

    monkeypatch.setattr(runner, 'may_type_here', may_type_here)
    await tab.page.context.route(URL, lambda route: route.fulfill(
        content_type='text/html',
        body='<script>location.replace("https://other.invalid/form")</script>'))
    await tab.page.context.route('https://other.invalid/**', lambda route: route.fulfill(
        content_type='text/html', body='<label>Email<input></label>'))
    monkeypatch.setattr(runner, '_follow_offsite_apply', AsyncMock())
    captured = []

    async def harness(page, given):
        captured.append(given)
        return ready()

    monkeypatch.setattr(runner, 'run_harness', harness)
    await apply(tab, url=URL)
    assert captured[0].may_type(URL) and not captured[0].may_type('https://other.invalid/form')


TWO_STEPS = """<main><p id=count>Step 1 of 4</p><form onsubmit="event.preventDefault();
    count.textContent='Step 2 of 4';fields.innerHTML='<h2>More</h2><label>City<input></label>'">
    <div id=fields><h2>You</h2><label>Name<input></label></div><button type=submit>Next</button>
    </form></main>"""


class StopsAfterNext:
    """Fills the first part, goes on, and then ends as the test wants."""

    model = 'scripted'

    def __init__(self, end):
        self.end = end
        self.inner = ScriptedModel([('TYPE_TEXT', 'Name', 'name'), ('CLICK', 'Next', 'none')])

    async def complete_json(self, text, schema, **kwargs):
        if len(self.inner.pages) == 2:
            raise self.end
        return await self.inner.complete_json(text, schema, **kwargs)


async def two_steps(monkeypatch, tab, end, **kwargs):
    from backend.applier.harness.form_model import Fact

    use_model(monkeypatch, StopsAfterNext(end))
    monkeypatch.setattr(runner.answers, 'load_facts', AsyncMock(
        return_value=[Fact('name', 'Full name', 'Robin Example')]))
    await tab.page.context.route('https://jobs.example.com/**', lambda route: route.fulfill(
        content_type='text/html', body=TWO_STEPS))
    outcome = await apply(tab, url=URL, **kwargs)
    assert await tab.page.locator('#count').inner_text() == 'Step 2 of 4'
    return outcome


async def test_stop_after_a_proven_submit_type_next_keeps_the_tab(monkeypatch, tab):
    outcome = await two_steps(monkeypatch, tab, TimeoutError('no answer'))
    assert not tab.page.is_closed()
    assert outcome.status == 'awaiting_user_submission'
    assert 'scripted: no answer' in outcome.message and 'Name' in outcome.message
    assert 'cannot be ruled out' not in outcome.message


@pytest.mark.parametrize('waiting,text', [
    ('', 'Reached the action limit'), ('captcha', 'Complete the CAPTCHA in the open tab'),
    ('permission', 'Fill this form yourself in the open tab'),
])
async def test_doubtful_stop_keeps_the_tab_and_says_why(monkeypatch, tab, waiting, text):
    partial = ready(doubt=Doubt("press"), waiting_for=waiting)
    monkeypatch.setattr(runner, 'run_harness', AsyncMock(
        side_effect=HarnessBlocked('Reached the action limit', result=partial)))
    outcome = await apply(tab)
    assert outcome.status == 'needs_verification' and not tab.page.is_closed()
    assert 'cannot be ruled out' in outcome.message and text in outcome.message


@pytest.mark.parametrize('filled', [True, False])
async def test_stopped_run_with_work_in_the_tab_is_the_owners(monkeypatch, tab, filled):
    partial = ready(open_questions=[dict(question='Availability?', settled=False)] if filled
                    else [])
    if filled:
        partial.typed['0:1'] = {'label': 'Name', 'value': 'Robin Example', 'source': 'name'}
    monkeypatch.setattr(runner, 'run_harness', AsyncMock(
        side_effect=HarnessBlocked('Reached the action limit', result=partial)))
    saved = AsyncMock()
    monkeypatch.setattr(runner, '_save_request', saved)
    outcome = await apply(tab)
    assert not tab.page.is_closed() and 'Reached the action limit' in outcome.message
    if filled:
        assert outcome.status == 'awaiting_user_submission'
        assert 'Filled: Name' in outcome.message and 'Availability?' in outcome.message
    else:
        assert outcome.status == 'failed' and 'Try again' in outcome.message


async def test_message_names_following_step_and_empty_optional_fields(monkeypatch, tab):
    report = ReadyReport(False, [], [], [], 2, None, 'Next', ['City'])
    monkeypatch.setattr(runner, 'run_harness', AsyncMock(return_value=ready(report=report)))
    message = (await apply(tab)).message
    assert 'more steps follow: "Next"' in message and 'Left empty (optional): City' in message
    assert 'submit manually' not in message


async def test_cancelled_run_does_not_leave_the_row_filling(monkeypatch, tab):
    started = asyncio.Event()
    saved = []

    async def harness(page, given):
        started.set()
        await asyncio.sleep(60)

    async def save(outcome, state):
        saved.append((state.wanted, outcome.status, outcome.message))

    monkeypatch.setattr(runner, 'run_harness', harness)
    monkeypatch.setattr(runner, '_save_request', save)
    task = asyncio.create_task(apply(tab, request_id=7))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert saved == [(7, 'failed', 'interrupted')]


async def test_interest_link_without_reaction_stays_in_doubt(browser):
    context = await browser.new_context()
    page = await context.new_page()
    await context.route('**/*', lambda route: route.fulfill(content_type='text/html', body='''
        <a href="https://form.invalid/start">I'm interested</a><script>
        document.addEventListener('click', e => { e.preventDefault(); window.sent = 1; })</script>'''))
    try:
        await page.goto('https://posting.invalid/posting')
        with pytest.raises(HarnessBlocked) as stopped:
            await runner._follow_offsite_apply(page)
        assert stopped.value.result.maybe_sent
    finally:
        await context.close()


@pytest.mark.parametrize('label', ['Candidature express', "J'envoie ma candidature"])
async def test_button_that_may_send_a_stored_profile_is_left_to_the_owner(monkeypatch, tab, label):

    use_model(monkeypatch, ScriptedModel([('CLICK', label, 'none')]))
    monkeypatch.setattr(agent, 'HANDOFF_TIMEOUT_S', 0.3)
    monkeypatch.setattr(agent, '_POLL_SECONDS', 0.05)
    await tab.page.context.route('https://jobs.example.com/**', lambda route: route.fulfill(
        content_type='text/html; charset=utf-8', body='<h1>Engineer</h1><p>Your profile</p>'
        f'<button type=button onclick="window.sent=1">{label}</button>'))
    outcome = await apply(tab, url=URL)
    assert not await tab.page.evaluate('window.sent || 0')
    assert outcome.status == 'awaiting_user_submission' and f'press "{label}"' in outcome.message
    assert 'nothing was sent' not in outcome.message.lower()


async def test_leftover_field_after_the_owners_press_needs_verification(monkeypatch, tab):
    from backend.applier.harness.form_model import Fact

    use_model(monkeypatch, ScriptedModel([('TYPE_TEXT', 'Name', 'name')]))
    monkeypatch.setattr(agent, '_POLL_SECONDS', 0.05)
    monkeypatch.setattr(runner.answers, 'load_facts', AsyncMock(
        return_value=[Fact('name', 'Full name', 'Robin Example')]))

    async def press(frame):
        await tab.page.get_by_role('button', name='Weiter').click()

    monkeypatch.setattr('backend.api.ws.manager.broadcast', press)
    await tab.page.context.route('https://jobs.example.com/**', lambda route: route.fulfill(
        content_type='text/html; charset=utf-8', body='<label>Sprache<select><option>Deutsch'
        '</option><option>English</option></select></label><main id=m><form id=f><label>Name<input>'
        '</label><button>Weiter</button></form></main><script>f.addEventListener("submit",e=>{'
        'e.preventDefault();m.innerHTML="<h1>Geschafft! Wir melden uns.</h1>"})</script>'))
    outcome = await apply(tab, url=URL)
    assert outcome.status == 'needs_verification' and not tab.page.is_closed()


async def test_the_phone_link_goes_to_the_alert_and_to_no_screen_event(monkeypatch, tab):
    from backend.api.ws import manager
    from backend.applier import handover
    from backend.browser import choices
    from backend.monitor.notify import notify_text

    choices.remember_phone_handover(True, "")
    monkeypatch.setattr(settings, "NTFY_URL", "https://ntfy.invalid/topic")
    links = []

    async def harness(page, given):
        phone = await given.open_phone(page, "captcha")
        links.append(phone.link)
        await given.notify("captcha", "Captcha on jobs.example.com")
        phone.end()
        await given.notify("captcha", "Captcha on jobs.example.com")
        return ready()

    monkeypatch.setattr(runner, "run_harness", harness)
    try:
        await apply(tab)
    finally:
        handover.end_all()
        choices.remember_phone_handover(False, "")
    token = links[0].split("#")[1]
    with_link, without = notify_text.await_args_list
    assert links[0] in with_link.args[1] and with_link.kwargs["click"] == links[0]
    assert token not in str(without) and without.kwargs["click"] == ""
    assert manager.broadcast.await_count == 2
    for sent in manager.broadcast.await_args_list:
        assert token not in sent.args[0].model_dump_json()


def _posting_data(*addresses, button="Apply on company website"):
    """A posting as LinkedIn has drawn it since late 2026: a button, the address in the data."""
    data = "".join(
        '<script>window.x = {"isOnsiteApply":false,"offsiteApplyUrl":' + json.dumps(address) + "}"
        "</script>" for address in addresses)
    return f'<button type="button" aria-label="{button}">Apply</button>{data}'


@pytest.mark.parametrize("posting, lands", [
    # The button has no address; the data of the page names it.
    (_posting_data("https://jobs.acme.io/apply/form"), "https://jobs.acme.io/apply/form"),
    (_posting_data("https://jobs.acme.io/apply/form", "https://jobs.acme.io/apply/form"),
     "https://jobs.acme.io/apply/form"),
    (_posting_data("https://www.linkedin.com/redir/redirect?url=https%3A%2F%2Fjobs.acme.io"
                   "%2Fapply%2Fform"), "https://jobs.acme.io/apply/form"),
    # Two addresses are two postings, and an address of LinkedIn or of no site leads nowhere.
    (_posting_data("https://jobs.acme.io/apply/form", "https://jobs.other.io/apply"), None),
    (_posting_data("https://www.linkedin.com/jobs/view/2/"), None),
    (_posting_data("javascript:alert(1)"), None),
    # Other ways to write LinkedIn's host, and an address with a parameter of its own.
    (_posting_data("https://lnkd.in/abc"), None),
    (_posting_data("https://www.linkedin.com./jobs/view/2/"), None),
    (_posting_data("https://www.linkedin.com\\jobs/view/2/"), None),
    (_posting_data("https://[bad"), None),
    (_posting_data("https://jobs.acme.io/apply?id=7&url=https%3A%2F%2Fwww.other.io%2Fb"),
     "https://jobs.acme.io/apply?id=7&url=https%3A%2F%2Fwww.other.io%2Fb"),
    # No button for the employer's site: applied already, closed, or not drawn yet.
    (_posting_data("https://jobs.acme.io/apply/form", button="Save"), None),
    # LinkedIn's own form: the address of the data is not followed.
    (_posting_data("https://jobs.acme.io/apply/form", button="Easy Apply to this job"), None),
])
async def test_linkedin_posting_names_the_employers_address_in_its_data(
        browser, monkeypatch, posting, lands):
    monkeypatch.setitem(settings.__dict__, "SIGNED_IN_SITES", ("linkedin",))
    monkeypatch.setattr(runner, "_LINKEDIN_LOOKS", 2)
    context = await browser.new_context()
    page = await context.new_page()

    async def serve(route):
        own = "linkedin.com/jobs" in route.request.url
        await route.fulfill(content_type="text/html", body=posting if own else (
            '<label>Email <input type="email" name="email"></label>'))

    await context.route("https://**/*", serve)
    await page.goto("https://www.linkedin.com/jobs/view/1/")
    seen = []
    await runner._follow_offsite_apply(page, seen.append)
    assert page.url == (lands or "https://www.linkedin.com/jobs/view/1/")
    assert seen == ([lands] if lands else [])
    await context.close()


@pytest.mark.parametrize("posting, closed", [
    ("<h1>Analyst</h1><p>No longer accepting applications</p>", True),
    # A way to apply is offered: the sentence is then of another part of the page.
    ("<h1>Analyst</h1><button>Easy Apply</button><p>No longer accepting applications</p>", False),
    (_posting_data("https://jobs.acme.io/apply/form")
     + "<p>No longer accepting applications</p>", False),
    ("<h1>Analyst</h1><p>Be among the first to apply</p>", False),
    ("<h1>Analyst</h1><p>Applied 2 days ago</p><p>No longer accepting applications</p>", False),
    ("<h1>Analyst</h1><ul><li><p>No longer accepting applications</p></li></ul>", False),
    ("<h1>Analyst</h1><button disabled>Wait</button><p>No longer accepting applications</p>",
     False),
    ("<h1>Analyst</h1><p>This position is closed to recruitment agencies.</p>", False),
    ("<input type='password'><p>No longer accepting applications</p>", False),
])
async def test_a_linkedin_posting_that_takes_no_applications_ends_the_run(
        browser, monkeypatch, posting, closed):
    monkeypatch.setitem(settings.__dict__, "SIGNED_IN_SITES", ("linkedin",))
    monkeypatch.setattr(runner, "_LINKEDIN_LOOKS", 2)
    context = await browser.new_context()
    page = await context.new_page()

    async def serve(route):
        own = "linkedin.com/jobs" in route.request.url
        await route.fulfill(content_type="text/html", body=posting if own else (
            '<label>Email <input type="email" name="email"></label>'))

    await context.route("https://**/*", serve)
    await page.goto("https://www.linkedin.com/jobs/view/1/")
    if closed:
        with pytest.raises(runner.PostingClosed) as stop:
            await runner._follow_offsite_apply(page)
        assert stop.value.sentence == "No longer accepting applications"
    else:
        await runner._follow_offsite_apply(page)
    await context.close()


async def test_an_employers_link_that_leads_back_to_linkedin_ends_the_run(browser, monkeypatch):
    """Its form would be that of another job."""
    monkeypatch.setitem(settings.__dict__, "SIGNED_IN_SITES", ("linkedin",))
    context = await browser.new_context()
    page = await context.new_page()

    async def serve(route):
        body = _posting_data("https://jobs.acme.io/go")
        await route.fulfill(content_type="text/html", body=body)

    await context.route("https://**/*", serve)
    await page.goto("https://www.linkedin.com/jobs/view/1/")
    real = page.goto

    async def landed(url, **options):  # as a redirect of the employer's site does
        assert url == "https://jobs.acme.io/go"
        return await real("https://www.linkedin.com/jobs/view/2/", **options)

    monkeypatch.setattr(page, "goto", landed)
    with pytest.raises(runner.HarnessBlocked, match="back to LinkedIn"):
        await runner._follow_offsite_apply(page)
    await context.close()


async def test_a_tab_that_disappears_during_the_look_counts_as_touched(tab, monkeypatch):
    await tab.page.set_content("<form><input aria-label=Name></form>")
    seen = await observe(tab.page)
    chain = SimpleNamespace(seen=seen, documents=[seen["frames"][0]["marker"][0]])
    result = SimpleNamespace(typed={}, chosen=[], uploads=[], open_questions=[],
                             interrupted=False, clicked=0, site_filled=[])
    assert await runner._untouched(tab.page, chain, result)
    result.clicked = 1
    assert not await runner._untouched(tab.page, chain, result)
    result.clicked = 0
    monkeypatch.setattr(runner, "fresh", AsyncMock(return_value=True))
    await tab.page.close()
    assert not await runner._untouched(tab.page, chain, result)


@pytest.mark.parametrize("found", [True, False])
async def test_only_a_job_that_a_search_found_is_handed_on(monkeypatch, tab, found):
    asked = AsyncMock(return_value=ready())
    monkeypatch.setattr(runner, "run_harness", asked)
    monkeypatch.setattr(runner, "_found_by_search", AsyncMock(return_value=found))
    monkeypatch.setattr(runner, "_follow_offsite_apply", AsyncMock(
        side_effect=lambda page, arrived, public: public("https://jobs.example/o")))
    await apply(tab)
    ask = asked.await_args.args[1].stranger
    assert ask.args == ("https://jobs.example/o",) if found else ask is None
