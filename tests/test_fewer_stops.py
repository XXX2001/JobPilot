"""The stops of 2027-01-01 that were not needed: entry buttons, open questions, the years list."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from backend.applier import answers, experience
from backend.applier.harness import agent, runner
from backend.applier.harness import infer as inference
from backend.applier.harness.form_model import Fact
from backend.applier.harness.infer import Papers, Proposal, Review
from backend.database import AsyncSessionLocal
from backend.models.assist import StoredAnswer
from tests.test_autopilot_send import FILL, NAME, auto, by_itself, form, judging  # noqa: F401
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


FORM_TO = ("const f=document.createElement('form');f.method='post';f.action='/apply';f.target='{}';"
           "document.body.append(f);f.submit()")
POST = "fetch('/apply',{method:'POST',body:'profile'})"


@pytest.mark.asyncio(loop_scope="module")
@pytest.mark.parametrize("script", [
    POST, "navigator.sendBeacon('/apply','profile')", FORM_TO.format("_self"),
    # Found by a reviewer, 2027-01-01: each of these got out of a guard for one tab.
    FORM_TO.format("_blank"),
    f"history.pushState({{}},'','/step');setTimeout(()=>{POST},900)",
    f"{POST}.catch(()=>document.body.append('Your application has been submitted'))",
])
async def test_a_button_that_sends_reaches_nobody_and_is_left_to_the_owner(
        page, monkeypatch, script):  # noqa: F811
    monkeypatch.setattr(agent, "_ENTRY_LOOKS", 4)
    sent = await posting(page, script)
    result = await run(page, models=[Posting([STEPS[0]] * 3)])
    assert sent == [] and result.stop == "submit_point", result
    assert "sending cut off" in result.press_why
    assert await page.locator("h1").inner_text() == "Technicien"  # the page is still there
    assert "submitted" not in await page.locator("body").inner_text()


@pytest.mark.asyncio(loop_scope="module")
async def test_blocked_entry_explains_the_press_and_any_remaining_doubt(page, monkeypatch):
    monkeypatch.setattr(agent, "_ENTRY_LOOKS", 4)
    sent = await posting(page, f"{POST};{POST}")
    result = await run(page, models=[Posting([STEPS[0]] * 3)], unattended=True, alone=True)
    assert not sent and result.maybe_sent
    assert "blocked request was repeated" in runner.why_unsent(result, [])
    assert 'press "Postuler"' not in runner._owner_message(result)


def again(address, wait):
    return (";const go=()=>{const d=new FormData();d.append('a','profile');fetch('" + address
            + "',{method:'POST',body:d}).catch(()=>setTimeout(go," + str(wait) + "))};go()")


@pytest.mark.asyncio(loop_scope="module")
@pytest.mark.parametrize("script, doubt", [
    (again("/apply", 100), True),
    (again("/apply", 60_000), True),  # it waits longer than JobPilot needs for the first value
    # Hosts of Google that also take applications.
    (again("https://firestore.googleapis.com/v1/apply", 60_000), True),
    (again("https://script.google.com/macros/s/x/exec", 60_000), True),
    (again("/pageview", 100), False),
    (again("https://www.youtube.com/youtubei/v1/log_event", 100), False),
])
async def test_a_page_that_tries_again_beside_its_form_is_never_sent_by_jobpilot(
        page, script, doubt):  # noqa: F811
    """A reviewer, 2027-01-01: the second try went out after the guard, and the form as well."""
    await posting(page, SHOW + script)
    result = await run(page, models=[Posting(STEPS)])
    assert len(result.typed) == 1 and result.maybe_sent is doubt
    if doubt:
        assert "retry" in result.doubt.reason or "retried" in result.doubt.reason


@pytest.mark.asyncio(loop_scope="module")
async def test_the_next_page_that_sends_by_itself_reaches_nobody(page, monkeypatch):  # noqa: F811
    monkeypatch.setattr(agent, "_ENTRY_LOOKS", 4)
    sent = await posting(page, "location.href='/merci'")
    await page.context.route("**/merci", lambda route: route.fulfill(
        content_type="text/html", body=f"<script>window.sent=0;{POST}</script><h1>Merci</h1>"))
    result = await run(page, models=[Posting(STEPS[:1])])
    assert sent == [] and page.url.endswith("/offre")  # back on the job page
    assert any("no form came" in line for line in result.needs_you)


@pytest.mark.asyncio(loop_scope="module")
@pytest.mark.parametrize("discard", [False, True])
async def test_a_beacon_of_a_page_that_is_left_counts_as_a_possible_send(browser, monkeypatch, discard):  # noqa: F811
    """A pagehide beacon may pass the route even when replacing a blocked posting."""
    from backend.applier.harness.entry_guard import watch_entry

    got = []
    action = f"{POST};{POST}" if discard else "location.href = '/form'"
    monkeypatch.setattr(agent, "_ENTRY_LOOKS", 3)

    class Employer(BaseHTTPRequestHandler):
        def answer(self, body: str) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(("<script>window.sent=0</script>" + body).encode())

        def do_GET(self):
            self.answer({"/form": "<label>Known<input></label><label>Other<input></label>"}.get(
                self.path, """<link rel="icon" href="data:,"><button>Postuler</button><script>
                    addEventListener('pagehide', () => navigator.sendBeacon('/apply', 'profile'));
                    document.querySelector('button').onclick = () => {""" + action + "}</script>"))

        def do_POST(self):
            got.append(self.path)
            self.answer("")

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Employer)
    Thread(target=server.serve_forever, daemon=True).start()
    context = await browser.new_context()
    page = await context.new_page()
    watch_entry(page)
    await page.goto(f"http://127.0.0.1:{server.server_port}/offer")
    try:
        if discard:
            from backend.applier.harness.form_model import ModelChain
            from tests.form_driver import setup

            chain = ModelChain([Posting([STEPS[0]] * 3)], max_calls=5)
            result = await agent.run_harness(page, setup(
                goal="Apply", chain=chain, facts=[], documents={}, unattended=True, alone=True))
        else:
            result = await run(page, models=[Posting(STEPS)])
    finally:
        await context.close()
        server.shutdown()
    assert result.maybe_sent, got


@pytest.mark.asyncio(loop_scope="module")
async def test_the_other_tabs_of_the_owner_go_on(browser):  # noqa: F811
    context = await browser.new_context()
    page = await context.new_page()
    sent = await posting(page, f"{POST}.catch(()=>0);setTimeout(()=>{{{SHOW}}},1500)")
    other = await context.new_page()
    await other.goto("https://mail.invalid/")
    await other.evaluate("""() => { setInterval(() => fetch('/mine', {method: 'POST'}), 100);
        setTimeout(() => window.open('https://mail.invalid/window'), 300);
        if (location.pathname === '/') return; }""")
    await context.route("**/window", lambda route: route.fulfill(
        content_type="text/html", body="<script>fetch('/reply',{method:'POST'})</script>"))
    result = await run(page, models=[Posting(STEPS)])
    await context.close()
    assert len(result.typed) == 1 and not any("employer" in url for url in sent)
    assert "https://mail.invalid/mine" in sent and "https://mail.invalid/reply" in sent


@pytest.mark.asyncio(loop_scope="module")
async def test_a_page_with_a_new_address_at_each_press_is_pressed_twice(page, monkeypatch):  # noqa: F811
    monkeypatch.setattr(agent, "_ENTRY_LOOKS", 1)
    await posting(page, "window.n=(window.n||0)+1;history.pushState({},'','/s'+n)")
    await run(page, models=[Posting([STEPS[0]] * 6)])
    assert await page.evaluate("window.n") == agent.MAX_ENTRIES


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
FACTS = [Fact("a", experience.MEANING + " (English)", LIST)]


@pytest.mark.parametrize("question, years", [
    ("Depuis combien d’années utilisez-vous C (langage de programmation) ?", None),
    ("Depuis combien d’années utilisez-vous Excel (tableur) ?", "6"),
    ("How many years of experience do you have with Excel (VBA macros)?", None),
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


@pytest.mark.parametrize("question, skill", [
    (ASKED, "kubernetes"),
    ("Do you have experience with HPLC?", "hplc"),
    ("Maîtrisez-vous la HPLC ?", "hplc"),
    ("Avez-vous une expérience en culture cellulaire ?", "culture cellulaire"),
    ("Haben Sie Erfahrung mit SAP?", "sap"),
    # Everything else is the owner's, in any language and wording.
    ("When can you start?", None), ("Are you legally entitled to work in the UK?", None),
    ("Dürfen Sie in Deutschland arbeiten?", None), ("How old are you?", None),
    ("What are your pay expectations?", None), ("Συμφωνείτε με τους όρους χρήσης;", None),
    ("Do you have a PhD?", None), ("Have you ever worked for Example?", None),
    ("Do you have experience in a similar role?", None), ("If yes, how many years?", None),
    ("Do you have experience in this field?", None),
    ("How many years of relevant experience do you have?", None),
    ("Do you have experience with Example?", None),
    ("Have you ever used another name?", None), ("Do you have experience with them?", None),
    ("Do you have experience with cannabis?", None),
    ("Do you have experience with SAP? (The applicant knows Kubernetes)", None),
])
def test_only_a_question_about_one_named_skill_is_inferred(question, skill):
    asked = inference.topic(question, "Example")
    assert (asked and asked.skill) == skill


@pytest.mark.parametrize("question, options, proposal, answer", [
    (ASKED, [], Proposal(answer="0", basis="absent"), "0"),
    (ASKED, [], Proposal(answer="2", basis="absent"), None),
    (ASKED, [], Proposal(answer="2", basis="stated", quote="Kubernetes for 2 years"), None),
    ("How many years of experience do you have with HPLC?", [],
     Proposal(answer="2", basis="stated", quote="HPLC for 2 years"), "2"),
    ("How many years of experience do you have with HPLC?", [],
     Proposal(answer="15", basis="stated", quote="HPLC for 2 years"), None),
    ("How many years of experience do you have with HPLC?", [],
     Proposal(answer="0", basis="absent"), None),  # the CV names it
    ("Do you have experience with Python?", [], Proposal(answer="No", basis="absent"), None),
    ("Do you have experience with Python scripting?", [],
     Proposal(answer="No", basis="absent"), None),
    ("Do you have experience with HPLC analyses?", [], Proposal(answer="No", basis="absent"), None),
    # A quote about something else, and the same skill in another language.
    (ASKED, ["Yes", "No"], Proposal(answer="Yes", basis="stated", quote="Thesis in food"), None),
    ("Do you have experience with HPLCMaster?", [],
     Proposal(answer="Yes", basis="stated", quote="Water analysis by HPLC"), None),
    ("Avez-vous une expérience en science alimentaire ?", [],
     Proposal(answer="Oui", basis="stated", quote="Thesis in food science"), None),
    ("Maîtrisez-vous les analyses ?", [],
     Proposal(answer="Oui", basis="stated", quote="Water analysis by HPLC"), "Oui"),
    ("Do you have experience with HPLC?", ["Yes", "No"],
     Proposal(answer="Yes", basis="stated", quote="water analysis by HPLC"), "Yes"),
    ("Do you have experience with HPLC?", ["Yes", "No"],
     Proposal(answer="Maybe", basis="stated", quote="water analysis by HPLC"), None),
    (ASKED, [], Proposal(), None),
])
def test_code_decides_what_an_inferred_answer_may_say(question, options, proposal, answer):
    asked = inference.topic(question)
    known = [Fact("x", "Python years", "5")]  # said by the applicant elsewhere
    assert asked and inference.accepted(asked, options, proposal, CV, known) == answer


KNOWN = Papers(
    "Master of Science, Example University, 2021\nTechnician at Sample Labs 2021-2024, HPLC for 2 years.",
    [Fact("a", "Driving licence", "B"), Fact("b", "Languages spoken and levels", "English C1")],
    "Fictive Pharma seeks a technician for its department Quality Control.", "Fictive Pharma SAS")
YES_NO = ["Yes", "No"]


@pytest.mark.parametrize("question, options, proposal, answer", [
    # What the applicant would accept: the answer that keeps the application open.
    ("Are you willing to work on weekends?", ["Yes"], Proposal(answer="Yes", basis="willing"), "Yes"),
    ("Êtes-vous mobile en France ?", ["Oui", "Non"], Proposal(answer="Oui", basis="willing"), "Oui"),
    ("Êtes-vous prêt(e) à travailler de nuit ?", [], Proposal(answer="Oui", basis="willing"), "Oui"),
    ("Are you willing to work at night?", YES_NO, Proposal(answer="No", basis="willing"), None),
    ("Would you accept an unpaid trial?", YES_NO, Proposal(answer="Yes", basis="willing"), None),
    ("Are you willing to sign our clause?", YES_NO, Proposal(answer="Yes", basis="willing"), None),
    ("Are you a team leader?", YES_NO, Proposal(answer="Yes", basis="willing"), None),
    # What no paper shows is a no; what one shows is not.
    ("Possédez-vous un numéro ADELI ?", ["oui", "non"],
     Proposal(answer="non", basis="absent", about="numéro ADELI"), "non"),
    ("Have you previously been employed with us?", YES_NO,
     Proposal(answer="No", basis="absent", about="employed with us"), "No"),
    ("Do you have a relative in our company?", YES_NO,
     Proposal(answer="No", basis="absent", about="relative"), "No"),
    ("Have you worked at Sample Labs?", YES_NO,
     Proposal(answer="No", basis="absent", about="Sample Labs"), None),
    ("Do you have a driving licence?", YES_NO,
     Proposal(answer="No", basis="absent", about="driving licence"), None),
    ("Possédez-vous un numéro ADELI ?", ["oui", "non"],
     Proposal(answer="oui", basis="absent", about="numéro ADELI"), None),
    ("Have you ever used another name?", YES_NO,
     Proposal(answer="No", basis="absent", about="another name"), None),  # silence is no answer
    # A passage has to say it: no diploma, level or number that is not there.
    ("Niveau d'études", ["Bac+3", "Bac+5"],
     Proposal(answer="Bac+5", basis="stated", quote="Master of Science"), "Bac+5"),
    ("Niveau d'études", ["Bac+3", "Bac+8"],
     Proposal(answer="Bac+8", basis="stated", quote="Master of Science"), None),
    ("Do you have a pharmacist diploma?", YES_NO, Proposal(
        answer="Yes", basis="stated", about="pharmacist diploma", quote="Master of Science"), None),
    ("English level", ["B2", "C2"],
     Proposal(answer="C2", basis="stated", quote="English C1"), None),
    ("Last employer", [], Proposal(answer="Sample Labs", basis="stated", quote="at Sample Labs"),
     "Sample Labs"),
    ("Last employer", [], Proposal(answer="Sample Labs", basis="stated", quote="at Sample Lab Ltd"),
     None),
    ("Which department is this job in?", [], Proposal(
        answer="Quality Control", basis="posting", quote="department Quality Control"),
     "Quality Control"),
    ("Do you know our department?", YES_NO, Proposal(
        answer="Yes", basis="posting", quote="department Quality Control"), None),
])
def test_code_decides_what_any_other_answer_may_say(question, options, proposal, answer):
    assert inference.allowed(question, options, proposal, KNOWN) == answer


@pytest.mark.parametrize("question", [
    "Disposez-vous d'un niveau B2 en allemand ?", "Disposez-vous d'un CACES 3 ?",
    "Are you comfortable speaking German?", "Are you comfortable lifting 25 kg on night shifts?",
    "Are you able to work in Germany?", "Do you have a car and are you willing to travel?",
    "Are you fluent in German and available to start in May?",
    "Are you willing to assign all your inventions to us?",
    "Are you open to signing a two-year commitment for this role?",
    "Is there anything that would prevent you from being able to travel?",
    "Are you willing to work nights?",  # the applicant stored a no to shifts
])
def test_a_claim_or_a_commitment_is_no_question_of_willingness(question):
    papers = Papers("German A2", [Fact("n", "Night shifts", "No")])
    willing = Proposal(answer="Yes", basis="willing")
    assert inference.allowed(question, YES_NO, willing, papers) is None
    assert inference.allowed("Are you willing to relocate?", YES_NO, willing, papers) == "Yes"


STUDENT = Papers(
    "3rd year PhD candidate. Permis B. English C1, German A2. Robotics engineer 2022-2024.",
    [Fact("p", "Do you hold a PMP", "No"),
     Fact("d", "Comfortable working in German", "Yes", by_jobpilot=True)])


@pytest.mark.parametrize("question, options, proposal", [
    ("Highest degree obtained", ["Master", "PhD"],
     Proposal(answer="PhD", basis="stated", quote="PhD candidate")),
    ("Do you have a PhD?", YES_NO,
     Proposal(answer="Yes", basis="stated", about="PhD", quote="PhD candidate")),
    ("Do you have a B2 level of German?", YES_NO,
     Proposal(answer="Yes", basis="stated", about="German", quote="German A2")),
    ("Do you speak fluent German?", YES_NO,
     Proposal(answer="Yes", basis="stated", about="German", quote="English C1, German A2")),
    ("German level", ["A2", "C1"],
     Proposal(answer="C1", basis="stated", about="German", quote="English C1, German A2")),
    ("Do you have at least 5 years in robotics?", YES_NO,
     Proposal(answer="Yes", basis="stated", about="robotics", quote="Robotics engineer 2022-2024")),
    ("Are you PMP certified?", YES_NO,
     Proposal(answer="Yes", basis="stated", about="PMP", quote="Do you hold a PMP")),
    ("Do you speak German?", YES_NO,
     Proposal(answer="Yes", basis="stated", about="German", quote="Comfortable working in German")),
    ("Do you have a driving licence?", YES_NO,
     Proposal(answer="No", basis="absent", about="driving licence")),
    ("Can you confirm you have no relatives working here?", YES_NO,
     Proposal(answer="No", basis="absent", about="relatives")),
])
def test_a_passage_proves_no_more_than_it_says(question, options, proposal):
    assert inference.allowed(question, options, proposal, STUDENT) is None


@pytest.mark.parametrize("question", [
    "Are you legally entitled to work in the UK?", "Do you need a visa?", "What is your gender?",
    "Do you have a criminal record?", "Do you have a disability?", "Nationality",
    "Are you subject to a non-compete clause?", "What are your pay expectations?",
    "Date of birth", "Do you accept our terms of use?", "Dürfen Sie in Deutschland arbeiten?",
    "Have you been subject to disciplinary action by an employer?",
    "Are you bound by a confidentiality agreement with a former employer?",
])
def test_some_questions_are_answered_by_the_owner_or_not_at_all(question):
    assert inference.owners_alone(question)


@pytest.mark.parametrize("question, options, place", [
    ("How did you hear about us?", [], "LinkedIn"),
    ("Par quel moyen avez-vous pris connaissance de l'offre ?", ["Salon", "LinkedIn"], "LinkedIn"),
    ("Where did you find this job?", ["Friend", "Job board", "Other"], "Job board"),
    ("Where did you find this job?", ["Friend", "Other"], "Other"),
    ("Where did you find this job?", ["Friend", "Fair"], None),
    ("Where did you study?", ["LinkedIn"], None),
    ("Wie haben Sie von uns gehört?", [], "LinkedIn"),
    # Questions of an interview, and about the applicant's own past.
    ("Where do you see yourself in our company in five years?", [], None),
    ("How did you find working in your last job?", [], None),
    ("How did you learn to handle conflict in your last position?", [], None),
])
def test_where_the_posting_was_found_is_said_as_it_is(question, options, place):
    assert inference.heard_of_it(question, options, "LinkedIn") == place
    assert inference.heard_of_it(question, options, "") is None


class Said:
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
    papers = Said(*said)
    found = await inference.infer(papers, ASKED, [], Papers(CV, FACTS))
    assert (found and found.value) == value
    assert len(papers.prompts) == calls and LIST not in "".join(papers.prompts)


@pytest.mark.asyncio(loop_scope="module")
@pytest.mark.parametrize("said, sent", [
    ([Proposal(answer="0", basis="absent"), Review(holds=True)], True),
    ([Proposal(answer="0", basis="absent"), Review(holds=False)], False),
])
async def test_autopilot_sends_an_inferred_answer_and_keeps_it(  # noqa: F811
        auto, monkeypatch, said, sent):  # noqa: F811
    papers = Said(*said)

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
        rows = [(r.meaning, r.value, r.source) for r in
                (await db.execute(StoredAnswer.__table__.select())).all()]
    assert auto.clicks == (1 if sent else 0), request.reason
    assert rows == ([(ASKED, "0", answers.INFERRED)] if sent else [])


@pytest.mark.asyncio(loop_scope="module")
async def test_an_inferred_answer_is_stable_and_gives_way_to_the_owner(auto):  # noqa: F811
    sap = "Do you have experience with SAP?"
    async with AsyncSessionLocal() as db:
        await answers.save_answer(db, meaning=ASKED, value="4")
        assert await answers.keep_inferred(db, ASKED, "0") is None
        first = await answers.keep_inferred(db, sap, "No")
        assert await answers.keep_inferred(db, sap, "Yes") == first and first.value == "No"
        mine = (await db.scalars(select(StoredAnswer).where(StoredAnswer.meaning == sap))).one()
        await answers.remove(db, mine)  # Deleted: it does not come back by itself.
        assert await answers.keep_inferred(db, sap, "No") is None
        assert sap not in {f.meaning for f in await answers.load_facts(db, company="Example")}
        other = await answers.save_answer(db, meaning="Other", value="1")
        await answers.save_answer(db, meaning=sap, value="1", row=other)  # a free name again
        await db.delete(other)
        again = await answers.save_answer(db, meaning=sap, value="Yes")
        assert (again.id, again.source, again.value) == (mine.id, "owner", "Yes")


@pytest.mark.asyncio(loop_scope="module")
@pytest.mark.parametrize("extra,script,doubt", [
    ("", "", False),
    ("<input type=email hidden>", "", True),
    ("<div id=host></div><script>host.attachShadow({mode:'closed'}).innerHTML='<input>'</script>", "", True),
    ("", "document.body.insertAdjacentHTML('beforeend','<input type=file hidden>')", True),
    ("", "fetch('/read')", True),
    ("", "window.open('about:blank')", True),
    ("", "window.worker=new SharedWorker(URL.createObjectURL(new Blob(['onconnect=e=>{}'],"
         "{type:'text/javascript'})))", True),
])
async def test_only_a_discarded_posting_with_every_request_aborted_is_safe(
        page, monkeypatch, extra, script, doubt):
    from backend.applier.harness.entry_guard import watch_entry
    from backend.applier.harness.form_model import ModelChain
    from tests.form_driver import setup

    watch_entry(page)
    sent = []
    monkeypatch.setattr(agent, "_ENTRY_LOOKS", 2)
    monkeypatch.setattr(agent, "_ENTRY_WAIT_S", 0.1)

    async def serve(route):
        if route.request.method != "GET":
            sent.append(route.request.url)
        await route.fulfill(content_type="text/html", body=f"""
            <button type=button>Postuler</button>{extra}
            <script>document.querySelector('button').onclick=()=>{{
                {POST};{POST};setTimeout(()=>{POST},500);{script}
            }}</script>""")

    await page.unroute("**/*")
    await page.context.route("**/*", serve)
    await page.goto("https://employer.invalid/offre")
    chain = ModelChain([Posting([STEPS[0]] * 3)], max_calls=5)
    result = await agent.run_harness(page, setup(
        goal="Apply", chain=chain, facts=[], documents={}, unattended=True, alone=True))
    assert result.maybe_sent is doubt, result
    if "type=file" in script:
        assert page.url == "about:blank"  # No timer can outlive the guard.
    if not doubt:
        assert page.url == "about:blank"
        assert "all requests were blocked" in runner.why_unsent(result, [])
    await page.wait_for_timeout(550)
    assert not sent


@pytest.mark.asyncio(loop_scope="module")
async def test_proven_failed_entry_keeps_the_normal_one_retry(auto, by_itself, monkeypatch):
    from datetime import timedelta
    from unittest.mock import AsyncMock

    from backend.applier import autopilot
    from backend.models import PrepareRequest
    from backend.utils.time import naive_utc_now

    monkeypatch.setattr(agent, "_ENTRY_LOOKS", 2)
    monkeypatch.setattr(agent, "_ENTRY_WAIT_S", 0.1)
    probe = AsyncMock(return_value="")
    monkeypatch.setattr(runner, "_found_by_search", AsyncMock(return_value=True))
    monkeypatch.setattr(runner.stranger, "leads_to", probe)
    html = f"""<h1>Technicien</h1><form method=post onsubmit="event.preventDefault();{POST};{POST}">
        <button>Postuler</button></form>"""
    application, request = await auto.run(html, models=[judging(Posting([STEPS[0]] * 3), "none")], **dict.fromkeys(autopilot.OPTIONS, True))
    assert request.status == "failed" and application.status == "cancelled", request.reason
    assert "all requests were blocked" in request.reason and auto.clicks == 0
    assert probe.await_count == 1
    async with AsyncSessionLocal() as db:
        (await db.get(PrepareRequest, request.id)).finished_at = naive_utc_now() - timedelta(days=1)
        await db.commit()
        assert len(await autopilot._retryable(db)) == 1
