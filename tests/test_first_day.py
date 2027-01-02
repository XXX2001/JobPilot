"""The false holds of the first day: the real forms of 2 January 2027, with invented names."""

import random
import re
import time

import pytest

from backend.applier.harness import denials, runner
from backend.applier.harness import unattended as u
from backend.applier.harness.controls import document_for
from backend.applier.harness.form_model import Fact
from backend.applier.harness.infer import Papers, Proposal, allowed
from backend.applier.harness.outcome import HarnessResult, open_question
from backend.applier.harness.snapshot import observe
from tests.test_autopilot_holds import (  # noqa: F401
    BOTH,
    LINKEDIN,
    TOAST,
    Exact,
    auto,
    browser,
    modal,
    offline,
    site,
    tab,
)

pytestmark = pytest.mark.asyncio(loop_scope="module")

NOTICE = u.SITE_NOTICES["linkedin"]


def powered(name):
    return NOTICE.replace("powered by LinkedIn", f"powered by {name}")


# ── The notice of the job site, with the name of the system behind it ─────────

@pytest.mark.parametrize("name, passes", [
    ("Workable", True), ("iCIMS", True), ("join.com", True),
    ("Workable Keeps Everything", False), ("Workable Resume Bank", False),
    ("Workable_and_all_its_friends", False),
    ("Workable and its partners", False), ("Workable, who sells it", False),
    ("Workable. Your data is sold to advertisers", False), ("Workable Your", False),
    ("our Partners", False), ("Workable Marketing Newsletter", False), ("", False),
])
def test_the_notice_may_name_another_system_and_nothing_else(name, passes):
    line = powered(name)
    assert u.site_notice(line, "linkedin") is passes
    assert not u.site_notice(line, "indeed")
    assert u.site_notice(line.replace("saved", "shared"), "linkedin") is False


# ── The counter of the site under the button of a step ────────────────────────

@pytest.mark.parametrize("text, measured, held", [
    ("Email address*\nNext\n0 notifications", True, False),
    ("Mobile phone number*Email address* ines@example.org\nNext\n0 notifications", True, False),
    ("Email address*\nSubmit application\n2 notifications", True, False),
    ("Every week you get by e-mail\n5 alerts", True, True),
    ("Every week you get\nby e-mail\n5 alerts", True, True),
    ("Next you get by e-mail\n5 alerts", True, True),
    ("Every week you get by e-mail\nNext\n5 alerts", True, True),
    ("Every week you get by e-mail\nSubmit application\n5 alerts", True, True),
    ("Sent to your\nE-mail address\nNext\n5 alerts", True, True),
    ("Vous recevez chaque semaine par e-mail\nSuivant\n5 notifications", True, True),
    ("Email address*\nNext\n0 notifications", False, True),  # no page of a job site read live
])
def test_a_count_under_the_button_of_a_step_is_the_counter_of_the_site(text, measured, held):
    assert bool(u.accepted_by_sending([text], measured=measured)) is held
    assert bool(u.conditions([text], measured=measured)) is held


# ── What the last page shows ──────────────────────────────────────────────────

FACTS = [Fact("t", "Title", "Ms"), Fact("profile_email", "email", "ines@example.org")]


@pytest.mark.parametrize("line, measured, held", [
    ("Your title: Laboratory Technician", True, False), ("Your title: Ms", True, False),
    ("Your title: Mr", True, True), ("Your title: Mr Durand", True, True),
    ("Your title: Hr. Durand", True, True), ("Your title: Mgr", True, True),
    ("Your title: Mx.", True, True), ("Your title: Señora", True, True),
    ("Title: Dr", True, True), ("Title: Hr. Durand", True, True), ("Title: Señor", True, True),
    ("Your title: Laboratory Technician", False, True),  # no page of a job site read live
])
def test_a_job_title_is_no_other_form_of_address(line, measured, held):
    assert bool(u.contradicts([line], [], FACTS, measured=measured)) is held


@pytest.mark.parametrize("over, job, passes", [
    (["Contact info", "Apply to Invented Robotics", "1 notification"], "Project Manager", True),
    (["Apply for Project Manager"], "Project Manager", True),
    (["Contact info", "Your manager"], "Project Manager", False),
    (["Your assistant"], "Laboratory Assistant", False), (["Recruiter"], "Recruiter", False),
    (["Previous employer"], "Engineer", False), (["HR department"], "Engineer", False),
])
def test_what_stands_over_the_address_speaks_of_nobody_else(over, job, passes):
    assert u.account_address(over, job, "Invented Robotics") is passes


def test_a_title_that_jobpilot_answered_itself_is_still_compared():
    assert u.contradicts(["Job title: Engineer"], [("Job title", "Technician")], FACTS)


# ── The address of the account ────────────────────────────────────────────────

ACCOUNT = "ines.account@example.org"
MAIL = ('<label for="mail">Email address*</label><select id="mail" required>\n'
        '      <option>Select an option</option><option selected>ines.caradec@example.org</option>'
        '</select>')
LAST_FIELD = '<input id="phone" type="text" required>`'


def real_form(*changes, mail=f"<option>{ACCOUNT}</option>", label="Email address*", system="Workable"):
    """The form as it was held: the address of the account last on the first step, the counter of
    the site under the button, another system in the notice, and jobs of the site's profile."""
    return modal(
        (MAIL, ""), (LAST_FIELD, LAST_FIELD[:-1] + f'<label for="mail">{label}</label>'
                     f'<select id="mail" required>{mail}</select>`'),
        ("powered by LinkedIn", f"powered by {system}"),
        ('<h2 id="t">Apply to Example</h2>', '<h2 id="t">Apply to Invented Robotics</h2>'),
        (TOAST[0], TOAST[1].replace("1 notification", "0 notifications")),
        ("<h4>Resume</h4>", "<h4>Work experience</h4><p>Your title</p><p>Laboratory Technician</p>"
                            "<h4>Resume</h4>"), *changes)


async def test_the_form_that_was_held_is_sent(site):  # noqa: F811
    site.pages["www.linkedin.com"] = real_form()
    request, application = await site.run(LINKEDIN, Exact, **BOTH)
    assert site.pressed[-2] == "Submit application", request.reason
    assert application.status in {"applied", "needs_verification"}
    assert f"Address of the account on the site, sent with the form: {ACCOUNT}" in request.reason


@pytest.mark.parametrize("page, reason", [
    # The account of another person, the address of another person, and a list of anything.
    (dict(changes=[("<p>Inès Caradec</p>", "<p>Paul Durand</p>")]), ACCOUNT),
    (dict(label="Email address of your referee*"), ACCOUNT),
    (dict(mail=f"<option>{ACCOUNT}</option><option>Other</option>"), ACCOUNT),
    (dict(mail=f"<option>{ACCOUNT}</option><option>ines.caradec@example.org</option>"), ACCOUNT),
    (dict(changes=[("<h3>Contact info</h3>", "<h3>Contact info</h3><h4>Previous coach</h4>")]),
     ACCOUNT),
    (dict(changes=[("<p>Greece</p></div>", "<p>Greece</p></div><p>We write to the school at</p>")]),
     ACCOUNT),
    (dict(mail="<option>ines@home.example</option><option selected>" + ACCOUNT + "</option>"),
     ACCOUNT),
    (dict(changes=[("<p>Greece</p></div>", "</div><p>Person to notify</p>")]), ACCOUNT),
    # The last page shows another address than the one that the site put in.
    (dict(changes=[("<p>${data.mail}</p>", "<p>someone.else@example.org</p>")]), "someone.else@"),
    # A word more than the name of the system.
    (dict(system="Workable and its partners"), "workable and its partners"),
])
async def test_what_is_not_proven_of_such_a_form_still_holds_it(site, page, reason):  # noqa: F811
    site.pages["www.linkedin.com"] = real_form(
        *page.get("changes", ()), **{k: v for k, v in page.items() if k != "changes"})
    request, _ = await site.run(LINKEDIN, Exact, **BOTH)
    assert "Submit application" not in site.pressed, request.reason
    assert reason in request.reason, request.reason


# ── An employer by its short name ─────────────────────────────────────────────

LONG = "ACMEA SANTE ANIMALE"


@pytest.mark.parametrize("question, company, denied", [
    ("Avez-vous déjà travaillé pour Acmea ? *", LONG, True),
    ("Have you ever worked for Acmea?", "Acmea Animal Health Inc.", True),
    ("Avez-vous déjà travaillé pour Acmea Sante Animale ?", LONG, True),  # the whole name too
    ("Have you ever worked at Example Robotics?", "Example Robotics GmbH", True),
    ("Avez-vous déjà travaillé pour Acmea Logistique ?", LONG, False),  # another company
    ("Avez-vous déjà travaillé pour Autrea ?", LONG, False),
    ("Avez-vous déjà travaillé pour une banque ?", "Banque Fictive", False),
    ("Avez-vous déjà travaillé pour acmea ?", LONG, False),  # a word, not a name
    ("Avez-vous déjà travaillé pour Laboratoire ?", "Laboratoire Fictif", False),
    ("Have you ever worked for Motion?", "Motion Zorbax", False),  # a CV holds it as a word
    ("Have you ever worked for Government?", "Government Digital Service", False),
    ("Have you ever worked with Excel?", "Excel Logistics", False),
    ("Have You Ever Worked For Children Before?", "Children Worldwide", False),
    ("Avez-vous le droit de travailler pour Acmea ?", LONG, False),
])
def test_an_employer_is_known_by_the_first_word_of_its_name(question, company, denied):
    assert denials.may_deny(question, company) is denied


def test_a_consent_that_was_left_says_what_stands_beside_it():
    result = HarnessResult("needs_owner", None, {}, ["J'accepte *"], [], [], 1)
    result.open_questions = [
        open_question("J'accepte *", kind="consent") | {"beside": "Règlement du vivier"}]
    said = runner.why_unsent(result, [])
    assert "no answer for: J'accepte *" in said and "Règlement du vivier" in said


@pytest.mark.parametrize("around, document", [
    ("Resume *", "cv"), ("Votre CV", "cv"), ("Cover letter", None), ("Diploma", None),
    ("Resume and cover letter", None), ("", None),
    ("Diploma (if not mentioned in your CV) *", None), ("Do not attach your resume here", None),
    ("Other documents, in addition to your CV", None), ("Curriculum", None),
])
@pytest.mark.parametrize("empty", [
    "No file selected Choose File", "Aucun fichier sélectionné Parcourir",
    "Keine Datei ausgewählt Durchsuchen"])
def test_an_upload_that_only_says_it_is_empty_is_named_by_the_words_around_it(
        around, document, empty):
    target = {"label": empty, "nearby_text": empty, "around": [empty, f"{around} {empty}".strip()],
              "accept": ".pdf"}
    assert document_for(target, {"cv": "cv.pdf"}, single_upload=True) == document


@pytest.mark.parametrize("papers, answer", [
    ("Technician in a water laboratory", "Non"),
    ("Technician at Acmea, 2021-2023", None), ("Technicienne chez ACMEA SANTE ANIMALE", None)])
def test_the_papers_that_name_such_an_employer_stop_the_no(papers, answer):
    no = Proposal(answer="Non", basis="absent", about="travaillé pour Acmea")
    assert allowed("Avez-vous déjà travaillé pour Acmea ? *", ["Oui", "Non"], no,
                   Papers(papers, company=LONG)) == answer


def test_the_document_of_a_pressed_button_is_not_changed_by_the_words_around_the_field():
    empty = "No file selected Choose File"
    target = {"label": empty, "nearby_text": empty, "around": [empty, f"Resume {empty}"]}
    both = {"cv": "cv.pdf", "letter": "letter.pdf"}
    assert document_for(target, both, default="letter") == "letter"
    assert document_for(target, both) == "cv"


# ── A page that is mostly empty lines ─────────────────────────────────────────

def old_lines(text):
    return [" ".join(line.split()) for line in u._RUNS_ON.sub(" ", text).splitlines()]


@pytest.mark.parametrize("gap", ["\n", " \n", "\n      \n", "\r\n", "\xa0\n", " "])
def test_thousands_of_empty_lines_cost_no_time(gap):
    began = time.monotonic()
    lines = u._lines("Country*" + gap * 20_000 + "Albania")
    assert time.monotonic() - began < 2
    assert " ".join(filter(None, lines)) == "Country* Albania"


def test_a_short_gap_reads_as_before():
    draw = random.Random(1)
    for _ in range(3000):
        text = "".join(draw.choice(
            ["\n", " ", "\n\n", "\t", "\u2028", "\r\n", "the", "Terms", "of", ",", ":", "and", "(", "We", "é"])
            for _ in range(12))
        assert list(filter(None, u._lines(text))) == list(filter(None, old_lines(text))), repr(text)


LIST = """<div id="list"></div><script>
customElements.define('x-entry', class extends HTMLElement { connectedCallback() {
  this.attachShadow({mode: 'open'}).innerHTML = `
      <div>

        <span>
          <slot></slot>
        </span>
      </div>
`; }});
document.getElementById('list').innerHTML = Array.from({length: 240}, (_, i) => `
  <x-entry role="option">

    Land ${i}

  </x-entry>
`).join('');</script>"""


async def test_a_list_of_web_components_is_read_at_once(tab):  # noqa: F811
    await tab.page.set_content(f"<h1>Apply</h1><label>Name<input></label>{LIST}")
    await observe(tab.page)
    began = time.monotonic()
    read = await u.read_page(tab.page)
    assert max(len(gap) for gap in re.findall(r"\s+", "\n".join(read.words))) > 500
    u.step_lines(read, False)
    assert u.accepted_by_sending(read.words) == []
    assert time.monotonic() - began < 5


async def test_long_review_with_the_letter_and_a_follow_box(site, monkeypatch):
    """The recorded modal layout with the longer review and written text from the retry."""
    from unittest.mock import AsyncMock

    from backend.applier.harness.writing import Text
    from tests.test_site_forms import fa
    letter = "I enjoy working in a laboratory.\nThank you for considering my application."
    monkeypatch.setattr(runner.Filling, "write", AsyncMock(return_value=Text(letter, "scripted")))
    site.pages["www.linkedin.com"] = real_form(
        ("const STEP3 = ''", """const STEP3 = '<div><label>Cover letter<textarea required id="letter"></textarea></label></div>'"""),
        ("form.querySelectorAll('input,select')", "form.querySelectorAll('input,select,textarea')"),
        ("<h4>Contact info</h4>", """<h4>Contact info</h4><button type="button">Edit Contact info</button>
        <h4>Cover letter</h4><p style="white-space:pre-line;min-height:1100px">${data.letter}</p>"""))

    class Review(Exact):
        async def complete_json(self, prompt, schema, **kwargs):
            for e in fa._page_of(prompt)["elements"]:
                if e["label"] == "Cover letter" and not e.get("value") and "TYPE_TEXT" in e["operations"]:
                    return dict(page_kind="application_form", operation="TYPE_TEXT",
                                target=e["index"], value_source="written_answer")
            return await super().complete_json(prompt, schema, **kwargs)

    request, application = await site.run(LINKEDIN, Review, send_written=True, **BOTH)
    assert "Edit Contact info" not in site.pressed
    assert site.pressed.count("Submit application") == 1, request.reason
    assert site.pressed[-1].endswith("follow=false")
    assert application.status in {"applied", "needs_verification"}
