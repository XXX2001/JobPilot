"""Tests for POST /api/settings/profile/cv-upload (Task qw-2: cv-upload-bytes)."""

from __future__ import annotations

import os
from pathlib import Path

import httpx
import pytest
from starlette.testclient import TestClient


def _upload(client: TestClient, filename: str, content: bytes, mimetype: str = "text/plain") -> httpx.Response:
    """POST a multipart upload to the cv-upload endpoint."""
    return client.post(
        "/api/settings/profile/cv-upload",
        files={"file": (filename, content, mimetype)},
    )



def test_an_uploaded_cv_is_stored_and_becomes_the_base_cv(test_app: TestClient):
    content = b"\\documentclass{article}\\begin{document}My CV\\end{document}"
    answer = _upload(test_app, "cv.tex", content)
    assert answer.status_code == 200, answer.text
    assert answer.json() == {
        "path": "templates/cv.tex", "filename": "cv.tex", "size_bytes": len(content)}
    assert (Path(os.environ["JOBPILOT_DATA_DIR"]) / "templates/cv.tex").read_bytes() == content
    assert test_app.get("/api/settings/profile").json()["base_cv_path"] == "templates/cv.tex"


def test_cv_upload_filename_sanitized(test_app: TestClient):
    """Filenames with special characters are slugged (spaces → underscores)."""
    content = b"\\documentclass{article}\\begin{document}Hi\\end{document}"
    resp = _upload(test_app, "my cv file!.tex", content)
    assert resp.status_code == 200, resp.text
    data = resp.json()
    # Sanitised: spaces and ! replaced with _
    assert " " not in data["filename"]
    assert "!" not in data["filename"]
    assert data["filename"].endswith(".tex")



def test_cv_upload_pdf_converts_to_latex(test_app: TestClient, monkeypatch):
    """A .pdf is text-extracted + LLM-converted, then stored as a .tex CV."""
    from unittest.mock import AsyncMock

    import backend.latex.cv_import as cv_import
    from backend.api import cv_upload

    monkeypatch.setattr(cv_import, "extract_text", lambda data, ext: "Jane Doe\nPython developer")
    tex = (
        "\\documentclass{resume}\\begin{document}"
        "\\begin{rSection}{Profile}Jane Doe\\end{rSection}\\end{document}"
    )
    monkeypatch.setattr(cv_import, "convert_to_latex", AsyncMock(return_value=tex))
    monkeypatch.setattr(cv_upload, "_compile_check", AsyncMock(return_value=None))

    resp = _upload(test_app, "cv.pdf", b"%PDF-1.4 ...", mimetype="application/pdf")
    assert resp.status_code == 200, resp.text
    data = resp.json()
    # Persisted as the converted LaTeX, not the raw PDF.
    assert data["filename"] == "cv.tex"
    assert data["path"].endswith("cv.tex")


def test_cv_upload_docx_requires_llm(test_app: TestClient, monkeypatch):
    """A .docx upload with no LLM configured returns 400 with actionable guidance."""
    from backend.api import cv_upload

    # settings is a pydantic model — patch the method on the class, not the instance.
    monkeypatch.setattr(type(cv_upload.settings), "writing_model_available", lambda self: False)
    resp = _upload(test_app, "cv.docx", b"PK fake docx bytes")
    assert resp.status_code == 400, resp.text
    assert "LLM" in resp.json()["detail"]


@pytest.mark.parametrize("name, content, status", [
    ("myfile", b"x", 415),
    ("big.tex", b"x" * (5 * 1024 * 1024 + 1), 413),
    ("../../etc/passwd.tex", b"x", 400),
    ("subdir/evil.tex", b"x", 400),
    ("!!!.tex", b"x", 400),
])
def test_a_file_that_is_no_cv_or_leaves_its_folder_is_refused(test_app, name, content, status):
    assert _upload(test_app, name, content).status_code == status


def test_cv_upload_rolls_back_on_db_failure(test_app: TestClient, monkeypatch):
    """If the DB commit fails, neither dest nor dest_tmp should remain on disk."""
    from sqlalchemy.ext.asyncio import AsyncSession

    content = b"\\documentclass{article}\\begin{document}Rollback CV\\end{document}"
    filename = "rollback_cv.tex"

    data_dir = Path(os.environ["JOBPILOT_DATA_DIR"])
    dest = data_dir / "templates" / filename
    dest_tmp = dest.with_suffix(dest.suffix + ".tmp")

    async def _failing_commit(*args, **kwargs) -> None:
        del args, kwargs  # mock signature; absorbs whatever AsyncSession.commit is called with
        raise RuntimeError("Simulated DB commit failure")

    monkeypatch.setattr(AsyncSession, "commit", _failing_commit)

    resp = _upload(test_app, filename, content)

    # The endpoint should return a 500 (unhandled RuntimeError becomes 500)
    assert resp.status_code == 500, resp.text

    # Neither the final dest nor the temp file should exist
    assert not dest.exists(), f"Dest file should not exist after rollback: {dest}"
    assert not dest_tmp.exists(), f"Temp file should not exist after rollback: {dest_tmp}"


def test_class_file_upload_keeps_the_base_cv(test_app: TestClient):
    cv = _upload(test_app, "cv.tex", b"\\documentclass{article}x").json()["path"]
    resp = _upload(test_app, "resume.cls", b"% class")
    assert resp.status_code == 200, resp.text
    assert (Path(os.environ["JOBPILOT_DATA_DIR"]) / resp.json()["path"]).read_bytes() == b"% class"
    assert test_app.get("/api/settings/profile").json()["base_cv_path"] == cv
