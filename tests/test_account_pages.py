"""Account pages as application systems build them, and pages where the site's own sign-in box
and job search stand around the posting. The markup follows what was seen on 2027-01-01; names
and hosts are invented."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock

import pytest

from backend.applier import autopilot
from backend.applier.harness import account_flow, accounts, agent, unattended
from backend.applier.harness.account_flow import account_page, why_no_account
from backend.applier.harness.outcome import HarnessBlocked
from backend.applier.harness.page_types import controls
from backend.applier.harness.snapshot import observe
from backend.models import OpenQuestion
from backend.models.user import SiteCredential
from tests.form_driver import ScriptedClient, run, step
from tests.test_autopilot_send import FILL, NAME, auto, by_itself, form, judging  # noqa: F401
from tests.test_harness_account_flow import SECRET, URL, flow, page, services  # noqa: F401
from tests.test_harness_facts import ScriptedModel
from tests.test_harness_runner import browser, offline, tab  # noqa: F401
from tests.test_prepare import rows

pytestmark = pytest.mark.asyncio(loop_scope="module")

ALL = dict.fromkeys(autopilot.OPTIONS, True)


class Walled(ScriptedModel):
    """A model that says "sign-in page" while the page shows one."""

    async def complete_json(self, text, schema, image=None, timeout=45):
        answer = await super().complete_json(text, schema, image, timeout)
        walled = {"Create Account", "Sign in with email"} & {
            e["label"] for e in self.pages[-1]["elements"]}
        return answer | ({"page_kind": "login_wall"} if walled else {})


TRAP = """<div style="position:absolute;width:1px;height:1px;overflow:hidden"><label for=w>Enter website.
This input is for robots only, do not enter if you're human.</label><input id=w name=website
data-automation-id=beecatcher type=text></div>"""


def account(title: str, fields: str, then: str, more: str) -> str:
    """The real button is hidden behind an element with the role of a button."""
    return f"""<h2>{title}</h2><form onsubmit="event.preventDefault()">
<label>Email Address* <input type=text autocomplete=email aria-required=true name=m></label>{fields}{TRAP}
<div style="position:relative;width:200px;height:40px"><button type=submit aria-hidden=true tabindex=-2
style="position:absolute;inset:0">{title}</button><div role=button tabindex=0 aria-label="{title}"
style="position:absolute;inset:0;z-index:2" onclick="{then}"></div></div></form>{more}"""


SIGN_UP = account("Create Account", """<label>Password* <input type=password autocomplete=new-password
aria-required=true></label><label>Verify New Password* <input type=password autocomplete=new-password
aria-required=true></label><label><input type=checkbox> I agree to the terms and the privacy notice</label>""",
                  "window.signups=(window.signups||0)+1;{then}",
                  "<button type=button>Sign In</button>")
SIGN_IN = account("Sign In", """<label>Password* <input type=password autocomplete=current-password
aria-required=true></label>""", "window.signins=(window.signins||0)+1;show('form')",
                  "<button type=button onclick=\"show('up')\">Create Account</button>")
FORM = ("<form onsubmit='return false'><label>First name <input name=f></label>"
        "<label>Motivation<textarea></textarea></label><button>Submit application</button></form>")
WAYS = ("<h2>Sign In</h2><button type=button>Sign in with LinkedIn</button>"
        "<button type=button onclick=\"show('up')\">Sign in with email</button>")


async def open_page(page, first: str, after_sign_up: str = "in"):  # noqa: F811
    views = {"ways": WAYS, "up": SIGN_UP.replace("{then}", f"show('{after_sign_up}')"),
             "in": SIGN_IN, "form": FORM}
    await page.goto(URL + "/application")
    await page.evaluate("""([views, first]) => {
        window.show = name => { document.body.innerHTML = views[name]; }; show(first); }""",
                        [views, first])


STEPS = [step("TYPE_TEXT", "Email Address*", page_kind="login_wall"),
         step("CLICK", "Create Account", page_kind="login_wall")]
AGAIN = [step("TYPE_TEXT", "Email Address*", page_kind="login_wall"),
         step("CLICK", "Sign In", page_kind="login_wall")]


async def test_a_box_for_robots_does_not_hide_an_account_page(page):  # noqa: F811
    await open_page(page, "up")
    assert await account_page(page) is not None
    assert all("robots" not in a["label"] for frame in (await observe(page))["frames"]
               for a in frame["actions"])
    await page.evaluate("document.querySelector('#w').labels[0].textContent = 'Website'; "
                        "document.querySelector('#w').removeAttribute('data-automation-id')")
    assert await account_page(page) is None and "Website" in await why_no_account(page)


@pytest.mark.parametrize("first", ["up", "ways"])
@pytest.mark.parametrize("after", ["form", "in"])
async def test_an_account_is_opened_and_the_form_reached(page, services, first, after):  # noqa: F811
    await open_page(page, first, after)
    steps = [*([step("WAIT", page_kind="login_wall")] if first == "ways" else []), *STEPS,
             *(AGAIN if after == "in" else [])]
    registry, _ = services
    await run(page, ScriptedClient(steps, slots={"Email Address*": "email"}), account_flow=flow(services))
    assert await page.locator("textarea").count() == 1
    assert await page.evaluate("[window.signups, window.signins || 0]") == [1, int(after == "in")]
    recorded = [call.kwargs["status"] for call in registry.record_account.await_args_list]
    assert recorded == ["attempted", "signed_in" if after == "in" else "created"]
    assert SECRET not in repr(registry.record_account.await_args_list)


async def test_no_way_is_pressed_where_no_account_may_be_opened(page, services):  # noqa: F811
    await open_page(page, "ways")
    ways = flow(services)
    ways.new_accounts = False
    assert await ways.press_way(page) == ""


#: One form around the whole page, as in the older application systems.
POSTING = """<header><form action=/login method=post><fieldset><label>Username (e-mail, such as a@b.example)
<input name=Login></label><label>Password <input type=password name=p></label><label><input type=checkbox
name=s>Stay signed in</label><input type=submit value="Sign in"></fieldset></form></header>
<form method=post action=/apply><fieldset><label>Keywords <input name=k></label>
<label>Contract <select name=c><option></option><option>Permanent</option></select></label>
<label>Place of work <select name=l><option></option><option>Lyon</option></select></label>
<input type=submit value=Search></fieldset><h1>Analyst</h1>
<input type=submit name=apply value=Apply></form>"""


async def test_the_sign_in_box_and_the_search_of_the_site_are_no_form(page, services):  # noqa: F811
    await page.goto(URL + "/application")
    await page.set_content(POSTING)
    snap = await observe(page)
    fields = [a for frame in snap["frames"] for a in frame["actions"]
              if a["kind"] in {"fill", "select"} or a.get("role") == "checkbox"]
    assert len(fields) >= 5 and all(a.get("around") for a in fields), fields
    assert agent._Run.fields_of(snap) == 0
    acct = flow(services)
    await acct.observe_application(snap)
    assert not acct.application_seen


@pytest.mark.parametrize("html", [
    # A form with one button that is no search, and one whose field has a button to look it up.
    POSTING.replace("<input type=submit value=Search></fieldset>", "</fieldset>"),
    "<form><label>Keywords of your profile <input name=k></label><label>City <input name=c></label>"
    "<button>Search</button><label>E-mail <input type=email name=e></label><button>Send</button></form>",
])
async def test_the_fields_of_an_application_still_count(page, html):  # noqa: F811
    await page.goto(URL + "/application")
    await page.set_content(html)
    assert agent._Run.fields_of(await observe(page)) >= 2


async def test_the_choices_of_a_cookie_notice_are_no_application(page, services):  # noqa: F811
    await page.goto(URL + "/application")
    await page.set_content("<form><p>We use cookies.</p><label><input type=checkbox>Audience</label></form>")
    acct = flow(services)
    await acct.observe_application(await observe(page))
    assert not acct.application_seen


@pytest.mark.parametrize("box, around", [
    ("<label>User name<input name=u></label><label>Password<input type=password></label>"
     "<label><input type=checkbox>Stay signed in</label><button>Sign in</button>", True),
    ("<label>E-mail<input name=u></label><label>Password<input type=password "
     "autocomplete=current-password></label><button>Go</button>", True),
    ("<label>E-mail<input name=u></label><label>Password<input type=password></label>"
     "<button>Apply</button>", False),
    ("<label>E-mail<input name=u></label><label>Password<input type=password "
     "autocomplete=new-password></label><button>Sign in and apply</button>", False),
    ("<label>E-mail<input name=u></label><label>First name<input name=f></label>"
     "<label>Password<input type=password></label><button>Sign in</button>", False),
])
async def test_only_a_sign_in_box_is_left_out_of_the_form(page, box, around):  # noqa: F811
    await page.set_content(f"<main><form>{box}</form></main>")
    fields = [a for a in controls(await observe(page)) if a["kind"] == "fill"]
    assert fields and all(bool(a.get("around")) is around for a in fields)


@pytest.mark.parametrize("label, known", [
    ("Je me crée un espace candidat", True), ("Create my account", True), ("Register now", True),
    ("Create a job alert", False), ("Create an account and apply", False),
])
async def test_the_names_of_a_sign_up(label, known):
    assert bool(account_flow.SIGNUP_WORDS.fullmatch(label)) is known


def by_script(first: str, form: str, after: str) -> str:
    views = {"ways": WAYS, "up": SIGN_UP.replace("{then}", f"show('{after}')"), "in": SIGN_IN,
             "form": form}
    return ("<body></body><script>const views=" + json.dumps(views).replace("</", "<\\/")
            + ";window.show=name=>{document.body.innerHTML=views[name]};show(" + json.dumps(first)
            + ")</script>")


NOTICE = ("<p>By creating an account you agree to the processing of your personal data as "
          "described in our privacy notice. <a href=/privacy>Privacy notice</a></p>")


@pytest.mark.parametrize("first, after, notice", [
    ("up", "form", ""), ("up", "in", NOTICE), ("ways", "in", "")])
async def test_a_picked_job_opens_its_account_and_sends_its_form(
        auto, by_itself, monkeypatch, first, after, notice):  # noqa: F811
    monkeypatch.setattr(accounts, "job_site_password", AsyncMock(return_value=SECRET))
    html = by_script(first, form(NAME), after).replace("<h2>Create", notice + "<h2>Create")
    typed = ("TYPE_TEXT", "Email Address*", "profile_email")
    steps = [*([("WAIT",)] if first == "ways" else []), typed, ("CLICK", "Create Account", "none"),
             *([typed, ("CLICK", "Sign In", "none")] if after == "in" else []), *FILL]
    application, request = await auto.run(html, models=[judging(Walled(steps), "none")], **ALL)
    assert application.status == "applied", request.reason
    (account_row,) = await rows(SiteCredential)
    assert account_row.status == ("signed_in" if after == "in" else "created")


async def test_a_posting_with_the_boxes_of_its_site_ends_unsent_with_the_reason(
        auto, by_itself):  # noqa: F811
    """Live: "Stay signed in" was asked and the key words were listed as left empty."""
    application, request = await auto.run(
        POSTING, [("CLICK", "Apply", "none")], **ALL)
    assert (application.status, request.status) == ("cancelled", "failed")
    assert "no application form was reached" in request.reason, request.reason
    assert not any(word in request.reason for word in ("Keywords", "Stay signed in", "Username"))
    assert await rows(OpenQuestion) == []


@pytest.mark.parametrize("said, more", [
    ("By creating an account, you agree to our terms of use and privacy policy.", False),
    ("By clicking Create Account you accept the privacy notice.", False),
    ("En créant un compte, vous acceptez nos conditions d'utilisation.", False),
    ("You will receive an e-mail to verify your account.", False),
    ("By creating an account you agree to pay a yearly fee.", True),
    ("By creating an account you agree to receive our newsletter.", True),
    ("You will receive an e-mail with our offers.", True),
])
async def test_what_a_sign_up_page_may_say(page, said, more):  # noqa: F811
    await open_page(page, "up")
    await page.evaluate("said => document.querySelector('form').insertAdjacentHTML("
                        "'beforeend', `<p>${said}</p>`)", said)
    assert bool(await unattended.account_asks_more(page)) is more


@pytest.mark.parametrize("call", [
    "fetch('/graphql', {method: 'POST', body: 'x'})", "navigator.sendBeacon('/events', 'x')"])
async def test_a_page_that_posts_as_it_changes_is_no_sign_of_a_send(
        auto, by_itself, monkeypatch, call):  # noqa: F811
    monkeypatch.setattr(accounts, "job_site_password", AsyncMock(return_value=SECRET))
    html = by_script("ways", form(NAME), "form").replace(
        "window.show=name=>{", "window.show=name=>{" + call + ";")
    steps = [("WAIT",), ("TYPE_TEXT", "Email Address*", "profile_email"),
             ("CLICK", "Create Account", "none"), *FILL]
    application, request = await auto.run(html, models=[judging(Walled(steps), "none")], **ALL)
    assert application.status == "applied", request.reason


@pytest.mark.parametrize("said", [
    "We could not create your account. Please contact the employer.",
    "This e-mail address is already in use."])
async def test_a_refused_sign_up_is_no_account(auto, by_itself, monkeypatch, said):  # noqa: F811
    monkeypatch.setattr(accounts, "job_site_password", AsyncMock(return_value=SECRET))
    refused = f"<p>{said}</p>" + account(
        "Sign In", "<label>Password* <input type=password autocomplete=current-password></label>",
        "document.querySelector('#err').textContent='Invalid e-mail or password.'", "<p id=err></p>")
    views = {"up": SIGN_UP.replace("{then}", "show('in')"), "in": refused}
    html = ("<body></body><script>const views=" + json.dumps(views).replace("</", "<\\/")
            + ";window.show=name=>{document.body.innerHTML=views[name]};show('up')</script>")
    typed = ("TYPE_TEXT", "Email Address*", "profile_email")
    steps = [typed, ("CLICK", "Create Account", "none"), typed, ("CLICK", "Sign In", "none")]
    application, request = await auto.run(html, models=[judging(Walled(steps), "none")], **ALL)
    assert (application.status, request.status) == ("cancelled", "failed")
    assert "open tab" not in request.reason and "mailbox" not in request.reason
    assert all(row.status not in {"created", "signed_in"} for row in await rows(SiteCredential))


async def test_a_box_for_robots_is_never_offered(page):  # noqa: F811
    await page.set_content("""<form><label>Name<input></label><label>Website. This input is for
        robots only, do not enter if you're human.<input name=website></label></form>""")
    assert not any("Website" in a["label"] for a in controls(await observe(page)))


@pytest.mark.parametrize("html", [
    "<form><label>E-mail<input name=u></label><label>Choose a password<input type=password></label>"
    "<a href=/in>Already registered? Log in</a><button>Apply</button></form>",
    "<form><fieldset><label>Search your university<input required></label><button>Search</button>"
    "</fieldset><button>Apply</button></form>",
    "<form><label>Keywords describing your profile<input></label><label>Notice period<input></label>"
    "<button>OK</button></form>",
])
async def test_fields_of_a_form_are_no_boxes_of_the_site(page, html):  # noqa: F811
    await page.set_content(f"<main>{html}</main>")
    assert not any(a.get("around") for a in controls(await observe(page)))


@pytest.mark.parametrize("label", ["S'inscrire", "Register now"])
async def test_a_way_that_posts_and_opens_nothing_leaves_nothing(
        auto, by_itself, monkeypatch, label):  # noqa: F811
    monkeypatch.setattr(accounts, "job_site_password", AsyncMock(return_value=SECRET))
    sent = []
    await auto.tab.page.context.route("**/register-for-job", lambda route: (
        sent.append(route.request.method), route.fulfill(body="{}"))[1])
    application, request = await auto.run(
        f"""<h1>Technician</h1><p>Sign in to go on</p><button type=button
        onclick="fetch('/register-for-job', {{method: 'POST', body: 'x'}})">{label}</button>""",
        models=[judging(Walled([("WAIT",)] * 3), "none")], **ALL)
    assert sent == [] and (application.status, request.status) == ("cancelled", "failed"), request.reason


@pytest.mark.parametrize("then", ["no", "in"])
async def test_an_account_that_was_not_opened_is_not_on_record(page, services, then):  # noqa: F811
    """The site failed, or refused the password and then the sign-in with it."""
    await open_page(page, "up", then)
    await page.evaluate("""() => { const show = window.show; window.show = name => {
        if (name === 'no') document.body.innerHTML = '<h1>Sorry</h1><p>We could not open your account. '
            + 'Please try again later.</p>';
        else if (name === 'form') document.body.insertAdjacentHTML('beforeend',
            '<p>Incorrect e-mail or password</p>');
        else show(name); }; }""")
    registry, _ = services
    with pytest.raises(HarnessBlocked):
        await run(page, ScriptedClient([*STEPS, *AGAIN], slots={"Email Address*": "email"}),
                  account_flow=flow(services))
    recorded = {call.kwargs["status"] for call in registry.record_account.await_args_list}
    assert recorded == {"attempted"}


async def test_a_short_form_beside_the_sign_in_box_of_the_site_is_the_form(page):  # noqa: F811
    box = ("<header><form><label>E-mail<input name=Login></label><label>Password"
           "<input type=password></label><button>Sign in</button></form></header>")
    await page.set_content(box + "<form><label>First name<input></label><button>Apply</button></form>")
    assert await account_page(page) is None
    await page.set_content(SIGN_IN + "<textarea name=g-recaptcha-response style='display:none'></textarea>")
    assert await account_page(page) is not None


@pytest.mark.parametrize("beside", [
    "<header><select aria-label=Language><option>English</option></select></header>",
    "<header><form role=search><input type=search aria-label='Search jobs'></form></header>"])
async def test_what_the_site_has_around_its_account_page_hides_nothing(page, services, beside):  # noqa: F811
    await open_page(page, "up", "form")
    await page.evaluate("html => { document.body.insertAdjacentHTML('afterbegin', html); document.forms["
                        "document.forms.length - 1].insertAdjacentHTML('beforeend', '<textarea "
                        "name=g-recaptcha-response style=\"display:none\"></textarea>'); }", beside)
    assert await flow(services).detect(page) is not None


async def test_words_of_trouble_beside_the_form_are_no_refused_sign_up(page, services):  # noqa: F811
    await open_page(page, "up", "form")
    await page.evaluate("""() => { const show = window.show; window.show = name => { show(name);
        document.body.insertAdjacentHTML('beforeend', '<p>If something went wrong, write to us.</p>'); }; }""")
    registry, _ = services
    await run(page, ScriptedClient(STEPS, slots={"Email Address*": "email"}), account_flow=flow(services))
    assert registry.record_account.await_args.kwargs["status"] == "created"


NAMED = "<label>Full name* <input name=n></label>"


@pytest.mark.parametrize("fields, after, status", [
    (NAMED, "<p>Ihre Unterlagen sind da.</p>", "needs_verification"),
    (NAMED, "<p>Ihre Unterlagen sind da.</p><label>Search jobs <input name=s></label>",
     "needs_verification"),
    ("", "<p>Ihre Unterlagen sind da.</p>", "cancelled"),  # an address and a password only
    (NAMED, "<p>We could not open your account. Try again later.</p>", "cancelled"),
    (NAMED, form(NAME), "applied"),
])
async def test_a_sign_up_that_took_a_name_may_have_applied(
        auto, by_itself, monkeypatch, fields, after, status):  # noqa: F811
    monkeypatch.setattr(accounts, "job_site_password", AsyncMock(return_value=SECRET))
    html = by_script("up", after, "form").replace("<label>Password* <input type=password autocomplete=new",
                                                  fields + "<label>Password* <input type=password autocomplete=new", 1)
    assert not fields or fields in html
    steps = [("TYPE_TEXT", "Email Address*", "profile_email"),
             *([("TYPE_TEXT", "Full name*", "profile_full_name")] if fields else []),
             ("CLICK", "Create Account", "none"), *(FILL if status == "applied" else [])]
    application, request = await auto.run(html, models=[judging(Walled(steps), "none")], **ALL)
    assert application.status == status, request.reason


async def test_a_sign_up_of_unknown_end_is_not_made_again(auto, by_itself, monkeypatch):  # noqa: F811
    monkeypatch.setattr(accounts, "job_site_password", AsyncMock(return_value=SECRET))
    await accounts.record_account("jobs.example.com", method="password", email="ada@example.com",
                                  status="attempted", login_url="https://jobs.example.com/apply")
    pressed = []
    await auto.tab.page.context.expose_function("signedUp", lambda: pressed.append(1))
    html = by_script("up", form(NAME), "form").replace("window.signups=", "signedUp();window.signups=")
    application, request = await auto.run(html, models=[judging(Walled([
        ("TYPE_TEXT", "Email Address*", "profile_email"), ("CLICK", "Create Account", "none"),
        *FILL]), "none")], **ALL)
    assert (application.status, pressed) == ("cancelled", []), request.reason
    assert request.reason.startswith("Not sent: ")
