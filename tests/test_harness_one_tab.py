"""A press that opens another tab: the form goes on in its own tab."""

from __future__ import annotations

import json

import pytest

from tests.test_harness_facts import (  # noqa: F401
    ScriptedModel,
    browser,
    page,
    run,
    short_handoffs,
)

pytestmark = pytest.mark.asyncio(loop_scope="module")

FORM = ("<script>window.sent=0</script><title>Apply</title>"
        "<form><label>Known<input></label></form>")
LINK = '<a href="https://form.invalid/apply" target="_blank">Postuler sur le site employeur</a>'
STEPS = [("CLICK", "Postuler sur le site employeur", "none"), ("TYPE_TEXT", "Known", "known")]


class Posting(ScriptedModel):
    """The first page is a posting, as the model of a real run says."""

    async def complete_json(self, *args, **kwargs):
        answer = await super().complete_json(*args, **kwargs)
        return answer if len(self.pages) > 1 else {**answer, "page_kind": "job_description"}


class Patient(Posting):
    """A slow browser can still show the posting after the press. A real model waits then."""

    async def complete_json(self, text, *args, **kwargs):
        shown = json.loads(text.split("<page_data>", 1)[1].split("</page_data>", 1)[0])
        if self.pages and not any(e["label"] == "Known" for e in shown["elements"]):
            return dict(operation="WAIT", target="none", value_source="none",
                        page_kind="job_description")
        return await super().complete_json(text, *args, **kwargs)


async def portal(page, control):  # noqa: F811
    """A job page on one site and the employer's form on another. Nothing leaves the machine:
    every request of the page and of the tabs it opens is answered here."""
    await page.unroute("**/*")  # The fixture's rule is for one tab; this one is for all.
    await page.context.route("**/*", lambda route: route.fulfill(
        content_type="text/html; charset=utf-8",
        body=FORM if "form.invalid" in route.request.url else
        "<script>window.sent=0</script><h1>Technicien de laboratoire</h1>" + control))
    await page.goto("https://portal.invalid/offre")


@pytest.mark.parametrize("control", [LINK, LINK.replace("<a ", '<a rel="noopener" ')])
async def test_a_form_that_opens_in_another_tab_is_filled_in_this_one(page, control):  # noqa: F811
    """Seen live 2026-12-29: the press was repeated, two tabs stayed open, the run stopped."""
    await portal(page, control)
    result = await run(page, models=[Patient(STEPS)])
    assert page.url == "https://form.invalid/apply"
    assert len(page.context.pages) == 1
    assert len(result.typed) == 1 and result.stop == "ready", result


async def test_a_tab_that_jobpilot_did_not_open_is_left_alone(page):  # noqa: F811
    """The owner may open a tab from the form, for example the privacy policy."""
    await portal(page, LINK)
    async with page.expect_popup() as opened:
        await page.evaluate("window.open('https://form.invalid/policy')")
    other = await opened.value
    await page.goto("https://form.invalid/apply")
    result = await run(page, [("TYPE_TEXT", "Known", "known")])
    assert not other.is_closed() and page.url == "https://form.invalid/apply"
    assert len(result.typed) == 1
    await other.close()


#: A link that the page calls a button, as the job page of a large applicant system does.
BUTTON_LINK = '<a href="https://form.invalid/apply" role="button">Apply</a>'


@pytest.mark.parametrize("control, opened", [
    (BUTTON_LINK, True),
    # No link: pressed with sending cut off (tests/test_fewer_stops.py).
    ('<button type="button" onclick="location.href=`https://form.invalid/apply`">Apply</button>',
     True),
    # A link with a script of its own: its address is opened, and the script does not run
    # (seen live: the page's framework puts one on every link).
    (BUTTON_LINK.replace("<a ", '<a onclick="sent++" '), True),
    (BUTTON_LINK.replace("<a ", '<a onclick="sent++" ').replace(' role="button"', ""), True),
    # Words of a stored profile: one press may send it, by a script or by the address.
    (BUTTON_LINK.replace("<a ", '<a onclick="sent++" ').replace(">Apply<", ">Easy Apply<"),
     False),
    # Another word than "apply": what it sends is not known.
    (BUTTON_LINK.replace("<a ", '<a onclick="sent++" ').replace(">Apply<", ">Submit<"), False),
    # A script that opens no form: pressed once with sending cut off, then the owner's.
    ('<a href="#" role="button" onclick="window.pressed=1">Apply</a>', False),
])
async def test_a_link_with_the_role_of_a_button_opens_the_form(page, control, opened):  # noqa: F811
    """Seen live 2026-12-29: autopilot stopped after nine seconds at "Apply" on a job page
    without a field. The control was a link to the form's page with role="button"."""
    await portal(page, control)
    name = next(n for n in ("Easy Apply", "Submit", "Apply") if f">{n}<" in control)
    steps = [("CLICK", name, "none"), ("TYPE_TEXT", "Known", "known")]
    result = await run(page, models=[Posting(steps if opened else steps[:1])])
    assert (page.url == "https://form.invalid/apply") is opened
    assert len(result.typed) == (1 if opened else 0), result
    assert not (opened and await page.evaluate("window.pressed || 0"))


MENU_BUTTON = ('<button data-toggle="dropdown" aria-haspopup="true" aria-label="Apply" '
               'href="/apply" onclick="window.pressed=1">Apply</button>')


@pytest.mark.parametrize("control, opened", [
    (MENU_BUTTON, True),
    (MENU_BUTTON.replace("/apply", "https://form.invalid/apply"), False),  # another site
    (MENU_BUTTON.replace("/apply", "#"), False),
    (MENU_BUTTON.replace("/apply", "javascript:void(0)"), False),
    (f"<form>{MENU_BUTTON}</form>", False),  # its press sends that form
    (MENU_BUTTON.replace("Apply<", "Easy Apply<").replace('"Apply"', '"Easy Apply"'), False),
])
async def test_a_menu_button_that_names_its_address_opens_the_form(page, control, opened):  # noqa: F811
    """Live 2026-12-30: "Postuler" of a job system opens a menu. It is a button with an href."""
    await portal(page, control)
    await page.context.route("https://portal.invalid/apply", lambda route: route.fulfill(
        content_type="text/html; charset=utf-8", body=FORM))
    name = "Easy Apply" if "Easy" in control else "Apply"
    steps = [("CLICK", name, "none"), ("TYPE_TEXT", "Known", "known")]
    result = await run(page, models=[Posting(steps if opened else steps[:1])])
    assert (page.url == "https://portal.invalid/apply") is opened
    assert len(result.typed) == (1 if opened else 0), result
    assert not (opened and await page.evaluate("window.pressed || 0"))


async def test_on_a_form_the_address_of_apply_is_not_opened(page):  # noqa: F811
    """There "Apply" sends what was filled in: it stays the owner's press."""
    await portal(page, "<form><label>Known<input></label></form>"
                 + BUTTON_LINK.replace("<a ", '<a onclick="sent++" '))
    result = await run(page, [("TYPE_TEXT", "Known", "known"), ("CLICK", "Apply", "none")])
    assert page.url == "https://portal.invalid/offre" and len(result.typed) == 1
