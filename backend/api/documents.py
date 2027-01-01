"""Routes for tailored CVs, letters and CV templates."""

from __future__ import annotations

import tempfile
import uuid
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, BeforeValidator, ConfigDict
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.deps import DBSession
from backend.config import DATA_DIR
from backend.latex import letter_marks, regeneration
from backend.latex.artifacts import ArtifactError, resolve_base_source, resolve_data_path
from backend.latex.compiler import LaTeXCompilationError, LaTeXCompiler
from backend.latex.pipeline import LetterPipeline, as_document, job_folder
from backend.models.document import TailoredDocument
from backend.models.job import Job, JobMatch
from backend.models.operation import DocumentOperation
from backend.models.user import UserProfile
from backend.monitor.store import raw_to_details

router = APIRouter(prefix="/api/documents", tags=["documents"], redirect_slashes=False)

DocType = Literal["cv", "letter"]
OperationState = Literal["queued", "running", "succeeded", "failed"]


class DocumentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    job_match_id: int | None
    doc_type: str
    tex_path: str | None
    pdf_path: str | None
    diff_json: Any
    created_at: datetime


class ValidateTemplateRequest(BaseModel):
    tex_content: str


class ValidateTemplateResponse(BaseModel):
    has_markers: bool
    warnings: list[str]


class CompileTestResponse(BaseModel):
    ok: bool
    error_log: str | None = None


class CVDiffResponse(BaseModel):
    match_id: int
    document_id: int  # the version to send back as ``cv_document_id`` on apply
    letter_document_id: int | None
    diff: Annotated[list[dict[str, Any]], BeforeValidator(lambda stored: stored or [])]
    generated_at: datetime


class RegenerateRequest(BaseModel):
    force: bool = False


class RegenerateResponse(BaseModel):
    match_id: int
    operation_id: int
    state: OperationState
    message: str


class DocumentOperationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    kind: str
    job_match_id: int
    state: OperationState
    document_id: int | None
    error: str | None
    attempts: int
    created_at: datetime
    updated_at: datetime


class LetterRegenerateResponse(BaseModel):
    match_id: int
    doc_id: int
    doc_type: Literal["letter"] = "letter"
    tex_path: str | None
    pdf_path: str | None
    status: Literal["regenerated"] = "regenerated"


async def _newest(db: AsyncSession, match_id: int, doc_type: DocType) -> TailoredDocument | None:
    return await db.scalar(
        select(TailoredDocument)
        .where(TailoredDocument.job_match_id == match_id, TailoredDocument.doc_type == doc_type)
        .order_by(TailoredDocument.created_at.desc(), TailoredDocument.id.desc())
        .limit(1)
    )


@router.get("")
async def list_documents(db: DBSession) -> list[DocumentOut]:
    found = await db.scalars(select(TailoredDocument).order_by(TailoredDocument.created_at.desc()))
    return [DocumentOut.model_validate(document) for document in found]


@router.post("/validate-template")
async def validate_template(body: ValidateTemplateRequest) -> ValidateTemplateResponse:
    """Whether a template marks the part that JobPilot may write, and which marks are broken."""
    has_markers, warnings = letter_marks.check(body.tex_content)
    return ValidateTemplateResponse(has_markers=has_markers, warnings=warnings)


@router.post("/compile-test")
async def compile_test(db: DBSession) -> CompileTestResponse:
    """Compile the base CV, to show its LaTeX errors early. A failed compile is an answer, not
    an error of this route."""
    profile = await db.scalar(select(UserProfile).limit(1))
    source = resolve_base_source(profile.base_cv_path if profile else None, DATA_DIR, "*.tex")
    if source is None:
        raise HTTPException(400, "No base CV template configured")
    with tempfile.TemporaryDirectory(prefix="jobpilot-compile-test-") as folder:
        try:
            await LaTeXCompiler().compile(source, output_dir=Path(folder))
        except LaTeXCompilationError as exc:
            return CompileTestResponse(ok=False, error_log=str(exc)[:8000])
    return CompileTestResponse(ok=True)


@router.get("/{match_id}/{doc_type}/pdf", response_class=FileResponse)
async def get_pdf(
    match_id: int, doc_type: DocType, db: DBSession, document_id: int | None = None
) -> FileResponse:
    """The PDF of a match: *document_id* when given, else the newest."""
    document = (
        await _newest(db, match_id, doc_type) if document_id is None
        else await db.get(TailoredDocument, document_id)
    )
    if document is None or (document.job_match_id, document.doc_type) != (match_id, doc_type):
        raise HTTPException(404, f"No {doc_type} document found for match {match_id}")
    path = resolve_data_path(document.pdf_path, DATA_DIR)
    if path is None:
        raise HTTPException(404, f"The {doc_type} PDF file is not on disk: {document.pdf_path}")
    return FileResponse(
        path, media_type="application/pdf", filename=f"{doc_type}_match_{match_id}.pdf"
    )


@router.get("/{match_id}/diff")
async def get_cv_diff(match_id: int, db: DBSession) -> CVDiffResponse:
    """The edits of the newest CV, and which documents to send back with the application."""
    cv = await _newest(db, match_id, "cv")
    if cv is None:
        raise HTTPException(404, f"No CV document found for match {match_id}")
    letter = await _newest(db, match_id, "letter")
    return CVDiffResponse.model_validate(
        dict(
            match_id=match_id, document_id=cv.id,
            letter_document_id=letter.id if letter else None,
            diff=cv.diff_json, generated_at=cv.created_at,
        )
    )


@router.post("/{match_id}/regenerate", status_code=202)
async def regenerate_documents(
    match_id: int, body: RegenerateRequest, db: DBSession, request: Request
) -> RegenerateResponse:
    """Make the CV again; ask ``GET /api/documents/operations/{operation_id}`` for the outcome.

    Without ``force`` a CV of the same inputs that is still valid is given back.
    """
    try:
        operation = await regeneration.request_cv_regeneration(
            db, match_id, force=body.force, data_dir=DATA_DIR
        )
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ArtifactError as exc:
        raise HTTPException(409, str(exc)) from exc
    if operation.state == "queued":
        regeneration.schedule(request.app, operation.id)
    reused = operation.state == "succeeded"
    return RegenerateResponse.model_validate(
        dict(
            match_id=match_id, operation_id=operation.id, state=operation.state,
            message="Reused unchanged result" if reused else "Regeneration accepted",
        )
    )


@router.get("/operations/{operation_id}")
async def get_operation(operation_id: int, db: DBSession) -> DocumentOperationOut:
    operation = await db.get(DocumentOperation, operation_id)
    if operation is None:
        raise HTTPException(404, f"Operation {operation_id} not found")
    return DocumentOperationOut.model_validate(operation)


@router.post("/{match_id}/letter/regenerate")
async def regenerate_letter(
    match_id: int, request: Request, db: DBSession
) -> LetterRegenerateResponse:
    """Write the letter again, as a new version. A failure leaves the one before in place."""
    job = await db.scalar(
        select(Job).join(JobMatch, JobMatch.job_id == Job.id).where(JobMatch.id == match_id)
    )
    if job is None:
        raise HTTPException(404, f"JobMatch {match_id} not found")
    profile = await db.scalar(select(UserProfile).limit(1))
    template = resolve_base_source(
        profile.base_letter_path if profile else None, DATA_DIR, "*letter*.tex"
    )
    if template is None:
        raise HTTPException(400, "No base cover-letter template configured")
    pipeline: LetterPipeline = request.app.state.letter_pipeline
    document = as_document(match_id, await pipeline.generate_tailored_letter(
        base_letter_path=template,
        job=raw_to_details(job),
        output_dir=job_folder(DATA_DIR, "letters", match_id, job.title, uuid.uuid4().hex[:12]),
    ))
    db.add(document)
    await db.commit()
    return LetterRegenerateResponse(
        match_id=match_id, doc_id=document.id, tex_path=document.tex_path,
        pdf_path=document.pdf_path,
    )
