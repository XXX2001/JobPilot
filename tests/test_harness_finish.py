"""A filled form ends: ready, or handed to the owner with a reason. Local pages only.

The fixture has the structure of a real one-page form that never ended: five fields that
facts answer, one required letter, three optional links without a stored value, a drop zone
whose hint keeps its star after the upload, and a page that scrolls.
"""

import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from playwright.async_api import async_playwright

from backend.applier.harness import agent
from backend.applier.harness.form_model import Fact, ModelChain
from backend.applier.harness.runner import _owner_message
from backend.applier.harness.trace import StepTrace, safe_label
from tests.pdfs import real_pdf

pytestmark = pytest.mark.asyncio(loop_scope="module")
FIXTURE = Path(__file__).parent / "fixtures" / "harness" / "one_page_optional_links.html"
FACTS = [
    Fact("profile_first_name", "first name", "Ines"),
    Fact("profile_last_name", "last name", "Caradec"),
    Fact("profile_email", "email", "ines.caradec@example.org"),
    Fact("profile_phone", "phone", "+33 6 39 98 12 34"),
    Fact("profile_location", "location", "Lyon"),
]
LETTER = "Madame, Monsieur,\n\n" + "Je souhaite mener vos essais avec soin. " * 20
LETTER_FIELD = "Lettre de motivation *"
OPTIONAL = ["Linkedin", "Github", "Autre"]
DONE = dict(page_kind="application_form", operation="DONE", target="none", value_source="none")


@pytest_asyncio.fixture(scope="module")
async def browser():
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        yield browser
        await browser.close()


@pytest_asyncio.fixture(loop_scope="module")
async def page(browser):
    page = await browser.new_page(viewport={"width": 1280, "height": 720})
    await page.route("**/*", lambda route: route.abort())
    await page.set_content(FIXTURE.read_text(encoding="utf-8"))
    yield page
    assert await page.evaluate("window.sent ?? 0") == 0
    await page.close()


@pytest.fixture(autouse=True)
def no_other_model(monkeypatch):
    for name in ("decide", "pick_slot", "classify_page"):
        monkeypatch.setattr(agent, name, AsyncMock(side_effect=AssertionError(name)))


class Filler:
    """Fills what a fact answers and writes the letter; then does what *after* says."""

    model = "scripted"
    want = {
        "Prénom *": "profile_first_name",
        "Nom *": "profile_last_name",
        "E-mail*": "profile_email",
        "Téléphone": "profile_phone",
        LETTER_FIELD: "written_answer",
    }

    def __init__(self, after="done", letter=True, ask=()):
        self.after, self.letter, self.ask = after, letter, list(ask)
        self.calls, self.wrote, self.pages = 0, False, []

    async def complete_json(self, text, schema, image=None, timeout=45):
        self.calls += 1
        page = json.loads(text.rsplit("<page_data>", 1)[1].split("</page_data>", 1)[0])
        self.pages.append(page)
        targets = schema["properties"]["target"]["enum"]
        for element in page["elements"]:
            source = self.want.get(element.get("label")) or self.want.get(element.get("nearby"))
            if source == "written_answer" and not self.letter:
                source = None
            if source and "TYPE_TEXT" in element.get("operations", ()) and not element.get("value"):
                self.wrote = self.wrote or source == "written_answer"
                return dict(
                    page_kind="application_form",
                    operation="TYPE_TEXT",
                    target=element["index"],
                    value_source=source,
                )
            asked = next((a for a in self.ask if element.get("label", "").startswith(a)), None)
            if asked and "ASK_OWNER" in element.get("operations", ()):
                self.ask.remove(asked)
                return dict(
                    page_kind="application_form",
                    operation="ASK_OWNER",
                    target=element["index"],
                    value_source="needs_owner",
                )
        if (self.letter and not self.wrote or self.ask) and "scroll_down" in targets:
            return dict(
                page_kind="application_form",
                operation="SCROLL",
                target="scroll_down",
                value_source="none",
            )
        if self.after == "scroll":
            # What the real run did: nothing is left, so it scrolls the other way, for ever.
            target = "scroll_down" if "scroll_down" in targets else "scroll_up"
            return dict(
                page_kind="application_form", operation="SCROLL", target=target, value_source="none"
            )
        if self.after == "wait":
            return dict(
                page_kind="application_form", operation="WAIT", target="none", value_source="none"
            )
        return DONE


async def run(page, model, tmp_path, **kwargs):
    cv = tmp_path / "CV_Ines_Caradec.pdf"
    cv.write_bytes(real_pdf("cv"))
    lines = []

    async def sink(line):
        lines.append(line)

    async def writer(field):
        return LETTER

    trace = StepTrace(sink, private=[fact.value for fact in FACTS] + ["Ines", "Caradec"])
    try:
        result = await agent.run_harness(
            page,
            goal="Fill the application for owner review",
            slots={},
            documents={"cv": cv},
            writer=writer,
            client=None,
            job_id=None,
            facts=FACTS,
            trace=trace,
            chain=ModelChain([model], max_calls=80),
            **kwargs,
        )
    except agent.HarnessBlocked as exc:
        return exc, lines
    return result, lines


async def test_a_complete_form_is_ready_with_its_optional_fields_empty(page, tmp_path):
    model = Filler()
    result, lines = await run(page, model, tmp_path)
    assert result.stop == "ready" and result.report.ready
    assert result.report.missing == [] and result.report.cv is True
    # No stored value: they stay empty and block nothing. The drop zone's hint is no field.
    assert result.report.left_empty == OPTIONAL
    assert result.open_questions == [] and result.needs_you == []
    assert result.no_progress == 0
    # Five fills, one scroll, and DONE: no step after the last useful one.
    assert model.calls <= 8 and result.steps <= 8
    assert await page.evaluate("document.querySelector('#comment').value.length") > 500
    assert await page.evaluate(
        "['Linkedin','Github','Autre'].map(p => document.querySelector(`input[placeholder=${p}]`).value)"
    ) == ["", "", ""]
    assert lines[-1]["kind"] == "end" and lines[-1]["result"] == "ready"


async def test_a_page_that_scrolls_with_an_animation_is_ready_too(page, tmp_path):
    """Live, a hosted careers page: the page sets `scroll-behavior: smooth` on its root.

    The ready check went back to the top of the page with a scroll that the page then drew
    over half a second, read the page while it moved, and took that for a page that changed.
    """
    await page.add_style_tag(content="html { scroll-behavior: smooth }")
    model = Filler()
    result, lines = await run(page, model, tmp_path)
    assert result.stop == "ready" and result.report.ready, [line["result"] for line in lines]
    assert result.no_progress == 0
    assert model.calls <= 8 and result.steps <= 8


async def test_optional_fields_that_the_model_leaves_to_the_owner_do_not_block(page, tmp_path):
    result, lines = await run(page, Filler(ask=OPTIONAL), tmp_path)
    assert result.stop == "ready" and result.report.ready
    assert result.open_questions == [] and result.needs_you == []
    assert result.report.left_empty == OPTIONAL
    assert [line["target"] for line in lines if line["kind"] == "leave"] == OPTIONAL


async def test_a_required_empty_field_is_never_ready(page, tmp_path):
    """The letter is required. Without it, DONE and the no-progress stop both hand over."""
    result, _ = await run(page, Filler(letter=False), tmp_path)
    assert result.stop == "needs_owner" and not result.report.ready
    assert any("lettre de motivation" in name.casefold() for name in result.report.missing)

    await page.set_content(FIXTURE.read_text(encoding="utf-8"))
    result, _ = await run(page, Filler(letter=False, after="scroll"), tmp_path)
    assert result.stop == "needs_owner" and not result.report.ready
    assert result.no_progress == agent.MAX_IDLE_STEPS
    assert any("lettre de motivation" in name.casefold() for name in result.report.missing)

    # Asked of the owner, a required field stays an open question.
    await page.set_content(FIXTURE.read_text(encoding="utf-8"))
    model = Filler(letter=False)
    model.ask = ["Ajouter une lettre de motivation"]
    result, _ = await run(page, model, tmp_path)
    assert result.stop == "needs_owner" and not result.report.ready
    assert len(result.open_questions) == 1 and not result.open_questions[0]["settled"]


async def test_scrolling_up_and_down_stops_after_four_steps_and_goes_to_the_owner(page, tmp_path):
    model = Filler(after="scroll")
    result, lines = await run(page, model, tmp_path, max_actions=60)
    # Five fills and the scroll to the letter are useful; four idle scrolls end the run.
    assert model.calls <= 6 + agent.MAX_IDLE_STEPS
    assert result.no_progress == agent.MAX_IDLE_STEPS
    stop = next(line for line in lines if line["kind"] == "stop")
    assert stop["result"].startswith(agent.NO_PROGRESS)
    # The form is complete, so it is reported ready, and the owner is told why JobPilot stopped.
    assert result.report.ready
    assert _owner_message(result).startswith("JobPilot stopped: no progress (4 steps")


async def test_a_required_list_beside_the_drop_zone_is_not_part_of_it(page, tmp_path):
    """Starred words beside a file input are the file's own only when they speak of a file."""
    await page.evaluate("""() => {
        const zone = document.querySelector('.drop'), box = document.createElement('div');
        box.innerHTML = '<span>Type de contrat *</span><div>Choisir…</div>';
        zone.parentElement.insertBefore(box, zone);
    }""")
    result, _ = await run(page, Filler(), tmp_path)
    assert result.stop == "needs_owner" and not result.report.ready
    assert any("Type de contrat" in name for name in result.report.missing)


async def test_a_sentence_that_requires_every_field_keeps_the_question(page, tmp_path):
    await page.evaluate("""() => {
        const note = document.createElement('p');
        note.textContent = 'Merci de renseigner les champs ci-dessous, ils sont obligatoires.';
        document.querySelector('form').prepend(note);
    }""")
    result, lines = await run(page, Filler(ask=OPTIONAL), tmp_path)
    assert result.stop == "needs_owner"
    assert len(result.open_questions) == len(OPTIONAL)
    assert not any(line["kind"] == "leave" for line in lines)


async def test_a_list_named_by_its_value_is_a_list_in_the_trace():
    action = dict(kind="click", role="combobox", label="Bac+5 (Master Génie Civil)", node=1)
    assert agent._target(action) == "list"


@pytest.mark.parametrize("panel", [False, True])
async def test_scrolling_down_a_long_posting_to_reach_the_form_is_progress(page, tmp_path, panel):
    """Seven scrolls through text with no field: each shows a part never shown before."""
    await page.evaluate("""() => {
        const text = document.createElement('div');
        text.style.height = '4000px';
        text.textContent = 'Le poste : essais sur mortiers et bétons au laboratoire.';
        document.querySelector('form').before(text);
    }""")
    if panel:  # The page does not scroll: a panel inside it does.
        await page.evaluate("""() => {
            const panel = document.createElement('div');
            panel.style.cssText = 'height:100vh;overflow:auto';
            panel.append(...document.body.childNodes);
            document.body.append(panel);
            document.documentElement.style.overflow = document.body.style.overflow = 'hidden';
        }""")
    model = Filler()
    result, lines = await run(page, model, tmp_path)
    scrolls = [line for line in lines if line["kind"] == "scroll" and line.get("model")]
    assert len(scrolls) > agent.MAX_IDLE_STEPS
    assert result.stop == "ready" and result.no_progress == 0
    assert not any(line["kind"] == "stop" for line in lines)


async def test_waiting_on_a_page_that_goes_on_is_not_a_stop(page, tmp_path, monkeypatch):
    """An upload in progress changes the page at each look: those steps are progress."""
    await page.evaluate("""() => {
        const bar = document.createElement('p'); bar.id = 'progress';
        document.querySelector('form').append(bar);
        let done = 0;
        window.ticker = setInterval(() => { bar.textContent = `Envoi ${++done} %`; }, 1000);
    }""")

    class Waits(Filler):
        waits = 0

        async def complete_json(self, text, schema, image=None, timeout=45):
            answer = await super().complete_json(text, schema, image=image, timeout=timeout)
            if answer["operation"] == "WAIT":
                self.waits += 1
                if self.waits > 6:
                    await page.evaluate("clearInterval(window.ticker)")
                    return DONE
            return answer

    model = Waits(after="wait")
    result, lines = await run(page, model, tmp_path)
    assert model.waits > agent.MAX_IDLE_STEPS
    assert result.no_progress == 0 and not any(line["kind"] == "stop" for line in lines)
    assert result.stop == "ready"


async def test_the_trace_names_each_step_and_holds_no_value(page, tmp_path):
    result, lines = await run(page, Filler(), tmp_path)
    assert result.stop == "ready"
    text = json.dumps(lines, ensure_ascii=False)
    for private in ("Ines", "Caradec", "example.org", "39 98", "Lyon", "souhaite mener"):
        assert private not in text
    fills = [line for line in lines if line["kind"] == "fill"]
    assert [line["value_len"] for line in fills[:4]] == [4, 7, 24, 17]
    assert fills[-1]["value_len"] == len(LETTER.strip()[:1200])
    assert all(line["model"] == "scripted" and "model_s" in line for line in fills)
    assert all("pace_s" in line and "work_s" in line for line in lines)
    assert [line["kind"] for line in lines][0] == "upload"
    # Every step but the last knows whether the page changed after it.
    assert all("page_changed" in line for line in fills)


@pytest.mark.asyncio(loop_scope="module")
async def test_a_label_in_the_trace_loses_what_the_owner_entered():
    private = ["Ines Caradec", "Ines", "ines.caradec@example.org", "+33 6 39 98 12 34"]
    from backend.applier.harness.trace import private_values

    known = private_values(private)
    assert safe_label("Continue as Ines Caradec", known) == "Continue as [value]"
    assert safe_label("Signed in: other@example.org, 06 12 34 56 78", known) == (
        "Signed in: [address], [number]"
    )
    assert len(safe_label("x" * 500)) == 80
    # Accents, capitals and the name of the uploaded file are not told apart from the value.
    names = private_values(["Hélène", "François", "Li", "Wu"])
    assert safe_label("Supprimer CV_Helene_Francois.pdf", names) == "Supprimer [file]"
    assert safe_label("Bonjour HELENE francois", names) == "Bonjour [value] [value]"
    assert safe_label("Continue as Li Wu", names) == "Continue as [value] [value]"
    assert safe_label("Linkedin", names) == "Linkedin"  # "Li" only as a whole word
    assert safe_label("14 rue des Lilas, 69007 Lyon", ["Lyon"]) == "14 rue des Lilas, [number] [value]"
    # "Yes" is the value of many facts and the name of many buttons: it is not scrubbed.
    assert safe_label("Yes", private_values(["Yes", "No"])) == "Yes"
