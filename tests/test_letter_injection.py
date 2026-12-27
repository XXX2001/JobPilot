"""Letter insertion treats generated LaTeX as literal replacement text."""
from unittest.mock import AsyncMock, MagicMock

import pytest

from backend.latex.injector import LaTeXInjector
from backend.latex.pipeline import LetterPipeline
from backend.models.schemas import JobDetails


LETTER = ("Dear {company_name},\n"
          "% --- JOBPILOT:LETTER:PARA:START ---\nOld paragraph.\n"
          "% --- JOBPILOT:LETTER:PARA:END ---\n")


@pytest.mark.parametrize("paragraph", [r"\textbf{keen}", r"\emph{keen}", r"\textbackslash{}", r"\%", r"\g<1>", r"\1"])
def test_letter_replacement_is_literal(paragraph):
    result = LaTeXInjector().inject_letter_edit(LETTER, paragraph, "Example & Co")
    assert result == LETTER.replace("Old paragraph.", paragraph).replace("{company_name}", r"Example \& Co")


def test_none_preserves_paragraph_and_replaces_company():
    result = LaTeXInjector().inject_letter_edit(LETTER, None, "Example & Co")
    assert result == LETTER.replace("{company_name}", r"Example \& Co")


@pytest.mark.asyncio
@pytest.mark.parametrize("template", [
    "Dear {company_name},\nA complete letter.\n",
    "Dear {company_name},\n% --- JOBPILOT:SUMMARY:START ---\nSummary.\n% --- JOBPILOT:SUMMARY:END ---\n",
], ids=["markerless", "summary-only"])
async def test_pipeline_without_letter_marker_replaces_company(tmp_path, template):
    source = tmp_path / "template.tex"
    source.write_text(template)
    compiler = MagicMock(compile=AsyncMock(return_value=tmp_path / "out" / "letter.pdf"))
    editor = MagicMock(edit_letter=AsyncMock())
    result = await LetterPipeline(compiler=compiler, cv_editor=editor).generate_tailored_letter(
        source, JobDetails(title="Engineer", company="Example & Co"), tmp_path / "out",
    )
    assert result.tex_path.read_text() == template.replace("{company_name}", r"Example \& Co")
    editor.edit_letter.assert_not_awaited()
    compiler.compile.assert_awaited_once_with(result.tex_path, tmp_path / "out")


@pytest.mark.asyncio
@pytest.mark.parametrize("original,edited,expected", [
    (
        r"I admire {company_name} and cut cost by 40\%.",
        r"I admire {company_name} and cut R&D cost by 40\% in 5% of cells.",
        r"I admire Example \& Co and cut R\&D cost by 40\% in 5\% of cells.",
    ),
    (r"I am \textbf{keen}.", r"I am \textbf{very keen}.", r"I am \textbf{very keen}."),
    ("I am keen.", r"I am \input{notes}.", "I am keen."),
], ids=["escapes-and-placeholder", "existing-command", "new-command"])
async def test_model_letter_edit_fits_the_paragraph(original, edited, expected):
    from backend.latex.parser import LaTeXSections
    from backend.llm.cv_editor import CVEditor
    from backend.llm.validators import LetterEdit

    client = MagicMock(generate_json=AsyncMock(
        return_value=LetterEdit(edited_paragraph=edited, company_name="Example & Co")
    ))
    edit = await CVEditor(client=client).edit_letter(
        JobDetails(title="Engineer", company="Example & Co", description="Cells"),
        LaTeXSections(letter_paragraph=original),
    )
    result = LaTeXInjector().inject_letter_edit(LETTER, edit.edited_paragraph, edit.company_name)
    assert expected in result
