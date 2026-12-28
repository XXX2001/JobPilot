"""Builds the CV and letter for one job."""

from __future__ import annotations

import logging
import shutil
from dataclasses import dataclass
from pathlib import Path
from time import monotonic

from backend.latex.compiler import LaTeXCompilationError, LaTeXCompiler
from backend.latex.injector import LaTeXInjector
from backend.latex.parser import LaTeXParser
from backend.latex.support_files import copy_support_files
from backend.llm.base import LLMJSONError, LLMRateLimitError
from backend.models.schemas import JobDetails

logger = logging.getLogger(__name__)


@dataclass
class TailoredCV:
    """Result of a successful CV tailoring run."""

    job_id: int | None
    tex_path: Path
    pdf_path: Path
    diff: list["DiffEntry"]
    cv_tailored: bool = True  # False when LLM editing failed and base CV was used
    note: str = ""  # why the CV is the base CV unchanged, when it is


@dataclass
class TailoredLetter:
    """Result of a successful letter tailoring run."""

    job_id: int | None
    tex_path: Path
    pdf_path: Path


class CVPipeline:
    """Generates a tailored CV PDF for a job from a base LaTeX template.

    New architecture (marker-free):
    1. Copy base CV .tex to output_dir/cv.tex
    2. Run JobAnalyzer → JobContext (cached per job_id)
    3. Run CVModifier (whole CV text + context) → CVModifierOutput
    4. Run CVApplicator → apply validated replacements
    5. Compile with Tectonic
    6. Return TailoredCV with paths and diff
    """

    def __init__(
        self,
        compiler: LaTeXCompiler | None = None,
        job_analyzer=None,
        cv_modifier=None,
        cv_applicator=None,
    ) -> None:
        self._compiler = compiler or LaTeXCompiler()
        self._job_analyzer = job_analyzer   # backend.llm.job_analyzer.JobAnalyzer
        self._cv_modifier = cv_modifier     # backend.llm.cv_modifier.CVModifier
        self._cv_applicator = cv_applicator # backend.latex.applicator.CVApplicator
        self._context_cache: dict[int, tuple[float, object]] = {}  # job_id → (timestamp, context)

    async def generate_base_cv(
        self,
        base_cv_path: Path,
        job: JobDetails,
        output_dir: Path,
        additional_context: str = "",
    ) -> TailoredCV:
        """Copy base CV and compile PDF without any LLM modification."""
        pdf_path = await self.compile_base_cv(base_cv_path, output_dir)

        return TailoredCV(
            job_id=job.id,
            tex_path=output_dir / "cv.tex",
            pdf_path=pdf_path,
            diff=[],
            cv_tailored=False,
        )

    async def compile_base_cv(self, base_cv_path: Path, output_dir: Path) -> Path:
        """Compile the unmodified base CV (plus its support files) into *output_dir*."""
        output_dir.mkdir(parents=True, exist_ok=True)
        dest_tex = output_dir / "cv.tex"
        shutil.copy2(base_cv_path, dest_tex)
        copy_support_files(base_cv_path.parent, output_dir)
        return await self._compiler.compile(dest_tex, output_dir)

    async def generate_tailored_cv(
        self,
        base_cv_path: Path,
        job: JobDetails,
        output_dir: Path,
        additional_context: str = "",
        fit_assessment=None,  # Optional FitAssessment
    ) -> TailoredCV:
        output_dir.mkdir(parents=True, exist_ok=True)
        dest_tex = output_dir / "cv.tex"

        # 1. Copy — never mutate the base file.
        shutil.copy2(base_cv_path, dest_tex)
        copy_support_files(base_cv_path.parent, output_dir)
        cv_tex = dest_tex.read_text(encoding="utf-8")

        diff: list[DiffEntry] = []
        cv_tailored = False
        note = "no writing model is set up" if self._cv_modifier is None else ""

        # 2-4. Analyze + modify
        if self._cv_modifier is not None and self._cv_applicator is not None:
            try:
                if fit_assessment is not None and hasattr(self._cv_modifier, "modify_from_assessment"):
                    # Assessment-driven path — skip JobAnalyzer entirely
                    modifier_output = await self._cv_modifier.modify_from_assessment(
                        job, cv_tex, fit_assessment, additional_context=additional_context
                    )
                elif self._job_analyzer is not None:
                    # Fallback path — original JobAnalyzer + CVModifier flow
                    job_id = job.id
                    context = None
                    if job_id is not None and job_id in self._context_cache:
                        ts, cached = self._context_cache[job_id]
                        if monotonic() - ts < 3600:
                            context = cached
                        else:
                            del self._context_cache[job_id]
                    if context is None:
                        context = await self._job_analyzer.analyze(job, cv_content=cv_tex)
                        if job_id is not None:
                            if len(self._context_cache) >= 100:
                                oldest_key = next(iter(self._context_cache))
                                del self._context_cache[oldest_key]
                            self._context_cache[job_id] = (monotonic(), context)

                    modifier_output = await self._cv_modifier.modify(
                        job, cv_tex, context, additional_context=additional_context
                    )
                else:
                    modifier_output = None

                if modifier_output is not None:
                    if getattr(self._cv_applicator, "strict", False):
                        cv_tex, applied = self._cv_applicator.apply(
                            cv_tex, modifier_output.replacements, known=additional_context
                        )
                    else:
                        cv_tex, applied = self._cv_applicator.apply(
                            cv_tex, modifier_output.replacements
                        )
                    diff = [
                        DiffEntry(
                            section=r.section,
                            original_text=r.original_text,
                            edited_text=r.replacement_text,
                            change_description=r.reason,
                        )
                        for r in applied
                    ]
                    cv_tailored = bool(diff)
                    if not diff:
                        refused = getattr(self._cv_applicator, "refused", None)
                        note = (
                            "; ".join(dict.fromkeys(refused)) if isinstance(refused, list)
                            and refused else "the model proposed no usable edit"
                        )

            except (LLMRateLimitError, LLMJSONError) as exc:
                logger.warning("CV modifier LLM error (%s); using base CV unchanged.", exc)
                cv_tex = dest_tex.read_text(encoding="utf-8")
                diff = []
                note = (
                    "the writing model is over its limit" if isinstance(exc, LLMRateLimitError)
                    else "the model's answer was not the JSON that was asked for"
                )
            except Exception as exc:
                logger.error(
                    "CV modifier unexpected failure (%s: %s); using base CV unchanged.",
                    type(exc).__name__, exc, exc_info=True,
                )
                cv_tex = dest_tex.read_text(encoding="utf-8")
                diff = []
                note = f"the writing model failed ({type(exc).__name__})"

        base_tex = dest_tex.read_text(encoding="utf-8")
        dest_tex.write_text(cv_tex, encoding="utf-8")
        try:
            pdf_path = await self._compiler.compile(dest_tex, output_dir)
        except LaTeXCompilationError as exc:
            if not diff:
                raise
            logger.warning("Edited CV does not compile (%s); using base CV unchanged.", exc)
            dest_tex.write_text(base_tex, encoding="utf-8")
            diff, cv_tailored = [], False
            note = "the edited CV did not compile"
            pdf_path = await self._compiler.compile(dest_tex, output_dir)

        return TailoredCV(
            job_id=job.id,
            tex_path=dest_tex,
            pdf_path=pdf_path,
            diff=diff,
            cv_tailored=cv_tailored,
            note="" if cv_tailored else note or "the model proposed no usable edit",
        )


class LetterPipeline:
    """Generates a tailored motivation letter PDF for a job."""

    def __init__(
        self,
        compiler: LaTeXCompiler | None = None,
        parser: LaTeXParser | None = None,
        injector: LaTeXInjector | None = None,
        cv_editor=None,
    ) -> None:
        self._compiler = compiler or LaTeXCompiler()
        self._parser = parser or LaTeXParser()
        self._injector = injector or LaTeXInjector()
        self._cv_editor = cv_editor

    async def generate_tailored_letter(
        self,
        base_letter_path: Path,
        job: JobDetails,
        output_dir: Path,
    ) -> TailoredLetter:
        """Produce a tailored letter PDF."""
        output_dir.mkdir(parents=True, exist_ok=True)
        dest_tex = output_dir / "letter.tex"

        shutil.copy2(base_letter_path, dest_tex)
        copy_support_files(base_letter_path.parent, output_dir)
        tex_content = dest_tex.read_text(encoding="utf-8")
        sections = self._parser.extract_sections(tex_content)

        # Defaults used when there's no cv_editor, or the LLM call fails —
        # {company_name} is a template placeholder, not AI-editable content,
        # so it must always get substituted with *some* value. Previously it
        # sat inside the try/except below alongside the paragraph edit, so an
        # LLM failure left the literal, uncompilable "{company_name}" in the
        # output (the compile error then misleadingly looked like a template
        # bug rather than an LLM/auth failure).
        final_paragraph = sections.letter_paragraph
        final_company = job.company

        if sections.letter_paragraph is not None and self._cv_editor is not None:
            try:
                letter_edit = await self._cv_editor.edit_letter(job, sections)
                if letter_edit:
                    if letter_edit.edited_paragraph:
                        final_paragraph = letter_edit.edited_paragraph
                    if letter_edit.company_name:
                        final_company = letter_edit.company_name
            except (LLMRateLimitError, LLMJSONError) as exc:
                logger.warning("Letter editor LLM error (%s); using base letter.", exc)
            except Exception as exc:
                logger.error(
                    "Letter editor unexpected failure (%s: %s); using base letter.",
                    type(exc).__name__, exc, exc_info=True,
                )

        tex_content = self._injector.inject_letter_edit(
            tex_content, final_paragraph, final_company
        )

        dest_tex.write_text(tex_content, encoding="utf-8")
        pdf_path = await self._compiler.compile(dest_tex, output_dir)

        return TailoredLetter(
            job_id=job.id,
            tex_path=dest_tex,
            pdf_path=pdf_path,
        )


# ─── Diff helpers ────────────────────────────────────────────────────────────


@dataclass
class DiffEntry:
    """One changed section between original and edited CV/letter."""

    section: str
    original_text: str
    edited_text: str
    change_description: str


# NOTE: ``generate_diff`` (and the implicit two-call edits-tuple flow it
# depended on) was removed in the 2026-05-24 dead-code purge. It referenced
# ``CVSummaryEdit`` / ``CVExperienceEdit`` types that were never defined in
# ``backend.llm.validators``. The current pipeline builds the diff inline in
# ``CVPipeline.generate_tailored_cv`` from ``CVApplicator`` output.
