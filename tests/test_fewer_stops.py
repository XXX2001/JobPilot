"""The stops of 2027-01-01 that were not needed: entry buttons, open questions, the years list."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from types import SimpleNamespace

import pytest
from sqlalchemy import select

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
async def test_a_beacon_of_a_page_that_is_left_counts_as_a_possible_send(browser):  # noqa: F811
    """Seen 2027-01-01 with a real server: such a request passes the route of the browser."""
    got = []

    class Employer(BaseHTTPRequestHandler):
        def answer(self, body: str) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(("<script>window.sent=0</script>" + body).encode())

        def do_GET(self):
            self.answer({"/form": "<label>Known<input></label><label>Other<input></label>"}.get(
                self.path, """<button>Postuler</button><script>
                    addEventListener('pagehide', () => navigator.sendBeacon('/apply', 'profile'));
                    document.querySelector('button').onclick = () => location.href = '/form'
                </script>"""))

        def do_POST(self):
            got.append(self.path)
            self.answer("")

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Employer)
    Thread(target=server.serve_forever, daemon=True).start()
    context = await browser.new_context()
    page = await context.new_page()
    await page.goto(f"http://127.0.0.1:{server.server_port}/offer")
    result = await run(page, models=[Posting(STEPS)])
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
