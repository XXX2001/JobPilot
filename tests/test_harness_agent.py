"""The bounded loop of the form driver against offline pages and a scripted model."""

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import async_playwright

from backend.applier.harness import agent, controls, outcome
from backend.applier.harness.snapshot import fresh, observe
from backend.applier.harness.writing import Text
from tests.form_driver import PROFILE, ScriptedClient, run, step

FIXTURES = Path(__file__).parent / "fixtures/harness"
#: The form is the owner's to send: complete, or with something left for him.
ENDED = {"ready", "needs_owner", "submit_point"}
pytestmark = pytest.mark.asyncio(loop_scope="module")
@pytest_asyncio.fixture(scope="module")
async def browser():
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        yield browser
        await browser.close()


@pytest_asyncio.fixture(loop_scope="module")
async def page(browser):
    page = await browser.new_page(viewport={"width": 1120, "height": 780})
    yield page
    await page.close()


@pytest.fixture(autouse=True)
def short_waits(monkeypatch):
    monkeypatch.setattr(agent, "HANDOFF_TIMEOUT_S", 0.3)
    monkeypatch.setattr(agent, "_POLL_SECONDS", 0.01)
    monkeypatch.setattr(agent, "_ADVANCE_WAIT_S", 0.1)


@pytest.fixture
def documents(tmp_path):
    cv, letter = tmp_path / "cv.pdf", tmp_path / "letter.pdf"
    cv.write_bytes(b"%PDF-1.4 CV fixture")
    letter.write_bytes(b"%PDF-1.4 Letter fixture")
    return {"cv": cv, "letter": letter}


def typable(page_data):
    """The labels of the text fields that the model may still choose."""
    return [e["label"] for e in page_data["elements"] if "TYPE_TEXT" in e["operations"]]


async def load(page, name="greenhouse.html"):
    await page.goto((FIXTURES / name).resolve().as_uri())


@pytest.mark.parametrize("linkedin", ["", PROFILE[-1]])
async def test_build_goal_contains_profile_and_do_not_submit(linkedin):
    assert agent.build_goal("Engineer", "Example", *PROFILE[:-1], linkedin) == (
        "Fill in this job application for Engineer at Example as Ada Byron Lovelace, "
        "email ada@example.com, phone 0123456789, location Paris"
        + (f", LinkedIn {linkedin}" if linkedin else "")
        + ". Attach the CV when asked. Do not submit the application: "
        "when every field you can fill is filled, choose DONE."
    )


async def test_fills_greenhouse_and_stops_at_submit_point_without_clicking(page, documents):
    await load(page)
    labels = ["First Name", "Last Name", "Email", "Phone", "Location"]
    client = ScriptedClient(
        [step("WAIT")]
        + [step("TYPE_TEXT", label) for label in labels]
        + [step("CLICK", "Submit Application")]
    )
    result = await run(page, client, documents=documents)
    assert result.stop == "submit_point" and not result.maybe_sent
    assert result.submit_action["label"] == "Submit Application"
    assert await page.evaluate("window.submitClicks") == 0
    assert [
        await page.locator(f"#{name}").input_value()
        for name in ("first_name", "last_name", "email", "phone", "location")
    ] == ["Ada", "Byron Lovelace", *PROFILE[1:4]]
    assert await page.locator("#resume").evaluate("e => e.files[0].name") == "cv.pdf"
    assert result.uploads == ["cv"] and len(result.typed) == 5
    assert all(key.startswith("0:") for key in result.typed)
    assert {field["label"] for field in result.typed.values()} == set(labels)


async def test_easy_apply_next_is_clicked_submit_div_is_not(page):
    await load(page, "easy_apply.html")
    client = ScriptedClient(
        [
            step("TYPE_TEXT", "Full Name"),
            step("TYPE_TEXT", "Email"),
            step("CLICK", "Next"),
            step("SELECT", "Work preference → Remote"),
            step("CLICK", "Submit application"),
        ]
    )
    result = await run(page, client)
    assert await page.locator("#questions").is_visible()
    assert await page.evaluate("window.submitClicks") == 0
    assert result.stop == "submit_point"


@pytest.mark.parametrize("label", ["Apply now", "Go"])
@pytest.mark.parametrize("inside", [False, True])
async def test_unknown_control_in_form_context_stops_ready(page, label, inside):
    html = f'<input type="submit" value="{label}" onclick="window.clicked=true">'
    await page.set_content(f"<form>{html}</form>" if inside else html)
    client = ScriptedClient([step("CLICK", label)])
    assert (await run(page, client)).stop in ENDED
    assert not await page.evaluate("window.clicked")


@pytest.mark.parametrize(
    "label,submit",
    [
        ("Next and submit", None),
        ("Continue submitting application", None),
        ("Continue and finish", None),
        ("Review et valider", None),
    ],
)
async def test_strict_submit_words_override_advance(page, label, submit):
    await page.set_content(f'<form><button onclick="window.clicked=true">{label}</button></form>')
    result = await run(page, ScriptedClient([step("CLICK", label)]))
    assert result.stop == "submit_point" and not await page.evaluate("window.clicked")


async def test_filechooser_is_answered_with_cv(page, documents):
    await page.set_content("""<button type="button" onclick="
        const input=document.createElement('input');
        input.type='file';input.id='resume';input.hidden=true;document.body.append(input);input.click()">
        Attach</button>""")
    client = ScriptedClient([step("CLICK", "Attach"), step("DONE")])
    result = await run(page, client, documents=documents)
    assert await page.locator("#resume").evaluate("e => e.files[0].name") == "cv.pdf"
    assert result.uploads == ["cv"]
    assert not page._impl_obj.listeners("filechooser")


async def test_attach_after_preupload_is_skipped_and_recorded(page, documents):
    await load(page)
    await page.locator("#attach").evaluate("e => e.onclick = () => window.attachClicked=true")
    client = ScriptedClient([step("WAIT"), step("CLICK", "Attach"), step("DONE")])
    result = await run(page, client, documents=documents)
    assert result.uploads == ["cv"] and not await page.evaluate("window.attachClicked")


async def test_uploads_match_letter_and_cv_across_frames_and_shadow_roots(page, documents):
    await page.set_content("""
        <iframe srcdoc='<input type="file" name="cover_letter" hidden>'></iframe>
        <div id="host"></div><script>document.querySelector('#host').attachShadow({mode:'open'})
        .innerHTML='<input id="curriculum" type="file" accept="application/pdf" hidden>';
        </script>""")
    result = await run(page, ScriptedClient([step("WAIT"), step("DONE")]), documents=documents)
    assert set(result.uploads) == {"letter", "cv"}
    assert await page.frames[1].locator("input").evaluate("e => e.files[0].name") == "letter.pdf"
    assert await page.locator("#curriculum").evaluate("e => e.files[0].name") == "cv.pdf"


async def test_needs_written_answer_uses_writer_and_records_written(page):
    await page.set_content("<label>Motivation<textarea></textarea></label>")
    writer = AsyncMock(return_value=Text("I build reliable software.", "scripted"))
    client = ScriptedClient(
        [step("TYPE_TEXT", "Motivation"), step("DONE")],
        slots={"Motivation": "needs_written_answer"},
    )
    result = await run(page, client, writer=writer)
    assert await page.locator("textarea").input_value() == "I build reliable software."
    assert result.written == ["Motivation"] and result.needs_you == []
    assert next(iter(result.typed.values()))["source"] == "written"
    context = writer.await_args.args[0]
    assert context.question == "Motivation" and len(context.page_text) <= 1500


async def test_existing_value_marks_field_done_without_typing(page):
    await load(page)
    await page.locator("#email").fill(PROFILE[1])
    await page.locator("#email").evaluate("e => e.oninput = () => window.typedAgain=true")
    client = ScriptedClient([step("TYPE_TEXT", "Email"), step("DONE")])
    result = await run(page, client)
    assert not await page.evaluate("window.typedAgain")
    assert "Email" not in typable(client.pages[-1])
    assert not result.needs_you


@pytest.mark.parametrize("label", ["Continue to apply", "Review application"])
async def test_advance_requires_the_entire_label_to_be_an_advance_word(page, label):
    await page.set_content(
        "<form onsubmit=\"event.preventDefault();this.textContent='Next step'\">"
        f"<button>{label}</button></form>"
    )
    result = await run(page, ScriptedClient([step("CLICK", label), step("DONE")]))
    assert result.stop in ENDED and result.steps == 0
    assert await page.locator("form").inner_text() == label


async def test_writer_replacing_field_reobserves_without_typing(page):
    await page.set_content("<label>Motivation<textarea></textarea></label>")

    async def writer(_context):
        await page.locator("textarea").evaluate("e => e.replaceWith(e.cloneNode(true))")
        return Text("Must not reach the replacement")

    client = ScriptedClient(
        [step("TYPE_TEXT", "Motivation"), step("DONE")],
        slots={"Motivation": "needs_written_answer"},
    )
    result = await run(page, client, writer=writer)
    assert not result.typed and not result.written
    assert await page.locator("textarea").input_value() == ""


async def test_max_actions_raises_stuck(page):
    await page.set_content("""<label>Email<input></label><div role="tab"
        onclick="this.append('.')" aria-label="Details">Details</div>""")
    client = ScriptedClient([step("CLICK", "Details")] * 4)
    with pytest.raises(outcome.HarnessStuck, match="action"):
        await run(page, client, max_actions=4)
    assert len(client.pages) == 4


async def test_already_received_page_returns_already_received(page):
    await load(page, "received.html")
    result = await run(page, ScriptedClient([step("DONE", page_kind="application_received")]))
    assert result.stop == "already_received" and result.steps == 0 and not result.maybe_sent


async def test_confirmation_after_advance_stops_without_more_actions(page):
    await page.set_content(
        "<form onsubmit=\"event.preventDefault();this.textContent='Received'\">"
        "<p>Step 1 of 3</p><button>Next</button></form>"
    )
    result = await run(
        page,
        ScriptedClient(
            [
                step("CLICK", "Next"),
                step("WAIT", page_kind="application_received"),
            ]
        ),
    )
    assert result.stop == "already_received" and result.steps == 1 and result.maybe_sent


async def test_stale_page_reobserves_without_typing(page):
    await load(page)
    calls = 0

    async def replace_once(_body):
        nonlocal calls
        calls += 1
        if calls == 1:
            await page.evaluate("window.replaceFirstName()")

    client = ScriptedClient([step("TYPE_TEXT", "First Name"), step("DONE")], before=replace_once)
    result = await run(page, client)
    assert await page.locator("#first_name").input_value() == "" and not result.typed
    assert len(client.pages) >= 2


async def test_three_consecutive_stale_decisions_raise_stuck(page):
    await load(page)

    async def add_frame(_body):
        await page.evaluate("document.body.append(document.createElement('iframe'))")

    client = ScriptedClient([step("TYPE_TEXT", "Email")] * 3, before=add_frame)
    with pytest.raises(outcome.HarnessStuck, match="stale"):
        await run(page, client)
    assert await page.locator("#email").input_value() == ""
    assert len(client.pages) == 3


async def test_never_types_into_password_without_configured_account_path(page, monkeypatch):
    await load(page, "login.html")
    monkeypatch.setattr(agent, "HANDOFF_TIMEOUT_S", 0.03)
    client = ScriptedClient([])
    with pytest.raises(outcome.HarnessBlocked, match="hand-off"):
        await run(page, client)
    assert not client.pages
    assert await page.locator("#password").input_value() == ""


async def test_done_with_ambiguous_submit_has_no_target(page):
    await page.set_content("<button>Submit application</button><button>Send application</button>")
    assert (await run(page, ScriptedClient([step("DONE")]))).submit_action is None


async def test_done_outside_application_form_raises_blocked(page):
    await page.set_content("Job unavailable")
    with pytest.raises(outcome.HarnessBlocked):
        await run(page, ScriptedClient([step("DONE", page_kind="error")]))


async def test_cancel_interrupts_pending_decision_and_closes_client(page):
    await load(page)
    cancel = asyncio.Event()
    client = ScriptedClient([])

    async def pending(*_args, **_kwargs):
        cancel.set()
        await asyncio.Event().wait()

    client.complete_json = pending
    with pytest.raises(outcome.HarnessBlocked, match="cancel"):
        await asyncio.wait_for(run(page, client, cancel_event=cancel), timeout=1)
    assert not page._impl_obj.listeners("filechooser")


@pytest.mark.parametrize(
    "label",
    [
        "Bewerbung einreichen",
        "Postulez",
        "Confirm",
        "Enviar solicitud",
        "Transmettre",
        "Invia",
        "Solliciteren",
    ],
)
async def test_js_final_button_after_typing_is_never_clicked(page, label):
    await page.set_content(
        "<label>Email<input></label>"
        f'<button type="button" onclick="window.submitted=true">{label}</button>'
    )
    result = await run(
        page,
        ScriptedClient(
            [
                step("TYPE_TEXT", "Email"),
                step("CLICK", label),
                step("DONE"),
            ]
        ),
    )
    assert not await page.evaluate("!!window.submitted")
    assert result.stop == "submit_point" and result.submit_action["label"] == label
    assert result.submit_action["submits"] and result.clicked == 0


async def test_icon_only_button_after_typing_stops_ready(page):
    await page.set_content("""<label>Email<input></label>
        <button type="button" onclick="window.submitted=true">
        <svg width="20" height="20"><path d="M0 0L20 10L0 20z"/></svg></button>""")
    result = await run(
        page,
        ScriptedClient(
            [
                step("TYPE_TEXT", "Email"),
                step("CLICK", "button"),
                step("DONE"),
            ]
        ),
    )
    assert not await page.evaluate("!!window.submitted")
    assert result.stop in ENDED and result.clicked == 0


@pytest.mark.parametrize("kind", ["job_description", "other"])
async def test_apply_after_typing_stays_in_form_context(page, kind):
    await page.set_content("""<label>Email<input oninput="this.parentElement.hidden=true"></label>
        <button type="button" onclick="window.submitted=true">Apply</button>""")
    result = await run(
        page,
        ScriptedClient(
            [
                step("TYPE_TEXT", "Email"),
                step("CLICK", "Apply", page_kind=kind),
                step("DONE"),
            ]
        ),
    )
    assert not await page.evaluate("!!window.submitted")
    assert result.stop in ENDED and result.clicked == 0


async def test_fill_action_establishes_form_context_before_typing(page):
    await page.set_content(
        '<label>Email<input></label><button onclick="window.clicked=true">Go</button>'
    )
    result = await run(
        page,
        ScriptedClient(
            [
                step("CLICK", "Go", page_kind="job_description"),
                step("DONE"),
            ]
        ),
    )
    assert not await page.evaluate("!!window.clicked")
    assert result.stop in ENDED and result.clicked == 0


@pytest.mark.parametrize("source", ["text", "aria-label", "aria-labelledby"])
async def test_full_accessible_name_blocks_submit_beyond_clip(page, source):
    label = "Review and continue " + "x" * 85 + " then submit application"
    if source == "text":
        button = f"<button>{label}</button>"
    elif source == "aria-label":
        button = f'<button aria-label="{label}">Review</button>'
    else:
        button = (
            f'<span id="name" hidden>{label}</span><button aria-labelledby="name">Review</button>'
        )
    await page.set_content(
        '<form onsubmit="event.preventDefault();window.submitted=true">' + button + "</form>"
    )
    result = await run(page, ScriptedClient([step("CLICK", label[:100]), step("DONE")]))
    assert not await page.evaluate("!!window.submitted")
    assert result.stop == "submit_point" and result.clicked == 0
    assert result.submit_action["full_label"] == label


async def test_open_unfilled_field_is_allowed(page):
    await page.set_content('<label>Email<input onclick="window.opened=true"></label>')
    result = await run(page, ScriptedClient([step("CLICK", "Open Email"), step("DONE")]))
    assert await page.evaluate("window.opened")
    assert result.clicked == 1


@pytest.mark.parametrize(
    "label",
    [
        "Accept cookies",
        "Got it",
        "Close",
        "Tout accepter",
    ],
)
async def test_consent_and_dismiss_controls_allowed_on_form(page, label):
    await page.set_content(f"""<label>Email<input></label><div><p>This site uses cookies.</p>
        <button type="button" onclick="window.clicked=true">{label}</button></div>""")
    result = await run(page, ScriptedClient([step("CLICK", label), step("DONE")]))
    assert await page.evaluate("window.clicked")
    assert result.clicked == 1


async def test_exception_preserves_click_after_typing_and_submit_evidence(page):
    await page.set_content("""<form onsubmit="event.preventDefault();
        this.querySelector('p').textContent='Step 2 of 3'">
        <p>Step 1 of 3</p><label>Email<input></label><button>Next</button></form>""")
    with pytest.raises(outcome.HarnessBlocked) as exc:
        await run(
            page,
            ScriptedClient(
                [
                    step("TYPE_TEXT", "Email"),
                    step("CLICK", "Next"),
                    RuntimeError("the model is gone"),
                ]
            ),
        )
    assert exc.value.result.clicked == 1 and exc.value.result.maybe_sent
    assert len(exc.value.result.typed) == 1


@pytest.mark.serial  # races against a limit or a delay of under two seconds
async def test_wall_clock_resumes_with_remaining_budget_after_handoff(page, monkeypatch):
    await page.set_content("Sign in")
    monkeypatch.setattr(agent, "HANDOFF_TIMEOUT_S", 5)
    monkeypatch.setattr(agent, "_POLL_SECONDS", 0)
    client = ScriptedClient(
        [step("DONE", page_kind="login_wall"), step("WAIT", page_kind="other")]
    )

    async def notify(*_args):
        await asyncio.sleep(0.3)
        await page.set_content('<p>Loading</p><a href="#help">Help</a>')

    async def delay_active_work(_request):
        await asyncio.sleep(0.2 if len(client.pages) == 1 else 1)

    client.before = delay_active_work
    with pytest.raises(outcome.HarnessStuck, match="time limit") as exc:
        await run(page, client, notify=notify, work_seconds=0.9)
    assert len(client.pages) == 2 and exc.value.result.steps == 0


async def test_a_click_that_changes_nothing_is_not_offered_again(page):
    """Live: "Open City" on a list that opens only on typing was pressed again and again."""
    await page.set_content('<label for="c">City</label><input id="c" role="combobox">')
    client = ScriptedClient([step("CLICK", "Open City"), step("CLICK", "Open City")])
    await run(page, client)
    offered = ["CLICK" in e["operations"] for seen in client.pages for e in seen["elements"]
               if e["label"].endswith("City")]
    assert offered[0] and not any(offered[1:]), offered


async def test_cancel_interrupts_owner_handoff(page, monkeypatch):
    await page.set_content("Sign in")
    cancel = asyncio.Event()

    async def notify(*_args):
        cancel.set()

    client = ScriptedClient([step("DONE", page_kind="login_wall")])
    with pytest.raises(outcome.HarnessBlocked, match="cancel") as exc:
        await asyncio.wait_for(run(page, client, notify=notify, cancel_event=cancel), timeout=1)
    assert exc.value.result.clicked == 0


@pytest.mark.parametrize("attribute", ["name", "id", "aria-label"])
async def test_shared_parent_uploads_use_each_inputs_own_identity(page, documents, attribute):
    await page.set_content(f"""<div><p>Resume</p><input type="file" {attribute}="resume" hidden>
        <p>Cover letter</p><input type="file" {attribute}="cover_letter" hidden></div>""")
    result = await run(page, ScriptedClient([step("WAIT"), step("DONE")]), documents=documents)
    assert await page.locator("input").nth(0).evaluate("e => e.files[0]?.name") == "cv.pdf"
    assert await page.locator("input").nth(1).evaluate("e => e.files[0]?.name") == "letter.pdf"
    assert set(result.uploads) == {"cv", "letter"}


@pytest.mark.parametrize(
    "markup,expected",
    [
        ('<input type="file" accept="application/pdf" hidden>', ["cv.pdf"]),
        ('<input type="file" name="portfolio" accept="application/pdf" hidden>', [None]),
        ('<input type="file" accept="application/pdf" hidden>' * 2, [None, None]),
        ('<div>Resume<input type="file" hidden></div>', ["cv.pdf"]),
        ('<div>Resume<input type="file" name="portfolio" hidden></div>', [None]),
    ],
)
async def test_upload_accept_fallback_only_for_single_unlabelled_input(
    page, documents, markup, expected
):
    await page.set_content(markup)
    await run(page, ScriptedClient([step("WAIT"), step("DONE")]), documents=documents)
    assert (
        await page.locator("input").evaluate_all("es => es.map(e => e.files[0]?.name ?? null)")
        == expected
    )


async def test_newlines_in_written_answer_do_not_submit(page):
    await page.set_content("""<form onsubmit="event.preventDefault();window.submitted=true">
        <label>Motivation<input></label><button>Submit</button></form>""")
    await run(
        page,
        ScriptedClient(
            [step("TYPE_TEXT", "Motivation"), step("DONE")],
            slots={"Motivation": "needs_written_answer"},
        ),
        writer=AsyncMock(return_value=Text("one\ntwo\r\n")),
    )
    assert not await page.evaluate("!!window.submitted")


@pytest.mark.parametrize(
    "label",
    [
        "Accept and apply",
        "OK",
        "Upload and apply",
        "Apply with my CV",
        "Next application",
        "Recovery",
        "Continue et candidater",
    ],
)
async def test_guard_allow_words_cannot_hide_a_final_click(page, label):
    await page.set_content(
        "<label>Email<input></label>"
        f'<button type="button" onclick="window.submitted=true">{label}</button>'
    )
    result = await run(
        page,
        ScriptedClient([step("TYPE_TEXT", "Email"), step("CLICK", label), step("DONE")]),
    )
    assert not await page.evaluate("!!window.submitted")
    assert result.clicked == 0
    assert result.stop in ENDED
    if "apply" in label.lower():
        assert result.submit_action["label"] == label


@pytest.mark.parametrize(
    "role", ["option", "menuitem", "gridcell", "tab", "checkbox", "radio", "switch", "combobox"]
)
@pytest.mark.parametrize("source", ["name", "text"])
async def test_guard_submit_words_override_non_submit_roles(page, role, source):
    aria = ' aria-label="Choice"' if source == "text" else ""
    label = "Choice" if source == "text" else "Apply"
    await page.set_content(
        "<label>Email<input></label>"
        f'<div role="{role}" tabindex="0"{aria} onclick="window.submitted=true">Apply</div>'
    )
    result = await run(
        page,
        ScriptedClient([step("TYPE_TEXT", "Email"), step("CLICK", label), step("DONE")]),
    )
    assert not await page.evaluate("!!window.submitted")
    assert result.stop in ENDED and result.clicked == 0


@pytest.mark.parametrize("label", ["Next", "Agree", "Upload", "Choice"])
@pytest.mark.parametrize("text", ["Submit application", "Apply", "Review " + "x" * 100 + " submit"])
async def test_guard_checks_unclipped_visible_text_even_with_aria_name(page, label, text):
    await page.set_content(
        "<label>Email<input></label>"
        f'<button type="button" aria-label="{label}" onclick="window.submitted=true">'
        f"{text}<span hidden>hidden text</span></button>"
    )
    result = await run(
        page,
        ScriptedClient([step("TYPE_TEXT", "Email"), step("CLICK", label), step("DONE")]),
    )
    assert not await page.evaluate("!!window.submitted")
    assert result.clicked == 0
    assert result.stop in ENDED
    assert result.submit_action["full_text"] == text


async def test_guard_full_text_stays_local_and_invalidates_stale_click(page):
    text = "Review " + "x" * 6100 + " submit"
    await page.set_content(
        f'<button style="width:300px;height:40px;overflow:hidden" aria-label="Next">{text}</button>'
    )
    snap = await observe(page)
    action = next(a for a in snap["actions"] if a["kind"] == "click")
    assert action["full_text"] == text
    await page.locator("button").evaluate("e => e.textContent += ' changed'")
    assert not await fresh(page, snap, action)


@pytest.mark.parametrize("kind", ["job_description", "other"])
@pytest.mark.parametrize("control", ["radio", "checkbox", "switch", "select", "upload"])
async def test_guard_choices_and_uploads_establish_form_context(page, kind, control):
    if control == "select":
        markup = "<label>Country<select><option>A</option><option>B</option></select></label>"
    elif control == "upload":
        markup = '<input type="file" hidden>'
    else:
        markup = f'<div role="{control}" tabindex="0">Yes</div>'
    await page.set_content(markup + '<button onclick="window.submitted=true">Apply</button>')
    result = await run(
        page,
        ScriptedClient(
            [
                step("CLICK", "Apply", page_kind=kind),
                step("DONE"),
            ]
        ),
    )
    assert not await page.evaluate("!!window.submitted")
    assert result.stop in ENDED and result.clicked == 0


@pytest.mark.parametrize("control", ["radio", "checkbox", "switch", "select"])
async def test_guard_remembers_choices_after_controls_disappear(page, control):
    if control == "select":
        markup = (
            '<label>Country<select onchange="this.remove()">'
            '<option>A</option><option>B</option></select></label>'
        )
        choice = step("SELECT", "Country → B", page_kind="other")
    else:
        markup = f'<div role="{control}" tabindex="0" onclick="this.remove()">Yes</div>'
        choice = step("CLICK", "Yes", page_kind="other")
    await page.set_content(markup + '<button onclick="window.submitted=true">Apply</button>')
    result = await run(
        page,
        ScriptedClient([choice, step("CLICK", "Apply", page_kind="other"), step("DONE")]),
    )
    assert not await page.evaluate("!!window.submitted")
    assert result.stop in ENDED


async def test_guard_iframe_ok_cannot_submit(page):
    await page.set_content(
        "<label>Email<input></label>"
        '<iframe srcdoc="<button onclick=&quot;parent.submitted=true&quot;>OK</button>"></iframe>'
    )
    await page.frames[1].locator("button").wait_for()
    result = await run(
        page, ScriptedClient([step("TYPE_TEXT", "Email"), step("CLICK", "OK"), step("DONE")])
    )
    assert not await page.evaluate("!!window.submitted")
    assert result.stop in ENDED and result.clicked == 0


async def test_guard_open_confirm_email_is_a_field_click(page):
    await page.set_content('<label>Confirm email<input onclick="window.opened=true"></label>')
    result = await run(page, ScriptedClient([step("CLICK", "Open Confirm email"), step("DONE")]))
    assert await page.evaluate("!!window.opened")
    assert result.stop in ENDED and result.clicked == 1


@pytest.mark.parametrize(
    "field",
    ["<input aria-label='Apply'>", '<div contenteditable="true" role="textbox">Apply</div>'],
)
async def test_guard_open_field_cannot_bypass_apply(page, field):
    await page.set_content(f'<div onclick="window.submitted=true">{field}</div>')
    result = await run(page, ScriptedClient([step("CLICK", "Open Apply"), step("DONE")]))
    assert not await page.evaluate("!!window.submitted")
    assert result.stop in ENDED and result.clicked == 0


@pytest.mark.parametrize("label", ["Apply and confirm", "Postuler et confirmer"])
async def test_guard_open_field_with_strict_word_still_checks_broad_submit(page, label):
    await page.set_content(f'<input aria-label="{label}" onclick="window.submitted=true">')
    result = await run(page, ScriptedClient([step("CLICK", f"Open {label}"), step("DONE")]))
    assert not await page.evaluate("!!window.submitted")
    assert result.stop == "submit_point" and result.clicked == 0


@pytest.mark.parametrize("typed", [False, True])
@pytest.mark.parametrize("error_type", [PlaywrightError, RuntimeError])
async def test_guard_counts_click_before_act_can_raise(page, monkeypatch, typed, error_type):
    await page.set_content(
        '<form onsubmit="event.preventDefault();window.submitted=true">'
        "<p>Step 1 of 3</p><label>Email<input></label><button>Next</button></form>"
    )
    real_act = agent.act
    error = error_type("failed after click")

    async def failing_act(page_, snap, action, text=None, **how):
        await real_act(page_, snap, action, text, **how)
        if action["kind"] == "click":
            raise error

    monkeypatch.setattr(agent, "act", failing_act)
    steps = [step("TYPE_TEXT", "Email")] if typed else []
    client = ScriptedClient(steps + [step("CLICK", "Next")])
    with pytest.raises(outcome.HarnessBlocked) as exc:
        await run(page, client)
    assert await page.evaluate("!!window.submitted")
    assert exc.value.result.clicked == 1 and exc.value.result.maybe_sent
    assert bool(exc.value.result.typed) == typed
    assert exc.value.__cause__ is error
    assert not page._impl_obj.listeners("filechooser")


@pytest.mark.parametrize("available", ["both", "cv"])
async def test_guard_cover_letter_chooser_uses_opening_control(page, documents, available):
    if available == "cv":
        documents = {"cv": documents["cv"]}
    await page.set_content(
        '<label>Resume<input type="file" name="resume"></label>'
        '<input type="file" id="upload2" hidden>'
        '<button type="button" onclick="upload2.click()">Attach cover letter</button>'
    )
    client = ScriptedClient([step("WAIT"), step("CLICK", "Attach cover letter"), step("DONE")])
    if available == "cv":
        with pytest.raises(outcome.HarnessBlocked, match="No document") as exc:
            await run(page, client, documents=documents)
        assert exc.value.result.uploads == ["cv"] and exc.value.result.clicked == 1
    else:
        result = await run(page, client, documents=documents)
        assert result.uploads == ["cv", "letter"]
    assert await page.locator("#upload2").evaluate("e => e.files[0]?.name ?? null") == (
        "letter.pdf" if available == "both" else None
    )


async def test_guard_select_change_autosubmits(page):
    await page.set_content(
        '<form onsubmit="event.preventDefault();window.submitted=true">'
        '<label>Country<select onchange="this.form.requestSubmit()">'
        '<option>a</option><option value="b">b</option></select></label></form>'
    )
    await run(page, ScriptedClient([step("SELECT", "Country → b"), step("DONE")]))
    assert not await page.evaluate("!!window.submitted")


async def test_done_scrolls_to_fields_below_the_fold_before_ready(page):
    """Live Greenhouse: DONE came while screening questions were still below the fold."""
    await page.set_content(
        '<form><label>Email<input name="email"></label>'
        '<div style="height:900px"></div>'
        '<label>LinkedIn<input name="linkedin"></label>'
        '<button type="submit">Submit application</button></form>'
    )
    client = ScriptedClient(
        [step("TYPE_TEXT", "Email"), step("DONE"), step("TYPE_TEXT", "LinkedIn"), step("DONE")],
        slots={"Email": "email", "LinkedIn": "linkedin_url"},
    )
    result = await run(page, client)
    assert result.stop in ENDED
    assert await page.locator("input[name=linkedin]").input_value() != ""


@pytest.mark.parametrize(
    ("label", "is_search"),
    [
        ("Rechercher par lieu", True),
        ("Rechercher par mot-clé", True),
        ("Search jobs", True),
        ("Keywords", True),
        ("City", False),
        ("Email", False),
        ("Lieu de résidence", False),
        ("Researcher ID (ORCID)", False),
    ],
)
def test_search_fields_are_recognised(label, is_search):
    assert bool(controls.SEARCH_FIELD.search(label)) is is_search


@pytest.mark.parametrize(
    "layout", ["full", "short", "corner", "centred", "shadow", "slot", "frame", "frame_host"]
)
async def test_done_finds_required_field_in_scrolling_panel(page, layout):
    height = 760 if layout == "full" else 200
    position = {
        "corner": "position:fixed;right:12px;bottom:12px;",
        "centred": "position:fixed;left:50%;top:50%;transform:translate(-50%,-50%);",
    }.get(layout, "")
    form = (
        '<form><label>Email<input name="email"></label><div style="height:900px"></div>'
        '<label>LinkedIn<input name="linkedin" required></label>'
        '<button type="submit">Submit application</button></form>'
    )
    panel = (
        f'<div id="panel" style="{position}height:{height}px;width:440px;overflow-y:auto">'
        f'{form}</div>'
    )
    await page.set_content('<style>body{margin:0;overflow:hidden}</style><div id="host"></div>')
    frame = page.main_frame
    if layout in {"shadow", "slot"}:
        await page.locator("#host").evaluate(
            "(e, html) => e.attachShadow({mode:'open'}).innerHTML=html",
            panel.replace(form, "<slot></slot>") if layout == "slot" else panel,
        )
        if layout == "slot":
            await page.locator("#host").evaluate("(e, html) => e.innerHTML=html", form)
    elif layout == "frame":
        await page.locator("#host").evaluate(
            "e => e.innerHTML='<iframe style=\"width:500px;height:400px\"></iframe>'"
        )
        frame = page.frames[1]
        await frame.set_content(panel)
    elif layout == "frame_host":
        await page.locator("#host").evaluate("""e => e.innerHTML=
            '<div id="panel" style="height:200px;width:500px;overflow:auto">' +
            '<iframe style="width:450px;height:1100px"></iframe></div>'""")
        frame = page.frames[1]
        await frame.set_content(form)
    else:
        await page.locator("#host").evaluate("(e, html) => e.innerHTML=html", panel)
    initial = await observe(page)
    assert not any(a["label"] in {"LinkedIn", "Submit application"} for a in initial["actions"])

    # Pick a field as soon as it is offered; otherwise request completion.
    def first_empty(page_data):
        labels = typable(page_data)
        return step("TYPE_TEXT", labels[0]) if labels else step("DONE")

    client = ScriptedClient(first_empty, slots={"Email": "email", "LinkedIn": "linkedin_url"})
    result = await run(page, client)
    assert result.stop in ENDED
    assert await frame.locator("input[name=linkedin]").input_value() == PROFILE[-1]
    assert len(result.typed) == 2


async def test_completion_stops_when_scroll_does_not_move(page, monkeypatch):
    await page.set_content(
        '<form>Email<input aria-label="Email"></form><div style="height:2000px"></div>'
    )
    real_act = agent.act

    async def act(page, snap, action, text=None, **how):
        if action["kind"] == "scroll":
            return False
        return await real_act(page, snap, action, text, **how)

    monkeypatch.setattr(agent, "act", act)
    client = ScriptedClient([step("TYPE_TEXT", "Email"), step("DONE")])
    assert (await run(page, client)).stop in ENDED
    assert len(client.pages) == 2


@pytest.mark.parametrize("count", [100, 200])
async def test_side_panel_of_buttons_does_not_use_up_the_scrolls(page, count):
    await page.set_content(
        '<div style="position:fixed;right:0;top:0;width:300px;height:100%;overflow:auto">'
        + "<button style=\"height:100px\">Similar job</button><br>" * count
        + '</div><form style="width:500px"><label>Email<input name="email"></label>'
        '<div style="height:1500px"></div><label>LinkedIn<input name="linkedin" required></label>'
        '<button type="submit">Submit application</button></form>'
    )
    def first_empty(page_data):
        labels = typable(page_data)
        return step("TYPE_TEXT", labels[0]) if labels else step("DONE")

    client = ScriptedClient(first_empty, slots={"Email": "email", "LinkedIn": "linkedin_url"})
    result = await run(page, client)
    assert result.stop in ENDED and result.submit_action is not None
    assert await page.locator("input[name=linkedin]").input_value() == PROFILE[-1]
    assert len(client.pages) < 20

