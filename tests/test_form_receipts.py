"""A destination can settle a doubt. Its silence never frees a retry."""

import json
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from backend.applier import autopilot, prepare, receipts
from backend.applier.harness.outcome import MAYBE_SENT, NOT_SENT
from backend.applier.verification import receipt_baseline
from backend.database import AsyncSessionLocal
from backend.models import Application, Job, JobMatch, OpenQuestion, PrepareRequest, StoredAnswer
from backend.models.gmail import GmailMessage
from backend.scraping import chrome_reader
from backend.utils.time import naive_utc_now
from tests.test_harness_runner import browser, offline, tab  # noqa: F401
from tests.test_mailbox_tracking import _application
from tests.test_nothing_waits import STEPS, Tab, left
from tests.test_prepare import rows

pytestmark = pytest.mark.asyncio(loop_scope="module")
POSTING = "https://www.linkedin.com/jobs/view/45678/"
RECEIVED = "Your application was sent to Acme"
MAIL = "We have received your application for Robotics Engineer at Acme."


async def pending(url=POSTING, **kwargs):
    number = await _application(sent=naive_utc_now() - timedelta(hours=2),
                                status="needs_verification", apply_url=url)
    async with AsyncSessionLocal() as db:
        match = (await db.get(Application, number)).job_match_id
        db.add(PrepareRequest(job_match_id=match, application_id=number, apply_url=url,
                              host=prepare.host_of(url), status="failed", reason=MAYBE_SENT, **kwargs))
        await db.commit()
    return number


@pytest.mark.parametrize("text, domain, hours, second, confirmed", [
    (MAIL, "acme.com", 1, False, True),
    (MAIL, "acme.com", 1, True, False),
    (MAIL, "acme.com", 4, False, False),
    (MAIL, "unrelated.com", 1, False, False),
    (MAIL.replace("Acme", "Example"), "acme.com", 1, False, False),
    (MAIL.replace("Engineer", "Manager"), "acme.com", 1, False, False),
    ("If " + MAIL, "acme.com", 1, False, False),
    ("Please finish your application for Robotics Engineer at Acme.", "acme.com", 1, False, False),
])
async def test_cached_mail_must_identify_exactly_one_application(text, domain, hours, second, confirmed):
    number = await pending("https://careers.acme.com/1")
    if second:
        await pending("https://careers.acme.com/2")
    async with AsyncSessionLocal() as db:
        db.add(GmailMessage(gmail_message_id="m", gmail_thread_id="t", account_email="ada@gmail.com",
                            from_address="jobs@" + domain, from_domain=domain,
                            subject=text, received_at=naive_utc_now() - timedelta(hours=hours)))
        await db.commit()
        await receipts.reconcile(db, None, active=False)
        app = await db.get(Application, number)
        assert app.status == ("applied" if confirmed else "needs_verification")
        if confirmed:
            assert "Email receipt" in app.confirmation_evidence
        assert not await autopilot._retryable(db)


async def test_old_application_without_a_queue_row_can_still_receive_mail():
    from backend.models import AutopilotSetting

    number = await _application(sent=naive_utc_now() - timedelta(hours=2), status="awaiting_submission")
    async with AsyncSessionLocal() as db:
        db.add(AutopilotSetting(id=1, enabled=True))
        await db.commit()
        await prepare._end_picked(db)
        app = await db.get(Application, number)
        assert app.status == "needs_verification" and app.notes.startswith(MAYBE_SENT)
        db.add(GmailMessage(gmail_message_id="m", gmail_thread_id="t", account_email="ada@gmail.com",
                            from_address="jobs@acme.com", from_domain="acme.com",
                            subject=MAIL, received_at=naive_utc_now() - timedelta(hours=1)))
        await db.commit()
        await receipts.reconcile(db, None, active=False)
        await db.refresh(app)
        assert app.status == "applied" and not app.notes
        assert "Email receipt" in app.confirmation_evidence


async def test_the_signed_in_list_needs_the_exact_id_and_a_submission_status(tab, monkeypatch):
    page = tab.page
    await page.route("**/*", lambda route: route.fulfill(content_type="text/html", body="""
        <main><ul>
          <li><a href="/jobs/view/other-45678/">Job</a><span>Application submitted</span></li>
          <li><a href="/jobs/view/2/">Other</a><span>Saved</span></li>
          <li><a href="/jobs/view/3/">Other</a><button><span>Mark as applied</span></button></li>
          <li><a href="/jobs/view/4/">Other</a><span hidden>Application submitted</span></li>
          <li><a href="/jobs/view/5/">Other</a><span>Clicked apply</span></li>
          <li><a href="https://invalid.example/jobs/view/6/">Other</a><span>Application sent</span></li>
        </ul></main>"""))
    await page.goto(chrome_reader._APPLIED_URL)
    found = json.loads(await page.evaluate(chrome_reader._APPLIED_CARDS))
    assert found == ["45678"]
    read = AsyncMock(return_value=set(found))
    plan = SimpleNamespace(chrome=SimpleNamespace(applied_jobs=read))
    app = SimpleNamespace(state=SimpleNamespace(search_plan=plan))
    monkeypatch.setattr(receipts, "_next_list_read", 0)
    first, other = await pending(), await pending(POSTING.replace("45678", "4567"))
    async with AsyncSessionLocal() as db:
        await receipts.reconcile(db, app, active=False)
        read.assert_not_awaited()
        await receipts.reconcile(db, app, active=True)
        await receipts.reconcile(db, app, active=True)
        read.assert_awaited_once()
        assert (await db.get(Application, first)).status == "applied"
        assert (await db.get(Application, other)).status == "needs_verification"


@pytest.mark.parametrize("baseline, text, url, confirmed", [
    (None, RECEIVED, POSTING, True),
    (None, RECEIVED, POSTING + "1", False),
    (None, RECEIVED + " Labs", POSTING, False),
    (None, "Thank you for applying!", POSTING, False),
    ("Review", RECEIVED, POSTING, True),
    ("Review", RECEIVED, "https://other.example/", False),
    (RECEIVED, RECEIVED, POSTING, False),
    ("Review", "If your application was sent to Acme, please wait.", POSTING, False),
])
async def test_restart_after_a_press(monkeypatch, baseline, text, url, confirmed):
    tab_ = Tab(text, form=False, submitted=1)
    tab_.page["url"] = url
    monkeypatch.setattr(prepare, "find_tab", AsyncMock(side_effect=lambda _: tab_ if tab_.open else None))
    proof = None if baseline is None else receipt_baseline("tab", prepare.host_of(POSTING), baseline)
    await left("interrupted", "filling", "pending", auto_picked=False, target_id="tab",
               started_at=naive_utc_now(), apply_url=POSTING, receipt_baseline=proof)
    async with AsyncSessionLocal() as db:
        (await db.get(Job, (await rows(JobMatch))[0].job_id)).company = "Acme"
        await db.commit()
        await prepare.mark_interrupted(db)
    async with AsyncSessionLocal() as db:
        await prepare._end_picked(db)
        assert not await autopilot._retryable(db)
    (request,), (app,), (question,) = await rows(), await rows(Application), await rows(OpenQuestion)
    assert app.status == ("applied" if confirmed else "needs_verification")
    assert request.status == ("closed" if confirmed else "failed")
    assert question.status == "dropped"


async def test_manual_form_with_a_new_answer_keeps_its_custom_link(monkeypatch):
    tab_ = Tab("First name")
    monkeypatch.setattr(prepare, "find_tab", AsyncMock(side_effect=lambda _: tab_ if tab_.open else None))
    link = "https://jobs.example.com/another"
    await left("Finish the form in the open tab: questions remain.", "needs_owner", "awaiting_submission", STEPS, auto_picked=False,
               target_id="tab", apply_url=link, driver_revision=autopilot.DRIVER_REVISION)
    async with AsyncSessionLocal() as db:
        await prepare._end_picked(db)
        assert not await autopilot.candidates(db)
        db.add(StoredAnswer(meaning="Nights?", value="Yes", answer_class="fact", source="owner"))
        await db.commit()
        assert await autopilot.pick(db, 0, only_manual=True) == 1
        assert not await autopilot.pick(db, 1, only_manual=True)
    old, new = await rows()
    assert old.reason.startswith(NOT_SENT) and not new.auto_picked
    assert "Nights?" in old.reason and "open tab" not in old.reason
    assert new.retry_priority == 2 and new.apply_url == link
    async with AsyncSessionLocal() as db:
        await autopilot.withdraw(db)
        assert await db.get(PrepareRequest, new.id)
        (await db.get(JobMatch, new.job_match_id)).owner_label = "reject"
        await db.commit()
        await autopilot.withdraw(db)
        assert not await db.get(PrepareRequest, new.id)
        assert not await autopilot.pick(db, 1, only_manual=True)


async def test_last_ready_check_is_imported_and_beats_a_full_queue(monkeypatch):
    from tests.test_autopilot import judged

    monkeypatch.setattr(autopilot, "opens_at", lambda *_: None)
    tab_ = Tab("First name")
    monkeypatch.setattr(prepare, "find_tab", AsyncMock(side_effect=lambda _: tab_ if tab_.open else None))
    steps = [*STEPS[:-1], {"kind": "check", "target": "Ready check", "result": "ready"}, STEPS[-1]]
    await left("The last check held it", "needs_owner", "awaiting_submission", steps,
               auto_picked=False, target_id="tab")
    first = await judged(1, 99)
    async with AsyncSessionLocal() as db:
        await prepare.enqueue(db, [first], {}, auto_picked=True)
        await prepare._end_picked(db)
        assert await autopilot.pick(db, 0) == 1
        row, pause = await prepare.plan_next(db, naive_utc_now())
        assert not pause and row.job_match_id != first and row.retry_priority == 3
    assert (await rows())[0].form_complete


@pytest.mark.parametrize("old, new, revision, eligible", [
    ("Phone number", "the page shows the country code +33", None, True),
    ("No file selected", "empty: No file selected Choose File", None, True),
    ("Phone number", "Phone number", None, False),
    ("Phone number", "the page shows the country code +33", autopilot.DRIVER_REVISION, False),
])
async def test_spent_legacy_retry_needs_new_specific_evidence(old, new, revision, eligible):
    from tests.test_autopilot import judged

    match = await judged(1, 90)
    async with AsyncSessionLocal() as db:
        for index, reason in enumerate((old, new)):
            db.add(PrepareRequest(
                job_match_id=match, host="jobs.example.com", apply_url="https://jobs.example.com/1",
                status="failed", auto_picked=True, finished_at=naive_utc_now(),
                driver_revision=revision if index else None, reason=NOT_SENT + reason))
        await db.commit()
        assert bool(await autopilot._retryable(db)) is eligible
        db.add(PrepareRequest(job_match_id=match, host="jobs.example.com", apply_url="https://jobs.example.com/1",
                              status="failed", auto_picked=True, finished_at=naive_utc_now(),
                              driver_revision=autopilot.DRIVER_REVISION, reason=NOT_SENT + new))
        await db.commit()
        assert not await autopilot._retryable(db)


async def test_restart_between_closing_a_confirmed_tab_and_recording_the_result():
    from backend.applier.harness.runner import RequestState, _keep_receipt

    number = await left("", "filling", "pending", auto_picked=False, started_at=naive_utc_now())
    await _keep_receipt(RequestState(wanted=number), RECEIVED)
    async with AsyncSessionLocal() as db:
        await prepare.mark_interrupted(db)
    async with AsyncSessionLocal() as db:
        await prepare._end_picked(db)
        assert not await autopilot._retryable(db)
    (app,), (request,) = await rows(Application), await rows()
    assert app.status == "applied" and app.confirmation_evidence == RECEIVED
    assert request.status == "closed"
