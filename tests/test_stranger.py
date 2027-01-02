"""An "Apply" button that sends a POST: pressed by a visitor whom the site cannot know."""

from __future__ import annotations

import re
from contextlib import asynccontextmanager
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

from backend.applier.harness import agent, runner, stranger
from backend.applier.harness.outcome import HarnessBlocked
from backend.config import settings
from backend.scraping import plain_browser
from tests.test_harness_facts import run, short_handoffs  # noqa: F401
from tests.test_harness_one_tab import Posting
from tests.test_harness_runner import browser  # noqa: F401

pytestmark = pytest.mark.asyncio(loop_scope="module")
FILL = ("TYPE_TEXT", "Known", "known")
FORM = "<h1>Candidature</h1><label>Known<input></label><label>Other<input></label>"
# The shape of two systems seen live 2027-01-01. In the first, the job search, the button and
# the press in one click stand in one form. In the second, a link asks a script for the way.
SHARED = """<div><label>Mots clés<input name=k></label><label>Contrat<select name=c><option>Tous
    <option>CDI</select></label><input type=submit name=s value="Lancer ma recherche"></div>"""
POSTS = f"""<h1>Technicien</h1><form method=post action=/offer>{SHARED}
    <input type=submit id=high name=high value="Postuler">
    <input type=submit name=click value="Postuler en un clic"></form>"""
ASKS = """<h1>Technicien</h1><p>Tous les champs sont obligatoires</p>
    <a id=go role=button href="/way?job=1" aria-haspopup=true aria-expanded=false>Postuler</a>
    <a role=button aria-pressed=false href="/keep?job=1">Ajouter à ma sélection</a><div id=zone></div>
    <script>document.getElementById('go').onclick = async e => { e.preventDefault();
        zone.innerHTML = await (await fetch('/way', {method: 'POST'})).text(); }</script>"""


@pytest_asyncio.fixture(loop_scope="module")
async def site(browser, monkeypatch):  # noqa: F811
    """A server that knows the applicant by a cookie, and that would take his application."""
    state = SimpleNamespace(offer=POSTS, way="", leads="/form", form=FORM, posts=[], browsers=0, status=200,
                            pages={"/passes-on": "https://www.linkedin.com/oauth/v2/authorization?x=1"})

    class Employer(BaseHTTPRequestHandler):
        def answer(self, body: str, status: int = 200, to: str = "") -> None:
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            if to:
                self.send_header("Location", to)
            self.end_headers()
            self.wfile.write(("<!doctype html><script>window.sent=0</script>" + body).encode())

        def do_GET(self):
            path = self.path.split("?")[0]
            if path == "/way":
                return self.answer("", 302, "/offer")
            known = self.headers.get("Cookie")
            page = state.pages.get(self.path, {"/offer": state.offer, "/form": state.form}.get(
                path, "<h1>Merci</h1>"))
            if page.startswith(("/", "https:")):  # Signed out, the site shows something else.
                return self.answer(state.offer) if known else self.answer("", 302, page)
            self.answer(page, 200 if known else state.status)

        def do_POST(self):
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
            state.posts.append((self.path, self.headers.get("Cookie"), body))
            if self.path == "/way":
                return self.answer(state.way)
            self.answer("", 303, state.leads)

        def log_message(self, *_):
            pass

    @asynccontextmanager
    async def open_browser(language=None):
        state.browsers += 1
        context = await browser.new_context(locale=language)
        await context.route(re.compile(r"linkedin\.com|login\.example"), lambda route: route.fulfill(
            content_type="text/html", body=FORM))
        yield context
        await context.close()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Employer)
    Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(plain_browser, "open_browser", open_browser)
    monkeypatch.setattr(stranger, "_SETTLE_S", 0)
    monkeypatch.setattr(stranger, "_WAIT_S", 0.1)
    monkeypatch.setattr(agent, "_ENTRY_LOOKS", 2)
    monkeypatch.setattr("backend.applier.harness.accounts.find_account", AsyncMock(return_value=None))
    context = await browser.new_context()
    state.address = f"http://127.0.0.1:{server.server_port}"
    await context.add_cookies([{"name": "me", "value": "ada", "url": state.address}])
    state.page = await context.new_page()
    yield state
    await context.close()
    server.shutdown()


async def apply(site, *steps, at="/offer", model=Posting, public=""):
    await site.page.goto(site.address + at)
    return await run(site.page, models=[model([*steps])], stranger=partial(
        stranger.leads_to, public or site.address + at))


def refused(site, result):
    """The button was left to the owner, and his tab opened nothing."""
    assert "/offer" in site.page.url and result.stop == "submit_point" and not result.typed, result
    assert all(cookie is None for _, cookie, _ in site.posts) and not result.maybe_sent


PRESS = ("CLICK", "Postuler", "none")


async def test_a_button_that_sends_a_post_leads_to_its_form(site):
    result = await apply(site, PRESS, FILL)
    assert site.page.url.endswith("/form") and len(result.typed) == 1, result
    assert not result.maybe_sent and not result.open_questions
    (path, cookie, body), = site.posts
    assert path == "/offer" and cookie is None and "high=Postuler" in body


async def test_a_press_that_leads_to_no_form_stays_refused(site):
    site.leads = "/thanks"
    result = await apply(site, *[PRESS] * 3)
    assert result.stop == "submit_point" and "sending cut off" in result.press_why
    assert [cookie for _, cookie, _ in site.posts] == [None]  # nothing of the applicant left


@pytest.mark.parametrize("way", [
    '<a href="/form">Aller sur le site du partenaire pour postuler</a>',
    '<p>Identifiez-vous</p><a href="/form">Se connecter</a><a href="/help">Aide</a>'])
async def test_a_button_that_asks_for_the_way_leads_to_it(site, way):
    site.offer, site.way = ASKS, way
    result = await apply(site, PRESS, FILL)
    assert site.page.url.endswith("/form") and len(result.typed) == 1, result
    assert [cookie for _, cookie, _ in site.posts] == [None] and not result.maybe_sent


@pytest.mark.parametrize("way", [
    '<a href="mailto:jobs@employer.example">jobs@employer.example</a>',
    '<a href="/form">Postuler</a><a href="/other">Postuler</a>',
    '<a href="http://">Postuler</a>',
    '<a href="https://www.linkedin.com/jobs/view/9">Postuler</a>',
    '<a href="https://login.example/oauth2/authorize?x=1">Se connecter</a>',
    '<a href="/form" hidden>Postuler</a>',
    '<a href="/form">Postuler via LinkedIn</a>',
    '<a href="/passes-on">Se connecter</a>',
    '<a href="/form">Postuler avec mon profil LinkedIn</a>'])
async def test_a_way_that_is_not_clear_is_not_taken(site, way):
    site.offer, site.way = ASKS, way
    result = await apply(site, *[PRESS] * 4)
    assert site.page.url.endswith("/offer") and result.stop == "submit_point"
    assert [cookie for _, cookie, _ in site.posts] == [None]


async def test_the_press_in_one_click_is_made_by_nobody(site):
    result = await apply(site, ("CLICK", "Postuler en un clic", "none"))
    assert result.stop == "submit_point" and not site.posts and not site.browsers


async def test_two_jobs_with_the_same_button_are_not_told_apart(site):
    one = "<h2>{}</h2><form method=post><button name=b>Postuler</button></form>"
    site.offer = one.format("Technicien") + one.format("Directeur")
    result = await apply(site, *[PRESS] * 3)
    assert result.stop == "submit_point" and site.browsers == 1 and not site.posts


async def test_a_button_below_the_screen_is_brought_into_view(site):
    site.offer = POSTS.replace("</h1>", "</h1><p style='height:3000px'>Missions</p>")
    result = await apply(site, ("DONE",), PRESS, FILL)
    assert site.page.url.endswith("/form") and len(result.typed) == 1, result


@pytest.mark.parametrize("below", [
    "<h2>Offres similaires</h2><h3>Directeur</h3><a href='/form'>Postuler</a>",
    "<h2>Ces offres peuvent vous plaire</h2><div>Directeur <a href='/form'>Postuler</a></div>",
    "<h2>Offres similaires</h2><form method=post action=/offer><button>Postuler</button></form>",
    "<form method=post action=/offer><button>Postuler</button></form>" * 3,
    "<a href='/form'>Comment postuler ?</a>"])
async def test_the_button_of_another_job_is_not_brought_into_view(site, below):
    site.offer = f"<h1>Technicien</h1><p style='height:3000px'>Missions</p>{below}"
    with pytest.raises(HarnessBlocked):
        await apply(site, ("DONE",), PRESS, FILL)
    assert site.page.url.endswith("/offer")


async def test_the_part_after_the_hash_can_name_the_job(site):
    site.offer = """<h1 id=t></h1><form method=post action=/offer><input type=hidden name=job id=j>
        <input type=submit name=go value=Postuler></form><script>const job=location.hash.slice(1)||'1';
        t.textContent='Job '+job; j.value=job</script>"""
    await apply(site, PRESS, FILL, at="/offer#7")
    assert [body for _, _, body in site.posts] == ["job=7&go=Postuler"]


async def test_another_job_for_a_visitor_is_not_pressed(site):
    site.pages["/offer?id=5"] = "/offer?id=9"
    refused(site, await apply(site, *[PRESS] * 3, at="/offer?id=5"))
    assert site.browsers == 1 and not site.posts


async def test_another_heading_at_the_same_address_is_not_pressed(site):
    site.offer = POSTS.replace("</h1>", """</h1><script>if (!document.cookie)
        document.querySelector('h1').textContent='Directeur'</script>""")
    refused(site, await apply(site, *[PRESS] * 3))
    assert site.browsers == 1 and not site.posts


async def test_the_address_in_the_tab_is_not_given_away(site):
    """His session added something to the address: the other browser opens the public one."""
    result = await apply(site, *[PRESS] * 3, at="/offer?visit=ada", public=site.address + "/offer")
    refused(site, result)
    assert site.browsers == 1 and not site.posts


async def test_a_site_that_objects_is_not_pressed(site):
    site.status = 403
    refused(site, await apply(site, *[PRESS] * 3))
    assert site.browsers == 1 and not site.posts


@pytest.mark.parametrize("leads", ["https://www.linkedin.com/jobs/view/9", "https://login.example/oauth2/authorize?x=1"])
async def test_an_address_of_another_account_is_not_opened(site, leads):
    site.leads = leads
    refused(site, await apply(site, *[PRESS] * 3))
    assert len(site.posts) == 1


async def test_a_page_that_asks_nothing_new_is_no_form(site):
    """The same newsletter box stands on the job page and on the next one."""
    box = "<p><label>Newsletter<input></label></p>"
    site.offer = f"<h1>Technicien</h1>{box}<form method=post action=/offer><input type=submit name=h value=Postuler></form>"
    site.form = f"<h1>Cette offre n'est plus disponible</h1>{box}"
    refused(site, await apply(site, *[PRESS] * 3))


async def test_a_sign_in_page_is_a_way_on(site):
    site.form = "<h1>Espace candidat</h1><label>Mot de passe<input type=password></label>"
    with pytest.raises(HarnessBlocked):  # The script of the model ends here.
        await apply(site, PRESS)
    assert site.page.url.endswith("/form")


@pytest.mark.parametrize("jobs", [
    "<h1>Nos offres</h1><label>Trier par<select><option>Date<option>Lieu</select></label><a href='/o/2'>Voir</a>",
    "<h1>Nos offres</h1><label>Métier<input></label><label>Lieu<input></label><p>Directeur <a href='/o/2'>Postuler</a></p>"])
async def test_a_list_of_jobs_is_no_form(site, jobs):
    site.form = jobs
    refused(site, await apply(site, *[PRESS] * 3))
    assert len(site.posts) == 1


async def test_a_job_that_a_lower_heading_names_is_compared(site):
    site.offer = POSTS.replace("<h1>Technicien</h1>", """<h1>Nos offres</h1><h2>Technicien</h2><script>
        if (!document.cookie) document.querySelector('h2').textContent='Directeur'</script>""")
    refused(site, await apply(site, *[PRESS] * 3))
    assert site.browsers == 1 and not site.posts


async def test_a_page_without_a_heading_is_not_recognised(site):
    site.offer = POSTS.replace("h1>", "p>")
    refused(site, await apply(site, *[PRESS] * 3))
    assert site.browsers == 1 and not site.posts


async def test_a_notice_that_only_the_other_browser_sees_is_no_other_job(site):
    site.offer = POSTS + """<script>if (!document.cookie)
        document.body.insertAdjacentHTML('beforeend', '<h2>Cookies</h2>')</script>"""
    await apply(site, PRESS, FILL)
    assert site.page.url.endswith("/form")


async def test_a_button_that_nobody_sees_does_not_count(site):
    twin = '<input type=submit id=high name=high value="Postuler" {}>'
    site.offer = POSTS + twin.format("hidden") + twin.format("disabled")
    await apply(site, PRESS, FILL)
    assert site.page.url.endswith("/form")


async def test_two_new_tabs_are_not_told_apart(site):
    site.offer = """<h1>Technicien</h1><form method=post action=/offer onsubmit="event.preventDefault();
        open('/form');open('/form?ad=1')"><input type=submit name=h value=Postuler></form>"""
    await site.page.goto(site.address + "/offer")
    mark = await site.page.locator("[name=h]").evaluate(f"e => JSON.stringify({stranger.MARK})")
    assert not await stranger.leads_to(site.page.url, await stranger.here(site.page), mark)
    assert site.browsers == 1


async def test_an_address_with_a_session_is_opened_by_nobody(site):
    result = await apply(site, *[PRESS] * 3, public=site.address + "/offer?token=1")
    refused(site, result)
    assert not site.browsers


class Thanks(Posting):
    async def complete_json(self, *args, **kwargs):
        answer = await super().complete_json(*args, **kwargs)
        return answer if len(self.pages) == 1 else {
            **answer, "operation": "DONE", "target": "none", "page_kind": "application_received"}


async def test_a_read_that_is_thanked_for_may_have_sent_something(site):
    """Signed out, the address is a form. To the applicant the same address says thanks."""
    site.form = f"{FORM}<script>if (document.cookie) document.body.innerHTML='<h1>Candidature reçue</h1>'</script>"
    with pytest.raises(HarnessBlocked) as stopped:
        await apply(site, PRESS, ("DONE",), model=Thanks)
    assert site.page.url.endswith("/form") and stopped.value.result.maybe_sent


async def test_a_button_is_pressed_for_at_most_two_pages(site):
    site.offer = "<h1>T</h1><form method=post action=/offer><input type=submit name=h value=Postuler></form>"
    asked = []

    async def ask(tab, mark):
        asked.append(tab.address)
        return f"{site.address}/offer?step={len(asked)}"
    await site.page.goto(site.address + "/offer")
    await run(site.page, models=[Posting([PRESS] * 8)], stranger=ask)
    assert len(asked) == 2


async def test_a_button_of_a_script_is_pressed_by_the_other_browser_after_the_guard(site):
    """Nothing in the page says that this button sends a POST: the guard finds it out."""
    site.offer, site.way = ASKS.replace('href="/way?job=1"', ""), '<a href="/form">Postuler</a>'
    result = await apply(site, PRESS, FILL)
    assert site.page.url.endswith("/form") and len(result.typed) == 1, result
    assert [cookie for _, cookie, _ in site.posts] == [None]


@pytest.mark.parametrize("address, shared", [
    ("https://jobs.example/offer_49.aspx?LCID=1036#top", "https://jobs.example/offer_49.aspx?LCID=1036#top"),
    ("https://jobs.example/o?id=7&utm_source=x&li_fat_id=9", "https://jobs.example/o?id=7"),
    ("https://jobs.example/?JobDetail/5&q=%E9t%E9&utm_source=x", "https://jobs.example/?JobDetail/5&q=%E9t%E9"),
    ("https://jobs.example/o?refId=7&businessId=3", "https://jobs.example/o?refId=7&businessId=3"),
    ("https://jobs.example/(S(lit3py55))/offer.aspx", ""),
    ("https://jobs.example/o?ticket=ST-1", ""),
    ("https://jobs.example/o?uid=77", ""),
    ("https://jobs.example/o;jsessionid=12ab?id=7", ""),
    ("https://jobs.example/o?id=7&token=12ab", ""),
    ("https://jobs.example/o?for=ada%40example.com", ""),
    ("https://ada:pw@jobs.example/o", ""),
    ("about:blank", ""),
])
async def test_an_address_that_tells_who_reads_it_is_not_given_away(address, shared):
    assert stranger.shareable(address) == shared


async def test_an_address_that_the_owner_gave_is_not_public():
    db = AsyncMock()
    db.execute.return_value = SimpleNamespace(first=lambda: (None, "https://jobs.example/o"))
    assert await runner._found_by_search(db, 1, "https://jobs.example/o")
    assert not await runner._found_by_search(db, 1, "https://jobs.example/invited/12ab")


@pytest.mark.parametrize("posting", [
    "<a href='https://www.linkedin.com/safety/go?url=https%3A%2F%2Fjobs.example%2Fo%3Fid%3D7'>Apply</a>",
    """<button>Apply on company website</button>
    <script>window.x = {"offsiteApplyUrl":"https://jobs.example/o?id=7"}</script>"""])
async def test_the_posting_names_the_public_address(browser, monkeypatch, posting):  # noqa: F811
    """What the employer's site adds on arrival is not in it."""
    monkeypatch.setitem(settings.__dict__, "SIGNED_IN_SITES", ("linkedin",))
    context, named = await browser.new_context(), []
    page = await context.new_page()

    async def serve(route):
        url = route.request.url
        if url == "https://jobs.example/o?id=7":
            return await route.fulfill(content_type="text/html", body=(
                "<script>history.replaceState(0, '', '/o?id=7&visit=ada')</script><h1>Technicien</h1>"))
        await route.fulfill(content_type="text/html", body=posting)
    await context.route("**/*", serve)
    await page.goto("https://www.linkedin.com/jobs/view/1")
    await runner._follow_offsite_apply(page, None, named.append)
    assert page.url.endswith("visit=ada") and named == ["https://jobs.example/o?id=7"]
    await context.close()


async def test_the_first_path_to_a_menu_never_uses_the_applicant_session(site):
    site.offer = ASKS.replace('Ajouter à ma sélection', '<span>Ajouter cette offre à ma sélection</span>'
                              '<span>Offre ajoutée à ma sélection</span>')
    site.way = '<a href="/form">Aller sur le site du partenaire pour postuler</a>'
    await site.page.goto(site.address + "/offer")
    await runner._follow_offsite_apply(site.page)
    assert site.posts == [] and site.page.url.endswith("/offer")
    result = await run(site.page, models=[Posting([PRESS, FILL])],
                       stranger=partial(stranger.leads_to, site.page.url))
    assert len(result.typed) == 1 and site.page.url.endswith("/form"), result
    assert [cookie for _, cookie, _ in site.posts] == [None] and not result.maybe_sent


@pytest.mark.parametrize("navigate", [False, True])
async def test_a_job_can_load_after_refusing_cookies(site, navigate):
    from tests.test_one_click_fields import BANNER

    late = """<h1>Technicien</h1><p style="height:1400px">Description</p>
        <script>setTimeout(()=>document.body.insertAdjacentHTML('beforeend',
            '<a href="/form">Postuler</a>'), 800)</script>"""
    site.pages["/next"] = late
    after = "location.href='/next'" if navigate else "banner.remove()"
    site.offer = ("<h1>Technicien</h1>" if navigate else late) + BANNER.replace("banner.remove()", after)

    class PostingUntilForm(Posting):
        async def complete_json(self, *args, **kwargs):
            answer = await super().complete_json(*args, **kwargs)
            if len(self.pages) == 2:
                assert any(e["label"] == "Postuler" for e in self.pages[-1]["elements"])
                return {**answer, "page_kind": "job_description"}
            return answer

    result = await apply(site, ("CLICK", "Reject All", "none"), PRESS, FILL, model=PostingUntilForm)
    assert len(result.typed) == 1 and not result.maybe_sent and not site.posts
