"""Readiness and hand-overs on invented offline forms."""

import asyncio
import time
from dataclasses import replace
from html import escape
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from playwright.async_api import async_playwright

from backend.applier.harness import agent
from backend.applier.harness.account_flow import AccountFlow
from backend.applier.harness.form_model import Fact, ModelChain
from backend.applier.harness.runner import _owner_message
from tests.test_harness_facts import ScriptedModel

pytestmark = pytest.mark.asyncio(loop_scope="module")
FIXTURES = Path(__file__).parent / "fixtures/harness"
FACTS = [Fact("name", "Full name", "Robin Example"), Fact("place", "Work location", "Remote")]


@pytest_asyncio.fixture(scope="module")
async def browser():
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        yield browser
        await browser.close()


@pytest_asyncio.fixture(loop_scope="module")
async def page(browser):
    page = await browser.new_page(viewport={"width": 1000, "height": 700})
    await page.route("https://**/*", lambda route: route.abort())
    await page.route("http://**/*", lambda route: route.abort())
    yield page
    await page.close()


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(agent, "HANDOFF_TIMEOUT_S", 0.6)
    monkeypatch.setattr(agent, "_POLL_SECONDS", 0.01)
    monkeypatch.setattr(agent, "check_and_handle_captcha", AsyncMock(
        side_effect=AssertionError("Chain hand-off uses code")))


def worker(page):
    return agent._Run(page, "", {}, {}, None, None, None, None, 60, None,
                      AccountFlow(password=None, email="", company=""))


async def run(page, steps=(), **kwargs):
    return await agent.run_harness(
        page, goal="Fill for review", slots={}, documents=kwargs.pop("documents", {}),
        writer=None, client=None, job_id=None, chain=kwargs.pop("chain", ModelChain([ScriptedModel(steps)], max_calls=40)),
        facts=FACTS, **kwargs)


async def test_nothing_filled_is_not_ready(page):
    await page.set_content('<form><label>Name<input></label><button>Send</button></form>')
    report = await agent.check_ready(worker(page))
    assert not report.ready and report.filled == 0


async def test_required_empty_field_is_named(page):
    await page.set_content('<form><label>Name<input required></label></form>')
    assert (await agent.check_ready(worker(page))).missing == ["Name"]


async def test_cookie_page_is_not_ready(page):
    await page.set_content('<div role="dialog">Cookies<button>Accept</button></div>')
    report = await agent.check_ready(worker(page))
    assert not report.ready and report.filled == 0


async def test_cookie_refused_when_possible(page):
    await page.goto((FIXTURES / "cookie_refuse.html").as_uri())
    await run(page, [("CLICK", "Accept all", "none")])
    assert await page.evaluate("choice") == "refuse"


async def test_captcha_with_text_box_is_handed_over(page):
    await page.goto((FIXTURES / "captcha_with_text_box.html").as_uri())
    with pytest.raises(agent.HarnessBlocked) as error:
        await run(page, [("WAIT", "captcha")])
    assert error.value.result.waiting_for == "captcha"
    assert not error.value.result.open_questions
    assert await page.locator("#captcha").input_value() == ""


async def test_owner_wait_does_not_use_work_time(page):
    await page.set_content('<p>Sign in to continue</p>')

    async def owner(*args):
        await asyncio.sleep(0.25)
        await page.set_content('<label>Name<input value="Robin Example"></label>')

    started = time.monotonic()
    result = await run(page, [("WAIT", "login_wall")], notify=owner, work_seconds=2)
    assert time.monotonic() - started - result.work_seconds >= 0.25
    assert result.report.ready


async def test_preselected_values_are_reported_but_not_counted(page):
    await page.goto((FIXTURES / "preselected.html").as_uri())
    current = worker(page)
    report = await agent.check_ready(current)
    assert not report.ready and report.filled == 0
    assert "Work location: Remote" in current.result.site_filled
    assert any("Python" in value for value in current.result.site_filled)


async def test_slow_form_discovers_required_field(page):
    await page.goto((FIXTURES / "slow_form.html").as_uri())
    report = await agent.check_ready(worker(page))
    assert "Portfolio" in report.missing and not report.ready


async def test_read_back_mismatch(page):
    await page.set_content('<label>Name<input></label>')

    class Changed(ScriptedModel):
        async def complete_json(self, *args, **kwargs):
            answer = await super().complete_json(*args, **kwargs)
            if answer['operation'] == 'DONE':
                await page.locator('input').evaluate("e => e.value='Other'")
            return answer

    result = await run(page, chain=ModelChain([Changed([("TYPE_TEXT", "Name", "name")])],
                                            max_calls=40))
    assert result.report.not_read_back == ["Name"] and not result.report.ready


@pytest.mark.parametrize("hidden", [False, True])
async def test_native_invalid_field(page, hidden):
    await page.set_content('<form><label>Name<input value="Robin Example"></label>'
                           '<label>Count<input type=number min=2 value=1 '
                           + ('hidden' if hidden else '') + '>'
                           '</label></form>')
    assert (await agent.check_ready(worker(page))).invalid == ["Count"]


@pytest.mark.parametrize("label", ["Please select", "Choisissez", "Bitte wählen", "---", "..."])
async def test_placeholder_select_is_empty(page, label):
    await page.set_content(f'<label>Country<select required><option value=x>{label}</option>'
                           '<option>Example</option></select></label>')
    assert (await agent.check_ready(worker(page))).missing == ["Country"]


async def test_react_select_replaces_search_text(page):
    await page.set_content('''<div><label id=q>Work location</label><span id=chosen></span>
        <input role=combobox aria-labelledby=q aria-controls=opts aria-required=true
        oninput="opts.hidden=false"><div id=opts role=listbox aria-labelledby=q hidden>
        <div role=option onclick="chosen.textContent='Remote';
        document.querySelector('input').value='';
        opts.hidden=true">Remote</div></div></div>''')
    result = await run(page, [("TYPE_TEXT", "Work location", "place"),
                             ("CLICK", "Remote", "place")])
    assert result.report.ready and result.report.filled == 1
    assert not result.report.not_read_back and not result.report.missing


async def test_missing_cv_without_configured_document(page):
    await page.set_content('<label>Name<input value="Robin Example"></label>'
                           '<label>CV<input type=file></label>')
    report = await agent.check_ready(worker(page))
    assert report.cv is False and not report.ready


async def test_loop_fixes_named_missing_field_after_done(page):
    await page.set_content('<label>Name<input required></label>')
    model = ScriptedModel([("DONE",), ("TYPE_TEXT", "Name", "name"), ("DONE",)])
    result = await run(page, chain=ModelChain([model], max_calls=40))
    assert result.report.ready
    assert model.pages[1]['recent_actions'][-1]['kind'] == 'check'
    assert 'Name' in model.pages[1]['recent_actions'][-1]['action']


async def test_same_missing_field_twice_ends_as_needs_owner(page):
    await page.set_content('<label>Name<input required></label>')
    result = await run(page)
    assert result.stop == 'needs_owner' and result.report.missing == ['Name']


async def test_accept_clicked_only_without_alternative(page):
    await page.set_content('''<div role=dialog>Cookies<button type=button
        onclick="window.accepted=true;this.parentElement.remove()">Accept</button></div>
        <label>Name<input value="Robin Example"></label>''')
    result = await run(page, [("CLICK", "Accept", "none")])
    assert await page.evaluate('accepted') and result.report.ready


async def test_badge_not_handed_over(page):
    await page.set_content('<div class=grecaptcha-badge>Protected by reCAPTCHA</div>'
                           '<label>Name<input value="Robin Example"></label>')
    assert not await agent.captcha_open(page)
    assert (await run(page, [("WAIT", "captcha")])).report.ready


async def test_solved_captcha_resumes(page):
    await page.set_content('<div class=g-recaptcha>Challenge</div>'
                           '<textarea name=g-recaptcha-response hidden></textarea>'
                           '<label>Name<input value="Robin Example"></label>')

    async def owner(*args):
        await page.locator('textarea').evaluate("e=>e.value='solved'")

    result = await run(page, [("WAIT", "captcha")], notify=owner)
    assert result.report.ready and not result.waiting_for


async def test_model_timeout_off_the_clock(page):
    await page.set_content('<label>Name<input value="Robin Example"></label>')

    class TimeoutModel(ScriptedModel):
        async def complete_json(self, *args, **kwargs):
            await asyncio.sleep(1.5)
            raise TimeoutError()

    chain = ModelChain([TimeoutModel(), ScriptedModel(model='second')], max_calls=40)
    result = await run(page, chain=chain, work_seconds=2)
    assert result.report.ready and result.work_seconds < 1.5


async def test_pauses_before_reads_and_off_clock(page, monkeypatch):
    await page.set_content('<label>Name<input></label>')
    events = []
    original = agent._Run.observation

    async def observation(self):
        events.append('read')
        return await original(self)

    def pause(changed):
        events.append(('pause', changed))
        return 0.1

    monkeypatch.setattr(agent._Run, 'observation', observation)
    started = time.monotonic()
    result = await run(page, [("TYPE_TEXT", "Name", "name")], pause=pause, work_seconds=2)
    assert time.monotonic() - started - result.work_seconds >= 0.2
    assert events[0] == ('pause', True)
    assert events.count(('pause', False)) == 1
    assert result.report.ready


@pytest.mark.parametrize('apply_link', [True, False])
async def test_arrived_only_for_postings_apply_link(page, apply_link):
    from unittest.mock import Mock

    async def serve(route):
        if route.request.url.endswith('/posting'):
            body = ('<a href="https://form.invalid/start">'
                    + ('Apply now' if apply_link else 'Explore careers') + '</a>')
        else:
            body = '<label>Name<input></label>'
        await route.fulfill(content_type='text/html', body=body)

    await page.route('https://**/*', serve)
    await page.goto('https://posting.invalid/posting')
    arrived = Mock()

    class Posting(ScriptedModel):
        async def complete_json(self, *args, **kwargs):
            answer = await super().complete_json(*args, **kwargs)
            if answer['operation'] == 'CLICK':
                answer['page_kind'] = 'job_description'
            if answer['operation'] == 'TYPE_TEXT':
                assert arrived.call_count == int(apply_link)
            return answer

    steps = [('CLICK', 'Apply now' if apply_link else 'Explore careers', 'none'),
             ('TYPE_TEXT', 'Name', 'name')]
    result = await run(page, chain=ModelChain([Posting(steps)], max_calls=40), arrived=arrived)
    assert result.report.ready and arrived.call_count == int(apply_link)


async def test_required_covered_field_named_once(page):
    await page.set_content('<form><label>Name<input required></label></form>'
                           '<div style="position:fixed;inset:0;background:white"></div>')
    report = await agent.check_ready(worker(page))
    assert report.missing == ['Name (covered)'] and not report.ready


async def test_required_radio_group_named_once(page):
    await page.set_content('<form><fieldset><legend>Work location</legend>'
                           '<label><input type=radio name=work required>Remote</label>'
                           '<label><input type=radio name=work>Office</label></fieldset></form>')
    assert (await agent.check_ready(worker(page))).missing == ['Work location']


async def test_report_lists_are_redacted(page):
    await page.set_content('<label>secret-value<input required></label>')
    flow = AccountFlow(password='secret-value', email='', company='')
    result = await run(page, account_flow=flow)
    assert result.report.missing == ['[redacted]']


async def test_unreadable_frame_never_ready(page, monkeypatch):
    await page.set_content('<label>Name<input value="Robin Example"></label><iframe></iframe>')
    frame = page.frames[1]
    from playwright.async_api import Error
    monkeypatch.setattr(frame, 'evaluate', AsyncMock(side_effect=Error('unreadable')))
    with pytest.raises(agent.StalePage):
        await agent.check_ready(worker(page))


async def test_solved_checkbox_resumes_without_response_token(page):
    await page.set_content('''<iframe title="reCAPTCHA" srcdoc="
        <div role='checkbox' id='recaptcha-anchor' aria-checked='false'>I am human</div>"></iframe>
        <label>Name<input value="Robin Example"></label>''')
    assert await agent.captcha_open(page)

    async def owner(*args):
        await page.frames[1].locator('[role=checkbox]').evaluate(
            "e=>e.setAttribute('aria-checked','true')")

    result = await run(page, [("WAIT", "captcha")], notify=owner)
    assert result.report.ready


async def test_site_text_from_previous_step_counts_once(page):
    await page.set_content('''<p>Step 1 of 4</p><label>Name<input value="Robin Example"></label>
        <button type=button onclick="document.body.innerHTML=
        '<button>Send application</button>'">Next</button>''')
    result = await run(page, [("CLICK", "Next", "none")])
    assert result.report.filled == 1 and 'Name: Robin Example' in result.site_filled


async def test_owner_values_do_not_include_private_boxes(page):
    await page.set_content('<label>Password<input type=password value=secret></label>'
                           '<label>Code<input autocomplete=one-time-code value=123456></label>'
                           '<label>Name<input value="Robin Example"></label>')
    current = worker(page)
    await agent.check_ready(current)
    assert current.result.site_filled == ['Name: Robin Example']


async def test_a_form_with_a_field_the_page_changed_is_never_ready(page):
    await page.set_content('<form><label>Name<input value="Robin Example"></label>'
                           '<label>City<input value="Par"></label><button>Send</button></form>')
    current = worker(page)
    assert (await agent.check_ready(current)).ready
    current.result.interrupted.append("City")
    report = await agent.check_ready(current)
    assert not report.ready and report.missing == [agent.check_this_field("City")]
    current.result.report = report
    assert "check this field" in _owner_message(current.result)
    # A report from before the page changed the field does not name it: the message still does.
    current.result.report = replace(report, missing=["Phone"])
    assert 'still open: Phone; the field "City" (' in _owner_message(current.result)


async def test_successful_model_latency_can_exhaust_work_time(page):
    await page.set_content('<label>Name<input value="Robin Example"></label>')

    class Slow(ScriptedModel):
        async def complete_json(self, *args, **kwargs):
            await asyncio.sleep(1.6)
            return await super().complete_json(*args, **kwargs)

    # The limit leaves the steps before the model call ten times the room they had: on a
    # loaded machine they took more than 0.15 s, and the limit fell before the call.
    with pytest.raises(agent.HarnessStuck, match="work time") as error:
        await run(page, chain=ModelChain([Slow()], max_calls=40), work_seconds=1.5)
    assert error.value.result.work_seconds >= 1.6


async def test_removed_document_skips_old_read_back(page):
    await page.set_content('<label>Name<input></label>')
    current = worker(page)
    snap = await current.observation()
    field = next(a for a in snap['actions'] if a['kind'] == 'fill')
    current.remember(snap, field, 'Robin Example')
    await page.goto((FIXTURES / 'preselected.html').as_uri())
    assert not (await agent.check_ready(current)).not_read_back


async def test_stale_decision_does_not_add_a_pause(page):
    await page.set_content('<label>Name<input></label>')
    pauses = []

    class Moving(ScriptedModel):
        async def complete_json(self, *args, **kwargs):
            answer = await super().complete_json(*args, **kwargs)
            if len(self.pages) == 1:
                await page.locator('input').evaluate("e=>e.value='Site update'")
            return answer

    model = Moving([('TYPE_TEXT', 'Name', 'name'), ('TYPE_TEXT', 'Name', 'name')])
    result = await run(page, chain=ModelChain([model], max_calls=40),
                       pause=lambda changed: pauses.append(changed) or 0)
    assert result.report.ready and pauses == [True, False]


@pytest.mark.parametrize('label', [
    'Reject all', 'Nur notwendige Cookies', 'Continuer sans accepter',
    'Close', 'Fermer', 'Schließen'])
async def test_cookie_refusal_words(page, label):
    await page.set_content(f'''<div role=dialog>Cookies<div><button type=button
        onclick="window.accepted=true">Accept all</button></div><a href="#" onclick="
        event.preventDefault();window.refused=true;this.parentElement.remove()">{label}</a></div>
        <label>Name<input value="Robin Example"></label>''')
    await run(page, [('CLICK', 'Accept all', 'none')])
    assert await page.evaluate('window.refused') and not await page.evaluate('window.accepted')


async def test_cookie_refusal_preferred_to_nearer_close(page):
    await page.set_content('''<div role=dialog>Cookies<div><button type=button>Accept all</button>
        <button type=button onclick="window.choice='close'">Close</button></div>
        <button type=button onclick="window.choice='refuse';this.parentElement.remove()">
        Reject all</button>
        </div><label>Name<input value="Robin Example"></label>''')
    await run(page, [('CLICK', 'Accept all', 'none')])
    assert await page.evaluate('choice') == 'refuse'


async def test_native_validation_in_shadow_root_and_novalidate(page):
    await page.set_content('<label>Name<input value="Robin Example"></label><div id=host></div>')
    await page.locator('#host').evaluate('''e=>e.attachShadow({mode:'open'}).innerHTML=
        '<form><input required name="Hidden required" hidden></form>'+
        '<form novalidate><input required name="Ignored" hidden></form>' ''')
    assert (await agent.check_ready(worker(page))).missing == ['Hidden required']


async def test_native_required_combobox_still_blocks_with_chosen_text(page):
    await page.set_content('''<form><div><label id=q>Work location</label><span id=chosen></span>
        <input role=combobox aria-labelledby=q aria-controls=opts required
        oninput="opts.hidden=false"><div id=opts role=listbox aria-labelledby=q hidden>
        <div role=option onclick="chosen.textContent='Remote';
        document.querySelector('input').value='';
        opts.hidden=true">Remote</div></div></div></form>''')
    result = await run(page, [('TYPE_TEXT', 'Work location', 'place'),
                             ('CLICK', 'Remote', 'place')])
    assert not result.report.ready and result.report.missing == ['Work location']


async def test_later_unrelated_navigation_does_not_call_arrived(page):
    from unittest.mock import Mock

    async def serve(route):
        path = route.request.url
        if path.endswith('/posting'):
            body = '<a href="https://posting.invalid/intermediate">Apply now</a>'
        elif path.endswith('/intermediate'):
            body = '<a href="https://other.invalid/form">Explore careers</a>'
        else:
            body = '<label>Name<input value="Robin Example"></label>'
        await route.fulfill(content_type='text/html', body=body)

    class Posting(ScriptedModel):
        async def complete_json(self, *args, **kwargs):
            answer = await super().complete_json(*args, **kwargs)
            if answer['operation'] == 'CLICK':
                answer['page_kind'] = 'job_description'
            return answer

    await page.route('https://**/*', serve)
    await page.goto('https://posting.invalid/posting')
    arrived = Mock()
    model = Posting([('CLICK', 'Apply now', 'none'), ('CLICK', 'Explore careers', 'none')])
    await run(page, chain=ModelChain([model], max_calls=40), arrived=arrived)
    arrived.assert_not_called()


async def test_single_option_select_placeholder_is_empty(page):
    await page.set_content('<form><label>Name<input value="Robin Example"></label>'
                           '<label>Country<select required><option value=x>Please select</option>'
                           '</select></label></form>')
    report = await agent.check_ready(worker(page))
    assert report.missing == ['Country'] and not report.ready


async def test_single_preselected_option_is_reported(page):
    await page.set_content(
        '<label>Work location<select><option selected>Remote</option></select></label>')
    current = worker(page)
    report = await agent.check_ready(current)
    assert not report.ready and report.filled == 0
    assert current.result.site_filled == ['Work location: Remote']


async def test_close_of_another_box_is_not_the_banner(page):
    """Only the banner's own "Close" replaces its "Accept"."""
    await page.set_content('''<main><div><p>We use cookies.</p><button type="button"
        onclick="window.accepted=true;this.parentElement.remove()">Accept all</button></div>
        <aside>Similar jobs <button type="button" onclick="window.other=true">Close</button></aside>
        </main>''')
    result = await run(page, [("CLICK", "Accept all", "none")])
    assert await page.evaluate("window.accepted && !window.other") and not result.report.ready


async def test_values_of_an_earlier_step_are_not_missing(page):
    """A script replaces the step in the same document: its fields are gone, not changed."""
    await page.set_content('''<main><p>Step 1 of 3</p><label>Full name<input required></label>
        <button type="button" onclick="document.querySelector('main').innerHTML=
        '<p>Step 3 of 3</p><label>Full name<input></label><button>Send application</button>'">
        Next</button></main>''')
    result = await run(page, [("TYPE_TEXT", "Full name", "name"), ("CLICK", "Next", "none")])
    assert result.report.ready and not result.report.not_read_back


async def test_field_drawn_again_without_its_value_is_named(page):
    await page.set_content("<main><label>Full name<input></label></main>")

    class Redrawn(ScriptedModel):
        async def complete_json(self, *args, **kwargs):
            answer = await super().complete_json(*args, **kwargs)
            if len(self.pages) == 2:
                await page.evaluate("document.querySelector('main').innerHTML += ''")
            return answer

    model = Redrawn([("TYPE_TEXT", "Full name", "name")])
    result = await run(page, chain=ModelChain([model], max_calls=40))
    assert result.report.not_read_back == ["Full name"] and result.stop == "needs_owner"


@pytest.mark.parametrize("shown,ready", [("Remote", True), ("Choose", False)])
async def test_list_built_from_a_button_is_read(page, shown, ready):
    await page.set_content(f'''<label>Name<input value="Robin Example"></label>
        <b id="q">Work location *</b><button type="button" aria-haspopup="listbox"
        aria-labelledby="q">{shown}</button>''')
    current = worker(page)
    current.facts = FACTS
    report = await agent.check_ready(current)
    assert report.ready is ready and report.missing == ([] if ready else ["Work location *"])
    assert ("Work location *: Remote" in current.result.site_filled) is ready


async def test_picked_option_of_a_button_list_is_ready(page):
    await page.set_content('''<b id="q">Work location *</b><button type="button" id="b"
        aria-haspopup="listbox" aria-controls="l" aria-labelledby="q"
        onclick="l.hidden=false">Choose</button>
        <div role="listbox" id="l" aria-labelledby="q" hidden>
        <div role="option" onclick="b.textContent='Remote';l.hidden=true">Remote</div></div>
        <button>Send application</button>''')
    result = await run(page, [
        ("CLICK", "Work location *", "none"), ("CLICK", "Remote", "place")])
    assert result.report.ready and result.report.filled == 1


async def test_model_wait_after_a_step_does_not_end_the_run(page):
    await page.set_content('''<main><p>Step 1 of 3</p><label>Full name<input></label>
        <button type="button" onclick="document.querySelector('main').innerHTML='Loading';
        setTimeout(()=>document.querySelector('main').innerHTML=
        '<label>Work location<input></label>'+
        '<button>Send application</button>', 400)">Next</button></main>''')
    result = await run(page, [
        ("TYPE_TEXT", "Full name", "name"), ("CLICK", "Next", "none"), ("WAIT",),
        ("TYPE_TEXT", "Work location", "place")])
    assert result.report.ready and result.report.filled == 2


async def test_owner_question_is_not_tried_again_by_the_check(page):
    await page.set_content('<label>Salary<input required></label>'
                           '<label>Name<input required></label>')
    model = ScriptedModel([("ASK_OWNER", "Salary", "needs_owner"), ("DONE",),
                           ("TYPE_TEXT", "Name", "name")])
    result = await run(page, chain=ModelChain([model], max_calls=40))
    assert result.report.missing == ["Salary"] and result.stop == "needs_owner"
    salary = next(e for e in model.pages[-1]["elements"] if e["label"] == "Salary")
    assert salary["operations"] == [] and salary["note"] == "left for the owner"


async def test_field_drawn_again_with_another_value_is_named(page):
    await page.set_content("<main><label>Full name<input></label></main>")

    class Redrawn(ScriptedModel):
        async def complete_json(self, *args, **kwargs):
            answer = await super().complete_json(*args, **kwargs)
            if len(self.pages) == 2:
                await page.evaluate("document.querySelector('main').innerHTML = "
                                    "'<label>Full name<input value=Other></label>'")
            return answer

    result = await run(page, chain=ModelChain(
        [Redrawn([("TYPE_TEXT", "Full name", "name")])], max_calls=40))
    assert result.report.not_read_back == ["Full name"] and not result.report.ready


@pytest.mark.parametrize("after,kept", [("Remote", True), ("Office", False)])
async def test_select_drawn_again_must_agree(page, after, kept):
    def form(chosen):
        return "<label>Work location<select>" + "".join(
            f"<option{' selected' if o == chosen else ''}>{o}</option>"
            for o in ("Choose", "Remote", "Office")) + "</select></label>"

    await page.set_content(f'<label>Name<input value="Robin Example"></label><main>{form("")}</main>')
    current = worker(page)
    snap = await current.observation()
    current.remember(snap, next(a for a in snap["actions"] if a.get("value") == "Remote"), "Remote")
    await page.evaluate("html => document.querySelector('main').innerHTML = html", form(after))
    assert (await agent.check_ready(current)).not_read_back == ([] if kept else ["Work location"])


async def test_words_of_an_open_menu_are_not_a_choice(page):
    await page.set_content('''<label>Name<input value="Robin Example"></label><div>
        <label id="q">Work location</label><input role="combobox" aria-labelledby="q"
        aria-controls="o" aria-required="true"><div id="o" role="listbox" aria-labelledby="q">
        <div role="option">Remote</div><div role="option">Office</div></div></div>''')
    result = await run(page, [("CLICK", "Remote", "place")])
    assert not result.report.ready


@pytest.mark.parametrize("shown,kind", [
    ("", None), ("robin-cv.pdf", True), ("Upload failed", None)])
async def test_cv_must_still_be_attached(page, shown, kind):
    await page.set_content(f'''<label>Name<input value="Robin Example"></label>
        <label>CV<input type="file"></label><p>{shown}</p>''')
    current = worker(page)
    snap = await current.observation()
    current.attached_names[agent._identity(snap, snap["uploads"][0])] = "robin-cv.pdf"
    current.result.uploads.append("cv")
    report = await agent.check_ready(current)
    assert report.cv is bool(kind) and report.ready is bool(kind)


async def test_required_letter_without_browser_validation(page):
    await page.set_content('''<form novalidate><label>Name<input value="Robin Example"></label>
        <label>Cover letter<input type="file" required></label></form>''')
    assert (await agent.check_ready(worker(page))).missing == ["Cover letter"]


async def test_emptied_prefill_does_not_count(page):
    await page.set_content('<label>Name<input value="Robin Example"></label>')
    current = worker(page)
    await current.observation()
    await page.locator("input").evaluate("e => e.value = ''")
    report = await agent.check_ready(current)
    assert not report.ready and report.filled == 0 and current.result.site_filled == []


@pytest.mark.parametrize("name,missing", [
    ("css-1-singleValue", []), ("css-1-placeholder", ["Work location"]),
    ("select__help", ["Work location"])])
async def test_prefilled_searchable_list(page, name, missing):
    await page.set_content(f'''<label>Name<input value="Robin Example"></label><div>
        <label id="q">Work location</label><div class="{name}">Remote</div>
        <input role="combobox" aria-labelledby="q" aria-required="true"></div>''')
    assert (await agent.check_ready(worker(page))).missing == missing


async def test_answer_of_the_owner_settles_his_question(page):
    await page.set_content('''<label>Name<input value="Robin Example"></label>
        <label>Availability<input required></label>''')
    current = worker(page)
    snap = await current.observation()
    await current.leave_question(snap, next(
        a for a in snap["actions"] if a["kind"] == "fill" and a["label"] == "Availability"))
    assert (await agent.check_ready(current)).missing == ["Availability"]
    await page.get_by_label("Availability").fill("Tomorrow")
    assert (await agent.check_ready(current)).ready
    assert current.result.open_questions[0]["settled"]


async def test_consent_ticked_by_the_site_stays_a_question(page):
    await page.set_content('''<label>Name<input value="Robin Example"></label>
        <label><input type="checkbox" checked>I agree to the privacy policy</label>''')
    current = worker(page)
    snap = await current.observation()
    await current.leave_question(snap, next(
        a for a in snap["actions"] if a.get("role") == "checkbox"))
    assert not (await agent.check_ready(current)).ready


@pytest.mark.parametrize("hidden", [True, False])
async def test_only_visible_frames_need_answers(page, hidden):
    await page.set_content(f'''<label>Name<input value="Robin Example"></label>
        <iframe {"hidden" if hidden else ""}
        srcdoc="<form><label>City<input required></label></form>"></iframe>''')
    await page.frames[1].wait_for_load_state()
    assert (await agent.check_ready(worker(page))).ready is hidden


async def test_failed_writer_time_is_not_work_time(page):
    await page.set_content('<label>Name<input value="Robin Example"></label>'
                           '<label>Why this role?<textarea></textarea></label>')

    failed = [0]

    async def writer(data):
        await asyncio.sleep(0.5)
        failed[0] += 0.4
        return ""

    current = worker(page)
    current.writer, current.writer_failed_seconds = writer, lambda: failed[0]
    snap = await current.observation()
    action = next(a for a in snap["actions"] if a["label"] == "Why this role?")
    assert await current.written_text(snap, action) == ""
    assert 0.35 < current.off_seconds < 0.45


STEP_ONE = """<main><p>{0}</p><form onsubmit="return false"><label>Name<input required></label>
    <div id=nav>{1}</div></form></main><script>window.pressed=0;
    document.querySelector('#nav').addEventListener('click', () => {{pressed++;
        document.querySelector('p').textContent='Step 4 of 4';
        document.querySelector('form').innerHTML=
            '<h2>Last part</h2><label>City<input></label><button>Submit application</button>'}})
    </script>"""
NAME = ("TYPE_TEXT", "Name", "name")


@pytest.mark.parametrize("indicator,buttons", [
    ("Step 1 of 4", "<button type=button>Next</button>" * 2),
    ("Step 1 of 4", "<button type=button>Save and next</button>"),
    ("Step 1 of 4", "<button type=button>Next: Experience</button>"),
    ("Step 1 of 4", "<button type=button>Continue application</button>"),
    ("Etape 1 sur 4", "<button type=button>Passer à l'étape suivante</button>"),
    ("Schritt 1 von 4", "<button type=button>Weiter zu Schritt 2</button>"),
])
async def test_early_step_goes_on_instead_of_ready(page, indicator, buttons):
    await page.set_content(STEP_ONE.format(indicator, buttons))
    result = await run(page, [NAME, ("DONE",), ("DONE",)])
    assert await page.evaluate("pressed") == 1
    assert result.report.ready and result.submit_action["label"] == "Submit application"
    assert result.report.left_empty == ["City"]
    assert not result.clicked_submit  # the step bar proved that Next sent nothing


@pytest.mark.parametrize("steps", [[NAME, ("DONE",)], [NAME] + [("WAIT",)] * 4])
async def test_early_step_without_proof_is_the_owners(page, steps):
    await page.set_content(STEP_ONE.format("", "<button type=button>Save and next</button>"))
    result = await run(page, steps)
    assert await page.evaluate("pressed") == 0
    assert result.stop == "submit_point" and result.submit_action["label"] == "Save and next"


async def test_model_that_only_waits_does_not_end_an_early_step(page, monkeypatch):
    monkeypatch.setattr(agent.asyncio, "sleep", AsyncMock())
    await page.set_content(STEP_ONE.format("Step 1 of 4", "<button type=button>Next</button>"))
    waits = ScriptedModel([NAME] + [("WAIT",)] * 3)
    await run(page, chain=ModelChain([waits, ScriptedModel(model="second")], max_calls=40))
    assert await page.evaluate("pressed") == 1


@pytest.mark.parametrize("indicator,button,named", [
    ("Step 1 of 4", "<button type=button disabled>Next</button>", "Next"),
    ("Step 1 of 4", "<div style='position:relative'><button type=button>Next</button>"
     "<div style='position:absolute;inset:0;background:white'>Wait</div></div>", "Next"),
    ("Step 1 of 4", "", "Step 1 of 4"),
])
async def test_step_that_cannot_be_pressed_is_named(page, indicator, button, named):
    await page.set_content(STEP_ONE.format(indicator, button))
    result = await run(page, [NAME])
    assert not result.report.ready and result.report.next_step == named
    assert await page.evaluate("pressed") == 0


async def test_next_of_something_else_does_not_hide_a_last_page(page):
    await page.set_content("<form><label>Name<input></label><button type=button>Next month"
                           "</button><button>Submit</button></form><button>Next</button>")
    result = await run(page, [NAME])
    assert result.report.ready and not result.report.next_step


@pytest.mark.parametrize("field,form", [
    ("Start date *<input type=date>", "form"),
    ("Start month *<input type=month>", "form"),
    ("Years *<input type=range>", "form"),
    ("Start date<input type=date aria-required=true>", "form novalidate"),
    ("Start date<input type=date required>", "form novalidate"),
    ("Start date<input type=date required>", "div"),
])
async def test_required_field_of_an_unlisted_type_is_named(page, field, form):
    await page.set_content(f"<{form}><label>Name<input></label><label>{field}</label></form>")
    result = await run(page, [NAME])
    assert not result.report.ready
    assert [name.strip(" *") for name in result.report.missing] == [
        field.split("<")[0].strip(" *")]


async def test_filled_and_optional_dates_do_not_stop_the_owner(page):
    await page.set_content("<form><label>Name<input></label><label>Start *<input type=date "
                           "value=2027-01-04></label><label>End<input type=date></label></form>")
    result = await run(page, [NAME])
    assert result.report.ready and result.report.left_empty == ["End"]


@pytest.mark.parametrize("markup,attached", [
    ("<p>Resume *</p><button type=button>Attach resume</button>", False),
    ("<div class=zone>Drop your CV here (required)</div>", False),
    ("<div class=zone>Lebenslauf hier ablegen</div>", False),
    ("<button type=button>Attach resume (optional)</button>", None),
    ("<label>CV<input type=file onchange=\"this.value='';out.textContent="
     "'cv.pdf could not be uploaded'\"></label><p id=out></p>", False),
    ("<div><label>CV<input type=file onchange=\"out.textContent="
     "'Upload failed: file type not allowed'\"></label><p id=out></p></div>", False),
    ("<div><label>CV<input type=file onchange=\"out.textContent='cv.pdf uploaded'\"></label>"
     "<p>Files over 5 MB are not allowed</p><p id=out></p></div>", True),
])
async def test_cv_the_page_did_not_take(page, tmp_path, markup, attached):
    cv = tmp_path / "cv.pdf"
    cv.write_bytes(b"%PDF-1.4 invented")
    await page.set_content(f"<form><label>Name<input></label></form>{markup}")
    result = await run(page, [NAME], documents={"cv": cv})
    assert result.report.cv is attached
    assert result.report.ready is (attached is not False)


@pytest.mark.parametrize("markup", [
    "<div role=alert>Please enter a valid name</div>",
    "<button type=button aria-expanded=false>Additional questions (required)</button>",
    "<details><summary>More</summary><label>City *<input></label></details>",
    "<div role=tablist><button type=button role=tab aria-selected=true>You</button>"
    "<button type=button role=tab aria-selected=false>Questions</button></div>",
    "<p>Signature *</p><canvas width=200 height=60></canvas>",
    "<div aria-busy=true>Loading questions...</div>",
])
async def test_visible_sign_of_unfinished_form(page, markup):
    await page.set_content(f"<form><label>Name<input></label><div>{markup}</div></form>")
    report = (await run(page, [NAME])).report
    assert not report.ready and (report.missing or report.invalid)


@pytest.mark.parametrize("markup", [
    "<div role=alert>cv.pdf uploaded successfully</div>", "<div role=alert></div>",
    "<details><summary>Who we are</summary><p>We build robots.</p></details>",
    "<button type=button aria-expanded=false>About us</button>",
])
async def test_harmless_page_parts_do_not_stop_a_ready_form(page, markup):
    await page.set_content(f"<form><label>Name<input></label>{markup}</form>")
    assert (await run(page, [NAME])).report.ready


async def test_every_statement_of_a_list_is_asked(page):
    await page.set_content("""<form><label>Name<input></label><div>
        <label><input type=checkbox> Tick all</label>
        <label><input type=checkbox required> I certify that this is correct *</label>
        <label><input type=checkbox required> You may keep my data for 24 months *</label>
        <label><input type=checkbox> I am willing to relocate</label></div></form>""")
    result = await run(page, [NAME])
    asked = [q["question"] for q in result.open_questions]
    assert sorted(asked) == ["I am willing to relocate", "I certify that this is correct *",
                             "You may keep my data for 24 months *"]
    assert await page.locator(":checked").count() == 0


TRACKERS = """<div role=dialog aria-modal=true><p>We and our 312 partners store information on your
    device to show personalised advertising.</p><button type=button onclick="window.choice='no';
    this.parentElement.remove()">Continue without accepting</button><button type=button
    onclick="window.choice='yes';this.parentElement.remove()">Accept all</button></div>
    <label>Name<input></label>"""


async def test_tracking_wall_without_the_word_cookie_is_refused(page):
    await page.set_content(TRACKERS)
    result = await run(page, [("CLICK", "Continue without accepting", "none"), NAME])
    assert await page.evaluate("choice") == "no" and result.report.ready


async def test_tracking_wall_is_not_accepted(page):
    await page.set_content(TRACKERS)

    class Accepts(ScriptedModel):
        async def complete_json(self, text, schema, **kwargs):
            answer = await super().complete_json(text, schema, **kwargs)
            listed = next((e for e in self.pages[-1]["elements"] if e["label"] == "Accept all"),
                          None)
            assert listed is None or "CLICK" not in listed["operations"]
            return answer

    await run(page, chain=ModelChain([Accepts()], max_calls=40))
    assert await page.evaluate("window.choice") is None


@pytest.mark.parametrize("label,kind", [
    ("Lebenslauf (PDF)*", "cv"), ("Lebenslauf hochladen", "cv"), ("Anschreiben", "letter"),
    ("Motivationsschreiben", "letter"),
])
async def test_german_document_names(label, kind):
    assert agent._document({"label": label}, {"cv": 1, "letter": 1}) == kind


@pytest.mark.parametrize("target,kind", [
    (dict(input_id="x9f6", nearby_text="Votre CV *"), "cv"),
    (dict(name="file_1", nearby_text="Cover letter"), "letter"),
    (dict(name="portfolio", nearby_text="CV"), None),
    (dict(label="Portfolio", input_id="x9", nearby_text="CV"), None),
    (dict(input_id="x9f6", nearby_text="CV and cover letter"), None),
    (dict(label="Drop file here or Select file", around=[
        "Drop file here\nor\nSelect file",
        "Upload either DOC, DOCX, HTML, PDF, or TXT file types (5MB max)\nSelect file",
        "Make it easier by uploading your resume or CV.\nSelect file"]), "cv"),
    (dict(nearby_text="Drop file here\nor\nSelect file", around=[
        "Drop file here\nor\nSelect file", "Upload your resume or CV.\nDrop file here"]), "cv"),
    (dict(nearby_text="Drop ID here", around=["Drop ID here", "Your CV"]), None),
    (dict(label="Drop file here", around=["Drop file here", "Portfolio\nDrop file here",
                                          "Your CV was read.\nPortfolio"]), None),
    (dict(label="Drop file here", around=["CV and cover letter\nDrop file here"]), None),
    (dict(label="Portfolio", around=["Portfolio", "Your CV"]), None),
])
async def test_words_beside_a_meaningless_file_input(target, kind):
    assert agent._document(target, {"cv": 1, "letter": 1}) == kind


async def test_the_cv_goes_into_a_drop_area_that_names_no_document(page):
    """Live 2026-12-30: the first page of a job system. The input has no name of its own."""
    await page.set_content("""<h1>Lab technician</h1><div id=box><h2>Autofill with Resume</h2>
        <div><p>Make completing your application easier by uploading your resume or CV.</p>
        <div><p>Upload either DOC, DOCX, HTML, PDF, or TXT file types (5MB max)</p>
        <div><div>Drop file here</div><div>or</div><button type=button>Select file</button>
        <input type=file style="display:none"></div></div></div></div>""")
    target = await page.evaluate(f"({agent._UPLOAD_TARGET})(document.querySelector('input'))")
    assert agent._document(target, {"cv": 1, "letter": 1}) == "cv"
    await page.evaluate("""() => document.querySelector('#box').insertAdjacentHTML(
        'beforeend', '<label>Cover letter<input type=file></label>')""")
    target = await page.evaluate(f"({agent._UPLOAD_TARGET})(document.querySelector('input'))")
    assert agent._document(target, {"cv": 1, "letter": 1}) == "cv"
    assert not any("Cover letter" in text for text in target["around"])


async def test_transparent_choices_without_labels_are_answered(page):
    option = ("<span style='position:relative;padding:8px 24px'>{0}<input type=radio name=k "
              "value={0} style='position:absolute;inset:0;opacity:0;margin:0;width:100%;"
              "height:100%'></span>")
    await page.set_content("<form><div><div>Remote work? <i>*</i></div><div>"
                           + option.format("Yes") + option.format("No") + "</div></div></form>")
    result = await run(page, [("CLICK", "Yes", "place", "Remote work? *")])
    assert await page.locator("input").first.is_checked() and result.report.ready
    await page.reload()
    await page.set_content("<form><label>Name<input></label><div><div>Remote work? <i>*</i></div>"
                           "<div>" + option.format("Yes") + option.format("No") + "</div></div>")
    assert (await run(page, [NAME])).report.missing == ["Remote work? *"]


async def test_two_lists_sharing_an_id_belong_to_the_open_control(page):
    await page.set_content("""<form><label>Country *<input role=combobox aria-expanded=false
        aria-controls=pop value=France></label><span id=q>Work location *</span><button
        type=button aria-haspopup=listbox aria-expanded=false aria-labelledby="q v"
        aria-required=true onclick="this.setAttribute('aria-expanded',true);pop.hidden=false">
        <span id=v>Select an option</span></button><ul id=pop role=listbox hidden>
        <li role=option onclick="v.textContent='Remote';pop.hidden=true;document
        .querySelector('button').setAttribute('aria-expanded',false)">Remote</li></ul></form>""")
    result = await run(page, [("CLICK", "Work location * Select an option", "none"),
                              ("CLICK", "Remote", "place")])
    assert result.report.ready, result.report
    assert [a["question"] for a in result.answers_used] == ["Work location * Select an option"]


def refusing(**over):
    return {"role": "button", "full_label": "Reject all", "full_text": "Reject all",
            "surround": "Our partners use your data for advertising", **over}


def test_refusal_of_tracking_needs_name_and_words_to_agree():
    from backend.applier.harness.form_model import refuses_tracking

    assert refuses_tracking(refusing())
    assert not refuses_tracking(refusing(full_text="Accept all"))


async def test_older_model_never_ticks_the_box_that_ticks_all(page, monkeypatch):
    await page.set_content('''<fieldset><legend>Preferences</legend>
        <label><input type=checkbox id=all>Tick all</label></fieldset><label>Name<input></label>''')
    decisions = iter([("CLICK", "Tick all"), ("DONE", None)])

    async def decide(client, snap, goal, history):
        from backend.applier.harness.decide import Decision
        operation, label = next(decisions)
        action = next((a for a in snap["actions"] if a["label"] == label), None)
        return Decision(operation, action, "application_form", .99, None, .99, .99, .99, 0)

    monkeypatch.setattr(agent, "decide", decide)
    await agent.run_harness(page, goal="Fill", slots={}, documents={}, writer=None,
                            client=AsyncMock(), job_id=None)
    assert not await page.locator("#all").is_checked()


async def test_declarations_under_one_legend_are_asked_one_by_one(page):
    await page.set_content('''<form><fieldset><legend>Declarations</legend>
        <label><input type=checkbox aria-required=true>I agree to the privacy policy</label>
        <label><input type=checkbox aria-required=true>I certify that my answers are true</label>
        </fieldset><label>Name<input value="Robin Example"></label></form>''')
    result = await run(page)
    asked = " ".join(q["question"] for q in result.open_questions)
    assert len(result.open_questions) == 2 and "privacy" in asked and "certify" in asked
    assert not result.report.ready and len(result.report.missing) == 2


STEPS = '''<main><p id=count>Step 1 of 4</p><form><div id=part><label>Name<input
    aria-required=true></label><label>City<input aria-required=true></label></div>
    <button type=button onclick="window.presses=(window.presses||0)+1;%s">Next</button>
    </form></main>'''


async def test_required_field_is_not_left_behind_on_an_earlier_step(page):
    await page.set_content(STEPS % (
        "count.textContent='Step 2 of 4';part.innerHTML='<label>Other<input></label>'"))
    result = await run(page, [NAME, ("CLICK", "Next", "none"), ("DONE",), ("DONE",)])
    assert not await page.evaluate("window.presses || 0")
    assert result.stop == "needs_owner" and "City" in result.report.missing


async def test_same_step_drawn_again_is_not_pressed_twice(page):
    await page.set_content('''<main><p>Step 1 of 4</p><form onsubmit="event.preventDefault();
        window.sent=(window.sent||0)+1;const b=this.querySelector('button');
        b.replaceWith(b.cloneNode(true))"><label>Name<input></label><button>Next</button>
        </form></main>''')
    result = None
    try:
        result = await run(page, [NAME, ("CLICK", "Next", "none"), ("CLICK", "Next", "none"),
                                  ("DONE",), ("DONE",)])
    except agent.HarnessBlocked as exc:
        result = exc.result
    assert await page.evaluate("window.sent") == 1
    assert result.clicked_submit


async def test_press_without_reaction_warns_and_stays_in_doubt(page):
    said = []

    async def notify(kind, text):
        said.append(text)

    await page.set_content(('<style>input{color:red}</style>' + STEPS % "0").replace(
        '<label>City<input aria-required=true></label>', ''))
    agent_wait = agent._ADVANCE_WAIT_S
    agent._ADVANCE_WAIT_S = 0.3
    try:
        result = await run(page, [NAME, ("CLICK", "Next", "none")], notify=notify)
    finally:
        agent._ADVANCE_WAIT_S = agent_wait
    assert await page.evaluate("window.presses") == 1 and result.owner_pressed
    assert "did not react" in said[0] and "before you press it again" in said[0]


async def test_send_button_of_a_newsletter_does_not_hide_the_next_step(page):
    await page.set_content('''<main><p>Step 2 of 3</p><form><label>Name<input
        value="Robin Example"></label><button type=button>Next</button></form></main>
        <footer><form><label>Newsletter<input></label><button>Submit</button></form></footer>''')
    report = await agent.check_ready(worker(page))
    assert not report.ready and report.next_step == "Next"


async def test_alert_about_a_refused_cv_is_not_good_news(page):
    await page.set_content('''<form><label>Name<input value="Robin Example"></label></form>
        <div role=alert>Your CV could not be uploaded.</div>''')
    report = await agent.check_ready(worker(page))
    assert not report.ready and any("could not" in text for text in report.invalid)


@pytest.mark.parametrize("option,meaning,value,guessed", [
    ("Madame", "First name", "Robin", True), ("Mr.", "Full name", "Robin Example", True),
    ("Mr/Ms", "First name", "Robin", True), ("Frau", "Full name", "Robin Example", True),
    ("Weiblich", "First name", "Robin", True),
    ("Madame", "Civilité", "Mme", False), ("Ms", "Title", "Ms", False),
    ("Frau", "How to address me", "Frau", False),
    ("France", "Country", "France", False), ("Master's degree", "Education", "MSc", False),
    # An honorific option must match the stored honorific: a stored "Ms" never fills "Mrs"/"Miss",
    # "Mme" fills "Madame", and a gender word is still inferred from the title fact.
    ("Mrs.", "Title", "Ms", True), ("Ms.", "Title", "Ms", False),
    ("Miss", "Title", "Ms", True), ("Female", "Title", "Ms", False),
    ("Mrs.", "Civilité", "Madame", True), ("Mademoiselle", "Civilité", "Madame", True),
    ("Monsieur", "Title", "M", False),
])
def test_title_needs_a_fact_that_states_it(option, meaning, value, guessed):
    from backend.applier.harness.form_model import guesses_title

    assert guesses_title(option, Fact("f", meaning, value)) is guessed


@pytest.mark.parametrize("control,label", [
    ("""<div role=radiogroup aria-label="Civilité"><label><input type=radio name=t required>Madame
        </label><label><input type=radio name=t>Monsieur</label></div>""", "Madame"),
    ("""<label>Civilité<select required><option value="">-</option><option>Madame</option>
        <option>Monsieur</option></select></label>""", None),
])
async def test_title_is_not_guessed_from_the_name(page, control, label):
    await page.set_content(f"<form>{control}<label>Name<input value='Robin Example'></label></form>")
    step = ("CLICK", label, "name") if label else ("SELECT", "Civilité", "name", None, "Madame")
    result = await run(page, [step])
    assert not await page.evaluate("""!![...document.querySelectorAll('input[type=radio]')]
        .some(e=>e.checked) || !!document.querySelector('select')?.value""")
    assert [q["question"] for q in result.open_questions] == ["Civilité"]
    assert result.stop == "needs_owner"


# --- Second review: a wrong "ready", a second press, a consent, a changed value ---

SEND = "<button type=submit>Submit application</button>"
NAME_FIELD = "<label>Name<input name=n></label>"
FORM = '<form onsubmit="event.preventDefault();window.sent=(window.sent||0)+1">{}</form>'
MORE_FACTS = [Fact("name", "Full name", "Robin Example"), Fact("phone", "Phone", "+33 6 12 34 56 78"),
              Fact("work", "Authorised to work in France", "Yes"),
              Fact("exp", "Years of experience", "3.5"), Fact("move", "Ready to relocate", "Yes")]


async def run_facts(page, steps, notify=None, facts=MORE_FACTS, **kwargs):
    model = ScriptedModel(steps)
    if kwargs.pop("posting", False):
        answer = model.complete_json

        async def posting(*args, **kw):
            return {**await answer(*args, **kw), "page_kind": "job_description"}

        model.complete_json = posting
    try:
        return await agent.run_harness(
            page, goal="", slots={}, documents=kwargs.pop("documents", {}), writer=None, client=None,
            job_id=None, chain=ModelChain([model], max_calls=40), facts=facts, notify=notify)
    except agent.HarnessBlocked as exc:
        return exc.result


@pytest.mark.parametrize("field,named", [
    ("<div><label>Phone <span>✱</span><input></label></div>", "Phone ✱"),
    ("<label>Phone ＊<input></label>", "Phone ＊"),
    ("<label>Téléphone (obligatoire)<input></label>", "Téléphone (obligatoire)"),
    ("<label>Phone (required)<input></label>", "Phone (required)"),
    ("<label>Telefon (Pflichtfeld)<input></label>", "Telefon (Pflichtfeld)"),
    ('<label>Phone<input placeholder="Required"></label>', "Phone"),
    ("<div><label for=p>Phone</label><span>*</span><br><input id=p></div>", "Phone"),
    ("<p>Tous les champs sont obligatoires.</p><label>Téléphone<input></label>", "Téléphone"),
    ("<p>All fields are required.</p><label>Phone<input></label>", "Phone"),
    ("<p>Alle Felder sind Pflichtfelder.</p><label>Telefon<input></label>", "Telefon"),
    ("<div><label>Notice period *</label><div tabindex=0>Please select</div></div>", "Notice period *"),
    ("<label>Pays *<select><option>Pays</option><option>France</option></select></label>", "Pays *"),
    ("<label>Contrat *<select><option>Non renseigné</option><option>CDI</option></select></label>",
     "Contrat *"),
    ("<div><label id=l>Notice *</label><button type=button aria-haspopup=listbox "
     "aria-labelledby=l>Non renseigné</button></div>", "Notice *"),
])
async def test_required_field_is_recognised(page, field, named):
    await page.set_content(FORM.format(NAME_FIELD + field + SEND))
    report = (await run_facts(page, [NAME])).report
    assert not report.ready and report.missing == [named]


@pytest.mark.parametrize("field", [
    "<p>Not all fields are required.</p><label>Phone<input></label>",
    "<p>All fields marked with * are required.</p><label>Phone<input></label>",
    "<p>All fields are required unless marked optional.</p><label>Phone (optional)<input></label>",
    "<label>Phone (not required)<input></label>",
    "<label>Work permit *<select><option>Robin Example</option><option>B</option></select></label>",
    "<p>* Required</p><p>We pay from 40 000 € *</p><label>Phone<input></label>",
])
async def test_optional_field_does_not_stop_the_owner(page, field):
    await page.set_content(field.partition("<label")[0] + FORM.format(
        NAME_FIELD + "<label" + field.partition("<label")[2] + SEND))
    assert (await run_facts(page, [NAME])).report.ready


async def test_one_ticked_box_answers_a_required_group(page):
    await page.set_content(FORM.format(
        NAME_FIELD + "<fieldset><legend>Days * (at least one)</legend><label><input type=checkbox>"
        "Monday</label><label><input type=checkbox checked>Tuesday</label></fieldset>" + SEND))
    assert (await run_facts(page, [NAME])).report.ready


async def test_fields_cut_from_a_long_list_are_named(page, monkeypatch):
    options = "".join(f"<option>Country {i}</option>" for i in range(70))
    lists = "".join(f"<label>List {k}<select><option value=''>-</option>{options}</select></label>"
                    for k in range(5))
    await page.set_content(FORM.format(NAME_FIELD + lists + "<br><label>Phone *<input></label>" + SEND))
    report = (await run_facts(page, [NAME])).report
    assert not report.ready and "Phone *" in report.missing[0]


async def test_disabled_send_button_is_not_ready(page):
    await page.set_content(FORM.format(NAME_FIELD + SEND.replace("<button", "<button disabled")))
    report = (await run_facts(page, [NAME])).report
    assert not report.ready and "disabled" in report.missing[0]


@pytest.mark.parametrize("indicator,button,named", [
    ("<p>Étape 1 sur 3</p>", "Valider", "Étape 1 sur 3"),
    ("<ol><li aria-current=step>Kontakt</li><li>Dokumente</li><li>Absenden</li></ol>", "Speichern",
     "Dokumente"),
    ("<p>Step 1 of 2</p>", "Send", "Step 1 of 2"),
])
async def test_counter_and_later_steps_come_before_the_button(page, indicator, button, named):
    await page.set_content(FORM.format(indicator + NAME_FIELD + f"<button>{button}</button>"))
    report = (await run_facts(page, [NAME])).report
    assert not report.ready and report.next_step == named


@pytest.mark.parametrize("button", ["Nächster Schritt", "Passer à la suite", "Étape suivante"])
async def test_other_words_for_next_are_not_ready(page, button):
    await page.set_content(FORM.format(NAME_FIELD + f"<button>{button}</button>"))
    result = await run_facts(page, [NAME])
    assert result.stop == "submit_point" and result.submit_action["label"] == button
    assert not await page.evaluate("window.sent || 0")


@pytest.mark.parametrize("indicator", [
    "<p>Étape 1 sur 3</p><h2>Dépôt du dossier</h2><p>Puis échange téléphonique et rencontre</p>",
    "<ol><li aria-current=step>Votre candidature</li><li>Entretien</li></ol>",
])
async def test_steps_of_the_recruitment_do_not_stop_a_ready_form(page, indicator):
    await page.set_content(FORM.format(indicator + NAME_FIELD + SEND))
    assert (await run_facts(page, [NAME])).report.ready


@pytest.mark.parametrize("extra,text", [
    (' aria-describedby=er oninput="er.textContent=\'Numéro invalide\'"', "Numéro invalide"),
    (' oninput="er.textContent=\'Please enter your name as in your passport\'"', "Please enter"),
    (' oninput="er.className=\'error\';er.textContent=\'Déjà connu\'"', "Déjà connu"),
])
async def test_error_text_beside_a_field_is_not_ready(page, extra, text):
    await page.set_content(FORM.format(
        f"<label>Name<input{extra}></label><span id=er></span>" + SEND))
    report = (await run_facts(page, [NAME])).report
    assert not report.ready and text in report.invalid[0]


async def test_hints_and_counters_beside_a_field_are_no_errors(page):
    await page.set_content('<h1 style="color:red">Acme</h1>' + FORM.format(
        '<label>Name<input oninput="c.textContent=\'13 of 80 characters, please be brief\'"></label>'
        '<span id=c></span><small>Format: as in your passport</small>' + SEND))
    assert (await run_facts(page, [NAME])).report.ready


@pytest.mark.parametrize("message,attached", [
    ("Only PDF files are accepted", False), ("Seuls les fichiers DOCX sont acceptés", False),
    ("Virus scan pending", False), ("12 KB Remove", True), ("uploaded", True),
])
async def test_emptied_file_input_needs_a_plain_file_name(page, tmp_path, message, attached):
    cv = tmp_path / "cv_robin.pdf"
    cv.write_bytes(b"%PDF-1.4 x")
    await page.set_content(FORM.format(
        NAME_FIELD + '<div><label>CV *<input type=file onchange="this.value=\'\';'
        f'er.textContent=\'cv_robin.pdf {message}\'"></label><span id=er></span></div>' + SEND))
    report = (await run_facts(page, [NAME], documents={"cv": cv})).report
    assert report.cv is attached and report.ready is attached


@pytest.mark.parametrize("box", [
    "Je donne mon accord pour l'étude de mon profil", "Je suis d'accord pour le partage au groupe",
    "Ich willige ein, dass meine Bewerbung geteilt wird", "Hiermit willige ich ein",
    "Je m'engage à fournir des documents authentiques",
    "I am aware that false statements lead to dismissal",
])
async def test_grouped_statement_is_never_ticked(page, box):
    await page.set_content(FORM.format(
        NAME_FIELD + f"<fieldset><legend>Choices</legend><label><input type=checkbox>{box}</label>"
        "<label><input type=checkbox>Ready to relocate</label></fieldset>" + SEND))
    result = await run_facts(page, [NAME, ("CLICK", box, "move")])
    assert await page.locator("input:checked").count() == 0 and not result.report.ready


async def test_grouped_box_with_its_own_proof_is_ticked(page):
    await page.set_content(FORM.format(
        NAME_FIELD + "<fieldset><legend>Choices</legend><label><input type=checkbox>Ready to relocate"
        "</label><label><input type=checkbox>Own car</label></fieldset>" + SEND))
    result = await run_facts(page, [NAME, ("CLICK", "Ready to relocate", "move")])
    assert await page.locator("input:checked").count() == 1 and result.report.ready


@pytest.mark.parametrize("question", [
    "Do you authorize us to contact your current employer?",
    "Autorisez-vous la prise de références auprès de vos anciens employeurs ?",
    "Do you require sponsorship to be authorized to work here?",
])
async def test_permission_and_visa_are_not_proved_by_the_right_to_work(page, question):
    await page.set_content(FORM.format(
        NAME_FIELD + f"<fieldset><legend>{question}</legend><label><input type=radio name=a>Yes"
        "</label><label><input type=radio name=a>No</label></fieldset>" + SEND))
    result = await run_facts(page, [NAME, ("CLICK", "Yes", "work")])
    assert await page.locator("input:checked").count() == 0 and not result.report.ready


@pytest.mark.parametrize("label", ["Unterschrift", "Type your full name to sign"])
async def test_signature_field_is_the_owners(page, label):
    await page.set_content(FORM.format(f"<label>{label}<input></label>" + SEND))
    result = await run_facts(page, [("TYPE_TEXT", label, "name")])
    assert await page.locator("input").input_value() == "" and result.open_questions


@pytest.mark.parametrize("text,button", [
    ("Wenn Sie auf Weiter klicken, stimmen Sie unseren Bedingungen zu.", "Weiter"),
    ("Indem Sie fortfahren, akzeptieren Sie die Hinweise.", "Weiter"),
    ("En validant cette étape, vous acceptez nos conditions.", "Suivant"),
    ("Continuing means you agree to our Terms.", "Next"),
])
async def test_pressing_that_agrees_is_the_owners(page, text, button):
    await page.set_content(FORM.format(
        f"<p>Step 1 of 4</p>{NAME_FIELD}<p>{text}</p><button>{button}</button>"))
    result = await run_facts(page, [NAME])
    assert not await page.evaluate("window.sent || 0") and result.stop == "submit_point"


@pytest.mark.parametrize("label", [
    "Candidature express", "J'envoie ma candidature", "Bewerbung abschließen", "Übermitteln",
    "Quick application", "Je me lance"])
async def test_unknown_button_on_a_page_without_fields_is_the_owners(page, label):
    said = []

    async def notify(kind, text):
        said.append(text)

    await page.set_content(f'<h1>Engineer</h1><p>Your profile: Robin Example, cv.pdf</p>'
                           f'<button type=button onclick="window.sent=1">{label}</button>')
    result = await run_facts(page, [("CLICK", label, "none")], notify=notify, posting=True)
    assert not await page.evaluate("window.sent || 0")
    assert result.stop == "submit_point" and 'press' in said[0].lower() and label in said[0]


async def test_script_link_beside_a_posting_is_passed_over(page):
    await page.set_content('<a href="#" onclick="window.pressed=1">Share</a><button type=button '
                           'onclick="document.body.innerHTML=later.innerHTML">Close</button>'
                           f'<template id=later>{FORM.format(NAME_FIELD + SEND)}</template>')
    result = await run_facts(page, [("CLICK", "Share", "none"), ("CLICK", "Close", "none"), NAME],
                             posting=True)
    assert not await page.evaluate("window.pressed || 0")
    # "Close" counted as a doubt until the form appeared.
    assert result.report.ready and not result.maybe_sent


THANKS = ('<main id=m><form id=f><h2>Kontakt</h2>' + NAME_FIELD + '<button>Weiter</button></form>'
          '</main><script>f.addEventListener("submit",e=>{e.preventDefault();window.sent=1;'
          'm.innerHTML="<h1>Geschafft! Wir melden uns.</h1>%s"})</script>')


@pytest.mark.parametrize("header,after", [
    ("<header><label>Sprache<select><option>Deutsch</option><option>English</option></select>"
     "</label></header>", ""),
    ("<header><form><label>Stadt<input></label></form></header>", ""),
    ("", "<form><label>Newsletter E-Mail<input type=email></label></form>"),
])
async def test_leftover_field_after_the_owner_pressed_is_not_ready(page, header, after):
    async def press(kind, text):
        await page.get_by_role("button", name="Weiter").click()

    await page.set_content(header + THANKS % after)
    result = await run_facts(page, [NAME], notify=press)
    assert await page.evaluate("window.sent") == 1
    assert result.clicked_submit and result.form_gone and not result.report.ready


async def test_step_that_moved_after_the_owner_pressed_is_ready_again(page):
    async def press(kind, text):
        await page.get_by_role("button", name="Next").click()

    await page.set_content('''<main id=m><p>Step 1 of 2</p><label>Name<input></label><button
        type=button onclick="m.innerHTML='<p>Step 2 of 2</p><label>Phone<input></label><button>Send'+
        '</button>'">Next</button></main>''')
    result = await run_facts(page, [NAME, ("DONE",), ("TYPE_TEXT", "Phone", "phone")], notify=press)
    assert result.report.ready and not result.clicked_submit


@pytest.mark.parametrize("before,script", [
    # A tick makes the page another one than the model saw, and three such turns in a row end
    # the run. At 700 ms a loaded machine did that before the press; 3 s leave a turn room, and
    # the clock still runs before the press and three times during the wait after it.
    ("<p>Step 1 of 4 - <span id=t>14:59</span> left</p>",
     "let s=59;setInterval(()=>{t.textContent='14:'+(--s)},3000);"),
    ("<p>Step 1 of 4</p><p id=t></p>",
     "x.addEventListener('click',()=>{t.textContent='Step 1 of 4: try again ('+presses+')'});"),
    ("<p>Step 1 of 4</p>", "x.addEventListener('click',()=>{location.hash='s'+presses;"
     "const f=document.createElement('iframe');f.srcdoc='x';document.body.append(f)});"),
    ("<ol><li aria-current=step id=t>Contact</li><li>Experience</li></ol>",
     "x.addEventListener('click',()=>{t.textContent='Contact (error '+presses+')'});"),
])
async def test_button_is_pressed_once_while_the_step_stays(page, before, script):
    await page.set_content(f"{before}{NAME_FIELD}<button type=button id=x>Next</button><script>"
                           "window.presses=0;x.addEventListener('click',()=>{presses++});"
                           f"{script}</script>")
    result = await run_facts(page, [NAME] + [("CLICK", "Next", "none")] * 4)
    assert await page.evaluate("presses") == 1
    assert result.clicked_submit and result.stop == "submit_point"
    if "setInterval" in script:
        assert await page.evaluate("t.textContent") != "14:59"  # The clock did run meanwhile.


async def test_a_press_that_the_page_took_back_does_not_count(page, monkeypatch):
    """Seen live 2026-12-30: the site drew the step anew before the press, and "Next" was left
    to the owner as pressed before. Nothing had been pressed."""
    real, refused = agent.act, []

    async def act(tab, snap, action, *args, **kwargs):
        if action["label"] == "Next" and not refused:
            refused.append(action)
            raise agent.StalePage("Target changed under the mouse. Observe again.")
        return await real(tab, snap, action, *args, **kwargs)

    monkeypatch.setattr(agent, "act", act)
    await page.set_content(STEP_ONE.format("Step 1 of 4", "<button type=button>Next</button>"))
    result = await run(page, [NAME] + [("CLICK", "Next", "none")] * 2 + [("DONE",)] * 2)
    assert refused and await page.evaluate("pressed") == 1
    assert result.report.ready and result.submit_action["label"] == "Submit application"


@pytest.mark.parametrize("typed,shown,kept", [
    ("3.5", "35", False), ("3.5", "3,5", True), ("3.5 years", "35 years", False),
    ("52000", "52 000 €", True), ("52000", "52.000", True), ("52000", "5200", False),
    ("6", "16", False), ("6", "6 years", True), ("01234", "1234", False),
    ("+33 6 12 34 56 78", "+49 33 6 12 34 56 78", False),
    ("+33 6 12 34 56 78", "+49 6 12 34 56 78", False),
    ("+33 6 12 34 56 78", "06 12 34 56 78", True), ("+33 6 12 34 56 78", "0033612345678", True),
    ("+33 6 12 34 56 78", "+33 (0)6 12 34 56 78", True), ("+33 6 12 34 56 78", "+33 6 12 3", False),
    ("Nantes", "Nantes, France", True), ("Robin Example", "Robin", False),
])
async def test_only_a_reformatted_value_is_kept(typed, shown, kept):
    assert agent._kept(typed, shown) is kept


async def test_link_to_another_page_leaves_no_doubt(page):
    async def fulfill(route):
        form = route.request.url.endswith("/form")
        await route.fulfill(content_type="text/html", body=FORM.format(NAME_FIELD + SEND) if form else
                            '<h1>Engineer</h1><p>Details</p><a href="/form">Open</a>')

    await page.route("https://jobs.invalid/**", fulfill)
    await page.set_content('<a href="https://jobs.invalid/two">Engineer</a>')
    seen = await run_facts(page, [("CLICK", "Engineer", "none")], posting=True)
    assert not seen.maybe_sent and not seen.clicked_submit
    result = await run_facts(page, [("CLICK", "Open", "none"), NAME], posting=True)
    assert result.report.ready


async def test_later_step_settles_a_choice_that_opened_a_page(page):
    parts = {"/a": "<p>Step 1 of 3</p><label>Office<select onchange=\"location.href='/b'\"><option>"
                   "</option><option>Remote</option></select></label>",
             "/b": "<p>Step 1 of 3</p>" + NAME_FIELD + "<button type=button onclick=\"location.href="
                   "'/c'\">Next</button>",
             "/c": "<p>Step 3 of 3</p><label>Phone<input></label>" + SEND}

    async def fulfill(route):
        await route.fulfill(content_type="text/html",
                            body=parts["/" + route.request.url.rsplit("/", 1)[1]])

    await page.route("https://jobs.invalid/**", fulfill)
    await page.goto("https://jobs.invalid/a")
    place = [*MORE_FACTS, Fact("place", "Work location", "Remote")]
    result = await run_facts(page, [("SELECT", "Office", "place", None, "Remote"), NAME, ("DONE",),
                                    ("TYPE_TEXT", "Phone", "phone")], facts=place)
    assert result.report.ready and not result.maybe_sent


# --- Third review ---

@pytest.mark.parametrize("field", [
    '<label for=p>Phone <span style="position:absolute;width:1px;height:1px;overflow:hidden">'
    "Required</span></label><input id=p>",
    '<label for=p>Phone <img alt="Required" width=6 height=6></label><input id=p>',
    '<label for=p>Phone <i class="fa fa-asterisk"></i></label><input id=p>',
    "<style>.i:before{content:'\\f069'}</style><label for=p>Phone <i class=i></i></label><input id=p>",
    '<button type=button aria-haspopup=listbox aria-label="Phone Select One Required">Select One</button>',
])
async def test_drawn_or_spoken_mark_makes_a_field_required(page, field):
    await page.set_content(FORM.format(NAME_FIELD + field + SEND))
    report = (await run_facts(page, [NAME])).report
    assert not report.ready and "Phone" in report.missing[0]


@pytest.mark.parametrize("note", [
    "<div><h2>Apply</h2><p>Required fields are marked with *</p></div>",
    "<div><h2>Postuler</h2><p>Les champs obligatoires sont indiqués par un *</p></div>",
    "<div><div>Application questions (required)</div><p>Tell us about you.</p></div>",
    "<p>All fields with an asterisk are required.</p>",
    "<p>Alle Felder mit Sternchen sind Pflichtfelder.</p>",
])
async def test_note_about_required_fields_is_no_field(page, note):
    await page.set_content(FORM.format(note + NAME_FIELD + "<label>Website<input></label>" + SEND))
    assert (await run_facts(page, [NAME])).report.ready


async def test_star_before_a_label_belongs_to_that_label(page):
    await page.set_content(FORM.format(
        "<span>*</span><label for=a>Name</label><input id=a><br><label for=m>Middle name</label>"
        "<input id=m><span>*</span><label for=c>City</label><input id=c>" + SEND))
    assert (await run_facts(page, [NAME])).report.missing == ["City"]


@pytest.mark.parametrize("error", [
    '<p id=er hidden style="color:oklch(0.577 0.245 27.325)">Not in our books</p>',
    "<p id=er hidden class=errorMessage>Not in our books</p>",
    "<p id=er hidden>Enter a valid name</p>",
])
async def test_error_in_any_notation_is_not_ready(page, error):
    await page.set_content(FORM.format(
        '<label>Name<input oninput="er.hidden=false"></label>' + error + SEND))
    assert not (await run_facts(page, [NAME])).report.ready


@pytest.mark.parametrize("extra", [
    '<small class="text-danger">* champs obligatoires</small>',
    "<style>.h{display:none}div:focus-within .h{display:block}</style>"
    "<p class=h>Please include your middle name</p>",
])
async def test_legend_and_focus_hint_are_no_errors(page, extra):
    await page.set_content(FORM.format(f"<div><label>Name<input></label>{extra}</div>" + SEND))
    assert (await run_facts(page, [NAME])).report.ready


@pytest.mark.parametrize("message,kept,attached", [
    ("cv_robin.pdf has been added to your application", False, True),
    ("cv_robin.pdf a bien été ajouté à votre candidature", False, True),
    ("cv_robin.pdf has not been added to your application", False, False),
    ("cv_robin.pdf n'a pas été ajouté à votre candidature", False, False),
    ("Couldn't auto-read resume.", True, True), ("Couldn't read resume.", True, False),
])
async def test_sentence_about_the_attached_file(page, tmp_path, message, kept, attached):
    cv = tmp_path / "cv_robin.pdf"
    cv.write_bytes(b"%PDF-1.4 x")
    await page.set_content(FORM.format(
        NAME_FIELD + '<div><label>CV *<input type=file></label><span id=er></span></div>' + SEND))
    await page.evaluate("""([message,kept]) => document.querySelector('[type=file]')
        .addEventListener('change',e=>{ if(!kept) e.target.value=''; er.textContent=message; })""",
                        [message, kept])
    report = (await run_facts(page, [NAME], documents={"cv": cv})).report
    assert report.cv is attached and report.ready is attached


@pytest.mark.parametrize("counter", ["Question 1 of 8", "Part 1 of 3", "Partie 1 sur 3", "Teil 1 von 3"])
async def test_any_counter_that_goes_on_is_not_ready(page, counter):
    await page.set_content(FORM.format(f"<p>{counter}</p>{NAME_FIELD}<button type=button>Submit</button>"))
    report = (await run_facts(page, [NAME])).report
    assert not report.ready and report.next_step == counter


async def test_only_an_unknown_button_is_not_ready(page):
    await page.set_content(FORM.format(
        f"<h2>Kontakt</h2>{NAME_FIELD}<button type=button>Zu den Unterlagen</button>"))
    report = (await run_facts(page, [NAME])).report
    assert not report.ready and report.next_step == "Zu den Unterlagen"


@pytest.mark.parametrize("text,button", [
    ("Le clic sur Suivant vaut acceptation de nos conditions générales.", "Suivant"),
    ("Clicking Next constitutes acceptance of our Terms of Use.", "Next"),
])
async def test_pressing_that_counts_as_acceptance_is_the_owners(page, text, button):
    await page.set_content(FORM.format(
        f"<p>Step 1 of 4</p>{NAME_FIELD}<p>{text}</p><button>{button}</button>"))
    result = await run_facts(page, [NAME])
    assert not await page.evaluate("window.sent || 0") and result.stop == "submit_point"


@pytest.mark.parametrize("box", ["Text me on my phone", "Share my phone with partners",
                                 "Phone calls in the evening"])
async def test_phone_number_proves_no_box(page, box):
    await page.set_content(FORM.format(
        NAME_FIELD + f"<fieldset><legend>Choices</legend><label><input type=checkbox>{box}</label>"
        "<label><input type=checkbox>Permis B</label></fieldset>" + SEND))
    await run_facts(page, [NAME, ("CLICK", box, "phone")])
    assert await page.locator("input:checked").count() == 0


SWITCH = ("<div id=r>{}</div><template id=t>{}</template><script>r.querySelector('button')"
          ".addEventListener('click',()=>{{r.innerHTML=t.innerHTML}})</script>")
PHONE_STEP = "<label>Phone<input></label><label>City<input></label>"


@pytest.mark.parametrize("first,button,then,ready", [
    ("<h1>Engineer</h1>", "Apply for this job", NAME_FIELD + PHONE_STEP + SEND, True),
    (NAME_FIELD, "Next", PHONE_STEP + SEND, True),
    ("<p>Schritt 1 von 2</p>" + NAME_FIELD, "Weiter",
     "<p>Schritt 2 von 2</p><h1>Geschafft! Deine Unterlagen liegen jetzt bei uns.</h1>"
     "<label>Phone<input></label><button>Feedback senden</button>", False),
    ("<p>Schritt 1 von 2</p>" + NAME_FIELD, "Weiter",
     "<p>Schritt 2 von 2</p><h1>Bis bald</h1><label>Phone<input></label>"
     "<button>Feedback senden</button>", False),
    (NAME_FIELD, "Next", "<h1>See you</h1><label>Phone<input></label><button>Send</button>", False),
])
async def test_owner_press_is_settled_only_by_the_application(page, first, button, then, ready):
    async def press(kind, text):
        if kind == "advance":
            await page.get_by_role("button", name=button).click()

    await page.set_content(SWITCH.format(
        FORM.format(first + f"<button type=button>{button}</button>"), FORM.format(then)))
    steps = [NAME, ("DONE",), ("TYPE_TEXT", "Phone", "phone")]
    if "Engineer" in first:
        steps.insert(0, ("CLICK", button, "none"))
    result = await run_facts(page, steps, notify=press, posting="Engineer" in first)
    assert bool(result.report and result.report.ready) is ready
    assert result.clicked_submit is not ready


@pytest.mark.parametrize("typed,shown,kept", [
    ("52000", "EUR 52,000", True), ("52000", "€52,000", True), ("52000", "CHF 5,200", False),
])
async def test_currency_before_the_number_is_only_format(typed, shown, kept):
    assert agent._kept(typed, shown) is kept


# --- Fourth review ---


@pytest.mark.parametrize("question,yes,ticked", [
    ("Avez-vous besoin d'une autorisation de travail ?", "Oui", 0),
    ("Benötigen Sie eine Arbeitserlaubnis?", "Ja", 0),
    ("Do you have any restriction on your right to work?", "Yes", 0),
    ("Dürfen wir Ihre Arbeitserlaubnis bei der Behörde prüfen?", "Ja", 0),
    ("Peut-on vérifier votre autorisation de travail ?", "Oui", 0),
    ("May we check your right to work?", "Yes", 0),
    ("Are you happy for us to approach your employer about your right to work?", "Yes", 0),
    ("Haben Sie eine gültige Arbeitserlaubnis?", "Ja", 1),
    ("Êtes-vous autorisé(e) à travailler en France ?", "Oui", 1),
])
async def test_need_and_permission_are_not_proved_by_the_right_to_work(page, question, yes, ticked):
    await page.set_content(FORM.format(
        NAME_FIELD + f"<fieldset><legend>{question}</legend><label><input type=radio name=a>{yes}"
        "</label><label><input type=radio name=a>No</label></fieldset>" + SEND))
    await run_facts(page, [NAME, ("CLICK", yes, "work")])
    assert await page.locator("input:checked").count() == ticked


@pytest.mark.parametrize("answer,doubt", [
    ("all.innerHTML='<h1>Geschafft! Wir melden uns.</h1>'", True),
    ("all.innerHTML='<h1>See you</h1><label>Ort<input></label>'", True),
    ("setTimeout(()=>{all.innerHTML='<h1>See you</h1><label>Ort<input></label>'},400)", True),
    ("all.append('Ihre Unterlagen sind eingegangen')", True),
    ("all.append('Merci, votre CV a été reçu')", False),
    ("all.innerHTML='<form><label>Phone<input></label><button>Submit application</button></form>'", False),
])
async def test_upload_that_sends_by_script_is_never_ready(page, tmp_path, answer, doubt):
    cv = tmp_path / "cv_robin.pdf"
    cv.write_bytes(b"%PDF-1.4 x")
    await page.set_content(f"<div id=all>{FORM.format(NAME_FIELD + '<label>CV<input type=file id=u></label>' + SEND)}"
                           f'</div><script>u.addEventListener("change",()=>{{{answer}}})</script>')
    result = await run_facts(page, [("DONE",)] * 3, documents={"cv": cv})
    assert result.maybe_sent is doubt and not (doubt and result.report.ready)


@pytest.mark.parametrize("label", ["Postuler", "Jetzt bewerben", "Je postule", "Candidater"])
async def test_apply_button_of_a_posting_in_three_languages(page, label):
    said = []

    async def press(kind, text):
        said.append(text)
        await page.locator("#b").click()

    html = (f'<h1>Engineer</h1><button type=button id=b onclick="o.hidden=false">{label}</button>'
            f"<div id=o hidden>{FORM.format(NAME_FIELD + SEND)}</div>")
    await page.set_content(html)
    result = await run_facts(page, [("CLICK", label, "none"), NAME], notify=press, posting=True)
    assert label in said[0] and result.report.ready
    await page.set_content(html)
    result = await run_facts(page, [("CLICK", label, "none")], posting=True)
    assert f'press "{label}"' in _owner_message(result)


async def test_the_owner_is_told_why_a_press_is_left_to_him(page):
    """Seen live 2026-12-30: 'press "Next"' and nothing else, on a step that looked complete.
    Neither the trace nor the message said which rule kept the press."""
    await page.set_content(
        '<h1>Engineer</h1><button type=button id=b onclick="o.hidden=false">Postuler</button>'
        f"<div id=o hidden>{FORM.format(NAME_FIELD + SEND)}</div>")
    result = await run_facts(page, [("CLICK", "Postuler", "none")], posting=True)
    assert result.press_why
    assert f'press "Postuler" ({result.press_why})' in _owner_message(result)
    # A button that goes on, on a page that shows no step after it.
    await page.set_content(FORM.format(NAME_FIELD + "<button type=button>Next</button>"))
    result = await run_facts(page, [NAME, ("CLICK", "Next", "none")])
    assert result.press_why == "the page shows no step after it"
    assert 'press "Next" (the page shows no step after it)' in _owner_message(result)


@pytest.mark.parametrize("sign,button,ready", [
    ("<div>2/4</div>", "Valider", False), ("<div>4/4</div>", "Valider", True),
    ("<ol class=steps><li class=active>1. Kontakt</li><li>2. Dokumente</li></ol>", "Bestätigen", False),
    ("<ul class=tabs><li class=active>Offre</li><li>Entreprise</li></ul>", "Valider", True),
    ("<div role=progressbar aria-valuenow=33></div>", "Valider", False),
    ("<div role=progressbar aria-valuenow=75></div>", "Submit application", True),
])
async def test_weak_signs_of_a_later_step(page, sign, button, ready):
    await page.set_content("<style>[role=progressbar]{height:9px}</style>" + FORM.format(
        sign + NAME_FIELD + f"<button>{button}</button>"))
    assert (await run_facts(page, [NAME])).report.ready is ready


@pytest.mark.parametrize("html,missing", [
    ("<label>Phone<input></label><small>Angabe erforderlich</small>", True),
    ("<label>Phone (à renseigner obligatoirement)<input></label>", True),
    ("<p>Toutes les informations demandées sont requises.</p><label>Phone<input></label>", True),
    ("<p>Please complete every field.</p><label>Phone<input></label>", True),
    ("<p>Please complete all fields marked with *</p><label>Phone<input></label>", False),
    ("<p>Veuillez remplir tous les champs obligatoires</p><label>Phone<input></label>", False),
])
async def test_more_wording_of_required(page, html, missing):
    await page.set_content(FORM.format(NAME_FIELD + html + SEND))
    assert (await run_facts(page, [NAME])).report.ready is not missing


async def test_note_outside_the_frame_of_the_form(page):
    frame = escape("<!doctype html>" + FORM.format(NAME_FIELD + "<label>Phone<input></label>" + SEND))
    await page.set_content('<p>All fields are required.</p><iframe style="width:800px;height:400px" '
                           f'srcdoc="{frame}"></iframe>')
    assert (await run_facts(page, [NAME])).report.missing == ["Phone"]


@pytest.mark.parametrize("text,ready", [
    ("✓ Valid number", True), ("Merci, format valide", True), ("Format: +33 6 00 00 00 00", True),
    ("Format: invalid", False), ("Merci de saisir un format valide", False), ("Not a valid number", False),
    ("Ce numéro n existe pas", False), ("10 chiffres attendus", False), ("Too long", False),
])
async def test_good_news_beside_a_field_is_no_error(page, text, ready):
    await page.set_content(FORM.format(
        f'<label>Name<input oninput="er.textContent=\'{text}\'"></label><span id=er></span>' + SEND))
    assert (await run_facts(page, [NAME])).report.ready is ready


@pytest.mark.parametrize("message,emptied", [
    ("Votre CV cv_robin.pdf est prêt à être envoyé", True),
    ("We could not read all fields from your CV, please check them", False),
])
async def test_harmless_words_about_the_cv(page, tmp_path, message, emptied):
    cv = tmp_path / "cv_robin.pdf"
    cv.write_bytes(b"%PDF-1.4 x")
    await page.set_content(FORM.format(
        NAME_FIELD + '<div><label>CV *<input type=file id=u></label><span id=er></span></div>' + SEND))
    await page.evaluate("""([message,emptied]) => u.addEventListener('change',()=>{
        if (emptied) u.value=''; er.textContent=message; })""", [message, emptied])
    assert (await run_facts(page, [NAME], documents={"cv": cv})).report.ready


@pytest.mark.parametrize("before,after,ready", [
    ("<div><span>Reference *</span><span>ROB-123</span></div>", "", True),
    ("<div><span>Notice *</span><div tabindex=0>1 month</div></div>", "", False),
    ("", "<footer><form><label>E-mail *<input type=email required></label><button>Subscribe</button></form>"
     "</footer>", True),
])
async def test_static_value_and_footer_newsletter_are_no_missing_fields(page, before, after, ready):
    await page.set_content(FORM.format(before + NAME_FIELD + SEND) + after)
    assert (await run_facts(page, [NAME])).report.ready is ready


@pytest.mark.parametrize("text,button", [
    ("Le passage à l'étape suivante vaut acceptation des CGU.", "Suivant"),
    ("Your use of Next constitutes acceptance of the Terms.", "Next"),
    ("Next = I agree to the Terms", "Next"),
])
@pytest.mark.parametrize("outside", [False, True])
async def test_next_with_acceptance_of_terms_is_the_owners(page, text, button, outside):
    form = FORM.replace("window.sent=(window.sent||0)", "top.sent=(top.sent||0)").format(
        "<p>Step 1 of 4</p>" + NAME_FIELD + ("" if outside else f"<p>{text}</p>") + f"<button>{button}</button>")
    await page.set_content(f"<p>{text}</p><iframe style='width:800px;height:400px' srcdoc=\"{escape(form)}\">"
                           "</iframe>" if outside else form)
    result = await run_facts(page, [NAME])
    assert not await page.evaluate("window.sent || 0")
    if not outside or button == "Next":
        assert result.stop == "submit_point"


@pytest.mark.parametrize("label", ["Read more", "Voir plus"])
async def test_read_more_of_a_posting_does_not_wait_for_the_owner(page, label):
    said = []

    async def notify(kind, text):
        said.append(text)

    await page.set_content(f"<h1>Engineer</h1><button type=button>{label}</button>")
    result = await run_facts(page, [("CLICK", label, "none"), ("DONE",)], notify=notify, posting=True)
    assert not said and not result.clicked_submit and not result.maybe_sent


@pytest.mark.parametrize("label", ["Read more", "Voir plus", "Mehr anzeigen"])
async def test_a_form_behind_read_more_is_opened_and_filled(page, label):
    await page.set_content(
        f'<h1>Engineer</h1><p>We build things.</p>'
        f'<button type="button" onclick="window.opened=(window.opened||0)+1;more.hidden=false">'
        f'{label}</button><div id="more" hidden>' + FORM.format(NAME_FIELD + SEND) + '</div>')
    result = await run_facts(page, [("CLICK", label, "none"), NAME], posting=True)
    assert await page.evaluate("window.opened") == 1
    assert await page.locator("[name=n]").input_value() == "Robin Example"
    assert not await page.evaluate("window.sent || 0") and not result.clicked_submit


async def test_read_more_that_sends_something_leaves_the_doubt(page):
    """Whatever a button is called, a press that reaches a server may have sent a profile."""
    await page.set_content(
        '<h1>Engineer</h1><button type="button" '
        'onclick="fetch(`https://jobs.example.invalid/apply`,{method:`POST`}).catch(()=>0)">'
        'Read more</button>')
    result = await run_facts(page, [("CLICK", "Read more", "none"), ("DONE",)], posting=True)
    assert result.maybe_sent


async def test_read_more_is_pressed_once_and_show_less_never(page):
    await page.set_content(
        '<script>window.opened=0;window.closed=0</script><h1>Engineer</h1>'
        '<button type="button" onclick="opened++">Read more</button>'
        '<button type="button" onclick="closed++">Show less</button>'
        '<button type="button" onclick="closed++">View all</button>'
        '<a href="#about" onclick="closed++">Learn more</a>')
    await run_facts(page, [("CLICK", "Read more", "none"), ("CLICK", "Read more", "none"),
                           ("CLICK", "Show less", "none"), ("CLICK", "View all", "none"),
                           ("CLICK", "Learn more", "none")], posting=True)
    assert await page.evaluate("[opened, closed]") == [1, 0]


async def test_unnamed_field_is_reported_by_the_text_beside_it(page):
    await page.set_content(FORM.format(NAME_FIELD + "<div><b>Phone</b><span>*</span><input></div>" + SEND))
    [missing] = (await run_facts(page, [NAME])).report.missing
    assert "Phone" in missing and "textbox" not in missing


async def test_the_send_button_in_the_foot_of_the_dialog_is_the_forms(page):
    """Live 2026-12-30: it was taken for a button beside the form, and a stored file below the
    last field was named as the step that follows."""
    await page.set_content(
        f"<div role=dialog aria-modal=true><form onsubmit='return false'>{NAME_FIELD}"
        "<div role=button tabindex=0>PDF Old.pdf 2/25/2026</div></form>"
        "<footer><button type=button>Submit application</button></footer></div>")
    result = await run_facts(page, [NAME, ("DONE",)])
    assert result.report.next_step == "" and result.report.ready
