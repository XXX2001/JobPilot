"""One stored list answers "how many years with X" for any X, and nothing else."""

import pytest

from backend.applier import experience
from backend.applier.harness.form_model import Fact
from tests.test_autopilot_send import FILL, NAME, auto, form  # noqa: F401
from tests.test_harness_runner import browser, offline, tab  # noqa: F401

LIST = "Excel / Microsoft Excel: 1; laboratory: 2; anything else: 0"
FACTS = [Fact("answer_1", experience.MEANING, LIST)]


@pytest.mark.parametrize("question, years", [
    ("Depuis combien d’années utilisez-vous Microsoft Excel ?", "1"),
    ("How many years of work experience do you have with Excel? *", "1"),
    ("How many years of Laboratory experience do you currently have?", "2"),
    ("Combien d'années d'expérience avez-vous en HPLC ?", "0"),
    ("How many years have you used Excel VBA?", "0"),  # not the skill of the list
    ("How many years of experience do you have with Excel and Python?", None),
    ("How many years of experience do you have in total?", None),
    ("How many years of work experience do you have?", None),
    ("How many years of management experience does your reference have?", None),
    ("For how many years may we keep your file?", None),
    ("Do you have 3 years of experience with Excel?", None),
    ("Expected salary", None),
])
def test_only_a_question_on_one_subject_gets_a_number(question, years):
    found = experience.answer(question, FACTS)
    assert (found.value if found else None) == years


def test_without_a_rest_or_with_a_broken_list_the_question_stays_open():
    asked = "How many years have you used SAP?"
    for value in ("Excel: 1", "Excel: one; anything else: 0", ""):
        assert experience.answer(asked, [Fact("a", experience.MEANING, value)]) is None
    assert experience.answer(asked, []) is None


@pytest.mark.asyncio(loop_scope="module")
@pytest.mark.parametrize("stored, sent", [([(experience.MEANING, LIST)], True), ([], False)])
async def test_autopilot_sends_a_form_that_asks_for_years(auto, stored, sent):  # noqa: F811
    asked = "Depuis combien d’années utilisez-vous SAP ?"
    fact = experience.answer(asked, FACTS)
    steps = [*FILL, ("TYPE_TEXT", asked, fact.id) if sent else ("ASK_OWNER", asked, "needs_owner")]
    html = form(NAME, f'<label>{asked} <input name="sap" required></label>')
    _, request = await auto.run(html, steps, facts=stored)
    assert (request.status in {"submitted", "closed"}) is sent, request.reason


@pytest.mark.asyncio(loop_scope="module")
@pytest.mark.parametrize("legend, choices, sent", [
    ("Are you authorized to work in the EU?", True, True),
    # The legend speaks of another person, or stands over no choice of its own.
    ("Is your emergency contact in the EU?", True, False),
    ("Details of your last manager", False, False),
])
async def test_the_question_of_a_group_is_no_heading_of_the_next_field(
        auto, legend, choices, sent):  # noqa: F811
    asked = "Years of experience with SAP"
    group = "".join(f'<label><input type="radio" name="eu" {"checked" if n == "Yes" else ""}>{n}'
                    "</label>" for n in ("Yes", "No")) if choices else ""
    html = form(NAME, f"<fieldset><legend>{legend}</legend>{group}</fieldset>",
                f'<label>{asked} <input name="sap" required></label>')
    steps = [*FILL, ("TYPE_TEXT", asked, experience.answer(asked, FACTS).id)]
    _, request = await auto.run(html, steps, facts=[
        (experience.MEANING, LIST), (legend, "Yes")])
    assert (request.status in {"submitted", "closed"}) is sent, request.reason
