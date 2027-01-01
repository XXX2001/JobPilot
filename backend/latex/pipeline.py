"""Builds the CV and the letter for one job, from the owner's LaTeX files."""

from __future__ import annotations

import logging
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from backend.latex.applicator import CVApplicator
from backend.latex.artifacts import ArtifactError, diff_to_json, pdf_sha256
from backend.latex.compiler import LaTeXCompilationError, LaTeXCompiler
from backend.latex.letter_marks import filled, paragraph_of
from backend.latex.support_files import copy_support_files
from backend.llm.base import LLMJSONError, LLMRateLimitError
from backend.llm.cv_editor import CVEditor
from backend.llm.cv_modifier import CVModifier
from backend.llm.job_analyzer import JobAnalyzer
from backend.llm.validators import CVModifierOutput, LetterEdit
from backend.matching.fit_engine import FitAssessment
from backend.models.document import TailoredDocument
from backend.models.schemas import JobDetails

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class DiffEntry:
    """One edit of the CV, as it stands in the file."""

    section: str
    original_text: str
    edited_text: str
    change_description: str


@dataclass(frozen=True)
class TailoredCV:
    tex_path: Path
    pdf_path: Path
    diff: list[DiffEntry] = field(default_factory=list[DiffEntry])
    note: str = ""  # why it is the base CV unchanged, when it is

    @property
    def cv_tailored(self) -> bool:
        return bool(self.diff)


@dataclass(frozen=True)
class TailoredLetter:
    tex_path: Path
    pdf_path: Path


@dataclass(frozen=True)
class _Edited:
    tex: str
    diff: list[DiffEntry]
    note: str = ""


def job_folder(data_dir: Path, kind: str, match_id: int, title: str, attempt: str) -> Path:
    """Where one attempt writes. Each has its own folder: none overwrites a PDF that an
    earlier document points at."""
    slug = re.sub(r"[^\w]+", "_", title.lower()).strip("_")[:50]
    return data_dir / kind / f"{match_id}_{slug}" / attempt


def as_document(match_id: int, made: TailoredCV | TailoredLetter) -> TailoredDocument:
    """The row of a document that was made; refuses a file that is no PDF."""
    digest = pdf_sha256(made.pdf_path)
    if digest is None:
        raise ArtifactError("No valid PDF was made.")
    return TailoredDocument(
        job_match_id=match_id,
        doc_type="cv" if isinstance(made, TailoredCV) else "letter",
        tex_path=str(made.tex_path),
        pdf_path=str(made.pdf_path),
        pdf_sha256=digest,
        diff_json=diff_to_json(made) if isinstance(made, TailoredCV) else None,
    )


def _copy(source: Path, folder: Path, name: str) -> Path:
    """The owner's file and what it needs, in *folder*. The original is never changed."""
    folder.mkdir(parents=True, exist_ok=True)
    copy_support_files(source.parent, folder)
    return Path(shutil.copy2(source, folder / name))


class CVPipeline:
    """Base CV → at most three checked edits by the writing model → PDF.

    Whatever goes wrong with the model or its edits, the result is the base CV and a note.
    """

    def __init__(
        self, *, job_analyzer: JobAnalyzer, cv_modifier: CVModifier, cv_applicator: CVApplicator,
        compiler: LaTeXCompiler | None = None,
    ) -> None:
        self._compiler = compiler or LaTeXCompiler()
        self._analyzer = job_analyzer
        self._cv_modifier = cv_modifier
        self._applicator = cv_applicator

    async def compile_base_cv(self, base_cv_path: Path, output_dir: Path) -> Path:
        return await self._compiler.compile(
            _copy(base_cv_path, output_dir, "cv.tex"), output_dir
        )

    async def generate_tailored_cv(
        self, base_cv_path: Path, job: JobDetails, output_dir: Path,
        additional_context: str = "", fit_assessment: FitAssessment | None = None,
    ) -> TailoredCV:
        """*fit_assessment*: the gaps that code found; without it the model reads the job first."""
        tex_path = _copy(base_cv_path, output_dir, "cv.tex")
        original = tex_path.read_text(encoding="utf-8")
        edited = await self._edit(original, job, additional_context, fit_assessment)
        if edited.note:
            logger.warning("The base CV goes along unchanged: %s", edited.note)
        tex_path.write_text(edited.tex, encoding="utf-8")
        try:
            pdf = await self._compiler.compile(tex_path, output_dir)
        except LaTeXCompilationError as exc:
            if not edited.diff:
                raise
            logger.warning("The edited CV does not compile (%s): the base CV is used", exc)
            edited = _Edited(original, [], "the edited CV did not compile")
            tex_path.write_text(original, encoding="utf-8")
            pdf = await self._compiler.compile(tex_path, output_dir)
        return TailoredCV(tex_path, pdf, edited.diff, edited.note)

    async def _edit(
        self, tex: str, job: JobDetails, context: str, fit: FitAssessment | None
    ) -> _Edited:
        try:
            proposed = await self._propose(tex, job, context, fit)
            changed, applied = self._applicator.apply(tex, proposed.replacements, known=context)
        except LLMRateLimitError:
            return _Edited(tex, [], "the writing model is over its limit")
        except LLMJSONError:
            return _Edited(tex, [], "the model's answer was not the JSON that was asked for")
        except Exception as exc:
            logger.exception("Tailoring failed: the base CV is used")
            return _Edited(tex, [], f"the writing model failed ({type(exc).__name__})")
        if not applied:
            why = "; ".join(dict.fromkeys(self._applicator.refused))
            return _Edited(tex, [], why or "the model proposed no usable edit")
        return _Edited(changed, [
            DiffEntry(edit.section, edit.original_text, edit.replacement_text, edit.reason)
            for edit in applied
        ])

    async def _propose(
        self, tex: str, job: JobDetails, context: str, fit: FitAssessment | None
    ) -> CVModifierOutput:
        if fit is not None:
            return await self._cv_modifier.modify_from_assessment(tex, fit, context)
        needs = await self._analyzer.analyze(job, cv_content=tex)
        return await self._cv_modifier.modify(job, tex, needs, context)


class LetterPipeline:
    """The owner's letter template with its marked paragraph written for the job."""

    def __init__(self, *, cv_editor: CVEditor, compiler: LaTeXCompiler | None = None) -> None:
        self._compiler = compiler or LaTeXCompiler()
        self._editor = cv_editor

    async def generate_tailored_letter(
        self, base_letter_path: Path, job: JobDetails, output_dir: Path
    ) -> TailoredLetter:
        tex_path = _copy(base_letter_path, output_dir, "letter.tex")
        tex = tex_path.read_text(encoding="utf-8")
        paragraph = paragraph_of(tex)
        if paragraph is None:
            # {company_name} is a place in the template, not a text of the model: it is always
            # filled, also when the model fails.
            tex = filled(tex, None, job.company)
        else:
            edit = await self._edit(job, paragraph)
            tex = filled(tex, edit.edited_paragraph, edit.company_name)
        tex_path.write_text(tex, encoding="utf-8")
        return TailoredLetter(tex_path, await self._compiler.compile(tex_path, output_dir))

    async def _edit(self, job: JobDetails, paragraph: str) -> LetterEdit:
        try:
            return await self._editor.edit_letter(job, paragraph)
        except Exception:  # noqa: BLE001 - any failure leaves the letter as it is
            logger.warning("Writing the letter failed: its own text is used", exc_info=True)
            return LetterEdit(edited_paragraph=paragraph, company_name=job.company)
