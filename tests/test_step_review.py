"""Possible causes of the hold at the end of trace 113, replayed offline."""

from unittest.mock import AsyncMock

import pytest

from backend.applier.harness import runner
from backend.applier.harness.outcome import MAYBE_SENT
from backend.applier.harness.writing import Text
from tests.test_autopilot_send import FILL, NAME, auto, by_itself  # noqa: F401
from tests.test_harness_runner import browser, offline, tab  # noqa: F401
from tests.test_nothing_waits import ALL, papers, reviewed  # noqa: F401

pytestmark = pytest.mark.asyncio(loop_scope="module")
LETTER = "I enjoy working in a laboratory.\nThank you for considering my application."


@pytest.mark.parametrize("letter, extra, sends", [
    ("I enjoy working in a laboratory.", "", True),
    (LETTER, "", True),
    (LETTER, "<p>Thank you for applying!</p>", False),
    (LETTER, "<p>Thank you for considering my application.</p>", False),
    (LETTER, "<p>You agree to join our talent pool.</p>", False),
    ("I enjoy working in a laboratory.", "<p>Thank you</p>", False),
    (LETTER, "<p>Thank you</p><p>You agree to join our talent pool.</p>", False),
])
async def test_review_distinguishes_the_letter_from_a_receipt(
        auto, by_itself, papers, monkeypatch, letter, extra, sends):
    monkeypatch.setattr(runner.Filling, "write", AsyncMock(return_value=Text(letter, "scripted")))
    html = reviewed("on = true").replace(
        NAME, NAME + '<div><label>Cover letter<textarea id="letter" required></textarea></label></div>'
    ).replace("function review() {", "function review() { const copy=letter.value;").replace(
        "<h3>Part 0</h3>", '<button type="button" onclick="window.edited=true">Edit Contact info</button>'
        '<h4>Cover letter</h4><p style="white-space:pre-line">${copy}</p>' + extra)
    steps = [*FILL, ("TYPE_TEXT", "Cover letter", "written_answer"), ("WAIT",),
             ("CLICK", "Review", "none")]
    application, request = await auto.run(html, steps, **ALL)
    assert not any(e["label"] == "Edit Contact info" and "CLICK" in e["operations"]
                   for view in auto.model.pages for e in view["elements"])
    assert auto.clicks == int(sends), request.reason
    if sends:
        assert application.status == "applied", request.reason
    else:
        assert application.status != "applied", request.reason
        if "Thank you" in extra:
            assert MAYBE_SENT.strip() in request.reason, request.reason
        if "talent pool" in extra:
            assert "talent pool" in request.reason.lower(), request.reason


@pytest.mark.parametrize("change, sends", [
    ("", True),
    ("window.__jobpilotHarness.submitted = 1", False),
    ("fetch('/submit', {method:'POST'}).catch(()=>{})", False),
    ("document.querySelector('h3').textContent='Thank you for applying!'", False),
])
async def test_review_can_replace_a_missing_step_counter(auto, by_itself, papers, change, sends):
    html = reviewed("on = true").replace("at.innerText = 'Step 3 of 3';", f"at.remove(); {change};")
    application, request = await auto.run(
        html, [*FILL, ("WAIT",), ("CLICK", "Review", "none")], **ALL)
    assert auto.clicks == int(sends), request.reason
    assert (application.status == "applied") is sends
    if not sends:
        assert request.reason.startswith(MAYBE_SENT), request.reason
