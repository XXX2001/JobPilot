"""The stops of 2027-01-01 that were not needed: entry buttons, open questions, the years list."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from backend.applier import answers, experience
from backend.applier.harness import agent
from backend.applier.harness import infer as inference
from backend.applier.harness.form_model import Fact
from backend.applier.harness.infer import Proposal, Review
from backend.database import AsyncSessionLocal
from backend.models.assist import StoredAnswer
from tests.test_autopilot_send import FILL, NAME, auto, form  # noqa: F401
from tests.test_harness_facts import page, run, short_handoffs  # noqa: F401
from tests.test_harness_one_tab import Posting
from tests.test_harness_runner import browser, offline, tab  # noqa: F401

CV = "Laboratory Analyst. Water analysis by HPLC for 2 years. Thesis in food science."
SHOW = "document.getElementById('f').hidden=false"
STEPS = [("CLICK", "Postuler", "none"), ("TYPE_TEXT", "Known", "known")]


async def posting(page, script, button="<button type=button>Postuler</button>"):  # noqa: F811
    """A job page whose button runs *script*. Returns every request that was not a plain read."""
    sent = []

    async def serve(route):
        if route.request.method != "GET":
            sent.append(route.request.url)
        await route.fulfill(content_type="text/html; charset=utf-8", body=(
            "<script>window.sent=0</script><h1>Technicien</h1>" + button
            + "<div id=f hidden><label>Known<input></label></div>"
            + f"<script>document.querySelector('button').onclick=()=>{{{script}}}</script>"))

    await page.unroute("**/*")
    await page.context.route("**/*", serve)
    await page.goto("https://employer.invalid/offre")
    return sent


@pytest.mark.asyncio(loop_scope="module")
@pytest.mark.parametrize("button", [
    "<button type=button>Postuler</button>", "<button type=submit>Postuler</button>"])
async def test_a_button_that_only_opens_the_form_is_pressed(page, button):  # noqa: F811
    sent = await posting(page, SHOW, button)
    result = await run(page, models=[Posting(STEPS)])
    assert len(result.typed) == 1 and result.stop == "ready", result
    assert sent == [] and not result.maybe_sent


@pytest.mark.asyncio(loop_scope="module")
async def test_one_field_for_something_else_does_not_hide_the_button(page):  # noqa: F811
    await posting(page, SHOW, "<button type=submit>Postuler</button><form method=post>"
                  "<label>Newsletter<input type=email></label></form>")
    result = await run(page, models=[Posting(STEPS)])
    assert len(result.typed) == 1, result


@pytest.mark.asyncio(loop_scope="module")
@pytest.mark.parametrize("script", [
    "fetch('/apply',{method:'POST',body:'profile'})",
    "navigator.sendBeacon('/apply','profile')",
    "const f=document.createElement('form');f.method='post';f.action='/apply';"
    "document.body.append(f);f.submit()",
])
async def test_a_button_that_sends_reaches_nobody_and_is_left_to_the_owner(
        page, monkeypatch, script):  # noqa: F811
    monkeypatch.setattr(agent, "_ENTRY_LOOKS", 3)
    sent = await posting(page, script)
    result = await run(page, models=[Posting(STEPS[:1])])
    assert sent == [] and result.stop == "submit_point", result
    assert "sending cut off" in result.press_why
    assert await page.locator("h1").inner_text() == "Technicien"  # the page is still there


@pytest.mark.asyncio(loop_scope="module")
async def test_statistics_do_not_keep_the_form_closed(page):  # noqa: F811
    sent = await posting(page, "fetch('/pageview',{method:'POST'});" + SHOW)
    result = await run(page, models=[Posting(STEPS)])
    assert sent == [] and len(result.typed) == 1


@pytest.mark.asyncio(loop_scope="module")
async def test_a_site_with_an_account_keeps_its_button(page, monkeypatch):  # noqa: F811
    async def account(key):
        return SimpleNamespace(key=key)
    monkeypatch.setattr("backend.applier.harness.accounts.find_account", account)
    await posting(page, SHOW)
    result = await run(page, models=[Posting(STEPS[:1])])
    assert result.stop == "submit_point" and not result.typed


# ── The years list ──────────────────────────────────────────────────────────

LIST = "Excel: 6; laboratory: 1; anything else: 1"
FACTS = [Fact("a", experience.MEANING, LIST)]


@pytest.mark.parametrize("question, years", [
    ("Depuis combien d’années utilisez-vous C (langage de programmation) ?", None),
    ("Depuis combien d’années utilisez-vous Excel (tableur) ?", "6"),
    ("How many years of experience do you have with HPLC?", "1"),  # the CV names it
    ("How many years of experience do you have with Kubernetes?", None),
    ("Combien d’années d’expérience avez-vous en tant que food science ?", "1"),
])
def test_anything_else_claims_only_what_the_cv_names(question, years):
    fact = experience.answer(question, FACTS, CV)
    assert (fact and fact.value) == years


class Listening(Posting):
    asked = ""

    async def complete_json(self, text, *args, **kwargs):
        self.asked += text
        return await super().complete_json(text, *args, **kwargs)


@pytest.mark.asyncio(loop_scope="module")
async def test_no_form_model_sees_the_years_list(page):  # noqa: F811
    await page.set_content("<script>window.sent=0</script><form><label>Known<input></label></form>")
    model = Listening([("TYPE_TEXT", "Known", "known")])
    await run(page, models=[model],
              facts=[*FACTS, Fact("known", "Known", "value")])
    assert model.asked and LIST not in str(model.asked)


# ── An inferred answer ──────────────────────────────────────────────────────

ASKED = "How many years of experience do you have with Kubernetes?"


@pytest.mark.parametrize("question, options, proposal, answer", [
    (ASKED, [], Proposal(answer="0", basis="absent"), "0"),
    (ASKED, [], Proposal(answer="2", basis="absent"), None),  # a claim without a proof
    (ASKED, [], Proposal(answer="2", basis="stated", quote="Kubernetes for 2 years"), None),
    ("Do you know HPLC?", ["Yes", "No"],
     Proposal(answer="Yes", basis="stated", quote="water analysis by HPLC"), "Yes"),
    ("Do you know HPLC?", ["Yes", "No"],
     Proposal(answer="Maybe", basis="stated", quote="water analysis by HPLC"), None),
    ("Is the site in Lyon?", ["Yes", "No"], Proposal(answer="No", basis="absent"), None),
    ("What is your expected salary?", [], Proposal(answer="0", basis="absent"), None),
    ("Do you have a disability?", ["Yes", "No"], Proposal(answer="No", basis="absent"), None),
    ("Have you got a criminal record?", ["Yes", "No"],
     Proposal(answer="No", basis="absent"), None),
    ("Do you accept the terms?", ["Yes", "No"],
     Proposal(answer="Yes", basis="stated", quote="Laboratory Analyst"), None),
    (ASKED, [], Proposal(), None),
])
def test_code_decides_what_an_inferred_answer_may_say(question, options, proposal, answer):
    assert inference.accepted(question, options, proposal, CV) == answer


class Papers:
    def __init__(self, *said):
        self.said, self.prompts = list(said), []

    async def generate_json(self, prompt, schema):
        self.prompts.append(prompt)
        answer = self.said.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


@pytest.mark.asyncio(loop_scope="module")
@pytest.mark.parametrize("said, value, calls", [
    ([Proposal(answer="0", basis="absent"), Review(holds=True)], "0", 2),
    ([Proposal(answer="0", basis="absent"), Review(holds=False, reason="x")], None, 2),
    ([Proposal(answer="3", basis="absent")], None, 1),
    ([TimeoutError()], None, 1),
    ([Proposal(answer="0", basis="absent"), TimeoutError()], None, 2),
])
async def test_both_looks_have_to_agree(said, value, calls):
    papers = Papers(*said)
    assert await inference.infer(papers, ASKED, [], cv_text=CV, facts=FACTS) == value
    assert len(papers.prompts) == calls and LIST not in "".join(papers.prompts)


@pytest.mark.asyncio(loop_scope="module")
@pytest.mark.parametrize("said, sent", [
    ([Proposal(answer="0", basis="absent"), Review(holds=True)], True),
    ([Proposal(answer="0", basis="absent"), Review(holds=False)], False),
])
async def test_autopilot_sends_an_inferred_answer_and_keeps_it(  # noqa: F811
        auto, monkeypatch, said, sent):  # noqa: F811
    papers = Papers(*said)

    async def context(job_id):
        return "Technician", "Example", CV
    monkeypatch.setattr("backend.applier.harness.runner._job_context", context)
    monkeypatch.setattr(
        "backend.applier.harness.runner.WritingChain.generate_json",
        lambda self, prompt, schema: papers.generate_json(prompt, schema))
    html = form(NAME, f'<label>{ASKED} <input name="k" required></label>')
    steps = [*FILL, ("ASK_OWNER", ASKED, "needs_owner")]
    if sent:
        steps.append(("TYPE_TEXT", ASKED, "answer_1"))
    application, request = await auto.run(html, steps)
    async with AsyncSessionLocal() as db:
        stored = list((await db.scalars(StoredAnswer.__table__.select())).all())
        rows = [(r.meaning, r.value, r.source) for r in
                (await db.execute(StoredAnswer.__table__.select())).all()]
    assert auto.clicks == (1 if sent else 0), request.reason
    assert rows == ([(ASKED, "0", answers.INFERRED)] if sent else []), stored


@pytest.mark.asyncio(loop_scope="module")
async def test_an_answer_of_the_owner_is_never_replaced(auto):  # noqa: F811
    async with AsyncSessionLocal() as db:
        await answers.save_answer(db, meaning=ASKED, value="4")
        assert await answers.keep_inferred(db, ASKED, [], "0", company="Example") is None
        other = await answers.keep_inferred(db, "Do you know SAP?", ["Yes", "No"], "No", company="Example")
        again = await answers.keep_inferred(db, "Do you know SAP?", ["Yes", "No"], "Yes", company="Example")
        assert (other.id, other.value, again.value) == (again.id, "No", "Yes")
        facts = await answers.load_facts(db, company="Example")
        row = await db.scalar(StoredAnswer.__table__.select().where(StoredAnswer.source == "inferred"))
        mine = await db.get(StoredAnswer, row)
        await answers.save_answer(db, meaning=mine.meaning, value="No", row=mine)
        assert mine.source == "owner"  # confirmed or changed: JobPilot no longer replaces it
        assert await answers.keep_inferred(
            db, mine.meaning, ["Yes", "No"], "Yes", company="Example") is None
    assert {f.value for f in facts if f.meaning == ASKED} == {"4"}
    assert any(f.meaning == "Do you know SAP?" for f in facts)
