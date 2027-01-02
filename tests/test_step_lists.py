"""A step whose lists are buttons, drawn over the fields below them (live 2027-01-02).

An application lost itself on such a step: a list stayed open over the radio buttons, a chosen
entry was not recognised, and the country of the phone number could not be reached. The page is
a local copy of the structure; every name and number is invented.
"""

import json
from pathlib import Path

import pytest

from backend.applier.harness.controls import asked_by_list
from backend.applier.harness.denials import may_deny
from backend.applier.harness.form_model import Fact
from backend.applier.harness.infer import asks_home, heard_of_it, home_country
from backend.applier.harness.outcome import HarnessResult, ReadyReport
from backend.applier.harness.runner import why_unsent
from tests.test_harness_facts import (  # noqa: F401
    ScriptedModel,
    browser,
    page,
    run,
    short_handoffs,
)

pytestmark = pytest.mark.asyncio(loop_scope="module")
FIXTURE = (Path(__file__).parent / "fixtures" / "harness" / "step_lists.html").read_text()
WORKED = ("Have you worked for Acme or any of it's subsidiaries as an employee, temporary, "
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
    result = await run(page, models=[Model()], facts=list(FACTS), infer=papers(ANSWERS, asked),
                       unattended=True)
    assert await at_press(page) == {
        "source": "Job Board", "home": "Greece", "device": "Mobile", "code": "Greece (+30)",
        "phone": "6905550199", "first": "Ines", "before": "false"}, (result.report, asked)
    (options,) = [o for q, o in asked if q == "How Did You Hear About Us?"]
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
    await page.evaluate("""() => { $('next').remove(); const choose = show; let once = false;
        new MutationObserver(() => { if (held.device === 'Mobile' && !once) { once = true;
            setTimeout(() => { held.device = 'Landline'; choose('device'); }, 1500); } })
            .observe(document.querySelector('#device'), {childList: true}); }""")
    result = await run(page, models=[Model()], facts=list(FACTS), infer=papers(ANSWERS),
                       unattended=True, handoff_s=0.3)
    assert (await at_press(page))["device"] == "Landline"
    assert result.report and result.report.not_read_back


@pytest.mark.parametrize("name, value, asked", [
    (SOURCE, "Select One", "How Did You Hear About Us?"), (SOURCE, "", "How Did You Hear About Us?"),
    (HOME, "France", "Country"), ("Pays Sélectionner obligatoire", "", "Pays"),
    ("Country France", "France", "Country"),
    ("France", "France", "France"), ("Select One", "", "Select One"),
    ("Is a licence required", "", "Is a licence required"),
    ("Work permit required", "No", "Work permit required")])
async def test_what_a_list_asks(name, value, asked):
    assert asked_by_list(name, value) == asked


@pytest.mark.parametrize("question, denied", [
    (WORKED, True),
    ("Have you worked for Acme as a seasonal worker?", True),
    ("Are you a student?", False), ("Do you hold a temporary work permit for Acme?", False),
    ("Have you worked for another company as a temporary employee?", False),
    ("Have you worked for Acme with a temporary visa?", False)])
async def test_an_earlier_job_in_the_group(question, denied):
    assert may_deny(question, "Acme") is denied


async def test_the_reason_says_once_what_is_wrong_with_a_field():
    result = HarnessResult("needs_owner", None, {}, [], [], [], 0)
    result.report = ReadyReport(
        False, ['the field "Phone" (the page shows the country code +33)'], [], [], 1, True)
    result.interrupted.append("Phone")
    said = why_unsent(result, [])
    assert said.count('the field "Phone"') == 1 and "+33" in said


@pytest.mark.parametrize("question, asked", [
    ("Country", True), ("Country/Region*", True), ("Pays", True), ("Country of residence", True),
    ("Country of birth", False), ("Country Phone Code", False), ("Country of this job", False),
    ("Nationality", False), ("Pays de naissance", False), ("Land der Staatsangehörigkeit", False)])
async def test_which_question_is_about_the_home_country(question, asked):
    assert asks_home(question) is asked


@pytest.mark.parametrize("place, home", [
    ("Athens, Greece", "Greece"), ("Lyon, France", "France"), ("", None), ("Somewhere", None),
    ("Vienna, Austria", None)])
async def test_the_home_country_is_the_stored_one(place, home):
    assert home_country(["France", "Germany", "Greece"], place) == home


async def test_a_search_box_that_is_covered_whole_is_still_opened(page):
    await shown(page, source=SOURCES)
    await page.add_style_tag(content=".box ul{left:0!important;top:0!important;width:420px!important;"
                                     "height:40px!important} .box ul li,.box ul div{height:100%}")
    await run(page, models=[Model()], facts=list(FACTS), infer=papers(ANSWERS), unattended=True)
    state = await at_press(page)
    assert (state["code"], state["phone"]) == ("Greece (+30)", "6905550199")
