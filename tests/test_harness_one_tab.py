"""A press that opens another tab: the form goes on in its own tab."""

from __future__ import annotations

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
    result = await run(page, models=[Posting(STEPS)])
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
