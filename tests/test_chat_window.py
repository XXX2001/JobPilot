"""A chat window that opens over a posting is closed, and nothing else is (live 2027-01-02)."""

from __future__ import annotations

import pytest

from backend.applier.harness.controls import CLOSE_CHAT
from backend.applier.harness.form_model import ModelChain
from tests.test_harness_facts import ScriptedModel
from tests.test_harness_ready import browser, offline, page, run  # noqa: F401

pytestmark = pytest.mark.asyncio(loop_scope="module")

CHAT = """<aside id="chat" style="position:fixed;right:0;top:0;width:380px;height:100%;background:white">
<div role="dialog"><button type="button" aria-label="{close}" onclick="chat.remove();chatClosed=1">x</button>
<button type="button" onclick="sent=1">I'm interested</button>
<input aria-label="Chatbot User Input box with Send button" placeholder="Ask anything"></div></aside>"""
POSTING = ('<h1>Technician</h1><a style="position:fixed;right:60px;top:200px" '
           'href="https://form.invalid/start">Apply Now</a>')


async def test_the_apply_link_under_a_chat_is_followed(page):  # noqa: F811
    async def serve(route):
        posting = route.request.url.endswith("/posting")
        await route.fulfill(content_type="text/html", body=(
            POSTING + CHAT.format(close="Close Chatbot Window") if posting
            else "<label>Name<input></label>"))

    await page.route("https://**/*", serve)
    await page.goto("https://posting.invalid/posting")
    offered = []

    class Posting(ScriptedModel):
        async def complete_json(self, *args, **kwargs):
            answer = await super().complete_json(*args, **kwargs)
            offered.append(page.url)
            if answer["operation"] == "CLICK":
                answer["page_kind"] = "job_description"
                assert await page.evaluate("window.chatClosed===1 && !window.sent")
            return answer

    steps = [("CLICK", "Apply Now", "none"), ("TYPE_TEXT", "Name", "name")]
    result = await run(page, chain=ModelChain([Posting(steps)], max_calls=40))
    assert result.report.ready and offered[0] == "https://posting.invalid/posting"
    assert page.url == "https://form.invalid/start"


@pytest.mark.parametrize("label, closes", [
    ("Close Chatbot Window", True), ("Close chat", True), ("Minimize the live chat", True),
    ("Fermer la fenêtre de chat", True), ("Fermer le chat", True), ("Chat schließen", True),
    ("Close", False), ("Chat with us", False), ("Close chat and apply", False),
    ("Close application", False), ("Close account", False),
])
async def test_only_a_button_that_names_the_chat_closes_it(label, closes):
    assert bool(CLOSE_CHAT.fullmatch(label)) is closes
