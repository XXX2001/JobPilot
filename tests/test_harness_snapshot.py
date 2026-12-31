"""Snapshot and executor contracts against real, offline Chromium pages."""

import asyncio
import json
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import quote

import pytest
import pytest_asyncio
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import async_playwright

from backend.applier.harness.execute import StalePage, act, attach
from backend.applier.harness.snapshot import (
    ADVANCE_PATTERN,
    LABEL_CHARS,
    SUBMIT_PATTERN,
    fresh,
    observe,
)

FIXTURES = Path(__file__).parent / "fixtures" / "harness"
pytestmark = pytest.mark.asyncio(loop_scope="module")


@pytest_asyncio.fixture(scope="module")
async def browser():
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        yield browser
        await browser.close()


async def test_browser_fixture_uses_playwright_default_launch(monkeypatch):
    launch = AsyncMock(return_value=AsyncMock())
    manager = AsyncMock()
    manager.__aenter__.return_value = SimpleNamespace(
        chromium=SimpleNamespace(executable_path="/missing/chromium", launch=launch)
    )
    monkeypatch.setitem(globals(), "async_playwright", lambda: manager)
    fixture = browser.__wrapped__()
    try:
        await anext(fixture)
        launch.assert_awaited_once_with(headless=True)
    finally:
        await fixture.aclose()


@pytest_asyncio.fixture(loop_scope="module")
async def page(browser):
    page = await browser.new_page(viewport={"width": 1120, "height": 780})
    yield page
    await page.close()


@pytest.fixture(scope="module")
def fixture_url():
    server = ThreadingHTTPServer(
        ("127.0.0.1", 0), partial(SimpleHTTPRequestHandler, directory=str(FIXTURES))
    )
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()
    thread.join()


async def load(page, name="greenhouse.html"):
    await page.goto((FIXTURES / name).resolve().as_uri())


def action(snap, kind, label):
    return next(a for a in snap["actions"] if a["kind"] == kind and a["label"] == label)


def linked(words, address):
    """A link that leaves LinkedIn: wrapped, and named "Open <address>" for a reader."""
    wrapped = "https://www.linkedin.com/safety/go/?url=" + quote(address, safe="").replace(
        ".", "%2E") + "&urlhash=ab&isSdui=true"
    return f'<a aria-label="Open {address}" href="{wrapped}" target="_blank">{words}</a>'


def asked(question, *answers, name="q", mark=" *"):
    """A question of LinkedIn's Easy Apply form (structure seen live 2026-12-29, invented words).

    The title stands before the group with the mark. Each answer carries the question as its
    name, has an empty label, and shows its own words beside it.
    """
    rows = "".join(
        f'<div><div><input id="{name}{i}" aria-labelledby="{name}" tabindex="0" type="radio" '
        f'name="radio-{name}"><label for="{name}{i}"></label></div><div><p>{answer}</p></div></div>'
        for i, answer in enumerate(answers))
    return (f'<div><p>{question}{mark}</p><fieldset aria-describedby="error-{name}" '
            f'role="radiogroup"><div><div><div id="{name}">{question}</div>{rows}</div></div>'
            "</fieldset></div>")


TERMS = ("Êtes-vous d'accord avec les<span> </span>" + linked("CGU", "https://example.com/fr/terms")
         + "<span> </span>et la<span> </span>"
         + linked("Politique de confidentialité", "https://example.com/fr/privacy-policy")
         + "<span> </span>de EXAMPLE?")
TERMS_WORDS = "Êtes-vous d'accord avec les CGU et la Politique de confidentialité de EXAMPLE?"


async def test_observe_numbers_controls_like_jev_ultrafast(page):
    await load(page)
    snap = await observe(page)
    field = action(snap, "fill", "First Name")
    opener = action(snap, "click", "Open First Name")
    assert field["id"] == "e1"
    assert opener["id"] == "e2"
    assert field["node"] == opener["node"]
    assert field["frame"] == 0
    assert field["role"] == "textbox"
    assert field["submits"] is False
    assert action(snap, "click", "Submit Application")["submits"] is True
    assert snap["actions"][-1]["id"] == "wait"
    assert "Apply for Software Engineer" in snap["text"]
    assert snap["fingerprint"] == (await observe(page))["fingerprint"]
    assert await fresh(page, snap)


async def test_page_text_over_6000_characters_is_not_cut(page):
    text = "word " * 1500 + "END"
    assert len(text) > 6000
    await page.set_content(f'<p style="font-size:1px;line-height:1">{text}</p>')
    snap = await observe(page)
    assert snap["text"] == text
    assert snap["text_cut"] is False


async def test_hidden_file_input_is_reported_as_upload_not_action(page):
    await load(page)
    snap = await observe(page)
    (upload,) = snap["uploads"]
    assert upload["frame"] == 0
    assert upload["label"] == "Resume / CV"
    assert upload["name"] == "resume"
    assert upload["accept"] == ".pdf,.doc,.docx"
    assert upload["filled"] is False
    assert all(a.get("node") != upload["node"] for a in snap["actions"])
    assert action(snap, "click", "Attach")["submits"] is False


async def test_iframe_fields_get_frame_index_and_unique_ids(page, fixture_url):
    await page.goto(f"{fixture_url}/iframe_host.html")
    snap = await observe(page)
    assert action(snap, "fill", "First Name")["frame"] == 1
    assert action(snap, "fill", "Search jobs")["frame"] == 0
    assert len({a["id"] for a in snap["actions"]}) == len(snap["actions"])
    assert len(snap["frames"]) == 2
    assert snap["uploads"][0]["frame"] == 1
    assert "Embedded application form" in snap["text"]
    await page.frames[1].locator("#first_name").fill("Changed")
    assert not await fresh(page, snap)
    assert (await observe(page))["fingerprint"] != snap["fingerprint"]


async def test_shadow_root_fields_are_observed(page):
    await load(page, "shadow.html")
    snap = await observe(page)
    field = action(snap, "fill", "First Name")
    assert "Shadow application form" in snap["text"]
    assert snap["uploads"][0]["name"] == "resume"
    await act(page, snap, field, "Ada")
    assert await page.locator("#first_name").input_value() == "Ada"
    snap = await observe(page)
    await act(page, snap, action(snap, "click", "Check details"))
    assert await page.get_by_role("button", name="Checked").count() == 1


async def test_select_offers_at_most_60_options_keeping_current(page):
    await page.set_content('<label>Country <select id="country"></select></label>')
    await page.locator("select").evaluate("""select => {
        for (let i = 0; i < 90; i++) select.add(new Option(`Country ${i}`, `code-${i}`));
        select.value = 'code-89';
    }""")
    snap = await observe(page)
    options = [a for a in snap["actions"] if a["kind"] == "select"]
    assert len(options) == 60
    assert [a["value"] for a in options] == [f"code-{i}" for i in range(60)]
    assert all(a["current_value"] == "Country 89" for a in options)
    assert all("selected" not in a for a in options)


async def test_select_long_question_keeps_yes_no_option_labels(page):
    question = "Question " + "x" * 111
    assert len(question) == 120
    await page.set_content(f"""<label>{question}<select>
        <option selected>Choose</option><option>Yes</option><option>No</option>
        </select></label>""")
    snap = await observe(page)
    for option in ("Yes", "No"):
        offered = next(a for a in snap["actions"] if a.get("value") == option)
        assert offered["label"] == question[: LABEL_CHARS - 3 - len(option)] + " → " + option
        assert len(offered["label"]) == LABEL_CHARS


async def test_select_labels_collapse_whitespace_and_clip_options_separately(page):
    option = "A long option " * 12
    await page.set_content(f"""<label>Work\n  location<select style="width:200px">
        <option selected>Choose</option><option value="long">{option}</option>
        <option value="remote">Fully\n   remote</option></select></label>""")
    snap = await observe(page)
    long = next(a for a in snap["actions"] if a.get("value") == "long")
    assert long["label"] == " → " + option.strip()[: LABEL_CHARS - 3]
    assert len(long["label"]) == LABEL_CHARS
    assert action(snap, "select", "Work location → Fully remote")


@pytest.mark.parametrize("multiple", [False, True])
async def test_select_only_offers_unselected_enabled_options(page, multiple):
    await page.set_content(f"""<label>Country <select {"multiple" if multiple else ""}>
        <option value="current" selected>Current</option>
        <option value="disabled" disabled>Disabled</option>
        <optgroup label="Unavailable" disabled><option value="group">Group</option></optgroup>
        <option value="enabled">Enabled</option></select></label>""")
    if multiple:
        await page.locator('[value="disabled"]').evaluate("e => e.selected = true")
    options = [a for a in (await observe(page))["actions"] if a["kind"] == "select"]
    assert [a["value"] for a in options] == ["enabled"]
    assert options[0]["current_value"] == ("Current, Disabled" if multiple else "Current")
    assert "selected" not in options[0]


@pytest.mark.parametrize("nested,spacer", [(False, 1500), (True, 1500), (True, 650)])
async def test_iframe_field_only_offered_inside_top_viewport(page, fixture_url, nested, spacer):
    source = "iframe_host.html" if nested else "iframe_form.html"
    await page.set_content(f"""<div style="height:{spacer}px">Top of page</div>
        <iframe src="{fixture_url}/{source}" style="width:900px;height:650px"></iframe>""")
    snap = await observe(page)
    assert not any(a["label"] in {"First Name", "Open First Name"} for a in snap["actions"])
    assert len(snap["uploads"]) == 1
    assert snap["uploads"][0]["frame"] == (2 if nested else 1)
    await page.locator("iframe").scroll_into_view_if_needed()
    snap = await observe(page)
    field = action(snap, "fill", "First Name")
    await act(page, snap, field, "Ada")
    assert await page.frames[field["frame"]].locator("#first_name").input_value() == "Ada"


async def test_slotted_light_dom_is_in_text_and_accessible_names(page):
    await page.set_content("""<my-card><span>Slotted text here</span>
        <button type="button">Slotted btn</button></my-card>
        <my-button><span>Check details</span></my-button>
        <my-button></my-button>
        <script>
        customElements.define('my-card', class extends HTMLElement {
            constructor() { super(); this.attachShadow({mode:'open'}).innerHTML =
                'Shadow prefix<b>Shadow head</b><slot>Unused card fallback</slot>'; }
        });
        customElements.define('my-button', class extends HTMLElement {
            constructor() { super(); this.attachShadow({mode:'open'}).innerHTML =
                '<button type="button"><slot>Fallback button</slot></button>'; }
        });
        </script>""")
    snap = await observe(page)
    for text in (
        "Shadow prefix",
        "Shadow head",
        "Slotted text here",
        "Slotted btn",
        "Check details",
    ):
        assert snap["text"].count(text) == 1
    assert "Unused card fallback" not in snap["text"]
    assert snap["text"].count("Fallback button") == 1
    assert action(snap, "click", "Slotted btn")
    assert action(snap, "click", "Check details")
    assert action(snap, "click", "Fallback button")


async def test_observe_retries_navigation_before_body_is_available(page, fixture_url):
    script_requested, release_script = asyncio.Event(), asyncio.Event()

    async def delayed_script(route):
        script_requested.set()
        await release_script.wait()
        await route.fulfill(body="", content_type="text/javascript")

    await page.route("**/delay.js", delayed_script)
    await page.route(
        "**/navigation.html",
        lambda route: route.fulfill(
            body='<html><head><script src="/delay.js"></script></head>'
            "<body><label>New page <input></label></body></html>",
            content_type="text/html",
        ),
    )
    await page.goto(f"{fixture_url}/navigation.html", wait_until="commit")
    await asyncio.wait_for(script_requested.wait(), timeout=2)
    assert await page.evaluate("document.body === null")
    release = asyncio.get_running_loop().call_later(0.05, release_script.set)
    try:
        snap = await observe(page)
        assert action(snap, "fill", "New page")
        assert snap["frames"][0] is not None
    finally:
        release.cancel()
        release_script.set()
        await page.wait_for_load_state()


async def test_observe_retries_destroyed_execution_context(page, monkeypatch):
    await load(page)
    evaluate = page.main_frame.evaluate
    reads = 0

    async def interrupted(*args):
        nonlocal reads
        reads += 1
        if reads < 3:
            raise PlaywrightError(
                "Execution context was destroyed, most likely because of a navigation"
            )
        return await evaluate(*args)

    monkeypatch.setattr(page.main_frame, "evaluate", interrupted)
    snap = await observe(page)
    assert action(snap, "fill", "First Name")
    assert reads == 3


@pytest.mark.parametrize("unavailable", [None, PlaywrightError("Execution context was destroyed")])
async def test_observe_raises_stale_after_ten_unavailable_main_reads(
    page, monkeypatch, unavailable
):
    evaluate = AsyncMock(return_value=None, side_effect=unavailable)
    sleep = AsyncMock()
    monkeypatch.setattr(page.main_frame, "evaluate", evaluate)
    monkeypatch.setattr(asyncio, "sleep", sleep)
    with pytest.raises(StalePage):
        await observe(page)
    assert evaluate.await_count == 10
    assert sleep.await_count == 9
    assert all(call.args == (0.02,) for call in sleep.await_args_list)


async def test_act_fill_replaces_value(page):
    await load(page)
    await page.locator("#first_name").fill("Old name")
    snap = await observe(page)
    await act(page, snap, action(snap, "fill", "First Name"), "Ada")
    assert await page.locator("#first_name").input_value() == "Ada"


async def test_act_select_by_value(page):
    await load(page)
    await page.locator("select").evaluate("""select => {
        window.changes = [];
        for (const type of ['input', 'change']) {
            select.addEventListener(type, () => window.changes.push(type));
        }
    }""")
    snap = await observe(page)
    await act(page, snap, action(snap, "select", "Work location → Remote"))
    assert await page.locator("select").input_value() == "remote"
    assert await page.evaluate("window.changes") == ["input", "change"]


async def test_act_click_in_iframe(page, fixture_url):
    await page.goto(f"{fixture_url}/iframe_host.html")
    snap = await observe(page)
    await act(page, snap, action(snap, "click", "Check details"))
    assert await page.frames[1].locator("#status").inner_text() == "Checked"


async def test_act_raises_stale_when_node_replaced(page):
    await load(page)
    snap = await observe(page)
    field = action(snap, "fill", "First Name")
    await page.evaluate("window.replaceFirstName()")
    with pytest.raises(StalePage):
        await act(page, snap, field, "Must not be typed")
    assert await page.locator("#first_name").input_value() == ""
    assert action(await observe(page), "fill", "First Name")["node"] != field["node"]


async def test_attach_sets_hidden_input_files(page, tmp_path):
    await load(page)
    cv = tmp_path / "cv.pdf"
    cv.write_bytes(b"%PDF-1.4 fixture")
    snap = await observe(page)
    await attach(page, snap, snap["uploads"][0], cv)
    assert await page.locator("#resume").evaluate("e => e.files[0].name") == "cv.pdf"
    updated = await observe(page)
    assert updated["uploads"][0]["filled"] is True
    assert updated["fingerprint"] != snap["fingerprint"]


async def test_password_inputs_never_observed(page):
    await load(page, "login.html")
    await page.locator("#password").fill("secret-password")
    snap = await observe(page)
    assert [a["label"] for a in snap["actions"] if a["kind"] == "fill"] == ["Email"]
    assert "secret-password" not in str(snap)
    assert "fixture-token" not in str(snap)


async def test_submit_metadata_covers_advance_buttons_and_non_form_controls(page):
    await page.set_content("""<form><button>Next</button>
        <button type="submit">Continue</button></form>
        <div role="button">Submit application</div><a href="#send">Send application</a>
        <button type="button">Attach</button>""")
    snap = await observe(page)
    for label in ("Next", "Continue", "Submit application", "Send application"):
        assert action(snap, "click", label)["submits"] is True
    assert action(snap, "click", "Attach")["submits"] is False
    assert ADVANCE_PATTERN.search("Étape suivante")
    assert SUBMIT_PATTERN.search("Valider ma candidature")


@pytest.mark.parametrize(
    "control",
    [
        '<input type="submit" value="Go">',
        '<input type="image" alt="Go" style="width:80px;height:30px">',
        "<button>Go</button>",
        '<button type="bogus">Go</button>',
        '<button type="">Go</button>',
    ],
)
async def test_submit_metadata_uses_normalized_control_type(page, control):
    await page.set_content(f"<form>{control}</form>")
    assert action(await observe(page), "click", "Go")["submits"] is True


@pytest.mark.parametrize("input_type", ["submit", "image"])
async def test_submit_inputs_are_flagged_without_form_or_submit_label(page, input_type):
    await page.set_content(
        f'<input type="{input_type}" value="Go" alt="Go" style="width:80px;height:30px">'
    )
    assert action(await observe(page), "click", "Go")["submits"] is True


async def test_submit_button_requires_associated_form(page):
    await page.set_content('<button type="submit">Go</button>')
    assert action(await observe(page), "click", "Go")["submits"] is False
    await page.set_content(
        '<form id="application"></form><button type="bogus" form="application">Go</button>'
    )
    assert action(await observe(page), "click", "Go")["submits"] is True


async def test_fresh_uses_scoped_click_guards_and_full_fill_state(page):
    await page.set_content("""<p id="news">Unrelated news</p><form>
        <label>Name <input></label><button type="button">Check</button></form>""")
    snap = await observe(page)
    await page.locator("#news").evaluate("e => e.textContent = 'Updated news'")
    assert await fresh(page, snap, action(snap, "click", "Check"))
    assert not await fresh(page, snap, action(snap, "fill", "Name"))
    await page.locator("button").evaluate("e => e.textContent = 'Send application'")
    assert not await fresh(page, snap, action(snap, "click", "Check"))


async def test_act_rejects_covered_target(page):
    await load(page, "cookie.html")
    await page.locator("a").evaluate("""e => {
        const scope=document.createElement('article'); e.before(scope); scope.append(e);
    }""")
    await page.locator('[role=dialog]').evaluate("e => e.style.display='none'")
    snap = await observe(page)
    target = action(snap, "click", "View application")
    await page.locator('[role=dialog]').evaluate("e => e.style.display='block'")
    assert await fresh(page, snap, target)
    with pytest.raises(StalePage):
        await act(page, snap, target)
    assert page.url.endswith("cookie.html")


async def test_act_rejects_replaced_frame(page, fixture_url):
    await page.goto(f"{fixture_url}/iframe_host.html")
    snap = await observe(page)
    await page.locator("iframe").evaluate("e => e.replaceWith(e.cloneNode(true))")
    await page.frame_locator("iframe").locator("#first_name").wait_for()
    with pytest.raises(StalePage):
        await act(page, snap, action(snap, "fill", "First Name"), "Wrong frame")
    assert await page.frame_locator("iframe").locator("#first_name").input_value() == ""


async def test_attach_rejects_replaced_upload(page, tmp_path):
    await load(page)
    snap = await observe(page)
    await page.locator("#resume").evaluate("e => e.replaceWith(e.cloneNode(true))")
    cv = tmp_path / "cv.pdf"
    cv.write_bytes(b"%PDF-1.4 fixture")
    with pytest.raises(StalePage):
        await attach(page, snap, snap["uploads"][0], cv)
    assert await page.locator("#resume").evaluate("e => e.files.length") == 0


async def test_act_waits_for_combobox_options(page):
    await load(page, "aria_dropdown.html")
    snap = await observe(page)
    await act(page, snap, action(snap, "fill", "City"), "Par")
    snap = await observe(page)
    await act(page, snap, action(snap, "click", "Paris"))
    assert await page.locator("#city").input_value() == "Paris"


async def test_observe_limits_labels_and_actions_across_frames(page, fixture_url):
    await page.goto(f"{fixture_url}/iframe_host.html")
    await page.locator("iframe").evaluate(
        "e => e.style='position:fixed;left:560px;top:0;width:550px;height:760px'"
    )
    for frame in page.frames:
        await frame.evaluate("""() => {
            for (let i = 0; i < 140; i++) {
                const button = document.createElement('button');
                button.textContent = 'Long label '.repeat(20);
                button.style = `position:fixed;top:${Math.floor(i/10)*30}px;`
                    + `left:${i%10*50}px;width:48px;height:28px;overflow:hidden`;
                document.body.append(button);
            }
        }""")
    snap = await observe(page)
    controls = [a for a in snap["actions"] if "node" in a]
    assert len(controls) == 250
    assert all(len(a["label"]) <= 100 for a in controls)


async def test_act_rejects_unobserved_action(page):
    await load(page)
    snap = await observe(page)
    forged = {**action(snap, "fill", "First Name"), "node": 999999}
    with pytest.raises(StalePage):
        await act(page, snap, forged, "Wrong target")
    assert await page.locator("#first_name").input_value() == ""


async def test_act_scroll_and_wait(page):
    await page.set_content('<p>Application</p><div style="height:2000px"></div>')
    snap = await observe(page)
    await act(page, snap, action(snap, "scroll", "Scroll down"))
    assert await page.evaluate("scrollY") > 0
    snap = await observe(page)
    await act(page, snap, action(snap, "wait", "Wait for the page to update"))
    assert await fresh(page, snap)


async def test_act_rejects_parent_overlay_at_iframe_target(page, fixture_url):
    await page.goto(f"{fixture_url}/iframe_host.html")
    snap = await observe(page)
    target = action(snap, "click", "Check details")
    box = await page.frames[1].locator("#check").bounding_box()
    await page.evaluate(
        """box => {
        const cover = document.createElement('div');
        cover.style = `position:fixed;left:${box.x}px;top:${box.y}px;`
            + `width:${box.width}px;height:${box.height}px;background:white;z-index:10`;
        cover.onclick = () => window.coverClicked = true;
        document.body.append(cover);
    }""",
        box,
    )
    assert await fresh(page, snap, target)
    with pytest.raises(StalePage):
        await act(page, snap, target)
    assert not await page.evaluate("window.coverClicked")


async def test_act_rejects_field_replaced_during_select_all(page):
    await load(page)
    await page.locator("#first_name").evaluate("""field => {
        field.value = 'Old';
        document.addEventListener('selectionchange', () => {
            if (!field.isConnected || field.selectionEnd === field.selectionStart) return;
            const replacement = field.cloneNode(true);
            field.replaceWith(replacement);
            replacement.focus();
        });
    }""")
    snap = await observe(page)
    with pytest.raises(StalePage):
        await act(page, snap, action(snap, "fill", "First Name"), "Wrong node")
    assert await page.locator("#first_name").input_value() == "Old"


async def test_act_scrolls_embedded_form(page, fixture_url):
    await page.goto(f"{fixture_url}/iframe_host.html")
    await page.frames[1].evaluate("document.body.style.height = '2000px'")
    snap = await observe(page)
    scroll = action(snap, "scroll", "Scroll down")
    assert scroll["frame"] == 1
    await act(page, snap, scroll)
    assert await page.frames[1].evaluate("scrollY") > 0


async def test_nested_scroll_clips_controls_and_changes_freshness(page):
    await page.set_content('''<style>body{overflow:hidden}</style>
        <div id="panel" style="height:200px;width:400px;overflow:auto;border:10px solid">
        <input aria-label="Email"><div style="height:300px"></div>
        <input aria-label="LinkedIn" required><button>Submit</button></div>''')
    snap = await observe(page)
    assert not any(a["label"] in {"LinkedIn", "Submit"} for a in snap["actions"])
    scroll = action(snap, "scroll", "Scroll down")
    assert scroll["delta"] == 140 and scroll["node"] and scroll["points"]
    await page.locator("#panel").evaluate("e => e.scrollTop=10")
    assert not await fresh(page, snap)
    assert not await fresh(page, snap, action(snap, "click", "Open Email"))
    assert snap["fingerprint"] != (await observe(page))["fingerprint"]
    snap = await observe(page)
    assert await act(page, snap, action(snap, "scroll", "Scroll down")) is True
    assert await page.locator("#panel").evaluate("e => e.scrollTop") > 10
    snap = await observe(page)
    assert await act(page, snap, action(snap, "scroll", "Scroll up")) is True


@pytest.mark.parametrize("nested", [False, True])
async def test_scroll_avoids_text_only_scroller_at_centre(page, nested):
    content = '''<div id="inner" style="position:absolute;top:50px;left:100px;
        width:200px;height:120px;overflow:auto"><div style="height:1500px">Text</div></div>
        <div style="height:1200px"></div><input aria-label="Email">'''
    if nested:
        markup = (
            '<style>body{overflow:hidden}</style><div id="panel" '
            'style="position:relative;width:400px;height:200px;overflow:auto">' + content + '</div>'
        )
    else:
        markup = content.replace("top:50px;left:100px", "top:300px;left:460px")
    await page.set_content(markup)
    snap = await observe(page)
    scroll = action(snap, "scroll", "Scroll down")
    assert bool(scroll.get("node")) is nested
    assert await act(page, snap, scroll) is True
    assert await page.locator("#inner").evaluate("e => e.scrollTop") == 0
    assert await page.evaluate("document.querySelector('#panel')?.scrollTop ?? scrollY") > 0


async def test_covered_panel_is_not_offered(page):
    await page.set_content('''<style>body{overflow:hidden}</style>
        <div style="height:200px;overflow:auto"><div style="height:1000px"></div><input></div>
        <div role="dialog" style="position:fixed;inset:0;background:white;z-index:10">
        Review</div>''')
    assert not any(a["kind"] == "scroll" for a in (await observe(page))["actions"])


@pytest.mark.parametrize("lock", ["body{overflow:hidden}", "html{overflow:clip}"])
async def test_locked_viewport_without_panel_has_no_scroll(page, lock):
    await page.set_content(f'<style>{lock}</style><div style="height:2000px"></div><input>')
    assert not any(a["kind"] == "scroll" for a in (await observe(page))["actions"])


async def test_text_only_and_horizontal_scrolling_do_not_stale_clicks(page):
    await page.set_content('''<button>Check</button>
        <div id="carousel" style="width:200px;height:100px;overflow:auto">
        <div style="width:1000px;height:1000px">Text</div></div>
        <div id="panel" style="width:200px;height:100px;overflow:auto">
        <input style="width:1000px"></div>''')
    snap = await observe(page)
    await page.evaluate("""() => {
        document.querySelector('#carousel').scrollTop=10;
        document.querySelector('#panel').scrollLeft=10;
    }""")
    assert await fresh(page, snap, action(snap, "click", "Check"))
    assert snap["frames"][0]["page_key"] == (await observe(page))["frames"][0]["page_key"]


@pytest.mark.parametrize("position,container,offered", [
    ("fixed", "", True), ("absolute", "", True),
    ("absolute", "position:relative;", False),
    ("fixed", "transform:translateX(0);", False),
    ("fixed", "perspective:500px;", False), ("fixed", "filter:blur(0);", False),
])
async def test_scroll_clipping_respects_containing_blocks(page, position, container, offered):
    await page.set_content(f'''<div style="height:100px;overflow:auto;{container}">
        <input aria-label="Email" style="position:{position};top:300px;left:20px">
        <div style="height:1000px"></div></div>''')
    snap = await observe(page)
    assert any(a["label"] == "Email" for a in snap["actions"]) is offered
    if offered:
        await act(page, snap, action(snap, "fill", "Email"), "candidate@example.com")
        assert await page.locator("input").input_value() == "candidate@example.com"


async def test_deepest_panel_precedes_outer_and_document_scroll(page):
    await page.set_content('''<div id="outer" style="height:500px;overflow:auto">
        <div id="inner" style="height:150px;overflow:auto">
        <div style="height:1000px"></div><input></div>
        <div style="height:1000px"></div><input></div><div style="height:1000px"></div>''')
    snap = await observe(page)
    scroll = action(snap, "scroll", "Scroll down")
    assert await page.evaluate(
        "node => window.__jobpilotHarness.nodes.get(node).id", scroll["node"]
    ) == "inner"
    assert await act(page, snap, scroll) is True
    assert await page.locator("#outer").evaluate("e => e.scrollTop") == 0
    assert await page.evaluate("scrollY") == 0


async def test_nested_scroll_points_can_reach_partly_clipped_iframe(page):
    await page.set_content('''<style>body{overflow:hidden}</style>
        <div id="outer" style="height:100px;width:500px;overflow:auto">
        <iframe style="width:450px;height:500px"></iframe></div>''')
    frame = page.frames[1]
    await frame.set_content('''<div id="panel" style="height:480px;width:400px;overflow:auto">
        <div style="height:1200px"></div><input aria-label="Email"></div>''')
    await page.locator("#outer").evaluate("e => e.scrollTop=e.scrollHeight")
    snap = await observe(page)
    box = await page.locator("iframe").bounding_box()
    assert box["y"] + box["height"] / 2 < 0
    scroll = action(snap, "scroll", "Scroll down")
    assert scroll["frame"] == 1 and scroll["node"] and scroll["points"]
    assert await act(page, snap, scroll) is True
    assert await frame.locator("#panel").evaluate("e => e.scrollTop") > 0


@pytest.mark.parametrize("cancel_wheel", [False, True])
async def test_scroll_fallback_and_no_movement_result(page, monkeypatch, cancel_wheel):
    await page.set_content('''<style>body{overflow:hidden}</style>
        <div id="panel" style="height:200px;width:400px;overflow:auto">
        <div style="height:800px"></div><input></div>''')
    if cancel_wheel:
        await page.evaluate(
            "document.addEventListener('wheel', e => e.preventDefault(), {passive:false})"
        )
    else:
        monkeypatch.setattr(page.mouse, "wheel", AsyncMock())
    snap = await observe(page)
    assert await act(page, snap, action(snap, "scroll", "Scroll down")) is True
    await page.locator("#panel").evaluate("e => e.scrollBy=()=>{}")
    monkeypatch.setattr(page.mouse, "wheel", AsyncMock())
    snap = await observe(page)
    assert await act(page, snap, action(snap, "scroll", "Scroll down")) is False


@pytest.mark.parametrize(
    "control", ["<input disabled>", '<input type="file">', "<iframe></iframe>"]
)
async def test_nested_scroll_includes_disabled_upload_and_frame_controls(page, control):
    await page.set_content(
        '<style>body{overflow:hidden}</style><div style="height:200px;overflow:auto">'
        '<div style="height:300px"></div>' + control + '</div>'
    )
    assert action(await observe(page), "scroll", "Scroll down")["node"]


@pytest.mark.parametrize(("tag", "offered"), [("div", False), ("form", True)])
async def test_link_list_scrolls_only_inside_a_form(page, tag, offered):
    """A list of similar jobs must not use up the scrolls that finish the form."""
    await page.set_content(
        f'<style>body{{overflow:hidden}}</style><{tag} style="height:200px;overflow:auto">'
        f'<div style="height:300px"></div><a href="#next">Next</a></{tag}>'
    )
    scrolls = [a for a in (await observe(page))["actions"] if a["kind"] == "scroll"]
    assert bool(scrolls) is offered


async def test_scroll_falls_back_when_inner_scroller_covers_every_point(page, monkeypatch):
    await page.set_content('''<style>body{overflow:hidden;margin:0}</style>
        <div id="panel" style="height:200px;width:400px;overflow:auto">
        <div id="inner" style="height:200px;overflow:auto">
        <div style="height:1000px">Text</div></div>
        <div style="height:600px"></div><input></div>''')
    wheel = AsyncMock()
    monkeypatch.setattr(page.mouse, "wheel", wheel)
    snap = await observe(page)
    assert await act(page, snap, action(snap, "scroll", "Scroll down")) is True
    wheel.assert_not_awaited()
    assert await page.locator("#inner").evaluate("e => e.scrollTop") == 0
    assert await page.locator("#panel").evaluate("e => e.scrollTop") == 140


async def test_iframe_controls_are_clipped_by_host_scroller(page):
    await page.set_content('''<style>body{overflow:hidden}</style>
        <div id="panel" style="height:100px;overflow:auto">
        <iframe style="height:500px;width:400px"></iframe></div>''')
    await page.frames[1].set_content(
        '<div style="height:300px"></div><input aria-label="Email">'
    )
    snap = await observe(page)
    assert not any(a["label"] == "Email" for a in snap["actions"])
    await page.locator("#panel").evaluate("e => e.scrollTop=280")
    snap = await observe(page)
    await act(page, snap, action(snap, "fill", "Email"), "candidate@example.com")
    assert await page.frames[1].locator("input").input_value() == "candidate@example.com"


async def test_removed_scroll_target_is_stale(page):
    await page.set_content('''<div id="panel" style="height:200px;overflow:auto">
        <div style="height:1000px"></div><input></div>''')
    snap = await observe(page)
    await page.locator("#panel").evaluate("e => e.remove()")
    with pytest.raises(StalePage):
        await act(page, snap, action(snap, "scroll", "Scroll down"))


@pytest.mark.parametrize("markup", [
    '<my-app style="overflow:auto">{form}</my-app>',
    '<div style="display:contents;overflow:auto">{form}</div>',
    '<table><tbody style="overflow:auto"><tr><td>{form}</td></tr></tbody></table>',
])
async def test_overflow_without_a_scrollable_box_hides_nothing(page, markup):
    form = '<form><input aria-label="Email"><button>Submit</button></form>'
    await page.set_content(markup.replace("{form}", form))
    labels = {a["label"] for a in (await observe(page))["actions"]}
    assert {"Email", "Submit"} <= labels


@pytest.mark.parametrize("kind", ["dialog", "popover"])
@pytest.mark.parametrize("own_scroll", [False, True])
async def test_top_layer_is_not_clipped_by_its_ancestors(page, kind, own_scroll):
    tag = "<dialog id=top" if kind == "dialog" else "<div id=top popover"
    end = "</dialog>" if kind == "dialog" else "</div>"
    style = ' style="height:200px;width:400px;overflow:auto"' if own_scroll else ""
    await page.set_content(
        '<style>body{overflow:hidden}</style>'
        '<main style="transform:translateX(0);overflow:auto;height:60px">'
        f'<div style="height:900px"></div>{tag}{style}><form><input aria-label="Email">'
        f'<div style="height:{500 if own_scroll else 5}px"></div>'
        f'<button>Submit</button></form>{end}</main>'
    )
    show = "showModal" if kind == "dialog" else "showPopover"
    await page.evaluate(f"document.querySelector('#top').{show}()")
    snap = await observe(page)
    labels = {a["label"] for a in snap["actions"]}
    assert "Email" in labels
    assert ("Submit" in labels) is not own_scroll
    if own_scroll:
        scroll = action(snap, "scroll", "Scroll down")
        assert await act(page, snap, scroll) is True
        assert await page.locator("#top").evaluate("e => e.scrollTop") > 0
        assert await page.locator("main").evaluate("e => e.scrollTop") == 0


@pytest.mark.parametrize("layout", ["panel", "document", "frame"])
async def test_scroll_keeps_a_focused_number(page, layout):
    field = '<input type="number" aria-label="Years" style="width:100%;height:190px">'
    rest = '<div style="height:1500px"></div><input aria-label="Email">'
    frame = page.main_frame
    if layout == "panel":
        await page.set_content(
            '<style>body{overflow:hidden}</style>'
            f'<div id="panel" style="height:200px;overflow:auto">{field}{rest}</div>'
        )
    elif layout == "document":
        await page.set_content(field.replace("190px", "700px") + rest)
    else:
        await page.set_content(
            f'<iframe style="width:100%;height:700px"></iframe>{rest}'
        )
        frame = page.frames[1]
        await frame.set_content(field.replace("190px", "600px"))
    # Recent Chrome always steps the number; older builds only do so with a wheel listener.
    await frame.locator("input[type=number]").evaluate("e => e.addEventListener('wheel', () => {})")
    snap = await observe(page)
    await act(page, snap, action(snap, "fill", "Years"), "5")
    snap = await observe(page)
    assert await act(page, snap, action(snap, "scroll", "Scroll down")) is True
    assert await frame.locator("input[type=number]").input_value() == "5"


async def test_form_panel_in_a_frame_precedes_a_button_panel(page):
    await page.set_content('<style>body{overflow:hidden}</style>'
        '<div style="height:100px;overflow:auto">' + "<button>Similar job</button><br>" * 60 +
        '</div><iframe style="width:500px;height:400px"></iframe>')
    await page.frames[1].set_content('''<div style="height:200px;overflow:auto">
        <div style="height:900px"></div><input aria-label="Email"></div>''')
    assert action(await observe(page), "scroll", "Scroll down")["frame"] == 1


@pytest.mark.parametrize("style", [
    "opacity:0", "display:none", "width:0;height:0;margin:0;padding:0;border:0",
    "position:absolute;clip-path:inset(100%)",
])
async def test_transparent_radio_is_listed(page, style):
    await load(page, "styled_radios.html")
    await page.locator("input").evaluate_all(
        "(es, style) => es.forEach(e => e.style=style)", style
    )
    yes = action(await observe(page), "click", "Yes")
    assert yes["role"] == "radio" and yes["checked"] == "false"
    assert yes["box"][2] > 0 and "point" not in yes


async def test_radio_covered_by_its_label_is_clicked(page):
    await page.set_content('''<input id="yes" type="radio"
        style="position:absolute;top:20px;left:20px">
        <label for="yes" style="position:absolute;top:10px;left:10px;padding:30px;
        background:white">Yes</label>''')
    snap = await observe(page)
    await act(page, snap, action(snap, "click", "Yes"))
    assert await page.locator("input").is_checked()


async def test_group_question_is_separate(page):
    await load(page, "styled_radios.html")
    snap = await observe(page)
    for label in ("Yes", "No"):
        choice = action(snap, "click", label)
        assert choice["question"] == "Authorised to work?"
        assert choice["full_label"] == label


async def test_button_dropdown_value(page):
    await load(page, "button_dropdown.html")
    snap = await observe(page)
    assert action(snap, "click", "Country")["value"] == "France"
    assert action(snap, "click", "City")["value"] == "Paris"
    assert action(snap, "click", "Check")["value"] == "continue"


@pytest.mark.parametrize("depth", [0, 1, 2])
async def test_fields_behind_banner_are_not_offered(page, depth):
    await load(page, "banner_over_form.html")
    frame = page.main_frame
    if depth:
        await page.locator("form").evaluate("e => e.remove()")
        for _ in range(depth):
            await frame.evaluate("""() => {
                const host=document.createElement('iframe');
                host.style='width:600px;height:400px'; document.body.prepend(host);
            }""")
            frame = frame.child_frames[0]
        await frame.set_content('<form><label>Email<input required></label></form>')
    snap = await observe(page)
    assert not any(a["kind"] == "fill" for a in snap["actions"])
    assert any(c["label"] == "Email" and c["required"] and c["frame"] == depth
               for c in snap["covered"])
    await page.locator("#banner").evaluate("e => e.remove()")
    assert action(await observe(page), "fill", "Email")["frame"] == depth


async def test_country_after_sixty_options_is_found(page):
    await load(page, "long_select.html")
    plain = await observe(page)
    assert len([a for a in plain["actions"] if a["kind"] == "select"]) == 60
    snap = await observe(page, values=("cote d'ivoire", "Côte d’Ivoire"))
    options = [a for a in snap["actions"] if a["kind"] == "select"]
    assert len(options) == 61 and options[-1]["value"] == "ci"
    assert options[-1]["options_total"] == 82
    assert snap["frames"][0]["marker"] == plain["frames"][0]["marker"]
    assert await fresh(page, snap)
    await act(page, snap, options[-1])
    assert await page.locator("select").input_value() == "ci"


@pytest.mark.parametrize("custom", [False, True])
async def test_label_link_is_not_clicked(page, custom):
    content = '<a href="#terms" onclick="window.linkClicks++">Terms</a> agreed'
    markup = (f'<div role="checkbox" aria-checked="false" aria-label="Agree" '
              f'onclick="this.setAttribute(\'aria-checked\',\'true\')">{content}</div>')
    if not custom:
        markup = f'<label><input type="checkbox" style="display:none">{content}</label>'
    await page.set_content('<style>label, [role=checkbox]{display:block;width:300px;'
                           'padding:20px}a{display:inline-block;width:240px}</style>' + markup)
    await page.evaluate("window.linkClicks=0")
    snap = await observe(page)
    target = next(a for a in snap["actions"] if a.get("role") == "checkbox")
    await act(page, snap, target)
    assert await page.evaluate("window.linkClicks") == 0
    if custom:
        assert await page.locator('[role=checkbox]').get_attribute("aria-checked") == "true"
    else:
        assert await page.locator("input").is_checked()


@pytest.mark.parametrize("options,value,expected", [
    (["France"], "France", 0), (["France"], "france", 0),
    (["Côte d’Ivoire"], "cote d'ivoire", 0), (["Full-time"], " full_time ", 0),
    (["A; B / C"], "a b c", 0), (["St. Louis"], "st louis", 0),
    (["1.5"], "15", None), (["1,5"], "15", None),
    (["C++"], "C", None), (["C++"], "c++", 0), (["France"], "Fran", None),
    (["France", "France"], "France", None), (["France", "FRANCE"], "france", None),
    (["France", "FRANCE"], "France", 0), ([""], "", None), ([" "], " ", None),
])
async def test_match_option(options, value, expected):
    from backend.applier.harness.snapshot import match_option

    assert match_option(options, value) == expected


@pytest.mark.parametrize("field", [
    '<label class="required">Name<input></label>',
    '<label>Name<input class="form-control required"></label>',
    '<div class="form-group is-required"><label for=n>Name</label><input id=n></div>',
    '<div class="field field--mandatory"><label for=n>Name</label><div><input id=n></div></div>',
    '<div class="champ obligatoire"><label for=n>Name</label><input id=n></div>',
    '<label class="Pflichtfeld" for=n>Name</label><input id=n>',
])
async def test_required_by_a_class_that_only_a_style_sheet_shows(page, field):
    await page.set_content(
        "<style>.required::after,.is-required label::after{content:'';border:2px solid red}"
        f"</style><form>{field}<label>Nickname<input></label></form>")
    fills = [a for a in (await observe(page))["actions"] if a["kind"] == "fill"]
    assert [a["required"] for a in fills] == [True, False]


@pytest.mark.parametrize("field", [
    '<label class="not-required">Name<input></label>',
    '<label class="optional required-note">Name<input></label>',
    '<div class="required-fields"><label>Name<input></label><label>Other<input></label></div>',
    '<form class="required"><label>Name<input></label><label>Other<input></label></form>',
    '<label class="required">Name (optional)<input></label>',
])
async def test_a_class_that_does_not_mark_this_field_is_no_required_mark(page, field):
    await page.set_content(field)
    fills = [a for a in (await observe(page))["actions"] if a["kind"] == "fill"]
    assert not any(a["required"] for a in fills)


@pytest.mark.parametrize("star", ["*", '<span aria-hidden="true">*</span>',
                                  '<span class="star"></span>'])
async def test_required_by_star(page, star):
    await page.set_content(f'''<style>.star::after{{content:'*'}}</style>
        <p>* Required fields</p><label>Name {star}<input></label>
        <label>Nickname<input></label><fieldset><legend>Eligible? {star}</legend>
        <label>Yes<input type="radio" name="eligible"></label></fieldset>''')
    snap = await observe(page)
    fills = [a for a in snap["actions"] if a["kind"] == "fill"]
    assert fills[0]["required"] is True and fills[1]["required"] is False
    assert action(snap, "click", "Yes")["required"] is True


async def test_required_and_invalid_states(page):
    await page.set_content('''<input aria-label="Empty" required>
        <input aria-label="Email" type="email" value="broken">
        <input aria-label="Rejected" aria-invalid="true">
        <div role="radiogroup" aria-required="true" aria-label="Visa">
        <label>Yes<input type="radio" name="visa"></label></div>
        <label>A<input type="radio" name="other" required></label>
        <label>B<input type="radio" name="other"></label>''')
    snap = await observe(page)
    assert action(snap, "fill", "Empty")["required"] is True
    assert action(snap, "fill", "Empty")["invalid"] is False
    assert action(snap, "fill", "Email")["invalid"] is True
    assert action(snap, "fill", "Rejected")["invalid"] is True
    assert action(snap, "click", "Yes")["required"] is True
    assert action(snap, "click", "B")["required"] is True


async def test_prefilled_before_and_after_act(page):
    await page.set_content('''<label>Name<input value="Existing"></label>
        <label>A<input type="radio" name="r" checked></label>
        <label>B<input type="radio" name="r"></label>
        <label>Place<select><option value="">Choose</option><option selected>Here</option>
        <option>There</option></select></label>''')
    snap = await observe(page)
    assert action(snap, "fill", "Name")["prefilled"] is True
    assert action(snap, "click", "A")["prefilled"] is True
    assert action(snap, "select", "Place → There")["prefilled"] is True
    await act(page, snap, action(snap, "fill", "Name"), "New")
    snap = await observe(page)
    assert action(snap, "fill", "Name")["prefilled"] is False
    await act(page, snap, action(snap, "click", "B"))
    snap = await observe(page)
    assert action(snap, "click", "B")["prefilled"] is False
    await page.locator('input[type=radio]').first.evaluate("e => e.checked=true")
    snap = await observe(page)
    assert action(snap, "click", "A")["prefilled"] is False
    await act(page, snap, action(snap, "select", "Place → There"))
    assert action(await observe(page), "select", "Place → Here")["prefilled"] is False


async def test_table_of_questions(page):
    await page.set_content('''<table><thead><tr>
        <th>Question</th><th>Yes</th><th>No</th></tr></thead>
        <tbody><tr><th scope="row">Authorised?</th><td><input type="radio" name="work"></td>
        <td><input type="radio" name="work"></td></tr>
        <tr><th scope="row">Needs visa?</th><td><input type="radio" name="visa"></td>
        <td><input type="radio" name="visa"></td></tr></tbody></table>''')
    choices = [a for a in (await observe(page))["actions"] if a.get("role") == "radio"]
    assert [(a["question"], a["label"], a["full_label"]) for a in choices] == [
        (q, label, "") for q in ("Authorised?", "Needs visa?") for label in ("Yes", "No")
    ]


async def test_opposite_questions_without_fieldset(page):
    await page.set_content('''<form><p>Authorised to work?</p>
        <label><input type="radio" name="work">Yes</label>
        <label><input type="radio" name="work">No</label><p>Needs a visa?</p>
        <label><input type="radio" name="visa">Yes</label>
        <label><input type="radio" name="visa">No</label></form>''')
    choices = [a for a in (await observe(page))["actions"] if a.get("role") == "radio"]
    assert [a["question"] for a in choices] == ["Authorised to work?"] * 2 + ["Needs a visa?"] * 2


async def test_unlabelled_nearby_text(page):
    await load(page, "unlabelled.html")
    fields = [a for a in (await observe(page))["actions"] if a["kind"] == "fill"]
    assert "Your preferred town" in fields[0]["nearby"]
    assert "Your current occupation" in fields[1]["nearby"]
    assert "preferred town" not in fields[1]["nearby"]
    assert all("Continue" not in a["nearby"] and len(a["nearby"]) <= 200 for a in fields)


async def test_section_is_nearby_not_question(page):
    await page.set_content('''<fieldset><legend>Personal details</legend>
        <label>Name<input></label><label>City<input></label><label>Phone<input></label>
        <p id="hint">Use your own address</p><label>Email<input aria-describedby="hint"></label>
        <p>Authorised?</p><label>Yes<input type="radio" name="work"></label>
        <label>No<input type="radio" name="work"></label></fieldset>''')
    snap = await observe(page)
    field = action(snap, "fill", "Email")
    assert not field.get("question")
    assert field["nearby"].startswith("Use your own address")
    assert "Personal details" in field["nearby"]
    assert action(snap, "click", "Yes")["question"] == "Authorised?"


async def test_box_inside_scrolled_padded_iframe(page):
    await page.set_content('''<div style="height:900px"></div>
        <iframe style="width:500px;height:300px;border:7px solid;padding:19px 23px"></iframe>''')
    frame = page.frames[1]
    await frame.set_content('''<div style="height:400px"></div>
        <div style="height:40px;overflow:auto"><input aria-label="Name"
        style="height:60px;width:200px;box-sizing:border-box"></div>
        <div style="height:500px"></div>''')
    await page.evaluate("scrollTo(0,800)")
    await frame.evaluate("scrollTo(0,380)")
    snap = await observe(page)
    field = action(snap, "fill", "Name")
    host = await page.locator("iframe").bounding_box()
    assert field["box"] == pytest.approx([host["x"] + 7 + 23 + 8,
                                          host["y"] + 7 + 19 + 28, 200, 40])
    await act(page, snap, field, "Example")
    assert await frame.locator("input").input_value() == "Example"


async def test_transparent_radio_below_panel_produces_scroll(page):
    await page.set_content('''<style>body{overflow:hidden}</style>
        <form style="height:180px;overflow:auto"><div style="height:250px"></div>
        <label style="display:block;padding:10px">Yes<input type="radio"
        style="display:none"></label></form>''')
    snap = await observe(page)
    assert not any(a.get("role") == "radio" for a in snap["actions"])
    await act(page, snap, action(snap, "scroll", "Scroll down"))
    snap = await observe(page)
    await act(page, snap, action(snap, "click", "Yes"))
    assert await page.locator("input").is_checked()


@pytest.mark.parametrize("kind", ["radio", "checkbox"])
async def test_choice_that_does_not_change_is_clicked_once(page, kind):
    await page.set_content(f'''<label>Yes<input type="{kind}" onclick="window.clicks++;
        event.preventDefault()"></label><script>window.clicks=0</script>''')
    snap = await observe(page)
    with pytest.raises(StalePage, match="The choice did not change"):
        await act(page, snap, action(snap, "click", "Yes"))
    assert await page.evaluate("window.clicks") == 1
    assert not await page.locator("input").is_checked()


async def test_detached_choice_after_click_is_not_an_error(page):
    await page.set_content('''<label>Yes<input type="radio" onclick="this.remove()"></label>''')
    snap = await observe(page)
    await act(page, snap, action(snap, "click", "Yes"))
    assert await page.locator("input").count() == 0


async def test_private_boxes_without_password_value(page):
    await page.set_content('''<input type="password" aria-label="Secret label" name="secret-name"
        value="never-expose-this"><input autocomplete="one-time-code" value="654321">
        <input type="password" style="display:none" value="hidden-secret">''')
    snap = await observe(page)
    assert len(snap["private_boxes"]) == 2
    assert all(len(box) == 4 and box[2] > 0 for box in snap["private_boxes"])
    assert all(set(rect) == {"x", "y", "w", "h"} for rect in snap["frames"][0]["private"])
    assert "never-expose-this" not in str(snap)
    assert "secret-name" not in str(snap)


async def test_native_choice_with_visible_custom_role_is_not_duplicated(page):
    await page.set_content('''<label><input type="checkbox" style="opacity:0">
        <span role="checkbox" aria-label="Agree">Agree</span></label>''')
    choices = [a for a in (await observe(page))["actions"] if a.get("role") == "checkbox"]
    assert len(choices) == 1
    assert await page.evaluate(
        "node => window.__jobpilotHarness.nodes.get(node).tagName", choices[0]["node"]
    ) == "SPAN"


@pytest.mark.parametrize("group", [
    '<div role="group" aria-label="Availability">{choices}</div>',
    '<div role="radiogroup" aria-labelledby="q"><h3 id="q">Availability</h3>{choices}</div>',
    '<div role="group"><h3>Availability</h3>{choices}</div>',
])
async def test_role_group_questions_and_pressed_buttons(page, group):
    await page.set_content(group.format(choices=(
        '<button aria-pressed="false">Yes</button><button aria-pressed="true">No</button>'
    )))
    snap = await observe(page)
    assert action(snap, "click", "Yes")["question"] == "Availability"
    assert action(snap, "click", "No")["question"] == "Availability"
    assert action(snap, "click", "No")["prefilled"] is True


@pytest.mark.parametrize("named", [False, True])
async def test_option_question_from_listbox_or_owner(page, named):
    label = 'aria-label="Country"' if named else ''
    await page.set_content(f'''<button aria-label="Location" aria-controls="list">Choose</button>
        <div role="listbox" id="list" {label}><div role="option">France</div></div>''')
    assert action(await observe(page), "click", "France")["question"] == (
        "Country" if named else "Location"
    )


async def test_text_question_group_counts_radio_set_once(page):
    await page.set_content('''<fieldset><legend>Contact</legend><label>Name<input></label>
        <label>City<input></label><label>A<input type="radio" name="r"></label>
        <label>B<input type="radio" name="r"></label>
        <label>C<input type="radio" name="r"></label></fieldset>''')
    assert action(await observe(page), "fill", "Name")["question"] == "Contact"


async def test_same_radio_name_in_other_form_is_a_different_question(page):
    await page.set_content('''<form><p>Authorised?</p>
        <label>Yes<input type="radio" name="answer" required></label></form>
        <form><p>Needs visa?</p>
        <label>No<input type="radio" name="answer" checked></label></form>''')
    snap = await observe(page)
    assert action(snap, "click", "Yes")["question"] == "Authorised?"
    assert action(snap, "click", "No")["question"] == "Needs visa?"
    assert action(snap, "click", "No")["required"] is False
    await act(page, snap, action(snap, "click", "Yes"))
    assert action(await observe(page), "click", "No")["prefilled"] is True


async def test_select_matching_checks_ambiguity_across_all_options(page):
    await load(page, "long_select.html")
    await page.locator("select").evaluate("""e => {
        e.add(new Option('Country 0','duplicate'));
        e.add(new Option('COUNTRY 1','case-duplicate'));
    }""")
    snap = await observe(page, values=("Country 0", "country 1", "Country 79", "Côte d’Ivoire"))
    choices = [a for a in snap["actions"] if a["kind"] == "select"]
    assert len(choices) == 62
    assert [a["value"] for a in choices[-2:]] == ["c79", "ci"]
    assert await fresh(page, snap, choices[-1])


async def test_required_labelledby_star_and_user_invalid(page):
    await page.set_content('''<span id="label">Name<span aria-hidden="true">*</span></span>
        <input aria-labelledby="label"><form><input aria-label="Empty" required>
        <button>Check</button></form>''')
    snap = await observe(page)
    assert action(snap, "fill", "Name")["required"] is True
    await page.locator("button").click()
    snap = await observe(page)
    assert action(snap, "fill", "Empty")["invalid"] is True


@pytest.mark.parametrize("hidden", ['aria-hidden="true"', 'inert'])
async def test_hidden_label_does_not_make_native_choice_usable(page, hidden):
    await page.set_content(f'''<input id="choice" type="radio" style="display:none">
        <label for="choice" {hidden}>Yes</label>''')
    assert not any(a.get("role") == "radio" for a in (await observe(page))["actions"])


async def test_semantics_exclude_geometry_and_remaining_options(page):
    await load(page, "long_select.html")
    snap = await observe(page, values=("Côte d’Ivoire",))
    semantics = snap["frames"][0]["marker"][8]
    assert len(semantics) == 60
    assert all("point" not in a and "rect" not in a and "clip" not in a for a in semantics)
    await page.locator("select").evaluate("e => e.style.marginLeft='15px'")
    assert await fresh(page, snap)


async def test_private_boxes_are_clipped_in_parent_viewport(page):
    await page.set_content('''<iframe style="height:200px;width:400px;padding:10px;
        border:5px solid"></iframe>''')
    await page.frames[1].set_content('''<div style="height:20px;overflow:auto">
        <input type="password" style="height:60px;width:100px;box-sizing:border-box"
        value="never-expose-this"></div>''')
    snap = await observe(page)
    assert snap["private_boxes"] == [[31, 31, 100, 20]]
    assert "never-expose-this" not in str(snap)


@pytest.mark.parametrize("style", [
    "width:0;height:0;margin:0;padding:0;border:0", "clip-path:inset(100%)",
    "position:absolute;clip:rect(0px,0px,0px,0px)",
])
async def test_clipped_native_choice_uses_label_anchor(page, style):
    await page.set_content(f'''<label style="display:block;padding:20px">Yes
        <input type="radio" style="{style}"></label>''')
    snap = await observe(page)
    target = action(snap, "click", "Yes")
    label = await page.locator("label").bounding_box()
    assert target["box"] == [label[k] for k in ("x", "y", "width", "height")]
    await act(page, snap, target)
    assert await page.locator("input").is_checked()


@pytest.mark.parametrize("group", [False, True])
@pytest.mark.parametrize("star", ['<span aria-hidden="true">*</span>',
                                  '<span class="star"></span>'])
async def test_question_star_without_fieldset(page, group, star):
    role = 'role="radiogroup"' if group else ''
    await page.set_content(f'''<style>.star::after{{content:'*'}}</style><div {role}>
        <p>Authorised? {star}</p><label>Yes<input type="radio" name="work"></label></div>''')
    assert action(await observe(page), "click", "Yes")["required"] is True


async def test_required_note_is_not_a_radio_label_star(page):
    await page.set_content('''<p>* Required fields</p><p>Authorised?</p>
        <label>Yes<input type="radio" name="work"></label>''')
    assert action(await observe(page), "click", "Yes")["required"] is False


@pytest.mark.parametrize("choices", [
    '<label>Yes<input type="radio"></label><label>No<input type="radio"></label>',
    '<div><input type="radio" id="y"><label for="y">Yes</label></div>'
    '<div><input type="radio" id="n"><label for="n">No</label></div>',
    '<button type="button">Yes</button><button type="button">No</button>',
])
async def test_question_of_choices_without_name_or_group(page, choices):
    await page.set_content(f'''<form><p>Current town</p><input>
        <div><label for="hidden">Need a visa?</label><div>{choices}</div>
        <input type="checkbox" id="hidden" style="display:none"></div></form>''')
    snap = await observe(page)
    for label in ("Yes", "No"):
        assert action(snap, "click", label)["question"] == "Need a visa?"


async def test_every_checkbox_of_a_list_has_its_question_nearby(page):
    await page.set_content('''<form><label>Name<input></label><p>Languages spoken?</p>
        <label><input type="checkbox">French</label>
        <label><input type="checkbox">German</label></form>''')
    snap = await observe(page)
    for label in ("French", "German"):
        assert action(snap, "click", label)["nearby"] == "Languages spoken?"


@pytest.mark.parametrize("text,prefilled", [
    ("Select...", False), ("Choisissez une option", False), ("Bitte wählen", False),
    ("France", True),
])
async def test_dropdown_placeholder_is_not_a_prefilled_answer(page, text, prefilled):
    await page.set_content(f'<button aria-haspopup="listbox" aria-label="Country">{text}</button>')
    field = action(await observe(page), "click", "Country")
    assert field["value"] == text and field["prefilled"] is prefilled


@pytest.mark.parametrize("cover", [True, False])
async def test_moving_cover_does_not_make_a_decision_stale(page, cover):
    await load(page, "banner_over_form.html")
    await page.locator("#banner").evaluate("e => { e.textContent=''; }")
    await page.locator("#banner").evaluate("(e, hide) => { e.hidden=hide; }", cover)
    await page.add_style_tag(content="[hidden]{display:none!important}")
    snap = await observe(page)
    await page.locator("#banner").evaluate("e => { e.hidden=!e.hidden; }")
    assert await fresh(page, snap)
    if cover:
        with pytest.raises(StalePage):
            await act(page, snap, action(snap, "fill", "Email"), "x@example.com")
        assert await page.locator("input").input_value() == ""


async def test_rotated_frame_click_lands_on_the_target(page):
    await page.set_content('''<iframe style="position:absolute;left:100px;top:100px;width:400px;
        height:200px;border:0;transform:rotate(180deg)"></iframe>''')
    frame = page.frames[1]
    style = "position:absolute;width:100px;height:40px;"
    await frame.set_content(f'''
        <button style="{style}left:20px;top:20px" onclick="window.chosen='A'">A</button>
        <button style="{style}left:280px;top:140px" onclick="window.chosen='B'">B</button>''')
    snap = await observe(page)
    await act(page, snap, action(snap, "click", "A"))
    assert await frame.evaluate("window.chosen") == "A"


async def test_changed_question_makes_a_choice_stale(page):
    await page.set_content('''<div role="radiogroup" aria-labelledby="q">
        <p id="q">Authorised to work?</p><label><input type="radio" name="r">Yes</label>
        <label><input type="radio" name="r">No</label></div>''')
    snap = await observe(page)
    await page.locator("#q").evaluate("e => e.textContent='Needs a visa?'")
    with pytest.raises(StalePage):
        await act(page, snap, action(snap, "click", "Yes"))
    assert not await page.locator("input").first.is_checked()


@pytest.mark.parametrize("hidden", ["hidden", 'style="display:none"', 'style="visibility:hidden"',
                                    'style="opacity:0"'])
async def test_hidden_text_is_not_in_nearby_or_question(page, hidden):
    secret = f"<div {hidden}>Recovery code FAKE-123</div>"
    await page.set_content(f'''<section><p>Name</p>{secret}<input aria-describedby="d">
        <p id="d" {hidden}>Hint FAKE-123</p></section><section><p>Visa?</p>{secret}
        <label><input type="radio" name="r">Yes</label></section>''')
    snap = await observe(page)
    assert "FAKE-123" not in str(snap["actions"])
    assert action(snap, "click", "Yes")["question"] == "Visa?"


async def test_choice_that_refused_a_click_is_left_to_the_owner(page):
    await page.set_content('''<label>Available<input type="checkbox"
        onclick="event.preventDefault()"></label><label>Name<input></label>''')
    snap = await observe(page)
    with pytest.raises(StalePage):
        await act(page, snap, action(snap, "click", "Available"))
    snap = await observe(page)
    assert not any(a.get("role") == "checkbox" for a in snap["actions"])
    assert [c["label"] for c in snap["covered"]] == ["Available"]
    assert action(snap, "fill", "Name")


@pytest.mark.parametrize("buttons", [False, True])
async def test_section_legend_does_not_merge_opposite_questions(page, buttons):
    def pair(name):
        if buttons:
            return '<div><button type="button">Yes</button><button type="button">No</button></div>'
        return "".join(f'<label><input type="radio" name="{name}">{a}</label>'
                       for a in ("Yes", "No"))
    await page.set_content(f'''<fieldset><legend>Employment</legend><p>Authorised to work?</p>
        {pair("work")}<p>Needs a visa?</p>{pair("visa")}</fieldset>''')
    choices = [a for a in (await observe(page))["actions"] if a["label"] in {"Yes", "No"}]
    questions = [a["question"] for a in choices]
    assert all(q.endswith("Authorised to work?") for q in questions[:2])
    assert questions[2:] == ["Needs a visa?"] * 2


async def test_svg_dropdown_does_not_hide_the_page(page):
    await page.set_content('''<svg width="200" height="50" role="button" aria-haspopup="listbox"
        aria-label="Country"><text x="10" y="20">France</text></svg><input aria-label="Name">''')
    snap = await observe(page)
    assert action(snap, "click", "Country") and action(snap, "fill", "Name")


async def test_long_select_counts_the_selected_option_as_ambiguous(page):
    await load(page, "long_select.html")
    await page.locator("select").evaluate("""e => {
        e.add(new Option('France','first',true,true),0); e.add(new Option('France','second'));
    }""")
    snap = await observe(page, values=("France",))
    assert not any(a.get("value") == "second" for a in snap["actions"])


async def test_native_choice_is_kept_when_its_custom_look_takes_no_clicks(page):
    await page.set_content('''<label style="display:block">I am available
        <input type="checkbox" style="opacity:0">
        <span role="checkbox" aria-checked="false" style="pointer-events:none">x</span></label>''')
    snap = await observe(page)
    (target,) = [a for a in snap["actions"] if a.get("role") == "checkbox"]
    await act(page, snap, target)
    assert await page.locator("input").is_checked()


async def test_star_before_a_hint_means_required(page):
    await page.set_content('''<label>Name <span aria-hidden="true">*</span>
        <span>(as on passport)</span><input></label>''')
    assert next(a for a in (await observe(page))["actions"] if a["kind"] == "fill")["required"]


@pytest.mark.parametrize("option,expected", [
    ("<option selected>France</option>", True), ("<option>France</option>", False),
    ("<option selected>Choose a country</option>", False),
])
async def test_first_option_is_prefilled_only_when_the_page_selected_it(page, option, expected):
    await page.set_content(f"<label>Country<select>{option}<option>Spain</option></select></label>")
    assert action(await observe(page), "select", "Country → Spain")["prefilled"] is expected


async def test_label_with_centre_outside_its_frame_is_clicked(page):
    await page.set_content('''<iframe style="width:400px;height:200px;margin-top:20px"></iframe>''')
    frame = page.frames[1]
    await frame.set_content('''<label style="display:block"><input type="checkbox"
        style="display:none"><a href="#terms" style="display:block;height:150px">Terms</a>
        I agree</label>''')
    await frame.evaluate("document.body.style.paddingBottom='900px'; scrollTo(0,110)")
    snap = await observe(page)
    target = next(a for a in snap["actions"] if a.get("role") == "checkbox")
    assert await frame.locator("label").evaluate(
        "e => { const r=e.getBoundingClientRect(); return r.y+r.height/2; }") < 0
    await act(page, snap, target)
    assert await frame.locator("input").is_checked()
    assert not frame.url.endswith("#terms")


LONG_QUESTION = (
    "To support equal opportunity in our company and to comply with our legal obligations, "
    "please tell us: do you have a disability?"
)


@pytest.mark.parametrize("markup", [
    f"<fieldset><legend>{LONG_QUESTION}</legend><label><input type=radio name=q>Yes</label>"
    "<label><input type=radio name=q>No</label></fieldset>",
    f"<div><p>{LONG_QUESTION}</p><button type=button>Yes</button><button type=button>No</button></div>",
])
async def test_private_question_is_recognised_beyond_the_cut(page, markup):
    from backend.applier.harness.form_model import build_question

    await page.set_content(markup)
    snap = await observe(page)
    choices = [a for a in snap["actions"] if a["label"] in {"Yes", "No"}]
    assert len(choices) == 2
    assert all(a["full_question"] == LONG_QUESTION and len(a["question"]) <= 100 for a in choices)
    assert len({a["group"] for a in choices}) == 1 and choices[0]["group_size"] == 2
    _, _, targets = build_question(snap, "Fill", [], [], set())
    assert "CLICK" not in targets and len(targets["ASK_OWNER"]) == 2


async def test_choice_groups_and_lone_checkbox(page):
    await page.set_content("""
        <label><input type=radio name=x>Under 2 years</label>
        <label><input type=radio name=x>Over 2 years</label>
        <p>Skills</p><label><input type=checkbox>Python</label><label><input type=checkbox>C++</label>
        <p>Notice</p><label><input type=checkbox>I have seen it</label>""")
    actions = {a["label"]: a for a in (await observe(page))["actions"] if a["kind"] == "click"}
    assert actions["Under 2 years"]["group"] == actions["Over 2 years"]["group"]
    assert [actions[k]["group_size"] for k in ("Python", "C++", "I have seen it")] == [2, 2, 1]


@pytest.mark.parametrize("field", [
    '<input type=text name=password value=Secret123>',
    '<input type=text autocomplete=current-password value=Secret123>',
    '<label>Mot de passe<input value=Secret123></label>',
    '<label>Verification code<input value=Secret123></label>',
])
async def test_visible_password_is_private(page, field):
    await page.set_content(field + "<label>Postal code<input value=75001></label>")
    snap = await observe(page)
    assert len(snap["private_boxes"]) == 1
    assert "Secret123" not in json.dumps(snap["actions"])
    assert any(a.get("value") == "75001" for a in snap["actions"])


async def test_field_that_was_a_password_stays_private(page):
    await page.set_content("<input type=password value=Secret123>")
    assert len((await observe(page))["private_boxes"]) == 1
    await page.locator("input").evaluate("e => e.type='text'")
    snap = await observe(page)
    assert len(snap["private_boxes"]) == 1 and "Secret123" not in json.dumps(snap["actions"])


async def test_dropdown_button_without_aria_expanded_is_closed(page):
    await page.set_content("<button type=button aria-haspopup=listbox>Choose</button>")
    action = next(a for a in (await observe(page))["actions"] if a["kind"] == "click")
    assert action["expanded"] == "false"


async def test_menu_item_carries_the_question_of_its_field(page):
    await page.set_content("""<button type=button aria-haspopup=menu aria-controls=m>Gender</button>
        <div role=menu id=m><div role=menuitem tabindex=0>Female</div></div>""")
    action = next(a for a in (await observe(page))["actions"] if a["label"] == "Female")
    assert action["full_question"] == "Gender"


async def test_accept_button_carries_the_text_of_its_dialog(page):
    await page.set_content("""<p>Cookies elsewhere</p><div role=dialog><p>Candidate privacy notice</p>
        <button type=button>Accept</button></div>""")
    action = next(a for a in (await observe(page))["actions"] if a["label"] == "Accept")
    assert action["surround"] == "Candidate privacy notice" and not action["surround_fields"]


@pytest.mark.parametrize("markup,labels", [
    ("<div>Remote?<div><span>Yes <input type=radio name=k></span>"
     "<span>No <input type=radio name=k></span></div></div>", ["Yes", "No"]),
    ("<div>Remote? <input type=radio name=k> Yes <input type=radio name=k> No</div>",
     ["radio", "radio"]),
    ("<div>Remote?</div><div><input type=radio name=k> Yes <input type=radio name=k> No</div>",
     ["Yes", "No"]),
    ("<div><input type=checkbox> Send me news</div>", ["Send me news"]),
])
async def test_choice_without_label_takes_the_words_of_its_own_box(page, markup, labels):
    await page.set_content(markup)
    choices = [a for a in (await observe(page))["actions"]
               if a.get("role") in {"radio", "checkbox"}]
    assert [a["label"] for a in choices] == labels
    if len(choices) == 2 and labels[0] == "Yes":
        assert {a["question"] for a in choices} == {"Remote?"}


@pytest.mark.parametrize("style", ["pointer-events:none", "width:1px;height:1px", "display:none"])
async def test_transparent_choice_nobody_can_click_is_not_listed(page, style):
    await page.set_content(f"<div>Yes<input type=radio style='opacity:0;{style}'></div>")
    assert not [a for a in (await observe(page))["actions"] if a.get("role") == "radio"]


async def test_open_list_does_not_name_the_choices_of_another(page):
    await page.set_content('''<div role=combobox tabindex=0 aria-label=Country aria-expanded=true
        aria-controls=countries>x</div><ul role=listbox id=countries><li role=option>France</li></ul>
        <ul role=listbox id=other><li role=option>Morning</li></ul>''')
    options = {a["label"]: a.get("question") for a in (await observe(page))["actions"]
               if a.get("role") == "option"}
    assert options["France"] == "Country" and options["Morning"] != "Country"


async def test_a_question_that_names_its_answers_is_read_as_the_page_shows_it(page):
    await page.set_content(
        "<dialog open><h2>Apply to Invented Robotics</h2>" + asked(TERMS, "Oui")
        + asked("Avez-vous le permis B ?", "Oui", "Non", name="b")
        + asked("Travail de nuit ?", "Oui", "Non", name="n", mark="") + "</dialog>")
    snap = await observe(page)
    radios = [a for a in snap["actions"] if a.get("role") == "radio"]
    assert [(a["label"], a["question"], a["group_size"], a["required"]) for a in radios] == [
        ("Oui", TERMS_WORDS, 1, True),
        ("Oui", "Avez-vous le permis B ?", 2, True), ("Non", "Avez-vous le permis B ?", 2, True),
        ("Oui", "Travail de nuit ?", 2, False), ("Non", "Travail de nuit ?", 2, False),
    ]
    assert radios[0]["full_question"] == TERMS_WORDS and radios[0]["full_label"] == "Oui"
    # Where the links of the question lead, and what each one says to a reader only.
    assert [(link["text"], link["said"]) for link in radios[0]["links"]] == [
        ("CGU", ["Open https://example.com/fr/terms"]),
        ("Politique de confidentialité", ["Open https://example.com/fr/privacy-policy"]),
    ]
    assert radios[0]["links"][0]["href"].startswith(
        "https://www.linkedin.com/safety/go/?url=https%3A%2F%2Fexample%2Ecom%2Ffr%2Fterms")
    assert "links" not in radios[1]
    await act(page, snap, radios[2])
    assert await page.locator("#b1").is_checked() and not await page.locator("#b0").is_checked()


@pytest.mark.parametrize("markup, label, question", [
    # The name is the answer itself, or holds it: nothing changes.
    ('<div><p id=q>Remote?</p><div><input type=radio name=r aria-labelledby="q y">'
     "<span id=y>Yes</span></div></div>", "Remote? Yes", None),
    ("<div><input type=checkbox aria-labelledby=t><span id=t>I agree</span></div>",
     "I agree", None),
    # A lone choice with a name and a hint beside it: the name stays its label.
    ("<fieldset><div><span id=l>Standard delivery</span><div><input type=radio name=r "
     "aria-labelledby=l><small>3 to 5 days</small></div></div></fieldset>",
     "Standard delivery", None),
    ("<p>Subscribe</p><fieldset><p id=l>Subscribe to the list</p><div><input type=checkbox "
     "aria-labelledby=l><small>Weekly</small></div></fieldset>", "Subscribe to the list", None),
    # A lone box whose title repeats its name: the name is what it does, the hint is a hint.
    ("<p>Weekly digest</p><fieldset><p id=l>Weekly digest</p><div><input type=checkbox "
     "aria-labelledby=l><small>Sent on Mondays</small></div></fieldset>", "Weekly digest", None),
    # Answers with different names are named by them.
    ("<fieldset><div><span id=a>Standard</span><div><input type=radio name=r aria-labelledby=a>"
     "<small>3 days</small></div></div><div><span id=b>Express</span><div><input type=radio "
     "name=r aria-labelledby=b><small>1 day</small></div></div></fieldset>", "Standard", None),
    # Two answers that carry the same name: it is their question, even without a title.
    ("<fieldset><p id=q>Remote?</p><div><div><input type=radio name=r aria-labelledby=q></div>"
     "<p>Yes</p></div><div><div><input type=radio name=r aria-labelledby=q></div><p>No</p></div>"
     "</fieldset>", "Yes", "Remote?"),
])
async def test_only_a_name_that_is_the_question_gives_way_to_the_words_beside(
        page, markup, label, question):
    await page.set_content(markup)
    choice = next(a for a in (await observe(page))["actions"]
                  if a.get("role") in {"radio", "checkbox"})
    assert choice["label"] == label
    if question:
        assert choice["question"] == question


async def test_a_link_named_by_its_address_is_read_by_the_words_it_shows(page):
    await page.set_content(
        '<label><input type=checkbox id=a> I accept the <a href="https://example.com/privacy" '
        'aria-label="Open https://example.com/privacy" title="Privacy">privacy policy</a></label>'
        '<label><input type=checkbox id=b> I accept the <a href="https://example.com/terms" '
        'aria-label="Open https://example.com/terms"><img alt="" src="data:,"></a></label>'
        '<label><input type=checkbox id=c> I accept the <span role=link aria-label="Terms of sale">'
        "terms</span></label>"
        # Any other name says what the link is: it stays in the words of the box.
        '<label><input type=checkbox id=d> I accept the <a href="https://example.com/privacy" '
        'aria-label="privacy policy and marketing terms">privacy policy</a></label>'
        '<span id=h hidden>privacy policy and resale of my CV</span>'
        '<label><input type=checkbox id=e> I accept the <a href="https://example.com/privacy" '
        'aria-labelledby=h aria-label="Open https://example.com/privacy">privacy policy</a></label>'
        '<span id=more hidden>and the newsletter</span>'
        '<label><input type=checkbox id=f> I accept the <a href="https://example.com/privacy" '
        'aria-describedby=more>privacy policy</a></label>')
    snap = await observe(page)
    boxes = [a for a in snap["actions"] if a.get("role") == "checkbox"]
    assert [a["label"] for a in boxes] == [
        "I accept the privacy policy",
        "I accept the Open https://example.com/terms",  # a link that shows no words
        "I accept the Terms of sale",  # what is not a link to a page
        "I accept the privacy policy and marketing terms",
        "I accept the privacy policy and resale of my CV",
        "I accept the privacy policy",
    ]
    assert boxes[0]["links"] == [dict(
        text="privacy policy", href="https://example.com/privacy",
        said=["Open https://example.com/privacy", "Privacy"])]
    # What describes a link is said to a reader only, like its tooltip.
    assert boxes[5]["links"][0]["said"] == ["and the newsletter"]
    # The link itself keeps its own name, as a reader hears it.
    links = [a["label"] for a in snap["actions"] if a.get("role") == "link"]
    assert links[:2] == ["Open https://example.com/privacy", "Terms of sale"]


async def test_the_links_of_a_question_include_those_of_its_title_and_stop_at_21(page):
    title = TERMS.replace(linked("CGU", "https://example.com/fr/terms"),
                          linked("CGU", "https://talentia.com/terms"))
    await page.set_content(asked(TERMS, "Oui").replace(f"<p>{TERMS}", f"<p>{title}", 1))
    (radio,) = [a for a in (await observe(page))["actions"] if a.get("role") == "radio"]
    # The title that the owner sees leads elsewhere than the name that a reader hears.
    assert [(link["text"], link["said"][0].split("/")[2]) for link in radio["links"]] == [
        ("CGU", "example.com"), ("Politique de confidentialité", "example.com"),
        ("CGU", "talentia.com")]
    many = "".join(f'<a href="https://example.com/{n}">page {n}</a> ' for n in range(30))
    await page.set_content(f"<label><input type=checkbox> I accept {many}</label>")
    (box,) = [a for a in (await observe(page))["actions"] if a.get("role") == "checkbox"]
    assert len(box["links"]) == 21
