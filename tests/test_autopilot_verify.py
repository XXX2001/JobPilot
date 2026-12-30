"""The Full-level form verifier: it only ever adds a hold, never a send.

The model judges a `concern` on the whole page at every step (`form_model.py`); at the send,
`verify_forms` turns any concern but "none" into a hold for the owner. This proves the four
properties the feature promises, including the non-negotiable invariant: the verifier can never
cause a send that a deterministic gate would have held.
"""

import pytest

from tests.test_autopilot_send import FILL, NAME, auto, form  # noqa: F401
from tests.test_harness_runner import browser, offline, tab  # noqa: F401

pytestmark = pytest.mark.asyncio(loop_scope="module")

#: Every option on: the Full automation level. The verifier is the last of them.
FULL = dict(
    accept_terms=True, auto_pick=True, send_written=True, site_profile=True,
    declare_notices=True, verify_forms=True,
)

#: A page a deterministic gate holds whatever the model says: it asks the owner to pay.
FEE = "<p>An application fee of 25 EUR will be charged to your saved card.</p>"

CONCERNS = ["asks_payment", "sells_data", "scam", "off_topic", "unsure"]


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
