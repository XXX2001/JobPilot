"""The second look: what the word lists doubt on a complete form, and what may free it."""

import pytest

from backend.applier.harness import unattended
from tests.test_autopilot_holds import GIF
from tests.test_autopilot_send import FILL, NAME, auto, form  # noqa: F401
from tests.test_harness_facts import ScriptedModel
from tests.test_harness_runner import browser, offline, tab  # noqa: F401

pytestmark = pytest.mark.asyncio(loop_scope="module")
LOGO = f'<img width=300 height=120 src="{GIF}">'
MENU = "<p>Tarifs et abonnements</p>"



def says(monkeypatch, *verdicts):
    """Each look gives these verdicts by the number of the item, one alone for every item.
    Returns what was asked."""
    asked = []

    def look(self, text, image):
        asked.append((text, image))
        items = text.split("<items>\n")[1].split("\n</items>")[0].count("\n") + 1
        said = verdicts * items if len(verdicts) == 1 else verdicts
        return {"verdicts": [{"number": n, "verdict": v} for n, v in enumerate(said, 1)]}

    monkeypatch.setattr(ScriptedModel, "second_look", look)
    return asked


async def test_a_harmless_line_no_longer_holds_the_form(auto, monkeypatch):  # noqa: F811
    asked = says(monkeypatch, "harmless")
    application, request = await auto.run(MENU + form(NAME), FILL)
    assert auto.clicks == 1 and application.status == "applied", request.reason
    assert len(asked) == 1 and "abonnements" in asked[0][0]


@pytest.mark.parametrize("verdicts", [("binds",), ("unsure",), (), ("HARMLESS",)])
async def test_anything_but_harmless_holds_it(auto, monkeypatch, verdicts):  # noqa: F811
    says(monkeypatch, *verdicts)
    application, request = await auto.run(MENU + form(NAME), FILL)
    assert auto.clicks == 0 and application.status == "cancelled"
    assert "the page says" in request.reason


async def test_one_line_that_binds_holds_the_others_too(auto, monkeypatch):  # noqa: F811
    says(monkeypatch, "harmless", "binds")
    _, request = await auto.run(MENU + form(NAME, "<p>Vous payez 40 euros.</p>"), FILL)
    assert auto.clicks == 0 and "40 euros" in request.reason


async def test_a_logo_is_shown_to_the_model(auto, monkeypatch):  # noqa: F811
    asked = says(monkeypatch, "harmless")
    page = form(NAME).replace("<form", '<img width=300 height=120 src="/2d605bcf.png"><form', 1)
    await auto.tab.page.context.route("**/2d605bcf.png", lambda route: route.fulfill(
        content_type="image/svg+xml", body="<svg xmlns='http://www.w3.org/2000/svg' width='9' height='9'/>"))
    _, request = await auto.run(page, FILL)
    assert auto.clicks == 1, request.reason
    assert asked[0][1].startswith(b"\x89PNG")


async def test_no_second_look_where_something_else_holds_the_form(auto, monkeypatch):  # noqa: F811
    """A part that nobody can read is no question of meaning."""
    asked = says(monkeypatch, "harmless")
    closed = ("<div id=shut></div><script>shut.attachShadow({mode:'closed'}).innerHTML='<p>Words</p>'"
              "</script>")
    _, request = await auto.run(MENU + form(NAME, closed), FILL)
    assert auto.clicks == 0 and not asked, request.reason


@pytest.mark.parametrize("verdict, sent", [("harmless", True), ("binds", False)])
@pytest.mark.parametrize("page", [
    form(NAME, "<input type=hidden name=partner_source value=linkedin>"),
    form(NAME).replace("Send application", "Validate and send application"),
])
async def test_a_hidden_value_and_a_button_are_judged(auto, monkeypatch, page, verdict, sent):  # noqa: F811
    asked = says(monkeypatch, verdict)
    fill = [*FILL[:-1], FILL[-1]]
    _, request = await auto.run(page, fill)
    assert auto.clicks == int(sent), request.reason
    assert len(asked) == 1


@pytest.mark.parametrize("concern, sent", [("unsure", True), ("scam", False)])
async def test_only_an_unsure_judgement_is_looked_at_again(auto, monkeypatch, concern, sent):  # noqa: F811
    says(monkeypatch, "harmless")
    _, request = await auto.run(form(NAME), FILL, concern=concern, verify_forms=True)
    assert auto.clicks == int(sent), request.reason


def test_the_place_and_the_department_over_a_form_are_of_the_job():
    ad = "Quality Control activities by the GMP principles.\n\nKryoneri, Attiki, Greece"
    assert unattended.stands_in_the_ad("Kryoneri, Attiki, Greece | Quality Control", ad)
    assert not unattended.stands_in_the_ad("Emergency contact", ad + "\nEmergency contact")
    assert not unattended.stands_in_the_ad("Kryoneri, Attiki, Greece | Reference", ad)


def test_the_key_of_a_form_and_an_empty_field_say_nothing():
    assert not unattended._hidden_choice("__RequestVerificationToken", "CfDJ8-pay-share-Xy")
    assert unattended._hidden_choice("share_on", "linkedin")
    assert not unattended.kept_by_the_site(["No file selected", "Aucun fichier choisi"])
    assert unattended.kept_by_the_site(["No file selected. Your stored resume will be sent."])
