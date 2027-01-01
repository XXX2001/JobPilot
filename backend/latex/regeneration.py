"""A CV made again on request, as an operation that survives a restart.

The operation is stored before the request is answered. A new ``TailoredDocument`` is stored
only when its PDF exists and is valid, in the transaction that marks the operation succeeded: a
failure stores none, and the document before it stays the newest.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from pathlib import Path

from fastapi import FastAPI
from sqlalchemy import ColumnElement, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.config import DATA_DIR
from backend.database import AsyncSessionLocal
from backend.latex.artifacts import ArtifactError, resolve_base_source, validate_document
from backend.latex.pipeline import CVPipeline, as_document, job_folder
from backend.models.document import TailoredDocument
from backend.models.job import Job, JobMatch
from backend.models.operation import ACTIVE_STATES, DocumentOperation
from backend.models.user import UserProfile

logger = logging.getLogger(__name__)

KIND = "regenerate_cv"
_ERROR_CHARS = 2000


async def _inputs(
    db: AsyncSession, match_id: int, data_dir: Path
) -> tuple[Job, UserProfile | None, Path]:
    job = await db.scalar(
        select(Job).join(JobMatch, JobMatch.job_id == Job.id).where(JobMatch.id == match_id)
    )
    if job is None:
        raise LookupError(f"JobMatch {match_id} not found")
    profile = (await db.scalars(select(UserProfile).limit(1))).first()
    source = resolve_base_source(profile.base_cv_path if profile else None, data_dir, "*.tex")
    if source is None:
        raise ArtifactError("No base CV is configured; upload one in Settings → Profile.")
    return job, profile, source


def _version(source: Path, job: Job) -> str:
    parts = (KIND, job.title, job.company, job.location or "", job.description or "")
    return hashlib.sha256(source.read_bytes() + "\0".join(parts).encode()).hexdigest()


async def request_cv_regeneration(
    db: AsyncSession, match_id: int, *, force: bool, data_dir: Path
) -> DocumentOperation:
    """The operation that will make this CV, or did: one that is under way is given back, and
    without *force* also the last one of the same inputs whose document is still valid."""
    job, _, source = await _inputs(db, match_id, data_dir)
    version = _version(source, job)

    async def latest(*which: ColumnElement[bool]) -> DocumentOperation | None:
        query = select(DocumentOperation).where(
            DocumentOperation.kind == KIND, DocumentOperation.job_match_id == match_id, *which
        )
        return (await db.scalars(query.order_by(DocumentOperation.id.desc()).limit(1))).first()

    under_way = DocumentOperation.state.in_(ACTIVE_STATES)
    if active := await latest(under_way):
        return active
    done = await latest(
        DocumentOperation.state == "succeeded", DocumentOperation.input_version == version
    )
    if done is not None and not force:
        try:
            validate_document(
                await db.get(TailoredDocument, done.document_id or 0),
                match_id=match_id, doc_type="cv", data_dir=data_dir,
            )
            return done
        except ArtifactError:
            logger.info("The CV of operation %d is gone: it is made again", done.id)
    operation = DocumentOperation(
        kind=KIND, job_match_id=match_id, state="queued", input_version=version
    )
    db.add(operation)
    try:
        await db.commit()
    except IntegrityError:  # another request was first
        await db.rollback()
        if active := await latest(under_way):
            return active
        raise
    return operation


def additional_context(profile: UserProfile | None) -> str:
    """Facts of the profile that the CV may use."""
    if profile is None:
        return ""
    facts = {
        "Driver license": profile.driver_license,
        "Mobility / relocation": profile.mobility,
        **(profile.additional_info or {}),
    }
    return "\n".join(f"{name}: {value}" for name, value in facts.items()
                     if value not in (None, ""))


async def run_operation(
    op_id: int, *, pipeline: CVPipeline, session_factory: async_sessionmaker[AsyncSession],
    data_dir: Path,
) -> None:
    """Take a queued operation and run it to its end. A shutdown leaves it 'running'."""
    from backend.monitor.store import raw_to_details

    async with session_factory() as db:
        operation = await db.scalar(
            update(DocumentOperation)
            .where(DocumentOperation.id == op_id, DocumentOperation.state == "queued")
            .values(state="running", attempts=DocumentOperation.attempts + 1)
            .returning(DocumentOperation)
        )
        await db.commit()
        if operation is None:
            return  # another one took it
        match_id = operation.job_match_id
        try:
            job, profile, source = await _inputs(db, match_id, data_dir)
            made = await pipeline.generate_tailored_cv(
                base_cv_path=source, job=raw_to_details(job),
                output_dir=job_folder(data_dir, "cvs", match_id, job.title, f"op{op_id}"),
                additional_context=additional_context(profile),
            )
            document = as_document(match_id, made)
            db.add(document)
            await db.flush()
            # The base CV unchanged is a valid PDF: the operation says so, and why.
            outcome = dict(
                state="succeeded", document_id=document.id,
                error=None if made.cv_tailored else f"not adapted: {made.note}"[:_ERROR_CHARS],
            )
        except Exception as exc:
            logger.exception("CV regeneration failed (operation=%d)", op_id)
            await db.rollback()
            outcome = dict(state="failed", error=f"{type(exc).__name__}: {exc}"[:_ERROR_CHARS])
        await db.execute(
            update(DocumentOperation).where(DocumentOperation.id == op_id).values(**outcome)
        )
        await db.commit()


def schedule(app: FastAPI, op_id: int) -> None:
    """Run it in the background, a few at a time."""

    async def run() -> None:
        async with app.state.operation_slots:
            await run_operation(
                op_id, pipeline=app.state.cv_pipeline, session_factory=AsyncSessionLocal,
                data_dir=DATA_DIR,
            )

    task = asyncio.create_task(run(), name=f"document-operation-{op_id}")
    app.state.operation_tasks.add(task)
    task.add_done_callback(app.state.operation_tasks.discard)


async def resume_pending(app: FastAPI) -> None:
    """At startup: one process works here, so what is 'running' was cut off by the last stop."""
    async with AsyncSessionLocal() as db:
        await db.execute(
            update(DocumentOperation)
            .where(DocumentOperation.state == "running")
            .values(state="queued")
        )
        await db.commit()
        waiting = await db.scalars(
            select(DocumentOperation.id).where(DocumentOperation.state == "queued")
        )
        for op_id in waiting.all():
            schedule(app, op_id)


async def cancel_all(app: FastAPI) -> None:
    for task in (tasks := list(app.state.operation_tasks)):
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
