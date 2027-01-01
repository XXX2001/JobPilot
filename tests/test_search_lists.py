"""A step of a longer form whose lists are search boxes (seen live 2026-12-30).

Typed text is no answer there, a step is not left with an empty required field, and what the
page refuses is answered once more. The page is a local copy of the structure; every name and
number is invented.
"""

import json
from pathlib import Path

import pytest

from backend.applier import site_policy
from backend.applier.harness import agent, picks
from backend.applier.harness.form_model import Fact
from backend.applier.harness.phone import abroad, asks_country
from backend.applier.harness.runner import _owner_message
from backend.applier.harness.snapshot import observe
from tests.test_harness_facts import (  # noqa: F401
    ScriptedModel,
    browser,
    page,
    run,
    short_handoffs,
)

pytestmark = pytest.mark.asyncio(loop_scope="module")
FIXTURE = (Path(__file__).parent / "fixtures" / "harness" / "search_lists.html").read_text()
GREEK = "+30 600 555 0199"
SOURCE, DEVICE, COUNTRY, PHONE = (
    "How Did You Hear About Us?*", "Phone Device Type Select One Required",
    "Country Phone Code*", "Phone Number*")
FACTS = [
    Fact("source", "How did you hear about us", "Job Board"), Fact("first", "First name", "Ines"),
    Fact("family", "Family name", "Caradec"), Fact("town", "Town", "Lyon"),
    Fact("code", "Postal code", "69001"), Fact("device", "Phone device type", "Mobile"),
    Fact("phone", "Phone", GREEK)]
SIMPLE = {"First Name*": "first", "Family Name*": "family", "Town*": "town",
          "Postal Code*": "code"}
ANSWERS = {SOURCE: "source", **SIMPLE, PHONE: "phone"}


BAR = "<ol>" + "".join(f"<li>{'current ' if n == 2 else ''}step {n} of 6</li>"
                       for n in range(1, 7)) + "</ol>"


def small(label, names, *, tag="div", attrs="role=option", found=(), after=""):
    """A form with one search box; *found*: what its list shows once something is typed."""
    return """<script>
        window.sent = window.pressed = window.posted = 0; window.typed = [];
        function show(names) {
            document.querySelector('#pop')?.remove();
            document.querySelector('form').insertAdjacentHTML('beforeend',
                '<div id=pop role=listbox aria-label=Options>' + names.map(n =>
                    `<%s %s style="display:block">${n}</%s>`).join('') + '</div>');
            for (const row of document.querySelector('#pop').children) row.onclick = () => {
                document.querySelector('#said').innerHTML = '<ul role=listbox aria-label=' +
                    `"items selected"><li role=option>${row.textContent}</li></ul>`;
                document.querySelector('#q').value = '';
                setTimeout(() => document.querySelector('#pop')?.remove()); };
        }</script>""" % (tag, attrs, tag) + f"""
        <form onsubmit="event.preventDefault(); posted++">{BAR}<div><label for=q>{label}</label>
        <div id=said>0 items selected</div><input id=q placeholder=Search enterkeyhint=search
            aria-required=true onmousedown='show({json.dumps(names)})' oninput='typed.push(
            this.value); if ({json.dumps(bool(found))}) show(this.value ? {json.dumps(found)}
            : {json.dumps(names)})'></div>{after}
        <button type=button onclick="pressed++">Next</button></form>"""


SAID = "document.querySelector('#said').innerText"


class Model(ScriptedModel):
    """Fills what it sees and is in *answers*, from the top; then "Next", or DONE.

    *hasty*: labels that it passes by until the page marks them as wrong. *entries*: what it
    chooses in an open list, by question.
    """

    def __init__(self, answers=ANSWERS, *, hasty=(), entries=None, last="Next"):
        super().__init__()
        self.answers, self.hasty, self.last = answers, set(hasty), last
        self.entries, self.said = entries or {}, []

    async def complete_json(self, text, *args, **kwargs):
        seen = json.loads(text.split("<page_data>", 1)[1].split("</page_data>", 1)[0])
        self.steps = iter([self.choose(seen["elements"])])
        self.said.append([h["action"] for h in seen["recent_actions"]])
        return await super().complete_json(text, *args, **kwargs)

    def choose(self, elements):
        for e in elements:
            wanted = self.entries.get(e.get("question"))
            if e["role"] == "option" and "CLICK" in e["operations"] and wanted and (
                    e["label"] in wanted):
                wanted.remove(e["label"])
                return "CLICK", e["label"], "source"
            if e["role"] == "option" and e["label"] == "Mobile":
                return "CLICK", "Mobile", "device"
        for e in elements:
            label = e["label"]
            if label in self.hasty and not e.get("invalid"):
                continue
            if label == DEVICE and "CLICK" in e["operations"]:
                return "CLICK", label, "none"
            if label in self.answers and "TYPE_TEXT" in e["operations"] and not e.get("value"):
                return "TYPE_TEXT", label, self.answers[label]
        if self.last and any(e["label"] == self.last for e in elements):
            return "CLICK", self.last, "none"
        return ("DONE",)


async def shown(tab, **setup):
    await tab.set_content(FIXTURE.replace(
        "<script>\n", f"<script>window.setup={json.dumps(setup)};\n", 1))


async def at_press(tab):
    return await tab.evaluate("window.at")


# ── A search box holds an answer only as a chosen entry ─────────────────────


@pytest.mark.parametrize("roles", [False, True])
async def test_the_whole_step_is_answered_and_left_once(page, roles):  # noqa: F811
    await shown(page, roles=roles)
    result = await run(page, models=[Model()], facts=FACTS)
    assert await at_press(page) == {
        "source": "Job Board", "country": "Greece (+30)", "phone": "6005550199",
        "device": "Mobile"}
    assert await page.evaluate("[pressed, submitted]") == [1, 1]
    assert not result.interrupted and not result.open_questions
    assert "How Did You Hear About Us?*: Job Board" in result.chosen
    assert await page.evaluate("window.keys || []") == []  # no key was pressed in a list


async def test_the_reader_tells_a_chosen_entry_from_typed_text(page):  # noqa: F811
    await shown(page)
    await page.evaluate("document.querySelector('#source').value = 'Job Board'")
    snap = await observe(page)
    (box,) = [a for a in snap["actions"] if a["kind"] == "fill" and a["label"] == SOURCE]
    assert (box["value"], box["typed"], box["prefilled"]) == ("", "Job Board", False)
    (country,) = [a for a in snap["beyond"] if a["label"] == COUNTRY]
    assert country["value"] == "France (+33)" and country["prefilled"]
    assert not any("press delete" in a["label"] for a in snap["actions"])


async def test_the_entries_are_offered_when_none_equals_the_stored_value(page):  # noqa: F811
    await shown(page)
    facts = [Fact("source", "How did you hear about us", "On the web"), *FACTS[1:]]
    model = Model(entries={SOURCE: ["Company Website"]})
    result = await run(page, models=[model], facts=facts)
    offered = {e["label"] for seen in model.pages for e in seen["elements"]
               if e.get("question") == SOURCE}
    assert offered == {"Agency", "Career Fair", "Company Website", "Employee Referral", "Job Board"}
    assert (await at_press(page))["source"] == "Company Website"
    assert ("How Did You Hear About Us?*", "Company Website") in [
        (a["question"], a["value"]) for a in result.answers_used]


async def test_an_entry_that_opens_a_further_list_is_no_answer(page):  # noqa: F811
    await shown(page, source=["Agency", "Online"], nested={"Online": ["Forum", "Job Board"]})
    facts = [Fact("source", "How did you hear about us", "On the web"), *FACTS[1:]]
    result = await run(page, models=[Model(entries={SOURCE: ["Online", "Job Board"]})], facts=facts)
    assert (await at_press(page))["source"] == "Job Board"
    assert [a["value"] for a in result.answers_used if a["question"] == SOURCE] == ["Job Board"]


async def test_two_entries_of_the_stored_name_are_not_chosen_by_code(page):  # noqa: F811
    await shown(page, source=["Job Board", *(f"Source {n}" for n in range(60)), "Job Board"])
    result = await run(page, models=[Model()], facts=FACTS, handoff_s=0.3)
    assert await page.evaluate("[pressed, source.chosen]") == [0, ""]
    assert any(SOURCE in q["question"] for q in result.open_questions)


async def test_a_choice_that_the_box_does_not_show_is_the_owners(page):  # noqa: F811
    await shown(page, keeps=False)
    result = await run(page, models=[Model()], facts=FACTS, handoff_s=0.3)
    assert await page.evaluate("pressed") == 0 and not result.report
    assert SOURCE in " ".join(q["question"] for q in result.open_questions)
    assert not any(a["question"] == SOURCE for a in result.answers_used)


async def test_a_list_that_is_filtered_by_what_is_typed(page):  # noqa: F811
    await page.set_content(small("Source*", ["Agency", "Fair"], found=["Job Board"]))
    result = await run(page, models=[Model({"Source*": "source"})], facts=FACTS, handoff_s=0.3)
    assert await page.evaluate(SAID) == "Job Board" and "Source*: Job Board" in result.chosen


@pytest.mark.parametrize("label, value, names", [
    ("Source*", "source", ["Agency", "Job Board"]),
    ("Phone Country Code*", "phone", ["France (+33)", "Greece (+30)"])])
async def test_an_entry_that_would_send_the_form_is_not_pressed(page, label, value, names):  # noqa: F811
    """A button without a type is a send button of the form that it stands in."""
    await page.set_content(small(
        label, names, tag="button", after="<label>Phone* <input aria-required=true></label>"))
    result = await run(page, models=[Model({label: value, "Phone*": "phone"})], facts=FACTS,
                       handoff_s=0.3)
    assert await page.evaluate(f"[posted, pressed, {SAID}]") == [0, 0, "0 items selected"]
    assert result.open_questions


async def test_without_a_form_model_the_page_is_read_as_before(page):  # noqa: F811
    await shown(page)
    await page.evaluate("document.querySelector('#source').value = 'Job'")
    snap = await observe(page, lists=False)
    (box,) = [a for a in snap["actions"] if a["kind"] == "fill" and a["label"] == SOURCE]
    assert box["value"] == "Job" and "picker" not in box and not snap["beyond"]


# ── Before a step is left ───────────────────────────────────────────────────


@pytest.mark.parametrize("last", ["Next", None])
async def test_a_required_field_out_of_view_is_answered_before_next(page, last):  # noqa: F811
    """The model presses "Next", or says DONE, with fields below and above the visible part."""
    await shown(page)
    await page.evaluate("document.querySelector('#next').style.cssText = 'position:fixed;"
                        "left:0;bottom:0'")
    result = await run(page, models=[Model(last=last)], facts=FACTS)
    assert await page.evaluate("[pressed, submitted]") == [1, 1], result


async def test_next_is_not_pressed_over_a_field_that_stays_empty(page):  # noqa: F811
    await shown(page)
    await page.evaluate("document.querySelector('#next').style.cssText = 'position:fixed;"
                        "left:0;bottom:0'")
    result = await run(page, models=[Model({k: v for k, v in ANSWERS.items() if k != PHONE})],
                       facts=FACTS)
    assert await page.evaluate("pressed") == 0
    assert result.stop == "needs_owner" and PHONE in result.report.missing
    assert result.doubt.by != "press" and "may already have sent" not in _owner_message(result)


async def test_a_required_date_that_nobody_was_offered_keeps_the_step(page):  # noqa: F811
    """The page reader lists no date field, so neither the model nor the check knew of it."""
    await page.set_content("""<script>window.sent = 0</script><ol><li>completed step 1 of 6</li><li>current step 2 of 6</li>
        <li>step 3 of 6</li></ol><label>Town* <input id=town aria-required=true></label>
        <label>Start* <input id=start type=date aria-required=true></label>
        <button type=button onclick="window.pressed=(window.pressed||0)+1">Next</button>""")
    result = await run(page, models=[Model()], facts=FACTS, handoff_s=0.3)
    assert await page.evaluate("[window.pressed || 0, document.querySelector('#town').value]") == [
        0, "Lyon"]
    assert result.doubt.by != "press"


async def test_a_field_that_nobody_can_reach_does_not_keep_the_step(page):  # noqa: F811
    """A trap for programs, parked beside the page."""
    await page.set_content(f"""<script>window.sent = window.pressed = 0</script>{BAR}
        <label>Town* <input aria-required=true></label><label style="position:absolute;
        left:-5000px">Website* <input aria-required=true></label>
        <button type=button onclick="pressed++">Next</button>""")
    await run(page, models=[Model()], facts=FACTS, handoff_s=0.3)
    assert await page.evaluate("pressed") == 1


# ── The page refuses the step ───────────────────────────────────────────────


HIDDEN = "document.querySelector('#code').removeAttribute('aria-required'); " \
    "document.querySelector('label[for=code]').textContent = 'Postal Code'"
POSTAL = "Postal Code"


async def test_what_the_page_refuses_is_answered_once_more(page):  # noqa: F811
    """Nothing marked the field as required before the press; then the page says so."""
    await shown(page)
    await page.evaluate(HIDDEN)
    model = Model({**ANSWERS, POSTAL: "code"}, hasty=[POSTAL])
    result = await run(page, models=[model], facts=FACTS)
    assert await page.evaluate("[pressed, submitted]") == [2, 1]
    assert any("Postal Code: Error: Enter the postal code as five digits." in said
               for turn in model.said for said in turn)
    assert not result.open_questions


async def test_a_second_refusal_goes_to_the_owner_by_the_name_of_the_field(page):  # noqa: F811
    await shown(page)
    await page.evaluate(HIDDEN)
    facts = [f for f in FACTS if f.id != "code"] + [Fact("code", "Postal code", "none")]
    result = await run(page, models=[Model({**ANSWERS, POSTAL: "code"}, hasty=[POSTAL])],
                       facts=facts, handoff_s=0.3)
    assert await page.evaluate("[pressed, submitted]") == [2, 0]
    assert result.stop == "submit_point" and POSTAL in result.needs_you
    # Neither press sent anything: the page says so itself. The wait for the owner proves nothing.
    assert result.doubt.by == "press" and not result.owner_pressed
    assert "five digits" in result.press_why and POSTAL in _owner_message(result)


async def test_the_same_answer_is_not_sent_against_the_same_refusal(page):  # noqa: F811
    """Without another value, "Next" is not pressed a second time."""
    await shown(page)
    await page.evaluate(HIDDEN)
    result = await run(page, models=[Model()], facts=FACTS)
    assert await page.evaluate("pressed") == 1
    assert result.stop == "needs_owner" and result.doubt.by != "press"
    assert any(POSTAL in name for name in [*result.report.missing, *result.report.invalid])


async def test_a_refused_value_that_stays_is_not_sent_again(page):  # noqa: F811
    """The field is filled, the page refuses the value, and the model has no other."""
    await shown(page)
    await page.evaluate(HIDDEN)
    facts = [f for f in FACTS if f.id != "code"] + [Fact("code", "Postal code", "none")]
    result = await run(page, models=[Model({**ANSWERS, POSTAL: "code"})], facts=facts,
                       handoff_s=0.3)
    assert await page.evaluate("pressed") == 1 and result.doubt.by != "press"
    assert any(POSTAL in name for name in [*result.report.missing, *result.report.invalid])


@pytest.mark.parametrize("setup, change", [
    ({"stuck": True}, ""),  # the page does not move on and says nothing is wrong
    # Errors are shown, and after the press nothing says that another step follows.
    ({}, HIDDEN + "; document.querySelector('#next').addEventListener('click', () => "
     "document.querySelector('#bar').remove())"),
], ids=["no error", "step bar gone"])
async def test_in_doubt_the_press_may_have_sent_the_form(page, setup, change):  # noqa: F811
    await shown(page, **setup)
    if change:
        await page.evaluate(change)
    result = await run(page, models=[Model()], facts=FACTS, handoff_s=0.3)
    assert await page.evaluate("pressed") == 1 and result.doubt.by == "press"
    assert result.owner_pressed or not setup


async def test_errors_without_a_following_step_are_no_proof(page, monkeypatch):  # noqa: F811
    """After the press the page shows its errors, and no longer proves that a step follows."""
    evidence, follows, pressed = agent.step_evidence, agent.another_step_follows, []

    async def read(tab, action):
        pressed[:] = [await tab.evaluate("window.pressed")]
        return await evidence(tab, action)

    monkeypatch.setattr(agent, "step_evidence", read)
    monkeypatch.setattr(agent, "another_step_follows",
                        lambda *args: not any(pressed) and follows(*args))
    await shown(page)
    await page.evaluate(HIDDEN)
    result = await run(page, models=[Model()], facts=FACTS, handoff_s=0.3)
    assert await page.evaluate("pressed") == 1
    assert result.doubt.by == "press" and result.owner_pressed


async def test_a_mark_from_before_the_press_does_not_prove_a_refusal(page):  # noqa: F811
    """The field stays marked while it is corrected; what the second press did is not known."""
    await shown(page, stale=True)
    await page.evaluate(HIDDEN)
    facts = [f for f in FACTS if f.id != "code"] + [Fact("code", "Postal code", "none")]
    result = await run(page, models=[Model({**ANSWERS, POSTAL: "code"}, hasty=[POSTAL])],
                       facts=facts, handoff_s=0.3)
    assert await page.evaluate("[pressed, submitted]") == [2, 0]
    assert result.doubt.by == "press" and result.owner_pressed


async def test_the_form_of_a_job_site_read_live_is_judged_as_before(page, monkeypatch):  # noqa: F811
    """LinkedIn's own form: no search boxes, no look out of view, no second press."""
    monkeypatch.setattr(site_policy, "dialog_form", lambda url: True)
    await page.set_content(f"""<script>window.sent = window.pressed = 0</script>{BAR}
        <label>Town* <input id=town aria-required=true></label>
        <button type=button onclick="pressed++;
            document.querySelector('#town').setAttribute('aria-invalid', 'true')">Next</button>
        <div style="height:2000px"></div>
        <label>Hidden below* <input aria-required=true></label>""")
    result = await run(page, models=[Model()], facts=FACTS, handoff_s=0.3)
    assert await page.evaluate("pressed") == 1
    assert result.doubt.by == "press" and result.owner_pressed


# ── The country of the phone number ─────────────────────────────────────────


@pytest.mark.parametrize("preset", ["France (+33)", ""])
async def test_the_country_is_chosen_from_the_stored_number(page, preset):  # noqa: F811
    await shown(page, preset=preset)
    result = await run(page, models=[Model()], facts=FACTS)
    assert (await at_press(page))["country"] == "Greece (+30)"
    assert (await at_press(page))["phone"] == "6005550199"
    assert not any(COUNTRY in value for value in result.site_filled)


async def test_the_model_cannot_put_another_country(page):  # noqa: F811
    """Live: the model typed the applicant's town into the list of country codes."""
    await shown(page, preset="")
    result = await run(page, models=[Model({**ANSWERS, COUNTRY: "town"})], facts=FACTS)
    assert (await at_press(page))["country"] == "Greece (+30)" and not result.interrupted


@pytest.mark.parametrize("preset", ["France (+33)", ""])
async def test_a_country_that_is_not_in_the_list_is_the_owners(page, preset):  # noqa: F811
    await shown(page, preset=preset, without=["Greece (+30)"])
    result = await run(page, models=[Model()], facts=FACTS, handoff_s=0.3)
    assert await page.evaluate("[pressed, document.querySelector('#phone').value]") == [0, ""]
    assert result.interrupted == [PHONE]
    (question,) = [q for q in result.open_questions if q["question"] == PHONE]
    assert GREEK in question["note"] and (
        "the country code +33" if preset else "no chosen country code") in question["note"]


async def test_a_country_that_changes_out_of_view_keeps_the_step(page):  # noqa: F811
    """The number stands scrolled away when "Next" is pressed, under another country again."""
    await shown(page)
    await page.evaluate("document.querySelector('#next').style.cssText = 'position:fixed;"
                        "left:0;bottom:0'; document.querySelector('#phone').onblur = () => "
                        "{ country.chosen = 'France (+33)'; "
                        "document.querySelector('#country-box [role=option]').textContent = "
                        "'France (+33)'; }")

    class Up(Model):
        def choose(self, elements):
            found = super().choose(elements)
            if found == ("CLICK", "Next", "none") and any(e["label"] == PHONE for e in elements):
                return "SCROLL", "scroll_up", "none"
            return found

        async def complete_json(self, text, *args, **kwargs):
            seen = json.loads(text.split("<page_data>", 1)[1].split("</page_data>", 1)[0])
            choice = self.choose(seen["elements"])
            if choice[0] == "SCROLL":
                return dict(operation="SCROLL", target="scroll_up", value_source="none",
                            page_kind="application_form")
            self.choose = lambda elements: choice
            try:
                return await super().complete_json(text, *args, **kwargs)
            finally:
                del self.choose

    result = await run(page, models=[Up()], facts=FACTS, handoff_s=0.3)
    assert await page.evaluate("pressed") == 0 and result.interrupted == [PHONE]


@pytest.mark.parametrize("name, asks", [
    ("Country Phone Code*", True), ("Country / Territory Phone Code", True),
    ("Indicatif téléphonique du pays*", True), ("Ländervorwahl", True), ("Phone Number*", False),
    ("In which country would you like to be mobile?*", False), ("Country*", False),
    ("Phone type (landline or mobile)*", False), ("Promo code for mobile app", False)])
def test_which_box_asks_for_the_country_of_a_phone(name, asks):
    assert asks_country(name) is asks


async def test_a_question_about_a_country_is_not_the_phones(page):  # noqa: F811
    label = "In which country would you like to be mobile?*"
    await page.set_content(small(label, ["France (+33)", "Greece (+30)"]))
    await run(page, models=[Model({label: "town"})], facts=FACTS, handoff_s=0.3)
    assert await page.evaluate(f"[pressed, {SAID}]") == [0, "0 items selected"]


@pytest.mark.parametrize("stored, entries, chosen", [
    (GREEK, ["France (+33)", "Greece (+30)"], 1), (GREEK, ["Grèce (+30)"], 0),
    (GREEK, ["Greece"], None),  # no code: nothing shows what would be sent
    (GREEK, ["Greece (+30)", "Greece (+30)"], None),
    ("+1 202 555 0143", ["Canada (+1)", "United States of America (+1)"], 1),
    ("+1 202 555 0143", ["United States Minor Outlying Islands (+1)"], None),
    ("+1 202 555 0143", ["Canada (+1)"], None), ("+1 876 555 0143", ["Jamaica (+1 876)"], None),
    ("+44 7400 123456", ["Guernsey (+44)", "United Kingdom (+44)"], 1),
])
def test_which_entry_is_the_country_of_the_number(stored, entries, chosen):
    assert picks.country_of(abroad(stored))(entries) == chosen


