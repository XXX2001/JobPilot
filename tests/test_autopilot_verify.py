"""The Full-level form verifier: any concern, on any step, holds the send.

The model judges a `concern` on the page at every step (`form_model.py`). With `verify_forms`,
the worst of them counts for the whole form, and a form nobody judged is held like one with a
concern. These tests run the real queue, engine and driver on a local page, with scripted models.
What the judgement may permit (a consent box) is in test_autopilot_verify_tick.py as well.
"""

# ruff: noqa: F811 - pytest passes the imported fixtures by their names

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from backend.applier import prepare
from backend.applier.harness.form_model import CONCERNS
from backend.applier.harness.outcome import HarnessResult
from backend.applier.harness.runner import _doubts
from backend.database import AsyncSessionLocal
from backend.llm.base import LLMCallFailed
from tests.test_autopilot_send import (  # noqa: F401
    FILL,
    NAME,
    STEPS,
    auto,
    change,
    form,
    judging,
)
from tests.test_harness_facts import ScriptedModel
from tests.test_harness_runner import browser, offline, tab  # noqa: F401

pytestmark = pytest.mark.asyncio(loop_scope="module")

#: Every option on: the Full automation level. The verifier is the last of them.
FULL = dict(
    accept_terms=True, auto_pick=True, send_written=True, site_profile=True,
    declare_notices=True, verify_forms=True,
)

#: A page a deterministic gate holds whatever the model says: it asks the owner to pay.
FEE = "<p>An application fee of 25 EUR will be charged to your saved card.</p>"

#: A form of two pages: the model answers four times (a field, "Next", a field, "done").
TWO_PAGES = [*FILL, ("CLICK", "Next", "none"), ("TYPE_TEXT", "Notice period", "answer_1")]
NOTICE_PERIOD = [("Notice period", "2 months")]
HELD = "may not be a normal application"

#: A required box whose block holds a heading and a pointer that the fixed rules do not know: only
#: the verifier's judgement lets JobPilot tick it (the shape of a live form of 2026-12-30).
TICK = """<div><h4>Additional Questions</h4>
<p>Vous trouverez ici des détails sur notre avis de confidentialité.</p>
<div><p>Vous déclarez avoir lu et accepté l'avis de confidentialité.</p>
<label><input type="checkbox" id="x" required> J'accepte</label></div></div>"""


async def test_a_clean_form_is_sent_when_the_verifier_sees_no_concern(auto):
    """concern="none" at Full: the form still sends, exactly as without the verifier."""
    application, request = await auto.run(form(NAME), concern="none", **FULL)
    assert application.status == "applied" and auto.clicks == 1, request.reason


@pytest.mark.parametrize("concern", CONCERNS)
async def test_a_concern_holds_the_form_at_full(auto, concern):
    """Any concern but "none" at Full holds the form, with the concern named in the reason."""
    application, request = await auto.run(form(NAME), concern=concern, **FULL)
    assert application.status == "awaiting_submission" and auto.clicks == 0, request.reason
    assert concern in (request.reason or ""), request.reason
    assert "may not be a normal application" in (request.reason or "")


@pytest.mark.parametrize("concern", CONCERNS)
async def test_a_concern_is_ignored_when_verify_forms_is_off(auto, concern):
    """verify_forms off: the concern changes nothing, the clean form still sends."""
    options = {**FULL, "verify_forms": False}
    application, request = await auto.run(form(NAME), concern=concern, **options)
    assert application.status == "applied" and auto.clicks == 1, request.reason
    assert "may not be a normal application" not in (request.reason or "")


async def test_a_fee_page_still_holds_with_concern_none_the_verifier_is_additive(auto):
    """The invariant: a page the deterministic money gate holds stays held even when the model
    returns concern="none" and verify_forms is on. The verifier only adds holds, never sends."""
    application, request = await auto.run(form(NAME, FEE), concern="none", **FULL)
    assert application.status == "awaiting_submission" and auto.clicks == 0, request.reason
    # Held by the deterministic gate (it reads the fee), not by the verifier.
    assert "may not be a normal application" not in (request.reason or ""), request.reason
    assert "EUR" in (request.reason or "") or "fee" in (request.reason or "").lower(), request.reason


async def test_a_fee_page_with_a_concern_is_still_held(auto):
    """Belt and suspenders: a fee page with a concern is held too (either reason is a hold)."""
    application, request = await auto.run(form(NAME, FEE), concern="scam", **FULL)
    assert application.status == "awaiting_submission" and auto.clicks == 0, request.reason


# ── The concern belongs to the form, not to the step ──────────────────────────


@pytest.mark.parametrize("step", range(4))
@pytest.mark.parametrize("concern", ["scam", "unsure"])
async def test_a_concern_on_any_step_holds_the_form_whatever_later_steps_say(auto, concern, step):
    said = ["none"] * step + [concern, "none"]
    application, request = await auto.run(
        STEPS, TWO_PAGES, facts=NOTICE_PERIOD, concern=said, **FULL)
    assert auto.model.judged[step] == concern and len(auto.model.judged) >= 4
    assert application.status == "awaiting_submission" and auto.clicks == 0, request.reason
    assert HELD in request.reason and f"{concern}, seen at step {step + 1}" in request.reason


async def test_the_same_form_without_a_concern_is_sent(auto):
    application, request = await auto.run(STEPS, TWO_PAGES, facts=NOTICE_PERIOD, **FULL)
    assert application.status == "applied" and auto.clicks == 1, request.reason


async def test_the_worst_concern_is_the_one_that_is_told(auto):
    _, request = await auto.run(STEPS, TWO_PAGES, facts=NOTICE_PERIOD,
                                concern=["unsure", "scam", "off_topic", "none"], **FULL)
    assert auto.clicks == 0 and "(scam, seen at step 2)" in request.reason


@pytest.mark.parametrize("said", [[None], ["none", None, "none"]])
async def test_a_missing_judgement_is_never_read_as_none(auto, said):
    _, request = await auto.run(form(NAME), concern=said, **FULL)
    assert auto.clicks == 0 and HELD in request.reason and "unsure" in request.reason


async def test_a_missing_judgement_changes_nothing_with_the_verifier_off(auto):
    application, request = await auto.run(
        form(NAME), concern=[None], **{**FULL, "verify_forms": False})
    assert application.status == "applied" and auto.clicks == 1, request.reason


async def test_the_verifier_switched_on_during_a_form_holds_it(auto):
    """That form's judgements were not kept: nobody can say that there was no concern."""
    model = judging(ScriptedModel(FILL), "none")
    inner = model.complete_json

    async def switch_on(*args, **kwargs):
        await change(verify_forms=True)
        return await inner(*args, **kwargs)

    model.complete_json = switch_on
    _, request = await auto.run(form(NAME), models=[model], **{**FULL, "verify_forms": False})
    assert auto.clicks == 0 and "form check" in request.reason, request.reason


# ── A page that is still loading ──────────────────────────────────────────────

LOADER = "<p>Loading...</p>"


async def after_loading(auto, first, said, *, stays="", waits=1, page=None):
    """The model sees *first*, waits, and then sees the form, with *stays* beside it."""
    page = page or form(NAME)
    html = (f"<div id=m>{first}</div><template id=t>{page}{stays}</template><script>"
            "function load() { m.replaceChildren(t.content.cloneNode(true)); }</script>")
    model = judging(ScriptedModel([*[("WAIT", "other")] * waits, *FILL]), *said)
    inner = model.complete_json

    async def complete_json(*args, **kwargs):
        answer = await inner(*args, **kwargs)
        if len(model.judged) == waits:
            await auto.tab.page.evaluate("load()")
        return answer

    model.complete_json = complete_json
    return await auto.run(html, models=[model], **FULL)


FOOTER = "<h2>Process Engineer at Example</h2><p>© 2026 Example Inc. All rights reserved.</p>"
#: What a page shell shows while its form loads.
SHELL = f'<input type=search aria-label="Search jobs">{FOOTER}{LOADER}'


@pytest.mark.parametrize("first, stays, waits", [
    ("", "", 1), (LOADER, "", 1), (LOADER, "", 2), (SHELL, FOOTER, 1),
])
async def test_a_page_that_had_not_loaded_does_not_hold_the_form(auto, first, stays, waits):
    application, request = await after_loading(
        auto, first, ["not_loaded"] * waits + ["none"], stays=stays, waits=waits)
    assert application.status == "applied" and auto.clicks == 1, request.reason


@pytest.mark.parametrize("said", [
    *([concern, "none"] for concern in CONCERNS),  # "unsure" is a doubt, also with WAIT
    [None, "none"],                    # no judgement at all
    ["not_loaded", "unsure", "none"],  # a doubt of the page that has loaded
    ["not_loaded", "not_loaded"],      # not_loaded, while the model fills it: a contradiction
    ["not_loaded", None],
])
async def test_waiting_excuses_no_concern(auto, said):
    _, request = await after_loading(auto, LOADER, said)
    assert auto.clicks == 0 and HELD in request.reason, request.reason


def test_a_page_that_had_not_loaded_is_still_to_be_judged():
    """It takes nothing back, adds nothing, and leaves the form unjudged until the next step."""
    state = SimpleNamespace(verify_forms=True)
    result = HarnessResult("", None, {}, [], [], [], 0)
    result.judged("not_loaded")
    assert _doubts(result, state)
    result.judged("none")
    assert not _doubts(result, state)
    result.judged("not_loaded")  # the next page
    assert "had not loaded" in _doubts(result, state)[0]
    result.judged("none")
    assert not _doubts(result, state)
    result.judged("unsure")
    result.judged("not_loaded")
    result.judged("none")
    assert HELD in _doubts(result, state)[0]


async def test_a_form_that_stops_still_tells_what_the_model_found(auto):
    """The model fails after a finding: the owner is asked to finish the form, and is warned."""
    model = judging(ScriptedModel([*TWO_PAGES[:2], *[LLMCallFailed("gone")] * 9]), "scam", "none")
    _, request = await auto.run(STEPS, facts=NOTICE_PERIOD, models=[model], **FULL)
    assert auto.clicks == 0 and "scam, seen at step 1" in request.reason, request.reason


async def test_a_rejected_answer_warns_also_when_no_model_can_go_on(auto):
    rejected = [("WAIT", "no such page kind"), *[LLMCallFailed("gone")] * 9]
    model = judging(ScriptedModel([*TWO_PAGES[:1], *rejected]), "none", "scam")
    _, request = await auto.run(STEPS, facts=NOTICE_PERIOD, models=[model], **FULL)
    assert auto.clicks == 0 and "scam" in request.reason, request.reason


async def test_a_paused_autopilot_still_tells_what_the_model_found(auto):
    _, request = await auto.run(form(NAME), FILL, concern="scam", paused=True, **FULL)
    assert auto.clicks == 0 and HELD in request.reason, request.reason


# ── The box that only the judgement lets JobPilot tick ────────────────────────


async def test_the_judgement_ticks_a_box_the_fixed_rules_hold(auto):
    # The step that comes with the judgement is asked for again after the tick.
    application, request = await auto.run(form(NAME, TICK), [*FILL, *FILL], **FULL)
    assert application.status == "applied" and auto.clicks == 1, request.reason
    assert application.accepted_terms


@pytest.mark.parametrize("concern", ["scam", "unsure"])
async def test_no_box_is_ticked_after_a_concern_on_an_earlier_step(auto, concern):
    second = STEPS.replace("<button id=submit>", TICK + "<button id=submit>")
    application, request = await auto.run(
        second, TWO_PAGES, facts=NOTICE_PERIOD, concern=[concern, "none"], **FULL)
    assert auto.clicks == 0 and HELD in request.reason
    assert not await auto.tab.page.locator("#x").is_checked() and not application.accepted_terms


# ── Mode "auto": Claude takes over from the local server ──────────────────────


def local(steps, *concerns, served=("local",)):
    """The local server's model: it answers *steps*, and after them the server is gone."""
    model = judging(ScriptedModel([*steps, *[LLMCallFailed("could not reach")] * 9], "local"),
                    *(concerns or ["none"]))
    model.served_models = (AsyncMock(return_value=list(served)) if served
                           else AsyncMock(side_effect=LLMCallFailed("could not reach")))
    model._client = SimpleNamespace(close=AsyncMock())
    return model


async def paused():
    async with AsyncSessionLocal() as db:
        return await prepare.pause_now(db)


@pytest.mark.parametrize("served, answered", [
    ((), 0),          # off when the form starts
    (("other",), 0),  # running, with another model
    (("local",), 0),  # gone before its first answer
    (("local",), 1),
    (("local",), 2),  # gone in the middle of the form
    (("local",), 3),
])
async def test_in_auto_claude_finishes_the_form_when_the_server_is_gone(auto, served, answered):
    server = local(TWO_PAGES[:answered], served=served)
    claude = judging(ScriptedModel(TWO_PAGES[answered:], "sonnet"), "none")
    application, request = await auto.run(
        STEPS, facts=NOTICE_PERIOD, models=[server, claude], mode="auto", **FULL)
    assert application.status == "applied" and auto.clicks == 1, request.reason
    assert len(claude.judged) >= 1 and await paused() is None


@pytest.mark.parametrize("concern", CONCERNS)
async def test_a_concern_of_the_server_holds_the_form_that_claude_finishes(auto, concern):
    server = local(TWO_PAGES[:1], concern, "none")
    claude = judging(ScriptedModel(TWO_PAGES[1:], "sonnet"), "none")
    _, request = await auto.run(
        STEPS, facts=NOTICE_PERIOD, models=[server, claude], mode="auto", **FULL)
    assert auto.clicks == 0 and f"({concern}, seen at step 1)" in request.reason, request.reason
