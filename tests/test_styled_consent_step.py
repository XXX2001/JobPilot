"""A step that holds only a drawn consent box proves that "Next" sent nothing (live 2027-01-02)."""

from __future__ import annotations

import pytest

from tests.test_autopilot_send import FILL, NAME, auto  # noqa: F401
from tests.test_harness_runner import browser, offline, tab  # noqa: F401

pytestmark = pytest.mark.asyncio(loop_scope="module")

# LinkedIn's own way: the input is transparent and without size, the label carries the drawing,
# and a step that is done leaves the page.
STEPS = """<style>#x{opacity:0;position:absolute;width:0;height:0}</style>
<div role="dialog" aria-label="Apply"><p id=step>Step 1 of 4</p>
<section id=one><h2>Contact</h2>""" + NAME + """<div><button type=button onclick="go(two,2)">Next</button></div></section></div>
<template id=two><h2>Privacy</h2><p>%s</p>
<div><input type=checkbox id=x required><label for=x>J'accepte</label></div>
<div><button type=button onclick="if (x.checked) go(three,4)">Review</button></div></template>
<template id=three><h2>Review</h2><div><button type=button
onclick="document.body.innerHTML='<p>Thank you for applying!</p>'">Submit application</button></div></template>
<script>const go=(next,n)=>{one.innerHTML=next.innerHTML; step.textContent='Step '+n+' of 4';}</script>"""


@pytest.mark.parametrize("words, sent", [
    ("Vous déclarez avoir lu et accepté l'avis de confidentialité de Invented Robotics.*", True),
    ("Vous déclarez avoir lu et accepté l'avis de confidentialité de Another Firm.*", False),
    ("En cochant la case ci-dessous, vous attestez avoir pris connaissance des données nécessaires "
     "et conditions de votre candidature.", True),
    ("Vous attestez remplir les conditions de votre candidature.", False),
    ("Vous attestez avoir pris connaissance des conditions de votre candidature et accepter nos offres.", False),
    ("Vous déclarez être titulaire du permis B.*", False),
    ("Vous déclarez avoir lu et accepté l'avis de confidentialité et recevoir nos offres.*", False),
])
async def test_a_drawn_consent_box_on_the_next_step(auto, words, sent):  # noqa: F811
    application, request = await auto.run(
        STEPS.replace("%s", words), [*FILL, ("CLICK", "Next", "none"), ("CLICK", "Review", "none")],
        declare_notices=True, verify_forms=True)
    assert "may already have sent" not in (request.reason or ""), request.reason
    assert (application.status == "applied") is sent, request.reason
    assert auto.clicks == 0 or sent
    if sent:
        # Without the lead-in that only names the box ("En cochant la case ci-dessous,").
        assert application.accepted_terms == [words[words.lower().index("vous "):]]
    else:
        assert not application.accepted_terms
