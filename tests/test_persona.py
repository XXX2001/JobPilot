"""The stored persona answers the usual questions in their usual wordings, and nothing else."""

from types import SimpleNamespace

import pytest

from backend.applier import persona
from backend.applier.harness import agent
from backend.applier.harness.form_model import Fact
from backend.applier.harness.unattended import proven
from tests.test_autopilot_send import FILL, NAME, auto, form  # noqa: F401
from tests.test_harness_runner import browser, offline, tab  # noqa: F401

# Invented values.
STORED = {
    "Authorised to work in the EU": "Yes", "Needs visa sponsorship in the EU": "No",
    "Notice period": "2 months", "Earliest start date": "1 March 2031",
    "Expected yearly gross salary": "41000", "Willing to relocate": "Yes",
    "Regions accepted": "Brittany", "Preferred work arrangement": "Hybrid",
    "Languages spoken and levels": "English C1, French native, Greek A2",
    "English level": "C1", "French level": "Native", "Greek level": "A2",
    "Highest degree": "Master's degree", "Years of professional experience": "4",
    "Current job title": "Test engineer", "Current employer": "Example Robotics",
    "Currently employed": "Yes", "Current city and country": "Nantes, France",
}
YES_NO = ["Yes", "No"]


def facts(**changed):
    values = STORED | {key.replace("_", " "): value for key, value in changed.items()}
    return [Fact(f"answer_{n}", *item) for n, item in enumerate(values.items()) if item[1]]


def ask(question, options=None, *, known=None, job="", around=""):
    """The answer that the send check takes as proven, by a stored fact or a derived one."""
    known = facts() if known is None else known
    made = persona.answer(question, known, options, around=around,
                          countries=persona.job_countries(job))
    for fact in [*known, *([made] if made else [])]:
        for said in options or [fact.value]:
            if proven(question, said, fact):
                return said
    return None


ANSWERED = [
    ("Are you authorised to work in the European Union?*", "Yes"),
    ("Are you legally authorized to work in France?", "Yes"),
    ("Do you have the right to work in the EU?", "Yes"),
    ("Are you legally entitled to work in Germany? (Yes/No)", "Yes"),
    ("Are you eligible to work in the Netherlands?", "Yes"),
    ("Êtes-vous autorisé(e) à travailler en France ?", "Oui"),
    ("Êtes-vous légalement autorisé à travailler dans l'Union européenne ?", "Oui"),
    ("Avez-vous le droit de travailler en Belgique ?", "Oui"),
    ("Sind Sie berechtigt, in Deutschland zu arbeiten?", "Ja"),
    ("Are you authorised to work in France without sponsorship?", "Yes"),
    ("Can you work in the EU without visa sponsorship?", "Yes"),
    ("Pouvez-vous travailler en France sans parrainage ?", "Oui"),
    ("Do you require visa sponsorship to work in France?", "No"),
    ("Will you require sponsorship for employment visa status in Germany?", "No"),
    ("Avez-vous besoin d'un parrainage de visa pour travailler en France ?", "Non"),
    ("Benötigen Sie Visa-Sponsoring in Deutschland?", "Nein"),
    ("What is your notice period? *", "2 months"),
    ("How long is your notice period?", "2 months"),
    ("Notice period (in months)", "2"),
    ("Quel est votre préavis ?", "2 mois"),
    ("Durée du préavis", "2 mois"),
    ("Quelle est la durée de votre préavis (en mois) ?", "2"),
    ("Wie lang ist Ihre Kündigungsfrist?", "2 Monate"),
    ("When can you start?", "1 March 2031"),
    ("Earliest possible start date", "1 March 2031"),
    ("Date de disponibilité", "1 March 2031"),
    ("À partir de quand êtes-vous disponible ?", "1 March 2031"),
    ("Quand pouvez-vous commencer ?", "1 March 2031"),
    ("Frühestmöglicher Eintrittstermin", "1 March 2031"),
    ("What is your expected gross annual salary in euros?", "41000"),
    ("Salary expectations", "41000"),
    ("Desired salary (EUR)", "41000"),
    ("Quelles sont vos prétentions salariales ?", "41000"),
    ("Quelles sont vos prétentions salariales pour ce poste ? *", "41000"),
    ("Salaire annuel brut souhaité", "41000"),
    ("Gehaltsvorstellung (brutto/Jahr)", "41000"),
    ("Are you open to relocation?", "Yes"),
    ("Are you willing to relocate for this position?", "Yes"),
    ("Seriez-vous prêt(e) à déménager ?", "Oui"),
    ("Sind Sie bereit umzuziehen?", "Ja"),
    ("Preferred working model", "Hybrid"),
    ("Mode de travail souhaité", "Hybrid"),
    ("Are you comfortable working in a hybrid setting?", "Yes"),
    ("What is your level of proficiency in English?", "C1"),
    ("English proficiency", "C1"),
    ("Quel est votre niveau d'anglais ?", "C1"),
    ("Niveau de grec", "A2"),
    ("Wie gut sind Ihre Englischkenntnisse?", "C1"),
    ("Do you speak English?", "Yes"),
    ("Parlez-vous français ?", "Oui"),
    ("Which languages do you speak?", STORED["Languages spoken and levels"]),
    ("What is the highest level of education you have completed?", "Master's degree"),
    ("Quel est votre plus haut diplôme ?", "Master's degree"),
    ("Höchster Bildungsabschluss", "Master's degree"),
    ("Have you completed the following level of education: Master's Degree?", "Yes"),
    ("Current company", "Example Robotics"),
    ("Employeur actuel", "Example Robotics"),
    ("What is your current position?", "Test engineer"),
    ("Intitulé du poste actuel", "Test engineer"),
    ("Are you currently employed?", "Yes"),
    ("Êtes-vous actuellement en poste ?", "Oui"),
    ("How many years of work experience do you have?", "4"),
    ("Total years of experience", "4"),
    ("Combien d'années d'expérience professionnelle avez-vous ?", "4"),
    ("Wie viele Jahre Berufserfahrung haben Sie?", "4"),
    ("Where are you currently based?", "Nantes, France"),
    ("Où habitez-vous actuellement ?", "Nantes, France"),
]
FOR_THE_OWNER = [
    # Another place, a place not named, or more than the EU.
    "Are you authorised to work in the UK?", "Are you authorized to work in the United States?",
    "Êtes-vous autorisé à travailler en Suisse ?", "Do you have the right to work in Norway?",
    "Are you authorised to work in Europe?", "Are you authorised to work in France and the UK?",
    "Are you legally authorized to work?", "Do you require visa sponsorship?",
    "Do you require sponsorship to work in the UK?",
    "Are you legally authorized to work in the country where this job is located?",
    "Are you authorised to work in Northern Ireland?",
    "Avez-vous besoin d'un parrainage pour travailler au Canada ?",
    # Another right, a condition, or the opposite.
    "Are you a citizen of France?", "Are you an EU citizen?", "Quelle est votre nationalité ?",
    "Do you have a valid work permit for France?", "Do you need a visa to work in France?",
    "Avez-vous un titre de séjour ?", "Avez-vous une autorisation de travail en France ?",
    "Are you not authorised to work in the EU?",
    "Are you authorised to work in the EU only with sponsorship?",
    "Are you authorised to work in France for any employer?",
    "Are you permanently authorised to work in France?",
    "Is it true that you do not require sponsorship in the EU?",
    "Are you authorised to work in the EU and do you need sponsorship?",
    "Do you require sponsorship for your partner in France?",
    "Will you now or in the future require sponsorship to work in France?",
    "Avez-vous ou aurez-vous besoin d'un parrainage pour travailler en France ?",
    "Do you authorise us to work in the EU on your behalf?",
    # Notice and start.
    "Notice period in weeks", "Préavis en jours", "Can you shorten your notice period?",
    "Is your notice period negotiable?", "Are you currently serving your notice period?",
    "Préavis / disponibilité", "Start date", "End date",
    "Date de début", "Can you start immediately?", "When did you start?",
    "Quand avez-vous commencé ?", "Quelles sont vos disponibilités pour un entretien ?",
    "Availability", "Date de naissance",
    "When can you start your internship?", "When would you be available for an interview?",
    # Another amount.
    "Expected monthly salary", "Expected net salary", "Expected salary per month",
    "Desired salary in USD", "Salary per day", "Expected daily rate", "TJM souhaité",
    "Salaire mensuel net souhaité", "Prétentions salariales (net)", "Current salary",
    "What is your current salary?", "Salaire actuel", "Expected salary (k€)", "Expected bonus",
    "What was your last salary?", "Minimum expected salary", "Is your salary expectation gross?",
    "Monatliche Gehaltsvorstellung", "Do you accept the salary of 30,000 EUR?",
    # Moving and working.
    "Are you not willing to relocate?", "Are you willing to relocate to London?",
    "Are you willing to relocate or commute?", "Do you need relocation assistance?",
    "Are you willing to travel?", "Is your partner willing to relocate?",
    "Are you comfortable working in an onsite setting?", "Are you comfortable working remotely?",
    "Preferred work location", "How many days can you work remotely?",
    # Languages and studies.
    "What is your level of German?", "Do you speak German?", "Do you speak Greek?",
    "Do you speak English and German?", "Minimum English level required",
    "Written English level", "Parlez-vous couramment anglais ?", "English test score",
    "Quel est votre niveau d'études ?", "What is your job level?", "Native language",
    "Which programming languages do you use?", "Languages",
    "Have you completed the following level of education: Doctorate?",
    "Have you completed the following level of education: Bachelor's Degree?",
    "What is the highest degree your reference holds?", "Field of study",
    "Is your highest degree a master's degree?", "Year of your highest degree",
    # Work so far.
    "Employer", "Job title", "Previous employer", "Is your current employer aware?",
    "May we contact your current employer?", "Reason for leaving your current position",
    "Current employer address", "Are you currently employed by Example Robotics?",
    "Have you ever been employed here?", "Is your spouse currently employed?",
    "How many years of relevant experience do you have?",
    "How many years of management experience do you have?",
    "Do you have 4 years of experience?", "How many years have you been in your current position?",
    "Current manager", "Where were you born?", "Country of origin",
    "Where is your reference based?",
    # Look-alikes of the patterns.
    "Are you eligible to work in shifts?", "Do you have the right to work in France and Monaco?",
    "Are you allowed to work in France (or the UK)?", "Are you authorised to work in Georgia?",
    "Are you authorised to work in France? If not, explain",
    "Do you require sponsorship for your training in France?",
    "Do you require sponsorship to work in France for your family?",
    "Would you accept a job in France without sponsorship?",
    "What notice period would you like to give?", "Notice period of your reference",
    "How soon can you start to relocate?", "Latest possible start date",
    "Start date of your current job", "Quand pouvez-vous commencer au plus tard ?",
    "Expected salary (net per year)", "Expected salary including bonus", "Salary",
    "Expected salary of your last position", "Prétentions salariales mensuelles",
    "Are you open to relocation costs being shared?", "Would you relocate your family?",
    "Preferred working hours", "Preferred work arrangement of your last employer",
    "What is your level of education?", "What is your current level in the company?",
    "Level of English required", "Do you speak on behalf of a company?",
    "Which languages do you speak at home?", "Second highest degree",
    "Current company size", "Current position salary", "Name of your current employer's owner",
    "Are you currently employed full time?", "Are you currently unemployed?",
    "Years of experience required", "Years of experience with Python",
    "Combien d'années d'expérience en gestion avez-vous ?",
    "Where are you willing to work?", "Lieu de naissance", "Which regions do you know?",
]


@pytest.mark.parametrize("question, value", ANSWERED)
def test_a_usual_wording_gets_the_stored_answer(question, value):
    assert ask(question) == value


@pytest.mark.parametrize("question", FOR_THE_OWNER)
def test_a_question_on_something_else_goes_to_the_owner(question):
    assert ask(question) is None
    assert ask(question, YES_NO) is None


@pytest.mark.parametrize("question, options, value", [
    ("Do you need sponsorship to work in France?", YES_NO, "No"),
    ("Êtes-vous autorisé à travailler en France ?", ["Oui", "Non"], "Oui"),
    ("Êtes-vous autorisé à travailler en France ?", ["Oui, avec un visa", "Non"], None),
    ("Do you need sponsorship in France?", ["Yes", "Not now", "I do not know"], None),
    ("Quel est votre préavis ?", ["1 mois", "2 mois", "3 mois"], "2 mois"),
    ("What is your notice period?", ["Less than 2 months", "2 months or more"], None),
    ("What is your notice period?", ["1-2 months", "2-3 months"], None),
    ("Quel est votre niveau d'anglais ?", ["B2 - Avancé", "C1 - Autonome", "C2"], "C1 - Autonome"),
    ("Quel est votre niveau d'anglais ?", ["B2 / C1", "C1 et plus", "Below C1"], None),
    ("English proficiency", ["Conversational", "Professional", "Native or bilingual"], None),
    ("French proficiency", ["Conversational", "Native or bilingual"], "Native or bilingual"),
    ("Mode de travail souhaité", ["Présentiel", "Hybride", "Télétravail"], "Hybride"),
    ("Highest level of education", ["Bachelor's Degree", "Master's Degree"], "Master's Degree"),
    ("Highest level of education", ["Bachelor or Master", "Doctorate"], None),
    ("Combien d'années d'expérience avez-vous ?", ["3 ans", "4 ans"], "4 ans"),
    ("Total years of experience", ["0-3 years", "3-5 years"], None),
    ("Salary expectations", ["35000-40000", "40000-45000"], None),
    ("Êtes-vous en poste ?", ["Oui", "oui", "Non"], None),
])
def test_an_option_is_taken_only_when_it_says_the_stored_value(question, options, value):
    assert ask(question, options) == value


def test_a_question_without_a_country_is_on_the_country_of_the_job():
    here = "Are you legally authorized to work in the country where this job is located?"
    need = "Do you require visa sponsorship?"
    for job in ("Toulouse, Occitanie, France", "Lyon, ARA, FR"):
        assert (ask(here, job=job), ask(need, YES_NO, job=job)) == ("Yes", "No")
    for job in ("", "Remote", "London, United Kingdom", "Paris, France or Geneva, Switzerland",
                "Athens, GA"):
        assert ask(here, job=job) is None and ask(need, YES_NO, job=job) is None
    assert ask("Are you authorised to work in the UK?", job="Paris, France") is None


def test_a_claim_on_the_whole_eu_holds_in_one_country_only_one_way():
    known = facts(Authorised_to_work_in_the_EU="No", Needs_visa_sponsorship_in_the_EU="Yes")
    assert ask("Do you have the right to work in the EU?", known=known) == "No"
    assert ask("Do you require sponsorship to work in the EU?", known=known) == "Yes"
    assert ask("Will you now or in the future require sponsorship to work in the EU?",
               known=known) == "Yes"
    for question in ("Do you have the right to work in France?",
                     "Do you require sponsorship to work in France?",
                     "Are you authorised to work in France without sponsorship?"):
        assert ask(question, known=known) is None
    known = facts(Needs_visa_sponsorship_in_the_EU="Yes")
    assert ask("Are you authorised to work in the EU without sponsorship?", known=known) is None


def test_a_stored_answer_that_does_not_settle_the_question_is_not_used():
    for changed, question in [
        (dict(Expected_yearly_gross_salary="40000-45000"), "Salary expectations"),
        (dict(Expected_yearly_gross_salary="3000"), "Salary expectations"),
        (dict(Notice_period="2 months, negotiable"), "Notice period (in months)"),
        (dict(Years_of_professional_experience="4 to 5"), "Total years of experience"),
        (dict(Currently_employed="No"), "Current company"),
        (dict(English_level="B1"), "Do you speak English?"),
        (dict(English_level=""), "What is your level of English?"),
        (dict(Willing_to_relocate="Yes, within Brittany"), "Are you open to relocation?"),
    ]:
        assert ask(question, known=facts(**changed)) is None, question
    assert ask("Salary expectations", around="Salary expectations € / month") is None
    assert ask("Expected salary", known=facts(Expected_yearly_gross_salary="41,000 EUR")) == "41000"


def test_the_driver_reads_the_choices_and_skips_a_field_under_another_question():
    asked = "Do you require sponsorship to work in France?"
    radio = dict(kind="click", role="radio", group=1, question=asked)
    box = dict(kind="click", role="checkbox", question="Are you currently employed?")
    listed = dict(kind="select", role="combobox", node=4, full_label="Notice period",
                  current_value="2 months", label="Notice period → 1 month",
                  option_label="1 month")
    actions = [
        radio | dict(node=1, full_label="Yes"), radio | dict(node=2, full_label="No"),
        dict(kind="fill", role="textbox", node=3, question="Are you open to relocation?",
             full_label="If not, explain"),
        listed, box | dict(node=5, full_label="Yes"),
    ]
    stored = facts(Notice_period="2 mois")
    run = SimpleNamespace(setup=SimpleNamespace(facts=stored, job_countries=frozenset()),
                          question_key=lambda snap, a: a.get("group") or a["node"])
    before = len(stored)
    agent._Run.add_persona_facts(run, {"actions": actions})
    assert [(f.meaning, f.value) for f in stored[before:]] == [
        (asked.rstrip(), "No"), ("Notice period", "2 months")]
    agent._Run.add_persona_facts(run, {"actions": actions})
    assert len(stored) == before + 2  # a second look adds nothing


# The choice stands last: the send check reads its legend as a heading over what follows.
ASKED = '''<label>{} <select required><option value="">Choisir</option><option>1 mois</option>
<option>2 mois</option></select></label>
<fieldset><legend>{}</legend><label><input type="radio" name="w" value="1" required>Oui
</label><label><input type="radio" name="w" value="0">Non</label></fieldset>'''
WORK, NOTICE = "Êtes-vous autorisé à travailler {} ?", "Quel est votre préavis ?"


@pytest.mark.asyncio(loop_scope="module")
@pytest.mark.parametrize("place, sent", [("en France", True), ("en Suisse", False)])
async def test_autopilot_sends_only_what_the_persona_settles(auto, place, sent):  # noqa: F811
    work = WORK.format(place)
    stored = [(name, STORED[name]) for name in ("Authorised to work in the EU", "Notice period")]
    made = {question: persona.answer(question, facts(), options) for question, options in (
        (work, ["Oui", "Non"]), (NOTICE, ["Choisir", "1 mois", "2 mois"]))}
    steps = [*FILL, ("SELECT", NOTICE, made[NOTICE].id, None, "2 mois"),
             ("CLICK", "Oui", made[work].id if sent else "answer_1")]
    _, request = await auto.run(form(NAME, ASKED.format(NOTICE, work)), steps, facts=stored)
    assert (request.status in {"submitted", "closed"}) is sent, request.reason
    assert auto.clicks == sent
    if not sent:
        assert f"no stored answer proves the answer to: {work}" in request.reason


GREEK = [Fact("answer_1", "Nationality", "Greek")]


@pytest.mark.parametrize("question, options, said", [
    ("What is your nationality?", None, "Greek"),
    ("Nationalité *", None, "Grecque"),
    ("Nationalité", ["Française", "Grecque", "Italienne"], "Grecque"),
    ("Nationality", ["France", "Greece"], "Greece"),
    ("Nationality", ["EU", "Other"], None),
    ("Are you an EU citizen?", YES_NO, "Yes"),
    ("Will you now or in the future require sponsorship to work in France?", YES_NO, "No"),
    ("Will you now or in the future require sponsorship to work in the UK?", YES_NO, None),
    ("Nationality of your partner", None, None),
    ("Are you a citizen of France?", YES_NO, None),
    ("Second nationality", None, None),
])
def test_a_stored_nationality(question, options, said):
    made = persona.answer(question, GREEK, options)
    assert (made.value if made else None) == said


@pytest.mark.asyncio(loop_scope="module")
@pytest.mark.parametrize("question, sent", [("Nationality", True), ("Passport number", False)])
async def test_a_stored_nationality_is_the_one_private_answer_that_is_sent(
        auto, question, sent):  # noqa: F811
    made = persona.answer("Nationality", GREEK)
    steps = [*FILL, ("TYPE_TEXT", question, made.id if sent else "answer_1")]
    stored = [("Nationality" if sent else question, "Greek")]
    html = form(NAME, f'<label>{question} <input name="n" required></label>')
    _, request = await auto.run(html, steps, facts=stored)
    assert (request.status in {"submitted", "closed"}) is sent, request.reason
