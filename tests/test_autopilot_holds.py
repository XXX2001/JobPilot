"""Pages that autopilot must leave to the owner, from the queue to the click.

Each of them was sent once: a critic ran them against the first version.
"""

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import urlsplit

import pytest

from backend.applier import autopilot, prepare, site_policy
from backend.applier.engine import ApplicantInfo
from backend.applier.harness import account_flow, accounts, form_config, runner
from backend.applier.harness import unattended as u
from backend.applier.harness.agent import same_value
from backend.applier.harness.form_model import Fact
from backend.browser import choices, sessions
from backend.config import settings
from backend.database import AsyncSessionLocal
from backend.models import (
    Application,
    AutopilotSetting,
    FormModelSetting,
    PrepareRequest,
    SearchSettings,
    UserProfile,
)
from backend.scraping import chrome_reader
from backend.utils.time import naive_utc_now
from tests.test_autopilot_send import FILL, NAME, auto, events, form  # noqa: F401
from tests.test_harness_facts import ScriptedModel
from tests.test_harness_runner import browser, offline, tab  # noqa: F401
from tests.test_prepare import rows, seed
from tests.test_site_forms import APPLICANT, SITES, WORK, YEARS, Model, fa

pytestmark = pytest.mark.asyncio(loop_scope="module")


# ── Words of the page ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("text", [
    "A non-refundable application fee of 25 EUR will be charged to your saved card.",
    "Total due today: 25.00 EUR.",
    "Application: 25 €",
    "Terms of the paid placement service (15 % of your first salary)",
    "We keep 15 % of your first salary.",
    "Submitting your application subscribes you to our newsletter.",
    "Your application signs you up for job alerts.",
    "We will add you to our talent community and send you news about Example.",
    "Applicants agree to receive marketing e-mails from Example and its partners.",
    "Your CV will be shared with our partner companies and recruitment agencies.",
    "All applicants are subject to a credit and criminal background check, authorised by this "
    "application.",
    "Sending = consent to marketing.",
    "The candidate certifies that the information provided is accurate and complete.",
    "Des frais de dossier de 30 € seront prélevés lors de la validation de la candidature.",
    "Votre candidature sera conservée dans notre vivier et partagée avec nos filiales.",
    "Vous serez inscrit à notre lettre d'information.",
    "Vos antécédents seront vérifiés.",
    "Le candidat déclare que ses réponses sont exactes.",
    "Ihre Bewerbung wird an unsere Partnerunternehmen weitergegeben.",
    "Für die Bewerbung wird eine Gebühr berechnet.",
    "Sie werden für unseren Newsletter angemeldet.",
    "Wir führen eine Bonitätsprüfung durch.",
    "Der Bewerber bestätigt die Richtigkeit seiner Angaben.",
    "By clicking Accept you agree to the use of cookies.",
    "news\u00adletter",
    "Your free trial starts today and renews every month.",
    "Third\u2011party recruiters get your data. Opt\u2011in to e\u2011mails is part of it.",
    "We will check your references and run a DBS check.",
    "You will receive our weekly job digest by e-mail.",
    "Your premium plan starts when you apply.",
    "Votre CV sera diffusé auprès d'autres recruteurs.",
    "Une cotisation mensuelle est due.",
    "Vous nous donnez procuration.",
    "Für die Bewerbung fällt eine Bearbeitungsgebühr an.",
    "Die Newsletteranmeldung ist in der Bewerbung enthalten.",
    "Die Datenweitergabe an andere Unternehmen erfolgt automatisch.",
    "Mit der Bewerbung beginnt Ihr Probeabo.",
    "Alle Angaben sind korrekt und vollständig.",
])
def test_a_word_that_may_bind_the_owner_holds_the_form(text):
    found = u.accepted_by_sending([text])
    assert found and not all(u.notice_only(sentence) for sentence in found)
    assert u.conditions([text]) == [" ".join(text.replace("\u00ad", "").split())]


@pytest.mark.parametrize("text", [
    "Send application", "Submit your application", "Postuler à cette offre", "Jetzt bewerben",
    "Step 1 of 3", "Thank you for your interest in Example.", "Salary: 40,000 EUR a year",
    "Are you authorised to work in the European Union?", "Upload your resume", "Share this job",
    "Les champs marqués * sont obligatoires.", "Vollständiger Name", "Confirm email",
    "Be sure to include an updated resume", "Upload your latest CV", "The employer sees your answers.",
    "This site is protected by reCAPTCHA and the Google Privacy Policy and Terms of Service apply.",
])
def test_the_ordinary_words_of_a_form_do_not(text):
    assert u.conditions([text]) == []


@pytest.mark.parametrize("text, more", [
    ("We will send the resume stored in your profile: old_cv_2019.pdf", True),
    ("old_cv_2019.pdf", True), ("robin_cv.pdf", False),
    ("Your previous cover letter will be used.", True),
    ("Le CV enregistré sera envoyé.", True),
    ("Ihr gespeicherter Lebenslauf wird verwendet.", True),
    ("My CV (May 2023)", True), ("Your last CV goes along with this application.", True),
    ("Current resume: General CV", True),
])
def test_a_document_that_jobpilot_did_not_attach_holds_the_form(text, more):
    for allowed in (False, True):  # the permission for a profile is none for a document
        assert bool(u.kept_by_the_site([text], ["robin_cv.pdf"], profile=allowed)) is more


def test_the_copy_of_a_profile_needs_the_permission_for_it():
    text = "The employer will also receive a copy of your profile."
    assert u.kept_by_the_site([text]) and not u.kept_by_the_site([text], profile=True)
    assert not u.kept_by_the_site(["LinkedIn profile URL"])
    assert u.kept_by_the_site(["Your profile is part of this application."])


@pytest.mark.parametrize("text", [
    "I confirm the personal data in this application",
    "Je confirme les données personnelles de cette candidature",
    "I accept the personal data in this application",
    "I acknowledge that my personal data is complete",
])
def test_a_declaration_of_facts_is_no_notice(text):
    assert not u.notice_only(text)


def test_terms_of_the_service_stay_a_notice():
    assert u.notice_only("I accept the general conditions of the service")
    assert u.notice_only("I confirm that I have read the privacy policy")


@pytest.mark.parametrize("shown, same", [
    ("Ada", True), (" Ada ", True), ("Ada-Marie Smith (also known as Bob)", False),
    ("ADA", False), ("Ada.", False), ("", False),
])
def test_the_value_shown_is_the_value_typed(shown, same):
    assert same_value("Ada", shown) is same


def test_a_phone_number_may_be_formatted_and_nothing_else():
    assert same_value("+33612345678", "+33 6 12 34 56 78")
    assert same_value("+33612345678", "06 12 34 56 78")
    assert not same_value("+33612345678", "06 12 34 56 78 Bob")
    assert not same_value("+33612345678", "06 12 34 56 79")
    assert not same_value("40000", "40,000")


@pytest.mark.parametrize("question", [
    "Date of birth", "Place of birth", "Nationality", "Citizenship", "Social security number",
    "National insurance number", "ID card number", "Passport", "Bank account", "IBAN", "Tax number",
    "Date de naissance", "Lieu de naissance", "Nationalité", "Numéro de sécurité sociale",
    "Numéro de carte d'identité", "Passeport", "RIB", "Numéro fiscal",
    "Geburtsdatum", "Geburtsort", "Staatsangehörigkeit", "Sozialversicherungsnummer",
    "Personalausweisnummer", "Reisepass", "Kontonummer", "Steuernummer",
    "DOB", "D.O.B.", "Né(e) le", "NI number", "Passnummer", "Pass-Nr.", "Numéro INSEE",
    "Social-security number", "N° de sécu", "Government ID", "Geb.-Datum", "SV-Nummer", "BLZ",
    "Sort-code", "Account holder", "Credit card", "VAT number",
])
@pytest.mark.parametrize("new", [True, False])
def test_what_identifies_a_person_is_always_the_owners(question, new):
    fact = Fact("a", question, "x")
    result = SimpleNamespace(site_filled=[f"{question}: x"], answers_used=[
        dict(question=question, value="x", fact_id="a", new=new)])
    assert u.unproven(result, [fact]) == [question]
    result.site_filled = []
    assert u.unproven(result, [fact]) == [question]


@pytest.mark.parametrize("question", ["Salary expectation", "Notice period", "Work permit for France"])
def test_other_stored_answers_go(question):
    result = SimpleNamespace(site_filled=[], answers_used=[
        dict(question=question, value="x", fact_id="a", new=True)])
    assert u.unproven(result, [Fact("a", question, "x")]) == []


@pytest.mark.parametrize("inside, outside, held", [
    (["Contact info"], ["Engineer"], False), (["Personal information"], ["Engineer"], False),
    (["Submit your application"], [], False), (["Tell us about yourself"], [], False),
    (["Employee referral"], [], True), (["Recommended by"], [], True), (["Witness"], [], True),
    (["Coordonnées"], [], False), (["Persönliche Angaben"], [], False),
    ([], ["Example is hiring"], False), ([], ["Project Manager at Example"], False),
    (["Emergency contact"], [], True), ([], ["Emergency contact"], True),
    (["Reference 1"], [], True), (["Your manager"], [], True), (["Previous employer"], [], True),
    (["Personne à contacter en cas d'urgence"], [], True), (["Conjoint"], [], True),
    (["Notfallkontakt"], [], True), (["Angaben zum Vorgesetzten"], [], True),
])
@pytest.mark.parametrize("new", [True, False])
def test_the_title_above_a_field_is_part_of_its_question(inside, outside, held, new):
    result = SimpleNamespace(site_filled=["Email: a@example.com"], answers_used=[
        dict(question="Full name", value="Ada", fact_id="n", new=new,
             above=dict(inside=inside, outside=outside))],
        above={"Email: a@example.com": dict(inside=inside, outside=outside)})
    facts = [Fact("n", "Full name", "Ada"), Fact("e", "Email", "a@example.com")]
    found = u.unproven(result, facts, "Project Manager Example")
    assert found == (["Full name", "Email"] if held else [])


# ── Whole pages ───────────────────────────────────────────────────────────────

MARKETING = "you agree to receive marketing e-mails"


def shadow(html, mode="closed"):
    return f"<div id=h></div><script>h.attachShadow({{mode:'{mode}'}}).innerHTML='{html}'</script>"


def under(title):
    return (f"{title}<label>Full name <input required></label>"
            "<label>E-mail <input required></label>")


OTHER = [*FILL, ("TYPE_TEXT", "Full name", "profile_full_name"),
         ("TYPE_TEXT", "E-mail", "profile_email")]


@pytest.mark.parametrize("html, reason", [
    # What the page says, wherever it stands.
    (form(NAME, "<p>Total due today: 25.00 EUR.</p>"), "the page says"),
    (form(NAME, more="<p>We add you to our talent community.</p>"), "the page says"),
    (form(NAME, "<span>newsletter</span>"), "the page says"),
    (form(NAME, f'<img alt="By sending {MARKETING}" width=300 height=40 '
                'src="data:image/gif;base64,R0lGODlhAQABAAAAACw=">'), "the page says"),
    (form(NAME, f'<input disabled placeholder="By sending {MARKETING}">'), "the page says"),
    (form(NAME, f"<svg width=600 height=30><text y=20>By sending {MARKETING}</text></svg>"),
     "the page says"),
    (form(NAME).replace('id="submit"', f'id="submit" data-tooltip="By sending {MARKETING}"'),
     "the page says"),
    (form(NAME, f"<p id=d hidden>By sending {MARKETING}</p>").replace(
        'id="submit"', 'id="submit" aria-describedby="d"'), "the page says"),
    (form(NAME, '<p><a href="/terms">Terms of the paid placement service</a></p>'),
     "the page says"),
    (form(NAME, '<input disabled value="Application fee: 25 EUR">'), "the page says"),
    (form(NAME, "<style>#c::before{counter-increment:a;content:counter(a) ' By sending you agree'}"
                "</style><p id=c></p>"), "the page says"),
    (form(NAME, "<style>li{list-style-type:'By sending you agree'}</style><ul><li>x</ul>"),
     "the page says"),
    (form(NAME, "<div contenteditable>Dear Example, I am Bob.</div>"), "the page filled in what no stored answer proves"),
    (form(NAME, "<p>First name: Bob</p>"), "the page shows another answer: First name: Bob"),
    (form(NAME, "<input type=hidden name=resume_id value=8841>"), "resume_id"),
    # A box to leave empty, whose label says more, or that means the opposite when it is empty.
    *((form(NAME, f"<label><input type=checkbox> {label}</label>"), "")
      for label in (
        "Send me job alerts. An application fee of 25 EUR is charged in any case.",
        "Send me the newsletter. Your data is shared with our partners when you apply.",
        "Newsletter. All applicants agree to a credit check.",
        "I do not want to receive marketing e-mails",
        "Tick this box if you do not wish to receive our newsletter",
        "Je ne souhaite pas recevoir la newsletter", "Ich möchte keine Neuigkeiten erhalten")),
    # What it holds and does not show.
    (form(NAME, '<input type=hidden name=newsletter_optin value=1>'), "newsletter_optin"),
    (form(NAME, '<label style="position:absolute;left:-9999px">Salary <input value=1></label>'),
     "the page filled in what no stored answer proves: Salary"),
    (form(NAME, '<label style="display:none">Salary <input value=1></label>'),
     "the page filled in what no stored answer proves"),
    (form(NAME, more=shadow(f"<p>By sending {MARKETING}</p>")), "could not be read"),
    (form(NAME, more=shadow("<label><input type=checkbox checked> Newsletter</label>")),
     "could not be read"),
    (form(NAME, more=shadow("<div id=i></div>", "open").replace(
        "</script>", ";h.shadowRoot.getElementById(`i`).attachShadow({mode:`closed`}).innerHTML="
        "`<p>Terms</p>`</script>")), "could not be read"),
    # Documents of the site.
    (form(NAME, '<h3>Resume</h3><div aria-selected="true">old_cv_2019.pdf</div>'), "it holds"),
    (form(NAME, '<h3>Files</h3><div aria-selected="true">My resume from May</div>'), "it holds"),
    (form(NAME, "<p>We will send the resume stored in your profile.</p>"), "it holds"),
])
async def test_the_page_goes_to_the_owner(auto, html, reason):  # noqa: F811
    application, request = await auto.run(html)
    assert auto.clicks == 0 and application.status == "cancelled"
    assert reason in request.reason


@pytest.mark.parametrize("title", [
    "<h3>Emergency contact</h3>", "<div class=section-title>Referee</div>",
    "<p>Votre conjoint</p>", "<button type=button>Emergency contact</button>",
    "<p>Emergency contact</p><p><b>Contact details</b></p>", "<p>Who referred you?</p>", "<h3>Notfallkontakt</h3>", "<h3>Previous employer</h3>",
])
async def test_the_owners_own_name_is_not_sent_for_another_person(auto, title):  # noqa: F811
    _, request = await auto.run(form(NAME, under(title)), OTHER)
    assert auto.clicks == 0
    assert "no stored answer proves the answer to: Full name, E-mail" in request.reason


GIF = "data:image/gif;base64,R0lGODlhAQABAAAAACw="


@pytest.mark.parametrize("picture", [
    f'<img width=300 height=40 src="{GIF}">',
    f'<img alt="" width=300 height=40 src="{GIF}">',
    f'<img alt="*" width=300 height=40 src="{GIF}">',
    "<canvas width=300 height=40></canvas>",
    "<canvas width=300 height=40>Your browser does not support the canvas element.</canvas>",
    f'<img alt="IMG_2231.png" width=300 height=40 src="{GIF}">',
    f'<div style="width:300px;height:40px;content:url({GIF})"></div>',
    f'<style>#d::before{{content:"";display:block;width:300px;height:40px;'
    f'background-image:url({GIF})}}</style><div id=d></div>',
    f'<style>#d::after{{content:url({GIF});display:block;width:300px;height:40px}}</style>'
    '<div id=d></div>',
    "<svg width=300 height=40><rect width=300 height=40 /></svg>",
    f'<div style="width:300px;height:40px;background-image:url({GIF})"></div>',
    '<div role=img style="width:300px;height:40px"></div>',
    f'<video width=300 height=40 poster="{GIF}"></video>',
])
@pytest.mark.parametrize("inside", [True, False])
async def test_a_picture_that_may_hold_words_goes_to_the_owner(auto, picture, inside):  # noqa: F811
    """Conditions drawn in a picture are words that nobody read."""
    html = form(NAME, picture) if inside else form(NAME, more=picture)
    application, request = await auto.run(html)
    assert auto.clicks == 0 and application.status == "cancelled"
    assert "a picture on the page has no text description" in request.reason


@pytest.mark.parametrize("picture", [
    f'<img alt="Example, the company" width=300 height=40 src="{GIF}">',
    f'<img width=24 height=24 src="{GIF}">', f'<img width=120 height=60 src="{GIF}">',
    '<canvas width=300 height=40 aria-label="Photo of the office"></canvas>',
    "<svg width=20 height=20><rect width=20 height=20 /></svg>",
    "<svg width=300 height=40><title>Example</title><rect width=300 height=40 /></svg>",
    f'<div style="width:600px;background-image:url({GIF})"><label>Notice period <input></label>'
    "</div>",
    f'<img hidden width=300 height=40 src="{GIF}">',
])
async def test_a_described_or_a_small_picture_does_not_hold(auto, picture):  # noqa: F811
    _, request = await auto.run(form(NAME, picture))
    assert auto.clicks == 1, request.reason


async def test_a_picture_on_a_step_that_is_gone_holds_too(auto):  # noqa: F811
    from tests.test_autopilot_send import STEPS

    html = STEPS.replace("<label>First name", f'<img width=300 height=40 src="{GIF}">'
                         "<label>First name")
    steps = [*FILL, ("CLICK", "Next", "none"), ("TYPE_TEXT", "Notice period", "answer_1")]
    _, request = await auto.run(html, steps, facts=[("Notice period", "2 months")])
    assert auto.clicks == 0
    assert "a picture on the page has no text description" in request.reason


@pytest.mark.parametrize("sentence", [
    "<p>Whom should we call if something happens to you?</p>",
    "<div>Who can vouch for your work at Example?</div>",
    "<span>Qui devons-nous prévenir en cas de problème ?</span>",
    "<p>Wen sollen wir im Notfall benachrichtigen?</p>",
    "<p>Tell us about the one who recommended you.</p>",
    "<div><div><em>For somebody we may reach when you are away</em></div></div>",
])
async def test_a_sentence_about_someone_without_a_role_holds_the_fields_under_it(
        auto, sentence):  # noqa: F811
    """No list of roles is complete: a sentence that no stored fact answers is the owner's."""
    _, request = await auto.run(form(NAME, under(sentence)), OTHER)
    assert auto.clicks == 0
    assert "no stored answer proves the answer to: Full name, E-mail" in request.reason


WHOM = "Whom should we call if something happens to you?"


@pytest.mark.parametrize("html", [
    # as a bare text in the box of the fields, in a label of no field, in a link
    form(NAME, f"<div>{WHOM}<br>{under('')}</div>"),
    form(NAME, f"<label>{WHOM}</label>{under('')}"),
    form(NAME, f'<p><a href="#help">{WHOM}</a></p>{under("")}'),
    # as the hint under the field, in the field's own box
    form(NAME, f"<div><label>Full name <input required></label><small>{WHOM}</small></div>"
               "<label>E-mail <input required></label>"),
])
async def test_the_sentence_holds_wherever_it_stands_by_the_field(auto, html):  # noqa: F811
    _, request = await auto.run(html, OTHER)
    assert auto.clicks == 0 and "no stored answer proves the answer to: Full name" in request.reason


async def test_the_sentence_holds_above_the_form_too(auto):  # noqa: F811
    _, request = await auto.run(f"<p>{WHOM}</p>" + form(under("")), OTHER[1:])
    assert auto.clicks == 0 and "no stored answer proves the answer to: Full name, E-mail" in request.reason


async def test_such_a_sentence_holds_without_a_form_element_too(auto):  # noqa: F811
    html = ("<div>" + NAME + under("<p>Whom should we call if something happens to you?</p>")
            + '<button id="submit" type="button" onclick="document.body.innerHTML=`<p>Thank you '
              'for applying!</p>`">Send application</button></div>')
    _, request = await auto.run(html, OTHER)
    assert auto.clicks == 0 and "no stored answer proves the answer to" in request.reason


@pytest.mark.parametrize("sentence", [
    "<p>Fields marked with * are required.</p>", "<p>Please fill in your details below.</p>",
    "<p>Les champs marqués d'un astérisque sont obligatoires.</p>", "<p>Contact information</p>",
    "<h3>Whom should we call?</h3><h3>Your details</h3>",
])
async def test_a_plain_note_above_the_fields_does_not_hold(auto, sentence):  # noqa: F811
    _, request = await auto.run(form(NAME, under(sentence)), OTHER)
    assert auto.clicks == 1, request.reason


async def test_the_hint_of_another_field_is_not_about_this_one(auto):  # noqa: F811
    html = form(NAME, "<div><label>Notice period <input></label><small>Tell us how soon you "
                      "could leave your employer</small></div>"
                      "<div><label>Full name <input required></label></div>")
    _, request = await auto.run(html, OTHER[:2])
    assert auto.clicks == 1, request.reason


async def test_a_hint_that_is_a_sentence_holds_the_field(auto):  # noqa: F811
    html = form(NAME, '<label>Full name <input required placeholder="The one we call if you '
                      'do not answer"></label>')
    _, request = await auto.run(html, OTHER[:2])
    assert auto.clicks == 0 and "no stored answer proves the answer to: Full name" in request.reason


LEAVES = """<form onsubmit="event.preventDefault(); STEP"><p id=bar>Step 1 of 3</p><div id=one>
<label>First name <input required></label><button type=button onclick="
CHANGE; bar.textContent='Step 3 of 3'; one.remove(); two.hidden=false">Next</button></div>
<div id=two hidden><label>Notice period <input id=notice></label><h3>Your answers</h3>SUMMARY
<button id=submit>Send application</button></div></form>""".replace(
    "STEP", "document.body.innerHTML='<p>Thank you for applying!</p>'")
TWO = [*FILL, ("CLICK", "Next", "none"), ("TYPE_TEXT", "Notice period", "answer_1")]
ROBERT = "one.querySelector('input').value = 'Robert'"


@pytest.mark.parametrize("change, summary, held", [
    # The script changes the value as the step goes: nothing shows it afterwards.
    (ROBERT, "", True),
    ("one.querySelector('input').value = ''", "", True),
    ("void 0", "", False),
    # The step is gone unread, and a summary shows another value in a row of its own.
    ("void 0", "<table><tr><th>First name</th><td>Robert</td></tr></table>", True),
    ("void 0", "<dl><dt>First name</dt><dd>Robert</dd></dl>", True),
    ("void 0", "<div><span>First name</span><span>Robert</span></div>", True),
    ("void 0", "<p><b>First name</b> Robert</p>", True),
    # ... or as one text after the other, in any box, or with a dash
    ("void 0", '<div style="display:grid;grid-template-columns:1fr 1fr"><div>First name</div>'
               "<div>Robert</div><div>Step</div><div>Review</div></div>", True),
    ("void 0", '<div><span>First name</span><span>Robert</span><a href="#one">Edit</a></div>',
     True),
    ("void 0", "<div><label>First name</label><span>Robert</span></div>", True),
    ("void 0", "<p>First name<br>Robert</p>", True),
    ("void 0", "<ul><li>First name – Robert</li></ul>", True),
    ("void 0", "<table><tr><td>1</td><th>First name</th><td>Robert</td><td>ok</td></tr></table>",
     True),
    ("void 0", "<ul><li>First name</li><li>Notice period</li></ul>", False),
    ("void 0", "<p>First name<br>Ada</p>", False),
    ("void 0", "<table><tr><th>First name</th><td>Ada</td></tr></table>", False),
    ("void 0", "<dl><dt>First name *</dt><dd>Ada</dd></dl>", False),
])
async def test_a_value_changed_as_its_step_left_the_page_is_not_sent(  # noqa: F811
        auto, change, summary, held):
    html = LEAVES.replace("CHANGE", change).replace("SUMMARY", summary)
    application, request = await auto.run(html, TWO, facts=[("Notice period", "2 months")])
    assert auto.clicks == (0 if held else 1), request.reason
    if held:
        assert application.status == "cancelled"


async def test_a_hint_about_another_person_holds_the_field(auto):  # noqa: F811
    html = form(NAME, '<label>Full name <input required placeholder="Name of your manager"></label>')
    await auto.run(html, OTHER[:2])
    assert auto.clicks == 0


async def test_under_a_plain_title_the_same_fields_are_sent(auto):  # noqa: F811
    _, request = await auto.run(form("<h2>Contact</h2>", NAME, under("<h3>Your details</h3>")), OTHER)
    assert auto.clicks == 1, request.reason


async def test_a_private_fact_with_the_same_words_waits_for_the_owner(auto):  # noqa: F811
    html = form(NAME, "<label>Date of birth <input required></label>")
    _, request = await auto.run(html, [*FILL, ("TYPE_TEXT", "Date of birth", "answer_1")],
                                facts=[("Date of birth", "1990-01-01")])
    assert auto.clicks == 0 and "no stored answer proves the answer to: Date of birth" in request.reason


async def test_a_stored_salary_is_sent(auto):  # noqa: F811
    html = form(NAME, "<label>Salary expectation <input required></label>")
    _, request = await auto.run(html, [*FILL, ("TYPE_TEXT", "Salary expectation", "answer_1")],
                                facts=[("Salary expectation", "40000")])
    assert auto.clicks == 1, request.reason


async def test_a_value_the_page_changed_is_not_sent(auto):  # noqa: F811
    html = form('<label>First name <input required onblur="if (!this.value.includes(`Bob`)) '
                'this.value += `-Marie Smith (also known as Bob)`"></label>')
    await auto.run(html)
    assert auto.clicks == 0


async def test_an_ordinary_hidden_field_and_a_step_behind_do_not_hold(auto):  # noqa: F811
    from tests.test_autopilot_send import STEPS

    html = STEPS.replace("<form ", "<form id=f ").replace(
        "<div id=two", "<input type=hidden name=csrf_token value=a1b2><div id=two")
    steps = [*FILL, ("CLICK", "Next", "none"), ("TYPE_TEXT", "Notice period", "answer_1")]
    _, request = await auto.run(html, steps, facts=[("Notice period", "2 months")])
    assert auto.clicks == 1, request.reason


# ── The last look, and the history ────────────────────────────────────────────


@pytest.mark.parametrize("script", [
    f"document.body.insertAdjacentHTML('beforeend', '<p>By sending {MARKETING}.</p>')",
    "document.body.insertAdjacentHTML('beforeend', '<p>Hello</p>')",
    "document.querySelector('form').insertAdjacentHTML('beforeend', "
    "'<input type=hidden name=optin value=1>')",
    "document.querySelector('form').setAttribute('onsubmit', 'event.preventDefault()')",
    "document.querySelector('form').action = '/elsewhere'",
    "document.body.insertAdjacentHTML('beforeend', '<a href=/terms>x</a>')",
    "document.body.appendChild(document.createElement('div')).attachShadow({mode: 'closed'})"
    ".innerHTML = '<p>By sending you agree</p>'",
])
async def test_the_last_look_sees_the_whole_page(auto, monkeypatch, script):  # noqa: F811
    original = autopilot.before_click

    async def meanwhile(*args, **kwargs):
        said = await original(*args, **kwargs)
        await auto.tab.page.evaluate(script)
        return said

    monkeypatch.setattr(autopilot, "before_click", meanwhile)
    _, request = await auto.run(form(NAME))
    assert auto.clicks == 0 and "changed after the last check" in request.reason
    assert not any("autopilot" in name for name in await events())  # no click, none in the history


async def test_the_history_names_the_click_after_it(auto, monkeypatch):  # noqa: F811
    noted = []
    original = autopilot.note_pressed

    async def note(request_id):
        noted.append(len(auto.tab.clicks))
        await original(request_id)

    monkeypatch.setattr(autopilot, "note_pressed", note)
    await auto.run(form(NAME))
    assert noted == [1] and (await events()).count(autopilot.PRESSED) == 1


async def test_a_history_that_cannot_be_written_does_not_change_the_outcome(monkeypatch):
    monkeypatch.setattr(autopilot.database, "AsyncSessionLocal", lambda: 1 / 0)
    await autopilot.note_pressed(1)


# ── Sites with a stored profile ───────────────────────────────────────────────

CV = fa.CV_NAME
FOLLOW = (' id="follow" checked>', ' id="follow">')
LINKEDIN, INDEED = "https://www.linkedin.com/jobs/view/1", "https://fr.indeed.com/viewjob?jk=1"


class Applicant(Model):
    """Names the button that sends when nothing else is left."""

    async def complete_json(self, prompt, schema, **kwargs):
        answer = await super().complete_json(prompt, schema, **kwargs)
        if answer["operation"] == "DONE":
            for element in fa._page_of(prompt)["elements"]:
                if (element.get("label") or "").startswith("Submit") and (
                    "CLICK" in element.get("operations", ())
                ):
                    return {"page_kind": "application_form", "operation": "CLICK",
                            "target": element["index"], "value_source": "none"}
        return answer


@pytest.fixture
def site(auto, monkeypatch, tmp_path):  # noqa: F811
    """Queue one job of a site and run it, with a copy of the site's pages."""
    monkeypatch.setitem(settings.__dict__, "SIGNED_IN_SITES", choices.SITES)
    monkeypatch.setattr("backend.applier.harness.site_entry._OPEN_S", 1)
    pages, pressed = {}, []

    async def serve(route):
        url = urlsplit(route.request.url)
        body = pages.get((url.hostname, url.path)) or pages.get(url.hostname)
        answer = body if isinstance(body, dict) else {"body": body}
        await (route.fulfill(content_type="text/html; charset=utf-8", **answer) if body
               else route.abort())

    async def run(url, model=Applicant, cv=True, picked=False, **options):
        page = auto.tab.page
        await page.context.route("https://**/*", serve)
        await page.expose_function("notePress", lambda text: pressed.append(text))
        await page.add_init_script(
            "document.addEventListener('click', e => { const b = e.target.closest?.('button'); "
            "if (b) window.notePress(b.innerText.trim()); }, true)")
        path = tmp_path / CV
        path.write_bytes(b"%PDF-1.4 invented applicant")
        monkeypatch.setattr("backend.api.applications.application_inputs", AsyncMock(return_value=(
            ApplicantInfo(full_name=APPLICANT["full_name"], email=APPLICANT["email"],
                          phone=APPLICANT["phone"], location=APPLICANT["city"], linkedin_url="",
                          additional_answers_json="{}"), path if cv else None, None)))
        monkeypatch.setattr(form_config, "form_models", lambda config: [model()])
        (match,) = await seed(url)
        monkeypatch.setattr(autopilot, "_wanted", AsyncMock(return_value={match: 1}))
        async with AsyncSessionLocal() as db:
            # A saved job-site password has made the row already.
            profile = await db.get(UserProfile, 1) or UserProfile(id=1)
            profile.full_name, profile.email = APPLICANT["full_name"], APPLICANT["email"]
            profile.phone, profile.location = APPLICANT["phone"], APPLICANT["city"]
            profile.additional_info = {
                YEARS: "6", "How many years of professional experience do you have?": "6",
                WORK: "Yes", "Are you authorised to work in the European Union?": "Yes",
                "Phone country code": "France (+33)"}
            db.add(profile)
            db.add(FormModelSetting(id=1, mode="claude", confirmed_at=naive_utc_now()))
            db.add(AutopilotSetting(id=1, enabled=True, **options))
            await db.commit()
            await prepare.enqueue(db, [match], {}, auto_picked=picked)
        async with asyncio.timeout(90):
            await auto.tick()
        (request,) = await rows()
        return request, (await rows(Application))[0]

    return SimpleNamespace(run=run, pages=pages, pressed=pressed)


class Exact(Applicant):
    """Gives the answers that the owner stored in the very words of these questions."""

    async def complete_json(self, prompt, schema, **kwargs):
        from tests.test_site_forms import extra

        answer = await super().complete_json(prompt, schema, **kwargs)
        for short, whole in (
            (YEARS, "How many years of professional experience do you have?"),
            (WORK, "Are you authorised to work in the European Union?"),
        ):
            if answer["value_source"] == extra(short):
                answer["value_source"] = extra(whole)
        return answer


def linkedin(*changes):
    html = (SITES / "linkedin.html").read_text(encoding="utf-8")
    for old, new in changes:
        assert old in html
        html = html.replace(old, new)
    return html


@pytest.mark.parametrize("allowed", [False, True])
async def test_linkedin_is_sent_only_with_the_permission_for_its_profile(site, allowed):
    site.pages["www.linkedin.com"] = linkedin(FOLLOW)
    request, application = await site.run(LINKEDIN, Exact, site_profile=allowed)
    assert site.pressed[:4] == ["Easy Apply", "Next", "Next", "Review"]
    if allowed:
        assert site.pressed[-1] == "Submit application", request.reason
        assert application.status in {"applied", "needs_verification"}
        assert autopilot.PRESSED in await events()
    else:
        assert "Submit application" not in site.pressed
        assert application.status == "cancelled"
        assert "your LinkedIn profile goes with this application" in request.reason


async def test_linkedin_follow_that_came_ticked_is_unticked_and_the_form_is_sent(site):
    """LinkedIn ticks "Follow <company>" itself on every form. It was the owner's until
    2026-12-29, so no form of that site could be sent; an optional offer stays empty."""
    site.pages["www.linkedin.com"] = linkedin()
    request, application = await site.run(LINKEDIN, Exact, site_profile=True)
    assert site.pressed[-1] == "Submit application", request.reason
    assert application.status in {"applied", "needs_verification"}
    assert "Left unticked: Follow" in request.reason


QUIET = ("NOTICE = true", "NOTICE = false")  # the form without the notice of what the site keeps


def modal(*changes):
    """The board's own form as it stood on 2026-12-29: in a modal dialog over its page."""
    html = (SITES / "linkedin_modal.html").read_text(encoding="utf-8")
    for old, new in changes:
        assert old in html
        html = html.replace(old, new)
    return html


@pytest.mark.parametrize("redraw", ["true", "false"])
async def test_a_form_in_a_modal_dialog_is_sent_whatever_the_page_behind_it_says(site, redraw):
    """Live: the form was ready and was held over "reactivate premium", "set alert for similar
    jobs", the language list of the footer and the stored files that were not chosen."""
    site.pages["www.linkedin.com"] = modal(QUIET, ("REDRAW = true", f"REDRAW = {redraw}"))
    request, application = await site.run(LINKEDIN, Exact, site_profile=True, accept_terms=True)
    assert site.pressed[-2:] == ["Submit application", f"sent {CV} follow=false"], request.reason
    assert application.status in {"applied", "needs_verification"}


FOLLOW_BOX = '<input type="checkbox" id="follow" checked>'


# As the site does it: its file input stands under the body, outside the dialog, and it says
# in a last part of the dialog, after its notice, that the file came in.
BODY_INPUT = ("input.type = 'file';", "input.type = 'file'; input.style.display = 'none'; "
              "document.body.append(input);")
TOAST = ("aria-label=\"${name}\">${text}</button></footer>`;",
         "aria-label=\"${name}\">${text}</button></footer><section><h2 class=\"hide\">1 notification"
         "</h2><div role=\"alert\"><p>Resume uploaded successfully</p></div></section>`;")


async def test_the_sites_own_file_input_outside_the_dialog_keeps_no_form_back(site):
    """Live 2026-12-30: a complete form went to the owner over words of the page behind the
    dialog, because the file input that the upload button opens stands under the body."""
    site.pages["www.linkedin.com"] = modal(QUIET, BODY_INPUT, TOAST)
    request, application = await site.run(LINKEDIN, Exact, site_profile=True, accept_terms=True)
    assert site.pressed[-2:] == ["Submit application", f"sent {CV} follow=false"], request.reason
    assert application.status in {"applied", "needs_verification"}


# Live 2026-12-30: a form of one page, with the stored files beside the button that sends, and
# the notice without its first sentence, its first word in a piece of its own before a link.
SHORT_NOTICE = (
    "<p>Your <a href='/help/data/'>answers and resume will be saved</a> to simplify future "
    "applications and personalize your experience. <a href='/help/'>Learn more</a> about how "
    "LinkedIn uses your data in AI-Assisted features that connect hirers and job seekers. "
    "<a href='/legal/'>Notice of Employment Rights</a></p>")


def one_page(*changes, said="", notice=SHORT_NOTICE):
    box = ('<input type="checkbox" id="follow" checked><label for="follow">Follow Invented '
           'Robotics to stay up to date with their page</label>')
    return modal(BODY_INPUT, TOAST, ("REDRAW = true", "REDRAW = false"), ("];\nfunction show(n) {", (
        "];\nconst parts = steps.slice(0, 2).map(s => s[2]);\n"
        "steps.splice(0, 4, ['Submit application', 'Submit application', () => "
        f"parts.map(p => p()).join('') + `{box}{said}{notice}`]);\nfunction show(n) {{")), *changes)


async def test_a_form_of_one_page_is_sent_with_the_stored_files_beside_the_button(site):
    site.pages["www.linkedin.com"] = one_page()
    request, application = await site.run(LINKEDIN, Exact, site_profile=True, accept_terms=True)
    assert site.pressed[-2:] == ["Submit application", f"sent {CV} follow=false"], request.reason
    assert application.status in {"applied", "needs_verification"}


@pytest.mark.parametrize("page, reason", [
    ({"said": "<p>We also send CV_2025.pdf</p>"}, "CV_2025.pdf"),  # named outside its list
    ({"said": "<p>CV_2025.pdf</p>"}, "CV_2025.pdf"),
    ({"changes": [("TAKES = true", "TAKES = false")]}, "CV_Old_Example.pdf"),  # the old file stays the chosen one
    ({"notice": SHORT_NOTICE.replace("Your <a", "Hirers and your <a")}, "Hirers and your"),
    ({"notice": "<p>Sell</p>" + SHORT_NOTICE.replace("Your <a", "your <a")}, "Sell"),
    ({"notice": SHORT_NOTICE.replace("job seekers.", "job seekers. Hiring teams keep it.")},
     "Hiring teams keep it"),
])
async def test_what_else_a_form_of_one_page_says_still_holds_it(site, page, reason):
    site.pages["www.linkedin.com"] = one_page(
        *page.get("changes", ()), **{k: v for k, v in page.items() if k != "changes"})
    request, _ = await site.run(LINKEDIN, Exact, site_profile=True, accept_terms=True)
    assert "Submit application" not in site.pressed
    assert reason in request.reason, request.reason


async def test_a_card_of_another_person_keeps_the_form(site):
    site.pages["www.linkedin.com"] = modal(QUIET, ("<p>Inès Caradec</p>", "<p>Paul Durand</p>"))
    request, _ = await site.run(LINKEDIN, Exact, site_profile=True, accept_terms=True)
    assert "Submit application" not in site.pressed
    assert 'the page says beside them: "Paul Durand"' in request.reason


async def test_other_words_after_the_notice_still_keep_the_form(site):
    site.pages["www.linkedin.com"] = modal(QUIET, BODY_INPUT, (TOAST[0], TOAST[1].replace(
        "Resume uploaded successfully", "Resume uploaded and shared with partners")))
    request, _ = await site.run(LINKEDIN, Exact, site_profile=True, accept_terms=True)
    assert "Submit application" not in site.pressed
    assert "shared with partners" in request.reason


class PicksAnOldFile(Exact):
    """Chooses a stored file wherever one is offered, as the live model did after the upload."""

    def _step(self, page, operations):
        for element in page["elements"]:
            if (element.get("label") or "").endswith(".pdf") and "CLICK" in element["operations"]:
                return "CLICK", element["index"], "none"
        return super()._step(page, operations)


async def test_the_form_model_cannot_choose_an_old_stored_file(site, auto):  # noqa: F811
    """Live 2026-12-30: the CV of the job was in and chosen, and the model chose an old one.
    A file of the same name was stored already, so the list was not settled: that still holds
    the form, but the CV of the job stays the chosen one."""
    site.pages["www.linkedin.com"] = modal(
        QUIET, BODY_INPUT, TOAST, ("['CV_2025.pdf', '5/12/2026']", f"['{CV}', '5/12/2026']"),
        ("window.data = data;", "window.data = data; window.picked = () => chosen;"))
    request, _ = await site.run(LINKEDIN, PicksAnOldFile, site_profile=True, accept_terms=True)
    assert "Submit application" not in site.pressed
    assert auto.final["resume"] == CV, request.reason


@pytest.mark.parametrize("text, other", [
    ("1/200 of 20 characters", False), ("0 of 20 characters", False), ("0/20 caractères", False),
    ("20 characters remaining", False), ("Characters of your last manager", True),
    ("0 of 20 characters about your spouse", True), ("20 dependants", True),
])
async def test_a_counter_of_characters_is_no_other_subject(text, other):
    from backend.applier.harness import unattended

    assert bool(unattended._other_title(
        {"sentence": [text]}, "Years with Excel?", "years with excel", "Engineer")) is other


CARD = ["1/3 pages", "Contact info", "Ines Caradec", "Quality Analyst at Invented Works", "Greece"]


@pytest.mark.parametrize("sentences, name, phone, said, sure", [
    (CARD, "Ines Caradec", "+33612345678", "France (+33)", True),
    (CARD, "", "+33612345678", "France (+33)", False),  # another site: no card is known there
    (CARD, "Ines Caradec", "+306912345678", "France (+33)", False),  # another country
    (CARD, "Ines Caradec", "0612345678", "France (+33)", False),  # a number without its country
    (["Contact info", "Paul Durand", *CARD[3:]], "Ines Caradec", "+33612345678",
     "France (+33)", False),
    (["Emergency contact", *CARD[2:]], "Ines Caradec", "+33612345678", "France (+33)", False),
    ([*CARD, "Number of your current manager"], "Ines Caradec", "+33612345678",
     "France (+33)", False),
    ([*CARD[:3], "Whom should we call?"], "Ines Caradec", "+33612345678", "France (+33)", False),
])
async def test_the_applicants_card_over_the_country_of_the_phone(
    sentences, name, phone, said, sure
):
    """Live 2026-12-30: the card of the signed-in profile stands over the first fields."""
    from backend.applier.harness import unattended

    asked, why = "Phone country code*", []
    result = SimpleNamespace(answers_used=[], site_filled=[f"{asked}: {said}"], above={
        f"{asked}: {said}": {"inside": [], "outside": ["Apply to Example"], "sentence": sentences}})
    left = unattended.unproven(
        result, [Fact("profile_phone", "phone", phone)], "Engineer Example", name=name, why=why)
    assert (left == []) is sure, (left, why)


class Hasty(Exact):
    """Presses the send button in the foot of the dialog as soon as it is there."""

    def _step(self, page, operations):
        for element in page["elements"]:
            if element.get("label") == "Submit application":
                return "CLICK", element["index"], "none"
        return super()._step(page, operations)


async def test_a_ticked_offer_below_the_fold_is_unticked_and_the_form_is_sent(site):
    """Live 2026-12-30: the model chose the send button, which is always in sight, and only the
    ready check read as far as the box. The form went to the owner over it."""
    site.pages["www.linkedin.com"] = modal(QUIET, (
        FOLLOW_BOX, '<div style="height:900px"></div>' + FOLLOW_BOX))
    request, application = await site.run(LINKEDIN, Hasty, site_profile=True, accept_terms=True)
    assert site.pressed[-2:] == ["Submit application", f"sent {CV} follow=false"], request.reason
    assert application.status in {"applied", "needs_verification"}


SAVED = "Your answers and resume will be saved to simplify future applications"


async def test_the_real_form_is_sent_and_its_notice_is_recorded_as_accepted(site):
    """The owner allowed the site's profile and its required notices: the notice of the site's
    own form, read on the live form on 2026-12-29, is accepted word for word."""
    site.pages["www.linkedin.com"] = modal()
    request, application = await site.run(LINKEDIN, Exact, site_profile=True, accept_terms=True)
    assert site.pressed[-2:] == ["Submit application", f"sent {CV} follow=false"], request.reason
    assert application.status in {"applied", "needs_verification"}
    assert f"Notice of the site, accepted: Application powered by LinkedIn. {SAVED}" in (
        request.reason)
    assert any(SAVED in words for words in application.accepted_terms)


async def test_a_stored_file_shown_only_at_the_last_look_is_not_taken_for_the_cv(
    site, monkeypatch
):
    """The page of the send names a stored file that ends with the name of the CV."""
    original = runner.check_send

    async def late(page, *args, **kwargs):
        await page.evaluate(
            "name => document.querySelector('dialog')"
            ".insertAdjacentHTML('beforeend', `<p>Documents.</p><p>${name}</p>`)", f"New {CV}")
        return await original(page, *args, **kwargs)

    monkeypatch.setattr(runner, "check_send", late)
    site.pages["www.linkedin.com"] = modal(QUIET, ("CV_Old_Example.pdf", f"New {CV}"))
    request, _ = await site.run(LINKEDIN, Exact, site_profile=True, accept_terms=True)
    assert "Submit application" not in site.pressed
    assert f"the site sends a document or profile it holds: New {CV}" in request.reason, (
        request.reason)


@pytest.mark.parametrize("quiet", [False, True])
async def test_the_notice_of_the_site_needs_its_permission_still_at_the_click(
    site, monkeypatch, quiet
):
    """Withdrawn between the check and the click: only a form without the notice is sent."""
    original = autopilot.before_click

    async def withdrawn(*args, **kwargs):
        async with AsyncSessionLocal() as db:
            (await db.get(AutopilotSetting, 1)).accept_terms = False
            await db.commit()
        return await original(*args, **kwargs)

    monkeypatch.setattr(autopilot, "before_click", withdrawn)
    site.pages["www.linkedin.com"] = modal(*([QUIET] if quiet else []))
    request, _ = await site.run(LINKEDIN, Exact, site_profile=True, accept_terms=True)
    assert ("Submit application" in site.pressed) is quiet, request.reason


BOTH = {"site_profile": True, "accept_terms": True}
MORE = "Hiring teams of all LinkedIn customers can view them for five years."
NOTICE_P = (
    "<p>Application powered by LinkedIn. Your answers and resume will be saved to simplify "
    "future applications and personalize your experience. <a href='/help/'>Learn more</a> about "
    "how LinkedIn uses your data in AI-Assisted features that connect hirers and job seekers. "
    "<a href='/legal/'>Notice of Employment Rights</a></p>")


@pytest.mark.parametrize("change, options", [
    # Without the permission for required notices.
    (None, {"site_profile": True, "accept_terms": False}),
    # Another word in it, one sentence more, and the notice as a part of a longer line.
    (("will be saved to", "will be shared to"), {"site_profile": True, "accept_terms": True}),
    (("job seekers.", "job seekers. Hiring teams can view it."),
     {"site_profile": True, "accept_terms": True}),
    (("AI-Assisted features", "AI-Assisted features and in advertising"),
     {"site_profile": True, "accept_terms": True}),
    # Proven by a fourth review: a sentence more in a paragraph of its own, after the notice.
    (("EXTRA = ''", "EXTRA = '<p>Hiring teams of all LinkedIn customers can view them for five "
      "years.</p>'"), {"site_profile": True, "accept_terms": True}),
    # Proven by a fifth review: as the name of a link, as a label of no field, drawn by a
    # style sheet, in a frame, and before the notice in the code but drawn under it.
    (("EXTRA = ''", f"EXTRA = '<p><a href=\"/x\">{MORE}</a></p>'"), BOTH),
    (("EXTRA = ''", f"EXTRA = '<label>{MORE}</label>'"), BOTH),
    ((".hide{", f"#steps form::after{{content:\"{MORE}\"}} .hide{{"), BOTH),
    (("EXTRA = ''", f"EXTRA = '<iframe srcdoc=\"<p>{MORE}</p>\"></iframe>'"), BOTH),
    (('<div id="steps"><form>', '<div id="steps"><form style="display:flex;flex-direction:'
      f'column-reverse"><p>{MORE}</p>'), BOTH),
    # On an earlier step, after the same notice there.
    (('<input id="phone" type="text" required>`',
      f'<input id="phone" type="text" required>{NOTICE_P}<p>{MORE}</p>`'), BOTH),
])
async def test_the_notice_of_the_site_holds_the_form_unless_it_is_allowed_as_it_stands(
    site, change, options
):
    site.pages["www.linkedin.com"] = modal(*([change] if change else []))
    request, _ = await site.run(LINKEDIN, Exact, **options)
    assert "Submit application" not in site.pressed, request.reason
    assert "application powered by" in request.reason.lower() or (
        "your answers and resume will be" in request.reason.lower())
    assert "Notice of the site, accepted" not in request.reason


async def test_the_notice_on_an_earlier_step_as_well_is_still_the_notice(site):
    site.pages["www.linkedin.com"] = modal(
        ('<input id="phone" type="text" required>`',
         f'<input id="phone" type="text" required>{NOTICE_P}`'))
    request, application = await site.run(LINKEDIN, Exact, **BOTH)
    assert site.pressed[-2] == "Submit application", request.reason
    assert application.status in {"applied", "needs_verification"}


@pytest.mark.parametrize("change, reason", [
    # Not held modal by the browser: the page behind it can be pressed, and is read.
    (("MODAL = true", "MODAL = false"), "premium"),
    # The upload is listed and the old file stays the chosen one.
    (("TAKES = true", "TAKES = false"), "CV_Old_Example.pdf"),
    # The same words inside the dialog.
    (("EXTRA = ''", "EXTRA = '<p>By applying you agree to receive marketing e-mails.</p>'"),
     "marketing"),
    # Behind the dialog, a sentence that speaks of applying counts wherever it stands.
    (("<footer>", "<footer><p>By applying you agree to receive marketing e-mails.</p>"),
     "the page says: by applying you agree to receive marketing e-mails"),
    (("<footer>", "<footer><p>When you apply, your CV is shared with our partners.</p>"),
     "when you apply, your cv is shared with our partners"),
    (("<footer>", "<footer><p>Applying costs 20 EUR.</p>"), "applying costs 20 eur"),
    # Also in a shadow root behind the dialog, and in a popover of one that is shown over it.
    (("</select></footer>", "</select></footer><div id='sh'></div><script>document."
      "getElementById('sh').attachShadow({mode: 'open'}).innerHTML = '<p>By applying you agree "
      "to receive marketing e-mails.</p>'</script>"),
     "by applying you agree to receive marketing e-mails"),
    # Proven by a review: these bind the owner without a word for applying.
    (("<footer>", "<footer><p>By continuing you accept our terms and agree to receive "
      "marketing e-mails.</p>"), "marketing"),
    (("<footer>", "<footer><p>Your CV will be shared with our partner companies and "
      "recruitment agencies.</p>"), "partner companies"),
    (("<footer>", "<footer><h4>When you apply</h4><p>We charge 20 EUR to your saved card.</p>"),
     "20 eur"),
    (("<footer>", "<footer><p>En validant, vous acceptez de recevoir nos offres et celles de "
      "nos partenaires.</p>"), "partenaires"),
    (("<footer>", "<footer><p>Mit dem Klick auf den Button stimmen Sie der Weitergabe Ihrer "
      "Daten an Partner zu.</p>"), "weitergabe"),
    (("<footer>", "<footer><label><input type='checkbox' checked> Share my CV with "
      "recruiters</label>"), "recruiters"),
    # Proven by a fourth review: what is the applicant's, without a word for applying.
    (("<footer>", "<footer><p>Your profile will be shared with our partner companies.</p>"),
     "partner companies"),
    (("<footer>", "<footer><p>Your contact info will be shared with recruitment agencies and "
      "other employers.</p>"), "recruitment agencies"),
    # A box that is ticked behind the dialog, whatever its words, and what is chosen there.
    (("<footer>", "<footer><label><input type='checkbox' checked> Make my profile searchable"
      "</label>"), "Make my profile searchable (ticked behind the dialog)"),
    (("<footer>", "<footer><fieldset><legend>Who can see my profile</legend><label><input "
      "type='radio' name='v' checked> Share my profile with all employers and partners</label>"
      "<label><input type='radio' name='v'> Nobody</label></fieldset>"),
     "employers and partners"),
    # A count under a line that gives it to the applicant.
    (("STEP3 = ''", "STEP3 = '<p>Every week you get by e-mail</p><p>5 alerts</p>'"), "5 alerts"),
    # A stored file under a caption of its own, on a later step.
    (("STEP3 = ''", "STEP3 = '<p>Cover letter</p><p>CV_2024.pdf</p>'"), "CV_2024.pdf"),
    # Proven by a review: with a sign or an unseen character at its name.
    (("STEP3 = ''", "STEP3 = '<p>Cover letter</p><p>CV_\u200b2024.pdf</p>'"), "2024.pdf"),
    (("STEP3 = ''", "STEP3 = '<p>Cover letter</p><p>CV_&shy;2024.pdf</p>'"), "2024.pdf"),
    (("STEP3 = ''", "STEP3 = '<p>Cover letter</p><p>\U0001f4ceCV_2024.pdf</p>'"), "CV_2024.pdf"),
    (("STEP3 = ''", "STEP3 = '<p>Also attached</p><p>\u2713CV_2024.pdf</p>'"), "CV_2024.pdf"),
    # Another file than JobPilot's own, by one word before the name.
    (("STEP3 = ''", f"STEP3 = '<h4>Cover letter</h4><p>Old {CV}</p>'"), f"Old {CV}"),
    # A count under a line about applying.
    (("STEP3 = ''", "STEP3 = '<h4>With your application you order</h4><p>12 messages</p>'"),
     "12 messages"),
    # A value on a later step that bears the name of a stored file is no file of the list.
    (("STEP3 = ''", "STEP3 = '<input type=\"checkbox\" name=\"also\" aria-label=\"CV_2024.pdf\" "
      "checked style=\"position:absolute;left:-9999px\">'"), "CV_2024.pdf"),
    # The site drops the upload, and a stored file of the same name stays the chosen one.
    (("IGNORES = false", "IGNORES = true"), "CV_Old_Example.pdf"),
    # Proven by a fifth review. Behind the dialog: a hidden field that says yes ...
    (("<footer>", "<footer><form id='store' action='/apply'><input type='hidden' name='job_id' "
      "value='1'><input type='hidden' name='marketing_consent' value='yes'></form>"),
     "marketing_consent (hidden behind the dialog)"),
    # ... what is chosen in a frame, in a list and in a menu ...
    (("<footer>", "<footer><iframe srcdoc=\"<fieldset><legend>Who can see my profile</legend>"
      "<label><input type=radio name=v checked> Share my profile with all employers and "
      "partners</label></fieldset>\"></iframe>"), "employers and partners"),
    (("<footer>", "<footer><div role='listbox'><div role='option' aria-selected='true'>Share "
      "my profile with all employers and partners</div><div role='option'>Nobody</div></div>"),
     "employers and partners"),
    (("<footer>", "<footer><div role='menuitemradio' aria-checked='true'>Share my CV with all "
      "employers and partners</div>"), "employers and partners"),
    # ... what stands under a heading about applying or about what is the applicant's ...
    (("<footer>", "<footer><h4>When you apply</h4><ul><li>We subscribe you to the newsletter "
      "and marketing e-mails.</li></ul>"), "newsletter"),
    (("<footer>", "<footer><p>When you apply:</p><ul><li>We keep you posted.</li><li>We wish "
      "you luck.</li><li>We subscribe you to the newsletter and marketing e-mails.</li></ul>"),
     "newsletter"),
    (("<footer>", "<footer><h4>Your profile</h4><p>Shared with all recruiters and partner "
      "companies</p>"), "partner companies"),
    # ... and what is the applicant's without "your".
    (("<footer>", "<footer><p>The information you provide will be shared with our partner "
      "companies and recruitment agencies.</p>"), "partner companies"),
    (("<footer>", "<footer><p>All personal data collected here is transferred to our partner "
      "companies.</p>"), "partner companies"),
    # A box that holds the name of a file twice is no entry of a list.
    (('<button type="button" id="up">', "<section><h4>Cover letter</h4><p>CV_2024.pdf</p>"
      "<h4>Change it</h4>${card('CV_2024.pdf', '3/16/2026', false).replaceAll("
      "'name=\"resume\"', 'name=\"letter\"')}</section>" '<button type="button" id="up">'),
     "CV_2024.pdf"),
    # The file that the list of the CV had chosen is chosen in another list, out of sight.
    (("<h3>Contact info</h3>", '<div style="position:absolute;left:-9999px"><input type="radio"'
      ' name="letter" aria-label="CV_Old_Example.pdf" checked><input type="radio" name="letter"'
      ' aria-label="CV_2024.pdf"></div><h3>Contact info</h3>'), "CV_Old_Example.pdf"),
    # A count two lines under what gives it, and under how it comes.
    (("STEP3 = ''", "STEP3 = '<p>Every week you get</p><p>By post</p><p>5 alerts</p>'"),
     "5 alerts"),
    (("STEP3 = ''", "STEP3 = '<p>On Mondays by e-mail</p><p>5 alerts</p>'"), "5 alerts"),
])
async def test_a_form_in_a_modal_dialog_is_held_over_what_stands_in_it(site, change, reason):
    site.pages["www.linkedin.com"] = modal(QUIET, change)
    request, _ = await site.run(LINKEDIN, Exact, site_profile=True, accept_terms=True)
    assert "Submit application" not in site.pressed
    assert reason in request.reason


# ── Proven by a sixth review: each of these was sent ─────────────────────────────

SUB = "We subscribe you to the newsletter and marketing e-mails."
UNDER = "<footer><h4>When you apply</h4>"
SHARE = "Share my CV with all employers and partners"
SHARED = "Shared with all employers and partners"


@pytest.mark.parametrize("changes", [
    # The text of a picture, a tip, and what a style sheet draws at an entry of a list.
    [("EXTRA = ''", f"EXTRA = '<img alt=\"{MORE}\" width=\"300\" height=\"40\">'")],
    [("EXTRA = ''", f"EXTRA = '<p title=\"{MORE}\">&nbsp;</p>'")],
    [("EXTRA = ''", "EXTRA = '<ul><li class=\"m\"></li></ul>'"),
     (".hide{", f"li.m::marker{{content:\"{MORE}\"}} .hide{{")],
    # A frame that says it as the name of a link or as a label.
    [("EXTRA = ''", f"EXTRA = '<iframe height=\"24\" srcdoc=\"<p><a href=/x>{MORE}</a></p>\">"
                    "</iframe>'")],
    [("EXTRA = ''", f"EXTRA = '<iframe height=\"24\" srcdoc=\"<label>{MORE}</label>\"></iframe>'")],
    # A form behind the dialog that a field of the dialog belongs to.
    [("EXTRA = ''", "EXTRA = '<input type=\"hidden\" form=\"out\" name=\"k\" value=\"1\">'"),
     ("<footer>", f"<footer><form id='out'><p>{MORE}</p></form>")],
])
async def test_what_stands_beside_the_notice_in_any_form_holds_it(site, changes):
    site.pages["www.linkedin.com"] = modal(*changes)
    request, _ = await site.run(LINKEDIN, Exact, **BOTH)
    assert "Submit application" not in site.pressed, request.reason
    assert "Notice of the site, accepted" not in request.reason


@pytest.mark.parametrize("change, reason", [
    # Under a heading that speaks of applying: with a sign that shows nothing in a word,
    # after a sign of an icon font, in a shadow root, in a closed box, as the text of a
    # picture, drawn by a style sheet, in a frame.
    (("<footer>", UNDER + "<p>We subscribe you to the news&shy;letter and marketing e-mails.</p>"),
     "marketing e-mails"),
    (("<footer>", UNDER + f"<p><i>&#xE002;</i> Good to know</p><p>{SUB}</p>"),
     "marketing e-mails"),
    (("</select></footer>", "</select></footer><div id='sh'></div><script>document."
      "getElementById('sh').attachShadow({mode: 'open'}).innerHTML = '<h4>When you apply</h4>"
      f"<p>{SUB}</p>'</script>"), "marketing e-mails"),
    (("<footer>", f"<footer><details><summary>More</summary><h4>When you apply</h4><p>{SUB}</p>"
      "</details>"), "marketing e-mails"),
    (("<footer>", UNDER + f"<img alt='{SUB}' width='300' height='40'>"), "marketing e-mails"),
    (("<footer>", UNDER + f"<style>#sub::after{{content:'{SUB}'}}</style><p id='sub'></p>"),
     "marketing e-mails"),
    (("<footer>", UNDER + f"<iframe srcdoc='<p>{SUB}</p>'></iframe>"), "marketing e-mails"),
    # A field behind the dialog that says yes and is not shown, of whatever kind.
    (("<footer>", "<footer><input style='display:none' name='marketing_consent' value='yes'>"),
     "marketing_consent"),
    (("<footer>", "<footer><textarea hidden name='marketing_consent'>yes</textarea>"),
     "marketing_consent"),
    (("<footer>", "<footer><select hidden name='marketing_consent'><option value='yes' selected>"
      "</option></select>"), "marketing_consent"),
    # What is chosen behind the dialog: under a question that is a plain text, under a
    # group in a group, as the text of a list, as what a field holds, as the current one.
    (("<footer>", f"<footer><p>{SHARE}</p><label><input type='radio' name='sh' checked> Yes"
      "</label><label><input type='radio' name='sh'> No</label>"), "employers and partners"),
    (("<footer>", f"<footer><fieldset><legend>{SHARE}</legend><p><button type='button'>Help"
      "</button></p><div role='group'><label><input type='radio' name='sh' checked> Yes</label>"
      "</div></fieldset>"), "employers and partners"),
    (("<footer>", f"<footer><div role='combobox' aria-label='CV visibility'>{SHARED}</div>"),
     "employers and partners"),
    (("<footer>", f"<footer><label>CV visibility <input value='{SHARED}'></label>"),
     "employers and partners"),
    (("<footer>", "<footer><div role='group' aria-label='CV visibility'><button "
      f"aria-current='true'>{SHARED}</button></div>"), "employers and partners"),
    # A stored file of the name of JobPilot's own file, chosen out of sight in another list.
    (("STEP3 = ''", "STEP3 = '<span aria-label=\"Cover letter\"></span><input type=\"radio\" "
      f"name=\"letter\" aria-label=\"{CV}\" checked style=\"position:absolute;left:-9999px\">'"),
     CV),
    # A caption inside the box of an entry of the list of stored files.
    (('<button type="button" id="up">', "<div class='card'><input type='radio' name='resume' "
      "aria-label='CV_2024.pdf'><span>March</span><h4>Cover letter</h4><p>CV_2024.pdf</p></div>"
      '<button type="button" id="up">'), "CV_2024.pdf"),
])
async def test_what_a_sixth_review_built_on_the_form_of_the_site_holds_it(site, change, reason):
    site.pages["www.linkedin.com"] = modal(QUIET, change)
    request, _ = await site.run(LINKEDIN, Exact, **BOTH)
    assert "Submit application" not in site.pressed, request.reason
    assert reason in request.reason


async def test_a_field_in_a_frame_behind_the_dialog_that_changes_before_the_click_holds_it(
    site, auto, monkeypatch  # noqa: F811
):
    original = autopilot.before_click

    async def meanwhile(*args, **kwargs):
        said = await original(*args, **kwargs)
        for frame in auto.tab.page.frames:
            await frame.evaluate("document.getElementById('late')?.setAttribute('value', 'yes')")
        return said

    monkeypatch.setattr(autopilot, "before_click", meanwhile)
    site.pages["www.linkedin.com"] = modal(QUIET, (
        "<footer>", "<footer><iframe srcdoc=\"<input type='hidden' id='late' "
                    "name='marketing_consent' value='no'>\"></iframe>"))
    request, _ = await site.run(LINKEDIN, Exact, **BOTH)
    assert "Submit application" not in site.pressed
    assert "changed after the last check" in request.reason


async def test_on_another_site_a_stored_file_that_the_page_lists_holds_the_form(
    site, monkeypatch
):
    """Proven by a seventh review: the other files of a list in which JobPilot's file is the
    chosen one were excused on every site. The code before this change held each such form;
    the excuse is of the own form of a job site that was read on the live page."""
    monkeypatch.setattr(site_policy, "dialog_form", lambda url: False)
    site.pages["www.linkedin.com"] = modal(QUIET, ("MODAL = true", "MODAL = false"))
    request, _ = await site.run(LINKEDIN, Exact, **BOTH)
    assert "Submit application" not in site.pressed, request.reason
    assert "the site sends a document or profile it holds" in request.reason
    assert "CV_Old_Example.pdf" in request.reason


async def test_on_another_site_a_count_on_an_earlier_step_holds_the_form(site, monkeypatch):
    """The lines of a step are kept with the rule of the page on which the step stands: a
    count that is gone at the last step is still what the form said."""
    monkeypatch.setattr(site_policy, "dialog_form", lambda url: False)
    site.pages["www.linkedin.com"] = modal(
        QUIET, ("MODAL = true", "MODAL = false"),
        ("<footer>", "<footer><div id='cnt'><h3>Included in your application</h3>"
                     "<p>10 alerts</p></div>"),
        ("function show(n) {", "function show(n) { if (n === 3) document.getElementById("
                               "'cnt')?.remove();"))
    request, _ = await site.run(LINKEDIN, Exact, **BOTH)
    assert "Submit application" not in site.pressed, request.reason
    assert "10 alerts" in request.reason


LETTERS = (  # a second list of stored files, with the radio buttons of another group
    "${[['CV_2024.pdf', '3/16/2026'], ['Letter_2023.pdf', '1/1/2026']].map(([n, d]) => "
    "card(n, d, n === PICKED).replaceAll('name=\"resume\"', 'name=\"letter\"')).join('')}")
BEHIND_LIST = (
    '<main><h2>My documents</h2><div><div class="card"><span>CV_2024.pdf</span><input '
    'type="radio" name="doc" aria-label="CV_2024.pdf"></div><div class="card"><span>CV_2023.pdf'
    '</span><input type="radio" name="doc" aria-label="CV_2023.pdf"></div></div>')


@pytest.mark.parametrize("changes", [
    # A step before the list of the CV: the site chose a stored file as the cover letter.
    [("<h3>Contact info</h3>", "<h3>Cover letter</h3>"
      + LETTERS.replace("PICKED", "'CV_2024.pdf'") + "<h3>Contact info</h3>")],
    # On the step of the CV, under a caption: a stored file, and a second list after it.
    [('<button type="button" id="up">', "<h3>Cover letter</h3><p>CV_2024.pdf</p><p>Other files"
      "</p>" + LETTERS.replace("PICKED", "''") + '<button type="button" id="up">')],
    # A list behind the dialog, and the same name under a caption in the dialog.
    [("<main>", BEHIND_LIST), ("STEP3 = ''", "STEP3 = '<h4>Cover letter</h4><p>CV_2024.pdf</p>'")],
])
async def test_another_list_of_stored_files_is_not_settled_with_the_list_of_the_cv(
    site, changes
):
    """Proven by a fourth review: each of these went out with a stored file as the letter."""
    site.pages["www.linkedin.com"] = modal(QUIET, *changes)
    request, _ = await site.run(LINKEDIN, Exact, site_profile=True, accept_terms=True)
    assert "Submit application" not in site.pressed, request.reason
    assert "CV_2024.pdf" in request.reason


async def test_a_condition_behind_the_dialog_is_kept_when_a_later_step_takes_it_away(site):
    """Proven by a fourth review: it stood there while the form was filled."""
    site.pages["www.linkedin.com"] = modal(
        QUIET,
        ("<footer>", "<footer><p id='cond'>When you apply, your CV is shared with our partners."
                     "</p>"),
        ("function show(n) {", "function show(n) { if (n === 3) document.getElementById("
                               "'cond')?.remove();"))
    request, _ = await site.run(LINKEDIN, Exact, site_profile=True, accept_terms=True)
    assert "Submit application" not in site.pressed
    assert "shared with our partners" in request.reason.lower()


async def test_the_notice_of_a_job_site_does_not_pass_on_another_site(site, monkeypatch):
    """An employer's form that is reached from the job site is not the site's own form."""
    known = runner.own_page
    monkeypatch.setattr(runner, "own_page", lambda url: (
        "" if urlsplit(url).path.endswith("/apply/") else known(url)))
    site.pages["www.linkedin.com"] = modal()
    request, _ = await site.run(LINKEDIN, Exact, site_profile=True, accept_terms=True)
    assert "Submit application" not in site.pressed
    assert "the site sends a document or profile it holds" in request.reason


@pytest.mark.parametrize("stored, changes", [
    # The upload leaves no entry, silently or with the file's name shown beside the list.
    (CV, [("IGNORES = false", "IGNORES = true")]),
    (CV, [("IGNORES = false", "IGNORES = 'says'")]),
    # It is listed, and the old file of the same name stays the chosen one.
    (CV, [("TAKES = true", "TAKES = false"), ("REDRAW = true", "REDRAW = false")]),
    (CV, [("TAKES = true", "TAKES = false")]),
    # The old file's name holds the name of the CV.
    (f"2023_{CV}", [("IGNORES = false", "IGNORES = true")]),
    (f"Old {CV}", [("IGNORES = false", "IGNORES = true")]),
    # Proven by a review: the upload is taken, and the last step shows another stored file
    # whose name ends with the name of the CV.
    *((f"{word} {CV}", [("STEP3 = ''", f"STEP3 = '<h4>Cover letter</h4><p>{word} {CV}</p>'")])
      for word in ("New", "CV", "Letter", "2023-03-16")),
])
async def test_a_stored_file_named_like_the_cv_is_not_taken_for_it(site, stored, changes):
    site.pages["www.linkedin.com"] = modal(QUIET, ("CV_Old_Example.pdf", stored), *changes)
    request, _ = await site.run(LINKEDIN, Exact, site_profile=True, accept_terms=True)
    assert "Submit application" not in site.pressed, request.reason


async def test_a_form_in_a_modal_dialog_needs_the_permission_for_the_profile(site):
    site.pages["www.linkedin.com"] = modal(QUIET)
    request, _ = await site.run(LINKEDIN, Exact, site_profile=False, accept_terms=True)
    assert "Submit application" not in site.pressed
    assert "your LinkedIn profile goes with this application" in request.reason


async def test_linkedin_with_something_more_is_held_with_the_permission_too(site):
    site.pages["www.linkedin.com"] = linkedin(FOLLOW, (
        "<p>The employer will also", "<p>Resume: old_cv_2019.pdf</p><p>The employer will also"))
    await site.run(LINKEDIN, Exact, site_profile=True)
    assert "Submit application" not in site.pressed


@pytest.mark.parametrize("allowed", [False, True])
async def test_indeed_is_sent_only_with_the_permission_for_its_profile(site, allowed):
    site.pages.update({
        "fr.indeed.com": (SITES / "indeed.html").read_text(encoding="utf-8"),
        "smartapply.indeed.com": (SITES / "indeed_apply.html").read_text(encoding="utf-8")})
    request, application = await site.run(INDEED, Exact, site_profile=allowed, send_written=True)
    assert ("Submit your application" in site.pressed) is allowed, request.reason
    assert allowed or "your Indeed profile goes with this application" in request.reason


@pytest.mark.parametrize("allowed", [False, True])
async def test_an_easy_apply_that_opens_no_form_is_never_sent_again(site, auto, allowed):  # noqa: F811
    site.pages["www.linkedin.com"] = linkedin((
        "onclick = () => show(0);", "onclick = () => { document.querySelector('main').innerHTML = "
        "'<h2>Application sent</h2>'; };"))
    request, application = await site.run(LINKEDIN, Exact, site_profile=allowed)
    assert application.status == "needs_verification" and request.status == "failed"
    await auto.tick()
    assert site.pressed == ["Easy Apply"] and autopilot.PRESSED not in await events()


async def test_the_permission_for_the_profile_is_read_again_before_the_click(monkeypatch):
    (match,) = await seed(LINKEDIN)
    async with AsyncSessionLocal() as db:
        db.add(AutopilotSetting(id=1, enabled=True))
        application = Application(job_match_id=match, method="auto", status="pending",
                                  applied_at=naive_utc_now(), quota_reserved_at=naive_utc_now())
        db.add(application)
        await db.flush()
        request = PrepareRequest(job_match_id=match, application_id=application.id,
                                 apply_url=LINKEDIN, host="linkedin.com", status="filling")
        db.add(request)
        await db.commit()
    monkeypatch.setattr(autopilot, "opens_at", lambda state, now: None)
    said = await autopilot.before_click(request.id, accepted=[], written=False, site_profile=True)
    assert "profile" in said


# ── An account on the way to the form ─────────────────────────────────────────

EMPLOYER = "https://careers.example.com"
FIELDS = ('<h1>Engineer</h1><form onsubmit="event.preventDefault();'
          "document.body.innerHTML='<p>Thank you for applying!</p>'\">"
          "<label>First name<input required></label><label>City<input></label>"
          '<button id="submit">Submit application</button></form>')


class SignUp(Applicant):
    async def complete_json(self, prompt, schema, **kwargs):
        page = fa._page_of(prompt)
        if urlsplit(page["url"]).path not in {"/signup", "/verify"}:
            return await super().complete_json(prompt, schema, **kwargs)
        step = "DONE", "none", "none"
        for element in page["elements"]:
            allowed, label = element.get("operations", ()), element.get("label") or ""
            if label.startswith("Email") and not element.get("value") and "TYPE_TEXT" in allowed:
                step = "TYPE_TEXT", element["index"], "profile_email"
                break
            if label in {"Create account", "Vérifier"} and "CLICK" in allowed:
                step = "CLICK", element["index"], "none"
        return {"page_kind": "login_wall", "operation": step[0], "target": step[1],
                "value_source": step[2]}


@pytest.mark.parametrize("picked, terms, created, sent", [
    (False, True, True, True), (True, True, True, True),
    (False, False, False, False), (True, False, False, False),
])
async def test_an_account_and_then_the_form(
    site, auto, monkeypatch, picked, terms, created, sent  # noqa: F811
):
    assert await accounts.generate_job_site_password()
    harness = SITES.parent / "harness"
    site.pages.update({("careers.example.com", path): body for path, body in {
        "/jobs/1": '<h1>Engineer</h1><a href="/signup">Apply now</a>',
        "/signup": (harness / "account_signup.html").read_text(encoding="utf-8").replace(
            "location.href='/application'", "location.href='/verify'").replace(
            "Créer un compte", "Create account"),
        "/verify": (harness / "account_verify_code.html").read_text(encoding="utf-8"),
        "/application": FIELDS}.items()})
    monkeypatch.setattr(account_flow.mailbox, "wait_for_verification", AsyncMock(
        return_value=account_flow.mailbox.Verification(code="482913")))
    request, application = await site.run(
        EMPLOYER + "/jobs/1", SignUp, cv=False, picked=picked, auto_pick=True, accept_terms=terms)
    assert bool(await accounts.list_accounts()) is created, request.reason
    assert (application.status == "applied") is sent, request.reason
    if sent:
        assert application.accepted_terms == ["J'accepte les conditions et la confidentialité"]
    else:
        assert "Create account" not in site.pressed


@pytest.mark.parametrize("more, said", [
    ("<p>By creating an account you agree to pay 25 EUR per month.</p>", "25 eur per month"),
    ("<p>Creating an account subscribes you to our newsletter.</p>", "newsletter"),
    ("<label><input type=checkbox checked name=nl> Send me the newsletter</label>", "newsletter"),
    ("<input type=hidden name=marketing_optin value=1>", "marketing"),
])
async def test_a_sign_up_that_asks_for_more_creates_no_account(site, monkeypatch, more, said):
    assert await accounts.generate_job_site_password()
    page = (SITES.parent / "harness/account_signup.html").read_text(encoding="utf-8").replace(
        "Créer un compte", "Create account").replace("<button>", more + "<button>")
    site.pages.update({
        ("careers.example.com", "/jobs/1"): '<h1>Engineer</h1><a href="/signup">Apply now</a>',
        ("careers.example.com", "/signup"): page,
        ("careers.example.com", "/application"): FIELDS})
    request, application = await site.run(
        EMPLOYER + "/jobs/1", SignUp, cv=False, picked=True, auto_pick=True, accept_terms=True)
    assert "Create account" not in site.pressed and not await accounts.list_accounts()
    assert request.reason.startswith("Not sent: careers.example.com asks for a sign-in (the page says: ")
    assert said in request.reason.casefold()
    assert (request.status, application.status) == ("failed", "cancelled")


def test_the_limit_of_new_accounts_is_the_one_the_owner_reads():
    assert f"at most {account_flow.MAX_NEW_ACCOUNTS_PER_DAY} new accounts a day" in " ".join(
        autopilot.CONFIRMATION["auto_pick"])


# ── A site that signed the owner out ──────────────────────────────────────────


async def test_jobs_of_a_signed_out_site_take_no_room_and_no_more_are_picked(monkeypatch):
    monkeypatch.setitem(settings.__dict__, "SIGNED_IN_SITES", ("linkedin",))
    ids = await seed(*(f"https://www.linkedin.com/jobs/view/{n}" for n in range(1, 5)),
                     "https://jobs.example.com/apply")
    async with AsyncSessionLocal() as db:
        db.add(SearchSettings(id=1, keywords={}, daily_limit=3))
        db.add(AutopilotSetting(id=1, enabled=True, auto_pick=True))
        await db.commit()
        for match in ids[:3]:
            await prepare.enqueue(db, [match], {}, auto_picked=True)
        assert await prepare._room(db) == 0
        choices.remember_paused({"linkedin"})
        assert await prepare._room(db) == 3
        monkeypatch.setattr(autopilot, "_wanted", AsyncMock(
            return_value={match: n for n, match in enumerate(ids)}))
        assert await autopilot.pick(db, await prepare._room(db)) == 1
    assert [row.job_match_id for row in await rows()] == [*ids[:3], ids[4]]


async def test_the_job_that_finds_the_sign_out_waits_like_the_others(auto, monkeypatch):  # noqa: F811
    monkeypatch.setitem(settings.__dict__, "SIGNED_IN_SITES", ("linkedin",))
    monkeypatch.setattr("backend.api.ws.manager.broadcast", AsyncMock())
    monkeypatch.setattr("backend.monitor.notify.notify_text", AsyncMock())
    from backend.applier.site_policy import BlockedSite

    async def signed_out(*args, **kwargs):
        await sessions.note_state("linkedin", "signed_out")
        raise BlockedSite(sessions.gone("linkedin") + ".")

    monkeypatch.setattr("backend.browser.chrome.open_context", signed_out)
    monkeypatch.setattr(form_config, "form_models", lambda config: [Applicant()])
    (match,) = await seed(LINKEDIN)
    async with AsyncSessionLocal() as db:
        db.add(FormModelSetting(id=1, mode="claude", confirmed_at=naive_utc_now()))
        db.add(AutopilotSetting(id=1, enabled=True))
        await db.commit()
        await prepare.enqueue(db, [match], {})
    await auto.tick()
    (request,) = await rows()
    assert (request.status, request.reason, request.started_at) == ("queued", None, None)
    async with AsyncSessionLocal() as db:
        assert (await prepare.plan_next(db, naive_utc_now()))[1].reason == "signed_out"
        choices.remember_paused(set())
        found, pause = await prepare.plan_next(db, naive_utc_now())
    assert found is not None and found.id == request.id, pause


@pytest.mark.parametrize("answer, note", [
    (dict(status=999, body="no"), "HTTP 999"),
    (dict(status=429, body="no"), "HTTP 429"),
    (dict(body="<script>location.replace('/checkpoint/challenge/1')</script>"), "a check page"),
    (dict(body="<label>Password<input type=password></label>"), "a sign-in page"),
])
async def test_a_form_that_meets_an_objection_stops_untouched_and_so_does_the_reader(
    site, auto, answer, note,  # noqa: F811
):
    """Nothing is filled, the job keeps its place, and the same account is left alone by all."""
    site.pages["www.linkedin.com"] = answer
    site.pages["www.linkedin.com", "/checkpoint/challenge/1"] = "<h1>Quick check</h1>"
    model = AsyncMock(side_effect=AssertionError("no model looks at this page"))

    class NoLook(Applicant):
        complete_json = model

    request, _ = await site.run(LINKEDIN, NoLook, site_profile=True)
    assert (request.status, request.started_at, model.await_count) == ("queued", None, 0)
    await auto.tick()
    assert len(auto.tab.launches) == 1 and site.pressed == []
    async with AsyncSessionLocal() as db:
        pause = (await prepare.plan_next(db, naive_utc_now()))[1]
    assert pause.reason == "site_blocked" and note in pause.message
    reader = chrome_reader.ChromePostings(SimpleNamespace(state=SimpleNamespace()))
    hold = await reader.hold(LINKEDIN)
    assert (hold.kind, hold.until) == ("stopped", pause.until) and note in hold.why


async def test_a_check_page_after_the_press_stops_the_site_and_stays_a_possible_send(site):
    site.pages["www.linkedin.com"] = (
        "<h1>Engineer</h1><button onclick=\"location.href='/checkpoint/challenge/1'\">"
        "Easy Apply</button>")
    site.pages["www.linkedin.com", "/checkpoint/challenge/1"] = "<h1>Quick check</h1>"
    request, application = await site.run(LINKEDIN, Exact, site_profile=True)
    assert (request.status, application.status) == ("failed", "needs_verification")
    assert (await chrome_reader.objections())["linkedin"].note == "a check page"


async def test_a_sign_in_box_behind_the_apply_button_stays_a_possible_send(site):
    site.pages["www.linkedin.com"] = (
        "<h1>Engineer</h1><button onclick='box.showModal()'>Easy Apply</button>"
        "<dialog id=box role=dialog aria-label='Sign in to apply'><h2>Sign in to apply</h2>"
        "<label>E-mail<input></label><label>Password<input type=password></label></dialog>")
    request, application = await site.run(LINKEDIN, Exact, site_profile=True)
    assert (request.status, application.status) == ("failed", "needs_verification")
    assert (await chrome_reader.objections())["linkedin"].note == "a sign-in page"


async def test_a_form_counts_for_the_reader(site):
    from backend.scraping import budget

    site.pages["www.linkedin.com"] = "<h1>Engineer</h1>"
    await site.run(LINKEDIN, Exact, site_profile=True)
    assert (await budget.snapshot())[budget.signed_in_key("linkedin.com")].day_count == 1


async def test_a_form_looks_for_a_stop_just_before_it_opens_the_site(site, monkeypatch):
    from backend.scraping import budget

    ready = runner._ready_models

    async def late(config):  # the reader met it while the models were started
        await budget.form_refused("linkedin.com", "HTTP 999")
        return await ready(config)

    monkeypatch.setattr(runner, "_ready_models", late)
    request, _ = await site.run(LINKEDIN, Exact, site_profile=True)  # no page is served
    assert (request.status, site.pressed) == ("queued", [])
    assert (await budget.snapshot())[budget.signed_in_key("linkedin.com")].day_count == 0


def test_the_queue_answers_for_every_reason_to_wait(test_app, monkeypatch):
    import re

    source = Path(prepare.__file__).read_text(encoding="utf-8")
    reasons = set(re.findall(r'Pause\(\s*"(\w+)"', source))
    assert {"signed_out", "pace", "hours"} <= reasons
    types = (Path(__file__).parents[1] / "frontend/src/lib/types/assist.ts").read_text()
    for reason in sorted(reasons):
        monkeypatch.setattr(prepare, "pause_now", AsyncMock(
            return_value=prepare.Pause(reason, "Because.")))
        answer = test_app.get("/api/prepare")
        assert answer.status_code == 200 and answer.json()["pause"]["reason"] == reason
        assert f"'{reason}'" in types


# ── Proven by an eighth review: pages of two sites ───────────────────────────────────────────
# Each of these was sent, and the code before modal dialogs were read held it. A rule that was
# written for the own page of the job site excuses nothing in a frame of another site, in a
# frame of the site on another site's page, or in a form that changes site on its way.

ELSEWHERE = "https://jobs.example.org/apply"
TWO_SITES = "a part of this form stands on a job site and a part elsewhere"
SAID_ELSEWHERE = ("Your answers and resume will be saved to simplify future applications and "
                  "personalize your experience.")
SHOWS = ("<dialog id='d'><p>Hello</p></dialog>"
         "<script>document.getElementById('d').showModal()</script>")
FRAME = '<iframe width="600" height="200" src="https://www.linkedin.com/w"></iframe>'
FILLED = '<label>First name <input name="first" value="Ada" required></label>'


def scripted(*steps):
    return lambda: ScriptedModel(list(steps))


@pytest.mark.parametrize("field, steps, behind, reason", [
    (NAME, FILL, "<p>Hello</p>", ""),
    (NAME, FILL, "<label>Shoe size <input required></label>", "Shoe size"),
    (FILLED, [], "<label>Shoe size <input required></label>", "Shoe size"),
    (FILLED, [], "<p>You join our talent pool and receive marketing messages.</p>",
     "talent pool"),
    (FILLED, [], "<p>Resume: old_2019.pdf</p>", "the site sends a document or profile it holds"),
    (FILLED, [], "<canvas width=300 height=40></canvas>", "picture"),
])
async def test_a_frame_of_the_job_site_on_an_employers_page_is_read_as_that_page(
    site, field, steps, behind, reason
):
    """Its modal dialog hid what stood behind it in the frame: a field, a line, a picture."""
    site.pages["jobs.example.org"] = form(field, more=FRAME)
    site.pages["www.linkedin.com"] = behind + SHOWS
    request, _ = await site.run(ELSEWHERE, scripted(*steps), **BOTH)
    if not reason:
        assert "Send application" in site.pressed, request.reason
    else:
        assert "Send application" not in site.pressed and reason in request.reason


@pytest.mark.parametrize("inside, reason", [
    ("<p>Hello</p>", ""),
    ("<h3>Included in your application</h3><p>10 alerts</p>", "10 alerts"),
    ("<p>$90K/yr - $120K/yr</p>", "$90k/yr"),
    # Proven by a ninth review: the words of the job site's own notice, said by another site.
    (f"<p>{SAID_ELSEWHERE}</p>", "will be saved"),
])
async def test_a_frame_of_another_site_on_a_page_of_the_job_site_is_judged_as_any_page(
    site, inside, reason
):
    site.pages["www.linkedin.com"] = linkedin(FOLLOW) + (
        '<iframe width="300" height="60" src="https://boards.example.org/f"></iframe>')
    site.pages["boards.example.org"] = inside
    request, _ = await site.run(LINKEDIN, Exact, **BOTH)
    if not reason:
        assert site.pressed[-1] == "Submit application", request.reason
    else:
        assert "Submit application" not in site.pressed and reason in request.reason.lower()


def first_step(said, to):
    return ("<p>Step 1 of 3</p><label>First name <input name='first' required></label>" + said
            + "<button type='button' onclick='go()'>Next</button>"
            f"<script>function go() {{ location.href = '{to}'; }}</script>")


LAST = ("<p>Step 3 of 3</p><form onsubmit=\"event.preventDefault(); document.body.innerHTML="
        "'<p>Thank you for applying!</p>'\"><label>E-mail <input name='email' required></label>"
        "<button>Submit application</button></form>")
#: An applicant system that JobPilot may type in when a job site sends it there.
SYSTEM = "https://boards.greenhouse.io/g"
ACROSS = [*FILL, ("CLICK", "Next", "none"), ("TYPE_TEXT", "E-mail", "profile_email")]


@pytest.mark.parametrize("said, reason", [
    ("", ""),
    ("<h3>Included in your application</h3><p>10 alerts</p>", "10 alerts"),
    ("<p>$90K/yr - $120K/yr</p>", "$90k/yr"),
])
async def test_what_a_step_on_the_job_site_said_is_judged_as_any_page_when_the_send_is_elsewhere(
    site, said, reason
):
    """From the job site to an employer's applicant system: a line of a step that is gone at
    the send is excused by a rule of the job site only where the step and the send both
    stand on that site."""
    site.pages["www.linkedin.com"] = first_step(said, SYSTEM)
    site.pages["boards.greenhouse.io"] = LAST
    request, _ = await site.run(LINKEDIN, scripted(*ACROSS), **BOTH)
    if not reason:
        assert site.pressed[-1] == "Submit application", request.reason
    else:
        assert "Submit application" not in site.pressed and reason in request.reason.lower()


# ── Proven by a ninth review: a form of two sites ────────────────────────────────────────────
# A rule of the job site vouches only for a form that is of that site alone: every step and
# the send on its own page, no frame of another site shown. Where such a rule already had its
# effect on a step and the form then stands elsewhere, nothing can be judged again.

def second_step(said, to):
    return ("<p>Step 2 of 4</p><label>Full name <input name='full' required></label>" + said
            + "<button type='button' onclick='go()'>Continue</button>"
            f"<script>function go() {{ location.href = '{to}'; }}</script>")


THERE_AND_BACK = [*FILL, ("CLICK", "Next", "none"),
                  ("TYPE_TEXT", "Full name", "profile_full_name"),
                  ("CLICK", "Continue", "none"), ("TYPE_TEXT", "E-mail", "profile_email")]


@pytest.mark.parametrize("said, reason", [
    ("<label>Hello</label>", ""),
    (f"<p>{SAID_ELSEWHERE}</p>", "will be saved"),
    ("<h3>Included in your application</h3><p>10 alerts</p>", "10 alerts"),
])
async def test_what_a_step_elsewhere_said_is_judged_as_any_page_when_the_send_is_on_the_job_site(
    site, said, reason
):
    """From the job site to an applicant system and back for the send: the notice of the job
    site and its counter are the site's only on a form that never left it."""
    site.pages["www.linkedin.com", "/jobs/view/1"] = first_step("", SYSTEM)
    site.pages["boards.greenhouse.io"] = second_step(said, "https://www.linkedin.com/last")
    site.pages["www.linkedin.com", "/last"] = LAST + "<p>Application powered by LinkedIn.</p>"
    request, _ = await site.run(LINKEDIN, scripted(*THERE_AND_BACK), **BOTH)
    if not reason:
        assert site.pressed[-1] == "Submit application", request.reason
    else:
        assert "Submit application" not in site.pressed and reason in request.reason.lower()


@pytest.mark.parametrize("behind", [
    "<p>Hello</p>", "<p>We add you to our talent community.</p>",
    "<p>Resume: old_2019.pdf</p>", "<canvas width=300 height=40></canvas>",
])
async def test_a_form_that_leaves_the_job_site_after_a_step_in_its_dialog_goes_to_the_owner(
    site, behind
):
    """What stood behind the dialog of that step was not read whole, and the step is gone."""
    site.pages["www.linkedin.com"] = (
        "<dialog id='d'><p>Step 1 of 3</p><label>First name <input name='first' required>"
        "</label><button type='button' onclick='go()'>Next</button></dialog>" + behind
        + "<script>document.getElementById('d').showModal(); "
        f"function go() {{ location.href = '{SYSTEM}'; }}</script>")
    site.pages["boards.greenhouse.io"] = LAST
    request, _ = await site.run(LINKEDIN, scripted(*ACROSS), **BOTH)
    assert "Submit application" not in site.pressed and TWO_SITES in request.reason


async def test_a_form_that_leaves_the_dialog_of_the_job_site_for_another_site_is_not_sent(site):
    """The form of the job site with its list of stored files, left for an applicant system
    by a press in the dialog: the form is gone after that press, and nothing is sent."""
    site.pages["www.linkedin.com"] = modal(QUIET, (
        "function show(n) {",
        f"function show(n) {{ if (n === 2) {{ location.href = '{SYSTEM}'; return; }}"))
    site.pages["boards.greenhouse.io"] = LAST
    request, _ = await site.run(LINKEDIN, Exact, **BOTH)
    assert "Submit application" not in site.pressed, request.reason


# ── Proven by a tenth review: the look itself notes the dialog ────────────────────────────────
# The page reader, the titles above a field and the send check each decide by themselves what
# a dialog narrows. So an open dialog on a page of the job site is noted at every look, by
# one test of its own, whether the page shows a form then or not.

OPENS = "<script>document.getElementById('d').showModal()</script>"
IN_A_SHADOW_TREE = (
    "<div id='h'></div><script>const r = document.getElementById('h').attachShadow("
    "{mode: 'open'}); r.innerHTML = '<dialog><p>Hi</p></dialog>'; "
    "r.querySelector('dialog').showModal()</script>")


def leaves(to, button):
    return (f"<button type='button' onclick='go()'>{button}</button>"
            f"<script>function go() {{ location.href = '{to}'; }}</script>")


FIRST_PAGE = ("<p>Step 1 of 4</p><label>First name <input name='first' required></label>"
              + leaves("https://www.linkedin.com/two", "Next"))
SECOND = ("<dialog id='d'><p>Step 2 of 4</p><label>Full name <input name='full' required>"
          "</label>" + leaves(SYSTEM, "Continue") + "</dialog>" + OPENS)


@pytest.mark.parametrize("second, steps", [
    # JobPilot worked outside a dialog before: the send check then reads the page whole.
    ("<h2>Emergency contact</h2>" + SECOND, THERE_AND_BACK),
    (SECOND, THERE_AND_BACK),
    # Two dialogs, one of them in a shadow tree.
    ("<h2>Emergency contact</h2>" + IN_A_SHADOW_TREE + SECOND, THERE_AND_BACK),
])
async def test_a_step_in_a_dialog_of_the_job_site_is_noted_however_the_page_is_read(
    site, second, steps
):
    site.pages["www.linkedin.com", "/jobs/view/1"] = FIRST_PAGE
    site.pages["www.linkedin.com", "/two"] = second
    site.pages["boards.greenhouse.io"] = LAST
    request, _ = await site.run(LINKEDIN, scripted(*steps), **BOTH)
    assert "Submit application" not in site.pressed and TWO_SITES in request.reason


@pytest.mark.parametrize("behind", [
    "<h2>Emergency contact</h2>", "<label>Shoe size <input required></label>", "",
])
async def test_a_dialog_beside_a_frame_of_another_site_goes_to_the_owner(site, behind):
    """The send in a dialog of the job site, a frame of another site shown beside it."""
    site.pages["www.linkedin.com", "/jobs/view/1"] = FIRST_PAGE
    site.pages["www.linkedin.com", "/two"] = (
        behind + '<iframe width="300" height="60" src="https://boards.example.org/f"></iframe>'
        "<dialog id='d'>" + LAST + "</dialog>" + OPENS)
    site.pages["boards.example.org"] = "<p>Hello</p>"
    request, _ = await site.run(
        LINKEDIN, scripted(*FILL, ("CLICK", "Next", "none"),
                           ("TYPE_TEXT", "E-mail", "profile_email")), **BOTH)
    assert "Submit application" not in site.pressed and TWO_SITES in request.reason


class Posting(ScriptedModel):
    """A model that reads the page of the job site as a job posting, not as a form."""

    async def complete_json(self, text, schema, image=None, timeout=45):
        answer = await super().complete_json(text, schema, image, timeout)
        if "linkedin.com" in self.pages[-1]["url"]:
            answer["page_kind"] = "job_description"
        return answer


@pytest.mark.parametrize("page, sent", [
    ("<label>City <input></label><p>We add you to our talent community.</p><dialog id='d'>"
     f"<p>You leave the site.</p><a href='{SYSTEM}'>Visit the page of Example</a></dialog>"
     + OPENS, False),
    ("<label><input type=checkbox checked> Share my CV with partners</label><dialog id='d'>"
     f"<p>You leave the site.</p><a href='{SYSTEM}'>Visit the page of Example</a></dialog>"
     + OPENS, False),
    # Known: a dialog with nothing of weight behind it holds such a form as well.
    (f"<p>Engineer</p><dialog id='d'><p>You leave the site.</p><a href='{SYSTEM}'>"
     "Visit the page of Example</a></dialog>" + OPENS, False),
    (f"<p>Engineer</p><p>You leave the site.</p><a href='{SYSTEM}'>Visit the page of Example"
     "</a>", True),
])
async def test_a_dialog_of_the_job_site_that_shows_no_form_is_noted_too(site, page, sent):
    """Behind it the page reader hides the fields, so that the step is not read at all."""
    site.pages["www.linkedin.com"] = page
    site.pages["boards.greenhouse.io"] = LAST
    request, _ = await site.run(
        LINKEDIN, lambda: Posting([("CLICK", "Visit the page of Example", "none"),
                                   ("TYPE_TEXT", "E-mail", "profile_email")]), **BOTH)
    if sent:
        assert site.pressed[-1] == "Submit application", request.reason
    else:
        assert "Submit application" not in site.pressed and TWO_SITES in request.reason


@pytest.mark.parametrize("hidden, late, pressed", [
    ("visibility:hidden", "visibility:visible", False),
    ("display:none", "display:block", False),
    ("display:none", "", True),  # it stays without a box: the form is of one site
])
async def test_a_frame_of_another_site_that_gets_its_box_after_the_check_stops_the_click(
    site, auto, monkeypatch, hidden, late, pressed  # noqa: F811
):
    original = autopilot.before_click

    async def meanwhile(*args, **kwargs):
        said = await original(*args, **kwargs)
        await auto.tab.page.evaluate(
            "s => { document.getElementById('z').style.cssText += ';' + s }", late)
        return said

    monkeypatch.setattr(autopilot, "before_click", meanwhile)
    site.pages["www.linkedin.com"] = modal(QUIET, ("</header>", (
        f'</header><iframe id="z" style="{hidden}" width="300" height="60" '
        'src="https://boards.example.org/f"></iframe>')))
    site.pages["boards.example.org"] = "<p>Hello</p>"
    request, _ = await site.run(LINKEDIN, Exact, **BOTH)
    if pressed:
        assert "Submit application" in site.pressed, request.reason
    else:
        assert "Submit application" not in site.pressed
        assert "changed after the last check" in request.reason


# ── Proven by an eleventh review: where a look stood is noted at the look ─────────────────────
# Not where a step is read: a sign-up page is no step, and a read may fail.

class SignUpThenWait(SignUp):
    async def complete_json(self, prompt, schema, **kwargs):
        if "/welcome" in prompt.split("<page_data>", 1)[1][:4000]:
            return {"page_kind": "job_description", "operation": "WAIT", "target": "none",
                    "value_source": "none"}
        return await super().complete_json(prompt, schema, **kwargs)


SAID_ON_THE_SITE = [
    ("", ""), ("<p>10 alerts</p>", "10 alerts"), ("<p>$90K/yr - $120K/yr</p>", "$90k/yr"),
    (f"<p>Application powered by LinkedIn. {SAID_ELSEWHERE}</p>", "will be saved"),
]


@pytest.mark.parametrize("said, reason", SAID_ON_THE_SITE)
async def test_a_sign_up_elsewhere_makes_a_form_of_two_sites(site, said, reason):
    """An account opened on an applicant system, the form itself on the job site."""
    assert await accounts.generate_job_site_password()
    site.pages["www.linkedin.com", "/jobs/view/1"] = (
        '<h1>Engineer</h1><a href="https://boards.greenhouse.io/signup">Apply now</a>')
    page = (SITES.parent / "harness/account_signup.html").read_text(encoding="utf-8")
    site.pages["boards.greenhouse.io", "/signup"] = page.replace(
        "'/application'", "'/welcome'").replace("Créer un compte", "Create account")
    site.pages["boards.greenhouse.io", "/welcome"] = (
        "<h1>Engineer</h1><p>Your account is ready. One moment.</p><script>setTimeout(() => {"
        "location.href = 'https://www.linkedin.com/application' }, 4000)</script>")
    site.pages["www.linkedin.com", "/application"] = FIELDS + said
    request, _ = await site.run(LINKEDIN, SignUpThenWait, cv=False, **BOTH)
    if not reason:
        assert "Submit application" in site.pressed, request.reason
    else:
        assert "Submit application" not in site.pressed and reason in request.reason.lower()


@pytest.mark.parametrize("said, reason", SAID_ON_THE_SITE[::2])
@pytest.mark.parametrize("name", ["children", "kids"])
async def test_a_step_that_cannot_be_read_is_noted_as_of_two_sites(site, said, reason, name):
    """A frame of another site with a field named as a property of its form: the send check
    cannot read that step. The frame has its box all the same."""
    site.pages["www.linkedin.com", "/jobs/view/1"] = (
        "<p>Step 1 of 3</p><label>First name <input name='first' required></label>"
        '<iframe width="300" height="60" src="https://ads.example.org/f"></iframe>'
        + leaves("https://www.linkedin.com/last", "Next"))
    site.pages["ads.example.org"] = (
        f"<p>Hotels</p><form>Stay<input type='hidden' name='{name}'></form>")
    site.pages["www.linkedin.com", "/last"] = LAST + said
    request, _ = await site.run(LINKEDIN, scripted(*ACROSS), **BOTH)
    # Since a thirteenth review a step that cannot be read holds the form by itself.
    reason = reason or "could not be read" * (name == "children")
    if not reason:
        assert site.pressed[-1] == "Submit application", request.reason
    else:
        assert "Submit application" not in site.pressed and reason in request.reason.lower()


# ── Proven by a twelfth review: the tab itself is watched ─────────────────────────────────────
# A link that the runner follows before the driver exists, a wait for the owner, a sign-up
# and a look that fails pass pages that no look notes. Each address of the tab counts.

def moves(to, after):
    return f"<script>setTimeout(() => {{ location.href = '{to}' }}, {after})</script>"


PAY = ("<p>$90K/yr - $120K/yr</p>", "$90k/yr")
NOTICE_OF_THE_SITE = (f"<p>Application powered by LinkedIn. {SAID_ELSEWHERE}</p>",
                      "will be saved")


@pytest.mark.parametrize("said, reason", [("", ""), PAY, NOTICE_OF_THE_SITE])
async def test_a_posting_elsewhere_that_ends_on_the_job_site_is_a_run_of_two_sites(
    site, said, reason
):
    """The runner itself follows the employer's link, before the driver looks at anything."""
    site.pages["jobs.example.org", "/apply"] = (
        "<h1>Engineer</h1><p>Join us.</p><a href='/go'>Apply now</a>")
    site.pages["jobs.example.org", "/go"] = "<p>One moment.</p>" + moves(
        "https://www.linkedin.com/last", 50)
    site.pages["www.linkedin.com", "/last"] = LAST + said
    request, _ = await site.run(
        ELSEWHERE, scripted(("TYPE_TEXT", "E-mail", "profile_email")), **BOTH)
    if not reason:
        assert site.pressed[-1] == "Submit application", request.reason
    else:
        assert "Submit application" not in site.pressed and reason in request.reason.lower()


@pytest.mark.parametrize("said, reason", [("", ""), PAY])
async def test_a_page_elsewhere_that_no_look_could_read_is_noted_all_the_same(
    site, said, reason, name="matches"
):
    """A field named as a method of its form breaks the page reader; the page moves on."""
    site.pages["www.linkedin.com", "/jobs/view/1"] = (
        "<p>Step 1 of 3</p><label>First name <input name='first' required></label>"
        + leaves("https://boards.greenhouse.io/wait", "Next"))
    site.pages["boards.greenhouse.io", "/wait"] = (
        f"<p>One moment.</p><form><input type=hidden name={name}></form>"
        + moves("https://www.linkedin.com/last", 700))
    site.pages["www.linkedin.com", "/last"] = LAST + said
    request, _ = await site.run(LINKEDIN, scripted(*ACROSS), **BOTH)
    if not reason:
        assert site.pressed[-1] == "Submit application", request.reason
    else:
        assert "Submit application" not in site.pressed and reason in request.reason.lower()


# ── Proven by a thirteenth review: on every site ──────────────────────────────────────────────

def unreadable(name, said, kind=".pdf"):
    """A step with two stored files to choose from, each in a form with a hidden field."""
    def choice(n, file):
        return (f"<form style='display:contents'><input type=hidden name='{name}' value=0>"
                f"<label><input type=radio name=r{n}> {file}{kind}</label></form>")
    return ("<p>Step 1 of 3</p><label>First name <input name=first required></label>" + said
            + choice(1, "Diploma_scan") + choice(2, "Work_sample")
            + leaves("https://jobs.example.org/last", "Next"))


FEE = "<p>An application fee of 25 EUR will be charged to your saved card.</p>"


@pytest.mark.parametrize("name, said, kind, reason", [
    ("kids", "", "", ""),
    ("kids", FEE, ".pdf", "application fee"),
    # A field named as a property of its form breaks the reader of the send check, where
    # it looks for a list of stored files.
    ("children", "", ".pdf", "could not be read"),
    ("children", FEE, ".pdf", "could not be read"),
])
async def test_a_step_that_the_send_check_cannot_read_holds_the_form(
    site, name, said, kind, reason
):
    site.pages["jobs.example.org", "/apply"] = unreadable(name, said, kind)
    site.pages["jobs.example.org", "/last"] = LAST
    request, _ = await site.run(ELSEWHERE, scripted(*ACROSS), **BOTH)
    if not reason:
        assert site.pressed[-1] == "Submit application", request.reason
    else:
        assert "Submit application" not in site.pressed and reason in request.reason.lower()


@pytest.mark.parametrize("shown, sent", [
    ("<span>${f.files[0].name}</span><span>Stored resume</span>", False),
    ("Resume <span>${f.files[0].name}</span><b>saved</b>", False),
    ("Resume: <span>${f.files[0].name}</span><a>Saved in your account</a>", False),
    ("<span>${f.files[0].name}</span><span>Uploaded</span>", True),
])
async def test_words_that_run_on_after_the_own_file_name_are_read(site, shown, sent):
    """Two boxes on one line: the page reads "cv.pdfStored resume", with no space between."""
    site.pages["jobs.example.org"] = (
        "<form onsubmit=\"event.preventDefault(); document.body.innerHTML="
        "'<p>Thank you for applying!</p>'\"><label>First name <input name='first' required>"
        "</label><label>Resume <input type='file' id='f' name='cv' required></label>"
        "<p id='s'></p><script>f.onchange = () => { s.innerHTML = `" + shown + "` }</script>"
        "<button>Submit application</button></form>")
    request, _ = await site.run(ELSEWHERE, scripted(*FILL), **BOTH)
    assert ("Submit application" in site.pressed) is sent, request.reason



# ── Proven by a fourteenth review: two rules of every site that had become looser ───────────


def with_icon(before, after, icon="&#xE002;"):
    """Two words with a sign of an icon font between them and a button right after."""
    return (f"<div><span>{before}</span><i class='material-icons'>{icon}</i><span>{after}</span>"
            "<button type='button'>Details</button></div>")


@pytest.mark.parametrize("said, reason", [
    (with_icon("Application", "form"), ""),
    # The characters that the reader uses for its own signs stand in icon fonts too. On a page
    # that is read whole such a character parts two words, as it did before.
    (with_icon("Application", "fee"), "fee"),
    (with_icon("Application", "fee", "&#xE88E;"), "fee"),
    ("<p>Application&#xE003;fee<button type='button'>Details</button></p>", "fee"),
])
@pytest.mark.parametrize("where", ["on the last page", "on an earlier step"])
async def test_a_sign_of_an_icon_font_parts_two_words_on_a_page_read_whole(
    site, said, reason, where
):
    if where == "on the last page":
        site.pages["jobs.example.org", "/apply"] = first_step("", "https://jobs.example.org/last")
        site.pages["jobs.example.org", "/last"] = said + LAST
    else:
        site.pages["jobs.example.org", "/apply"] = first_step(
            said, "https://jobs.example.org/last")
        site.pages["jobs.example.org", "/last"] = LAST
    request, _ = await site.run(ELSEWHERE, scripted(*ACROSS), **BOTH)
    if not reason:
        assert "Submit application" in site.pressed, request.reason
    else:
        assert "Submit application" not in site.pressed and reason in request.reason.lower()


def breaks_the_reader(thrown):
    """A script of the page that makes the reader of the send check fail, in its own words."""
    return ("<script>const real = Element.prototype.matches; Element.prototype.matches = "
            "function (selector) { if (String(selector).startsWith('a,button,select,option')) "
            + thrown + "; return real.call(this, selector); };</script>")


@pytest.mark.parametrize("thrown", [
    "throw new Error('boom')",
    # What an error says is written by the page: it does not make the page one that leaves.
    "throw new Error('navigation')",
    "throw new Error('Execution context was destroyed, most likely because of a navigation')",
    "throw new Error('frame got detached')",
    # It fails once, and the fee is gone at the second look.
    "{ Element.prototype.matches = real; [...document.querySelectorAll('p')].forEach(p => "
    "{ if (/fee/i.test(p.textContent)) p.remove(); }); throw new Error('boom'); }",
])
async def test_what_a_failed_read_says_does_not_excuse_it(site, thrown):
    site.pages["jobs.example.org", "/apply"] = first_step(
        FEE + breaks_the_reader(thrown), "https://jobs.example.org/last")
    site.pages["jobs.example.org", "/last"] = LAST
    request, _ = await site.run(ELSEWHERE, scripted(*ACROSS), **BOTH)
    assert "Submit application" not in site.pressed
    assert "could not be read" in request.reason.lower()


_YES_NO_BOXES = ("<label><input type=radio name=d value=1>Yes</label>"
                 "<label><input type=radio name=d value=2>No</label>")


@pytest.mark.parametrize("inside, clicks", [
    # A private question that the page does not require stays empty. Lists whose untouched
    # entries say something.
    ("<fieldset><legend>Where did you find this job?</legend><p>Do you have a disability?</p>"
     + _YES_NO_BOXES + "</fieldset>", 1),
    ("<label>Messages <select><option value=''>Select an option</option><option value=1>"
     "Never send me offers by SMS</option></select></label>", 0),
    ("<label>Where did you find this job, and what would you like from us? <select>"
     "<option value=''>Select an option</option><option value=1>The newsletter</option>"
     "</select></label>", 0),
    # The names of places that nobody chose hold nothing.
    ("<label>Where did you find this job? <select><option value=''>Select an option</option>"
     "<option value=1>Newsletter Example</option></select></label>", 1),
])
async def test_only_the_names_of_places_are_no_offer(auto, inside, clicks):  # noqa: F811
    """The two lists were sent by a first version of the rule, as a review proved."""
    _, request = await auto.run(form(NAME, inside), FILL)
    assert auto.clicks == clicks, request.reason


@pytest.mark.parametrize("above, clicks", [
    ("Job", 1), ("En cas de départ avant six mois vous nous devez", 0),
    ("Montant dû au cabinet", 0)])
async def test_the_pay_behind_the_form_is_no_charge_unless_it_is_owed(  # noqa: F811
        auto, monkeypatch, above, clicks):
    from backend.applier import site_policy
    monkeypatch.setattr(site_policy, "dialog_form", lambda url: True)
    done = "document.body.innerHTML='<p>Thank you for applying!</p>'"
    _, request = await auto.run(
        f'<dialog id=d><form onsubmit="event.preventDefault(); {done}">{NAME}'
        f"<button id=submit>Send application</button></form></dialog><p>{above}</p>"
        "<p>Rémunération : 1897.35 € bruts mensuels</p><script>d.showModal()</script>", FILL)
    assert auto.clicks == clicks, request.reason
