"""Local reconstruction of the step from traces 102 and 103. Network access is blocked."""

import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from backend.applier import autopilot
from backend.applier.engine import ApplicantInfo
from backend.applier.harness import runner
from backend.applier.harness.denials import may_deny
from backend.applier.harness.form_model import Fact
from backend.applier.harness.infer import Papers, Proposal, Review, heard_of_it, infer
from backend.applier.harness.outcome import HarnessResult, ReadyReport
from backend.applier.harness.phone import device_type
from backend.applier.harness.runner import why_unsent
from backend.applier.harness.snapshot import observe
from backend.applier.harness.unattended import accepted_by_sending, unproven
from backend.applier.persona import home_country
from backend.models import StoredAnswer
from tests.test_autopilot_send import auto, by_itself, judging  # noqa: F401
from tests.test_harness_facts import (  # noqa: F401
    SEND,
    ScriptedModel,
    browser,
    content,
    page,
    run,
    short_handoffs,
)
from tests.test_harness_runner import offline, tab  # noqa: F401
from tests.test_prepare import rows

pytestmark = pytest.mark.asyncio(loop_scope="module")
FIXTURE = (Path(__file__).parent / "fixtures" / "harness" / "step_lists.html").read_text()
WORKED = ("Have you worked for Invented Robotics or any of it's subsidiaries as an employee, temporary, "
          "student worker or contractor?")
SOURCE, HOME, DEVICE = (f"{name} {shown} Required" for name, shown in (
    ("How Did You Hear About Us?", "Select One"), ("Country", "France"),
    ("Phone Device Type", "Select One")))
GREEK = "+30 690 555 0199"
FACTS = [Fact("first", "First name", "Ines"), Fact("phone", "Phone", GREEK),
         Fact("device", "Phone device type", "Mobile")]
SOURCES = ["Agency", *(f"Fair {n}" for n in range(12)), "Job Board", "University"]


class Model(ScriptedModel):
    """Answers from the top what it sees. It turns away from a list that shows no entry for it."""

    def __init__(self):
        super().__init__()
        self.opened = set()

    async def complete_json(self, text, *args, **kwargs):
        seen = json.loads(text.split("<page_data>", 1)[1].split("</page_data>", 1)[0])
        # Only what was done counts: a step can be dropped for an open list.
        self.opened |= {label for label in (SOURCE, HOME, DEVICE, "for: No") for past in seen["recent_actions"]
                        if label in past["action"]}
        self.steps = iter([self.choose(seen["elements"])])
        return await super().complete_json(text, *args, **kwargs)

    def choose(self, elements):
        able = {e["label"]: e for e in elements if e["operations"]}
        if any(e["role"] == "option" and e["label"] == "Mobile" for e in elements):
            return "CLICK", "Mobile", "device"
        for label in (SOURCE, HOME, DEVICE):
            if label in able and label not in self.opened and "CLICK" in able[label]["operations"]:
                return "CLICK", label, "none"
        if "No" in able and able["No"].get("checked") != "true" and "CLICK" in able["No"]["operations"]:
            return ("CLICK", "No", "before") if "for: No" in self.opened else (
                "ASK_OWNER", "No", "needs_owner")
        for label, fact in (("Given Name(s)*", "first"), ("Phone Number*", "phone")):
            if label in able and "TYPE_TEXT" in able[label]["operations"] and not able[label].get("value"):
                return "TYPE_TEXT", label, fact
        return ("DONE",)


def papers(answers, asked=None):
    """What the papers say, by question; *asked* keeps what they were asked."""
    async def infer(question, options, like):
        if asked is not None:
            asked.append((question, options))
        question = question.rstrip(" *")
        value = answers.get(question)
        value = value(options) if callable(value) else value
        return Fact("before" if question.startswith("Have you") else "once_" + str(abs(hash(question))),
                    question, value, by_jobpilot=True) if value else None
    return infer


ANSWERS = {"How Did You Hear About Us?": lambda options: heard_of_it(
    "How Did You Hear About Us?", options, "LinkedIn"), "Country": "Greece", WORKED: "No"}


async def shown(tab, **setup):
    await tab.set_content(FIXTURE.replace(
        "<script>\n", f"<script>window.setup={json.dumps(setup)};\n", 1))


async def at_press(tab):
    return await tab.evaluate("window.at || {...held, code: $('chosen').textContent, "
                              "phone: $('phone').value, first: $('first').value, before: "
                              "document.querySelector('[name=before]:checked')?.value ?? ''}")


async def test_the_whole_step_is_answered(page):
    await shown(page, source=SOURCES)
    asked = []
    facts = list(FACTS)
    result = await run(page, models=[Model()], facts=facts, infer=papers(ANSWERS, asked),
                       unattended=True)
    assert await at_press(page) == {
        "source": "Job Board", "home": "Greece", "device": "Mobile", "code": "Greece (+30)",
        "phone": "6905550199", "first": "Ines", "before": "false"}, (result.report, asked)
    (options,) = [o for q, o in asked if q == "How Did You Hear About Us?"]
    assert not unproven(result, facts)
    assert options == SOURCES  # all of them, and no prompt
    report = result.report
    assert report is None or not (report.missing or report.not_read_back), report
    assert not result.interrupted and not result.open_questions
    assert {a["question"]: a["value"] for a in result.answers_used}.items() >= {
        "Country": "Greece", "How Did You Hear About Us?": "Job Board",
        "Phone Device Type": "Mobile"}.items()


async def test_an_entry_can_open_a_further_part(page):
    await shown(page, source=["Agency", "Job Board"], nested={"Job Board": ["Indeed", "LinkedIn"]})
    await run(page, models=[Model()], facts=list(FACTS), infer=papers(ANSWERS), unattended=True)
    assert (await at_press(page))["source"] == "LinkedIn"


async def test_a_list_without_an_answer_is_closed_and_asked(page):
    """Nothing is chosen that no paper says, and the radio buttons below are in reach again."""
    await shown(page, source=["Agency", "University"])
    await page.evaluate("$('next').remove()")
    result = await run(page, models=[Model()], facts=list(FACTS), infer=papers(ANSWERS),
                       unattended=True, handoff_s=0.3)
    state = await at_press(page)
    assert state["source"] == "" and state["before"] == "false"
    assert await page.evaluate("document.querySelectorAll('.pop').length") == 0
    assert [q["question"] for q in result.open_questions] == ["How Did You Hear About Us?"]
    assert not any("covered" in m for m in result.report.missing), result.report


async def test_a_wrong_country_that_no_paper_corrects_is_held(page):
    await shown(page, source=SOURCES)
    answers = {k: v for k, v in ANSWERS.items() if k != "Country"}
    result = await run(page, models=[Model()], facts=list(FACTS), infer=papers(answers),
                       unattended=True, handoff_s=0.3)
    assert (await at_press(page))["home"] == "France"
    assert any(said.endswith(": France") for said in result.site_filled)  # the send check holds it


async def test_an_entry_that_the_page_takes_back_is_still_seen(page):
    await shown(page, source=SOURCES)
    await page.evaluate("""() => { $('next').remove();
        $('phone').addEventListener('focus', () => { held.device = 'Landline'; show('device'); },
            {once:true}); }""")
    result = await run(page, models=[Model()], facts=list(FACTS), infer=papers(ANSWERS),
                       unattended=True, handoff_s=0.3)
    assert (await at_press(page))["device"] == "Landline"
    assert result.report and result.report.not_read_back


async def test_the_reason_says_once_what_is_wrong_with_a_field():
    result = HarnessResult("needs_owner", None, {}, [], [], [], 0)
    result.report = ReadyReport(
        False, ['the field "Phone" (the page shows the country code +33)'], [], [], 1, True)
    result.interrupted.append("Phone")
    result.field_issues["Phone"] = "the page shows the country code +33"
    said = why_unsent(result, [])
    assert said.count('the field "Phone"') == 1 and "+33" in said


async def test_a_search_box_that_is_covered_whole_is_still_opened(page):
    await shown(page, source=SOURCES)
    await page.add_style_tag(content=".box ul{left:0!important;top:0!important;width:420px!important;"
                                     "height:40px!important} .box ul li,.box ul div{height:100%}")
    await run(page, models=[Model()], facts=list(FACTS), infer=papers(ANSWERS), unattended=True)
    state = await at_press(page)
    assert (state["code"], state["phone"]) == ("Greece (+30)", "6905550199")


@pytest.mark.parametrize("place, expected", [
    ("Athens, Greece", "Grèce"), ("Lyon, France", "France"), ("", None), ("Paris", None),
    ("France, Greece", None), ("Greece or France", None)])
async def test_residence_requires_one_explicit_country(place, expected):
    assert home_country(["France", "Grèce", "Outside Greece"], place) == expected
    assert home_country(["France", "France", "Greece", "Grèce"], place) is None


async def test_a_conflicting_address_is_not_resolved_by_guessing():
    facts = [Fact("city", "Current city and country", "Athens, Greece")]
    assert home_country(["France", "Greece"], "", facts) == "Greece"
    assert home_country(["France", "Greece"], "Lyon, France", facts) is None


async def test_phone_type_is_only_read_from_an_unambiguous_number():
    assert device_type(["Landline", "Mobile"], GREEK) == "Mobile"
    assert device_type(["Landline", "Mobile"], "+1 202 555 0143") is None
    assert device_type(["Home", "Work"], GREEK) is None


@pytest.mark.parametrize("stored", [True, False])
async def test_the_queue_can_send_the_reconstructed_step_once(auto, by_itself, monkeypatch, stored):
    # Exercise both a stored answer and the real inference and persistence path.
    monkeypatch.setattr(runner, "_job_context", AsyncMock(return_value=(
        "Technician", "Invented Robotics", "Technician at Sample Labs")))
    review = AsyncMock(side_effect=[
        Proposal(answer="No", basis="absent", about="Invented Robotics"), Review(holds=True)])
    monkeypatch.setattr(runner.WritingChain, "generate_json", review)
    monkeypatch.setattr(runner, "_posting", AsyncMock(return_value=(frozenset({"fr"}), "", "LinkedIn")))
    profile = ApplicantInfo(full_name="Ada Example", email="ada@example.com", phone=GREEK,
                            location="Athens, Greece")
    monkeypatch.setattr("backend.api.applications.application_inputs", AsyncMock(
        return_value=(profile, None, None)))
    html = FIXTURE.replace("<script>", f"<script>window.setup={{source:{json.dumps(SOURCES)}}};", 1)
    html = html.replace("<p>Step 2 of 6</p>", '<ol><li aria-current="step">My Information</li><li>Review</li></ol>').replace(
        "</script></body>", """const leave = $('next').onclick;
        $('next').onclick = () => {
          leave();
          if (at.source !== 'Job Board' || at.home !== 'Greece' || at.device !== 'Mobile' ||
              at.code !== 'Greece (+30)' || at.phone !== '6905550199' || at.before !== 'false' ||
              at.first !== 'Ada') throw Error('Wrong answers');
          document.body.innerHTML = '<ol><li>My Information</li><li aria-current="step">Review</li></ol><form><button id="submit">Send application</button></form>';
          document.forms[0].onsubmit = e => { e.preventDefault();
              document.body.innerHTML = '<p>Thank you for applying!</p>'; };
        };</script></body>""")

    class Stored(Model):
        def choose(self, elements):
            if any(e["label"] == "No" and e.get("checked") != "true" and "CLICK" in e["operations"]
                   for e in elements):
                if not stored and "for: No" not in self.opened:
                    return "ASK_OWNER", "No", "needs_owner"
                return "CLICK", "No", "answer_2"
            step = super().choose(elements)
            if step[0] == "TYPE_TEXT":
                return *step[:2], "profile_first_name" if step[2] == "first" else "answer_1"
            return step

    model = Stored()
    application, request = await auto.run(
        html, facts=[("Phone", GREEK), (WORKED, "No")][:2 if stored else 1], models=[judging(model, "none")],
        **dict.fromkeys(autopilot.OPTIONS, True))
    assert application.status == "applied", request.reason
    assert auto.clicks == 1 and request.status == "closed"
    assert review.await_count == (0 if stored else 2)
    if not stored:
        inferred, = [r for r in await rows(StoredAnswer) if r.meaning == WORKED]
        assert inferred.company == "Invented Robotics" and inferred.value == "No"


async def test_employment_history_is_neither_a_consent_nor_a_reason_to_guess():
    assert not accepted_by_sending([WORKED])
    for notice in ("We may share your personal data with our subsidiaries.",
                   "By applying you join our talent pool.", "You agree to pay a fee."):
        assert accepted_by_sending([WORKED + " " + notice])
    assert may_deny(WORKED, "Invented Robotics")
    assert not may_deny(WORKED, "Different Company")
    for question in (WORKED.replace("student worker", "student"), WORKED.replace("contractor", "customer"),
                     WORKED.replace("subsidiaries", "clients"), "Are you currently a student or have you ever worked for us?",
                     "Have you worked in the US?", "Have you worked for US?"):
        assert not may_deny(question, "Invented Robotics")


async def test_qualified_sources_do_not_claim_referrals_or_campaigns():
    assert heard_of_it("How did you hear about us?", [
        "Other job boards except LinkedIn", "LinkedIn paid campaign", "LinkedIn employee referral"
    ], "LinkedIn") is None


async def test_only_a_form_list_has_a_question(page):
    await page.set_content("""
        <header><button type="button" aria-haspopup="listbox">English</button></header>
        <main><form><div>Phone device type<button type="button" aria-haspopup="listbox">Select One</button></div>
        </form></main>""")
    snap = await observe(page, lists=True)
    assert [a["list_question"] for a in snap["actions"] if "list_question" in a] == ["Phone device type"]


async def tiny_list(page, rows):
    await content(page, """
        <label>First name<input></label>
        <div><button id="owner" type="button" aria-haspopup="listbox" aria-controls="menu"
            aria-label="Phone Device Type Select One Required" aria-expanded="false"
            onclick="menu.hidden=!menu.hidden;this.setAttribute('aria-expanded',!menu.hidden)">Select One</button>
        <div id="menu" role="listbox" hidden onclick="window.chose=true">""" + rows + "</div></div>" + SEND)


@pytest.mark.parametrize("rows", [
    "<div role=option>Mobile</div><div role=option>Mobile</div>",
    "<button role=option>Mobile</button>",
    "<div role=option onclick='document.forms[0].requestSubmit()'>Mobile</div>",
    "<a role=option href='#other'>Mobile</a>",
    "<div role=option aria-disabled=true>Mobile</div>",
])
async def test_never_press_an_ambiguous_disabled_or_sending_option(page, rows):
    await tiny_list(page, rows)
    result = await run(page, [("CLICK", DEVICE, "none")], facts=list(FACTS), infer=papers({}),
                       unattended=True)
    assert not await page.evaluate("window.chose")
    assert not result.answers_used


async def test_a_press_that_returns_no_answer_holds_even_an_optional_list(page):
    await tiny_list(page, "<div role=option onclick='menu.hidden=true'>Mobile</div>")
    await page.locator("#owner").evaluate("b=>b.setAttribute('aria-label','Phone Device Type Select One')")
    result = await run(page, [("CLICK", "Phone Device Type Select One", "none")],
                       facts=list(FACTS), infer=papers({}), unattended=True)
    assert await page.evaluate("window.chose")
    assert result.interrupted and not result.report.ready


async def test_a_question_that_changes_during_inference_is_not_answered(page):
    await tiny_list(page, "<div role=option>Mobile</div>")

    async def infer(question, options, like):
        await page.locator("#owner").evaluate("b=>b.setAttribute('aria-label','Send me offers')")
        return Fact("once", question, "Mobile")

    await run(page, [("CLICK", DEVICE, "none")], facts=[], infer=infer, unattended=True)
    assert not await page.evaluate("window.chose")


async def test_a_list_cannot_borrow_a_popup_from_another_field(page):
    await tiny_list(page, "<div role=option>Mobile</div>")
    await page.locator("#owner").evaluate("b=>b.setAttribute('aria-controls','different')")
    result = await run(page, [("CLICK", DEVICE, "none")], facts=list(FACTS), infer=papers({}),
                       unattended=True)
    assert not await page.evaluate("window.chose")
    assert not result.answers_used


async def test_a_reset_before_next_holds_the_step(page):
    await tiny_list(page, """<div role=option onclick="owner.innerText='Mobile';
        owner.setAttribute('aria-label','Phone Device Type Mobile Required');
        owner.setAttribute('aria-expanded',false);menu.hidden=true">Mobile</div>""")
    await page.evaluate("""() => {
        document.querySelector("form").insertAdjacentHTML("afterbegin", "<p>Step 1 of 3</p>");
        const b = document.querySelector("button:not(#owner)");
        b.type='button'; b.textContent='Next'; b.onclick=()=>window.advanced=true;
        document.querySelector("input").oninput=()=>owner.innerText='Landline';
    }""")
    result = await run(page, [("CLICK", DEVICE, "none"), ("TYPE_TEXT", "First name", "first"),
                              ("CLICK", "Next", "none")], facts=list(FACTS),
                       infer=papers({}), unattended=True, handoff_s=0.3)
    assert await page.evaluate("window.chose && !window.advanced")
    assert "Phone Device Type" in result.interrupted


async def test_country_under_education_is_not_an_address(page):
    await shown(page, source=SOURCES)
    await page.locator("h2").evaluate("e => e.textContent='Education'")
    asked = []
    await run(page, [("CLICK", HOME, "none")], facts=list(FACTS), infer=papers(ANSWERS, asked),
              unattended=True, handoff_s=0.3)
    assert not await page.evaluate("sets.some(([name])=>name==='home')")
    assert all(question != "Country" for question, _ in asked)


@pytest.mark.parametrize("owns,holds,allowed", [
    ("Analyst at Example Labs", True, True),
    ("Analyst at Example Labs", False, False),
    ("Intern at Invented France", True, False),
    ("Technician at a subsidiary", True, False),
])
async def test_group_employment_needs_silent_papers_and_an_independent_review(owns, holds, allowed):
    models = AsyncMock()
    models.generate_json.side_effect = [
        Proposal(answer="No", basis="absent", about="Invented Robotics"), Review(holds=holds)]
    papers = Papers("Lab training", [Fact("employer", "Past employer", owns)], company="Invented Robotics")
    answer = await infer(models, WORKED, ["Yes", "No"], papers)
    assert bool(answer) == allowed
    if allowed:
        assert answer.value == "No" and models.generate_json.await_count == 2
        assert all(owns in call.args[0] and "group links" in call.args[0]
                   for call in models.generate_json.await_args_list)


@pytest.mark.parametrize("posting", ["Sunflower is one of our subsidiaries.",
                                     "Sunflower is part of our group.",
                                     "Sunflower a été rachetée par Invented Robotics."])
async def test_a_posting_can_identify_a_former_employer_as_a_subsidiary(posting):
    from backend.applier.harness.infer import allowed, still_allowed

    papers = Papers("Lab training at Sunflower", company="Invented Robotics", posting=posting)
    proposal = Proposal(answer="No", basis="absent", about="Invented Robotics")
    assert allowed(WORKED, ["Yes", "No"], proposal, papers) is None
    assert not still_allowed(WORKED, "No", papers.company)


PROMPT = Path(__file__).with_name("fixtures").joinpath("harness/phone_prompt.html").read_text()


async def test_a_covered_search_opens_its_detached_virtual_radio_list(page):
    await content(page, PROMPT + SEND)
    result = await run(page, models=[Model()], facts=list(FACTS), unattended=True)
    assert await page.inner_text("#chosenCode") == "Greece (+30)", result
    assert await page.input_value("#phone") == "6905550199", result
    assert result.report.ready, result


@pytest.mark.parametrize("correct", [True, False])
async def test_only_a_proven_correction_releases_the_blocked_number(page, monkeypatch, correct):
    from backend.applier.harness import agent

    await content(page, PROMPT + SEND)
    attempt = AsyncMock(return_value=(False, None))
    monkeypatch.setattr(agent, "choose_country", attempt)

    class Late(Model):
        turns = 0

        async def complete_json(self, *args, **kwargs):
            self.turns += 1
            if self.turns == 2:
                await page.evaluate("value => chosenCode.textContent=value",
                                    "Greece (+30)" if correct else "Belgium (+32)")
            return await super().complete_json(*args, **kwargs)

    result = await run(page, models=[Late()], facts=list(FACTS), unattended=True)
    attempt.assert_awaited_once()
    assert await page.input_value("#phone") == ("6905550199" if correct else ""), result
    assert bool(result.interrupted) is not correct
    assert bool(result.field_issues) is not correct
    assert result.report.ready is correct


async def test_prefilled_home_country_checked_even_when_the_model_ignores_it(page):
    await content(page, """<h2>My Information</h2><label for="country">Country*</label>
        <button id="country" type="button" aria-label="Country France Required" aria-haspopup="listbox"
            onclick="menu.hidden=false">France</button><input type=text style="display:none">
        <div role="listbox" id="menu" hidden><div role="option" onclick="country.textContent='Greece';
            country.setAttribute('aria-label','Country Greece Required');menu.hidden=true">Greece</div>
            <div role="option">France</div></div><label>Name<input required></label>""" + SEND)
    result = await run(page, [("TYPE_TEXT", "Name", "first")], facts=list(FACTS),
                       infer=papers(ANSWERS), unattended=True)
    assert await page.inner_text("#country") == "Greece", result
    assert result.report.ready, result


async def test_manual_queue_sends_only_under_the_confirmed_code(auto, monkeypatch):
    from backend.applier import answers
    from tests.test_autopilot_send import form

    profile = answers._profile_facts

    async def facts(db):
        return [*await profile(db), Fact("profile_phone", "phone", GREEK)]

    monkeypatch.setattr(answers, "_profile_facts", facts)
    html = form(PROMPT).replace("event.preventDefault();", """event.preventDefault();
        if (chosenCode.textContent !== 'Greece (+30)' || phone.value !== '6905550199') return;""")
    application, request = await auto.run(html, [("TYPE_TEXT", "Phone Number*", "profile_phone")] * 2)
    assert auto.clicks == 1 and application.status == "applied", request.reason
    assert not request.auto_picked and request.status == "closed"


@pytest.mark.parametrize("wait_ms", [2500, 4000])
async def test_a_list_that_comes_late_from_the_server_is_answered(page, wait_ms):
    """Live 2027-01-02: the entries came after JobPilot had given the question up."""
    await shown(page, source=SOURCES)
    await page.evaluate("""ms => {for (const id of ['source', 'device', 'codes']) {
        const press = $(id).onclick; $(id).onclick = () => setTimeout(press, ms);}}""", wait_ms)
    result = await run(page, models=[Model()], facts=list(FACTS), infer=papers(ANSWERS), unattended=True)
    state = await at_press(page)
    assert (state["source"], state["device"], state["code"]) == (
        "Job Board", "Mobile", "Greece (+30)"), result.report
    assert not [q["question"] for q in result.open_questions if not q.get("settled")]
