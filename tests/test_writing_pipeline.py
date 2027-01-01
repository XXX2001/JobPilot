"""From the owner's LaTeX file and a posting to the CV and the letter of one job."""

from __future__ import annotations

import pytest

from backend.latex import letter_marks
from backend.latex.applicator import CVApplicator
from backend.latex.compiler import LaTeXCompilationError, LaTeXCompiler
from backend.latex.pipeline import CVPipeline, LetterPipeline
from backend.llm.base import LLMCallFailed, LLMJSONError, LLMRateLimitError
from backend.llm.cv_editor import CVEditor
from backend.llm.cv_modifier import CVModifier
from backend.llm.job_analyzer import JobAnalyzer
from backend.llm.job_context import JobContext
from backend.llm.validators import CVModifierOutput, CVReplacement, LetterEdit
from backend.matching.fit_engine import FitAssessment, SkillGap
from backend.models.schemas import JobDetails

CV = ("\\usepackage{secret}\n\\begin{document}\nQuality technician. Tests of raw materials. "
      "HPLC and titration. Night shifts.\n\\end{document}\n")
JOB = JobDetails(title="QC Technician", company="Example & Co", description="Requires HACCP.")
NEEDS = JobContext(
    required_skills=["HACCP"], nice_to_have_skills=[], keywords=["food safety"],
    candidate_matches=[], candidate_gaps=["HACCP"], do_not_touch=["dates"],
    top_changes_hint=["one", "two", "three", "four"])


def edit(old, new, confidence=0.9):
    return CVReplacement(section="Skills", original_text=old, replacement_text=new, reason="r",
                         job_requirement_matched="x", confidence=confidence)


class Writer:
    """Gives each kind of answer once, and keeps the prompts."""

    def __init__(self, *answers):
        self.answers = {type(answer): answer for answer in answers}
        self.prompts = {}

    async def generate_json(self, prompt, schema):
        self.prompts[schema] = prompt
        answer = self.answers.get(schema) or next(iter(self.answers.values()))
        if isinstance(answer, Exception):
            raise answer
        return answer


class Compiler(LaTeXCompiler):
    """Writes a PDF, unless the source holds a word that it does not take."""

    def __init__(self, breaks_on="\0"):
        self.breaks_on = breaks_on

    async def compile(self, tex_path, output_dir=None, *, untrusted=False):
        if self.breaks_on in tex_path.read_text():
            raise LaTeXCompilationError("boom")
        pdf = tex_path.with_suffix(".pdf")
        pdf.write_bytes(b"%PDF")
        return pdf


@pytest.fixture
def source(tmp_path):
    folder = tmp_path / "templates"
    (folder / "fonts").mkdir(parents=True)
    (folder / "Example.OTF").write_bytes(b"font")
    (folder / "base.tex").write_text(CV)
    return folder / "base.tex"


async def tailor(source, writer, *, breaks_on="\0", **more):
    pipeline = CVPipeline(
        job_analyzer=JobAnalyzer(writer), cv_modifier=CVModifier(writer),
        cv_applicator=CVApplicator(), compiler=Compiler(breaks_on))
    made = await pipeline.generate_tailored_cv(source, JOB, source.parent.parent / "out", **more)
    assert source.read_text() == CV and made.pdf_path.exists()
    assert (made.tex_path.parent / "Example.OTF").exists()
    return made


async def test_the_edits_of_the_model_are_in_the_file_and_in_the_diff(source):
    writer = Writer(NEEDS, CVModifierOutput(replacements=[
        edit("HPLC and titration", "Titration and HPLC"),
        edit("Night shifts", "Day shifts", confidence=0.69),
        edit("Tests of raw materials", "Raw material tests", confidence=0.8),
    ]))
    made = await tailor(source, writer, additional_context="Driver license: B")
    assert made.cv_tailored and made.note == ""
    assert [entry.edited_text for entry in made.diff] == [
        "Titration and HPLC", "Raw material tests"]
    assert made.tex_path.read_text() == CV.replace(
        "HPLC and titration", "Titration and HPLC").replace(
        "Tests of raw materials", "Raw material tests")
    asked = writer.prompts[CVModifierOutput]
    assert "secret" not in asked + writer.prompts[JobContext]  # the preamble stays here
    assert "Driver license: B" in asked
    assert "QC Technician at Example & Co" in asked and "3. three" in asked
    assert "four" not in asked and "- (none identified)" in asked


async def test_known_gaps_are_asked_for_without_reading_the_job_first(source):
    writer = Writer(CVModifierOutput(replacements=[edit("Night shifts", "Shifts at night")]))
    fit = FitAssessment(
        severity=0.5, should_modify=True, simulated_ats_score=40, covered_skills=["hplc"],
        partial_matches=[], critical_gaps=[SkillGap(skill="haccp", criticality=0.9)],
        preferred_gaps=[])
    assert (await tailor(source, writer, fit_assessment=fit,
                         additional_context="Driver license: B")).cv_tailored
    facts = writer.prompts[CVModifierOutput].split('label="additional_context">')[1]
    assert "Driver license: B" in facts.split("</untrusted_data>")[0]
    assert '1. "haccp" (criticality: 0.9)' in writer.prompts[CVModifierOutput]


@pytest.mark.parametrize("answers, breaks_on, note", [
    ([LLMRateLimitError("x")], "\0", "over its limit"),
    ([LLMJSONError("x")], "\0", "not the JSON"),
    ([LLMCallFailed("x")], "\0", "the writing model failed (LLMCallFailed)"),
    ([NEEDS, CVModifierOutput()], "\0", "no usable edit"),
    ([NEEDS, CVModifierOutput(replacements=[edit("not there", "x")])], "\0", "does not hold"),
    ([NEEDS, CVModifierOutput(replacements=[edit("Night", "Broken")])], "Broken",
     "did not compile"),
])
async def test_whatever_fails_the_base_cv_is_made_and_says_why(source, answers, breaks_on, note):
    made = await tailor(source, Writer(*answers), breaks_on=breaks_on)
    assert not made.cv_tailored and made.tex_path.read_text() == CV
    assert note in made.note


async def test_a_base_cv_that_does_not_compile_is_an_error(source):
    with pytest.raises(LaTeXCompilationError):
        await tailor(source, Writer(LLMCallFailed("x")), breaks_on="technician")


# ── The letter ──

LETTER = ("Dear {company_name},\n% --- JOBPILOT:LETTER:PARA:START ---\nPARAGRAPH\n"
          "% --- JOBPILOT:LETTER:PARA:END ---\n")


@pytest.mark.parametrize("own, written, expected", [
    (r"I admire {company_name} and cut cost by 40\%.",
     r"I admire {company_name} and cut R&D cost by 40\% in 5% of cells.",
     r"I admire Example \& Co and cut R\&D cost by 40\% in 5\% of cells."),
    (r"I am \textbf{keen}.", r"I am \textbf{very keen}.", r"I am \textbf{very keen}."),
    ("I am keen.", r"I am \input{notes}.", "I am keen."),
    ("I am keen.", "", "I am keen."),
    ("I am keen.", None, "I am keen."),
])
async def test_the_marked_paragraph_is_written_for_the_job(source, own, written, expected):
    template = source.with_name("letter.tex")
    template.write_text(LETTER.replace("PARAGRAPH", own))
    writer = Writer(LLMCallFailed("down") if written is None
                    else LetterEdit(edited_paragraph=written, company_name="Example & Co"))
    letters = LetterPipeline(cv_editor=CVEditor(writer), compiler=Compiler())
    made = await letters.generate_tailored_letter(template, JOB, source.parent.parent / "out")
    assert made.tex_path.read_text() == LETTER.replace("PARAGRAPH", expected).replace(
        "{company_name}", r"Example \& Co")


async def test_a_letter_without_marks_only_gets_the_name_of_the_company(source):
    template = source.with_name("letter.tex")
    template.write_text("Dear {company_name},\nA complete letter.\n")
    writer = Writer()
    letters = LetterPipeline(cv_editor=CVEditor(writer), compiler=Compiler())
    made = await letters.generate_tailored_letter(template, JOB, source.parent.parent / "out")
    assert made.tex_path.read_text() == "Dear Example \\& Co,\nA complete letter.\n"
    assert writer.prompts == {}


def test_marks_without_their_other_half_are_named():
    assert letter_marks.check(LETTER) == (True, [])
    assert letter_marks.check("no marks") == (False, [])
    assert letter_marks.check("% --- JOBPILOT:SUMMARY:START ---") == (
        False, ["Marker START without END: JOBPILOT:SUMMARY"])
    assert letter_marks.filled(LETTER, r"\g<1>", "X") == (
        LETTER.replace("PARAGRAPH", r"\g<1>").replace("{company_name}", "X"))
