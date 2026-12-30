"""Document artifacts: one path resolver and one selection validator (W04).

Invariant: the document the user selected is the document that is uploaded.
A selection is either an explicit ``TailoredDocument`` (validated against its
match, type, file and recorded content hash) or the base CV, compiled from its
LaTeX source into a content-addressed directory. Nothing here falls back to a
different document than the one requested, and a ``.tex`` source never leaves
as an upload.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import shutil
import unicodedata
import uuid
from pathlib import Path
from typing import Awaitable, Callable, Optional

logger = logging.getLogger(__name__)

PDF_MAGIC = b"%PDF"

CompileBaseCV = Callable[[Path, Path], Awaitable[Path]]


class ArtifactError(Exception):
    """A selected document cannot be used; the message is user-facing."""


def resolve_data_path(raw: Optional[str], data_dir: Path) -> Optional[Path]:
    """Resolve a stored path (absolute, or relative to *data_dir*) to an existing file."""
    if not raw:
        return None
    p = Path(raw)
    candidate = p if p.is_absolute() else data_dir / p
    return candidate if candidate.is_file() else None


def resolve_base_source(raw: Optional[str], data_dir: Path, pattern: str) -> Optional[Path]:
    """Return the base LaTeX source: the profile path if it exists, else the
    alphabetically first ``templates/<pattern>`` (deterministic)."""
    found = resolve_data_path(raw, data_dir)
    if found is not None:
        return found
    templates = data_dir / "templates"
    candidates = sorted(templates.glob(pattern)) if templates.is_dir() else []
    if candidates:
        logger.warning("No usable base path in profile — using auto-detected %s", candidates[0])
        return candidates[0]
    return None


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def pdf_sha256(path: Optional[Path]) -> Optional[str]:
    """Hash of a real PDF file, or ``None`` if *path* is missing or not a PDF.

    "Real" = the magic bytes match and pypdf parses it with at least one page
    (second review R09). ponytail: structure only; checking the text for the
    candidate's key facts is the factual-validation work (R04).
    """
    if path is None or path.suffix.lower() != ".pdf" or not path.is_file():
        return None
    with path.open("rb") as f:
        if f.read(len(PDF_MAGIC)) != PDF_MAGIC:
            return None
    try:
        from pypdf import PdfReader

        if len(PdfReader(path).pages) < 1:
            return None
    except Exception:  # noqa: BLE001 — any parse failure means "not a usable PDF"
        return None
    return sha256_file(path)


def validate_document(doc, *, match_id: int, doc_type: str, data_dir: Path) -> Path:
    """Return the PDF path of a selected ``TailoredDocument`` or raise ArtifactError."""
    label = "CV" if doc_type == "cv" else "cover letter"
    if doc is None:
        raise ArtifactError(f"The selected {label} does not exist.")
    if doc.job_match_id != match_id:
        raise ArtifactError(f"The selected {label} belongs to a different job.")
    if doc.doc_type != doc_type:
        raise ArtifactError(f"Document {doc.id} is not a {label}.")
    path = resolve_data_path(doc.pdf_path, data_dir)
    actual = pdf_sha256(path)
    if path is None or actual is None:
        raise ArtifactError(f"The selected {label} PDF is missing or invalid; regenerate it.")
    if doc.pdf_sha256 is None:
        # ponytail: rows predating hashes and missed by the backfill are pinned
        # on first use; a later change then fails the comparison below.
        doc.pdf_sha256 = actual
    elif doc.pdf_sha256 != actual:
        raise ArtifactError(
            f"The selected {label} changed after it was generated; review it again."
        )
    return path


async def ensure_base_cv_pdf(source: Path, data_dir: Path, compile_base_cv: CompileBaseCV) -> Path:
    """Compile the base CV source into ``cvs/base/<source-hash>/`` (reused when unchanged).

    The base CV is job-independent, so its identity is its source content. A
    compile goes to a staging directory that is renamed into place only after
    a valid PDF exists; a failure never leaves a half-written published PDF.
    """
    if source.suffix.lower() != ".tex":
        raise ArtifactError(f"Base CV source must be a .tex file, got {source.name}.")
    digest = sha256_file(source)[:16]
    final_dir = data_dir / "cvs" / "base" / digest
    published = final_dir / "cv.pdf"
    if pdf_sha256(published) is not None:
        return published

    staging = final_dir.with_name(f".{digest}.{uuid.uuid4().hex}")
    staging.mkdir(parents=True)
    try:
        pdf = await compile_base_cv(source, staging)
        if pdf_sha256(pdf) is None:
            raise ArtifactError("The base CV did not compile to a valid PDF.")
        if pdf.name != "cv.pdf":
            pdf.rename(staging / "cv.pdf")
        try:
            os.replace(staging, final_dir)
        except OSError:
            # ponytail: a concurrent compile published first; identical source → identical artifact.
            if pdf_sha256(published) is None:
                raise
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return published


def diff_to_json(tailored) -> list | None:
    """Serialize a generation result's diff entries for ``TailoredDocument.diff_json``."""
    diff = getattr(tailored, "diff", None)
    if not diff:
        return None
    try:
        return [d.__dict__ if hasattr(d, "__dict__") else str(d) for d in diff]
    except Exception:
        logger.warning("Could not serialize document diff", exc_info=True)
        return None


def cv_file_name(
    full_name: str | None, company: str | None = None, attempts: Path | None = None
) -> str | None:
    """``CV_<First>_<Last>_<Company>.pdf`` in plain ASCII letters, or None without a usable name.

    The employer sees the name of the uploaded file: it says whose CV it is, not ``cv.pdf``.
    *attempts*: the folder of the earlier attempts. A job site keeps each file it gets, and with
    two files of one name nobody can tell which of them is chosen: a name used before gets a
    number (live 2026-12-30: the form after the first send was held over this).
    """
    words = _name_words(full_name)
    if not words:
        return None
    stem = ("CV_" + "_".join(words))[:80]
    if of := "_".join(_name_words(company))[:40].strip("_-"):
        stem += "_" + of
    used = {path.name for path in attempts.glob("*/CV_*.pdf")} if attempts else set()
    name, n = f"{stem}.pdf", 1
    while name in used:
        n += 1
        name = f"{stem}_{n}.pdf"
    return name


def _name_words(full_name: str | None) -> list[str]:
    """The words of a name in ASCII letters, digits and hyphens: nothing a path could use."""
    plain = unicodedata.normalize("NFKD", full_name or "").encode("ascii", "ignore").decode()
    return [word for word in re.split(r"[^A-Za-z0-9-]+", plain) if word.strip("-")]


def letter_file_name(full_name: str | None, language: str | None = None) -> str:
    """``Lettre_de_motivation_<First>_<Last>.pdf`` for a French letter, else ``Cover_letter_…``.

    The employer sees this name beside the CV's. Plain ASCII; without a usable name, the kind
    of document alone.
    """
    kind = "Lettre_de_motivation" if language == "fr" else "Cover_letter"
    return "_".join([kind, *_name_words(full_name)])[:80] + ".pdf"


def pin_for_attempt(
    path: Path,
    expected_sha256: str,
    data_dir: Path,
    *,
    name: str | None = None,
    folder: Path | None = None,
) -> Path:
    """Copy a selected PDF into an attempt-owned, read-only file (review I6).

    The copy is verified against the hash the selection was validated with,
    so the bytes uploaded are exactly the reviewed bytes even if the source
    file is overwritten later (e.g. by a same-day batch re-run).

    *name* is the file name of the copy, which the site shows to the employer. *folder* is the
    folder of an attempt that already holds a document, so that one folder keeps all of them.
    """
    # ponytail: attempt copies accumulate until retention lands (W15).
    dest_dir, new = folder, folder is None
    if dest_dir is None:
        dest_dir = data_dir / "attempts" / uuid.uuid4().hex[:12]
        dest_dir.mkdir(parents=True)
    dest = dest_dir / (name or path.name)
    if dest.exists():
        dest = dest_dir / f"{dest.stem}-{uuid.uuid4().hex[:4]}{dest.suffix}"
    shutil.copyfile(path, dest)
    if sha256_file(dest) != expected_sha256:
        if new:
            shutil.rmtree(dest_dir, ignore_errors=True)
        else:
            dest.unlink(missing_ok=True)
        raise ArtifactError("The selected document changed while the application was being prepared; review it again.")
    dest.chmod(0o444)
    return dest

