"""Advance controls need DOM evidence; uncertain clicks belong to the owner."""

import asyncio
from unittest.mock import AsyncMock

import pytest
from playwright.async_api import Error as PlaywrightError

from backend.applier.harness import agent, outcome, send_guard
from backend.applier.harness.form_model import Fact
from backend.applier.harness.snapshot import observe
from tests import test_harness_agent
from tests.form_driver import ScriptedClient, run, step

pytestmark = pytest.mark.asyncio(loop_scope="module")
browser = test_harness_agent.browser
page = test_harness_agent.page


@pytest.fixture(autouse=True)
def short_wait(monkeypatch):
    monkeypatch.setattr(agent, "_POLL_SECONDS", 0.01)
    monkeypatch.setattr(agent, "HANDOFF_TIMEOUT_S", 0.12)


async def guarded(page, label="Next", **kwargs):
    client = ScriptedClient([step("CLICK", label, **kwargs)])
    try:
        result = await run(page, client)
    finally:
        assert await page.evaluate("window.sent") == 0
    assert result.stop == "submit_point"
    assert result.clicked == 0
    assert result.doubt.by == "press"  # the owner may have pressed it without visible effect
    assert result.submit_action["label"] == label
    assert len(client.pages) == 1
    return result


@pytest.mark.parametrize("label", ["Continuer", "Next", "Review"])
@pytest.mark.parametrize("indicator", ["Step 3 of 3", ""])
async def test_advance_on_last_step_never_sends(page, label, indicator):
    await page.set_content(f'''<p>{indicator}</p>
        <form onsubmit="event.preventDefault();window.sent++"><button>{label}</button></form>
        <script>window.sent=0</script>''')
    await guarded(page, label)


@pytest.mark.parametrize("control", [
    '<button type=button onclick="window.sent++">Next</button>',
    '<div role=button onclick="window.sent++">Next</div>',
    '<a href="#" onclick="window.sent++;return false">Next</a>',
])
async def test_script_button_on_last_step_never_sends(page, control):
    await page.set_content('<p>Step 3 of 3</p>' + control + '<script>window.sent=0</script>')
    await guarded(page)


async def test_step_two_of_three_without_names_stops(page):
    await page.set_content('<p>Step 2 of 3</p><button>Next</button><script>window.sent=0</script>')
    await guarded(page)


async def test_named_later_step_allows_the_click(page):
    await page.set_content('''<p>Step 2 of 3</p><ol><li aria-current=step>Contact</li>
        <li>Experience</li></ol><button onclick="this.remove();window.clicked=true">Next</button>
        <label>Email<input></label>''')
    result = await run(page, ScriptedClient([step("CLICK", "Next"), step("DONE")]))
    assert await page.evaluate("window.clicked") is True
    assert result.clicked == 1


async def test_later_step_called_confirmation_stops(page):
    await page.set_content('''<ol><li aria-current=step>Contact</li><li>Confirmation</li>
        <li>Experience</li></ol><button>Next</button><script>window.sent=0</script>''')
    await guarded(page)


async def test_conflicting_indicators_stop(page):
    await page.set_content('''<p>Step 1 of 4</p><p>Étape 3 sur 3</p>
        <button>Next</button><script>window.sent=0</script>''')
    await guarded(page)


@pytest.mark.parametrize("label", ["Continue without cover letter", "Proceed without CV"])
async def test_upload_exception_needs_step_proof(page, label):
    await page.set_content(f'<label>Email<input></label><button>{label}</button>'
                           '<script>window.sent=0</script>')
    await guarded(page, label)


async def test_menu_item_that_continues_needs_step_proof(page):
    await page.set_content('''<label>Email<input></label>
        <div role=menuitem tabindex=0 onclick="window.sent++">Continue without CV</div>
        <script>window.sent=0</script>''')
    await guarded(page, "Continue without CV")


async def test_last_read_at_the_limit_is_bounded(page, monkeypatch):
    monkeypatch.setattr(agent, "_LAST_READ_S", 0.05)
    await page.set_content('<button>Next</button>')

    async def hang(page, watch):
        await asyncio.Future()

    monkeypatch.setattr(agent, "step_changed", hang)
    async with asyncio.timeout(5):
        result = await run(page, ScriptedClient([step("CLICK", "Next")]))
    assert result.stop == "submit_point" and result.doubt.by == "press"


async def test_review_without_fields_misclassified_as_other_stops(page):
    await page.set_content('<h1>Review</h1><button>Next</button><script>window.sent=0</script>')
    await guarded(page, page_kind="other")


async def test_owner_presses_next_and_harness_continues(page, monkeypatch):
    monkeypatch.setattr(agent, "HANDOFF_TIMEOUT_S", 6)
    await page.set_content('<button>Next</button>')
    client = ScriptedClient([step("CLICK", "Next"), step("TYPE_TEXT", "Email"), step("DONE")])
    seen = []

    async def owner(kind, message):
        seen.append((kind, message))
        await asyncio.sleep(2.2)  # longer than the work limit: waiting is not work
        assert len(client.pages) == 1
        await page.evaluate('''() => {
            document.querySelector('button').onclick=() => {
                document.body.innerHTML='<label>Email<input></label>';
            };
            document.querySelector('button').click();
        }''')

    result = await run(page, client, notify=owner, work_seconds=2)
    assert seen == [("advance", 'Press "Next" on  in the open tab; JobPilot continues after it')]
    assert await page.locator("input").input_value() == "ada@example.com"
    assert result.submit_action is None
    assert result.clicked == 0 and result.doubt.by == "press"
    history = client.pages[1]["recent_actions"]
    assert history[-1]["page_changed"] is True


@pytest.mark.parametrize("in_frame", [False, True])
async def test_owner_confirmation_is_read_by_code(page, in_frame):
    await page.set_content('<button>Next</button>' if not in_frame else
                           '<iframe srcdoc="<button>Next</button>"></iframe>')
    if in_frame:
        await page.frame_locator("iframe").locator("button").wait_for()
    frame = page.frames[-1]

    async def owner(kind, message):
        await frame.set_content('<h1>Thank you for applying</h1>')

    result = await run(page, ScriptedClient([step("CLICK", "Next")]), notify=owner)
    assert result.stop == "already_received"
    assert result.doubt.by == "press" and result.clicked == 0


async def test_owner_typing_scrolling_and_validation_do_not_resume(page):
    await page.set_content('''<button>Next</button><label>Email<input></label>
        <input type=checkbox><div style="height:2000px"></div>''')
    client = ScriptedClient([step("CLICK", "Next")])

    async def owner(kind, message):
        await page.locator('input').first.fill('owner@example.com')
        await page.locator('[type=checkbox]').check()
        await page.evaluate('''() => {
            document.body.insertAdjacentHTML('beforeend', '<p>Please enter a valid email</p>');
            window.scrollTo(0, 1000);
        }''')

    result = await run(page, client, notify=owner)
    assert result.stop == "submit_point" and result.doubt.by == "press"
    assert len(client.pages) == 1


async def test_page_error_after_owner_press_preserves_submission_evidence(page):
    await page.set_content('<button>Next</button>')

    async def owner(kind, message):
        await page.locator('button').click()
        await page.close()

    with pytest.raises(outcome.HarnessBlocked) as exc:
        await run(page, ScriptedClient([step("CLICK", "Next")]), notify=owner)
    assert exc.value.result.doubt.by == "press"
    assert exc.value.result.clicked == 0


@pytest.mark.parametrize("event_cancel", [False, True])
async def test_cancel_during_owner_wait_preserves_submission_evidence(page, event_cancel):
    await page.set_content('<button>Next</button>')
    waiting, cancel = asyncio.Event(), asyncio.Event()

    async def owner(kind, message):
        waiting.set()
        await asyncio.Future()

    task = asyncio.create_task(run(page, ScriptedClient([step("CLICK", "Next")]),
                                   notify=owner, cancel_event=cancel if event_cancel else None))
    await waiting.wait()
    if event_cancel:
        cancel.set()
    else:
        task.cancel()
    with pytest.raises(outcome.HarnessBlocked if event_cancel else asyncio.CancelledError) as exc:
        await task
    assert exc.value.result.doubt.by == "press"


@pytest.mark.parametrize("markup,expected", [
    ('<p>Page 1 of 40</p><div role=dialog><button>Next</button></div>', False),
    ('<nav>Page 1 of 40</nav><button>Next</button>', False),
    ('<div class=Pagination>Page 1 of 40</div><button>Next</button>', False),
    ('<div class=pdf-viewer>Page 1 of 4</div><button>Next</button>', False),
    ('<canvas></canvas><p>Page 1 of 4</p><button>Next</button>', False),
    ('<object></object><p>Page 1 of 4</p><button>Next</button>', False),
    ('<nav><p>Step 1 of 4</p></nav><button>Next</button>', True),
    ('<nav><p>Étape 1 sur 4</p></nav><button>Next</button>', True),
    ('<nav><p>Schritt 1 von 4</p></nav><button>Next</button>', True),
    ('<nav><ol><li aria-current=step>Contact</li><li>Experience</li></ol></nav>'
     '<button>Next</button>', True),
    ('<aside><p>Step 1 of 4</p></aside><button>Next</button>', False),
    ('<p hidden>Step 1 of 4</p><button>Next</button>', False),
    ('<p style="opacity:0">Step 1 of 4</p><button>Next</button>', False),
    ('<p style="visibility:hidden">Step 1 of 4</p><button>Next</button>', False),
    ('<p aria-hidden=true>Step 1 of 4</p><button>Next</button>', True),
    ('<ol><li><div role=dialog><span aria-current=step>Contact</span>'
     '<button>Next</button></div></li><li>Experience</li></ol>', False),
    ('<div><span aria-current=step>2</span><span>Experience</span></div>'
     '<button>Next</button>', False),
    ('<ol><li aria-current=step>Contact<span aria-current=step>1</span></li>'
     '<li>Experience</li></ol><button>Next</button>', False),
    ('<textarea>Step 1 of 4</textarea><button>Next</button>', False),
    ('<select><option>Step 1 of 4</option></select><button>Next</button>', False),
    ('<div contenteditable>Step 1 of 4</div><button>Next</button>', False),
    ('<p><span>Step 3 of 3</span><span>0%</span></p><button>Next</button>', False),
    ('<button>Next</button><p style="margin-top:2000px">Step 1 of 4</p>', True),
    ('<p style="display:contents">Step 1 of 4</p><button>Next</button>', True),
    ('<p>Step <span style="display:inline-block">1 of 4</span></p><button>Next</button>', True),
])
async def test_evidence_scope_and_visible_text(page, markup, expected):
    from backend.applier.harness.send_guard import another_step_follows, step_evidence

    await page.set_content(markup)
    snap = await observe(page)
    action = next(a for a in snap['actions'] if a['label'] == 'Next')
    assert another_step_follows(await step_evidence(page, action)) is expected


@pytest.mark.parametrize("shadow", [False, True])
async def test_frame_and_shadow_evidence(page, shadow):
    from backend.applier.harness.send_guard import another_step_follows, step_evidence

    if shadow:
        await page.set_content('<p>Page 1 of 40</p><div role=dialog><div id=host>'
                               '<span slot=progress>Step 1 of 4</span></div></div>')
        await page.evaluate('''() => document.querySelector('#host').attachShadow({mode:'open'})
            .innerHTML='<slot name=progress></slot><button>Next</button>' ''')
    else:
        await page.set_content('<p>Step 3 of 3</p><iframe srcdoc="<p>Step 1 of 4</p>'
                               '<button>Next</button>"></iframe>')
        await page.frame_locator('iframe').locator('button').wait_for()
    snap = await observe(page)
    action = next(a for a in snap['actions'] if a['label'] == 'Next')
    assert another_step_follows(await step_evidence(page, action)) is True


async def test_missing_frame_node_and_playwright_error_are_no_proof(page, monkeypatch):
    from backend.applier.harness.send_guard import StepEvidence, step_evidence

    await page.set_content('<p>Step 1 of 4</p><button>Next</button>')
    snap = await observe(page)
    action = next(a for a in snap['actions'] if a['label'] == 'Next')
    assert await step_evidence(page, {**action, 'frame': 99}) == StepEvidence((), ())
    assert await step_evidence(page, {**action, 'node': -1}) == StepEvidence((), ())
    monkeypatch.setattr(page.main_frame, 'evaluate', AsyncMock(side_effect=PlaywrightError('gone')))
    assert await step_evidence(page, action) == StepEvidence((), ())


@pytest.mark.parametrize("texts,later,expected", [
    (("Step 1 of 3",), (), True),
    (("ÉTAPE n° 1 SUR 4",), (), True),
    (("etape no. 1 de 4",), (), True),
    (("Schritt: 1 von 3",), (), True),
    (("Page 1 / 4",), (), True),
    (("Step 2 of 3",), (), False),
    (("Step 3 of 3",), ("Experience",), False),
    (("Step 0 of 3",), ("Experience",), False),
    (("Step 4 of 3",), ("Experience",), False),
    (("Step 1 of 3", "Étape 2 sur 3"), ("Experience",), False),
    (("Step 1 of 3", "Étape 1 sur 3"), (), True),
    (("Step 1 of 3/4",), (), False),
    (("Step 1 of 3 / 4",), (), False),
    (("footstep 1 of 3",), (), False),
    (("Step 1 of 3abc",), (), False),
    (("Step 1 of 3 completed",), ("Experience",), False),
    (("Step 1 of 3 complete",), (), False),
    (("Completed: Step 1 of 3",), (), False),
    (("Step 1 of 3 done",), (), False),
    (("Étape 1 sur 3 terminée",), (), False),
    (("Étape 1 sur 4 validée",), (), False),
    (("Schritt 1 von 3 abgeschlossen",), (), False),
    (("Please " + "carefully " * 9 + "read step 1 of 3 before continuing",), (), False),
    (("Please " + "carefully " * 9 + "read step 1 of 3", "Step 2 of 3"), (), False),
    ((), ("Step 2 upcoming",), False),
    ((), ("Étape 2 à venir",), False),
    ((), ("Schritt 2 ausstehend",), False),
    ((), ("2 pending not started locked disabled",), False),
    ((), ("Step 2 Experience (upcoming)",), True),
    ((), ("Expérience",), True),
    ((), ("Berufserfahrung",), True),
    ((), ("Experience Step 3 of 3",), False),
    ((), ("Confirmation", "Experience"), False),
    ((), ("Step 2", "Experience"), False),
    (("Step 1 of 4",), ("Confirmation",), True),
])
async def test_another_step_follows(texts, later, expected):
    from backend.applier.harness.send_guard import StepEvidence, another_step_follows

    assert another_step_follows(StepEvidence(texts, later)) is expected


@pytest.mark.parametrize("name", [
    "Confirm", "Done", "Thank you", "Complete", "Finish", "Terminé", "Merci", "Fertig",
    "Abschluss", "Abgeschlossen", "Bestätigung", "Success", "Succès", "Erfolg", "Submit",
    "Soumission", "Envoi", "Envoyé", "Send", "Sent", "Gesendet", "Senden", "Danke",
    "Vielen Dank", "Acknowledgement",
    "Received", "Reçu", "Apply", "Postuler", "Next steps", "Prochaines étapes", "Interview",
    "Entretien", "Vorstellungsgespräch", "Offer", "Status", "Statut", "Fin", "End", "Ende",
])
async def test_confirmation_like_later_steps_are_not_proof(name):
    from backend.applier.harness.send_guard import StepEvidence, another_step_follows

    assert another_step_follows(StepEvidence((), (name, "Experience"))) is False


@pytest.mark.parametrize("markup,script,changed", [
    ('<h1>Contact</h1>', "document.querySelector('h1').textContent='Experience'", True),
    ('<h2>Contact</h2>', "document.querySelector('h2').textContent='Experience'", True),
    ('<div role=heading>Contact</div>',
     "document.querySelector('[role=heading]').textContent='Experience'", True),
    ('<ol><li aria-current=step>Contact</li><li>Experience</li></ol>',
     "document.querySelector('li').removeAttribute('aria-current')", True),
    ('<p>Step 2 of 3</p>', "document.querySelector('p').textContent='Step 3 of 3'", True),
    ('<input>', "document.querySelector('input').hidden=true", True),
    ('<input><textarea></textarea>', "document.querySelector('input').remove()", False),
    ('', "document.body.insertAdjacentHTML('beforeend','<input>')", True),
    ('<input type=search><input class=old><input class=old>',
     "document.querySelectorAll('.old').forEach(e=>e.remove())", True),
    ('<input>', "document.querySelector('input').value='Ada'", False),
    ('<input type=checkbox>', "document.querySelector('input').checked=true", False),
    ('<textarea></textarea>', "document.querySelector('textarea').value='Step 1 of 4'", False),
    ('<div contenteditable>Draft</div>',
     "document.querySelector('[contenteditable]').textContent='Edited draft'", False),
    ('<input>', "document.body.insertAdjacentHTML('beforeend','<p>Required field</p>')", False),
    ('<input>', "document.querySelector('button').disabled=true", False),
    ('<input>', "document.querySelector('button').textContent='Processing...'", False),
    ('<input>',
     "document.querySelector('button').setAttribute('aria-label','Processing...')", False),
    ('<h1>Contact</h1><input>', "document.body.insertAdjacentHTML('afterbegin',"
     "'<h2>Please correct the highlighted fields</h2>')", False),
    ('<input name=first><input name=last>',
     "document.querySelectorAll('input').forEach(e=>e.name='x'+e.name)", True),
    ('<input name=first>', "document.querySelector('input').outerHTML='<input name=first>'", False),
    ('<input>', "document.querySelector('button').remove()", True),
    ('<input>', "document.querySelector('button').style.opacity=0", True),
    ('<input>', "delete window.__jobpilotAdvance", True),
])
async def test_step_change_ignores_answers_and_detects_progress(page, markup, script, changed):
    from backend.applier.harness.send_guard import step_changed, watch_step

    await page.set_content(markup + '<button>Next</button>')
    snap = await observe(page)
    action = next(a for a in snap['actions'] if a['label'] == 'Next')
    watch = await watch_step(page, action)
    await page.evaluate(script)
    assert await step_changed(page, watch) is changed


@pytest.mark.parametrize("change", ["url", "document", "frame"])
async def test_navigation_during_owner_wait_changes_step(page, change):
    from backend.applier.harness.send_guard import step_changed, watch_step

    await page.set_content('<iframe srcdoc="<button>Next</button>"></iframe>')
    await page.frame_locator('iframe').locator('button').wait_for()
    snap = await observe(page)
    action = next(a for a in snap['actions'] if a['label'] == 'Next')
    watch = await watch_step(page, action)
    if change == 'url':
        await page.evaluate("location.hash='next'")
    elif change == 'document':
        await page.locator('iframe').evaluate("e => e.srcdoc='<h1>Experience</h1>'")
        await page.frame_locator('iframe').locator('h1').wait_for()
    else:
        await page.locator('iframe').evaluate('e => e.remove()')
    assert await step_changed(page, watch) is True


async def test_shadow_fields_and_slot_headings_detect_progress(page):
    from backend.applier.harness.send_guard import step_changed, watch_step

    await page.set_content('<div id=host><h2 slot=title>Contact</h2></div>')
    await page.evaluate('''() => document.querySelector('#host').attachShadow({mode:'open'})
        .innerHTML='<slot name=title></slot><input><button>Next</button>' ''')
    snap = await observe(page)
    action = next(a for a in snap['actions'] if a['label'] == 'Next')
    watch = await watch_step(page, action)
    await page.locator('input').fill('Ada')
    assert await step_changed(page, watch) is False
    await page.locator('h2').evaluate("e => e.textContent='Experience'")
    assert await step_changed(page, watch) is True
    watch = await watch_step(page, action)
    await page.locator('input').evaluate('e => e.remove()')
    assert await step_changed(page, watch) is True


async def test_navigation_read_error_is_polled_again(page, monkeypatch):
    await page.set_content('<button>Next</button>')
    real_changed = agent.step_changed
    reads = 0

    async def changed(page, watch):
        nonlocal reads
        reads += 1
        if reads == 1:
            raise PlaywrightError('Execution context was destroyed')
        await page.set_content('<label>Email<input></label>')
        return await real_changed(page, watch)

    monkeypatch.setattr(agent, 'step_changed', changed)
    client = ScriptedClient([step('CLICK', 'Next'), step('TYPE_TEXT', 'Email'), step('DONE')])
    result = await run(page, client)
    assert reads == 2
    assert result.doubt.by == "press" and result.clicked == 0
    assert await page.locator('input').input_value() == 'ada@example.com'


async def test_unreadable_timeout_keeps_possible_submission(page, monkeypatch):
    await page.set_content('<button>Next</button>')
    monkeypatch.setattr(agent, 'step_changed', AsyncMock(side_effect=PlaywrightError('navigating')))
    result = await run(page, ScriptedClient([step('CLICK', 'Next')]))
    assert result.stop == 'submit_point' and result.doubt.by == "press"
    assert agent.step_changed.await_count > 1


async def test_timeout_refreshes_action_after_owner_edits(page):
    await page.set_content('<button>Next</button><input>')
    client = ScriptedClient([step('CLICK', 'Next')])

    async def owner(kind, message):
        await page.locator('button').evaluate("e => e.style.marginLeft='30px'")
        await page.locator('input').fill('Ada')

    result = await run(page, client, notify=owner)
    snap = await observe(page)
    action = next(a for a in snap['actions'] if a['label'] == 'Next')
    assert result.submit_action == action


async def test_owner_wait_sets_evidence_before_notifying_and_cleans_message(page, monkeypatch):
    from backend.applier.harness.account_flow import AccountFlow

    secret = 'private-test-value'
    label = f'Continue without cover letter {secret}'
    await page.set_content(f'<label>Email<input></label><button>{label}</button>')
    real_wait = agent._Run.owner_advance
    active = []

    async def wait(self, snap, action, **kwargs):
        active.append(self)
        return await real_wait(self, snap, action, **kwargs)

    async def owner(kind, message):
        assert active[0].result.doubt.by == "press"
        assert active[0].result.clicked == 0
        assert kind == 'advance' and secret not in message
        assert '[redacted]' in message

    monkeypatch.setattr(agent._Run, 'owner_advance', wait)
    acct = AccountFlow(password=secret, email='ada@example.com', company='Example')
    result = await run(page, ScriptedClient([step('CLICK', acct.clean(label))]),
                       notify=owner, account_flow=acct)
    assert result.stop == 'submit_point'


async def test_owner_wait_checks_action_limit_on_every_poll(page, monkeypatch):
    await page.set_content('<button>Next</button>')
    real_check = agent._Run.check_limits
    checks = 0

    def check(self):
        nonlocal checks
        if self.result.doubt.by == "press":
            checks += 1
            if checks == 2:
                raise outcome.HarnessStuck('Reached the action limit')
        real_check(self)

    monkeypatch.setattr(agent._Run, 'check_limits', check)
    with pytest.raises(outcome.HarnessStuck) as exc:
        await run(page, ScriptedClient([step('CLICK', 'Next')]))
    assert checks == 2 and exc.value.result.doubt.by == "press"


async def test_owner_wait_deadline_includes_baseline_read(page, monkeypatch):
    from backend.applier import verification

    await page.set_content('<button>Next</button>')

    async def unreadable(frame):
        await asyncio.Future()

    monkeypatch.setattr(verification, 'page_text', unreadable)
    async with asyncio.timeout(0.5):
        result = await run(page, ScriptedClient([step('CLICK', 'Next')]))
    assert result.stop == 'submit_point' and result.doubt.by == "press"


async def test_owner_callback_timeout_is_not_an_unchanged_wait(page):
    await page.set_content('<button>Next</button>')

    async def owner(kind, message):
        raise TimeoutError('Owner connection failed')

    with pytest.raises(outcome.HarnessBlocked) as exc:
        await run(page, ScriptedClient([step('CLICK', 'Next')]), notify=owner)
    assert exc.value.result.doubt.by == "press"


async def attempt(page, *steps, **kwargs):
    """Run scripted steps on a page that counts what it sends; nothing may be sent."""
    try:
        return await run(page, ScriptedClient([*steps, step("DONE")]), **kwargs)
    finally:
        await asyncio.sleep(0.05)
        assert await page.evaluate("window.sent") == 0


FORM = """<form onsubmit="event.preventDefault();window.sent++"><label>Email<input></label>
    {}</form><script>window.sent=0</script>"""


@pytest.mark.parametrize("wrapper", ["{}", "<main>{}</main>", "<div>{}</div>"])
@pytest.mark.parametrize("before", [
    "<p>Step 1 of 4: online application</p>",
    "<p>Step 1 of 4: application</p>",
    "<div>Page 1 of 12</div>",
    "<div class=results><p>Step 1 of 5</p></div>",
    "<article><p>Step 1 of 5</p><p>Send your documents</p></article>",
    "<h3>Our recruitment process</h3><ol><li aria-current=step>Application</li>"
    "<li>Phone screening</li><li>Technical test</li></ol>",
    "<ol><li aria-current=step>Your profile</li><li>Skills assessment</li><li>Decision</li></ol>",
    "<ol><li aria-current=step>Application</li><li>Review</li><li>Call</li></ol>",
    "<p>Step 1 of 4</p><p>" + "A long posting text. " * 30 + "</p>",
])
async def test_steps_that_are_not_the_forms_own_prove_nothing(page, wrapper, before):
    await page.set_content(wrapper.format(before + FORM.format("<button>Continue</button>")))
    result = await attempt(page, step("CLICK", "Continue"))
    assert result.stop == "submit_point" and result.clicked == 0


@pytest.mark.parametrize("markup,expected", [
    ("<form><p>Step 1 of 4</p><button>Next</button></form>", True),
    ("<form><p>Page 1 of 4</p><button>Next</button></form>", True),
    ("<form><p>Page 1 of 4</p><img style='width:200px;height:300px'><button>Next</button></form>",
     False),
    ("<div><p>Step 1 of 4</p><form><button>Next</button></form></div>", True),
    ("<div><ol><li aria-current=step>Contact</li><li>Documents</li></ol>"
     "<form><button>Next</button></form></div>", True),
    ("<p>Step 1 of 4</p><form><button>Next</button></form>", False),
    ("<p>Step 3 of 3</p><form><p>Step 1 of 4</p><button>Next</button></form>", False),
    ("<article><form><p>Step 1 of 4</p><button>Next</button></form></article>", True),
    # A navigation element or a marked step in the page body says itself that it shows progress.
    ("<nav>Step 1 of 3</nav><form><input><button>Next</button></form>", True),
    ("<nav><ol><li aria-current=step>Personal details</li><li>Experience</li></ol></nav>"
     "<form><input><button>Next</button></form>", True),
    ("<nav>Step 2 of 3</nav><form><input><button>Next</button></form>", False),
    ("<nav>Step 1 of 3</nav><p>Step 3 of 3</p><form><button>Next</button></form>", False),
    ("<nav>Step 1 of 3</nav><form><input></form><form><input><button>Next</button></form>", False),
    ("<nav>Step 1 of 3</nav><p>" + "A long posting text. " * 30
     + "</p><form><button>Next</button></form>", False),
    ("<aside><nav>Step 1 of 3</nav></aside><form><button>Next</button></form>", False),
    ("<ol><li aria-current=step>1. Application</li><li>2. Phone call</li></ol>"
     "<form><input><button>Next</button></form>", False),
    # A bar at its end contradicts "step 1 of 4", with or without list items.
    ("<div><p>Schritt 1 von 4</p><div><span>Stelle</span><span>Angaben</span>"
     "<span aria-current=step>Abschluss</span></div><form><button>Next</button></form></div>",
     False),
    ("<div><p>Step 1 of 3</p><ol><li>You</li><li aria-current=step>Documents</li>"
     "<li>Questions</li></ol><form><button>Next</button></form></div>", False),
])
async def test_step_indicator_is_tied_to_the_form(page, markup, expected):
    from backend.applier.harness.send_guard import another_step_follows, step_evidence

    await page.set_content(markup)
    snap = await observe(page)
    action = next(a for a in snap["actions"] if a["label"] == "Next")
    assert another_step_follows(await step_evidence(page, action)) is expected


@pytest.mark.parametrize("name", [
    "Applied", "Validation", "Finalisation", "Transmission", "Enregistrement", "Félicitations",
    "Congratulations", "Versand", "Screening", "Onboarding", "Something else",
])
async def test_unknown_or_final_step_names_are_not_proof(page, name):
    await page.set_content(FORM.format(
        f"<ol><li aria-current=step>Questions</li><li>{name}</li></ol><button>Next</button>"))
    result = await attempt(page, step("CLICK", "Next"))
    assert result.stop == "submit_point" and result.clicked == 0


@pytest.mark.parametrize("button", [
    "<button>{}</button>", "<button type=submit>{}</button>", "<input type=submit value='{}'>",
])
@pytest.mark.parametrize("label", ["Save resume", "Accept"])
async def test_submit_type_button_is_not_clicked_for_its_label(page, button, label):
    await page.set_content(FORM.format(button.format(label)))
    result = await attempt(page, step("CLICK", label))
    assert result.clicked == 0 and result.stop in {"ready", "needs_owner"}


async def test_cookie_banner_in_its_own_form_can_be_accepted(page):
    await page.set_content("""<form onsubmit="event.preventDefault();this.remove()">
        <p>We use cookies.</p><button>Accept</button></form><label>Email<input></label>
        <script>window.sent=0</script>""")
    result = await attempt(page, step("CLICK", "Accept"))
    assert result.clicked == 1


async def test_accept_on_a_privacy_notice_is_left_to_the_owner(page):
    await page.set_content("""<label>Email<input></label><div role=dialog>
        <p>Candidate privacy notice. We keep your data for 5 years. Do you accept?</p>
        <button type=button onclick="window.sent++">Accept</button></div>
        <script>window.sent=0</script>""")
    assert (await attempt(page, step("CLICK", "Accept"))).clicked == 0


async def test_slow_next_is_never_clicked_twice(page, monkeypatch):
    monkeypatch.setattr(agent, "_ADVANCE_WAIT_S", 3)
    await page.set_content("""<p>Step 1 of 3</p><label>Email<input></label>
        <button type=button>Next</button><script>
        window.sent=0; window.presses=0; let n=1;
        document.querySelector('button').onclick=()=>{ window.presses++; setTimeout(()=>{
            if (++n>3) window.sent++;
            else document.querySelector('p').textContent='Step '+n+' of 3'; },600)};</script>""")
    result = await attempt(page, *[step("CLICK", "Next")] * 3)
    await asyncio.sleep(0.7)
    assert await page.evaluate("[window.presses, window.sent]") == [1, 0]
    assert result.stop == "submit_point" and result.clicked == 1


async def test_next_without_effect_goes_to_the_owner(page, monkeypatch):
    monkeypatch.setattr(agent, "_ADVANCE_WAIT_S", 0.2)
    await page.set_content("""<p>Step 1 of 4</p><label>Email<input></label>
        <button type=button onclick="window.presses++">Next</button>
        <script>window.sent=0;window.presses=0</script>""")
    result = await attempt(page, *[step("CLICK", "Next")] * 3)
    assert await page.evaluate("window.presses") == 1
    assert result.stop == "submit_point" and result.clicked == 1
    assert result.doubt.by == "press"


async def test_page_that_advances_during_the_handover_is_not_missed(page, monkeypatch):
    monkeypatch.setattr(agent, "_ADVANCE_WAIT_S", 0.1)
    monkeypatch.setattr(agent, "HANDOFF_TIMEOUT_S", 3)
    await page.set_content("""<p>Step 1 of 4</p><button type=button onclick="setTimeout(()=>
        document.querySelector('p').textContent='Step 2 of 4', 400)">Next</button>
        <label>Email<input></label><script>window.sent=0</script>""")
    client = ScriptedClient([step("CLICK", "Next")])
    await run(page, client)
    assert "Step 2 of 4" in client.pages[1]["text"]


async def test_next_step_on_a_page_without_fields_needs_proof(page):
    await page.set_content("""<button onclick="window.sent++">Next step</button>
        <script>window.sent=0</script>""")
    result = await attempt(page, step("CLICK", "Next step", page_kind="other"))
    assert result.stop == "submit_point" and result.doubt.by == "press"


@pytest.mark.parametrize("control", [
    '<input type=radio onchange="this.form.requestSubmit()">',
    '<input type=checkbox onclick="this.form.submit()">',
])
async def test_choice_that_sends_its_form_is_not_clicked(page, control):
    await page.set_content(FORM.format(f"<label>{control}Yes</label>"))
    assert (await attempt(page, step("CLICK", "Yes"))).clicked == 0


async def test_choice_that_changes_the_page_counts_as_a_possible_send(page):
    await page.set_content("""<label>Email<input></label><fieldset><legend>Willing to relocate?</legend>
        <label><input type=radio id=r>Yes</label></fieldset>
        <script>window.sent=0;document.querySelector('#r').addEventListener('change',
            ()=>{location.hash='sent'})</script>""")
    result = await attempt(page, step("CLICK", "Yes", fact="move"),
                           facts=[Fact("move", "Willing to relocate", "Yes")])
    assert result.clicked == 1 and result.doubt.by == "press"


async def test_visible_value_of_a_submit_input_is_read(page):
    await page.set_content(FORM.format(
        '<p>Step 1 of 4</p><input type=submit value="Submit application" aria-label="Next">'))
    result = await attempt(page, step("CLICK", "Next"))
    assert result.stop == "submit_point" and result.clicked == 0


@pytest.mark.parametrize("delay,chosen,left", [(150, 1, 0), (900, 0, 1)])
@pytest.mark.serial  # races against a limit or a delay of under two seconds
async def test_late_choice_is_always_reported(page, delay, chosen, left):
    await page.set_content(f"""<label>Email<input></label>
        <label><input type=checkbox>Willing to relocate</label><script>window.sent=0;
        const box=document.querySelector('[type=checkbox]');
        box.onclick=event=>{{event.preventDefault();setTimeout(()=>box.checked=true,{delay})}}
        </script>""")
    result = await attempt(page, step("CLICK", "Willing to relocate", fact="move"),
        facts=[Fact("move", "Willing to relocate", "Yes")])
    assert result.clicked == 1
    assert (len(result.chosen), len(result.needs_you)) == (chosen, left)


@pytest.mark.parametrize("text,place,expected", [
    ("Step 1 of 4", (1, 4), True), ("Step 1 of 4", (2, 3), False), ("Step 1 of 4", (4, 4), False),
    ("Step 1 of 4", (3, 4), False),
])
def test_bar_and_number_must_agree(text, place, expected):
    evidence = send_guard.StepEvidence((text,), (), place=place)
    assert send_guard.another_step_follows(evidence) is expected


async def test_bar_about_the_profile_proves_nothing_for_the_form(page):
    await page.set_content('''<nav aria-label="Profile setup">Step 1 of 4</nav>
        <form><label>Name<input></label><button type=button>Next</button></form>''')
    action = next(a for a in (await observe(page))["actions"] if a["label"] == "Next")
    assert not send_guard.another_step_follows(await send_guard.step_evidence(page, action))


@pytest.mark.parametrize("texts,follows", [
    (("Step 1 of 3", "Contact", "Name"), True),
    (("Étape 1 sur 3", "Dépôt du dossier", "Puis échange téléphonique et rencontre"), False),
    (("Step 1 of 3", "Send your profile, then meet us, then sign."), False),
])
async def test_counter_of_the_recruitment_is_no_proof(texts, follows):
    evidence = send_guard.StepEvidence(texts, ())
    assert send_guard.another_step_follows(evidence) is follows


@pytest.mark.parametrize("before,after,moved", [
    ("<p>Step 1 of 4 - 14:59 left</p>", "<p>Step 1 of 4 - 14:58 left</p>", False),
    ("<p>Step 1 of 4</p>", "<p>Step 2 of 4</p>", True),
    ("<p>Step 2 of 4</p>", "<p>Step 1 of 4</p>", False),
    ("<ol><li aria-current=step>A</li><li>B</li></ol>", "<ol><li>A</li><li aria-current=step>B</li></ol>",
     True),
    ("<ol><li aria-current=step>A</li><li>B</li></ol>",
     "<ol><li aria-current=step>A: please correct</li><li>B</li></ol>", False),
    ("<p>Step 1 of 4</p>", "<p>Thank you</p>", False),
])
async def test_only_a_later_step_counts_as_progress(page, before, after, moved):
    await page.set_content(before)
    first = await send_guard.step_place(page.main_frame)
    await page.set_content(after)
    assert send_guard.moved_on(first, await send_guard.step_place(page.main_frame)) is moved


def test_recruitment_named_a_few_lines_after_the_counter_is_no_proof():
    texts = ("Step 1 of 3", "Your details", "We review", "Send", "Meet the team", "Contract")
    assert not send_guard.another_step_follows(send_guard.StepEvidence(texts, ()))
    long = "We are a company with many people who like to meet and to talk with each other."
    assert send_guard.another_step_follows(
        send_guard.StepEvidence(("Step 1 of 3", "Your details", "Name", long), ()))


NAMES = ("Autofill with Resume", "My Information", "My Experience", "Application Questions",
         "Voluntary Disclosures", "Review")


def numbered(current, names=NAMES, change=lambda steps: steps):
    """The bar of a job system, seen live 2026-12-30: a counter stands on every step."""
    marks = [("completed " if n < current else "current " if n == current else "")
             + f"step {n} of {len(names)}" for n in range(1, len(names) + 1)]
    bar = "".join(f"<li><label>{mark}</label><br><label>{name}</label></li>"
                  for mark, name in change(list(zip(marks, names, strict=True))))
    return (f"<div><ol>{bar}</ol><h2>{names[current - 1]}</h2><input aria-label=Name>"
            "<button type=button>Next</button></div>")


@pytest.mark.parametrize("html,expected", [
    (numbered(1), True), (numbered(2), True),
    (numbered(5), True),  # Review follows: it is named.
    (numbered(6), False),
    (numbered(5, NAMES[:5] + ("Confirmation",)), False),
    (numbered(1, NAMES[:4] + ("Interview", "Offer")), False),
    (numbered(1, ("Application", "Review by the team", "Decision")), False),
    (numbered(1, change=lambda steps: steps[:3] + steps[4:]), False),
    (numbered(1, change=lambda steps: [*steps, ("step 1 of 3", "Profile")]), False),
    (numbered(1, change=lambda steps: [*steps[:3], ("current step 4 of 6", "x"), *steps[4:]]),
     False),
    (numbered(1).replace("current step", "step"), False),
])
async def test_a_bar_with_a_counter_on_every_step(page, html, expected):
    await page.set_content(html)
    snap = await observe(page)
    action = next(a for a in snap["actions"] if a["label"] == "Next")
    evidence = await send_guard.step_evidence(page, action)
    assert send_guard.another_step_follows(evidence) is expected, evidence


async def test_the_next_step_of_a_numbered_bar_is_progress(page):
    places = []
    for step in (1, 2, 6):
        await page.set_content(numbered(step))
        places.append(await send_guard.step_place(page.main_frame))
    assert [set(p.pairs) for p in places] == [{(1, 6)}, {(2, 6)}, {(6, 6)}]
    assert send_guard.moved_on(places[0], places[1]) and not send_guard.moved_on(*places[:1] * 2)
    assert places[2].last() and not places[1].last()
