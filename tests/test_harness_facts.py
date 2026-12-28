"""The real form chain against local pages; no provider or site is contacted."""

import json
from io import BytesIO
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from PIL import Image
from playwright.async_api import async_playwright

from backend.applier.harness import agent
from backend.applier.harness.account_flow import AccountFlow
from backend.applier.harness.form_model import Fact, ModelChain, Step, numbered, owner_only
from backend.applier.harness.snapshot import observe
from backend.config import settings

pytestmark = pytest.mark.asyncio(loop_scope="module")
FACTS = [Fact("work", "Authorised to work", "Yes"), Fact("visa", "Need a visa", "No"),
         Fact("known", "Known", "Yes"), Fact("available", "Available", "Yes"),
         Fact("later", "Available at weekends", "No"),
         Fact("abroad", "Authorised to work abroad", "No"),
         Fact("skills", "Skills", "Python, SQL")]
SEND = '<button>Send application</button>'


@pytest_asyncio.fixture(scope="module")
async def browser():
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        yield browser
        await browser.close()


@pytest_asyncio.fixture(loop_scope="module")
async def page(browser):
    page = await browser.new_page(viewport={"width": 1120, "height": 780})
    await page.route("**/*", lambda route: route.abort())
    yield page
    assert await page.evaluate('window.sent ?? 0') == 0
    await page.close()


@pytest.fixture(autouse=True)
def short_handoffs(monkeypatch):
    monkeypatch.setattr(agent, "HANDOFF_TIMEOUT_S", 0.3)
    monkeypatch.setattr(agent, "_POLL_SECONDS", 0.01)
    monkeypatch.setattr(agent, "_ADVANCE_WAIT_S", 0.1)
    for name in ("decide", "pick_slot", "classify_page"):
        monkeypatch.setattr(agent, name, AsyncMock(side_effect=AssertionError(name)))


async def content(page, body):
    await page.set_content(
        '<script>window.sent=0</script><form onsubmit="sent++;return false">'
        + body + '</form>'
    )


def choice(question, name):
    return (
        f'<fieldset><legend>{question}</legend>'
        f'<label><input type="radio" name="{name}" value="Yes">Yes</label>'
        f'<label><input type="radio" name="{name}" value="No">No</label></fieldset>'
    )


class ScriptedModel:
    def __init__(self, steps=(), model="first"):
        self.model = model
        self.steps = iter(steps)
        self.pages = []
        self.images = []

    async def complete_json(self, text, schema, image=None, timeout=45):
        page = json.loads(text.split('<page_data>', 1)[1].split('</page_data>', 1)[0])
        self.pages.append(page)
        self.images.append(image)
        step = next(self.steps, ("DONE",))
        if isinstance(step, Exception):
            raise step
        operation, *args = step
        target, source, kind = "none", "none", "application_form"
        if operation not in {"DONE", "WAIT"}:
            label, source = args[:2]
            element = next(e for e in page["elements"] if e["label"] == label
                           and (len(args) < 3 or e.get("question") == args[2]))
            target = element["index"]
            if operation == "SELECT":
                target = next(o["index"] for o in element["options"] if o["label"] == args[3])
        if operation == "WAIT" and args:
            kind = args[0]
        return dict(operation=operation, target=target, value_source=source, page_kind=kind)


async def run(page, steps=(), *, models=None, facts=FACTS, **kwargs):
    chain = kwargs.pop("chain", None)
    if chain is None:
        chain = ModelChain(models or [ScriptedModel(steps)], max_calls=40)
    result = await agent.run_harness(
        page, goal="Fill the application for owner review", slots={}, documents=kwargs.pop(
            "documents", {}), writer=kwargs.pop("writer", None), client=None, job_id=None,
        chain=chain, facts=facts, **kwargs,
    )
    assert await page.evaluate("sent") == 0
    return result


async def test_opposite_questions_use_two_facts(page):
    await content(page, choice("Authorised to work?", "work")
                  + choice("Need a visa?", "visa") + SEND)
    result = await run(page, [
        ("CLICK", "Yes", "work", "Authorised to work?"),
        ("CLICK", "No", "visa", "Need a visa?"),
    ])
    assert [(a["question"], a["value"], a["fact_id"]) for a in result.answers_used] == [
        ("Authorised to work?", "Yes", "work"), ("Need a visa?", "No", "visa"),
    ]
    values = await page.locator('input:checked').evaluate_all("es=>es.map(e=>e.value)")
    assert values == ["Yes", "No"]
    assert result.chosen == ["Authorised to work?: Yes", "Need a visa?: No"]


async def test_unknown_question_is_left_and_form_continues(page):
    await content(page, '<label>Unknown<input required></label><label>Known<input></label>'
                  + SEND)
    result = await run(page, [("ASK_OWNER", "Unknown", "needs_owner"),
                             ("TYPE_TEXT", "Known", "work")])
    assert await page.get_by_label("Known", exact=True).input_value() == "Yes"
    assert result.open_questions == [dict(question="Unknown", options=[], kind="fact",
                                         required=True, settled=False)]
    assert result.needs_you == ["Unknown"]


@pytest.mark.parametrize("direct", [False, True])
async def test_consent_is_never_ticked_even_if_model_asks(page, direct):
    await content(page, '<label><input type="checkbox">I agree to privacy terms</label>' + SEND)

    class UnsafeChain:
        model = "unsafe"
        calls = 0

        async def step(self, snap, *args, **kwargs):
            self.calls += 1
            action = next(a for a in snap["actions"] if a.get("role") == "checkbox")
            return Step("application_form", "CLICK" if self.calls == 1 else "DONE",
                        action if self.calls == 1 else None, None, "work", False, self.model, 0)

    result = await run(page, [("CLICK", "I agree to privacy terms", "work")],
                       chain=UnsafeChain() if direct else None)
    assert not await page.locator('input').is_checked()
    assert len(result.open_questions) == 1
    assert result.open_questions[0]["kind"] == "consent"
    assert result.answers_used == []


@pytest.mark.parametrize("kind", ["text", "select", "radio", "upload"])
async def test_nothing_is_typed_on_unknown_host(page, tmp_path, kind):
    body, steps, documents = '<label>Known<input></label>', [("TYPE_TEXT", "Known", "work")], {}
    if kind == "select":
        body = '<label>Known<select><option></option><option>Yes</option></select></label>'
        steps = [("SELECT", "Known", "known", None, "Yes")]
    elif kind == "radio":
        body, steps = choice("Known", "known"), [("CLICK", "Yes", "known", "Known")]
    elif kind == "upload":
        body, steps = '<label>CV<input type="file"></label>', []
        path = tmp_path / 'cv.pdf'
        path.write_bytes(b'%PDF-1.4 fixture')
        documents = {"cv": path}
    # Fulfil the only navigation locally; the generated host never reaches the network.
    host = tmp_path.name.lower().replace('_', '-') + '.invalid'
    url = 'https://' + host
    await page.route(url + '/**', lambda route: route.fulfill(body='<body></body>'))
    await page.goto(url)
    await content(page, body + SEND)
    with pytest.raises(agent.HarnessBlocked, match=host):
        await run(page, steps, documents=documents, may_type=lambda url: False)
    assert await page.evaluate("sent") == 0
    assert await page.locator('input:checked').count() == 0
    if kind == "upload":
        assert await page.locator('input').evaluate('e=>e.files.length') == 0
    elif kind == "text":
        assert await page.locator('input').input_value() == ''
    elif kind == "select":
        assert await page.locator('select').input_value() == ''


@pytest.mark.parametrize("latched,code", [(False, False), (True, False), (True, True)])
async def test_no_picture_on_account_page(page, monkeypatch, latched, code):
    body = '<input autocomplete="one-time-code" aria-label="Verification code">' if code else (
        '<label>Email<input></label><label>Password<input type="password"></label>')
    await content(page, body)
    flow = AccountFlow(password=None, email="", company="")
    flow.application_started = latched
    # Keep the account page available to the decision without invoking account services.
    monkeypatch.setattr(flow, "prepare", AsyncMock(return_value=(None, [], False)))
    picture = AsyncMock(side_effect=AssertionError("private picture"))
    monkeypatch.setattr(page, "screenshot", picture)
    model = ScriptedModel()
    await run(page, models=[model], account_flow=flow)
    assert model.images == [None]


@pytest.mark.parametrize("failure", ["timeout", "no_effect"])
async def test_provider_changes_in_middle_of_form(page, failure):
    await content(page, '<label>First<input></label><label>Second<input></label>' + SEND)
    steps = [("TYPE_TEXT", "First", "work")]
    steps += [TimeoutError()] if failure == "timeout" else [("WAIT",), ("WAIT",)]
    first = ScriptedModel(steps)
    second = ScriptedModel([("TYPE_TEXT", "Second", "visa")], model="second")
    result = await run(page, models=[first, second])
    assert await page.get_by_label("First").input_value() == "Yes"
    assert await page.get_by_label("Second").input_value() == "No"
    assert result.model == "first, second"
    assert len(result.typed) == 2


async def test_picture_numbers_and_password_black_box(page, monkeypatch):
    await content(page, '<label>Experience<input></label><label>Skills<input></label>'
                  '<label>Password<input type="password"></label>' + SEND)
    drawn = []
    original = agent.draw_marks

    def marks(png, snap, **kwargs):
        drawn.append(snap)
        return original(png, snap, **kwargs)

    monkeypatch.setattr(agent, "draw_marks", marks)
    model = ScriptedModel()
    await run(page, models=[model])
    picture = Image.open(BytesIO(model.images[0])).convert('RGB')
    box = await page.locator('[type=password]').bounding_box()
    assert picture.getpixel((int(box['x'] + box['width'] / 2),
                             int(box['y'] + box['height'] / 2))) == (0, 0, 0)
    assert list(numbered(drawn[0])) == [e['index'] for e in model.pages[0]['elements']]
    assert picture.size == (1120, 780)
    colours = picture.getcolors(picture.width * picture.height)
    assert any(colour == (192, 34, 69) for _, colour in colours)


@pytest.mark.parametrize("required", [True, False])
async def test_open_question_before_next(page, required):
    await content(page, '<p>Step 1 of 4</p><label>Unknown<input '
                  + ('required' if required else '') + '></label>'
                  '<button type="button" onclick="window.moved=true;'
                  'this.form.innerHTML=\'<label>Known<input></label>'
                  '<button>Send application</button>\'">Next</button>')
    notices = []

    async def notify(kind, message):
        notices.append(message)
        assert await page.evaluate('window.moved') is None
        await page.get_by_label('Unknown').fill('Owner answer')
        await page.get_by_role('button', name='Next').click()

    result = await run(page, [("ASK_OWNER", "Unknown", "needs_owner"),
                             ("CLICK", "Next", "none"), ("TYPE_TEXT", "Known", "work")],
                       notify=notify)
    assert bool(notices) == required
    if required:
        assert result.open_questions[0]['settled'] is True
        assert 'answer' in notices[0].lower() and 'question' in notices[0].lower()
    else:  # An optional field that no fact answers stays empty and asks nobody.
        assert result.open_questions == [] and result.needs_you == []
    assert await page.get_by_label('Known').input_value() == 'Yes'


@pytest.mark.parametrize("proven", [True, False])
async def test_done_with_next_uses_send_guard(page, proven):
    await content(page, ('<p>Step 1 of 4</p>' if proven else '')
                  + '<label>Known<input value="Yes"></label>'
                  '<button type="button" onclick="this.form.innerHTML=\'<label>Last<input></label>'
                  '<button>Send application</button>\'">Next</button>')
    result = await run(page, [("DONE",), ("TYPE_TEXT", "Last", "visa")])
    if proven:
        assert await page.get_by_label('Last').input_value() == 'No'
    else:
        assert result.stop == 'submit_point'
        assert await page.get_by_label('Known').count() == 1


async def test_covered_field_is_not_complete(page):
    await content(page, '<label>Known<input></label><div style="position:fixed;inset:0"></div>')
    snap = await observe(page)
    assert snap['covered']
    flow = AccountFlow(password=None, email='', company='')
    worker = agent._Run(page, '', {}, {}, None, None, None, None, 10, None, flow)
    assert not await worker.form_complete(snap)


async def test_refused_text_becomes_open_question(page):
    await content(page, '<label>Known<input oninput="this.value=\'\'"></label>' + SEND)
    result = await run(page, [("TYPE_TEXT", "Known", "work")])
    assert result.typed == {}
    assert result.answers_used == []
    assert result.open_questions[0]['question'] == 'Known'


async def test_button_dropdown_is_opened_and_answered(page):
    await content(page, '<label id="q">Available?</label><button type="button" aria-labelledby="q" '
                  'aria-haspopup="listbox" aria-controls="opts" aria-expanded="false" '
                  'onclick="opts.hidden=false;this.setAttribute(\'aria-expanded\',\'true\')">'
                  'Choose</button><div id="opts" role="listbox" aria-labelledby="q" hidden>'
                  '<div role="option" onclick="opts.hidden=true">Yes</div></div>' + SEND)
    result = await run(page, [("CLICK", "Available?", "none"), ("CLICK", "Yes", "available")])
    assert result.answers_used[0]['question'] == 'Available?'
    assert result.answers_used[0]['value'] == 'Yes'


async def test_typeless_answer_button_is_left_for_owner(page):
    await content(page, '<fieldset><legend>Authorised to work?</legend><button>Yes</button>'
                  '<button>No</button></fieldset>' + SEND)
    result = await run(page, [("CLICK", "Yes", "work", "Authorised to work?")])
    assert result.open_questions[0]['question'] == 'Authorised to work?'
    assert result.answers_used == []


@pytest.mark.parametrize("kind", ["login_wall", "application_received", "captcha"])
async def test_false_page_kind_is_ignored(page, kind):
    await content(page, '<label>First<input></label><label>Second<input></label>' + SEND)

    class WrongKind(ScriptedModel):
        async def complete_json(self, *args, **kwargs):
            reply = await super().complete_json(*args, **kwargs)
            if reply['operation'] == 'TYPE_TEXT':
                reply['page_kind'] = kind
            return reply

    result = await run(page, models=[WrongKind([("TYPE_TEXT", "First", "work"),
                                               ("TYPE_TEXT", "Second", "visa")])])
    assert len(result.typed) == 2
    assert result.stop == 'ready'


async def test_login_handoff_ends_without_classifier(page):
    await content(page, '<p>Sign in to continue</p>')

    async def notify(kind, message):
        assert kind == 'login'
        await content(page, '<label>Known<input></label>' + SEND)

    result = await run(page, [("WAIT", "login_wall"), ("TYPE_TEXT", "Known", "work")],
                       notify=notify)
    assert len(result.typed) == 1


async def test_call_limit_reserve_at_send_button(page):
    await content(page, '<label>Known<input></label>' + SEND)
    chain = ModelChain([ScriptedModel([("TYPE_TEXT", "Known", "work")])], max_calls=10)
    result = await run(page, chain=chain)
    assert len(result.typed) == 1
    assert chain.calls == 2


async def test_written_answer_is_new(page):
    await content(page, '<label>Why this role?<textarea></textarea></label>' + SEND)
    writer = AsyncMock(return_value='A written explanation for review.')
    result = await run(page, [("TYPE_TEXT", "Why this role?", "written_answer")], writer=writer)
    assert result.answers_used == [dict(question='Why this role?', options=[],
                                        value=writer.return_value, fact_id=None, new=True)]
    assert next(iter(result.typed.values()))['source'] == 'written'
    assert writer.call_args.args[0]['label'] == 'Why this role?'


def worker(page, *, chain=None, **kwargs):
    return agent._Run(page, '', {}, {}, None, None, None, None, 20, None,
                      AccountFlow(password=None, email='', company=''), chain=chain, **kwargs)


async def test_upload_precedes_first_model_call(page, tmp_path):
    await content(page, '<label>CV<input type="file"></label>' + SEND)
    path = tmp_path / 'cv.pdf'
    path.write_bytes(b'%PDF-1.4 fixture')

    class AfterUpload(ScriptedModel):
        async def complete_json(self, *args, **kwargs):
            assert await page.locator('input').evaluate('e=>e.files.length') == 1
            return await super().complete_json(*args, **kwargs)

    result = await run(page, models=[AfterUpload()], documents={'cv': path})
    assert result.uploads == ['cv']


async def test_second_choice_replaces_first(page):
    await content(page, choice('Authorised to work?', 'work')
                  + '<label>Available<select><option></option><option>Yes</option>'
                  '<option>No</option></select></label>' + SEND)
    result = await run(page, [("CLICK", "Yes", "work", "Authorised to work?"),
                             ("CLICK", "No", "abroad", "Authorised to work?"),
                             ("SELECT", "Available", "available", None, "Yes"),
                             ("SELECT", "Available", "later", None, "No")])
    assert len(result.answers_used) == 2
    assert [a['value'] for a in result.answers_used] == ['No', 'No']
    assert result.answers_used[1]['options'] == ['', 'Yes', 'No']
    assert result.chosen == ['Authorised to work?: No', 'Available: No']


async def test_prefilled_owner_questions_are_still_saved_once(page):
    await content(page, '<label><input type="checkbox" checked>Accept privacy terms</label>'
                  + choice('Disability?', 'sensitive') + SEND)
    result = await run(page)
    assert len(result.open_questions) == 2
    assert {q['kind'] for q in result.open_questions} == {'consent', 'sensitive'}
    assert result.open_questions[1]['options'] == ['Yes', 'No']
    assert await page.locator('[type=checkbox]').is_checked()


@pytest.mark.parametrize('operation', ['TYPE_TEXT', 'SELECT', 'CLICK'])
async def test_loop_rejects_answer_without_known_fact(page, operation):
    body = '<label>Known<input></label>' if operation == 'TYPE_TEXT' else (
        '<label>Known<select><option></option><option>Yes</option></select></label>'
        if operation == 'SELECT' else choice('Known', 'known'))
    await content(page, body + SEND)

    class UnsafeChain:
        model = 'unsafe'
        calls = 0

        async def step(self, snap, *args, **kwargs):
            self.calls += 1
            kind = {'TYPE_TEXT': 'fill', 'SELECT': 'select', 'CLICK': 'click'}[operation]
            action = next(a for a in snap['actions'] if a['kind'] == kind)
            return Step('application_form', operation if self.calls == 1 else 'DONE',
                        action if self.calls == 1 else None, None, 'missing', False, self.model, 0)

    result = await run(page, chain=UnsafeChain())
    assert len(result.open_questions) == 1
    assert result.answers_used == []
    assert result.typed == {}
    assert await page.locator('input:checked').count() == 0


async def test_choice_refused_is_question_without_answer(page):
    await content(page, '<fieldset><legend>Authorised to work?</legend><label>'
                  '<input type="radio" onclick="return false">Yes</label></fieldset>' + SEND)
    result = await run(page, [("CLICK", "Yes", "work", "Authorised to work?")])
    assert len(result.open_questions) == 1
    assert result.answers_used == []
    assert result.chosen == []


@pytest.mark.parametrize('moving', ['password', 'action'])
async def test_picture_reobserves_moving_boxes(page, monkeypatch, moving):
    await content(page, '<label>Experience<input></label><label>Skills<input></label>'
                  '<label>Password<input type="password"></label>' + SEND)
    original = page.screenshot
    pictures = []

    async def screenshot(**kwargs):
        if not pictures:
            selector = '[type=password]' if moving == 'password' else 'input:not([type])'
            await page.locator(selector).first.evaluate("e=>e.style.marginLeft='35px'")
        result = await original(**kwargs)
        pictures.append(result)
        return result

    monkeypatch.setattr(page, 'screenshot', screenshot)
    model = ScriptedModel()
    await run(page, models=[model])
    assert len(pictures) == 2
    assert len(model.images) == 1
    image = Image.open(BytesIO(model.images[0])).convert('RGB')
    box = await page.locator('[type=password]').bounding_box()
    assert image.getpixel((round(box['x'] + box['width'] / 2),
                           round(box['y'] + box['height'] / 2))) == (0, 0, 0)


async def test_picture_has_three_attempts(page, monkeypatch):
    await content(page, '<label>Known<input></label>' + SEND)
    original = page.screenshot
    calls = 0

    async def screenshot(**kwargs):
        nonlocal calls
        calls += 1
        await page.locator('input').evaluate('(e,n)=>e.style.marginLeft=n+"px"', calls * 10)
        return await original(**kwargs)

    monkeypatch.setattr(page, 'screenshot', screenshot)
    current = worker(page, chain=ModelChain([ScriptedModel()], max_calls=20))
    with pytest.raises(agent.StalePage):
        await current.picture(await current.observation())
    assert calls == 3


async def test_private_check_error_never_takes_picture(page, monkeypatch):
    from playwright.async_api import Error as PlaywrightError

    await content(page, '<label>Known<input></label>' + SEND)
    check = AsyncMock(side_effect=PlaywrightError('unreadable'))
    monkeypatch.setattr(agent, '_account_page', check)
    picture = AsyncMock(side_effect=AssertionError('unexpected picture'))
    monkeypatch.setattr(page, 'screenshot', picture)
    model = ScriptedModel()
    await run(page, models=[model])
    assert model.images == [None]
    picture.assert_not_awaited()


@pytest.mark.parametrize('provider', [
    'google', 'outlook', 'live', 'office', 'yahoo', 'proton', 'icloud', 'gmx',
    'webmail.orange', 'mail.free', 'mail.laposte',
])
async def test_no_picture_on_mail_host(page, monkeypatch, provider):
    await content(page, '<label>Experience<input></label><label>Skills<input></label>' + SEND)
    # Test the host gate with local DOM only, including providers excluded from account automation.
    monkeypatch.setattr(agent, 'site_host', lambda url: provider + '.invalid')
    monkeypatch.setattr(agent, 'google_host', lambda url: provider == 'google')
    current = worker(page, chain=ModelChain([ScriptedModel()], max_calls=20))
    picture = AsyncMock(side_effect=AssertionError('unexpected picture'))
    monkeypatch.setattr(page, 'screenshot', picture)
    _, _, image = await current.picture(await current.observation())
    assert image is None
    picture.assert_not_awaited()


async def test_frame_permission_climbs_srcdoc_and_chooser_owner(page, tmp_path):
    from types import SimpleNamespace

    await content(page, '<iframe srcdoc="&lt;label&gt;CV&lt;input type=file&gt;&lt;/label&gt;">'
                  '</iframe>' + SEND)
    frame = page.frames[1]
    await frame.wait_for_selector('input')
    await observe(page)
    element = await frame.locator('input').element_handle()
    chooser = SimpleNamespace(element=element, set_files=AsyncMock())
    seen = []

    def policy(url):
        seen.append(url)
        return False

    current = worker(page, may_type=policy)
    with pytest.raises(agent.HarnessBlocked, match='about:blank'):
        await current.answer_chooser(chooser, None)
    assert seen == [page.url]
    chooser.set_files.assert_not_awaited()
    await element.dispose()


async def test_account_prepare_respects_permission(page, monkeypatch):
    await content(page, '<label>Password<input type="password"></label>')
    flow = AccountFlow(password=None, email='', company='')
    prepare = AsyncMock(side_effect=AssertionError('prepare was allowed to write'))
    monkeypatch.setattr(flow, 'prepare', prepare)
    with pytest.raises(agent.HarnessBlocked):
        await run(page, account_flow=flow, may_type=lambda url: False)
    prepare.assert_not_awaited()


async def test_empty_written_answer_is_question(page):
    await content(page, '<label>Why this role?<textarea></textarea></label>' + SEND)
    result = await run(page, [("TYPE_TEXT", "Why this role?", "written_answer")],
                       writer=AsyncMock(return_value=''))
    assert result.open_questions[0]['question'] == 'Why this role?'
    assert result.answers_used == []


async def test_select_that_sends_is_left_for_owner(page):
    await content(page, '<label>Known<select onchange="this.form.requestSubmit()">'
                  '<option></option><option>Yes</option></select></label>' + SEND)
    result = await run(page, [("SELECT", "Known", "work", None, "Yes")])
    assert result.open_questions[0]['question'] == 'Known'
    assert result.answers_used == []


async def test_call_limit_and_provider_errors_keep_result(page):
    await content(page, '<label>Known<input></label>')
    chain = ModelChain([ScriptedModel()], max_calls=10)
    with pytest.raises(agent.HarnessStuck, match='call limit') as error:
        await run(page, chain=chain)
    assert error.value.result is not None
    chain = ModelChain([ScriptedModel([TimeoutError()], model='first'),
                        ScriptedModel([TimeoutError()], model='second')], max_calls=20)
    with pytest.raises(agent.HarnessBlocked, match='first.*second') as error:
        await run(page, chain=chain)
    assert error.value.result is not None


async def test_work_seconds_replaces_wall_clock(page):
    await content(page, '<label>Known<input></label>' + SEND)
    result = await run(page, [("TYPE_TEXT", "Known", "work")], wall_clock_s=0, work_seconds=10)
    assert len(result.typed) == 1


async def test_typed_combobox_can_still_open_suggestions(page):
    await content(page, '<label id="q">Available<input role="combobox" aria-controls="opts" '
                  'onclick="if(this.value) opts.hidden=false"></label>'
                  '<div id="opts" role="listbox" aria-labelledby="q" hidden>'
                  '<div role="option" onclick="opts.hidden=true">Yes</div></div>' + SEND)
    model = ScriptedModel([("TYPE_TEXT", "Available", "work"),
                           ("CLICK", "Open Available", "none"), ("CLICK", "Yes", "available")])
    result = await run(page, models=[model])
    assert len(result.answers_used) == 1
    assert result.answers_used[-1]['value'] == 'Yes'
    assert result.answers_used[-1]['options'] == ['Yes']


@pytest.mark.parametrize('state', ['answered', 'hidden', 'removed'])
async def test_old_required_question_does_not_block(page, state):
    await content(page, '<fieldset><legend>Unknown</legend><label>'
                  '<input required type="radio" name="q">Yes</label><label>'
                  '<input type="radio" name="q">No</label></fieldset>')
    current = worker(page, chain=ModelChain([ScriptedModel()], max_calls=20))
    snap = await current.observation()
    action = next(a for a in snap['actions'] if a.get('role') == 'radio')
    await current.leave_question(snap, action)
    assert len(await current.required_questions()) == 1
    if state == 'answered':
        await page.locator('input').last.check()
    elif state == 'hidden':
        await page.locator('fieldset').evaluate('e=>e.hidden=true')
    else:
        await page.locator('fieldset').evaluate('e=>e.remove()')
    assert await current.required_questions() == []


async def test_owner_ask_history_and_full_label(page):
    label = 'Unknown question ' + 'with more detail ' * 8
    await content(page, f'<label>{label}<input required></label>' + SEND)
    model = ScriptedModel([("ASK_OWNER", label.strip()[:100], "needs_owner")])
    result = await run(page, models=[model])
    assert result.open_questions[0]['question'] == label.strip()
    history = model.pages[-1]['recent_actions']
    assert history[-1]['kind'] == 'ask'
    assert history[-1]['action'].startswith('Left for the owner: ')
    assert history[-1]['page_changed'] is None


async def test_unknown_click_error_preserves_answer(page, monkeypatch):
    await content(page, choice('Authorised to work?', 'work') + SEND)
    original = agent.act

    async def click(*args, **kwargs):
        await original(*args, **kwargs)
        raise RuntimeError('uncertain navigation')

    monkeypatch.setattr(agent, 'act', click)
    with pytest.raises(agent.HarnessBlocked, match='uncertain navigation') as error:
        await run(page, [("CLICK", "Yes", "work", "Authorised to work?")])
    assert error.value.result.answers_used[0]['value'] == 'Yes'
    assert error.value.result.chosen == ['Authorised to work?: Yes']
    assert await page.evaluate('sent') == 0


async def test_refused_text_is_the_pages_doing_not_a_model_step_without_effect(page, monkeypatch):
    await content(page, '<label>Known<input oninput="this.value=\'\'"></label>' + SEND)
    chain = ModelChain([ScriptedModel([("TYPE_TEXT", "Known", "work")])], max_calls=20)
    from unittest.mock import Mock

    report = Mock(wraps=chain.no_effect)
    monkeypatch.setattr(chain, 'no_effect', report)
    result = await run(page, chain=chain)
    assert result.typed == {} and result.interrupted == ["Known"]
    report.assert_not_called()


async def test_no_picture_on_code_page_with_one_other_field(page, monkeypatch):
    await content(page, '<label>Email<input></label>'
                  '<input autocomplete="one-time-code" aria-label="Verification code">')
    flow = AccountFlow(password=None, email='', company='')
    flow.application_started = True
    monkeypatch.setattr(flow, 'prepare', AsyncMock(return_value=(None, [], False)))
    picture = AsyncMock(side_effect=AssertionError('private code page'))
    monkeypatch.setattr(page, 'screenshot', picture)
    model = ScriptedModel()
    await run(page, models=[model], account_flow=flow)
    assert model.images == [None]
    picture.assert_not_awaited()


async def test_required_pressed_group_can_be_answered_by_owner(page):
    await content(page, '<fieldset><legend>Unknown *</legend>'
                  '<button type="button" aria-pressed="false">Yes</button>'
                  '<button type="button" aria-pressed="false">No</button></fieldset>')
    current = worker(page, chain=ModelChain([ScriptedModel()], max_calls=20))
    snap = await current.observation()
    action = next(a for a in snap['actions'] if a['label'] == 'Yes')
    await current.leave_question(snap, action)
    assert len(await current.required_questions()) == 1
    await page.get_by_role('button', name='No', exact=True).evaluate(
        "e=>e.setAttribute('aria-pressed','true')"
    )
    assert await current.required_questions() == []


async def test_same_prefilled_value_is_not_a_failed_step(page):
    await content(page, "".join(f'<label>{n}<input value="Yes"></label>' for n in "ABC") + SEND)
    second = ScriptedModel(model="second")
    first = ScriptedModel([("TYPE_TEXT", n, "work") for n in "ABC"])
    result = await run(page, models=[first, second])
    assert result.model == "first" and result.stop == "ready"
    assert len(result.answers_used) == 3 and result.open_questions == []


async def test_select_that_opens_a_page_keeps_its_answer(page):
    await page.route("https://next.invalid/**", lambda route: route.fulfill(
        content_type="text/html", body="<script>window.sent=0</script><form><input></form>"))
    await content(page, """<label>Work permit<select onchange="location.href='https://next.invalid/'">
        <option></option><option>Yes</option></select></label>""")
    result = await run(page, [("SELECT", "Work permit", "work", None, "Yes")])
    assert result.answers_used == [dict(question="Work permit", options=["", "Yes"], value="Yes",
                                        fact_id="work", new=True)]


async def test_owner_sees_the_question_not_its_first_option(page):
    await content(page, choice("Forklift licence?", "lift")
                  + "<div><p>Shoe size</p><input required></div>")
    result = await run(page, [("ASK_OWNER", "Yes", "needs_owner", "Forklift licence?"),
                              ("ASK_OWNER", "textbox", "needs_owner")])
    assert result.needs_you == ["Forklift licence?", "Shoe size"]
    assert [q["question"] for q in result.open_questions] == result.needs_you


async def test_list_button_that_moves_on_needs_proof(page):
    await content(page, """<label>Known<input></label><button type="button" aria-haspopup="listbox"
        onclick="sent++">Continue without cover letter</button>""")
    result = await run(page, [("CLICK", "Continue without cover letter", "none")])
    assert result.stop == "submit_point"


@pytest.mark.parametrize("body", [
    '<h1>Sign in</h1><label>Email<input type="email"></label><button>Sign in</button>',
    '<label>Email<input></label><label>Phone<input></label>'
    '<label>Code<input autocomplete="one-time-code"></label><button>Verify</button>',
])
async def test_no_picture_on_sign_in_and_code_pages(page, monkeypatch, body):
    await content(page, body)
    monkeypatch.setattr(page, "screenshot", AsyncMock(side_effect=AssertionError("picture")))
    model = ScriptedModel()
    await run(page, models=[model])
    assert model.images[0] is None


@pytest.mark.parametrize("value,shown,kept", [
    ("+33 6 12 34 56 78", "06 12 34 56 78", True), ("41000", "41 000 EUR", True),
    ("Lyon", "Lyon, France", True), ("Yes", "No", False), ("Mira Tolvane", "Mira T", False),
    ("Yes", "", False),
])
async def test_typed_value_may_be_formatted_not_replaced(value, shown, kept):
    assert agent._kept(value, shown) is kept


async def test_replaced_answers_are_not_recorded(page):
    await content(page, """<label>Text<input oninput="this.value='No'"></label>
        <label>List<select onchange="this.value=''"><option value=""></option>
        <option>Yes</option></select></label>""" + SEND)
    result = await run(page, [("TYPE_TEXT", "Text", "work"),
                              ("SELECT", "List", "work", None, "Yes")])
    assert result.answers_used == [] and result.typed == {} and result.chosen == []
    assert [q["question"] for q in result.open_questions] == ["Text", "List"]


async def test_each_ticked_box_is_recorded_once(page):
    boxes = "".join(f'<label><input type="checkbox">{n}</label>' for n in ("Python", "SQL"))
    await content(page, f"<fieldset><legend>Skills</legend>{boxes}</fieldset>" + SEND)
    result = await run(page, [("CLICK", n, "skills", "Skills") for n in ("Python", "SQL", "SQL")])
    assert await page.locator("input:checked").count() == 2
    assert [a["value"] for a in result.answers_used] == ["Python", "SQL"]
    assert result.open_questions == []


async def test_question_that_left_the_page_is_not_kept(page):
    await content(page, '<label>Gone<input></label><label>Known<input></label>' + SEND)

    class Slow(ScriptedModel):
        async def complete_json(self, *args, **kwargs):
            answer = await super().complete_json(*args, **kwargs)
            if len(self.pages) == 1:
                await page.locator("label").first.evaluate("e => e.remove()")
            return answer

    result = await run(page, models=[Slow([("ASK_OWNER", "Gone", "needs_owner")])])
    assert result.open_questions == [] and result.needs_you == []


FIELD = '<label>Known<input{}></label>'


@pytest.mark.parametrize("body,operation", [
    (FIELD.format(' onchange="this.form.requestSubmit()"'), "TYPE_TEXT"),
    (FIELD.format(' oninput="this.form.requestSubmit()"'), "TYPE_TEXT"),
    (FIELD.format(' onblur="this.form.requestSubmit()"'), "TYPE_TEXT"),
    ('<div onfocusout="this.closest(\'form\').requestSubmit()">' + FIELD.format('') + '</div>',
     "TYPE_TEXT"),
    ('<div onchange="this.closest(\'form\').requestSubmit()"><label>Known<select><option></option>'
     '<option>Yes</option></select></label></div>', "SELECT"),
])
async def test_field_that_sends_is_left_for_owner(page, body, operation):
    await content(page, body + SEND)
    step = (operation, "Known", "known") + ((None, "Yes") if operation == "SELECT" else ())
    result = await run(page, [step])
    assert [q["question"] for q in result.open_questions] == ["Known"]
    assert result.answers_used == [] and not result.maybe_sent
    assert await page.locator("input,select").input_value() == ""


@pytest.mark.parametrize("chain", [True, False])
async def test_upload_that_sends_is_left_for_owner(page, tmp_path, monkeypatch, chain):
    await content(page, '<label>CV<input type="file" onchange="this.form.requestSubmit()"></label>'
                  + SEND)
    path = tmp_path / "cv.pdf"
    path.write_bytes(b"%PDF-1.4 fixture")
    if chain:
        result = await run(page, documents={"cv": path})
    else:
        from backend.applier.harness.decide import Decision

        monkeypatch.setattr(agent, "decide", AsyncMock(return_value=Decision(
            "DONE", None, "application_form", 1.0, None, 0, 1.0, 1.0, 0)))
        result = await agent.run_harness(
            page, goal="", slots={}, documents={"cv": path}, writer=None,
            client=AsyncMock(model="scripted"), job_id=None)
    assert result.uploads == [] and result.needs_you == ["CV"] and not result.maybe_sent
    assert await page.locator("input").evaluate("e => e.files.length") == 0


async def raw_run(page, steps, **kwargs):
    """Like run(), for pages that do send: the fixture's own check is reset here."""
    try:
        return await agent.run_harness(
            page, goal="", slots={}, documents=kwargs.pop("documents", {}), writer=None, client=None,
            job_id=None, chain=ModelChain([ScriptedModel(steps)], max_calls=40), facts=FACTS, **kwargs)
    finally:
        await page.evaluate("window.sent = 0")


@pytest.mark.parametrize("kind", ["fill", "late", "select", "radio", "upload", "shadow"])
async def test_script_that_sends_after_an_input_ends_the_run(page, tmp_path, kind):
    """addEventListener cannot be read beforehand, so the sending itself must be noticed."""
    documents, step = {}, ("TYPE_TEXT", "Known", "known")
    body = FIELD.format("")
    if kind == "select":
        body = "<label>Known<select><option></option><option>Yes</option></select></label>"
        step = ("SELECT", "Known", "known", None, "Yes")
    elif kind == "radio":
        body, step = choice("Known", "known"), ("CLICK", "Yes", "known", "Known")
    elif kind == "upload":
        body, path = '<label>CV<input type="file"></label>', tmp_path / "cv.pdf"
        path.write_bytes(b"%PDF-1.4 fixture")
        documents, step = {"cv": path}, ("WAIT",)
    await content(page, body + "<label>Second<input></label>" + SEND)
    if kind == "shadow":
        await page.evaluate("""() => {
            const host=document.createElement('div'), root=host.attachShadow({mode:'open'});
            root.append(document.querySelector('form')); document.body.append(host);
            root.querySelector('form').onsubmit=()=>{sent++;return false};
        }""")
    await page.evaluate("""late => {
        const root=document.querySelector('form') ? document : document.body.lastChild.shadowRoot;
        const form=root.querySelector('form');
        form.addEventListener('change', () => setTimeout(() => form.requestSubmit(), late));
        if (!form.querySelector('select,[type=radio],[type=file]'))
            form.addEventListener('input', () => setTimeout(() => form.requestSubmit(), late));
    }""", 400 if kind == "late" else 0)

    class Slow(ScriptedModel):
        async def complete_json(self, *args, **kwargs):
            if self.pages:
                await page.wait_for_timeout(500)
            return await super().complete_json(*args, **kwargs)

    with pytest.raises(agent.HarnessBlocked, match="may have sent") as error:
        await agent.run_harness(
            page, goal="", slots={}, documents=documents, writer=None, client=None, job_id=None,
            chain=ModelChain([Slow([step, ("TYPE_TEXT", "Second", "known")])], max_calls=40),
            facts=FACTS)
    await page.evaluate("window.sent = 0")
    assert error.value.result.maybe_sent
    second = page.get_by_label("Second")
    assert await second.input_value() == ""


async def test_confirmation_after_typing_ends_the_run(page):
    await content(page, FIELD.format("") + SEND)
    await page.locator("input").evaluate("""e => e.addEventListener('input', () => {
        document.body.append('Thank you for your application')})""")
    with pytest.raises(agent.HarnessBlocked, match="may have sent") as error:
        await raw_run(page, [("TYPE_TEXT", "Known", "known")])
    assert error.value.result.maybe_sent


@pytest.mark.parametrize("form_follows", [True, False])
async def test_new_page_after_a_choice_marks_the_run(page, form_follows):
    following = "<form><label>Available<input></label></form>" if form_follows else "<p>Welcome back</p>"
    await page.route("https://next.invalid/**", lambda route: route.fulfill(
        content_type="text/html", body="<script>window.sent=0</script>" + following))
    await content(page, """<label>Known<select onchange="location.href='https://next.invalid/'">
        <option></option><option>Yes</option></select></label>""")
    result = await run(page, [("SELECT", "Known", "known", None, "Yes")] + [
        ("TYPE_TEXT", "Available", "available")] * form_follows)
    assert result.maybe_sent and result.form_gone is not form_follows
    assert not result.report.ready  # Nobody knows what the script of the list did.


@pytest.mark.parametrize("box", [
    '<div role="group" aria-label="Submit your application now?">{}</div>',
    '<div role="dialog"><p>Send your application to Acme?</p>{}</div>',
    '<div role="dialog"><p>Êtes-vous sûr de vouloir envoyer votre candidature ?</p>{}</div>',
    '<div role="dialog"><p>Bewerbung jetzt absenden?</p>{}</div>',
])
@pytest.mark.parametrize("label", ["Yes", "OK"])
async def test_yes_that_sends_is_never_pressed(page, box, label):
    buttons = f'<button type="button" onclick="sent++">{label}</button><button type="button">No</button>'
    await content(page, FIELD.format("") + box.format(buttons) + SEND)

    class Unsafe:
        model, calls = "unsafe", 0

        async def step(self, snap, *args, **kwargs):
            self.calls += 1
            action = next(a for a in snap["actions"] if a["label"] == label)
            return Step("application_form", "CLICK" if self.calls == 1 else "DONE",
                        action if self.calls == 1 else None, None, "work", False, self.model, 0)

    result = await run(page, chain=Unsafe())
    assert result.clicked == 0 and result.answers_used == []
    assert [q["kind"] for q in result.open_questions] == ["consent"]


@pytest.mark.parametrize("body", [
    "<button>Quick apply</button>",
    '<p>One click with your saved profile</p><button type="button" onclick="sent++">Apply now</button>',
    '<a href="https://jobs.invalid/one-click" onclick="sent++;return false">Apply with saved profile</a>',
    '<a href="#apply" onclick="sent++">Apply</a>',
    '<button type="button" onclick="sent++">I\'m interested</button>',
])
async def test_apply_button_without_a_form_is_the_owners(page, body):
    await content(page, body)
    label = await page.locator("button,a").inner_text()

    class Posting(ScriptedModel):
        async def complete_json(self, *args, **kwargs):
            return {**await super().complete_json(*args, **kwargs), "page_kind": "other"}

    notices = []

    async def notify(kind, message):
        notices.append((kind, message))

    result = await run(page, models=[Posting([("CLICK", label, "none")])], notify=notify)
    assert result.stop == "submit_point" and result.clicked == 0
    assert notices[0][0] == "advance" and label in notices[0][1]


async def test_plain_apply_link_opens_the_form(page):
    await page.route("https://jobs.invalid/**", lambda route: route.fulfill(
        content_type="text/html",
        body="<script>window.sent=0</script><form><label>Known<input></label></form>"))
    await content(page, '<a href="https://jobs.invalid/apply">Apply now</a>')

    class Posting(ScriptedModel):
        async def complete_json(self, *args, **kwargs):
            answer = await super().complete_json(*args, **kwargs)
            return answer if len(self.pages) > 1 else {**answer, "page_kind": "job_description"}

    result = await run(page, models=[Posting([("CLICK", "Apply now", "none"),
                                              ("TYPE_TEXT", "Known", "known")])])
    assert len(result.typed) == 1 and result.stop == "ready" and not result.form_gone


@pytest.mark.parametrize("notice,control,owner", [
    ("Politique de confidentialité des candidats", '<a href="#ok">J\'accepte</a>', True),
    ("Welcome", '<a href="#ok">I agree to the privacy policy</a>', True),
    ("By clicking Accept you agree to our Terms of Service, our Privacy Policy, the sale of your data "
     "to partners, and cookies", '<button type="button">Accept</button>', True),
    ('We use cookies. By accepting you agree to our <a href="/tos">Terms of Service</a>.',
     '<button type="button">Accept</button>', True),
    ('We use cookies and share information about your use of our site with analytics partners. '
     '<a href="/p">Privacy policy</a>', '<button type="button">Accept</button>', False),
    ("Ce site utilise des cookies.", '<a href="#ok">Tout accepter</a>', False),
])
async def test_links_and_mixed_notices_do_not_give_consent(page, notice, control, owner):
    await page.set_content(f"<script>window.sent=0</script><div><p>{notice}</p>{control}</div>")
    await page.evaluate("""() => { const e=[...document.querySelectorAll('button,a')].at(-1);
        e.addEventListener('click', x => { x.preventDefault(); window.accepted=true;
            document.body.innerHTML='<form><input aria-label=Known></form>'; }); }""")
    label = await page.locator("button,a").last.inner_text()

    class Unsafe:
        model, calls = "unsafe", 0

        async def step(self, snap, *args, **kwargs):
            self.calls += 1
            action = next((a for a in snap["actions"] if a["label"] == label), None)
            return Step("application_form", "CLICK" if action and self.calls == 1 else "DONE",
                        action if self.calls == 1 else None, None, None, False, self.model, 0)

    result = await run(page, chain=Unsafe())
    assert bool(await page.evaluate("window.accepted")) is not owner
    assert [q["kind"] for q in result.open_questions] == (["consent"] if owner else [])


async def test_typing_a_name_that_signs_is_the_owners(page):
    await content(page, "<div><p>By typing your name below you certify that all statements are true and "
                  "authorise a background check.</p><label>Your name<input></label></div>" + SEND)
    result = await run(page, facts=[Fact("profile_full_name", "full name", "Mira Fable")])
    assert [q["kind"] for q in result.open_questions] == ["consent"]
    assert await page.locator("input").input_value() == ""


@pytest.mark.parametrize("text", [
    "By clicking Next you agree to our privacy policy and the storage of your data for two years.",
    "En cliquant sur Suivant, vous acceptez la conservation de vos données.",
])
async def test_next_that_agrees_is_pressed_by_the_owner(page, text):
    label = "Suivant" if "Suivant" in text else "Next"
    await content(page, "<p>Step 1 of 4</p>" + FIELD.format("") + f"<p>{text}</p>"
                  f'<button type="button" onclick="window.pressed=true">{label}</button>')
    result = await run(page, [("TYPE_TEXT", "Known", "known"), ("CLICK", label, "none")])
    assert result.stop == "submit_point" and not await page.evaluate("window.pressed")


@pytest.mark.parametrize("text", [
    "By clicking Submit you agree to our privacy policy.",
    "By continuing to use this site you accept cookies.",
])
async def test_other_legal_text_does_not_stop_next(page, text):
    await content(page, "<p>Step 1 of 4</p>" + FIELD.format("") + f"<p>{text}</p>"
                  '<button type="button" onclick="this.form.innerHTML='
                  "'<p>Step 2 of 4</p><label>Second<input></label>'\">Next</button>")
    result = await run(page, [("CLICK", "Next", "none"), ("TYPE_TEXT", "Second", "known")])
    assert len(result.typed) == 1


@pytest.mark.parametrize("question", [
    "Please hold our mascot during lunch", "Do you own a boat?", "Mögen Sie Katzen?"])
async def test_unrelated_fact_never_answers_yes_or_no(page, question):
    await content(page, choice(question, "q") + SEND)
    result = await run(page, [("CLICK", "Yes", "work", question)])
    assert [q["question"] for q in result.open_questions] == [question]
    assert result.answers_used == [] and await page.locator("input:checked").count() == 0


async def test_only_plain_identity_and_approved_answers_are_known(page):
    facts = [Fact("profile_full_name", "full name", "Mira Fable"),
             Fact("years", "Years of professional experience", "5"),
             Fact("work", "Authorised to work", "Yes")]
    await content(page, "<label>Full name *<input></label><label>Years of Kubernetes experience<input>"
                  "</label><label>Years of professional experience<input></label>"
                  + choice("Authorised to work here?", "w") + SEND)
    asked = []

    async def known(question, options, fact, value):
        asked.append((question, options, fact.id, value))
        return fact.id == "work"

    result = await run(page, [("TYPE_TEXT", "Full name *", "profile_full_name"),
                              ("TYPE_TEXT", "Years of Kubernetes experience", "years"),
                              ("TYPE_TEXT", "Years of professional experience", "years"),
                              ("CLICK", "Yes", "work", "Authorised to work here?")],
                       facts=facts, known=known)
    assert [a["new"] for a in result.answers_used] == [False, True, False, False]
    assert ("Authorised to work here?", ["Yes", "No"], "work", "Yes") in asked


@pytest.mark.parametrize("label,extra", [("Hybrid", ""), ("Yes", ' aria-pressed="false"')])
async def test_choice_button_whose_click_sends_is_the_owners(page, label, extra):
    await content(page, f'<div role="group" aria-label="Known"><button type="button"{extra} '
                  f'onclick="this.form.requestSubmit()">{label}</button>'
                  '<button type="button" aria-pressed="false">No</button></div>' + SEND)

    class Unsafe:
        model, calls = "unsafe", 0

        async def step(self, snap, *args, **kwargs):
            self.calls += 1
            action = next(a for a in snap["actions"] if a["label"] == label)
            return Step("application_form", "CLICK" if self.calls == 1 else "DONE",
                        action if self.calls == 1 else None, "known", None, False, self.model, 0)

    result = await run(page, chain=Unsafe())  # run() checks that nothing was sent
    assert result.clicked == 0 and result.answers_used == []


async def test_older_decision_path_ticks_no_consent(page, monkeypatch):
    from backend.applier.harness.decide import Decision

    await content(page, '<label><input type="checkbox">I agree to the privacy policy</label>' + SEND)

    async def decide(client, snap, goal, history):
        action = next((a for a in snap["actions"] if a.get("role") == "checkbox"), None)
        operation = "CLICK" if action and len(history) == 0 else "DONE"
        return Decision(operation, action if operation == "CLICK" else None,
                        "application_form", 1.0, None, 0, 1.0, 1.0, 0)

    monkeypatch.setattr(agent, "decide", decide)
    result = await agent.run_harness(page, goal="", slots={}, documents={}, writer=None,
                                     client=AsyncMock(model="scripted"), job_id=None)
    assert not await page.locator("input").is_checked()
    assert result.needs_you == ["I agree to the privacy policy"]


async def test_mailbox_text_never_reaches_a_model(page):
    await page.route("https://outlook.live.com/**", lambda route: route.fulfill(
        content_type="text/html",
        body="<script>window.sent=0</script><p>Your code is 123456</p><button>Reply</button>"))
    await page.goto("https://outlook.live.com/mail/0/")
    model = ScriptedModel([("WAIT",)])
    with pytest.raises(agent.HarnessBlocked, match="mailbox"):
        await run(page, models=[model])
    assert model.pages == []


@pytest.mark.parametrize("pressed", [True, False])
async def test_owner_press_without_a_reaction_is_remembered(page, monkeypatch, pressed):
    monkeypatch.setattr(agent, "HANDOFF_TIMEOUT_S", 2)
    monkeypatch.setattr(agent, "_POLL_SECONDS", .1)
    await content(page, FIELD.format("") + '<button type="button" onclick="window.quiet=1">Continue</button>')

    async def notify(kind, message):
        if pressed:
            await page.get_by_role("button", name="Continue").click()

    result = await run(page, [("TYPE_TEXT", "Known", "known"), ("CLICK", "Continue", "none")],
                       notify=notify)
    assert result.stop == "submit_point" and result.owner_pressed is pressed


@pytest.mark.parametrize("question,consent", [
    ("Où peut-on vous écrire ? (e-mail)", False), ("Comment pouvons-nous vous joindre ?", False),
    ("How can we reach you?", False), ("Wie können wir Sie erreichen?", False),
    ("Peut-on vous écrire ?", True), ("May we check your right to work?", True),
    ("Dürfen wir Ihre Arbeitserlaubnis prüfen?", True),
])
def test_asking_where_to_write_is_no_request_for_permission(question, consent):
    assert (owner_only(question) == "consent") is consent


# A field of the page drops one letter of what is typed; "keys" counts every key press, "stray"
# every input outside the two text fields.
REWRITES = ('<label>Skills<input id="s" oninput="window.typed++;'
            'this.value=this.value.replace(/Q/g,\'\')"></label>'
            '<label>Known<input id="k"></label>'
            '<label><input type="checkbox" id="ads">Newsletter</label>'
            '<script>window.typed=0;window.keys=0;window.stray=0;'
            "addEventListener('keydown',()=>keys++,true);"
            "ads.addEventListener('input',()=>stray++)</script>")
TYPE_BOTH = [("TYPE_TEXT", "Skills", "skills"), ("TYPE_TEXT", "Known", "known")]


@pytest.mark.parametrize("pace", [0, 1])
async def test_a_field_the_page_rewrites_goes_to_the_owner_and_the_run_goes_on(
        page, monkeypatch, pace):
    """The same page gives the same result with and without a person's pace."""
    monkeypatch.setattr(settings, "INPUT_PACE", pace)
    await content(page, REWRITES + SEND)
    result = await run(page, TYPE_BOTH)
    assert result.interrupted == ["Skills"]
    assert [q["question"] for q in result.open_questions if q["kind"] == "fact"] == ["Skills"]
    assert [item["label"] for item in result.typed.values()] == ["Known"]
    assert await page.locator("#k").input_value() == "Yes"
    assert result.stop == "needs_owner" and not result.report.ready
    assert agent.check_this_field("Skills") in result.report.missing
    # The stored question says what was typed and what the page made of it, not only a name.
    [question] = [q for q in result.open_questions if q["kind"] == "fact"]
    shown = "Python, S" if pace else "Python, SL"
    assert agent.saved_question(question) == (
        f'Skills (JobPilot typed "Python, SQL", the page shows "{shown}": check this field)')
    # Nothing more went into the field after the page changed it, and nothing went elsewhere.
    assert await page.locator("#s").input_value() == ("Python, S" if pace else "Python, SL")
    assert await page.evaluate("[typed, keys, stray, ads.checked]") == [
        10 if pace else 1, 0, 0, False]


@pytest.mark.parametrize("pace", [0, 1])
async def test_the_third_field_the_page_rewrites_stops_the_run(page, monkeypatch, pace):
    monkeypatch.setattr(settings, "INPUT_PACE", pace)
    drop = 'oninput="this.value=this.value.replace(/[QYe]/g,\'\')"'
    await content(page, f'<label>Skills<input {drop}></label><label>Known<input {drop}></label>'
                  f'<label>Available<input {drop}></label><label>Abroad<input id="last"></label>'
                  + SEND)
    with pytest.raises(agent.HarnessStuck, match="check these fields") as stopped:
        await run(page, [("TYPE_TEXT", "Skills", "skills"), ("TYPE_TEXT", "Known", "known"),
                         ("TYPE_TEXT", "Available", "available"),
                         ("TYPE_TEXT", "Abroad", "abroad")])
    assert stopped.value.result.interrupted == ["Skills", "Known", "Available"]
    assert await page.locator("#last").input_value() == ""


LAYER = """<div id="layer" hidden style="position:fixed;inset:0;background:#fff">
<button type="button" id="ok" onclick="window.pressed=true">Subscribe</button></div>
<script>let n=0; s.addEventListener('input', () => { if (++n !== 3) return;
  layer.hidden=false; ok.focus(); %s });</script>"""


@pytest.mark.parametrize("pace", [0, 0.05])
async def test_a_layer_that_takes_the_focus_and_stays_is_the_owners_turn(page, monkeypatch, pace):
    """At once the whole text is in before the layer shows; the layer is the owner's all the same."""
    monkeypatch.setattr(settings, "INPUT_PACE", pace)
    layer = LAYER % "" if pace else (LAYER % "").replace("++n !== 3", "++n !== 1")
    await content(page, REWRITES.replace("replace(/Q/g,'')", "valueOf()") + SEND + layer)
    with pytest.raises(agent.HarnessBlocked, match='the field "Skills".*check this field') as stop:
        await run(page, TYPE_BOTH)
    assert not isinstance(stop.value, agent.HarnessStuck)
    assert stop.value.result.interrupted == ["Skills"]
    assert await page.locator("#s").input_value() == ("Pyt" if pace else "Python, SQL")
    assert await page.locator("#k").input_value() == ""
    assert await page.evaluate("[window.pressed, keys, stray, ads.checked]") == [None, 0, 0, False]


async def test_a_notice_that_takes_the_focus_and_goes_lets_the_run_go_on(page, monkeypatch):
    monkeypatch.setattr(settings, "INPUT_PACE", 0.05)
    await content(page, REWRITES.replace("replace(/Q/g,'')", "valueOf()") + SEND
                  + LAYER % "setTimeout(() => layer.remove(), 100);")
    result = await run(page, TYPE_BOTH)
    assert result.interrupted == ["Skills"] and not result.report.ready
    assert await page.locator("#s").input_value() == "Pyt"
    assert await page.locator("#k").input_value() == "Yes"
    assert await page.evaluate("[window.pressed, keys, stray, ads.checked]") == [None, 0, 0, False]


@pytest.mark.parametrize("pace", [0, 1])
async def test_a_phone_field_that_adds_a_country_code_goes_to_the_owner_at_both_paces(
        page, monkeypatch, pace):
    monkeypatch.setattr(settings, "INPUT_PACE", pace)
    await content(page, '<label>Phone<input id="p" oninput="if(!this.value.startsWith(\'+33\'))'
                  'this.value=\'+33 \'+this.value"></label><label>Known<input id="k"></label>'
                  + SEND)
    result = await run(page, [("TYPE_TEXT", "Phone", "phone"), ("TYPE_TEXT", "Known", "known")],
                       facts=[*FACTS, Fact("phone", "Phone", "0612345678")])
    assert result.interrupted == ["Phone"] and not result.report.ready
    assert await page.locator("#p").input_value() == ("+33 0" if pace else "+33 0612345678")
    assert await page.locator("#k").input_value() == "Yes"


@pytest.mark.parametrize("pace", [0, 1])
async def test_jobpilot_does_not_press_on_from_a_step_with_a_field_the_page_changed(
        page, monkeypatch, pace):
    """The next step would hide the field that the owner has to check."""
    monkeypatch.setattr(settings, "INPUT_PACE", pace)
    await page.set_content("""<script>window.sent=0;window.presses=0</script>
        <main id=m><p>Step 1 of 3</p><form onsubmit="return false">
        <label>Skills<input oninput="this.value=this.value.replace(/Q/g,'')"></label>
        <button type=button id=x>Next</button></form></main>
        <script>x.addEventListener('click', () => { window.presses++;
          m.innerHTML = '<p>Step 2 of 3</p><form onsubmit="return false">' +
            '<label>Known<input></label><button type=button>Next</button></form>'; });
        </script>""")
    result = await run(page, [("TYPE_TEXT", "Skills", "skills"), ("DONE",)])
    assert result.interrupted == ["Skills"]
    assert result.stop == "submit_point" and result.submit_action["label"] == "Next"
    assert await page.evaluate("presses") == 0 and "Step 1 of 3" in await page.inner_text("body")


@pytest.mark.parametrize("pace", [0, 1])
async def test_a_field_the_page_draws_again_is_typed_once_and_counted_once(
        page, monkeypatch, pace):
    monkeypatch.setattr(settings, "INPUT_PACE", pace)
    await content(page, '<span id="w"><label>Skills<input id="s"></label></span>'
                  '<label>Known<input id="k"></label>' + SEND + """<script>window.typed = 0;
        const wire = () => document.querySelector('#s').addEventListener('input', event => {
            window.typed++;
            const kept = event.target.value.replace(/Q/g, '');
            if (kept === event.target.value) return;
            w.innerHTML = '<label>Skills<input id="s"></label>';
            document.querySelector('#s').value = kept; wire(); });
        wire();</script>""")
    result = await run(page, [TYPE_BOTH[0], *TYPE_BOTH])
    assert result.interrupted == ["Skills"]
    assert await page.evaluate("typed") == (10 if pace else 1)
    assert await page.locator("#k").input_value() == "Yes"



async def test_at_once_a_notice_that_takes_the_focus_and_goes_changes_nothing(page, monkeypatch):
    """The whole text is in the field and nothing stands in front of it: the run goes on."""
    monkeypatch.setattr(settings, "INPUT_PACE", 0)
    layer = (LAYER % "setTimeout(() => layer.remove(), 100);").replace("++n !== 3", "++n !== 1")
    await content(page, REWRITES.replace("replace(/Q/g,'')", "valueOf()") + SEND + layer)
    result = await run(page, TYPE_BOTH)
    assert result.interrupted == []
    assert await page.locator("#s").input_value() == "Python, SQL"
    assert await page.locator("#k").input_value() == "Yes"
    assert await page.evaluate("[window.pressed, keys, stray, ads.checked]") == [None, 0, 0, False]


async def test_a_field_that_passes_the_focus_on_by_itself_is_no_interruption(page, monkeypatch):
    monkeypatch.setattr(settings, "INPUT_PACE", 0)
    await content(page, '<label>Skills<input id="s" oninput="k.focus()"></label>'
                  '<label>Known<input id="k"></label>' + SEND)
    result = await run(page, TYPE_BOTH)
    assert result.interrupted == [] and len(result.typed) == 2
    assert await page.locator("#s").input_value() == "Python, SQL"
