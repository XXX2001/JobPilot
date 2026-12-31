"""Harness integration, with local Chromium pages and no model/network calls."""

import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import pytest_asyncio
from playwright.async_api import TimeoutError as PlaywrightTimeoutError
from playwright.async_api import async_playwright
from pydantic import ValidationError

from backend.applier.assisted_apply import AssistedApplyStrategy
from backend.applier.auto_apply import AutoApplyStrategy
from backend.applier.engine import ApplicantInfo, ApplicationEngine, ApplyMode
from backend.applier.harness import agent, form_config, runner
from backend.applier.harness.agent import HarnessBlocked, HarnessResult
from backend.applier.harness.decide import Decision, DecisionError
from backend.applier.harness.snapshot import observe
from backend.applier.manual_apply import ApplicationResult
from backend.config import settings
from backend.database import AsyncSessionLocal
from backend.defaults import MAX_LEN_LOCATION
from backend.models.job import Job, JobMatch
from backend.models.user import UserProfile

FIXTURES = Path(__file__).parent / "fixtures/harness"
URL = "https://jobs.example.com/apply"
pytestmark = pytest.mark.asyncio(loop_scope="module")


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    @asynccontextmanager
    async def awake(reason):
        yield

    monkeypatch.setattr(runner, "stay_awake", awake)
    monkeypatch.setattr(runner, "human_pause", lambda changed: 0)
    monkeypatch.setattr("backend.llm.factory.make_llm_client", Mock(return_value=AsyncMock()))
    monkeypatch.setattr(runner, "make_llm_client", Mock(return_value=AsyncMock()))
    monkeypatch.setattr("backend.api.ws.manager.broadcast", AsyncMock())
    monkeypatch.setattr("backend.monitor.notify.notify_text", AsyncMock())
    monkeypatch.setattr(settings, "DECISION_MODEL_URL", "http://model.invalid/v1/systemone")
    monkeypatch.setattr(settings, "APPLY_TIER1_ENABLED", True)
    monkeypatch.setattr(settings, "jobpilot_auto_submit_enabled", True)
    monkeypatch.setattr(
        runner,
        "SystemOneClient",
        Mock(
            side_effect=lambda *a, **k: SimpleNamespace(
                model="scripted",
                post=AsyncMock(side_effect=AssertionError("Unexpected model call")),
                aclose=AsyncMock(),
            )
        ),
    )


@pytest_asyncio.fixture(scope="module")
async def browser():
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        yield browser
        await browser.close()


@pytest_asyncio.fixture(loop_scope="module")
async def tab(browser, monkeypatch):
    policy = runner.may_type_here
    monkeypatch.setattr(runner, "may_type_here", lambda url, **kwargs:
                        url.startswith("file:") or policy(url, **kwargs))
    context = await browser.new_context()
    page = await context.new_page()
    await context.route("http://**/*", lambda route: route.abort())
    await context.route("https://**/*", lambda route: route.abort())
    state = SimpleNamespace(page=page, attached=True, launches=[], clicks=[], closed=AsyncMock())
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


def applicant():
    return ApplicantInfo(
        full_name="Ada Lovelace",
        email="ada@example.com",
        phone="0123456789",
        location="Paris",
        linkedin_url="https://example.com/ada",
        additional_answers_json='{"country": "France"}',
    )


def ready(**kwargs):
    return HarnessResult("ready", None, {}, [], [], [], 0, **kwargs)


async def apply(tab, *, mode="assisted", fixture="greenhouse.html", **kwargs):
    async with asyncio.timeout(15):
        return await runner.harness_apply(
            mode=mode,
            apply_url=(FIXTURES / fixture).resolve().as_uri(),
            job_id=kwargs.pop("job_id", None),
            applicant=applicant(),
            cv_pdf=kwargs.pop("cv_pdf", None),
            letter_pdf=None,
            **kwargs,
        )


def script(monkeypatch, steps=None):
    steps = iter(
        steps
        or [
            ("TYPE_TEXT", label)
            for label in ("First Name", "Last Name", "Email", "Phone", "Location")
        ]
        + [("CLICK", "Submit Application")]
    )

    async def decide(client, snap, goal, history):
        operation, label = next(steps)
        if operation == "ERROR":
            raise HarnessBlocked("model unavailable")
        kind = {"TYPE_TEXT": "fill", "CLICK": "click"}.get(operation)
        action = next(
            (a for a in snap["actions"] if a["kind"] == kind and a["label"] == label), None
        )
        return Decision(operation, action, "application_form", 0.99, None, 0.99, 0.99, 0.99, 0)

    async def pick_slot(client, field, title, slots):
        return field["label"].lower().replace(" ", "_"), 0.99

    monkeypatch.setattr(agent, "decide", decide)
    monkeypatch.setattr(agent, "pick_slot", pick_slot)


def review(confirm, cancel=None, *, corrections=False):
    reviews, patches = [], {}

    def on_review(job_id, *, filled_fields, screenshot_b64):
        reviews.append(dict(filled_fields))
        patches.clear()
        if corrections and len(reviews) == 1:
            key = next(k for k, v in filled_fields.items() if v == "ada@example.com")
            assert len(key.split(":")) == 2
            patches[key] = "corrected@example.com"
        (cancel or confirm).set()
        return {"review_id": "review", "revision": len(reviews)}

    return on_review, lambda _: dict(patches), reviews


@pytest.mark.parametrize("url", [URL, "https://www.linkedin.com/jobs/view/123"])
async def test_assisted_runs_harness_first_and_returns_awaiting_user(monkeypatch, url):
    monkeypatch.setitem(settings.__dict__, "SIGNED_IN_SITES", ("linkedin",))
    expected = ApplicationResult(
        status="awaiting_user_submission", method="assisted", message="ready"
    )
    run = AsyncMock(return_value=expected)
    monkeypatch.setattr(runner, "harness_apply", run)
    strategy = AssistedApplyStrategy()
    strategy._form_filler.fill_only = AsyncMock()
    assert await strategy.apply(apply_url=url, job_id=42, linkedin_url="linkedin") == expected
    assert run.await_args.kwargs["job_id"] == 42
    assert run.await_args.kwargs["applicant"].linkedin_url == "linkedin"
    strategy._form_filler.fill_only.assert_not_awaited()


@pytest.mark.parametrize("strategy_cls", [AssistedApplyStrategy, AutoApplyStrategy])
async def test_harness_error_returns_reason_to_owner(monkeypatch, tab, strategy_cls):
    monkeypatch.setattr(
        runner,
        "run_harness",
        AsyncMock(side_effect=HarnessBlocked("stuck", result=ready(clicked=2))),
    )
    # Strategies require an HTTP URL; the fake opener still loads a local page.
    goto = tab.page.goto
    monkeypatch.setattr(
        tab.page, "goto", lambda *a, **k: goto((FIXTURES / "greenhouse.html").as_uri())
    )
    strategy = strategy_cls()
    strategy._form_filler = SimpleNamespace(
        fill_only=AsyncMock(), fill_and_submit=AsyncMock(return_value={"status": "confirmed"})
    )
    result = await strategy.apply(apply_url=URL, job_id=42)
    strategy._form_filler.fill_only.assert_not_awaited()
    strategy._form_filler.fill_and_submit.assert_not_awaited()
    assert result.status == "failed"
    assert "stopped before anything was sent" in result.message and "stuck" in result.message
    assert result.next_action_url == URL


@pytest.mark.parametrize("said, shown", [
    ("Page.goto: Timeout 20000ms exceeded.\nCall log:\n  - navigating", "The page did not open"),
    ("Locator.click: Target closed\nCall log:\n  - waiting", "Locator.click: Target closed"),
    ("stuck", "stuck"),
])
def test_reason_has_no_browser_log(said, shown):
    assert runner._plain(RuntimeError(said)).strip() == shown


@pytest.mark.parametrize("strategy_cls", [AssistedApplyStrategy, AutoApplyStrategy])
async def test_harness_disabled_without_url_keeps_old_path(monkeypatch, strategy_cls):
    monkeypatch.setattr(settings, "DECISION_MODEL_URL", "")
    run = AsyncMock()
    monkeypatch.setattr(runner, "harness_apply", run)
    strategy = strategy_cls()
    strategy._form_filler = SimpleNamespace(
        fill_only=AsyncMock(), fill_and_submit=AsyncMock(return_value={"status": "confirmed"})
    )
    await strategy.apply(apply_url=URL, job_id=42)
    run.assert_not_awaited()


@pytest.mark.parametrize("strategy_cls", [AssistedApplyStrategy, AutoApplyStrategy])
@pytest.mark.parametrize("failure", ["blocked", "password"])
async def test_signin_block_returns_owner_outcome_without_older_filler(
    monkeypatch, tab, strategy_cls, failure, caplog
):
    from playwright.async_api import Error as PlaywrightError
    from playwright.async_api import Locator

    from backend.applier.harness import accounts

    secret = "runner-account-secret-9842!"
    monkeypatch.setattr(settings, "NTFY_URL", "https://ntfy.invalid/topic")
    monkeypatch.setattr(accounts, "job_site_password", AsyncMock(return_value=secret))
    monkeypatch.setattr(accounts, "find_account", AsyncMock(return_value=object()))
    await tab.page.context.route(
        "https://jobs.example.com/**",
        lambda route: route.fulfill(
            body=(FIXTURES / "account_signin.html")
            .read_text()
            .replace("<title>Sign in</title>", f"<title>{secret}</title>"),
            content_type="text/html",
        ),
    )
    if failure == "password":
        monkeypatch.setattr(Locator, "fill", AsyncMock(side_effect=PlaywrightError(secret)))
        monkeypatch.setattr(agent, "HANDOFF_TIMEOUT_S", 0.02)
    else:
        script(monkeypatch, [("ERROR", None)])
    strategy = strategy_cls()
    strategy._form_filler = SimpleNamespace(fill_only=AsyncMock(), fill_and_submit=AsyncMock())
    result = await strategy.apply(apply_url=URL, job_id=42, email="ada@example.com")
    assert result.status == "awaiting_user_submission"
    assert "Sign-in needed on jobs.example.com" in result.message
    assert "Form pre-filled" not in result.message
    assert not tab.page.is_closed()
    strategy._form_filler.fill_only.assert_not_awaited()
    strategy._form_filler.fill_and_submit.assert_not_awaited()
    from backend.api.ws import manager
    from backend.monitor.notify import notify_text

    if failure == "password":
        manager.broadcast.assert_awaited_once()
        notify_text.assert_awaited_once()
    assert secret not in repr(result) + caplog.text
    assert secret not in repr(manager.broadcast.await_args_list)
    assert secret not in repr(notify_text.await_args_list)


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


async def test_auto_review_approval_clicks_submit_once_and_verifies(monkeypatch, tab):
    script(monkeypatch)
    confirm = asyncio.Event()
    on_review, patches, reviews = review(confirm)
    outcome = await apply(
        tab,
        mode="auto",
        job_id=42,
        confirm_event=confirm,
        on_review=on_review,
        on_get_patches=patches,
    )
    assert outcome.status == "confirmed"
    assert len(reviews) == 1 and tab.clicks == [1]
    assert "received.html" in tab.page.url
    assert tab.page.is_closed()
    tab.closed.assert_not_awaited()  # attached context belongs to the owner


async def test_auto_cancel_never_clicks(monkeypatch, tab):
    script(monkeypatch)
    confirm, cancel = asyncio.Event(), asyncio.Event()
    on_review, patches, reviews = review(confirm, cancel)
    outcome = await apply(
        tab,
        mode="auto",
        job_id=42,
        confirm_event=confirm,
        cancel_event=cancel,
        on_review=on_review,
        on_get_patches=patches,
    )
    assert outcome.status == "cancelled" and tab.clicks == [] and len(reviews) == 1


async def test_auto_correction_refills_by_harness_key(monkeypatch, tab):
    script(monkeypatch)
    confirm = asyncio.Event()
    on_review, patches, reviews = review(confirm, corrections=True)
    outcome = await apply(
        tab,
        mode="auto",
        job_id=42,
        confirm_event=confirm,
        on_review=on_review,
        on_get_patches=patches,
    )
    assert outcome.status == "confirmed" and tab.clicks == [1]
    assert len(reviews) == 2 and "corrected@example.com" in reviews[-1].values()


async def test_job_and_linkedin_reach_the_goal(monkeypatch, tab, tmp_path):
    cv = tmp_path / "base.tex"
    cv.write_text("Ada builds compilers.")
    async with AsyncSessionLocal() as db:
        job = Job(title="Compiler Engineer", company="Example", url=URL, dedup_hash="runner")
        db.add(job)
        await db.flush()
        match = JobMatch(job_id=job.id, score=90)
        db.add_all(
            [match, UserProfile(full_name="Ada", email="ada@example.com", base_cv_path=str(cv))]
        )
        await db.commit()
        match_id = match.id
    captured = {}
    llm = AsyncMock()
    llm.generate_text.return_value = "Answer"
    monkeypatch.setattr(runner, "make_llm_client", lambda: llm)

    async def run(page, **kwargs):
        captured.update(kwargs)
        assert await kwargs["writer"]({"label": "Pourquoi?", "page_text": "x" * 2000}) == "Answer"
        return ready()

    monkeypatch.setattr(runner, "run_harness", run)
    await apply(tab, job_id=match_id)
    assert "Compiler Engineer at Example" in captured["goal"]
    assert "LinkedIn https://example.com/ada" in captured["goal"]
    assert any(value == "France" for _, value in captured["slots"].values())
    prompt = llm.generate_text.await_args.args[0]
    for text in (
        "Ada builds compilers.",
        "Compiler Engineer",
        "Example",
        "Pourquoi?",
        "France",
        "language of the question",
        "1,000",
        "exactly NONE",
        "eligibility",
        "salary",
        "notice period",
        "visa",
        "dates",
    ):
        assert text in prompt
    assert "x" * 1501 not in prompt


async def test_no_writing_model_passes_none(monkeypatch, tab):
    monkeypatch.setattr(runner, "make_llm_client", Mock(side_effect=ValueError("no writing model")))
    run = AsyncMock(return_value=ready())
    monkeypatch.setattr(runner, "run_harness", run)
    await apply(tab)
    assert run.await_args.kwargs["writer"] is None


@pytest.mark.parametrize("kind", ["login", "captcha", "advance"])
async def test_handoff_broadcasts_matching_frame_and_ntfy(monkeypatch, tab, kind):
    from backend.api.ws import manager
    from backend.monitor import notify

    monkeypatch.setattr(settings, "NTFY_URL", "https://ntfy.invalid/topic")

    async def run(page, **kwargs):
        await kwargs["notify"](kind, f"{kind} on jobs.example.com")
        return ready()

    monkeypatch.setattr(runner, "run_harness", run)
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


async def test_error_after_submitting_advance_does_not_fall_back(monkeypatch, tab):
    script(
        monkeypatch,
        [("TYPE_TEXT", "Full Name"), ("TYPE_TEXT", "Email"), ("CLICK", "Next"), ("ERROR", None)],
    )
    outcome = await apply(tab, fixture="easy_apply.html")
    assert outcome.status == "needs_verification" and tab.clicks == []


async def test_auto_no_submit_node_leaves_tab_for_owner(monkeypatch, tab):
    script(monkeypatch, [("DONE", None)])
    outcome = await apply(tab, mode="auto", fixture="aria_dropdown.html")
    assert outcome.status == "awaiting_user_submission" and not tab.page.is_closed()


async def test_already_received_is_needs_verification(monkeypatch, tab):
    result = ready()
    result.stop = "already_received"
    monkeypatch.setattr(runner, "run_harness", AsyncMock(return_value=result))
    outcome = await apply(tab)
    assert outcome.status == "needs_verification"
    assert "page already shows a confirmation" in outcome.evidence


async def test_engine_threads_job_and_linkedin_to_assisted(monkeypatch):
    engine = ApplicationEngine()
    engine._assisted.apply = AsyncMock(
        return_value=ApplicationResult(status="awaiting_user_submission", method="assisted")
    )
    ctx = SimpleNamespace(
        job_match_id=42,
        apply_url=URL,
        confirm_event=None,
        cancel_event=None,
        extras={
            "mode": ApplyMode.ASSISTED,
            "applicant": applicant(),
            "cv_pdf": None,
            "letter_pdf": None,
        },
    )
    await engine._dispatch(ctx)
    kwargs = engine._assisted.apply.await_args.kwargs
    assert kwargs["job_id"] == 42 and kwargs["linkedin_url"] == "https://example.com/ada"


@pytest.mark.parametrize("change", ["value", "field", "submit", "document", "invalid"])
async def test_auto_changed_review_cannot_submit(monkeypatch, tab, tmp_path, change):
    script(monkeypatch)
    confirm, cancel = asyncio.Event(), asyncio.Event()
    cv = tmp_path / "cv.pdf"
    cv.write_bytes(b"%PDF fixture")
    reviews = []

    async def change_page():
        if change == "value":
            await tab.page.fill("#email", "changed@example.com")
        elif change == "field":
            await tab.page.evaluate("replaceFirstName()")
        elif change == "submit":
            await tab.page.evaluate(
                "document.querySelector('#submit').replaceWith("
                "document.querySelector('#submit').cloneNode(true))"
            )
        elif change == "invalid":
            await tab.page.fill("#email", "invalid")
        else:
            cv.write_bytes(b"%PDF changed")
        confirm.set()

    def on_review(job_id, **kwargs):
        reviews.append(kwargs["filled_fields"])
        if len(reviews) == 1:
            asyncio.create_task(change_page())
        else:
            cancel.set()

    # The real loop observes the upload as a separate step.
    script(
        monkeypatch,
        [("WAIT", None)]
        + [
            ("TYPE_TEXT", label)
            for label in ("First Name", "Last Name", "Email", "Phone", "Location")
        ]
        + [("CLICK", "Submit Application")],
    )
    outcome = await apply(
        tab,
        mode="auto",
        job_id=42,
        cv_pdf=cv,
        confirm_event=confirm,
        cancel_event=cancel,
        on_review=on_review,
    )
    assert outcome.status in {"cancelled", "failed", "awaiting_user_submission"}
    assert tab.clicks == []
    if change == "value":
        assert "changed@example.com" in reviews[-1].values()


@pytest.mark.parametrize("destination", ["another_form", "frame_confirmation", "error"])
async def test_auto_post_click_outcomes_are_final(monkeypatch, tab, destination):
    script(monkeypatch)
    confirm = asyncio.Event()

    async def change_destination():
        await tab.page.evaluate(
            """destination => {
            document.querySelector('form').addEventListener('submit', event => {
                event.preventDefault();
                if (destination === 'frame_confirmation') {
                    document.body.innerHTML = '<iframe srcdoc="<p>Receipt fixture</p>"></iframe>';
                } else document.querySelector('h1').textContent = 'Another form step';
            });
        }""",
            destination,
        )
        confirm.set()

    def on_review(job_id, **kwargs):
        asyncio.create_task(change_destination())

    if destination == "frame_confirmation":
        # A model that calls this page a receipt confirms nothing: only code that reads a
        # confirmation on the page does.
        asked = AsyncMock(return_value=("application_received", 0.99))
        monkeypatch.setattr("backend.applier.harness.decide.classify_page", asked)
    elif destination == "error":
        monkeypatch.setattr(runner, "verify_page", AsyncMock(side_effect=RuntimeError("lost page")))
    outcome = await apply(tab, mode="auto", job_id=42, confirm_event=confirm, on_review=on_review)
    assert outcome.status == "needs_verification" and tab.clicks == [1]
    if destination == "frame_confirmation":
        asked.assert_not_awaited()


async def test_transport_error_tells_the_owner_why(monkeypatch, tab):
    # Exercise the real client adapter and real loop: no HTTP request is made.
    monkeypatch.setattr(
        runner,
        "SystemOneClient",
        Mock(
            return_value=SimpleNamespace(
                model="scripted",
                post=AsyncMock(side_effect=DecisionError("server down")),
                aclose=AsyncMock(),
            )
        ),
    )
    outcome = await apply(tab)
    assert outcome.status == "failed" and "server down" in outcome.message
    assert not tab.page.is_closed()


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
        outcome = await runner.harness_apply(
            mode="assisted", apply_url="https://short.example/a", job_id=None,
            applicant=applicant(), cv_pdf=None, letter_pdf=None)
    asked.assert_not_awaited()
    assert outcome.status == "failed" and "stopped before" not in outcome.message
    assert ("LinkedIn" if hop == "first" else "Indeed") in outcome.message


@pytest.mark.parametrize("gone,raised,status", [
    (True, False, "needs_verification"), (False, False, "awaiting_user_submission"),
    (False, True, "needs_verification"),
])
async def test_a_step_that_may_have_sent_is_verified(monkeypatch, tab, gone, raised, status):
    result = ready(maybe_sent=True, form_gone=gone)
    monkeypatch.setattr(runner, "run_harness", AsyncMock(
        side_effect=HarnessBlocked("may have sent", result=result) if raised else None,
        return_value=result))
    outcome = await apply(tab)
    assert outcome.status == status and not tab.page.is_closed()


@pytest.mark.parametrize("maybe,status", [
    (False, "awaiting_user_submission"), (True, "needs_verification")])
async def test_dialog_left_open_is_reported_and_kept(monkeypatch, tab, maybe, status):
    monkeypatch.setattr(runner, "run_harness", AsyncMock(return_value=ready(maybe_sent=maybe)))
    monkeypatch.setattr(runner, "dialog_left_open", AsyncMock(return_value=True))
    outcome = await apply(tab)
    assert outcome.status == status and "dialog box" in outcome.message
    assert not tab.page.is_closed()


async def test_error_without_click_history_never_falls_back(monkeypatch, tab):
    monkeypatch.setattr(
        runner, "run_harness", AsyncMock(side_effect=DecisionError("invalid response"))
    )
    outcome = await apply(tab)
    assert outcome.status == "needs_verification"


async def test_writer_without_cv_uses_empty_cv_text(monkeypatch, tab):
    llm = AsyncMock()
    llm.generate_text.return_value = ""
    monkeypatch.setattr(runner, "make_llm_client", lambda: llm)
    # Other tests may leave a profile with a CV in the shared test DB.
    monkeypatch.setattr(runner, "_job_context", AsyncMock(return_value=("", "", "")))

    async def run(page, **kwargs):
        assert await kwargs["writer"]({"label": "Visa?"}) == ""
        return ready()

    monkeypatch.setattr(runner, "run_harness", run)
    await apply(tab)
    assert "CV:\n\nProfile:" in llm.generate_text.await_args.args[0]


async def test_auto_feature_gate_keeps_tab_open_without_click(monkeypatch, tab):
    script(monkeypatch)
    monkeypatch.setattr(settings, "jobpilot_auto_submit_enabled", False)
    outcome = await apply(tab, mode="auto")
    assert outcome.status == "awaiting_user_submission" and not tab.page.is_closed()
    assert tab.clicks == []


async def test_cross_origin_review_fields_are_read_only(monkeypatch, tab):
    from backend.api.ws import manager

    host = (
        (FIXTURES / "iframe_host.html")
        .read_text()
        .replace('src="iframe_form.html"', 'src="https://example.lever.co/iframe_form.html"')
    )
    await tab.page.route(URL, lambda route: route.fulfill(body=host, content_type="text/html"))
    await tab.page.route(
        "https://example.lever.co/iframe_form.html",
        lambda route: route.fulfill(
            body=(FIXTURES / "iframe_form.html").read_text(), content_type="text/html"
        ),
    )
    script(
        monkeypatch,
        [("TYPE_TEXT", "First Name"), ("TYPE_TEXT", "Email"), ("CLICK", "Submit Application")],
    )
    confirm, cancel = asyncio.Event(), asyncio.Event()
    reviews, patches = [], {}

    def on_review(job_id, **kwargs):
        fields = kwargs["filled_fields"]
        reviews.append(dict(fields))
        if len(reviews) == 1:
            key = next(k for k, v in fields.items() if v == "ada@example.com")
            assert key.startswith("1:")
            patches[key] = "should-not-be-typed@example.com"
            confirm.set()
        else:
            cancel.set()

    async with asyncio.timeout(15):
        outcome = await runner.harness_apply(
            mode="auto",
            apply_url=URL,
            job_id=42,
            applicant=applicant(),
            cv_pdf=None,
            letter_pdf=None,
            confirm_event=confirm,
            cancel_event=cancel,
            on_review=on_review,
            on_get_patches=lambda _: patches,
        )
    assert outcome.status == "cancelled" and len(reviews) == 2
    assert "ada@example.com" in reviews[-1].values()
    assert "should-not-be-typed@example.com" not in reviews[-1].values()
    notes = " ".join(call.args[0].note for call in manager.broadcast.await_args_list)
    assert "read-only" in notes and "could not be applied" in notes


@pytest.mark.parametrize(
    "response",
    [
        "NONE",
        "  none\n",
        "",
        '""',
        "''",
        "I don't have the required visa details.",
        "I do not have that information.",
        "I cannot answer from the supplied profile.",
        "Je ne dispose pas de ces informations.",
        "As an AI, I cannot determine eligibility.",
        "  i CANNOT determine eligibility.\n",
        TimeoutError("writer timed out"),
        RuntimeError("writer CLI failed"),
    ],
)
async def test_writer_leaves_unknown_answers_for_owner_and_continues(
    monkeypatch, tab, caplog, response
):
    llm = AsyncMock()
    llm.generate_text.side_effect = [response, "I build compilers."]
    monkeypatch.setattr(runner, "make_llm_client", lambda: llm)
    goto = tab.page.goto

    async def load_form(*args, **kwargs):
        await goto(*args, **kwargs)
        await tab.page.evaluate("""() => {
            document.querySelector('form').insertAdjacentHTML('afterbegin',
                '<label>Visa <textarea id="visa"></textarea></label>' +
                '<label>Motivation <textarea id="motivation"></textarea></label>');
        }""")

    monkeypatch.setattr(tab.page, "goto", load_form)
    script(
        monkeypatch,
        [
            ("TYPE_TEXT", "Visa"),
            ("TYPE_TEXT", "Motivation"),
            ("TYPE_TEXT", "First Name"),
            ("DONE", None),
        ],
    )

    async def pick_slot(client, field, title, slots):
        return ("first_name" if field["label"] == "First Name" else "needs_written_answer"), 0.99

    monkeypatch.setattr(agent, "pick_slot", pick_slot)
    outcome = await apply(tab)
    assert outcome.status == "awaiting_user_submission"
    assert await tab.page.input_value("#visa") == ""
    assert await tab.page.input_value("#motivation") == "I build compilers."
    assert await tab.page.input_value("#first_name") == "Ada"
    assert "Left for you: Visa." in outcome.message
    assert "Generated answers: Motivation." in outcome.message
    if isinstance(response, Exception):
        assert "Visa" in caplog.text and str(response) in caplog.text


@pytest.mark.parametrize("wait_times_out", [False, True])
async def test_auto_waits_for_networkidle_before_verification(monkeypatch, tab, wait_times_out):
    script(monkeypatch)
    events = []
    click, load = runner.act, tab.page.wait_for_load_state

    async def submit(*args, **kwargs):
        await click(*args, **kwargs)
        events.append("click")

    async def wait(state, **kwargs):
        if state != "networkidle":
            return await load(state, **kwargs)
        assert kwargs == {"timeout": 10_000}
        events.append("wait")
        if wait_times_out:
            raise PlaywrightTimeoutError("still loading")

    async def verify(*args, **kwargs):
        events.append("verify")
        return SimpleNamespace(outcome="confirmed", evidence="received")

    monkeypatch.setattr(runner, "act", submit)
    monkeypatch.setattr(tab.page, "wait_for_load_state", wait)
    monkeypatch.setattr(runner, "verify_page", verify)
    confirm = asyncio.Event()
    on_review, _, _ = review(confirm)
    outcome = await apply(tab, mode="auto", job_id=42, confirm_event=confirm, on_review=on_review)
    assert outcome.status == "confirmed", outcome.evidence
    assert events == ["click", "wait", "verify"]
    assert tab.clicks == [1]


async def test_auto_verification_reads_page_text_immediately_before_click(monkeypatch, tab):
    from backend.applier import verification

    script(monkeypatch)
    events, captured = [], {}
    click, observe = runner.act, runner.observe
    read_text = verification.page_text

    async def snapshot(page):
        events.append("snapshot")
        snap = await observe(page)
        snap["text"] = "A shortened harness snapshot"
        return snap

    async def baseline(page):
        events.append("baseline")
        captured["text"] = await read_text(page)
        return captured["text"]

    async def submit(*args, **kwargs):
        events.append("click")
        return await click(*args, **kwargs)

    async def verify(page, *, before_url, before_text):
        events.append("verify")
        assert before_text == captured["text"]
        assert "Apply for Software Engineer" in before_text
        assert before_url.endswith("greenhouse.html")
        return SimpleNamespace(outcome="confirmed", evidence="received")

    monkeypatch.setattr(runner, "observe", snapshot)
    monkeypatch.setattr(verification, "page_text", baseline)
    monkeypatch.setattr(runner, "act", submit)
    monkeypatch.setattr(runner, "verify_page", verify)
    confirm = asyncio.Event()
    on_review, _, _ = review(confirm)
    outcome = await apply(tab, mode="auto", job_id=42, confirm_event=confirm, on_review=on_review)
    assert outcome.status == "confirmed"
    assert events[-3:] == ["baseline", "click", "verify"]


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
    assert await runner._invalid_fields({"_frame_refs": tab.page.frames}) is invalid


async def test_detached_frame_during_review_is_unreadable_and_not_submitted(monkeypatch, tab):
    from backend.api.ws import manager

    await tab.page.set_content("""
        <form><button id="submit" type="submit">Submit Application</button></form>
        <iframe srcdoc='<form><label>Name <input value="Ada"></label></form>'></iframe>
    """)
    await tab.page.frame_locator("iframe").locator("input").wait_for()
    snap = await runner.observe(tab.page)
    result = ready()
    result.submit_action = next(a for a in snap["actions"] if a["kind"] == "click")
    observe, observations = runner.observe, 0

    async def detach_after_approval(page):
        nonlocal observations
        current = await observe(page)
        observations += 1
        if observations == 3:
            await page.locator("iframe").evaluate("e => e.remove()")
        return current

    monkeypatch.setattr(runner, "observe", detach_after_approval)
    submit = AsyncMock()
    monkeypatch.setattr(runner, "_submit", submit)
    confirm = asyncio.Event()
    on_review, _, _ = review(confirm)
    status, evidence = await runner._review(
        tab.page,
        result,
        job_id=42,
        documents=[],
        confirm_event=confirm,
        cancel_event=None,
        on_review=on_review,
        on_get_patches=None,
    )
    assert status == "awaiting_user_submission"
    assert "no longer readable" in evidence
    submit.assert_not_awaited()
    last_review = manager.broadcast.await_args.args[0]
    assert "no longer readable" in last_review.note
    assert not any(key.startswith("1:") for key in last_review.filled_fields)


async def test_applicant_linkedin_url_has_profile_length_bound():
    assert ApplicantInfo().linkedin_url == ""
    assert ApplicantInfo(linkedin_url="x" * MAX_LEN_LOCATION).linkedin_url == "x" * MAX_LEN_LOCATION
    with pytest.raises(ValidationError) as exc:
        ApplicantInfo(linkedin_url="x" * (MAX_LEN_LOCATION + 1))
    assert exc.value.errors()[0]["loc"] == ("linkedin_url",)
    assert exc.value.errors()[0]["type"] == "string_too_long"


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


@pytest.mark.parametrize("strategy_cls", [AssistedApplyStrategy, AutoApplyStrategy])
@pytest.mark.parametrize("failure", ["after_navigation", "during_click"])
async def test_account_submit_evidence_prevents_fallback(monkeypatch, tab, strategy_cls, failure):
    from backend.applier.harness import accounts

    monkeypatch.setattr(
        accounts, "job_site_password", AsyncMock(return_value="account-secret-987!")
    )
    monkeypatch.setattr(accounts, "find_account", AsyncMock(return_value=object()))
    monkeypatch.setattr(accounts, "record_account", AsyncMock())

    async def serve(route):
        body = (
            (FIXTURES / "account_signin.html").read_text()
            if route.request.url == URL
            else "<label>Motivation<textarea></textarea></label>"
        )
        await route.fulfill(body=body, content_type="text/html")

    await tab.page.context.route("https://jobs.example.com/**", serve)
    script(monkeypatch, [("TYPE_TEXT", "Email"), ("CLICK", "Connexion"), ("ERROR", None)])
    if failure == "during_click":
        act = agent.act

        async def failing_act(page, snap, action, text=None, **how):
            await act(page, snap, action, text, **how)
            if action["kind"] == "click":
                raise RuntimeError("settling failed")

        monkeypatch.setattr(agent, "act", failing_act)
    strategy = strategy_cls()
    strategy._form_filler = SimpleNamespace(fill_only=AsyncMock(), fill_and_submit=AsyncMock())
    result = await strategy.apply(apply_url=URL, job_id=None, email="ada@example.com")
    assert result.status == "needs_verification"
    strategy._form_filler.fill_only.assert_not_awaited()
    strategy._form_filler.fill_and_submit.assert_not_awaited()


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
    script(monkeypatch, [("TYPE_TEXT", "Email"), ("CLICK", "Sign in"), ("CLICK", "Postuler")])
    result = await runner.harness_apply(
        mode="assisted",
        apply_url=URL,
        job_id=None,
        applicant=applicant(),
        cv_pdf=None,
        letter_pdf=None,
    )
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
    script(monkeypatch, [("TYPE_TEXT", "Email"), ("CLICK", "Valider")])
    outcome = await runner.harness_apply(
        mode="auto",
        apply_url=URL,
        job_id=None,
        applicant=applicant(),
        cv_pdf=None,
        letter_pdf=None,
    )
    assert outcome.status == "awaiting_user_submission"
    assert "Sign-in needed on jobs.example.com" in outcome.message
    assert tab.page.url == URL and not tab.page.is_closed()
    accounts.record_account.assert_not_awaited()


@pytest.mark.parametrize("failure", ["covered", "hidden", "always_covered", "observe", "mouse"])
async def test_submit_failure_only_retries_after_a_new_review(tab, monkeypatch, failure):
    from playwright.async_api import Error as PlaywrightError

    from backend.api.ws import manager
    from backend.applier.harness.snapshot import StalePage

    page = tab.page
    await page.set_viewport_size({"width": 1120, "height": 780})
    await page.set_content('''<form onsubmit="event.preventDefault();window.sent++">
        <label>Email<input value="candidate@example.com"></label>
        <button>Submit application</button></form>
        <div id="cover" hidden style="position:fixed;inset:0;background:white;z-index:10"></div>
        <script>window.sent=0</script>''')
    snap = await runner.observe(page)
    result = ready()
    result.submit_action = next(a for a in snap["actions"] if a["label"] == "Submit application")
    confirm = asyncio.Event()
    reviews, approvals = [], []

    async def approve():
        if failure == "covered" and len(reviews) == 2:
            assert await page.evaluate("window.sent") == 0
            await page.locator("#cover").evaluate("e => e.hidden=true")
        confirm.set()

    def on_review(job_id, *, filled_fields, screenshot_b64):
        assert not confirm.is_set()
        reviews.append(dict(filled_fields))
        approvals.append(asyncio.create_task(approve()))
        return {"review_id": "review", "revision": len(reviews)}

    real_act, real_observe = runner.act, runner.observe
    attempts = 0

    async def click(page, snap, action):
        nonlocal attempts
        attempts += 1
        assert len(reviews) == attempts
        if failure == "always_covered" or (attempts == 1 and failure in {"covered", "hidden"}):
            await page.evaluate("""hidden => {
                if (hidden) document.querySelector('button').hidden=true;
                else document.querySelector('#cover').hidden=false;
            }""", failure == "hidden")
        try:
            return await real_act(page, snap, action)
        finally:
            if failure == "hidden":
                assert await page.evaluate("window.sent") == (attempts > 1)
                await page.evaluate("""() => {
                    document.querySelector('button').hidden=false;
                    document.querySelector('#cover').hidden=true;
                }""")

    async def observe(page):
        if failure == "observe" and await page.evaluate("window.sent"):
            raise StalePage("Observation failed after the click")
        return await real_observe(page)

    mouse = AsyncMock(side_effect=PlaywrightError("Mouse dispatch failed"))
    if failure == "mouse":
        monkeypatch.setattr(page.mouse, "click", mouse)
    monkeypatch.setattr(runner, "act", click)
    monkeypatch.setattr(runner, "observe", observe)
    monkeypatch.setattr(runner, "_MAX_REVIEW_ROUNDS", 2)
    monkeypatch.setattr(page, "wait_for_load_state", AsyncMock())
    monkeypatch.setattr(runner, "verify_page", AsyncMock(return_value=SimpleNamespace(
        outcome="unknown", evidence="No receipt"
    )))
    status, message = await runner._review(
        page, result, job_id=42, documents=[], confirm_event=confirm, cancel_event=None,
        on_review=on_review, on_get_patches=None,
    )
    await asyncio.gather(*approvals)
    retry = failure in {"covered", "hidden", "always_covered"}
    assert len(reviews) == (2 if retry else 1)
    # A button that is still covered is no longer listed, so the second approval clicks nothing.
    assert attempts == (1 if failure == "always_covered" else len(reviews))
    assert await page.evaluate("window.sent") == (failure not in {"always_covered", "mouse"})
    expected = "awaiting_user_submission" if failure == "always_covered" else "needs_verification"
    assert status == expected
    if retry:
        assert "nothing was sent" in manager.broadcast.await_args.args[0].note
    if failure == "always_covered":
        assert "nothing was sent" in message and not page.is_closed()
    if failure == "mouse":
        mouse.assert_awaited_once()


@pytest.mark.parametrize("change,expected", [
    ("receipt", "confirmed"), ("removed", "needs_verification"),
    ("reset", "needs_verification"), ("sending", "needs_verification"),
    ("disabled", "needs_verification"), ("url", "needs_verification"),
])
async def test_form_sent_by_someone_else_before_the_click_is_not_called_unsent(
    tab, monkeypatch, change, expected
):
    """The owner clicks submit in the visible tab between the approval and JobPilot's click."""
    page = tab.page
    await page.route("https://example.com/form", lambda route: route.fulfill(
        content_type="text/html", body='''<form onsubmit="event.preventDefault()">
        <label>Email<input value="candidate@example.com"></label>
        <button>Submit application</button></form>'''))
    await page.goto("https://example.com/form")
    snap = await runner.observe(page)
    result = ready()
    result.submit_action = next(a for a in snap["actions"] if a["label"] == "Submit application")
    confirm = asyncio.Event()
    reviews = []
    real_act = runner.act

    def on_review(job_id, *, filled_fields, screenshot_b64):
        reviews.append(filled_fields)
        asyncio.get_running_loop().call_soon(confirm.set)
        return {"review_id": "review", "revision": len(reviews)}

    async def click(page, snap, action):
        await page.evaluate("""change => {
            const form=document.querySelector('form'), button=document.querySelector('button');
            const note=document.createElement('p');
            note.textContent='Please wait';
            document.body.append(note);
            if (change==='receipt') form.outerHTML='Thank you for applying';
            if (change==='removed') form.remove();
            if (change==='reset') document.querySelector('input').value='';
            if (change==='sending') button.textContent='Sending...';
            if (change==='disabled') button.disabled=true;
            if (change==='url') history.pushState(null,'','/done');
        }""", change)
        return await real_act(page, snap, action)

    monkeypatch.setattr(runner, "act", click)
    status, _ = await runner._review(
        page, result, job_id=42, documents=[], confirm_event=confirm, cancel_event=None,
        on_review=on_review, on_get_patches=None,
    )
    assert status == {"confirmed": runner.RESULT_CONFIRMED}.get(expected, expected)
    assert len(reviews) == 1


@pytest.mark.parametrize("strategy_cls", [AssistedApplyStrategy, AutoApplyStrategy])
@pytest.mark.parametrize("failure", ["during_wait", "after_change"])
async def test_owner_advance_error_never_falls_back(monkeypatch, tab, strategy_cls, failure):
    await tab.page.context.route(
        URL,
        lambda route: route.fulfill(
            content_type="text/html",
            body='''<label>Email<input></label><button type=button onclick="
                document.body.innerHTML='<label>Phone<input></label>'">Next</button>''',
        ),
    )
    script(monkeypatch, [("CLICK", "Next"), ("ERROR", None)])
    real_run = runner.run_harness
    messages = []

    async def owner(kind, message):
        messages.append((kind, message))
        await tab.page.locator("button").click()
        if failure == "during_wait":
            raise RuntimeError("Owner page became unreadable")

    async def run(page, **kwargs):
        return await real_run(page, **{**kwargs, "notify": owner})

    monkeypatch.setattr(runner, "run_harness", run)
    monkeypatch.setattr(agent, "_POLL_SECONDS", 0.01)
    monkeypatch.setattr(agent, "HANDOFF_TIMEOUT_S", 0.5)
    strategy = strategy_cls()
    strategy._form_filler = SimpleNamespace(fill_only=AsyncMock(), fill_and_submit=AsyncMock())
    result = await strategy.apply(apply_url=URL, job_id=None, email="ada@example.com")
    assert result.status == "needs_verification"
    assert messages == [("advance", 'Press "Next" on jobs.example.com in the open tab; '
                         'JobPilot continues after it')]
    strategy._form_filler.fill_only.assert_not_awaited()
    strategy._form_filler.fill_and_submit.assert_not_awaited()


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
        return_value=ready(clicked_submit=True, owner_pressed=True)))
    outcome = await apply(tab)
    assert outcome.status == "needs_verification" and not tab.page.is_closed()


@pytest.mark.parametrize('mode', ['local', 'auto'])
async def test_wrong_model_name_stops_before_the_form(monkeypatch, mode):
    from backend.applier.harness.form_config import FormModelConfig

    local = SimpleNamespace(model='chosen', served_models=AsyncMock(return_value=['other']),
                            _client=SimpleNamespace(close=AsyncMock()))
    remote = SimpleNamespace(model='sonnet')
    monkeypatch.setattr(runner, 'load_form_config', AsyncMock(
        return_value=FormModelConfig(mode, '', 'chosen', False)))
    monkeypatch.setattr(form_config, 'form_models', lambda config: [local, remote] if mode == 'auto'
                        else [local])
    body = AsyncMock(return_value=ApplicationResult(status='failed', method='assisted',
                                                   message='Stopped at browser boundary'))
    monkeypatch.setattr(runner, '_harness_apply', body)
    result = await runner.harness_apply(mode='assisted', apply_url=URL, job_id=None,
                                       applicant=applicant(), cv_pdf=None, letter_pdf=None)
    if mode == 'local':
        body.assert_not_awaited()
        assert result.status == 'failed' and 'not offered' in result.message
        assert 'choose Automatic' in result.message
    else:
        assert body.await_args.kwargs['models'] == [remote]
        assert 'local model was not used' in result.message.lower()
    local._client.close.assert_awaited_once()


async def test_auto_with_an_address_that_may_not_get_a_form_goes_on_with_claude(monkeypatch):
    from backend.applier.harness.form_config import FormModelConfig

    body = AsyncMock(return_value=ApplicationResult(status='failed', method='assisted',
                                                   message='Stopped at browser boundary'))
    monkeypatch.setattr(runner, '_harness_apply', body)
    kwargs = dict(mode='assisted', apply_url=URL, job_id=None, applicant=applicant(),
                  cv_pdf=None, letter_pdf=None)
    for mode, models in (('auto', ['sonnet']), ('local', None)):
        monkeypatch.setattr(runner, 'load_form_config', AsyncMock(
            return_value=FormModelConfig(mode, 'http://model.example.test/v1', 'm', False)))
        body.reset_mock()
        result = await runner.harness_apply(**kwargs)
        if models is None:
            body.assert_not_awaited()
        else:
            assert [m.model for m in body.await_args.kwargs['models']] == models
            assert 'local model was not used' in result.message


async def test_none_only_when_unconfigured(monkeypatch):
    from backend.applier.harness.form_config import FormModelConfig

    monkeypatch.setattr(settings, 'DECISION_MODEL_URL', '')
    monkeypatch.setattr(runner, 'load_form_config', AsyncMock(
        return_value=FormModelConfig('off', '', '', False)))
    assert await runner.harness_apply(mode='assisted', apply_url=URL, job_id=None,
                                     applicant=applicant(), cv_pdf=None, letter_pdf=None) is None


async def configured_chain(monkeypatch, model=None):
    from backend.applier.harness.form_config import FormModelConfig
    from tests.test_harness_facts import ScriptedModel

    model = model or ScriptedModel()
    monkeypatch.setattr(runner, 'load_form_config', AsyncMock(
        return_value=FormModelConfig('claude', '', '', False)))
    monkeypatch.setattr(form_config, 'form_models', lambda config: [model])
    return model


async def test_facts_known_policy_and_arrived_reach_harness(monkeypatch, tab):
    from backend.applier.harness.form_model import Fact

    facts = [Fact('name', 'Full name', 'Robin Example')]
    monkeypatch.setattr(runner.answers, 'load_facts', AsyncMock(return_value=facts))
    monkeypatch.setattr(runner.answers, 'is_known', AsyncMock(return_value=True))
    captured = {}

    async def harness(page, **kwargs):
        captured.update(kwargs)
        assert await kwargs['known']('Name', [], facts[0], 'Robin Example')
        assert not kwargs['may_type']('https://other.invalid/form')
        kwargs['arrived']('https://other.invalid/form')
        assert kwargs['may_type']('https://other.invalid/form')
        return ready()

    monkeypatch.setattr(runner, 'run_harness', harness)
    await apply(tab)
    assert captured['facts'] == facts
    assert captured['pause'](False) == 0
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
    partial = ready(report=agent.ReadyReport(False, ['Name'], ['Count'], ['City'], 0, False),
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
    script(monkeypatch, [('TYPE_TEXT', 'Email')])
    outcome = await runner.harness_apply(mode='assisted', apply_url=URL, job_id=None,
                                       applicant=applicant(), cv_pdf=None, letter_pdf=None)
    assert outcome.status == 'awaiting_user_submission' and not tab.page.is_closed()
    # The owner is told what he can do today: no screen can allow a host.
    assert 'other.invalid' in outcome.message
    assert 'Fill this form yourself in the open tab' in outcome.message
    assert 'save its address as the application link' in outcome.message
    assert await tab.page.frames[1].locator('input').input_value() == ''


async def test_writer_uses_form_models_and_facts(monkeypatch, tab):
    from backend.applier.harness.form_model import Fact

    first = await configured_chain(monkeypatch)
    first.generate_text = AsyncMock(return_value='An explanation for review.')
    monkeypatch.setattr(runner.answers, 'load_facts', AsyncMock(
        return_value=[Fact('skill', 'Skill', 'Testing')]))
    captured = {}

    async def harness(page, **kwargs):
        captured.update(kwargs)
        assert kwargs['client'] is None
        answer = await kwargs['writer']({'label': 'Why?', 'page_text': ''})
        assert answer == 'An explanation for review.'
        assert kwargs['chain'].calls == 1
        kwargs['chain']._calls = settings.FORM_MODEL_CALLS - 10
        assert await kwargs['writer']({'label': 'Why?', 'page_text': ''}) == ''
        return ready()

    monkeypatch.setattr(runner, 'run_harness', harness)
    await apply(tab)
    runner.make_llm_client.assert_not_called()
    first.generate_text.assert_awaited_once()
    assert 'Testing' in first.generate_text.await_args.args[0]
    assert 'ada@example.com' not in first.generate_text.await_args.args[0]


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
    partial = ready(report=agent.ReadyReport(True, [], [], [], 1, None), model='scripted',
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

    async def harness(page, **kwargs):
        async with AsyncSessionLocal() as db:
            row = await db.get(PrepareRequest, request.id)
            assert row.status == 'filling' and row.target_id
        await kwargs['notify']('captcha', 'Captcha on jobs.example.com')
        return ready()

    monkeypatch.setattr(runner, 'run_harness', harness)
    await apply(tab, request_id=request.id)
    async with AsyncSessionLocal() as db:
        events = list(await db.scalars(select(ApplicationEvent)))
        assert [event.event_type for event in events] == ['site_blocked']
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
    await configured_chain(monkeypatch)
    partial = ready(report=agent.ReadyReport(False, ['Name'], [], [], 0, None))
    partial.submit_action = {'label': 'Send'}
    monkeypatch.setattr(runner, 'run_harness', AsyncMock(return_value=partial))
    review_form = AsyncMock(side_effect=AssertionError('unready form'))
    monkeypatch.setattr(runner, '_review', review_form)
    outcome = await apply(tab, mode='auto')
    assert outcome.status == 'awaiting_user_submission'
    review_form.assert_not_awaited()


async def test_chain_submit_never_uses_decision_model(tab, monkeypatch):
    monkeypatch.setattr(settings, 'DECISION_MODEL_URL', '')
    await tab.page.set_content(
        '<form onsubmit="return false"><button>Send application</button></form>')
    snap = await runner.observe(tab.page)
    action = next(a for a in snap['actions'] if a['kind'] == 'click')
    monkeypatch.setattr(tab.page, 'wait_for_load_state', AsyncMock())
    monkeypatch.setattr(runner, 'verify_page', AsyncMock(return_value=SimpleNamespace(
        outcome='unknown', evidence='No receipt')))
    client = Mock(side_effect=AssertionError('No decision model after a chain'))
    monkeypatch.setattr(runner, '_DecisionClient', client)
    status, evidence = await runner._submit(
        tab.page, snap, action, bindings={}, reviewed={}, chain=object())
    assert status == 'needs_verification' and evidence == 'No receipt'
    client.assert_not_called()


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
    captured = {}

    async def harness(page, **kwargs):
        captured.update(kwargs)
        return ready()

    monkeypatch.setattr(runner, 'run_harness', harness)
    await runner.harness_apply(mode='assisted', apply_url=URL, job_id=None,
                               applicant=applicant(), cv_pdf=None, letter_pdf=None)
    assert captured['may_type'](URL) and not captured['may_type']('https://other.invalid/form')


async def test_failed_writer_reports_its_time(monkeypatch, tab):
    model = await configured_chain(monkeypatch)

    async def slow(prompt):
        await asyncio.sleep(0.05)
        raise TimeoutError

    model.generate_text = slow
    spent = []

    async def harness(page, **kwargs):
        assert await kwargs['writer']({'label': 'Why?', 'page_text': ''}) == ''
        spent.append(kwargs['writer_failed_seconds']())
        return ready()

    monkeypatch.setattr(runner, 'run_harness', harness)
    await apply(tab)
    assert spent[0] >= 0.05


TWO_STEPS = """<main><p id=count>Step 1 of 4</p><form onsubmit="event.preventDefault();
    count.textContent='Step 2 of 4';fields.innerHTML='<h2>More</h2><label>City<input></label>'">
    <div id=fields><h2>You</h2><label>Name<input></label></div><button type=submit>Next</button>
    </form></main>"""


class StopsAfterNext:
    """Fills the first part, goes on, and then ends as the test wants."""

    model = 'scripted'

    def __init__(self, end):
        from tests.test_harness_facts import ScriptedModel
        self.end = end
        self.inner = ScriptedModel([('TYPE_TEXT', 'Name', 'name'), ('CLICK', 'Next', 'none')])

    async def complete_json(self, text, schema, **kwargs):
        if len(self.inner.pages) == 2:
            raise self.end
        return await self.inner.complete_json(text, schema, **kwargs)


async def two_steps(monkeypatch, tab, end, **kwargs):
    from backend.applier.harness.form_model import Fact

    await configured_chain(monkeypatch, StopsAfterNext(end))
    monkeypatch.setattr(runner.answers, 'load_facts', AsyncMock(
        return_value=[Fact('name', 'Full name', 'Robin Example')]))
    await tab.page.context.route('https://jobs.example.com/**', lambda route: route.fulfill(
        content_type='text/html', body=TWO_STEPS))
    outcome = await runner.harness_apply(mode='assisted', apply_url=URL, job_id=None, **kwargs,
                                         applicant=applicant(), cv_pdf=None, letter_pdf=None)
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
    partial = ready(clicked_submit=True, waiting_for=waiting)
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
    report = agent.ReadyReport(False, [], [], [], 2, None, 'Next', ['City'])
    monkeypatch.setattr(runner, 'run_harness', AsyncMock(return_value=ready(report=report)))
    message = (await apply(tab)).message
    assert 'more steps follow: "Next"' in message and 'Left empty (optional): City' in message
    assert 'submit manually' not in message


async def test_cancelled_run_does_not_leave_the_row_filling(monkeypatch, tab):
    started = asyncio.Event()
    saved = []

    async def harness(page, **kwargs):
        started.set()
        await asyncio.sleep(60)

    async def save(request_id, outcome, state):
        saved.append((request_id, outcome.status, outcome.message))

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
    from tests.test_harness_facts import ScriptedModel

    await configured_chain(monkeypatch, ScriptedModel([('CLICK', label, 'none')]))
    monkeypatch.setattr(agent, 'HANDOFF_TIMEOUT_S', 0.3)
    monkeypatch.setattr(agent, '_POLL_SECONDS', 0.05)
    await tab.page.context.route('https://jobs.example.com/**', lambda route: route.fulfill(
        content_type='text/html; charset=utf-8', body='<h1>Engineer</h1><p>Your profile</p>'
        f'<button type=button onclick="window.sent=1">{label}</button>'))
    outcome = await runner.harness_apply(mode='assisted', apply_url=URL, job_id=None,
                                         applicant=applicant(), cv_pdf=None, letter_pdf=None)
    assert not await tab.page.evaluate('window.sent || 0')
    assert outcome.status == 'awaiting_user_submission' and f'press "{label}"' in outcome.message
    assert 'nothing was sent' not in outcome.message.lower()


async def test_leftover_field_after_the_owners_press_needs_verification(monkeypatch, tab):
    from backend.applier.harness.form_model import Fact
    from tests.test_harness_facts import ScriptedModel

    await configured_chain(monkeypatch, ScriptedModel([('TYPE_TEXT', 'Name', 'name')]))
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
    outcome = await runner.harness_apply(mode='assisted', apply_url=URL, job_id=None,
                                         applicant=applicant(), cv_pdf=None, letter_pdf=None)
    assert outcome.status == 'needs_verification' and not tab.page.is_closed()


async def test_the_phone_link_goes_to_the_alert_and_to_no_screen_event(monkeypatch, tab):
    from backend.api.ws import manager
    from backend.applier import handover
    from backend.browser import choices
    from backend.monitor.notify import notify_text

    choices.remember_phone_handover(True, "")
    monkeypatch.setattr(settings, "NTFY_URL", "https://ntfy.invalid/topic")
    links = []

    async def harness(page, **kwargs):
        phone = await kwargs["open_phone"](page, "captcha")
        links.append(phone.link)
        await kwargs["notify"]("captcha", "Captcha on jobs.example.com")
        phone.end()
        await kwargs["notify"]("captcha", "Captcha on jobs.example.com")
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
