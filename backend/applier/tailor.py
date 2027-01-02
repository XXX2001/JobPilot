"""Which CV goes with a form of the prepare queue: one adapted to the job, or the base CV.

The adapted CV is attached only when every check passed. In any other case the base CV is
attached and the request says why. Nothing here can stop a form: a failure means the base CV.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.latex.artifacts import (
    ArtifactError,
    diff_to_json,
    ensure_base_cv_pdf,
    pdf_sha256,
    resolve_base_source,
    resolve_data_path,
    validate_document,
)
from backend.models.document import TailoredDocument
from backend.models.job import Job, JobMatch
from backend.models.schemas import JobDetails
from backend.models.user import SearchSettings, UserProfile

logger = logging.getLogger(__name__)

#: A CV edit by Claude takes longer than a step of a form.
MODEL_SECONDS = 150
NOTE_CHARS = 300


@dataclass
class Choice:
    """The documents to attach, as the apply request names them, and what the request says."""

    cv_document_id: int | None = None
    use_base_cv: bool = False
    letter_document_id: int | None = None
    note: str = ""

    @property
    def explicit(self) -> bool:
        return self.use_base_cv or self.cv_document_id is not None


def _pages(path: Path | None) -> int | None:
    if path is None:
        return None
    try:
        from pypdf import PdfReader

        return len(PdfReader(path).pages)
    except Exception:  # noqa: BLE001 - an unreadable PDF has no page count
        return None


def _base(note: str, letter: int | None) -> Choice:
    return Choice(
        use_base_cv=True, letter_document_id=letter, note=f"base CV attached: {note}"[:NOTE_CHARS]
    )


async def _newest_valid(db: AsyncSession, match_id: int, doc_type: str, data_dir: Path):
    rows = (
        await db.execute(
            select(TailoredDocument)
            .where(TailoredDocument.job_match_id == match_id, TailoredDocument.doc_type == doc_type)
            .order_by(TailoredDocument.created_at.desc(), TailoredDocument.id.desc())
        )
    ).scalars()
    for doc in rows:
        try:
            validate_document(doc, match_id=match_id, doc_type=doc_type, data_dir=data_dir)
            return doc
        except ArtifactError:
            continue
    return None


def _passes_strict(diff, cv_tex: str, known: str) -> bool:
    """Whether every stored edit of an earlier CV passes the checks of an unread CV.

    A CV that a batch made passed the lighter gate of a CV the owner reads first.
    """
    from backend.latex.edit_checks import gap_statement, new_terms, other_language, plain_text
    from backend.llm import language

    if not isinstance(diff, list) or not diff:
        return False
    cv_language = language.detect(plain_text(cv_tex))
    for entry in diff:
        if not isinstance(entry, dict):
            return False
        original, edited = entry.get("original_text"), entry.get("edited_text")
        if not isinstance(original, str) or not isinstance(edited, str):
            return False
        if (gap_statement(edited) or other_language(cv_language, original, edited)
                or new_terms(cv_tex, edited, known, original=original)):
            return False
    return True


async def _writing_pipeline(base_pipeline: Any):
    """The pipeline that adapts a CV for a form, and the chain that names the model.

    With a form model, the same models write as fill the form: the local one first, then
    Claude. Without one, the app's own writing model does, as for every other document.
    Every edit is checked strictly here, because nobody reads this CV before it is attached.
    """
    from backend.applier.harness.form_config import load_form_config, usable_models
    from backend.latex.applicator import CVApplicator
    from backend.latex.pipeline import CVPipeline
    from backend.llm.chain import WritingChain
    from backend.llm.cv_modifier import CVModifier
    from backend.llm.job_analyzer import JobAnalyzer

    config = await load_form_config()
    models, _ = usable_models(config)
    client = (
        WritingChain(models, timeout=MODEL_SECONDS)
        if models
        else getattr(base_pipeline, "_cv_modifier", None) and base_pipeline._cv_modifier._client
    )
    if client is None:
        return None, None, models
    pipeline = CVPipeline(
        compiler=base_pipeline._compiler,
        job_analyzer=JobAnalyzer(client=client),
        cv_modifier=CVModifier(client=client),
        cv_applicator=CVApplicator(strict=True),
    )
    return pipeline, client if models else None, models


async def choose_cv(
    db: AsyncSession, app, match_id: int, request_id: int, data_dir: Path,
) -> Choice:
    """Decide which CV goes with this request, make the adapted one if needed, and say which.

    The adapted CV is attached when the model's edits passed the applicator's checks, the PDF
    compiled and is valid, and it has as many pages as the base CV. Otherwise the base CV.
    """
    from backend.latex.regeneration import additional_context

    letter, source = None, None
    try:
        doc = await _newest_valid(db, match_id, "letter", data_dir)
        letter = doc.id if doc is not None else None
        enabled = (
            await db.execute(select(SearchSettings.cv_tailoring_enabled).limit(1))
        ).scalar_one_or_none()
        if enabled is False:
            return _base('"Adapt the CV to each job" is off in Settings', letter)
        match = await db.get(JobMatch, match_id)
        job = await db.get(Job, match.job_id) if match is not None else None
        profile = (await db.execute(select(UserProfile).limit(1))).scalar_one_or_none()
        source = resolve_base_source(profile.base_cv_path if profile else None, data_dir, "*.tex")
        base_pipeline = getattr(app.state, "cv_pipeline", None)
        if source is None:
            # No explicit choice: the usual selection reports what is missing.
            return Choice(note="no base CV is known: the newest valid CV of this job, if any")
        if job is None or base_pipeline is None:
            return _base("the CV cannot be adapted here", letter)
        base_pdf = await ensure_base_cv_pdf(source, data_dir, base_pipeline.compile_base_cv)
        base_pages = _pages(base_pdf)

        earlier = await _newest_valid(db, match_id, "cv", data_dir)
        # An earlier CV is used again only when the base CV did not change since, its edits pass
        # today's checks on today's CV, and it kept the page count. Otherwise a new one is made.
        changed = datetime.fromtimestamp(source.stat().st_mtime, UTC).replace(tzinfo=None)
        if earlier is not None and earlier.created_at > changed and _passes_strict(
                earlier.diff_json, source.read_text(encoding="utf-8", errors="replace"),
                additional_context(profile) or "",
        ) and base_pages is not None and (
                _pages(resolve_data_path(earlier.pdf_path, data_dir)) == base_pages):
            return Choice(
                cv_document_id=earlier.id,
                letter_document_id=letter,
                note=f"adapted CV attached: {len(earlier.diff_json or ())} edits, made earlier",
            )

        pipeline, chain, models = await _writing_pipeline(base_pipeline)
        if pipeline is None:
            return _base("no writing model is set up", letter)
        slug = re.sub(r"[^\w]+", "_", (job.title or "job").lower()).strip("_")[:50]
        out_dir = data_dir / "cvs" / f"{match_id}_{slug}" / f"request{request_id}"
        try:
            tailored = await pipeline.generate_tailored_cv(
                base_cv_path=source,
                job=JobDetails(
                    id=job.id,
                    title=job.title,
                    company=job.company,
                    location=job.location or "",
                    description=job.description or "",
                    url=job.url or "",
                    apply_url=job.apply_url or "",
                    apply_method=job.apply_method or "",
                    country=job.country or "",
                    posted_at=job.posted_at,
                ),
                output_dir=out_dir,
                additional_context=additional_context(profile),
            )
        finally:
            for model in models:
                closing = getattr(getattr(model, "_client", None), "close", None)
                if closing is not None:
                    try:
                        await closing()
                    except Exception:  # noqa: BLE001
                        pass
        if not tailored.cv_tailored or not tailored.diff:
            return _base(tailored.note or "no edit was applied", letter)
        pdf = Path(tailored.pdf_path)
        digest = pdf_sha256(pdf)
        if digest is None:
            return _base("the adapted CV is not a valid PDF", letter)
        pages = _pages(pdf)
        if base_pages is None or pages != base_pages:
            return _base(f"the adapted CV has {pages} pages, the base CV has {base_pages}", letter)
        doc = TailoredDocument(
            job_match_id=match_id,
            doc_type="cv",
            tex_path=str(tailored.tex_path),
            pdf_path=str(pdf),
            pdf_sha256=digest,
            diff_json=diff_to_json(tailored),
        )
        db.add(doc)
        await db.flush()
        await db.commit()
        by = f" by {chain.model}" if chain is not None and chain.model else ""
        count = len(tailored.diff)
        return Choice(
            cv_document_id=doc.id,
            letter_document_id=letter,
            note=f"adapted CV attached: {count} edit{'s' if count != 1 else ''}{by}"[:NOTE_CHARS],
        )
    except Exception as exc:  # noqa: BLE001 - the form goes on with the base CV
        await db.rollback()
        logger.warning("Adapting the CV failed: %s", type(exc).__name__)
        if source is None:
            return Choice(note="no base CV is known: the newest valid CV of this job, if any")
        return _base(f"adapting failed ({type(exc).__name__})", letter)
