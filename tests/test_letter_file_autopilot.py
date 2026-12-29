"""The written letter file from the queue to the click: the real runner, a scripted model.

Local pages only. The letter is typeset by Tectonic where it is installed and has its files
cached; the same runs with a stand-in page otherwise.
"""

import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from playwright.async_api import async_playwright
from pypdf import PdfReader

from backend.applier.harness import runner
from backend.applier.harness.writing import TEXT_CHARS, writing_prompt
from backend.config import settings
from backend.latex.artifacts import pdf_sha256, pin_for_attempt
from backend.latex.letter_file import LETTER_ASKED, LETTER_CHARS, LetterFile
from backend.llm import usage
from backend.llm.chain import LETTER_TOKENS, TEXT_TOKENS, WritingChain
from tests.latex_offline import offline_tectonic
from tests.pdfs import real_pdf
from tests.test_autopilot_send import FILL, NAME, auto, form  # noqa: F401
from tests.test_harness_runner import apply, configured_chain, offline, ready, tab  # noqa: F401

pytestmark = pytest.mark.asyncio(loop_scope="module")
LETTER = (
    '<label for="doc">Lettre de motivation*</label>'
    '<input type="file" id="doc" name="doc" accept=".pdf,.doc,.docx" required>'
    '<p id="chosen"></p><script>document.getElementById("doc").addEventListener("change", e => {'
    'document.getElementById("chosen").textContent = [...e.target.files].map(f => f.name).join();'
    "})</script>"
)
# What the scripted model of `auto` writes, and the same with the name under it.
TEXT = "I like to build things."
SIGNED = TEXT + "\nAda Example"
FILE = "Cover_letter_Ada_Example.pdf"


@pytest_asyncio.fixture(scope="module")
async def browser():
    async with async_playwright() as pw:
        # No name resolves: a hop that a route does not see goes nowhere either.
        browser = await pw.chromium.launch(
            headless=True, args=["--host-resolver-rules=MAP * ~NOTFOUND"]
        )
        yield browser
        await browser.close()


@pytest.fixture(params=["stand-in", "tectonic"])
def letters(request, monkeypatch, tmp_path):
    """How the letter becomes a file in this test."""
    if request.param == "tectonic":
        offline_tectonic(monkeypatch, tmp_path / "tectonic")
        return request.param

    async def stand_in(text, *, folder, full_name="", **_):
        from backend.latex.letter_file import signed

        text = signed(text, full_name)
        source = folder / ".made.pdf"
        source.write_bytes(real_pdf(text))
        digest = pdf_sha256(source)
        assert digest is not None
        path = pin_for_attempt(source, digest, folder, name=FILE, folder=folder)
        source.unlink()
        return LetterFile(path, text, "en")

    monkeypatch.setattr(runner, "make_letter_file", stand_in)
    return request.param


def attempt(request) -> Path:
    return Path(settings.jobpilot_data_dir) / "attempts" / request.attempt_id


async def test_a_written_letter_file_waits_without_the_permission(auto, letters):  # noqa: F811
    application, request = await auto.run(form(NAME, LETTER))
    assert auto.clicks == 0 and application.status == "awaiting_submission"
    assert request.status == "ready", request.reason
    # The one reason: a text that JobPilot wrote. Nothing about a document the site holds.
    assert "JobPilot did not send it by itself: read the texts JobPilot wrote: " in request.reason
    assert f"Lettre de motivation* (file {FILE})" in request.reason
    assert "the site sends a document" not in request.reason
    assert "the page shows another answer" not in request.reason
    # The owner reads the whole text.
    (answer,) = [a for a in request.new_answers if a.get("fact_id") is None]
    assert answer["value"] == SIGNED and answer["new"] is True and answer["file"] == FILE
    assert SIGNED in request.reason
    # The file is in the attempt's folder, beside the trace, and in the form.
    folder = attempt(request)
    assert sorted(path.name for path in folder.iterdir()) == [FILE, "steps.jsonl"]
    assert await auto.tab.page.locator("#chosen").inner_text() == FILE
    assert len(PdfReader(folder / FILE).pages) == 1
    if letters == "tectonic":
        shown = PdfReader(folder / FILE).pages[0].extract_text()
        for part in ("Ada Example", "ada@example.com", "Invented Robotics", TEXT):
            assert part in shown, part
    # The trace names the step and holds no part of the text.
    trace = (folder / "steps.jsonl").read_text(encoding="utf-8")
    lines = [json.loads(line) for line in trace.splitlines()]
    written = [line for line in lines if line["kind"] == "write"]
    # The writer's line, then the file's: the lengths of the text, before and after the name.
    assert [line["result"] for line in written] == ["written", "letter file made"]
    assert [line["value_len"] for line in written] == [len(TEXT), len(SIGNED)]
    assert [line["target"] for line in lines if line["kind"] == "upload"] == ["letter"]
    for private in ("build things", "I like", "Ada", "Example"):
        assert private not in trace


async def test_a_written_letter_file_is_sent_with_the_permission(auto, letters):  # noqa: F811
    application, request = await auto.run(form(NAME, LETTER), send_written=True)
    assert auto.clicks == 1 and application.status == "applied", request.reason
    assert SIGNED in request.reason
    assert (attempt(request) / FILE).is_file()


async def test_no_letter_from_the_writer_is_never_sent(auto, letters, monkeypatch):  # noqa: F811
    monkeypatch.setattr(WritingChain, "generate_text", AsyncMock(return_value="NONE"))
    application, request = await auto.run(form(NAME, LETTER), send_written=True)
    assert auto.clicks == 0 and application.status == "awaiting_submission"
    assert request.status == "needs_owner"
    assert "still open: Lettre de motivation* (JobPilot attached no letter of its own: " in (
        request.reason
    )
    assert sorted(path.name for path in attempt(request).iterdir()) == ["steps.jsonl"]
    assert await auto.tab.page.locator("#chosen").inner_text() == ""


async def test_an_optional_letter_file_changes_nothing_for_autopilot(auto, letters):  # noqa: F811
    """No text is written for it, so the form is sent without the permission for texts."""
    optional = LETTER.replace("motivation*", "motivation (facultatif)").replace(" required>", ">")
    assert optional != LETTER and "required" not in optional
    application, request = await auto.run(form(NAME, optional))
    assert auto.clicks == 1 and application.status == "applied", request.reason
    assert [a for a in request.new_answers or [] if a.get("fact_id") is None] == []
    assert sorted(path.name for path in attempt(request).iterdir()) == ["steps.jsonl"]


# ── The writer of the runner ────────────────────────────────────────────────────────────────


async def test_the_writer_is_asked_for_a_longer_text_for_a_file_and_never_cuts_it(monkeypatch, tab):  # noqa: F811
    first = await configured_chain(monkeypatch)
    first.bounded = True
    asked, lengths = [], []
    long = "Dear team,\n\n" + "I build and test things with care. " * 200

    async def generate_text(prompt, **limits):
        asked.append((prompt, limits, usage.current_purpose()))
        return long

    first.generate_text = generate_text
    made = {}

    async def make(text, **parts):
        made.update(parts, text=text)
        return "the file"

    monkeypatch.setattr(runner, "make_letter_file", make)
    lines = []
    sink = runner._trace_sink

    def recording(folder, request_id):
        inner = sink(folder, request_id)

        async def both(line):
            lines.append(line)
            await inner(line)

        return both

    monkeypatch.setattr(runner, "_trace_sink", recording)

    async def harness(page, **kwargs):
        writer = kwargs["writer"]
        typed = await writer({"label": "Why us?", "page_text": ""})
        filed = await writer({"label": "Lettre de motivation*", "page_text": "", "file": True})
        lengths.extend([len(typed), len(filed), 0])
        # A typed text is cut at the end of a sentence. A letter file never is: the typesetting
        # refuses one that is too long, and a cut letter would have no closing.
        assert len(typed) <= TEXT_CHARS and typed.endswith("care.")
        assert filed == long.strip() and len(filed) > LETTER_CHARS
        assert await kwargs["letter_file"]("the text") == "the file"
        first.generate_text = AsyncMock(return_value="NONE")
        assert await writer({"label": "Lettre de motivation*", "file": True}) == ""
        return ready()

    monkeypatch.setattr(runner, "run_harness", harness)
    await apply(tab)
    (typed, typed_limits, typed_for), (filed, filed_limits, filed_for) = asked
    assert typed_limits["max_tokens"] == TEXT_TOKENS and filed_limits["max_tokens"] == LETTER_TOKENS
    assert typed_for == filed_for == "form text"
    assert "at most 1,000 characters" in typed and "one-page file" not in typed
    assert f"at most {LETTER_ASKED:,} characters" in filed and "one-page file" in filed
    # The sender block comes from the stored profile, and the file goes to the attempt's folder.
    assert made["text"] == "the text" and made["full_name"] == "Ada Lovelace"
    assert (made["email"], made["phone"], made["city"]) == (
        "ada@example.com",
        "0123456789",
        "Paris",
    )
    assert made["folder"].parent == Path(settings.jobpilot_data_dir) / "attempts"
    # Three texts asked: three lines with a length and no text.
    written = [line for line in lines if line["kind"] == "write"]
    # (The line of the third one is held back until the next step, which this test has not.)
    assert [line["value_len"] for line in written] == lengths[:2] and lengths[1] > TEXT_CHARS
    assert [line["target"] for line in written] == ["Why us?", "Lettre de motivation*"]
    assert "build" not in json.dumps(lines)


async def test_the_prompt_of_a_letter_file_keeps_the_rules_of_a_written_text():
    common = dict(question="Lettre de motivation*", page_text="", title="Technicien d'essais",
                  company="Exemple Analyses", cv_text="CV", facts={"first name": "Ines"},
                  triage_missing=["permis B"], voice="feminine")  # fmt: skip
    typed, filed = writing_prompt(**common), writing_prompt(**common, letter_file=True)
    assert typed.startswith(
        "Answer only from the CV and profile below, in at most 1,000 characters"
    )
    assert filed.startswith("Write the cover letter of this application, only from the CV and")
    # Everything after the first sentence is the same: the truth rule, the language, the voice,
    # the gap, the employer, NONE.
    tail = typed.split("no name or address block", 1)[1]
    assert filed.split("no name or address block", 1)[1] == tail
    for rule in ("Never state a skill", "Return exactly NONE", "The applicant is a woman",
                 "ONE honest sentence", "name the employer and the job once",
                 "the applicant's first and last name"):  # fmt: skip
        assert rule in tail or rule in filed.split("no name or address block", 1)[0], rule
