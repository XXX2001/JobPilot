"""LinkedIn, Indeed and Welcome to the Jungle forms through the real runner, on local copies.

The pages in fixtures/sites are invented after the known structure of these sites. They say
nothing about the real pages. No request leaves this computer.
"""

import asyncio
import hashlib
import importlib.util
import json
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import urlsplit

import pytest
import pytest_asyncio
from playwright.async_api import async_playwright

from backend.applier.engine import ApplicantInfo
from backend.applier.harness import account_flow, accounts, agent, outcome, runner
from backend.applier.harness.send_guard import another_step_follows, step_evidence
from backend.applier.harness.site_entry import open_site_form
from backend.applier.review import Attempt
from backend.config import settings
from backend.database import AsyncSessionLocal
from backend.models.user import UserProfile

SITES = Path(__file__).parent / "fixtures/sites"
pytestmark = pytest.mark.asyncio(loop_scope="module")
SCRIPT = Path(__file__).parents[1] / "scripts/diagnostics/form_acceptance.py"
spec = importlib.util.spec_from_file_location("form_acceptance_sites", SCRIPT)
assert spec and spec.loader
fa = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = fa
spec.loader.exec_module(fa)

APPLICANT = fa.load_expected()["applicant"]
YEARS, WORK = "Years of professional experience", "Authorised to work in the European Union"
QUESTIONS = {
    "first_name": ["First name", "Prénom"], "last_name": ["Last name", "Nom"],
    "email": ["E-mail", "Email"], "phone": ["Mobile phone number", "Phone number", "Téléphone"],
    "city": ["City", "Ville"],
    "years_of_experience": ["How many years of professional experience do you have?"],
    "work_authorized_eu": ["Are you authorised to work in the European Union?"],
}


def extra(meaning):
    return "extra_" + hashlib.sha256(meaning.encode()).hexdigest()[:12]


IDS = {"city": "profile_location", "years_of_experience": extra(YEARS),
       "work_authorized_eu": extra(WORK)}


class Model(fa.ScriptedModel):
    """Knows the answers of these pages; it sees what a real model would see."""

    def __init__(self):
        fields = {
            f"{fact}{n}": {"question": question, "fact": fact, "is": [APPLICANT[fact]]}
            for fact, questions in QUESTIONS.items() for n, question in enumerate(questions)
        }
        for n, question in enumerate(("Why do you want to join us?", "Lettre de motivation")):
            fields[f"written{n}"] = {"question": question, "written": True}
        super().__init__({"fields": fields, "ask": {}}, APPLICANT)

    async def complete_json(self, prompt, schema, **kwargs):
        answer = await super().complete_json(prompt, schema, **kwargs)
        source = answer["value_source"]
        if source in APPLICANT:
            answer["value_source"] = IDS.get(source, "profile_" + source)
        return answer


@pytest_asyncio.fixture(scope="module")
async def browser():
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        yield browser
        await browser.close()


@pytest_asyncio.fixture(loop_scope="module")
async def tab(browser, monkeypatch):
    @asynccontextmanager
    async def awake(reason):
        yield

    context = await browser.new_context(viewport={"width": 1280, "height": 800})
    pages = {}

    async def serve(route):
        url = urlsplit(route.request.url)
        name = pages.get((url.hostname, url.path)) or pages.get(url.hostname)
        if name is None:
            return await route.abort()
        body = name if name.startswith("<") else (SITES / name).read_text(encoding="utf-8")
        await route.fulfill(body=body, content_type="text/html")

    await context.route("**/*", serve)
    state = SimpleNamespace(context=context, pages=pages)
    pw = SimpleNamespace(stop=AsyncMock())
    monkeypatch.setattr("playwright.async_api.async_playwright",
                        lambda: SimpleNamespace(start=AsyncMock(return_value=pw)))
    monkeypatch.setattr("backend.browser.chrome.open_context",
                        AsyncMock(return_value=(context, True)))
    monkeypatch.setattr(runner, "stay_awake", awake)
    monkeypatch.setattr(runner, "human_pause", lambda changed: 0)
    monkeypatch.setattr("backend.api.ws.manager.broadcast", AsyncMock())
    monkeypatch.setattr("backend.monitor.notify.notify_text", AsyncMock())
    monkeypatch.setattr(agent, "HANDOFF_TIMEOUT_S", 3)
    monkeypatch.setattr(agent, "_POLL_SECONDS", 0.1)
    async with AsyncSessionLocal() as db:
        db.add(UserProfile(
            id=1, full_name=APPLICANT["full_name"], email=APPLICANT["email"],
            phone=APPLICANT["phone"], location=APPLICANT["city"],
            additional_info={YEARS: "6", WORK: "Yes"}))
        await db.commit()
    yield state
    await context.close()


async def apply(tab, tmp_path, url):
    cv = tmp_path / fa.CV_NAME
    cv.write_bytes(b"%PDF-1.4 invented applicant")
    state = runner.RequestState()
    async with asyncio.timeout(60):
        result = await runner.Filling(
            mode="assisted", apply_url=url, match_id=None, cv_pdf=cv, letter_pdf=None,
            applicant=ApplicantInfo(
                full_name=APPLICANT["full_name"], email=APPLICANT["email"],
                phone=APPLICANT["phone"], location=APPLICANT["city"],
                linkedin_url="", additional_answers_json="{}"),
            attempt=Attempt(), models=[Model()], state=state).run()
    return result, state.result, tab.context.pages[-1]


def last_trace():
    """The steps of the attempt that ran last."""
    newest = max((Path(settings.jobpilot_data_dir) / "attempts").glob("*/steps.jsonl"),
                 key=lambda path: path.stat().st_mtime)
    return [(step["kind"], step["result"]) for step in map(json.loads,
                                                         newest.read_text().splitlines())]


def enable(monkeypatch, *sites):
    monkeypatch.setitem(settings.__dict__, "SIGNED_IN_SITES", sites)


async def test_linkedin_easy_apply_is_filled_up_to_its_submit_button(
        tab, tmp_path, monkeypatch):
    enable(monkeypatch, "linkedin")
    tab.pages["www.linkedin.com"] = "linkedin.html"
    result, _, page = await apply(tab, tmp_path, "https://www.linkedin.com/jobs/view/1")
    assert await page.evaluate("data") == {
        "mail": APPLICANT["email"], "cc": "France (+33)", "phone": APPLICANT["phone"],
        "cv": fa.CV_NAME, "years": "6", "eu": "Yes"}
    assert await page.get_by_role("button", name="Submit application").is_visible()
    assert await page.evaluate("sent") is None
    assert result.status == "awaiting_user_submission"
    assert ("entry", "form opened") in last_trace()


async def test_indeed_form_on_its_other_host_is_filled_up_to_its_submit_button(
        tab, tmp_path, monkeypatch):
    enable(monkeypatch, "indeed")
    tab.pages.update({"fr.indeed.com": "indeed.html",
                      "smartapply.indeed.com": "indeed_apply.html"})
    result, run, page = await apply(tab, tmp_path, "https://fr.indeed.com/viewjob?jk=1")
    saved = json.loads(await page.evaluate("sessionStorage.getItem('saved')"))
    assert saved.pop("why")
    assert saved == {"first": "Inès", "last": "Caradec", "phone": APPLICANT["phone"],
                     "city": "Nantes", "cv": fa.CV_NAME, "years": "6"}
    assert page.url.endswith("/review") and await page.evaluate("sent") is None
    assert result.status == "awaiting_user_submission"


async def test_wttj_form_is_filled_and_its_consent_left(tab, tmp_path, monkeypatch):
    enable(monkeypatch, "wttj")
    tab.pages.update({("www.welcometothejungle.com", "/fr/jobs/1"): "wttj.html",
                      "www.welcometothejungle.com": "wttj_apply.html"})
    result, run, page = await apply(tab, tmp_path, "https://www.welcometothejungle.com/fr/jobs/1")
    assert result.status == "awaiting_user_submission"
    assert await page.locator("form input:not([type=checkbox]):not([type=file])").evaluate_all(
        "es => es.map(e => e.value)") == [
        "Inès", "Caradec", APPLICANT["email"], APPLICANT["phone"], "Nantes"]
    assert run.uploads == ["cv"] and "J'accepte" in result.message
    assert not await page.locator("[name=terms]").is_checked()
    assert await page.evaluate("sent") is None


FORM = ('<main><div role="progressbar" aria-valuenow="%s" style="height:9px">bar</div>%s'
        "<form><label>City<input></label><button type=button>Continue</button></form></main>")


@pytest.mark.parametrize("url, enabled, body, proof", [
    ("https://smartapply.indeed.com/f", True, FORM % (45, ""), True),
    ("https://smartapply.indeed.com/f", True, FORM % (100, ""), False),
    ("https://smartapply.indeed.com/f", False, FORM % (45, ""), False),
    ("https://smartapply.indeed.com/f", True, FORM % (45, "<progress value=.2></progress>"), False),
    ("https://smartapply.indeed.com/f", True, FORM % (75, "<p>Step 4 of 5</p>"), False),
    ("https://smartapply.indeed.com/f", True, FORM % (75, (
        "<ol><li aria-current=step>Review</li><li>Submitted</li></ol>")), False),
    ("https://smartapply.indeed.com/f", True, "<aside>" + FORM.replace(
        "</div>%s", "</div></aside><main>%s") % (60, ""), False),
    ("https://smartapply.indeed.com/f", True, "<section>Profile strength " + FORM.replace(
        "</div>%s", "</div></main></section><main>%s") % (60, ""), False),
    ("https://jobs.example.com/f", True, FORM % (45, ""), False),
    ("https://indeed.example.com/f", True, FORM % (45, ""), False),
])
async def test_a_bar_proves_a_next_step_only_on_the_enabled_known_sites(
        tab, monkeypatch, url, enabled, body, proof):
    from backend.applier.harness.snapshot import observe
    enable(monkeypatch, *(["indeed"] if enabled else []))
    tab.pages[urlsplit(url).hostname] = body
    page = await tab.context.new_page()
    await page.goto(url)
    snap = await observe(page)
    button = next(a for a in snap["actions"] if a["label"] == "Continue")
    assert another_step_follows(await step_evidence(page, button)) is proof


@pytest.mark.parametrize("url, value, moved", [
    ("https://www.linkedin.com/jobs/view/1/apply/", 42, True),
    ("https://www.linkedin.com/jobs/view/1/apply/", 28, False),  # the press did nothing
    ("https://www.linkedin.com/jobs/view/1/apply/", 14, False),  # back
    ("https://jobs.example.com/f", 42, False),  # no site whose bar is known
])
async def test_a_step_without_fields_or_headings_is_seen_by_the_bar_of_the_site(
        tab, monkeypatch, url, value, moved):
    """Live 2026-12-30: a step of saved entries only. The form had moved on, and the run ended."""
    from backend.applier.harness.send_guard import step_changed, watch_step
    from backend.applier.harness.snapshot import observe
    enable(monkeypatch, "linkedin")
    tab.pages[urlsplit(url).hostname] = (
        "<dialog aria-label=form><h2>Apply to Example</h2><div role=progressbar "
        "aria-valuenow=28 style='height:9px'>bar</div><div id=step><p>Resume</p></div>"
        "<button type=button>Next</button></dialog>"
        "<script>document.querySelector('dialog').showModal()</script>")
    page = await tab.context.new_page()
    await page.goto(url)
    snap = await observe(page)
    watch = await watch_step(page, next(a for a in snap["actions"] if a["label"] == "Next"))
    assert not await step_changed(page, watch)
    await page.evaluate("""value => {
        document.querySelector('#step').innerHTML = '<p>Work experience</p><p>Analyst</p>';
        document.querySelector('[role=progressbar]').setAttribute('aria-valuenow', value); }""",
        value)
    assert await step_changed(page, watch) is moved


@pytest.mark.parametrize("url, enabled, name", [
    ("https://www.linkedin.com/jobs/view/1", True, "Apply on company website"),
    ("https://www.linkedin.com/jobs/view/1", False, "Easy Apply"),
    ("https://jobs.example.com/1", True, "Easy Apply"),
])
async def test_other_apply_buttons_are_not_pressed(tab, monkeypatch, url, enabled, name):
    enable(monkeypatch, *(["linkedin"] if enabled else []))
    tab.pages[urlsplit(url).hostname] = (
        f"<button class=jobs-apply-button onclick='window.pressed=1'>{name}</button>")
    page = await tab.context.new_page()
    await page.goto(url)
    assert not await open_site_form(page)
    assert await page.evaluate("window.pressed") is None


async def test_the_button_is_known_by_its_name_whatever_its_class(tab, monkeypatch):
    """Live 2026-12-29: LinkedIn's posting has no "jobs-apply-button" class any more."""
    enable(monkeypatch, "linkedin")
    monkeypatch.setattr("backend.applier.harness.site_entry._OPEN_S", 1)
    tab.pages["www.linkedin.com"] = (
        "<button class=x1 aria-label='Save the job' onclick='window.saved=1'>Save</button>"
        "<button class=x2 aria-label='Easy Apply to this job' disabled>Easy Apply</button>"
        "<a href='/jobs/view/2'>Easy Apply: another posting</a>"
        "<button class='g1zjsn g1zkfn' aria-label='Easy Apply to this job' "
        "onclick=\"window.pressed=1;document.body.insertAdjacentHTML('beforeend', "
        "'<dialog open aria-labelledby=h><h2 id=h>Apply to Example</h2><progress></progress>"
        "<input></dialog>')\"><svg></svg>"
        "<span>Easy Apply</span></button>")
    page = await tab.context.new_page()
    await page.goto("https://www.linkedin.com/jobs/view/1")
    assert await open_site_form(page)
    assert await page.evaluate("window.pressed") == 1
    assert await page.evaluate("window.saved") is None


async def test_a_press_that_opens_no_form_is_never_reported_as_not_sent(tab, monkeypatch):
    enable(monkeypatch, "linkedin")
    monkeypatch.setattr("backend.applier.harness.site_entry._OPEN_S", 1)
    tab.pages["www.linkedin.com"] = "<button class=jobs-apply-button>Easy Apply</button>"
    page = await tab.context.new_page()
    await page.goto("https://www.linkedin.com/jobs/view/1")
    with pytest.raises(outcome.HarnessBlocked) as stopped:
        await open_site_form(page)
    assert stopped.value.result.maybe_sent


async def test_a_chat_window_is_not_taken_for_the_form(tab, monkeypatch):
    enable(monkeypatch, "linkedin")
    chat = ('<aside role="dialog"><h2>Messaging</h2><form><textarea></textarea></form></aside>')
    tab.pages["www.linkedin.com"] = (SITES / "linkedin.html").read_text(
        encoding="utf-8").replace("<main>", chat + "<main>")
    page = await tab.context.new_page()
    await page.goto("https://www.linkedin.com/jobs/view/1")
    assert await open_site_form(page)
    assert await page.get_by_role("heading", name="Apply to Example").is_visible()
    assert not await open_site_form(page)  # Open already: not pressed again.


@pytest.mark.parametrize("target", [
    "https://jobs.example.com/apply", "https://www.linkedin.com/jobs/view/1", "about:blank"])
async def test_a_tab_on_another_site_is_closed_and_the_press_reported(
        tab, tmp_path, monkeypatch, target):
    enable(monkeypatch, "indeed")
    monkeypatch.setattr("backend.applier.harness.site_entry._OPEN_S", 2)
    tab.pages.update({
        "fr.indeed.com": "<h1>Engineer</h1><button id=indeedApplyButton "
                         f"onclick=\"window.pressed=1;window.open('{target}')\">Apply now</button>",
        "jobs.example.com": "<form><input></form>", "www.linkedin.com": "<form><input></form>"})
    result, _, page = await apply(tab, tmp_path, "https://fr.indeed.com/viewjob?jk=1")
    assert result.status == "needs_verification", result
    assert urlsplit(page.url).hostname == "fr.indeed.com" and await page.evaluate("pressed")
    assert last_trace()[-1] == ("entry", "pressed, no form seen")
    assert len(tab.context.pages) == 1


async def test_a_form_in_a_new_tab_is_opened_in_the_working_tab(tab, monkeypatch):
    enable(monkeypatch, "indeed")
    tab.pages.update({
        "www.indeed.com": "<button id=indeedApplyButton onclick=\"window.open("
                          "'https://smartapply.indeed.com/beta/indeedapply/form/contact-info')\">"
                          "Apply now</button>",
        "smartapply.indeed.com": "indeed_apply.html"})
    page = await tab.context.new_page()
    await page.goto("https://www.indeed.com/viewjob")
    assert await open_site_form(page)
    assert urlsplit(page.url).hostname == "smartapply.indeed.com"
    assert len(tab.context.pages) == 1


EMPLOYER = "https://careers.example.com"
FIELDS = ('<h1>Engineer</h1><form onsubmit="event.preventDefault();window.sent=true">'
          "<label>First name<input required></label><label>City<input></label>"
          '<label>CV<input type=file></label><button>Submit application</button></form>')


async def account_site(tab, monkeypatch, late=""):
    """An employer whose form is behind a sign-up page; "late" is a script of that page."""
    assert await accounts.generate_job_site_password()
    harness = SITES.parent / "harness"
    signup = (harness / "account_signup.html").read_text(encoding="utf-8").replace(
        "location.href='/application'", "location.href='/verify'").replace(
        "event.preventDefault();", "event.preventDefault(); sessionStorage.setItem('used', "
        "JSON.stringify([...this.querySelectorAll('input')].map(e => "
        "e.type === 'checkbox' ? e.checked : e.value)));")
    signup = signup.replace("Créer un compte", "Create account") + late
    pages = {"/jobs/1": '<h1>Engineer</h1><a href="/signup">Apply now</a>', "/signup": signup,
             "/verify": (harness / "account_verify_code.html").read_text(encoding="utf-8"),
             "/application": FIELDS}
    tab.pages.update({("careers.example.com", path): body for path, body in pages.items()})
    wait = AsyncMock(return_value=account_flow.mailbox.Verification(code="482913"))
    monkeypatch.setattr(account_flow.mailbox, "wait_for_verification", wait)

    class AccountModel(Model):
        async def complete_json(self, prompt, schema, **kwargs):
            page = fa._page_of(prompt)
            path = urlsplit(page["url"]).path
            if path not in {"/signup", "/verify"}:
                return await super().complete_json(prompt, schema, **kwargs)
            step = None
            for element in page["elements"]:
                allowed, label = element.get("operations", ()), element.get("label") or ""
                if label.startswith("Email") and not element.get("value") and "TYPE_TEXT" in allowed:
                    step = "TYPE_TEXT", element["index"], "profile_email"
                    break
                if label in {"Create account", "Vérifier"} and "CLICK" in allowed:
                    step = "CLICK", element["index"], "none"
            operation, target, source = step or ("DONE", "none", "none")
            return {"page_kind": "login_wall", "operation": operation, "target": target,
                    "value_source": source}

    monkeypatch.setitem(apply.__globals__, "Model", AccountModel)
    return wait


async def test_a_site_that_demands_an_account_gets_one_and_the_run_reaches_the_form(
        tab, tmp_path, monkeypatch):
    """Generated password, sign-up with the applicant's address, emailed code, then the form."""
    wait = await account_site(tab, monkeypatch)
    password = await accounts.job_site_password()
    result, run, page = await apply(tab, tmp_path, EMPLOYER + "/jobs/1")
    assert result.status == "awaiting_user_submission", result.message
    assert page.url == EMPLOYER + "/application"
    assert await page.locator("input").first.input_value() == "Inès"
    assert await page.evaluate("window.sent") is None
    email, first, second, terms, newsletter = json.loads(
        await page.evaluate("sessionStorage.getItem('used')"))
    assert email == APPLICANT["email"] and first == second == password
    assert terms and not newsletter
    [row] = await accounts.list_accounts()
    assert row.method == "password" and row.email == APPLICANT["email"]
    assert row.status == "verified" and password not in repr((result, run, row))
    assert wait.await_count == 1


async def test_an_interrupted_field_is_named_and_the_other_fields_are_filled(
        tab, tmp_path, monkeypatch):
    """A late banner takes the focus while the first field is filled at a person's pace."""
    monkeypatch.setattr(settings, "INPUT_PACE", 0.05)
    tab.pages["careers.example.com"] = FIELDS + """<label><input type=checkbox id=ads> Marketing
        </label><script>const first=document.querySelector('form input'); let n=0;
        window.keys=0; addEventListener('keydown', () => keys++, true);
        first.addEventListener('input', () => { if (++n===3) ads.focus(); })</script>"""
    result, run, page = await apply(tab, tmp_path, EMPLOYER + "/jobs/1")
    assert result.status == "awaiting_user_submission"
    assert 'the field "First name"' in result.message and "check this field" in result.message
    assert run.interrupted == ["First name"] and not run.report.ready
    assert await page.locator("form input:not([type=file])").evaluate_all(
        "es => es.map(e => e.value)") == ["Inè", APPLICANT["city"]]
    assert "cv" in run.uploads
    assert not await page.locator("#ads").is_checked() and await page.evaluate("keys") == 0
    assert await page.evaluate("window.sent") is None


@pytest.mark.parametrize("pace", [0, 0.05])
async def test_a_sign_up_field_the_page_changes_is_the_owners_and_no_account_is_opened(
        tab, tmp_path, monkeypatch, pace):
    """Going on would open an account for another address than the applicant's."""
    monkeypatch.setattr(settings, "INPUT_PACE", pace)
    wait = await account_site(tab, monkeypatch, """<script>
        const m = document.querySelector('[name=email]');
        m.addEventListener('input', () => { m.value = m.value.replace('@example', '@ex'); })
        </script>""")
    result, run, page = await apply(tab, tmp_path, EMPLOYER + "/jobs/1")
    assert result.status == "awaiting_user_submission", result.message
    assert "Sign-in needed" in result.message and 'the field "Email' in result.message
    assert page.url == EMPLOYER + "/signup"
    assert await page.evaluate("sessionStorage.getItem('used')") is None  # Nothing was sent.
    assert await accounts.list_accounts() == [] and wait.await_count == 0

