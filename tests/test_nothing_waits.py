"""A form that JobPilot picked ends sent or not sent: nothing of it waits for the owner."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from backend.applier import answers, autopilot, prepare
from backend.applier.harness import runner
from backend.applier.harness.form_model import NO_ANSWER, Fact
from backend.applier.harness.infer import (
    Papers,
    Proposal,
    Review,
    accepted,
    allowed,
    heard_of_it,
    owners_alone,
    still_allowed,
    topic,
)
from backend.applier.harness.outcome import MAYBE_SENT, NOT_SENT
from backend.config import settings
from backend.database import AsyncSessionLocal
from backend.matching.cv_parser import readable
from backend.models import Application, JobMatch, OpenQuestion, PrepareRequest
from backend.models.assist import StoredAnswer
from backend.monitor.shortlist import criteria_hash
from backend.utils.time import naive_utc_now
from tests.test_autopilot_send import (  # noqa: F401
    BY_SCRIPT,
    FILL,
    NAME,
    RESETS,
    auto,
    by_itself,
    form,
    judging,
    silent,
)
from tests.test_harness_facts import ScriptedModel
from tests.test_harness_runner import browser, offline, tab  # noqa: F401
from tests.test_prepare import rows, seed

pytestmark = pytest.mark.asyncio(loop_scope="module")
CV = "Ada Example. Laboratory Analyst at Sample Labs. Master of Science."
ALL = dict.fromkeys(autopilot.OPTIONS, True)
HOLDS = Review(holds=True)


def radios(question: str, *options: str, more: str = "", required: bool = True) -> str:
    name = "".join(filter(str.isalpha, question))
    return f"<fieldset><legend>{question}</legend>" + "".join(
        f'<label><input type=radio name="{name}" value="{o}" {"required" if required else ""}>'
        f"{o}</label>" for o in options) + more + "</fieldset>"


@pytest.fixture
def papers(monkeypatch):
    """What the two calls of an inferred answer say, one after the other."""
    monkeypatch.setattr(runner, "ALONE_WAIT_S", 0.2)
    monkeypatch.setattr(
        runner, "_job_context", AsyncMock(return_value=("Technician", "Fictive Foods", CV)))

    def say(*said):
        ahead = list(said)

        async def generate_json(self, prompt, schema):
            return ahead.pop(0)
        monkeypatch.setattr(runner.WritingChain, "generate_json", generate_json)
    say()
    return say


async def stored():
    async with AsyncSessionLocal() as db:
        return [(a.meaning, a.value, a.source, a.company)
                for a in await db.scalars(select(StoredAnswer).order_by(StoredAnswer.id))]


WEEKENDS, NUMBER = "Are you willing to work on weekends?", "Do you hold an ADELI number?"


async def test_a_willing_and_an_absent_answer_send_the_form_and_are_kept(auto, by_itself, papers):  # noqa: F811
    papers(Proposal(answer="Yes", basis="willing"), HOLDS,
           Proposal(answer="No", basis="absent", about="ADELI number"), HOLDS)
    application, request = await auto.run(
        form(NAME, radios(WEEKENDS, "Yes", "No"), radios(NUMBER, "Yes", "No")), [
            *FILL, ("ASK_OWNER", "Yes", "needs_owner", WEEKENDS), ("CLICK", "Yes", "answer_1", WEEKENDS),
            ("ASK_OWNER", "Yes", "needs_owner", NUMBER), ("CLICK", "No", "answer_2", NUMBER)], **ALL)
    assert application.status == "applied" and auto.clicks == 1, request.reason
    assert [(said, source) for _, said, source, _ in await stored()] == [
        ("Yes", answers.DEFAULT), ("No", answers.INFERRED)]


async def test_a_required_question_without_an_answer_ends_the_form_unsent(auto, by_itself, papers):  # noqa: F811
    asked = "Do you have a criminal record?"
    application, request = await auto.run(
        form(NAME, radios(asked, "Yes", "No")),
        [*FILL, ("ASK_OWNER", "Yes", "needs_owner", asked)], **ALL)
    assert (application.status, request.status, request.target_id) == ("cancelled", "failed", None)
    assert request.reason.startswith(NOT_SENT) and asked in request.reason, request.reason
    assert auto.clicks == 0 and await rows(OpenQuestion) == []


async def test_a_private_question_gets_the_answer_that_says_nothing(auto, by_itself, papers):  # noqa: F811
    asked = "What is your gender?"
    application, request = await auto.run(
        form(NAME, radios(asked, "Female", "Male", "I prefer not to say")),
        [*FILL, ("ASK_OWNER", "Female", "needs_owner", asked)], **ALL)
    assert application.status == "applied", request.reason
    assert (asked, "I prefer not to say") in [
        (a["question"], a["value"]) for a in request.new_answers]
    assert await stored() == []


async def test_a_private_list_gets_the_entry_that_says_nothing(auto, by_itself, papers):  # noqa: F811
    asked = "What is your gender?"
    application, request = await auto.run(form(NAME, (
        f"<label>{asked} <select name=g required><option value=''>Select an option</option>"
        "<option>Female</option><option>Male</option><option>Prefer not to say</option></select>"
        "</label>")), **ALL)
    assert application.status == "applied", request.reason
    assert (asked, "Prefer not to say") in [(a["question"], a["value"]) for a in request.new_answers]


async def test_a_stored_answer_in_other_words_is_proved_for_this_question(auto, by_itself, papers):  # noqa: F811
    """The send check knows an answer by its words: the papers give one to this very question."""
    asked = "Most recent company"
    papers(Proposal(answer="Sample Labs", basis="stated", quote="Last employer: Sample Labs"), HOLDS)
    application, request = await auto.run(
        form(NAME, f"<label>{asked} <input name=c required></label>"),
        [*FILL, ("TYPE_TEXT", asked, "answer_1"), ("TYPE_TEXT", asked, "answer_2")],
        facts=[("Last employer", "Sample Labs")], **ALL)
    assert application.status == "applied", request.reason
    assert [row[1:3] for row in await stored()] == [
        ("Sample Labs", "owner"), ("Sample Labs", answers.INFERRED)]


@pytest.mark.parametrize("extra, label, sent", [
    # Not required, and the page marks what is: left alone.
    ("<label>Nickname <input name=nick></label>", "Nickname", True),
    (radios("Do you own a boat?", "Yes", "No", required=False), "Yes", True),
    ("<button type=button>Upload cover letter</button>", "Upload cover letter", True),
    # It serves the site.
    ("<p><label><input type=checkbox name=s>Stay signed in</label></p>", "Stay signed in", True),
    ("<label><input type=checkbox name=s>Save this job</label>", "Save this job", True),
    # Required: nobody knows it, so the form is not sent.
    ("<label>Nickname <input name=nick required></label>", "Nickname", False),
])
async def test_what_the_form_can_do_without_is_left_alone(
        auto, by_itself, papers, extra, label, sent):  # noqa: F811
    papers(*[Proposal()] * 3)
    application, request = await auto.run(
        form(NAME, extra), [*FILL, ("ASK_OWNER", label, "needs_owner")], **ALL)
    assert (application.status == "applied") is sent, request.reason
    assert request.status == ("closed" if sent else "failed") and await rows(OpenQuestion) == []


async def test_the_source_is_the_job_site_of_the_posting(auto, by_itself, papers, monkeypatch):  # noqa: F811
    monkeypatch.setattr(runner, "_posting", AsyncMock(return_value=(frozenset(), "", "LinkedIn")))
    asked = "How did you hear about us?"
    found = "once_" + runner.hashlib.sha256(asked.encode()).hexdigest()[:12]
    await auto.run(form(NAME, f"<label>{asked} <input name=h required></label>"), [
        *FILL, ("ASK_OWNER", asked, "needs_owner"), ("TYPE_TEXT", asked, found)], **ALL)
    (request,) = await rows()
    assert (asked, "LinkedIn") in [(a["question"], a["value"]) for a in request.new_answers]
    assert await stored() == []  # Another job comes from another site.


NOTICE_89 = ("<label><input type=checkbox name=n required>I have read, understand and accept the "
             "content of the Privacy Notice and I consent to the processing of my data as part of "
             "this application.</label>")
BY_APPLYING = ("<label><input type=checkbox name=n>En postulant, vous acceptez les conditions "
               "générales d'utilisation et la politique de confidentialité du site.</label>")


@pytest.mark.parametrize("box", [NOTICE_89, BY_APPLYING])
async def test_the_terms_of_the_application_itself_are_accepted(auto, by_itself, papers, box):  # noqa: F811
    application, request = await auto.run(form(NAME, box), **ALL)
    assert application.status == "applied", request.reason
    assert len(application.accepted_terms) == 1


async def test_a_sign_in_page_ends_the_form_and_keeps_no_tab(auto, by_itself, papers):  # noqa: F811
    application, request = await auto.run(
        "<form><label>E-mail <input type=email name=e></label><label>Password "
        "<input type=password name=p></label><button>Sign in</button></form>", [], **ALL)
    assert (application.status, request.status, request.target_id) == ("cancelled", "failed", None)
    assert "asks for a sign-in" in request.reason, request.reason


async def test_a_press_that_may_have_sent_is_never_tried_again(auto, by_itself, papers):  # noqa: F811
    application, request = await auto.run(
        form(NAME).replace("event.preventDefault();", "event.preventDefault(); return;"), **ALL)
    assert auto.clicks == 1 and application.status == "needs_verification"
    assert (request.status, request.target_id) == ("failed", None)
    assert request.reason.startswith(MAYBE_SENT)
    async with AsyncSessionLocal() as db:
        (await db.get(PrepareRequest, request.id)).finished_at -= timedelta(days=9)
        await db.commit()
        assert await autopilot._retryable(db) == set()


@pytest.mark.parametrize("html", [RESETS, BY_SCRIPT, form(NAME, after="Ihre Bewerbung ist da.")],
                         ids=["resets", "script", "unknown words"])
async def test_a_form_the_owner_sent_meanwhile_is_never_tried_again(auto, by_itself, html):  # noqa: F811
    async def owner():
        await auto.tab.page.fill("[name=first]", "Ada")
        await auto.tab.page.click("#submit")

    application, request = await auto.run(html, models=[silent(first=owner)], **ALL)
    assert application.status == "needs_verification" and request.status == "failed"
    assert request.reason.startswith(MAYBE_SENT), request.reason


async def test_no_answer_of_the_owner_is_replaced(auto, by_itself, papers):  # noqa: F811
    asked = "Would you be prepared to do night shifts?"
    papers(Proposal(answer="Yes", basis="willing"), HOLDS)
    stored_no = [("Comfortable with late hours", "No")]  # other words: code sees no common subject
    application, request = await auto.run(
        form(NAME, radios(asked, "Yes", "No")),
        [*FILL, ("CLICK", "No", "answer_1", asked)], facts=stored_no, **ALL)
    assert (application.status, request.status) == ("cancelled", "failed"), request.reason
    assert all(answer["value"] != "Yes" for answer in request.new_answers)


@pytest.mark.parametrize("hint", ["Optional fields are marked (optional).",
                                  "Les champs sont obligatoires sauf mention facultatif."])
async def test_a_page_that_marks_what_is_optional_requires_the_rest(auto, by_itself, papers, hint):  # noqa: F811
    papers(*[Proposal()] * 3)
    asked = "Do you own a boat?"
    application, request = await auto.run(
        form(NAME, radios(asked, "Yes", "No", required=False), more=f"<p>{hint}</p>"),
        [*FILL, ("ASK_OWNER", "Yes", "needs_owner", asked)], **ALL)
    assert application.status == "cancelled" and asked in request.reason, request.reason


async def test_what_one_posting_says_is_not_kept_for_another(auto, by_itself, papers, monkeypatch):  # noqa: F811
    monkeypatch.setattr(runner, "_posting", AsyncMock(
        return_value=(frozenset(), "Our site in Lyon seeks an analyst.", "")))
    asked = "Which site are you applying to?"
    papers(Proposal(answer="Lyon", basis="posting", quote="site in Lyon"), HOLDS)
    found = "once_" + runner.hashlib.sha256(asked.encode()).hexdigest()[:12]
    application, request = await auto.run(form(NAME, f"<label>{asked} <input name=s required></label>"), [
        *FILL, ("ASK_OWNER", asked, "needs_owner"), ("TYPE_TEXT", asked, found)], **ALL)
    assert application.status == "applied", request.reason
    assert await stored() == []


async def test_a_form_the_owner_queued_ends_without_questions(auto, papers):  # noqa: F811
    asked = "Do you have a criminal record?"
    _, request = await auto.run(
        form(NAME, radios(asked, "Yes", "No")),
        [*FILL, ("ASK_OWNER", "Yes", "needs_owner", asked)], **ALL)
    assert request.status == "failed" and not await rows(OpenQuestion)
    assert request.target_id is None and asked in request.reason


# ── The queue ─────────────────────────────────────────────────────────────────


STEPS = [{"kind": "click", "target": "Apply manually"}, {"kind": "click", "target": "Next"},
         {"kind": "end", "target": "", "result": "needs_owner"}]


async def left(reason: str, status: str, application: str, steps=STEPS, **values) -> int:
    """A form of the time before: it waits for the owner."""
    folder = Path(settings.jobpilot_data_dir) / "attempts" / "0123456789ab"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "steps.jsonl").write_text("".join(json.dumps(step) + "\n" for step in steps))
    (match,) = await seed("https://jobs.example.com/left")
    async with AsyncSessionLocal() as db:
        from backend.models import AutopilotSetting

        db.add(AutopilotSetting(id=1, enabled=True, auto_pick=True))
        row = await db.get(JobMatch, match)
        row.status, row.triage = "applying", "apply"  # as the recorder leaves it
        row.criteria_hash = criteria_hash({})
        row = Application(job_match_id=match, method="auto", status=application)
        db.add(row)
        await db.flush()
        db.add(OpenQuestion(job_match_id=match, question="Nights?", kind="fact", status="open"))
        request = PrepareRequest(**({
            "job_match_id": match, "application_id": row.id, "host": "jobs.example.com",
            "apply_url": "https://jobs.example.com/left", "status": status, "reason": reason,
            "attempt_id": "0123456789ab", "auto_picked": True, "finished_at": naive_utc_now() - timedelta(hours=3)} | values))
        db.add(request)
        await db.commit()
        return request.id


class Tab:
    def __init__(self, text: str, form: bool = True, *, still=3600, **state):
        self.page, self.open = {"text": text, "form": form, "invalid": 0, "url": ""}, True
        self.state = {"same": True, "submitted": 0, "used": False, "still": still, "text": text,
                      "hidden": False, "known": True} | state

    async def evaluate(self, script):
        return json.dumps(self.state) if "__jobpilotHarness" in script else self.page

    async def close(self):
        self.open = False


SENT_STEPS = [{"kind": "click", "target": "Submit application"}, STEPS[-1]]
THANKS = "Thank you for applying! Similar jobs: Engineer. Apply now"


@pytest.mark.parametrize("reason, status, application, tab_, steps, free", [
    (prepare.PARKED, "failed", "awaiting_submission", None, STEPS, False),
    (prepare.PARKED, "failed", "awaiting_submission", None, SENT_STEPS, False),
    (prepare.PARKED, "failed", "awaiting_submission", None, [], False),
    ("Questions.", "needs_owner", "awaiting_submission", Tab("First name"), STEPS, True),
    ("Questions.", "needs_owner", "awaiting_submission", Tab("First name"), SENT_STEPS, False),
    ("Questions.", "needs_owner", "awaiting_submission", None, STEPS, False),  # Chrome was closed
    ("Questions.", "needs_owner", "awaiting_submission", None, SENT_STEPS, False),
    # A page that thanks also has a job search and a button for the next job.
    ("Questions.", "needs_owner", "awaiting_submission", Tab(THANKS), STEPS, False),
    ("Questions.", "needs_owner", "awaiting_submission", Tab("First name", submitted=1), STEPS, False),
    ("Questions.", "needs_owner", "awaiting_submission", Tab("First name", known=False, still=90000), STEPS, False),
    ("Questions.", "needs_owner", "awaiting_submission", Tab("First name", hidden=True, still=90000), STEPS, False),
    *[("Questions.", "needs_owner", "awaiting_submission", Tab(said), STEPS, False) for said in (
        "Wir haben Ihre Bewerbung erhalten", "Votre candidature est bien arrivée",
        "We received your application", "You have already applied to this job",
        "Votre candidature a bien été envoyée. Erreur ? Contactez-nous")],
    ("It may be sent.", "needs_owner", "needs_verification", Tab("First name"), STEPS, False),
    ("interrupted", "failed", "pending", Tab("First name"), STEPS[:-1], False),
])
async def test_forms_that_waited_before_are_ended(
        monkeypatch, reason, status, application, tab_, steps, free):
    target = None if reason == prepare.PARKED else "tab-1"
    monkeypatch.setattr(prepare, "find_tab", AsyncMock(
        side_effect=lambda target: tab_ if tab_ is not None and tab_.open else None))
    await left(reason, status, application, steps, target_id=target)
    async with AsyncSessionLocal() as db:
        await prepare._end_picked(db)
    (request,), (row,), (question,) = await rows(), await rows(Application), await rows(OpenQuestion)
    assert (request.status, request.target_id, question.status) == ("failed", None, "dropped")
    assert request.reason.startswith(NOT_SENT if free else MAYBE_SENT)
    assert row.status == ("cancelled" if free else "needs_verification")
    assert tab_ is None or not tab_.open
    async with AsyncSessionLocal() as db:
        assert not await autopilot._retryable(db)  # No identified repair.
        assert not await autopilot._untried(db)


@pytest.mark.parametrize("state, closed", [
    ({"still": 300}, False),  # the first look was minutes ago
    ({"still": 7200, "used": True}, False), ({"still": 7200, "same": False}, False),
    ({"still": 90000, "used": True}, True), ({"still": 90000, "same": False}, True),
    ({"still": 7200, "hidden": True}, False), ({"still": "?"}, False)])  # it could not be read this time
async def test_a_tab_that_somebody_used_stays_a_day_and_is_never_tried_again(
        monkeypatch, state, closed):
    tab_ = Tab("Ihre Unterlagen", **state)
    monkeypatch.setattr(prepare, "find_tab", AsyncMock(
        side_effect=lambda target: tab_ if tab_.open else None))
    await left("Questions.", "needs_owner", "awaiting_submission", target_id="tab-1")
    async with AsyncSessionLocal() as db:
        await prepare._end_picked(db)
    (request,) = await rows()
    assert tab_.open is not closed
    assert request.reason.startswith(MAYBE_SENT) and request.status == "failed"


@pytest.mark.parametrize("target, after, free", [
    ("Apply", "entry", True), ("Apply manually", "check", True), ("Next", "check", True),
    ("Apply", "check", False), ("Submit application", "entry", False),
    ("Submit application manually", "check", False), ("Envoyez ma candidature", "check", False),
    ("Je valide", "check", False), ("Übermitteln", "check", False), ("Abschließen", "check", False),
    ("Create Account", "check", False), ("I'm interested", "check", False)])
async def test_the_steps_prove_that_no_sending_button_was_pressed(target, after, free):
    folder = Path(settings.jobpilot_data_dir) / "attempts" / "0123456789ab"
    folder.mkdir(parents=True, exist_ok=True)

    def proved(*before):
        steps = [*before, {"kind": "click", "target": target}, {"kind": after, "target": ""}, STEPS[-1]]
        (folder / "steps.jsonl").write_text("".join(json.dumps(step) + "\n" for step in steps))
        return prepare._never_sent_by_jobpilot("0123456789ab")
    assert proved() is free
    assert not proved({"kind": "fill", "target": "Name"}) or target == "Next"


async def test_the_mark_in_the_page_sees_what_somebody_does(tab):  # noqa: F811
    page = tab.page

    async def look(script=prepare._LEFT_JS):
        return json.loads(await page.evaluate(script))

    driver = "window.__jobpilotHarness = {presses: %d, submitted: 0}"
    form_ = "<input id=a><input type=hidden id=token><iframe srcdoc='<p>inside</p><input id=b>'></iframe>"

    async def show(presses=0, html=form_):
        await page.goto("about:blank")
        await page.set_content(html)
        for frame in page.frames:
            await frame.wait_for_selector("input")
            await frame.evaluate(driver % presses)
    await show()
    first = await look()
    assert first["same"] and first["known"] and not first["used"] and "inside" in first["text"]
    await page.evaluate("token.value = 'new'")  # the page itself, every few minutes
    assert not (await look())["used"]
    await page.frames[1].fill("#b", "typed by the owner")
    assert (await look())["used"] and (await look())["used"]
    # Pressed before the first look: by JobPilot or by the owner, nobody can tell.
    await show(1)
    assert not (await look())["known"]
    await show(1)
    assert (await look(prepare._HANDED_JS))["known"] and (await look())["known"]
    # The form in the frame was sent, and the frame shows another document.
    await show()
    await page.evaluate("document.querySelector('iframe').srcdoc = '<p>Done</p><input>'")
    await page.frames[1].wait_for_function("document.body.innerText.includes('Done')")
    assert not (await look())["same"]
    await show(html="<input><div id=host></div>")
    await page.evaluate("host.attachShadow({mode: 'open'}).innerHTML = '<p>Thank you for applying!</p>'")
    assert "Thank you for applying!" in (await look())["text"]


@pytest.mark.parametrize("hours, newer_code, again", [(3, False, False), (25, False, False),
                                                      (3, True, True)])
async def test_a_relevant_fix_unlocks_a_second_attempt_but_age_does_not(hours, newer_code, again):
    now = naive_utc_now()
    await left(f"{NOT_SENT}Phone number", "failed", "cancelled")
    async with AsyncSessionLocal() as db:
        (request,) = list(await db.scalars(select(PrepareRequest)))
        from backend.models import ApplicationEvent
        db.add(ApplicationEvent(application_id=request.application_id, event_type="attempt_failed"))
        request.driver_revision = 0 if newer_code else autopilot.DRIVER_REVISION
        request.finished_at = now - timedelta(hours=hours)
        await db.commit()
        assert bool(await autopilot._retryable(db)) is again
        db.add(PrepareRequest(
            job_match_id=request.job_match_id, host="x", apply_url="x", status="failed",
            reason=request.reason, auto_picked=True, finished_at=request.finished_at))
        await db.commit()
        assert await autopilot._retryable(db) == set()  # once


async def test_a_note_about_the_models_does_not_hide_that_nothing_was_sent(auto, by_itself, papers):  # noqa: F811
    """The start of the reason says whether the job may be tried again."""
    away = ScriptedModel([])
    away.served_models = AsyncMock(return_value=[])
    asks = judging(ScriptedModel([*FILL, ("ASK_OWNER", "Shoe size", "needs_owner")]), "none")
    papers(Proposal())
    _, request = await auto.run(form(NAME, "<label>Shoe size <input name=s required></label>"),
                                models=[away, asks], mode="auto", **ALL)
    assert request.reason.startswith(NOT_SENT) and "local model" in request.reason, request.reason


async def test_a_model_that_stops_answering_is_no_fault_of_the_form(
        auto, by_itself, papers, monkeypatch):  # noqa: F811
    papers(Proposal())
    _, request = await auto.run(
        form(NAME, "<label>Shoe size <input name=s required></label>"
                   "<label>Hat size <input name=h required></label>"),
        models=[judging(silent([*FILL, ("ASK_OWNER", "Shoe size", "needs_owner")]), "none")], **ALL)
    assert request.reason.startswith(NOT_SENT) and NO_ANSWER in request.reason, request.reason
    assert "Shoe size" in request.reason
    (other,) = await seed("https://b.example.com/2")
    async with AsyncSessionLocal() as db:
        # The job keeps both tries, and the next form waits half an hour for the model.
        again = PrepareRequest(
            job_match_id=request.job_match_id, host=request.host, apply_url=request.apply_url,
            status="failed", reason=f"{NOT_SENT}Phone number", finished_at=naive_utc_now(), auto_picked=True)
        db.add(again)
        await db.commit()
        assert await autopilot._retryable(db)
        await db.delete(again)
        await db.commit()
        await prepare.enqueue(db, [other], {})
        assert (await prepare.plan_next(db, naive_utc_now()))[1].reason == "form_model"


async def test_complete_then_repaired_then_untried_with_a_bound(monkeypatch):
    from tests.test_autopilot import judged

    monkeypatch.setattr(autopilot, "RETRIES_A_DAY", 2)
    jobs = [await judged(i, 95 - i) for i in range(5)]
    async with AsyncSessionLocal() as db:
        for index in (1, 2, 4):
            db.add(PrepareRequest(
                job_match_id=jobs[index], host="a.example.com", apply_url="https://a.example.com/1",
                status="failed", auto_picked=True, finished_at=naive_utc_now(),
                form_complete=index == 4, reason=f"{NOT_SENT}Phone number"))
        await db.commit()
        assert await autopilot.candidates(db) == [jobs[4], jobs[1], jobs[0], jobs[3]]


async def test_second_forms_of_today_are_counted():
    first, second = await seed("https://a.example.com/1", "https://b.example.com/2")
    now = naive_utc_now()
    async with AsyncSessionLocal() as db:
        for match, days in ((first, 1), (first, 0), (second, 0)):
            db.add(PrepareRequest(
                job_match_id=match, host="a.example.com", apply_url="https://a.example.com/1",
                status="failed", auto_picked=True, started_at=now - timedelta(days=days)))
            await db.flush()
        assert await autopilot._retries_today(db) == 1
        # The same job with another CV.
        job = (await db.get(JobMatch, second)).job_id
        db.add(other := JobMatch(job_id=job, score=50, status="new", keyword_hits={}))
        await db.flush()
        db.add(PrepareRequest(
            job_match_id=other.id, host="b.example.com", apply_url="https://b.example.com/2",
            status="failed", auto_picked=True, started_at=now))
        await db.flush()
        assert await autopilot._retries_today(db) == 2


async def test_an_answer_that_the_send_check_refused_is_kept_for_no_form():
    async with AsyncSessionLocal() as db:
        kept = await answers.keep_inferred(
            db, "Are you open to this?", "Yes", company=None, source=answers.INFERRED)
        other = await answers.keep_inferred(
            db, "Do you travel?", "Yes", company=None, source=answers.INFERRED)
    numbers = {int(fact.id.removeprefix("answer_")): said for fact, said in (
        (kept, "Are you open to this?"), (other, "Do you travel?"))}
    await runner.forget_refuted(
        numbers, "Not sent: no stored answer proves the answer to: are you open to this?")
    assert [row.meaning for row in await rows(StoredAnswer)] == ["Do you travel?"]


async def test_a_waiting_form_of_the_owner_stops_no_picked_one(monkeypatch):
    monkeypatch.setattr(autopilot, "opens_at", lambda state, now: None)
    monkeypatch.setattr(prepare, "tabs_max", AsyncMock(return_value=1))
    await left("Questions are open.", "needs_owner", "awaiting_submission",
               auto_picked=False, target_id="t", finished_at=naive_utc_now() - timedelta(days=1))
    first, second = await seed("https://a.example.com/1", "https://b.example.com/2")
    async with AsyncSessionLocal() as db:
        await prepare.enqueue(db, [first], {})
        assert (await prepare.plan_next(db, naive_utc_now()))[0].job_match_id == first
        await prepare.enqueue(db, [second], {}, auto_picked=True)
        row, _ = await prepare.plan_next(db, naive_utc_now())
        assert row.job_match_id == first
        monkeypatch.setattr(prepare, "find_tab", AsyncMock(return_value=None))
        await prepare._end_picked(db)
        assert (await db.scalar(select(PrepareRequest).order_by(PrepareRequest.id))).reason.startswith(MAYBE_SENT)


CONSENT = "I consent to the processing of my personal data for recruitment purposes."


def reviewed(redraw: str) -> str:
    """Live 2027-01-01: a dialog with a consent and then a long review page that repeats its words,
    with the button that sends at the very end."""
    parts = "".join(f"<section style='height:420px'><h3>Part {i}</h3><button type=button>Edit part {i}"
                    "</button><p>What was entered before.</p></section>" for i in range(6))
    return f"""<main role=dialog aria-modal=true><h2>Apply to Fictive Foods</h2>
    <p id=at>Step 1 of 3</p><h3>Contact</h3><p>All about you</p>
    <div id=list style="height:400px;overflow-y:auto"></div></main><script>
    let on = false;
    const box = () => `<input type=checkbox required ${{on ? 'checked' : ''}}> {CONSENT}`;
    list.innerHTML = `{NAME}<label id=ask></label>
      <button type=button onclick="review()">Review</button>`;
    ask.innerHTML = box();
    ask.onchange = () => {{ {redraw} }};
    function review() {{ at.innerText = 'Step 3 of 3'; list.innerHTML = `<h3>Review your application</h3>{parts}
      <section><h4>Additional questions</h4><p>{CONSENT}</p><p>Yes</p></section>
      <button type=button id=submit onclick="document.body.innerHTML='<p>Thank you for applying!</p>'">
      Submit application</button>`; list.scrollTop = 0; }}</script>"""


@pytest.mark.parametrize("redraw", [
    "on = true", "on = true; ask.innerHTML = box()",
    # drawn without the tick first, and with it a moment later
    "ask.innerHTML = box(); on = true; setTimeout(() => ask.innerHTML = box(), 700)"])
async def test_an_accepted_consent_is_not_open_again_on_the_review_page(
        auto, by_itself, papers, redraw):  # noqa: F811
    calls = [*FILL, ("WAIT",), ("CLICK", "Review", "none")]  # DONE from there on
    application, request = await auto.run(reviewed(redraw), calls, **ALL)
    assert application.status == "applied", request.reason
    assert await rows(OpenQuestion) == []
    assert len(auto.model.pages) <= len(calls) + 3  # not one for each screen of the review page


async def test_another_consent_with_the_same_words_is_not_the_accepted_one(auto, by_itself, papers):  # noqa: F811
    """It came ticked on a later step, and the words around it ask for more."""
    html = reviewed("on = true").replace(
        f"<p>{CONSENT}</p><p>Yes</p>", "<p>Your data goes to our partner companies for five years.</p>"
        f"<label><input type=checkbox required checked> {CONSENT}</label>")
    calls = [*FILL, ("WAIT",), ("CLICK", "Review", "none")]
    papers(*[Proposal()] * 9)
    application, request = await auto.run(html, calls, **ALL)
    assert application.status == "cancelled" and "no answer for" in request.reason, request.reason


async def test_the_same_consent_on_a_later_step_is_the_accepted_one(auto, by_itself, papers):  # noqa: F811
    notice = "<p>Your data is used for this application.</p>"
    html = reviewed("on = true").replace("<label id=ask>", notice + "<label id=ask>").replace(
        f"<h4>Additional questions</h4><p>{CONSENT}</p><p>Yes</p>",
        f"{notice}<label><input type=checkbox required checked> {CONSENT}</label>")
    calls = [*FILL, ("WAIT",), ("CLICK", "Review", "none")]
    application, request = await auto.run(html, calls, **ALL)
    assert application.status == "applied", request.reason


async def test_a_question_made_of_buttons_is_not_scrolled_past(auto, by_itself, papers):  # noqa: F811
    html = form(NAME, """<div style=height:900px></div><div style=height:850px role=group aria-label="Shift*">
        <p>Which shift?*</p><button type=button>Early</button><button type=button>Late</button></div>
        <div style=height:900px></div>""")
    papers(*[Proposal()] * 9)
    await auto.run(html, [*FILL], **ALL)
    assert any("Late" in [e["label"] for e in page["elements"]] for page in auto.model.pages)


PAPERS = Papers("PhD in Biology, Example University\n2024 - present\nEnglish C1, German A2, Dutch: basic\n"
                "Robotics engineer, Sample Labs", company="Fictive Foods")


@pytest.mark.parametrize("basis, question, about, quote", [
    ("stated", "Do you hold a robotics licence?", "robotics", "Robotics engineer"),
    ("stated", "Do you have a robotics degree?", "robotics", "Robotics engineer"),
    ("stated", "Do you have a PhD?", "PhD", "PhD in Biology"),  # it goes on, says the next line
    ("stated", "Are you fluent in Dutch?", "Dutch", "Dutch: basic"),
    ("stated", "Do you have a good command of German?", "German", "German A2"),
    ("stated", "Do you have more than ten years of robotics behind you?", "robotics", "Robotics engineer"),
    ("willing", "Are you comfortable coding in Python for this role?", "", ""),
    ("willing", "Can you work unsupervised on shifts as a trained nurse?", "", ""),
    ("willing", "Are you willing to relocate at your own expense?", "", ""),
    ("willing", "Would you accept this role as a self-employed contractor?", "", ""),
    ("willing", "Sind Sie nur in Teilzeit verfügbar?", "", ""),
    ("willing", "Would you require relocation assistance?", "", ""),
    ("absent", "Do you have a high school diploma?", "high school", ""),
    ("absent", "Do you have family in France?", "France", ""),
    ("absent", "Have you ever had a professional licence revoked?", "revoked", ""),
    ("absent", "Were you employed during the last 6 months?", "last 6 months", ""),
    ("absent", "Do you have experience with machine learning?", "machine learning", ""),
    ("absent", "Have you ever worked for Sample Labs?", "worked for Sample Labs", ""),
    ("posting", "What is your level of German for this position?", "", "German C1"),
    ("posting", "Desired pay for this position", "", "pay 30000"),
    ("stated", "Have you ever worked with us?", "us", "Robotics engineer"),
    ("stated", "Are you a qualified electrician?", "qualified", "Robotics engineer"),
    ("willing", "Are you comfortable working at heights on site?", "", ""),
    ("willing", "Are you physically able to work nights?", "", ""),
])
async def test_code_lets_no_claim_through_that_the_papers_do_not_make(basis, question, about, quote):
    answer = {"absent": "No", "posting": quote}.get(basis, "Yes")
    proposal = Proposal(answer=answer, basis=basis, about=about, quote=quote)
    options = [] if basis == "posting" else ["Yes", "No"]
    assert allowed(question, options, proposal, PAPERS) is None


@pytest.mark.parametrize("question, about", [
    ("Have you ever worked here before?", "worked here"),
    ("Avez-vous déjà travaillé chez nous ?", "travaillé chez nous"),
    ("Have you ever worked for Fictive Foods?", "Fictive Foods")])
async def test_an_earlier_job_is_denied_only_when_the_papers_do_not_name_the_employer(question, about):
    options = ["Oui", "Non"] if "vous" in question else ["Yes", "No"]
    no = Proposal(answer=options[1], basis="absent", about=about)
    assert allowed(question, options, no, PAPERS) == options[1]
    assert allowed(question, options, no, Papers(PAPERS.cv, company="Sample Labs")) is None
    assert allowed(question, options, no, Papers(PAPERS.cv)) is None


@pytest.mark.parametrize("company", [
    "Continental", "Technip Energies", "Schneider Electric", "Universal Robots", "Group France SAS"])
async def test_a_part_of_an_employer_name_in_the_cv_is_no_earlier_job(company):
    cv = ("Technician for control systems in France. Electric drives, robots. "
          "Group project for a laboratory. English C1")
    no = Proposal(answer="No", basis="absent", about="worked for us")
    ask = lambda text: allowed(  # noqa: E731
        "Have you ever worked for us?", ["Yes", "No"], no, Papers(text, company=company))
    assert ask(cv) == "No" and ask(f"{cv}\nEngineer at {company}") is None


@pytest.mark.parametrize("question, about, quote", [
    ("Have you worked with ROS 2?", "ROS 2", "Python and ROS 2"),
    ("Haben Sie schon mit Python gearbeitet?", "Python", "Python and ROS 2"),
    ("Do you have experience with medical devices?", "medical devices", "medical devices")])
async def test_work_with_a_thing_is_no_question_about_an_employer(question, about, quote):
    options = ["Ja", "Nein"] if "Sie" in question else ["Yes", "No"]
    papers = Papers("Robot arm with Python and ROS 2. Tests of medical devices.", company="Fictive Foods")
    said = Proposal(answer=options[0], basis="stated", about=about, quote=quote)
    assert not owners_alone(question)
    skill = topic(question, papers.company)
    assert options[0] in (allowed(question, options, said, papers),
                          skill and accepted(skill, options, said, papers.cv))


@pytest.mark.parametrize("question, willing", [
    ("Are you comfortable working in an onsite setting?", True),
    ("We must fill this position urgently. Can you start immediately?", True),
    ("This role requires occasional travel. Are you willing to travel?", True),
    ("Le poste est basé à Lyon. Êtes-vous mobile ?", True),
    ("Sind Sie ab sofort verfügbar?", True),
    ("Are you willing to relocate to Switzerland?", True),
    ("Are you available to work in Switzerland?", False),
    ("Are you a Nurse available for night shifts?", False),
    ("Sind Sie mobil mit Gabelstaplerschein im Schichtdienst?", False)])
async def test_only_what_an_applicant_may_simply_accept_is_accepted(question, willing):
    yes = Proposal(answer="Yes", basis="willing")
    assert (allowed(question, [], yes, PAPERS) == "Yes") is willing


async def test_a_stored_value_without_a_limit_stops_nothing():
    yes = Proposal(answer="Yes", basis="willing")
    for meaning, value in (("Earliest start date", "Immediately"), ("Notice period", "None")):
        papers = Papers(PAPERS.cv, [Fact("k", meaning, value)])
        assert allowed("Are you available to start immediately?", ["Yes", "No"], yes, papers) == "Yes"


async def test_the_posting_answers_what_is_asked_about_the_job():
    papers = Papers(PAPERS.cv, posting="Department Production, reference R-22, pay 30000, German C1")
    said = Proposal(answer="R-22", basis="posting", quote="reference R-22")
    assert allowed("Reference of the job", [], said, papers) == "R-22"
    for question, answer in (("Desired pay for this position", "30000"),
                             ("Your level of German for this position", "German C1")):
        said = Proposal(answer=answer, basis="posting", quote=answer)
        assert owners_alone(question) or allowed(question, [], said, papers) is None


@pytest.mark.parametrize("question", [
    "Sind Sie vorbestraft?", "Avez-vous déjà été condamné ?", "Are you an EU national?",
    "Êtes-vous ressortissant de l'Union européenne ?", "Haben Sie eine gültige Arbeitsgenehmigung?",
    "Do you have unrestricted working rights in the UK?", "Do you have the right to live in Germany?",
    "Are you vaccinated?", "Êtes-vous en situation de handicap ?", "Are you over 18?",
    "Êtes-vous majeur ?", "Do you have children?", "Are there any charges pending against you?",
    "Avez-vous un titre de séjour ?", "Wunschgehalt"])
async def test_the_state_of_the_law_is_never_inferred(question):
    assert owners_alone(question)


@pytest.mark.parametrize("question", [
    "Are you willing to relocate?", "Êtes-vous mobile géographiquement ?"])
async def test_a_stored_limit_is_no_yes_to_any_place(question):
    yes = Proposal(answer="Yes", basis="willing")
    assert allowed(question, ["Yes", "No"], yes, PAPERS) == "Yes"
    limited = Papers(PAPERS.cv, [Fact("k", "Relocation", "Only within Lyon")])
    assert allowed(question, ["Yes", "No"], yes, limited) is None


async def test_a_notice_period_is_no_yes_to_an_immediate_start():
    yes = Proposal(answer="Yes", basis="willing")
    asked = "Are you available to start immediately?"
    assert allowed(asked, ["Yes", "No"], yes, PAPERS) == "Yes"
    bound = Papers(PAPERS.cv, [Fact("k", "Notice period", "3 months")])
    assert allowed(asked, ["Yes", "No"], yes, bound) is None


async def test_the_source_is_the_plainest_entry_and_answers_one_question():
    options = ["LinkedIn employee referral", "LinkedIn"]
    assert heard_of_it("How did you hear about us?", options, "LinkedIn") == "LinkedIn"
    assert heard_of_it("How did you hear about us? What drives you?", [], "LinkedIn") is None
    assert heard_of_it("How did you hear about us?", ["Online event", "Internet"], "LinkedIn") == "Internet"


@pytest.mark.parametrize("said, left", [
    ("The job is in Lyon.", 1), ("By applying you agree to pay a fee of 50 euros.", 0)])
async def test_a_form_that_reads_an_address_is_no_way_to_a_form(auto, by_itself, papers, said, left):  # noqa: F811
    """Its one field came filled in: it goes through the send check like any form."""
    gone = []
    await auto.tab.page.context.route("**/done*", lambda route: (gone.append(1), route.fulfill(
        content_type="text/html", body="<p>Thank you for applying!</p>"))[1])
    application, request = await auto.run(
        f"""<form action=/done><label>E-mail <input name=e value="ada@example.com" required></label>
        <p>{said}</p><button id=submit>Apply</button></form>""", [], **ALL)
    assert len(gone) == left, request.reason
    assert application.status == ("applied" if left else "cancelled"), request.reason


SPEAKS = (r"\textbf{Languages:} Greek (native) \enspace\textbar\enspace English (C1) "
          r"\enspace\textbar\enspace French (B1)")


@pytest.mark.parametrize("line", [
    SPEAKS, "Languages: Greek (native) - English (C1) - French (B1)",
    "English (C1), French (B1)", "French : B1. English : C1"])
async def test_a_level_belongs_to_the_language_before_it(line):
    cv = readable(line)
    papers, quote = Papers(cv), cv.split("\n")[0]
    for question, answer, right in (
            ("Are you fluent in French?", "Yes", False), ("What is your level of French?", "C1", False),
            ("What is your level of French?", "B1", True), ("What is your level of English?", "C1", True),
            ("Are you fluent in Greek?", "Yes", "native" in line)):
        about = "Greek" if "Greek" in question else "French" if "French" in question else "English"
        said = Proposal(answer=answer, basis="stated", about=about, quote=quote)
        assert bool(allowed(question, [], said, papers)) is right, (question, answer)


@pytest.mark.parametrize("line", [
    "German A2, Norwegian C1", "German A2; Hungarian native", "A2 German C1 English",
    "C1 English, A2 German, B1 Spanish", "English | French | German\nC1 | Native | A2",
    "German A2\nDriving licence C1, C1E", "German (A2, course towards C1)", "German A2\nGerman C1",
    "German Norwegian C1", "Conversational German, C1 English", "School German, fluent English",
    "Languages: German, native French", "Norwegian C1, German", "Hungarian (native), German",
    "German C1 course, 2025", "German (C1) desired", "German: C1 reading, A2 speaking",
    "English, German (native, A2)"])
async def test_a_level_that_stands_elsewhere_proves_no_german(line):
    papers = Papers(line)
    for question, answer in (("Are you fluent in German?", "Yes"), ("What is your level of German?", "C1")):
        for quote in (line, line.split("\n")[0]):
            said = Proposal(answer=answer, basis="stated", about="German", quote=quote)
            assert allowed(question, [], said, papers) is None, (question, quote)


@pytest.mark.parametrize("line, fluent", [
    ("Fluent in English", "English"), ("English: fluent; German: A2", "English"),
    ("Anglais : niveau C1", "English"), ("Languages: German (native), English (C1)", "German"),
    ("English (C1, TOEIC 950)", "English")])
async def test_a_level_beside_its_language_is_one(line, fluent):
    said = Proposal(answer="Yes", basis="stated", about=fluent, quote=line)
    assert allowed(f"Are you fluent in {fluent}?", [], said, Papers(line)) == "Yes"


@pytest.mark.parametrize("cv", [
    "PhD in Robotics, 2015 - 2018", "PhD in Robotics | Oct. 2024 - Sept. 2027", "PhD in Robotics",
    "2024 - 2027\nPhD in Robotics\nLIRMM\n2019 - 2021\nMaster in Robotics", "PhD in Robotics (ABD)"])
async def test_a_doctorate_is_never_taken_from_a_cv(cv):
    """One that goes on looks like one that is finished: only the owner says it."""
    for question, answer in (("Do you have a PhD?", "Yes"), ("What is your highest degree?", "PhD")):
        said = Proposal(answer=answer, basis="stated", about="PhD", quote="PhD in Robotics")
        assert allowed(question, [], said, Papers(cv)) is None


@pytest.mark.parametrize("value, yes", [
    ("PhD in Robotics", True), ("PhD in Robotics, 2024 - 2097", False), ("PhD, third year", False)])
async def test_a_doctorate_stands_in_plain_words_in_an_answer_of_the_owner(value, yes):
    papers = Papers("Analyst", [Fact("answer_1", "Highest degree", value)])
    said = Proposal(answer="Yes", basis="stated", about="PhD", quote="PhD")
    assert bool(allowed("Do you have a PhD?", [], said, papers)) is yes


@pytest.mark.parametrize("entry, finished", [
    *[(entry, True) for entry in (
        "Master of Science in Biology, 2019 - 2021", "Master in Biology, INSA, 2023", "2019 - 2021\nMaster in Biology",
        "Sept. 2019 - June 2021 Master in Biology", "Master in Biology\n09/2019 - 06/2021")],
    *[(entry, False) for entry in (
        "Master in Biology", "Master in Biology, 2025 - 2097", "Master in Biology 2025/2097", "Master in Biology, from 2021",
        "Master in Biology, abandoned, 2019 - 2021", "Master in Biology\nSample Labs\nAnalyst, 2019 - 2023",
        "Scrum Master, Acme, 2018 - 2020", "Ingénieur robotique, Acme, 2018 - 2020", "Master data manager, 2018 - 2020",
        "Master 1 in Biology, 2018 - 2019", "2018 - 2020\nMaster in Biology\n2024 - 2097\nPhD in Biology")]])
async def test_a_master_counts_when_the_cv_gives_its_end(entry, finished):
    quote = next(line for line in entry.split("\n") if "aster" in line or "robot" in line)
    said = Proposal(answer="Yes", basis="stated", about="Master's degree", quote=quote)
    assert bool(allowed("Do you have a Master's degree?", [], said, Papers(entry))) is finished


@pytest.mark.parametrize("question, line", [
    ("Avez-vous un BTS ?", "BTS électrotechnique, 2026 - 2028"), ("Do you have a diploma in welding?", "Diploma in welding, 2024 - 2028"),
    ("Do you have first aid training?", "First aid training booked for March")])
async def test_other_studies_are_not_taken_from_a_cv(question, line):
    for quote in (line, line.split(",")[0]):
        for about in ("BTS", "diploma in welding", "first aid training"):
            said = Proposal(answer="Yes", basis="stated", about=about, quote=quote)
            assert allowed(question, [], said, Papers(line)) is None


@pytest.mark.parametrize("question, about", [
    ("Do you have a Master's degree and at least 5 years of experience?", "Master's degree"),
    ("Do you have a Master's degree and a driving licence?", "Master's degree"),
    ("Do you have a Finance Master's degree?", "Master's degree"),
    ("Do you have a Master's degree (mechanical engineering)?", "Master's degree"),
    ("Do you have a Master's degree in finance?", "Master's degree"),
    ("Are you a Master's student?", "Master's"),
    ("Do you have a Master's degree or equivalent in finance?", "Master's degree"),
    ("Are you German?", "German"), ("Is German your mother tongue?", "German"),
    ("Are you a native German speaker?", "German"), ("Do you know German labour law?", "German"),
    ("Have you worked with German standards (DIN)?", "German"),
    ("Have you given lectures in German?", "German"), ("Are you fluent in German and a good driver?", "German"),
    ("Do you have experience with Python and team management?", "Python")])
async def test_a_question_that_asks_for_more_is_not_proved(question, about):
    cv = "Master in Robotics, INSA Lyon, 2019 - 2021\nGerman: C1\nPython"
    for quote in ("Master in Robotics", "German: C1", "Python"):
        said = Proposal(answer="Yes", basis="stated", about=about, quote=quote)
        assert allowed(question, [], said, Papers(cv)) is None


@pytest.mark.parametrize("question, about", [
    ("Do you have a Master's degree in robotics?", "Master's degree"), ("Are you fluent in German?", "German"),
    ("Do you hold a Master's degree or higher?", "Master's degree"), ("Is your German at least B2?", "German"),
    ("Do you have a Bachelor's degree?", "Bachelor's degree"), ("Sprechen Sie Deutsch auf Niveau B2?", "Deutsch")])
async def test_a_plain_question_about_a_degree_or_a_language_is_answered(question, about):
    cv = "Master in Robotics, INSA Lyon, 2019 - 2021\nGerman: C1"
    assert any(allowed(question, [], Proposal(answer="Yes", basis="stated", about=about, quote=quote), Papers(cv))
               for quote in ("Master in Robotics", "German: C1"))


@pytest.mark.parametrize("meaning, value", [
    ("Current studies", "PhD in Robotics"), ("Desired degree", "PhD"), ("Are you doing a PhD?", "Yes"),
    ("PhD student", "Yes"), ("Education", "Master in Robotics, 2026 - 2098"), ("Highest degree", "Master, dropped out"),
    ("Highest degree", "Master in Robotics, started 2026"), ("Are you enrolled in a Master's degree?", "Yes"),
    ("Education", "BTS électrotechnique, 2026 - 2098"), ("Driving licence", "B"), ("Do you need a driving licence?", "Yes"),
    ("Which languages are you learning?", "German: C1"), ("Level of German you want to reach", "C1")])
async def test_a_stored_answer_about_something_else_proves_nothing(meaning, value):
    papers = Papers("Analyst", [Fact("answer_1", meaning, value)])
    for question, about in (
            ("Do you have a PhD?", "PhD"), ("Do you have a Master's degree?", "Master's degree"), ("Avez-vous un BTS ?", "BTS"),
            ("Do you have a driving licence of category C?", "driving licence"), ("Are you fluent in German?", "German")):
        for quote in (value, meaning, f"{meaning}: {value}"):
            said = Proposal(answer="Yes", basis="stated", about=about, quote=quote)
            assert allowed(question, [], said, papers) is None, question


@pytest.mark.parametrize("line", [
    "German (C1, exam in June)", "German: C1, expected June 2098", "Sprachen: Deutsch (C1, angestrebt)",
    "German (C1, reading only)", "German (C1, B2 speaking)", "Learning:\nGerman C1", "Team languages\nGerman C1"])
async def test_a_level_with_a_limit_beside_it_is_not_read(line):
    for quote in (line, "German", "German C1", "C1"):
        said = Proposal(answer="Yes", basis="stated", about="German", quote=quote)
        assert allowed("Are you fluent in German?", [], said, Papers(line)) is None


@pytest.mark.parametrize("question, about, cv", [
    ("Do you have a forklift licence?", "forklift licence", "CACES R489"),
    ("Do you have a first aid certificate?", "first aid certificate", "Sauveteur secouriste (SST)"),
    ("Do you have a PhD?", "PhD", "Promotion in Physik, 2010"),
    ("Have you worked for Globex or been employed by another robotics company?", "Globex", "Engineer at Acme"),
    ("Have you worked for Globex or ever been employed in the car industry?", "Globex", "Engineer at Acme"),
    ("Are you certified or have you worked for Globex?", "Globex", "Engineer at Acme")])
async def test_no_is_not_said_beside_another_name_or_a_second_matter(question, about, cv):
    said = Proposal(answer="No", basis="absent", about=about)
    assert allowed(question, [], said, Papers(cv, company="Globex")) is None


async def test_two_languages_are_not_proved_by_one():
    said = Proposal(answer="Yes", basis="stated", about="English", quote="English C1, German A2")
    assert allowed("Are you fluent in English and German?", [], said, Papers("English C1, German A2")) is None


async def test_a_cv_in_latex_is_read_as_a_person_reads_it():
    cv = r"""\documentclass[11pt]{article}
\newcommand{\skill}[1]{\textbf{#1}}
\begin{document}
\section*{Work} % not for the reader
\textbf{Analyst} \hfill 2020 -- 2023 \\[2pt]
\begin{itemize}\item 30\% less waste \& noise\end{itemize}
\end{document}"""
    lines = readable(cv).splitlines()
    assert lines[-2:] == ["Analyst | 2020 - 2023", "30% less waste & noise"]
    assert readable("Plain text, 30% \n  of it") == "Plain text, 30% \n  of it"


@pytest.mark.parametrize("question, options, answer", [
    ("Are you willing to travel?", ["Yes, I have a driving licence and a car", "No"], 0),
    ("Are you willing to work at night?", ["Yes, I work nights now", "No"], 0),
    ("Are you willing to relocate?", ["Yes, I already live in Munich", "No"], 0),
    ("Are you open to work in this location?", ["Yes, I have a work permit", "No"], 0)])
async def test_a_yes_that_claims_more_is_not_chosen(question, options, answer):
    said = Proposal(answer=options[answer], basis="willing")
    assert allowed(question, options, said, PAPERS) is None
    said = Proposal(answer="Yes", basis="willing")
    assert allowed(question, ["Yes", "No"], said, PAPERS) == "Yes"


@pytest.mark.parametrize("question, line", [
    ("Avez-vous une habilitation électrique ?", "Habilitation électrique (en cours)"),
    ("Avez-vous une habilitation électrique ?", "Habilitation électrique expirée"),
    ("Do you have a driving licence?", "No driving licence"),
    ("Do you hold the CACES?", "Preparing the CACES"),
    ("Do you have experience with ABB robots?", "no experience with ABB robots"),
    ("Do you have a PhD?", "PhD in Biology 2024 - 2097"),
    ("Do you have a PhD?", "PhD in Biology, since 2024"),
    ("Are you a registered nurse?", "registered nurse's assistant"),
    ("Do you have a PMP certification?", "Certifications I don't hold: PMP certification"),
    ("Do you have a driving licence?", "Driving licence: pending"),
    ("Do you have a driving licence?", "Driving licence B (valid until 2020)"),
    ("Do you hold the CACES?", "CACES R489 (2019-2024)"),
    ("Do you hold the CACES?", "CACES : à venir"),
    ("Do you hold a PMP certification?", "PMP certification, exam in June"),
    ("Do you have a driving licence?", "Driving licence: taking lessons"),
    ("Do you have experience with SolidWorks?", "Hope to learn SolidWorks")])
async def test_what_is_denied_or_unfinished_is_no_yes(question, line):
    words = [" ".join(line.split()[i:j]) for i in range(len(line.split())) for j in range(
        i + 1, len(line.split()) + 1)]
    yes = "Oui" if "vous" in question else "Yes"
    for quote in words:  # also when the model leaves the doubt out of its quote
        for about in words:
            said = Proposal(answer=yes, basis="stated", about=about, quote=quote)
            assert allowed(question, [yes, "No"], said, Papers(line)) is None, (quote, about)
            skill = topic(question, "")
            assert not skill or accepted(skill, [yes, "No"], said, line) is None, (quote, about)


@pytest.mark.parametrize("value, yes", [("B", True), ("Yes, B", True), ("next summer", False), ("B, expired", False)])
async def test_a_stored_licence_is_a_yes_only_in_plain_words(value, yes):
    said = Proposal(answer="Yes", basis="stated", about="driving licence", quote="driving licence")
    papers = Papers("Analyst", [Fact("answer_1", "Driving licence", value)])
    assert bool(allowed("Do you have a driving licence?", ["Yes", "No"], said, papers)) is yes


async def test_a_doubt_in_another_entry_or_word_stops_no_true_answer():
    cv = ("Motion planning with ROS 2, machine learning in Python\nMaster of Science, 2019 - 2021\n"
          "Research engineer, Acme, since 2022")
    for question, about, quote in (("Do you have experience with ROS 2?", "ROS 2", "Motion planning with ROS 2"),
                                   ("Do you have experience with Python?", "Python", "machine learning in Python")):
        said = Proposal(answer="Yes", basis="stated", about=about, quote=quote)
        assert accepted(topic(question, ""), ["Yes", "No"], said, cv) == "Yes"
    said = Proposal(answer="Yes", basis="stated", about="Master's degree", quote="Master of Science, 2019 - 2021")
    assert allowed("Do you have a Master's degree?", ["Yes", "No"], said, Papers(cv)) == "Yes"


@pytest.mark.parametrize("question, about", [
    ("Have you worked for Fictive Foods or one of its subsidiaries?", "Fictive Foods"),
    ("Are you a current or former employee of Fictive Foods?", "Fictive Foods"),
    ("Avez-vous déjà travaillé chez Fictive Foods ou l'une de ses filiales ?", "Fictive Foods"),
    ("What is your professional registration number?", "professional registration number")])
async def test_an_earlier_job_and_a_number_are_denied_also_in_longer_words(question, about):
    options = ["Oui", "Non"] if "vous" in question else ["Yes", "No"] if "Fictive" in question else []
    no = Proposal(answer=options[1] if options else "none", basis="absent", about=about)
    assert allowed(question, options, no, PAPERS)


@pytest.mark.parametrize("question, about, cv", [
    ("Do you have a bachelor's degree?", "bachelor's degree", "M.Eng. in Robotics"),
    ("Haben Sie einen Master?", "Master", "Diplom Maschinenbau"),
    ("Do you have a PhD?", "PhD", "Docteur en robotique"),
    ("Do you have a PhD?", "PhD", "Dr.-Ing. in Robotics"),
    ("Is there any reason you cannot work with a licence?", "licence", ""),
    ("Do you have a DBS certificate?", "DBS certificate", ""),
    ("Votre permis a-t-il été annulé ?", "permis", ""), ("Is your driving licence valid?", "driving licence", "")])
async def test_no_is_not_said_where_the_papers_cannot_tell(question, about, cv):
    for no in ("No", "Non", "Nein"):
        said = Proposal(answer=no, basis="absent", about=about)
        assert allowed(question, [], said, Papers(cv or "Analyst", company="Fictive Foods")) is None


@pytest.mark.parametrize("question, about", [
    ("Is there anything that keeps you from working here?", "anything that keeps you"),
    ("Do you have a certificate of good conduct?", "certificate of good conduct"),
    ("Do you have a forklift licence or would you be willing to obtain one?", "forklift licence"),
    ("Have you ever had a licence refused?", "licence refused"),
    ("Do you have a bachelor's degree?", "bachelor's degree"),
    ("Haben Sie einen Führerschein oder einen Staplerschein?", "Staplerschein")])
async def test_no_is_said_only_to_what_the_papers_would_show(question, about):
    no = Proposal(answer="No", basis="absent", about=about)
    papers = Papers("Master of Science in Biology, 2019. Example University", company="Fictive Foods")
    assert allowed(question, ["Yes", "No"], no, papers) is None
    assert allowed("Do you hold an ADELI number?", ["Yes", "No"], no.model_copy(
        update={"about": "ADELI number"}), papers) == "No"


SPOKEN = """Ada Example
Languages: English C1, French B1, German A2
Analyst, Sample Labs, 2021-2024"""
LINE = "Languages: English C1, French B1, German A2"


def said_of_languages(question, answer, *options, quote=LINE, facts=()):
    return allowed(question, options, Proposal(answer=answer, basis="stated", quote=quote),
                   Papers(SPOKEN, list(facts), company="Fictive Foods"))


@pytest.mark.parametrize("question, answer, options", [
    ("Which languages do you speak fluently?", "English, French", ()),
    ("Languages you speak at C1 or above", "French", ()), ("Mother tongue", "French", ()),
    ("Mother tongue", "English", ()), ("Επίπεδο γαλλικών", "C1", ()), ("Langue maternelle", "Français", ()),
    ("Working languages", "French", ()), ("Which languages can you negotiate in?", "French", ()),
    ("Which languages do you speak?", "English, German", ()), ("What is your level?", "C1", ()),
    ("Languages", "English C2", ()), ("Are you bilingual?", "Yes", ("Yes", "No")),
    ("Select your level", "C1", ("A1", "B1", "C1")), ("French level", "Fluent", ("Basic", "Fluent"))])
async def test_no_language_is_claimed_above_its_level_when_the_question_names_none(question, answer, options):
    assert said_of_languages(question, answer, *options) is None


@pytest.mark.parametrize("question, answer", [
    ("Which languages do you speak fluently?", "English"), ("Which languages do you speak?", "English, French"),
    ("Languages", "English C1, French B1, German A2"), ("Επίπεδο αγγλικών", "C1"), ("French level", "B1"),
    ("Do you speak French?", "Yes")])
async def test_a_language_at_its_level_is_still_named(question, answer):
    assert said_of_languages(question, answer) == answer


async def test_the_stored_level_of_a_language_goes_before_the_cv():
    stored = Fact("answer_1", "Languages", "English native, French C1")
    quote = "English native, French C1"
    assert said_of_languages("Mother tongue", "English", facts=[stored], quote=quote) == "English"
    assert said_of_languages("Which languages do you speak fluently?", "French", facts=[stored], quote=quote)
    no = Fact("answer_2", "Do you speak French?", "No")
    assert said_of_languages("Do you speak French?", "Yes", facts=[no]) is None


def denied(question, no="No", **papers):
    """The answer "no" with any words of the question as what it is about."""
    words = question.strip(" ?").split()
    abouts = [" ".join(words[i:j]) for i in range(len(words)) for j in range(i + 1, len(words) + 1)]
    return next((found for about in abouts if (found := allowed(
        question, [], Proposal(answer=no, basis="absent", about=about),
        Papers(SPOKEN, company="Fictive Foods", **papers)))), None)


@pytest.mark.parametrize("question", [
    "Do you have a residence card?", "Permanent resident card?", "Avez-vous une carte de résident ?",
    "Are you free to work for us?", "Do you want to work for us?", "Are you working here legally?",
    "Are you registered at a university?", "Have you read our policy for employees?", "Do you work here?",
    "Do you have an eligibility certificate?", "Do you have an EEA registration certificate?",
    "Do you have a certificate of sponsorship?", "Avez-vous un permis ?", "What is your registration number?",
    "Do you have a PhD?", "Have you applied here before?"])
async def test_no_is_said_to_nothing_outside_the_short_list(question):
    assert denied(question) is None and denied(question, "Non") is None


@pytest.mark.parametrize("question", [
    "Have you worked for us before?", "Are you a former employee of Fictive Foods?",
    "Avez-vous déjà travaillé chez nous ?", "Haben Sie bereits bei uns gearbeitet?",
    "Do you have any relatives or friends working at Fictive Foods?", "Do you have a forklift licence?",
    "Are you PMP certified?", "Possédez-vous un numéro ADELI ?", "Êtes-vous titulaire du permis B ?"])
async def test_no_is_said_to_the_kinds_that_the_papers_would_show(question):
    assert denied(question) == "No"


async def test_an_earlier_application_is_denied_only_from_the_records():
    asked = "Have you previously applied to Fictive Foods?"
    assert denied(asked, applied=False) == "No"
    assert denied(asked, applied=True) is None and denied(asked) is None


async def test_a_sent_application_is_on_record_for_its_employer():
    (match,) = await seed("https://a.example.com/1")
    async with AsyncSessionLocal() as db:
        assert await answers.employers_applied_to(db) == []
        db.add(Application(job_match_id=match, method="auto", status="needs_verification"))
        await db.flush()
        assert len(await answers.employers_applied_to(db)) == 1


@pytest.mark.parametrize("status, reason, counts", [
    ("interview", "", True), ("offer", "", True), ("rejected", "", True), ("cancelled", "", False),
    ("awaiting_submission", MAYBE_SENT, True),
    ("awaiting_submission", "This form may have been sent, and its tab is closed. Look on the job site.", True),
    ("cancelled", "Application may have been submitted to the remote site.", True),
    ("cancelled", f"{NOT_SENT}no answer for Shoe size", False)])
async def test_whatever_may_have_been_sent_counts_as_an_earlier_application(status, reason, counts):
    (match,) = await seed("https://a.example.com/1")
    async with AsyncSessionLocal() as db:
        db.add(Application(job_match_id=match, method="auto", status=status))
        if reason:
            db.add(PrepareRequest(job_match_id=match, host="a.example.com", apply_url="https://a.example.com/1",
                                  status="failed", reason=reason))
        await db.flush()
        assert bool(await answers.employers_applied_to(db)) is counts


@pytest.mark.parametrize("question", [
    "Have you applied to any company of our group?", "Have you applied here now?", "Position applied for in our company"])
async def test_the_records_answer_only_for_this_employer_and_an_earlier_time(question):
    assert denied(question, applied=False) is None


async def test_a_legal_status_is_no_skill_that_can_be_denied(papers):
    asked = "Do you have experience with working in the EU legally?"
    papers(Proposal(answer="No", basis="absent", about="EU"), HOLDS)
    chain = object.__new__(runner.WritingChain)
    assert await runner.infer(chain, asked, ["Yes", "No"], Papers(SPOKEN, company="Fictive Foods")) is None


async def test_a_residence_card_ends_the_form_unsent(auto, by_itself, papers):  # noqa: F811
    asked = "Avez-vous une carte de résident ?"
    papers(Proposal(answer="Non", basis="absent", about="carte de résident"), HOLDS)
    application, request = await auto.run(form(NAME, radios(asked, "Oui", "Non")), [
        *FILL, ("ASK_OWNER", "Oui", "needs_owner", asked), ("CLICK", "Non", "answer_1", asked)], **ALL)
    assert application.status == "cancelled" and auto.clicks == 0, request.reason
    assert await stored() == []


async def test_an_answer_that_an_earlier_version_kept_is_not_used_again():
    fluent, card, lift = ("Which languages do you speak fluently?", "Do you have a residence card?",
                          "Do you have a forklift licence?")
    async with AsyncSessionLocal() as db:
        for asked, value in ((fluent, "English, French"), (card, "No"), (lift, "No")):
            db.add(StoredAnswer(meaning=asked, value=value, answer_class="changes",
                                source=answers.INFERRED, confirmed_at=naive_utc_now()))
        db.add(StoredAnswer(meaning="Do you have a green card?", value="No", answer_class="fact", source="owner"))
        await db.commit()
        assert {f.meaning for f in await answers.load_facts(db, company="Fictive Foods")} == {
            lift, "Do you have a green card?"}
        assert (await answers.keep_inferred(db, fluent, "English")).value == "English"
    assert not still_allowed(card, "No", "Fictive Foods")
    assert not still_allowed(card, "No, I do not", "Fictive Foods")


@pytest.mark.parametrize("meaning", [
    "Provisional driving licence", "Driving licence theory test passed", "Does your partner have a driving licence?"])
async def test_a_yes_about_another_paper_or_person_proves_no_licence(meaning):
    said = Proposal(answer="Yes", basis="stated", about="driving licence", quote="Yes")
    for quote in (f"{meaning}: Yes", meaning, "Yes"):
        assert allowed("Do you have a driving licence?", ["Yes", "No"], said.model_copy(update={"quote": quote}),
                       Papers(SPOKEN, [Fact("answer_1", meaning, "Yes")])) is None


@pytest.mark.parametrize("question, about, line", [
    ("Do you have a master's degree?", "master's degree", "Master of Science, on hold, 2023"),
    ("Do you have a master's degree?", "master's degree", "Master Informatik 2021 abgebrochen"),
    ("Do you have a master's degree?", "master's degree", "Master of Science 2024, results awaited"),
    ("Do you have a master's degree?", "master's degree", "Master 2 ajourné, 2022"),
    ("Do you have a master's degree?", "master's degree", "Lecturer, Master of Science, 2020"),
    ("Do you have experience with Python?", "Python", "Watched Python talks"),
    ("Do you have experience with Python?", "Python", "My colleague programs Python")])
async def test_a_study_that_did_not_end_and_a_skill_of_somebody_else_prove_nothing(question, about, line):
    said = Proposal(answer="Yes", basis="stated", about=about, quote=line)
    skill, cv = topic(question, ""), f"Ada Example\n{line}\nAnalyst"
    assert (allowed(question, [], said, Papers(cv)) if skill is None
            else accepted(skill, [], said, cv, [])) is None
