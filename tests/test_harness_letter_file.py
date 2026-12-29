"""A form that asks for the cover letter as a file gets one that JobPilot wrote.

Local pages only, a scripted model, invented people. The fixture has the structure of a real
form that stopped at "still open: Lettre de motivation": two required file fields, "CV*" and
"Lettre de motivation*", each a hidden input in a drop zone.
"""

import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from playwright.async_api import async_playwright
from pypdf import PdfReader

from backend.applier.harness import agent, unattended
from backend.applier.harness.form_model import Fact, ModelChain
from backend.applier.harness.runner import _owner_message, _summary
from backend.applier.harness.trace import StepTrace
from backend.latex.artifacts import pdf_sha256, pin_for_attempt
from backend.latex.letter_file import LetterError, LetterFile, make_letter_file
from tests.latex_offline import offline_tectonic
from tests.pdfs import real_pdf

pytestmark = pytest.mark.asyncio(loop_scope="module")
FIXTURE = (Path(__file__).parent / "fixtures" / "harness" / "letter_upload.html").read_text(
    encoding="utf-8"
)
FACTS = [
    Fact("profile_first_name", "first name", "Ines"),
    Fact("profile_last_name", "last name", "Caradec"),
    Fact("profile_email", "email", "ines.caradec@example.org"),
]
OWNER = dict(
    full_name="Ines Caradec",
    email="ines.caradec@example.org",
    phone="+33 6 39 98 12 34",
    city="Lyon",
    company="Exemple Analyses",
)
LETTER = (
    "Madame, Monsieur,\n\n"
    "Technicienne d'essais depuis quatre ans, j'ai réalisé des essais sur mortiers et bétons, "
    "de la préparation des éprouvettes à la rédaction des rapports.\n\n"
    "Je serais heureuse de mettre cette rigueur au service de votre laboratoire.\n\n"
    "Je vous prie d'agréer, Madame, Monsieur, mes salutations distinguées.\n"
    "Ines Caradec"
)
FIELD = "Lettre de motivation*"
NAME = "Lettre_de_motivation_Ines_Caradec.pdf"
OPTIONAL = FIXTURE.replace(
    '<label for="upload-2">Lettre de motivation*</label>',
    '<label for="upload-2">Lettre de motivation (facultatif)</label>',
).replace('name="files[1]" accept=".pdf,.doc,.docx" required', 'name="files[1]" accept=".pdf"')
assert OPTIONAL != FIXTURE and "required" not in OPTIONAL.split('id="upload-2"')[1].split(">")[0]


@pytest_asyncio.fixture(scope="module")
async def browser():
    async with async_playwright() as playwright:
        # No name resolves: a request that a route does not see still goes nowhere.
        browser = await playwright.chromium.launch(
            headless=True, args=["--host-resolver-rules=MAP * ~NOTFOUND"]
        )
        yield browser
        await browser.close()


@pytest_asyncio.fixture(loop_scope="module")
async def page(browser):
    page = await browser.new_page(viewport={"width": 1280, "height": 720})
    await page.route("**/*", lambda route: route.abort())
    yield page
    assert await page.evaluate("window.sent ?? 0") == 0
    await page.close()


@pytest.fixture(autouse=True)
def no_other_model(monkeypatch):
    for name in ("decide", "pick_slot", "classify_page"):
        monkeypatch.setattr(agent, name, AsyncMock(side_effect=AssertionError(name)))


class Filler:
    """Types what a fact answers, then says that the form is done."""

    model = "scripted"
    want = {
        "Prénom*": "profile_first_name",
        "Nom*": "profile_last_name",
        "E-mail*": "profile_email",
    }

    def __init__(self):
        self.pages = []

    async def complete_json(self, text, schema, image=None, timeout=45):
        page = json.loads(text.rsplit("<page_data>", 1)[1].split("</page_data>", 1)[0])
        self.pages.append(page)
        for element in page["elements"]:
            source = self.want.get(element.get("label"))
            if source and "TYPE_TEXT" in element.get("operations", ()) and not element.get("value"):
                return dict(page_kind="application_form", operation="TYPE_TEXT",
                            target=element["index"], value_source=source)  # fmt: skip
        return dict(page_kind="application_form", operation="DONE", target="none",
                    value_source="none")  # fmt: skip


class Run:
    """One run of the driver on the page, with what it was given and what it left."""

    def __init__(self, tmp_path, text=LETTER, maker="page", letter=None):
        self.folder = tmp_path / "attempts" / "abc123def456"
        self.folder.mkdir(parents=True)
        self.cv = self.folder / "CV_Ines_Caradec.pdf"
        self.cv.write_bytes(real_pdf("cv"))
        self.documents = {"cv": self.cv}
        if letter is not None:
            self.documents["letter"] = letter
        self.text, self.maker = text, maker
        self.asked, self.made, self.lines = [], [], []

    async def writer(self, field):
        self.asked.append(field)
        return self.text

    setattr(writer, "model", "scripted-writer")

    async def letter_file(self, text):
        """The real typesetting, or a page of its own for a run without Tectonic."""
        self.made.append(text)
        if isinstance(self.maker, Exception):
            raise self.maker
        if self.maker == "tectonic":
            return await make_letter_file(text, folder=self.folder, **OWNER)
        source = self.folder / ".made.pdf"
        source.write_bytes(real_pdf(text))
        digest = pdf_sha256(source)
        assert digest is not None
        path = pin_for_attempt(source, digest, self.folder, name=NAME, folder=self.folder)
        source.unlink()
        return LetterFile(path, text, "fr")

    async def go(self, page, html=FIXTURE, **kwargs):
        await page.set_content(html)

        async def sink(line):
            self.lines.append(line)

        trace = StepTrace(sink, private=[fact.value for fact in FACTS])
        try:
            self.result = await agent.run_harness(
                page,
                goal="Fill the application for owner review",
                slots={},
                documents=self.documents,
                writer=self.writer,
                letter_file=self.letter_file,
                client=None,
                job_id=None,
                facts=FACTS,
                trace=trace,
                chain=ModelChain([Filler()], max_calls=40),
                **kwargs,
            )
        except agent.HarnessBlocked as exc:
            self.result = exc.result
            self.error = exc
        self.files = await page.evaluate(
            "() => Object.fromEntries([...document.querySelectorAll('input[type=file]')]"
            ".map(input => [input.id, [...input.files].map(file => file.name)]))"
        )
        return self.result


async def test_a_required_letter_file_is_written_attached_and_reported(page, tmp_path):
    run = Run(tmp_path)
    result = await run.go(page)
    assert result.stop == "ready" and result.report.ready and result.report.missing == []
    # Each field holds its own document, once.
    assert run.files == {"upload-1": ["CV_Ines_Caradec.pdf"], "upload-2": [NAME]}
    assert result.uploads == ["cv", "letter"] and result.report.cv is True
    # The file lives in the attempt's folder, beside the CV, and the caller knows it.
    assert run.documents["letter"] == run.folder / NAME
    assert sorted(path.name for path in run.folder.iterdir()) == ["CV_Ines_Caradec.pdf", NAME]
    # The writer was asked once, with the upload's label, for a text that goes into a file.
    assert len(run.asked) == 1 and run.made == [LETTER]
    assert run.asked[0]["label"] == FIELD and run.asked[0]["file"] is True
    assert "Technicien d'essais" in run.asked[0]["page_title"]
    # A written text everywhere: no fact, new, with its full text and the model that wrote it.
    (entry,) = [a for a in result.answers_used if a["fact_id"] is None]
    assert entry["value"] == LETTER and entry["new"] is True and entry["file"] == NAME
    assert entry["question"] == f"{FIELD} (file {NAME})" and entry["model"] == "scripted-writer"
    assert unattended.written(result) == [entry["question"]]
    assert result.written == [FIELD]
    said = _summary(result)
    assert f"Generated answers: {FIELD}." in said
    assert f"New answers to check: {entry['question']}: {LETTER}" in said
    assert LETTER in _owner_message(result)


async def test_the_trace_names_the_letter_and_holds_no_part_of_it(page, tmp_path):
    run = Run(tmp_path)
    await run.go(page)
    text = json.dumps(run.lines, ensure_ascii=False)
    for private in ("Madame", "Technicienne", "salutations", "Caradec", "Ines", "example.org"):
        assert private not in text
    (write,) = [line for line in run.lines if line["kind"] == "write"]
    assert write["target"] == FIELD and write["result"] == "letter file made"
    assert write["value_len"] == len(LETTER)
    uploads = [line["target"] for line in run.lines if line["kind"] == "upload"]
    assert uploads == ["cv", "letter"]
    kinds = [line["kind"] for line in run.lines]
    assert kinds.index("write") < kinds.index("fill") and kinds[-1] == "end"


async def test_the_real_page_goes_into_the_form(page, tmp_path, monkeypatch):
    offline_tectonic(monkeypatch, tmp_path / "tectonic")
    run = Run(tmp_path, maker="tectonic")
    result = await run.go(page)
    assert result.stop == "ready" and run.files["upload-2"] == [NAME]
    letter = run.documents["letter"]
    assert letter.parent == run.folder and len(PdfReader(letter).pages) == 1
    shown = PdfReader(letter).pages[0].extract_text()
    for part in (
        "Ines Caradec",
        "Exemple Analyses",
        "Madame, Monsieur,",
        "salutations distinguées",
    ):
        assert part in shown, part
    assert sorted(path.name for path in run.folder.iterdir()) == ["CV_Ines_Caradec.pdf", NAME]
    assert not letter.stat().st_mode & 0o222


async def test_hostile_text_from_the_writer_is_a_page_that_shows_it(page, tmp_path, monkeypatch):
    offline_tectonic(monkeypatch, tmp_path / "tectonic")
    secret = tmp_path / "secret.txt"
    secret.write_text("CANARY-4409\n", encoding="utf-8")
    text = (
        f"Madame, Monsieur,\n\n\\input{{{secret}}} \\write18{{id}} 100 % & _ # $ ~ ^ {{x}} \\ "
        f"{'W' * 200} Αθήνα ήταν.\n\nCordialement,\nInes Caradec"
    )
    run = Run(tmp_path, text=text, maker="tectonic")
    result = await run.go(page)
    assert result.stop == "ready" and len(run.files["upload-2"]) == 1
    letter = run.documents["letter"]
    shown = PdfReader(letter).pages[0].extract_text()
    assert len(PdfReader(letter).pages) == 1 and "CANARY" not in shown
    flat = "".join(shown.split())
    for part in (f"\\input{{{secret}}}", "\\write18{id}", "100%&_#$~^{x}\\", "W" * 30, "Αθήνα"):
        assert part in flat, part
    (entry,) = [answer for answer in result.answers_used if answer["fact_id"] is None]
    assert entry["value"] == text


@pytest.mark.parametrize("text", ["", "   "])
async def test_no_text_from_the_writer_leaves_the_upload_to_the_owner(page, tmp_path, text):
    run = Run(tmp_path, text=text)
    result = await run.go(page)
    assert result.stop == "needs_owner" and not result.report.ready
    assert run.files == {"upload-1": ["CV_Ines_Caradec.pdf"], "upload-2": []}
    assert result.report.missing == [
        f"{FIELD} (JobPilot attached no letter of its own: the CV and profile did not give a text)"
    ]
    assert "still open: Lettre de motivation*" in _owner_message(result)
    # Asked once, not at every look at the page.
    assert len(run.asked) == 1 and run.made == []
    assert "letter" not in run.documents and result.uploads == ["cv"]
    assert unattended.written(result) == [] and result.written == []
    (write,) = [line for line in run.lines if line["kind"] == "write"]
    assert write["result"].startswith("no letter file: the CV and profile did not give a text")
    assert sorted(path.name for path in run.folder.iterdir()) == ["CV_Ines_Caradec.pdf"]


@pytest.mark.parametrize("failure, reason", [
    (LetterError("the letter did not compile"), "the letter did not compile"),
    (LetterError("the letter needs 2 pages"), "the letter needs 2 pages"),
    (LetterError("the letter is not a valid PDF"), "the letter is not a valid PDF"),
    (OSError("/home/someone/data/attempts: disk full"), "the file could not be made"),
])  # fmt: skip
async def test_a_letter_that_is_no_valid_page_is_not_attached(page, tmp_path, failure, reason):
    run = Run(tmp_path, maker=failure)
    result = await run.go(page)
    assert result.stop == "needs_owner" and not result.report.ready
    assert run.files["upload-2"] == [] and "letter" not in run.documents
    assert result.report.missing == [f"{FIELD} (JobPilot attached no letter of its own: {reason})"]
    assert len(run.asked) == 1 and len(run.made) == 1
    # The text was never attached: it is not reported as one that goes to the employer.
    assert unattended.written(result) == [] and result.written == []
    assert LETTER not in _owner_message(result) and "someone" not in _owner_message(result)
    assert "Technicienne" not in json.dumps(run.lines, ensure_ascii=False)


async def test_a_text_that_needs_two_pages_is_not_attached(page, tmp_path, monkeypatch):
    offline_tectonic(monkeypatch, tmp_path / "tectonic")
    run = Run(tmp_path, text="Une ligne.\n" * 90, maker="tectonic")
    result = await run.go(page)
    assert result.stop == "needs_owner" and run.files["upload-2"] == []
    assert "the letter needs 2 pages" in result.report.missing[0]
    assert sorted(path.name for path in run.folder.iterdir()) == ["CV_Ines_Caradec.pdf"]


@pytest.mark.parametrize("text, reason", [
    (LETTER + "\n\n" + "Une phrase de plus, entière. " * 80, "the text is too long for one page"),
    (LETTER + "\n\n" + "Une phrase qui ne finit pas " * 5 + "et", "the text stops in the middle"),
], ids=["too long", "cut off"])  # fmt: skip
async def test_a_text_that_is_too_long_or_cut_off_is_not_shortened_and_not_attached(
    page, tmp_path, text, reason
):
    """The real typesetting refuses it before any compile: a cut letter has no closing."""
    run = Run(tmp_path, text=text, maker="tectonic")
    result = await run.go(page)
    assert run.made == [text.strip()] and len(run.asked) == 1  # nothing was cut on the way
    assert result.stop == "needs_owner" and run.files["upload-2"] == []
    assert reason in result.report.missing[0]
    assert unattended.written(result) == [] and "letter" not in run.documents
    assert sorted(path.name for path in run.folder.iterdir()) == ["CV_Ines_Caradec.pdf"]


async def test_an_optional_letter_file_stays_empty_like_an_optional_field(page, tmp_path):
    """No model is asked and nothing is written: the form is ready as it was before."""
    assert agent._letter_alone({"label": "Lettre de motivation (facultatif)", "accept": ".pdf"})
    run = Run(tmp_path)
    result = await run.go(page, OPTIONAL)
    assert result.stop == "ready" and result.report.missing == [] and run.files["upload-2"] == []
    assert run.asked == [] and run.made == [] and "letter" not in run.documents
    assert unattended.written(result) == [] and result.written == []
    assert not [line for line in run.lines if line["kind"] == "write"]

    # A letter that the owner gave still goes there.
    given = tmp_path / "Lettre_Ines.pdf"
    given.write_bytes(real_pdf("the owner's letter"))
    run = Run(tmp_path / "second", letter=given)
    result = await run.go(page, OPTIONAL)
    assert result.stop == "ready" and run.files["upload-2"] == ["Lettre_Ines.pdf"]


async def test_a_letter_that_only_a_star_requires_is_written(page, tmp_path):
    starred = FIXTURE.replace(
        'name="files[1]" accept=".pdf,.doc,.docx" required', 'name="files[1]" accept=".pdf"'
    )
    assert starred != FIXTURE
    run = Run(tmp_path)
    result = await run.go(page, starred)
    assert result.stop == "ready" and run.files["upload-2"] == [NAME] and len(run.asked) == 1


async def test_a_letter_the_owner_gave_is_attached_and_none_is_written(page, tmp_path):
    given = tmp_path / "Lettre_Ines.pdf"
    given.write_bytes(real_pdf("the owner's letter"))
    run = Run(tmp_path, letter=given)
    result = await run.go(page)
    assert result.stop == "ready" and run.files["upload-2"] == ["Lettre_Ines.pdf"]
    assert run.asked == [] and run.made == [] and run.documents["letter"] == given
    assert unattended.written(result) == [] and result.written == []
    assert not [line for line in run.lines if line["kind"] == "write"]


async def test_without_a_writer_or_a_maker_the_upload_is_the_owners_as_before(page, tmp_path):
    for missing in ("writer", "letter_file"):
        run = Run(tmp_path / missing)
        setattr(run, missing, None)
        result = await run.go(page)
        assert result.stop == "needs_owner" and result.report.missing == [FIELD]
        assert run.files["upload-2"] == [] and run.asked == [] and run.made == []


SINGLE = FIXTURE.split('<div class="field" id="letter-field">')[0] + (
    '<div class="send"><button type="submit">Envoyer ma candidature</button></div></form></main>'
    "<script>window.sent = 0;</script></body></html>"
)


@pytest.mark.parametrize("label", ["CV*", "Votre document*", ""])
async def test_a_single_upload_that_is_the_cv_gets_the_cv_and_no_letter(page, tmp_path, label):
    html = SINGLE.replace(
        '<label for="upload-1">CV*</label>', f'<label for="upload-1">{label}</label>'
    )
    if not label:  # No word at all: the only upload of a form that takes a PDF is the CV.
        html = (
            html.replace("<p>Glissez votre fichier ici</p>", "")
            .replace("<p>ou cliquez pour parcourir · .pdf, .doc, .docx</p>", "")
            .replace('id="upload-1" name="files[0]" ', "")
        )
        assert '<input type="file" accept=' in html
    run = Run(tmp_path)
    result = await run.go(page, html)
    assert run.asked == [] and run.made == [] and "letter" not in run.documents
    (attached,) = run.files.values()
    # A field that names another document than the CV stays empty, as before.
    assert attached == ([] if label == "Votre document*" else ["CV_Ines_Caradec.pdf"])
    assert unattended.written(result) == []


OTHER = FIXTURE.replace(
    '<div class="send">',
    '<div class="field"><label for="upload-3">Autres documents (diplômes, lettre de '
    'recommandation)*</label><div class="zone"><input type="file" id="upload-3" name="files[2]" '
    'accept=".pdf" required><p>Glissez votre fichier ici</p><p class="chosen"></p></div></div>'
    '<div class="field"><label for="upload-4">Relevé de notes</label><div class="zone">'
    '<input type="file" id="upload-4" name="files[3]" accept=".pdf"><p class="chosen"></p></div>'
    '</div><div class="send">',
)


async def test_the_written_letter_goes_only_where_a_letter_is_asked(page, tmp_path):
    run = Run(tmp_path)
    result = await run.go(page, OTHER)
    assert run.files == {
        "upload-1": ["CV_Ines_Caradec.pdf"], "upload-2": [NAME], "upload-3": [], "upload-4": [],
    }  # fmt: skip
    assert len(run.asked) == 1 and len(unattended.written(result)) == 1
    # The other document is still the owner's.
    assert result.stop == "needs_owner"
    assert result.report.missing == ["Autres documents (diplômes, lettre de recommandation)*"]


async def test_two_fields_that_ask_for_the_letter_get_one_text(page, tmp_path):
    twice = FIXTURE.replace(
        '<div class="send">',
        '<div class="field"><label for="upload-3">Lettre de motivation (PDF)*</label>'
        '<div class="zone"><input type="file" id="upload-3" name="files[2]" accept=".pdf" required>'
        '<p class="chosen"></p></div></div>'
        # Once it is written, an optional field that asks for exactly it gets it too.
        '<div class="field"><label for="upload-4">Cover letter (optional)</label>'
        '<div class="zone"><input type="file" id="upload-4" name="files[3]" accept=".pdf">'
        '<p class="chosen"></p></div></div><div class="send">',
    )
    run = Run(tmp_path)
    result = await run.go(page, twice)
    assert result.stop == "ready"
    assert run.files["upload-2"] == run.files["upload-3"] == run.files["upload-4"] == [NAME]
    # One call, one file, one text to read.
    assert len(run.asked) == 1 and len(run.made) == 1 and len(unattended.written(result)) == 1
    assert sorted(path.name for path in run.folder.iterdir()) == ["CV_Ines_Caradec.pdf", NAME]


LETTERS = [
    "Lettre de motivation*", "Lettre de motivation", "Votre lettre de motivation *",
    "Lettre de motivation (PDF, 2 Mo max)", "Lettre de motivation (facultatif)",
    "Lettre de motivation (obligatoire) – format PDF uniquement",
    "Joindre une lettre de motivation", "Lettre d'accompagnement", "Lettre de candidature",
    "Lettre de motivation* Glissez votre fichier ici ou cliquez pour parcourir · .pdf, .doc, .docx",
    "Cover letter", "Cover Letter (optional)", "Upload your cover letter", "Covering letter",
    "Motivation letter", "Letter of motivation", "Application letter",
    "Anschreiben", "Anschreiben hochladen", "Motivationsschreiben (PDF) *", "Bewerbungsschreiben",
]  # fmt: skip
NOT_LETTERS = [
    # Another letter.
    "Lettre de recommandation", "Letter of recommendation / reference", "Lettre de démission*",
    "Lettre d'engagement", "Lettre d'offre signée", "Lettre de garant", "Lettre d'admission",
    "Lettre de l'employeur actuel", "Lettre d'intention", "Offer letter", "Resignation letter",
    "Recommendation letter", "Convention de stage ou lettre de l'établissement",
    # A letter that JobPilot cannot make as asked.
    "Lettre de motivation manuscrite*", "Signed cover letter", "Cover letter template",
    "Lettre de motivation en anglais", "Lettre de motivation ou vidéo de présentation",
    # Another document that shares a word.
    "Cover page*", "Cover sheet", "Cover", "Cover photo", "Questionnaire de motivation*",
    "Test de motivation", "Dossier de motivation", "Vidéo de motivation", "Motivation", "Lettre",
    # A letter and something else in one place.
    "Diplômes et lettre de motivation", "Autre document (lettre de motivation, diplôme…)",
    "Other documents: cover letter, certificates", "Weitere Unterlagen (Anschreiben, Zeugnisse)",
    "Lettre de motivation + titre de séjour", "Lettre de motivation et RIB",
    "Lettre de motivation / pièce jointe", "Lettre de motivation et annexes",
    "Cover letter and work permit", "Cover letter and ID", "Anschreiben und Arbeitszeugnisse*",
    "Anschreiben und Bewerbungsunterlagen", "Motivationsschreiben und Notenspiegel",
    "Anschreiben und Führungszeugnis", "CV et lettre de motivation", "Resume / cover letter",
    # No letter at all, or a sentence about one.
    "Portfolio", "Relevé de notes", "Transcript", "Pièces jointes", "CV*", "Votre document", "",
    "Joindre un fichier\nNe joignez pas de lettre de motivation, elle ne sera pas lue.",
]  # fmt: skip


@pytest.mark.parametrize("label", LETTERS + NOT_LETTERS)
async def test_which_upload_gets_a_written_letter(label):
    writes = label in LETTERS
    target = dict(label=label, name="files[1]", input_id="upload-2", accept=".pdf,.doc,.docx",
                  nearby_text="Glissez votre fichier ici", required=True)  # fmt: skip
    assert agent._letter_alone(target) is writes
    # The reader gives the label twice when the field has a longer name.
    assert agent._letter_alone({**target, "full_label": label}) is writes
    # The words beside an input without a name of its own count as before.
    beside = dict(label="", name="", input_id="x9f6", accept="", nearby_text=label)
    assert agent._letter_alone(beside) is writes
    # A field that takes no PDF gets none.
    for accept in (".docx,.doc", "image/*", "video/*"):
        assert not agent._letter_alone({**target, "accept": accept})
    for accept in ("", "application/pdf", "application/*", "*/*"):
        assert agent._letter_alone({**target, "accept": accept}) is writes


async def test_the_name_of_an_input_does_not_overrule_its_label():
    assert not agent._letter_alone({"label": "Titre de séjour", "name": "lettre_motivation"})
    assert not agent._letter_alone({"label": "Lettre de motivation", "name": "cv"})
    # Without a label, the name is all there is.
    assert agent._letter_alone({"name": "lettre_motivation"})
    assert agent._letter_alone({"name": "coverLetter", "input_id": "cover_letter"})
    assert not agent._letter_alone({"name": "letter"})


async def test_a_written_letter_is_given_to_no_other_field_whatever_asks():
    """The same rule for a file chooser as for an input in the page."""
    from types import SimpleNamespace

    letter, other = {"label": "Lettre de motivation"}, {"label": "Lettre de recommandation"}
    for wrote, wanted in ((True, None), (False, "letter")):
        run = SimpleNamespace(documents={"letter": Path("letter.pdf")}, wrote_letter=wrote)
        assert agent._Run.document_for(run, letter) == "letter"
        assert agent._Run.document_for(run, other) == wanted
        assert agent._Run.document_for(run, {"label": ""}, default="letter") == wanted


async def test_the_file_name_beside_the_label_is_not_another_answer():
    """A page shows the name of the file beside the label of its field, never the text."""
    rows = [("Lettre de motivation", NAME)]
    lines = [f"Lettre de motivation: {NAME}"]
    question = f"{FIELD} (file {NAME})"
    assert unattended.contradicts(lines, [(question, LETTER)], FACTS, rows) == []
    # Under the bare label the same page would hold the form back.
    assert unattended.contradicts(lines, [("Lettre de motivation", LETTER)], FACTS, rows)
