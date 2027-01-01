"""The upload of the owner's base CV."""

from __future__ import annotations

import logging
import re
import tempfile
from pathlib import Path

from fastapi import APIRouter, HTTPException, UploadFile
from pydantic import BaseModel

from backend.api.deps import DBSession
from backend.api.settings import rescore
from backend.config import DATA_DIR, PROJECT_ROOT, settings
from backend.latex import cv_import
from backend.latex.compiler import LaTeXCompilationError, LaTeXCompiler
from backend.latex.support_files import copy_support_files
from backend.llm.factory import make_llm_client
from backend.models.user import UserProfile
from backend.utils.time import utc_now

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/settings", tags=["settings"])

_CONVERTED = {".pdf", ".docx"}
_ALLOWED = {".tex", ".cls"} | _CONVERTED
_MAX_BYTES = 5 * 1024 * 1024


class CvUploadResponse(BaseModel):
    path: str  # below the data folder
    filename: str
    size_bytes: int


def _file_name(given: str) -> Path:
    """A name without anything that leads to another folder."""
    if ".." in given or "/" in given or "\\" in given:
        raise HTTPException(400, "Filename contains path-traversal sequences.")
    suffix = Path(given).suffix.lower()
    if suffix not in _ALLOWED:
        allowed = ", ".join(sorted(_ALLOWED))
        raise HTTPException(415, f"Unsupported file type '{suffix}'. Allowed: {allowed}")
    stem = re.sub(r"[^a-zA-Z0-9._\-]", "_", Path(given).stem)
    if not stem.strip("_"):
        raise HTTPException(400, "Filename is empty after sanitisation")
    return Path(stem + suffix)


async def _compile_check(tex: str, templates: Path) -> None:
    with tempfile.TemporaryDirectory() as name:
        folder = Path(name)
        (folder / "cv.tex").write_text(tex, encoding="utf-8")
        if templates.is_dir():
            copy_support_files(templates, folder)
        try:
            await LaTeXCompiler().compile(folder / "cv.tex", folder / "out")
        except LaTeXCompilationError as exc:
            raise HTTPException(
                422,
                "The CV was converted to LaTeX but failed to compile. Try a simpler source "
                "PDF/DOCX or upload a .tex CV directly.",
            ) from exc


async def _as_latex(data: bytes, suffix: str, templates: Path) -> bytes:
    """The text of a PDF or Word CV in the bundled template, by the writing model."""
    if not settings.writing_model_available():
        raise HTTPException(
            400,
            "Converting a PDF/DOCX CV requires a configured LLM. Set up a provider in "
            "Settings, or upload a .tex CV directly.",
        )
    example = templates / "example_cv.tex"
    if not example.exists():
        example = PROJECT_ROOT / "scripts" / "defaults" / "templates" / "example_cv.tex"
    try:
        text = cv_import.extract_text(data, suffix)
        tex = await cv_import.convert_to_latex(
            text, example.read_text(encoding="utf-8"), make_llm_client()
        )
    except cv_import.CVImportError as exc:
        raise HTTPException(422, str(exc)) from exc
    await _compile_check(tex, templates)
    return tex.encode()


@router.post("/profile/cv-upload")
async def upload_cv(db: DBSession, file: UploadFile) -> CvUploadResponse:
    """Store a LaTeX CV, or a PDF or Word one after its conversion, and make it the base CV.
    A class file is stored beside it: it supports a CV and is none itself."""
    name = _file_name(file.filename or "")
    data = await file.read()
    if len(data) > _MAX_BYTES:
        raise HTTPException(
            413, f"File too large ({len(data)} bytes). Maximum allowed size is {_MAX_BYTES} bytes."
        )
    templates = DATA_DIR / "templates"
    templates.mkdir(parents=True, exist_ok=True)
    if name.suffix in _CONVERTED:
        data = await _as_latex(data, name.suffix, templates)
        name = name.with_suffix(".tex")
    target = templates / name
    path = str(target.relative_to(DATA_DIR))
    out = CvUploadResponse(path=path, filename=name.name, size_bytes=len(data))
    if name.suffix == ".cls":
        target.write_bytes(data)
        return out

    # The file takes its name only once the profile points at it.
    fresh = target.with_suffix(target.suffix + ".tmp")
    fresh.write_bytes(data)
    try:
        profile = await db.get(UserProfile, 1)
        if profile is None:
            profile = UserProfile(id=1, full_name="", email="")
            db.add(profile)
        profile.base_cv_path, profile.updated_at = path, utc_now()
        await db.commit()
    except Exception:
        fresh.unlink(missing_ok=True)
        raise
    fresh.rename(target)
    await rescore(db)
    logger.info("CV uploaded: path=%s size=%d", target, len(data))
    return out
