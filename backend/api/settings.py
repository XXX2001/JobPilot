"""Routes for the profile, search settings and job sources."""

from __future__ import annotations

import asyncio
import logging
import platform
import re
import shutil
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, Optional, Type, TypeVar

import httpx
from fastapi import APIRouter, File, HTTPException, Request, Response, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.deps import DBSession
from backend.applier import autopilot
from backend.applier.harness import accounts
from backend.config import DATA_DIR, PROJECT_ROOT, settings
from backend.matching.gazetteer import SKILLS_PATH, check_skill_lines
from backend.matching.matcher import skill_files
from backend.models.base import Base
from backend.models.job import JobSource
from backend.models.user import SearchSettings, SiteCredential, UserProfile
from backend.monitor.poller import rescore_stale
from backend.scraping.site_prompts import SITE_CONFIGS
from backend.security.sanitizer import sanitize_url
from backend.utils.time import utc_now

_T = TypeVar("_T", bound=Base)


logger = logging.getLogger(__name__)


async def _rescore(db: AsyncSession, *, force: bool = False) -> None:
    """Stored scores follow the CV and the search settings just saved.

    The save is already committed: a rescoring failure is logged, not returned, and
    the next startup catches up.
    """
    try:
        await rescore_stale(db, force=force)
    except Exception:
        logger.exception("Rescoring stored matches failed after a settings save")
        await db.rollback()


async def _upsert_singleton(
    db: AsyncSession,
    model_cls: Type[_T],
    row_id: int,
    body: BaseModel,
    defaults: dict[str, Any],
) -> _T:
    """Fetch-or-create a singleton DB row, then apply only the fields present in *body*.

    Uses ``body.model_dump(exclude_unset=True)`` — the standard Pydantic v2
    PATCH-like pattern — so fields absent from the JSON request body are never
    written and cannot clobber existing DB values (F-Q4 bug class).  Fields
    explicitly sent as ``null`` *are* included because they are set; this
    correctly supports clearing nullable columns (e.g. ``max_job_age_days``).

    ``defaults`` provides the create-path column values for fields whose
    first-run value differs from None/falsy (e.g. ``daily_limit=10``).
    On update, only the fields present in *body* are applied — defaults
    are ignored.
    """
    stmt = select(model_cls).where(getattr(model_cls, "id") == row_id)
    result = await db.execute(stmt)
    row: _T | None = result.scalar_one_or_none()

    updates = body.model_dump(exclude_unset=True)

    if row is None:
        # Merge defaults with whatever was sent in the body (body wins).
        merged = {**defaults, **updates, "id": row_id}
        row = model_cls(**merged)  # type: ignore[call-arg]
        db.add(row)
        # Note: on create, timestamps rely on each model's ORM-level `default=` column.
    else:
        for field, value in updates.items():
            setattr(row, field, value)
        setattr(row, "updated_at", utc_now())

    await db.commit()
    await db.refresh(row)
    return row


router = APIRouter(prefix="/api/settings", tags=["settings"], redirect_slashes=False)


# ─── Response schemas ─────────────────────────────────────────────────────────


class ProfileOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    full_name: str
    email: str
    phone: Optional[str]
    location: Optional[str]
    linkedin_url: Optional[str]
    driver_license: Optional[str]
    mobility: Optional[str]
    base_cv_path: Optional[str]
    base_letter_path: Optional[str]
    additional_info: Optional[dict]
    #: How written texts refer to the owner; empty means "neutral": no gendered form.
    text_voice: Optional[Literal["neutral", "feminine", "masculine"]] = None
    #: Write in the language of the posting also when the owner's level in it is below B2.
    write_below_b2: Optional[bool] = None
    created_at: datetime
    updated_at: datetime


class ProfileUpdate(BaseModel):
    full_name: Optional[str] = None
    email: Optional[str] = None
    phone: Optional[str] = None
    location: Optional[str] = None
    linkedin_url: Optional[str] = None
    driver_license: Optional[str] = None
    mobility: Optional[str] = None
    base_cv_path: Optional[str] = None
    base_letter_path: Optional[str] = None
    additional_info: Optional[dict] = None
    text_voice: Optional[Literal["neutral", "feminine", "masculine"]] = None
    write_below_b2: Optional[bool] = None


class SearchSettingsOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    keywords: dict
    excluded_keywords: Optional[dict]
    locations: Optional[dict]
    salary_min: Optional[int]
    experience_min: Optional[int]
    experience_max: Optional[int]
    remote_only: bool
    job_types: Optional[dict]
    languages: Optional[dict]
    excluded_companies: Optional[dict]
    daily_limit: int
    min_match_score: float
    countries: Optional[dict] = None
    cv_modification_sensitivity: str = "balanced"
    cv_tailoring_enabled: bool = True
    max_results_per_source: int = 20
    max_job_age_days: Optional[int] = None


class SearchSettingsUpdate(BaseModel):
    keywords: Optional[dict] = None
    excluded_keywords: Optional[dict] = None
    locations: Optional[dict] = None
    salary_min: Optional[int] = None
    experience_min: Optional[int] = None
    experience_max: Optional[int] = None
    remote_only: Optional[bool] = None
    job_types: Optional[dict] = None
    languages: Optional[dict] = None
    excluded_companies: Optional[dict] = None
    daily_limit: Optional[int] = None
    min_match_score: Optional[float] = None
    countries: Optional[dict] = None
    cv_modification_sensitivity: Optional[Literal["conservative", "balanced", "aggressive"]] = None
    cv_tailoring_enabled: Optional[bool] = None
    max_results_per_source: Optional[int] = None
    max_job_age_days: Optional[int] = None


class SourcesUpdate(BaseModel):
    llm_api_key: Optional[str] = None


class SetupStatus(BaseModel):
    llm_key_set: bool
    tectonic_found: bool
    base_cv_uploaded: bool
    setup_complete: bool
    auto_submit_enabled: bool = False


class CvUploadResponse(BaseModel):
    path: str
    filename: str
    size_bytes: int


class LlmProviderStatus(BaseModel):
    configured: bool


class SourcesOut(BaseModel):
    llm: LlmProviderStatus


class SourcesUpdateResponse(BaseModel):
    message: str
    env_file: str


class ProbeResult(BaseModel):
    ok: bool
    latency_ms: Optional[int] = None
    detail: Optional[str] = None
    error: Optional[str] = None


class TestConnectionResponse(BaseModel):
    generation: ProbeResult


class ModelListResponse(BaseModel):
    base_url: Optional[str] = None
    models: list[str] = []
    error: Optional[str] = None


class SiteToggleResponse(BaseModel):
    name: str
    enabled: bool


class CredentialSaveResponse(BaseModel):
    site_name: str
    saved: bool


class SessionClearResponse(BaseModel):
    cleared: bool


class CustomSiteDeleteResponse(BaseModel):
    deleted: int


# ─── Routes ───────────────────────────────────────────────────────────────────


@router.get("/profile", response_model=ProfileOut)
async def get_profile(db: DBSession):
    """Get the user profile (singleton, id=1)."""
    stmt = select(UserProfile).where(UserProfile.id == 1)
    result = await db.execute(stmt)
    profile = result.scalar_one_or_none()

    if profile is None:
        return ProfileOut(
            id=0,
            full_name="",
            email="",
            phone=None,
            location=None,
            linkedin_url=None,
            driver_license=None,
            mobility=None,
            base_cv_path=None,
            base_letter_path=None,
            additional_info=None,
            created_at=utc_now(),
            updated_at=utc_now(),
        )
    return ProfileOut.model_validate(profile)


@router.put("/profile", response_model=ProfileOut)
async def update_profile(body: ProfileUpdate, db: DBSession):
    """Create or update the user profile (upsert, id=1)."""
    profile = await _upsert_singleton(
        db,
        UserProfile,
        row_id=1,
        body=body,
        defaults={"full_name": body.full_name or "", "email": body.email or ""},
    )
    logger.info("Profile updated for user id=1")
    if body.model_fields_set & {"base_cv_path", "driver_license", "mobility", "additional_info"}:
        profile.updated_at = utc_now()  # a later batch tailors the CVs again
        await db.commit()
        await db.refresh(profile)
    out = ProfileOut.model_validate(profile)
    if "base_cv_path" in body.model_fields_set:
        await _rescore(db)
    return out


@router.get("/search", response_model=SearchSettingsOut)
async def get_search_settings(db: DBSession):
    """Get current search settings (singleton, id=1)."""
    stmt = select(SearchSettings).where(SearchSettings.id == 1)
    result = await db.execute(stmt)
    ss = result.scalar_one_or_none()

    if ss is None:
        raise HTTPException(
            status_code=404,
            detail="Search settings not found. Please complete setup first.",
        )
    return SearchSettingsOut.model_validate(ss)


@router.put("/search", response_model=SearchSettingsOut)
async def update_search_settings(body: SearchSettingsUpdate, db: DBSession):
    """Create or update search settings (upsert, id=1)."""
    # daily_limit default matches DailyLimitGuard.__init__ default (10).
    ss = await _upsert_singleton(
        db,
        SearchSettings,
        row_id=1,
        body=body,
        defaults={
            "keywords": {"include": []},
            "remote_only": False,
            "daily_limit": 10,
            "min_match_score": 30.0,
            "cv_modification_sensitivity": "balanced",
            "cv_tailoring_enabled": True,
            "max_results_per_source": 20,
        },
    )
    logger.info("Search settings updated")
    out = SearchSettingsOut.model_validate(ss)
    # The hard filters are not in ``score_basis``: rescore whatever the basis.
    await _rescore(db, force=True)
    return out


class SkillsIn(BaseModel):
    my_skills: str = Field(max_length=200_000)


def _skills_out() -> dict[str, Any]:
    my_path, vocab = skill_files()
    text = my_path.read_text(encoding="utf-8") if my_path.is_file() else None
    return {
        "my_skills": text,
        "vocabulary_overridden": vocab != SKILLS_PATH,
        "skill_count": check_skill_lines(text) if text else 0,
    }


@router.get("/skills")
async def get_skills():
    """The owner's skill file ($DATA/my_skills.txt), which replaces skills read from the CV."""
    try:
        return _skills_out()
    except ValueError as exc:  # hand-edited into a bad state: show it so it can be fixed
        my_path, vocab = skill_files()
        return {
            "my_skills": my_path.read_text(encoding="utf-8"),
            "vocabulary_overridden": vocab != SKILLS_PATH,
            "skill_count": 0,
            "error": str(exc),
        }


@router.put("/skills")
async def put_skills(body: SkillsIn, db: DBSession):
    """Replace the owner's skill file and rescore. An empty body removes it (back to the CV)."""
    try:
        check_skill_lines(body.my_skills)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    my_path, _ = skill_files()
    if body.my_skills.strip():
        my_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = my_path.with_suffix(".tmp")
        tmp.write_text(body.my_skills, encoding="utf-8")
        tmp.replace(my_path)
    else:
        my_path.unlink(missing_ok=True)
    await _rescore(db)
    return _skills_out()


@router.get("/sources", response_model=SourcesOut)
async def get_sources() -> SourcesOut:
    """Return which API sources are configured (keys masked)."""
    llm_key_set = settings.llm_configured()
    return SourcesOut(
        llm=LlmProviderStatus(
            configured=llm_key_set,
        ),
    )


@router.put("/sources", response_model=SourcesUpdateResponse)
async def update_sources(body: SourcesUpdate) -> SourcesUpdateResponse:
    """Placeholder: sources are configured via .env file — this route returns guidance."""
    del body  # validated but not persisted; sources live in .env
    return SourcesUpdateResponse(
        message=(
            "API keys must be set in the .env file at the project root. "
            "Edit your LLM provider key "
            "(LLM_API_KEY / OPENAI_API_KEY / ANTHROPIC_API_KEY) then restart the server."
        ),
        env_file=".env",
    )


_PROBE_TIMEOUT_S = 45.0


async def _probe_generation() -> ProbeResult:
    from backend.llm import usage
    from backend.llm.factory import make_llm_client

    t0 = time.monotonic()
    try:
        client = make_llm_client()
        with usage.purpose("connection test"):
            reply = await asyncio.wait_for(
                client.generate_text("Reply with the single word: OK"),
                timeout=_PROBE_TIMEOUT_S,
            )
        dt = int((time.monotonic() - t0) * 1000)
        return ProbeResult(
            ok=bool(reply.strip()),
            latency_ms=dt,
            detail=f"model responded ({len(reply.strip())} chars)",
        )
    except asyncio.TimeoutError:
        return ProbeResult(
            ok=False,
            error=(
                f"No response within {int(_PROBE_TIMEOUT_S)}s. If this is a local "
                "reasoning model, set LLM_DISABLE_THINKING=true or raise "
                "LLM_TIMEOUT_SECONDS."
            ),
        )
    except Exception as exc:  # noqa: BLE001
        return ProbeResult(ok=False, error=str(exc)[:300])


@router.post("/test-connection", response_model=TestConnectionResponse)
async def test_connection() -> TestConnectionResponse:
    """Live-probe the configured generation endpoint.

    Unlike ``/status`` (which only checks that a key/base_url is *present*),
    this actually calls the endpoint, so a wrong base_url or a too-slow model
    surfaces at setup instead of failing silently mid-run.
    """
    return TestConnectionResponse(generation=await _probe_generation())


def _parse_model_ids(data: Any) -> list[str]:
    """Pull model ids from an OpenAI- *or* Ollama-shaped /models payload."""
    ids: list[str] = []
    if isinstance(data, dict):
        entries = data.get("data") or data.get("models") or []
        if isinstance(entries, list):
            for e in entries:
                if isinstance(e, dict):
                    val = e.get("id") or e.get("model") or e.get("name")
                    if val:
                        ids.append(str(val))
                elif isinstance(e, str):
                    ids.append(e)
    # de-dup preserving order
    seen: set[str] = set()
    return [i for i in ids if not (i in seen or seen.add(i))]


@router.get("/models", response_model=ModelListResponse)
async def list_models(
    role: Literal["llm"] = "llm",  # noqa: ARG001 - the only role left
) -> ModelListResponse:
    """List model ids the configured endpoint advertises at ``/models``.

    Without ``LLM_BASE_URL``, the server of the form model is asked; its address is not returned.

    Lets the setup UI prefill the model field for a local/self-hosted server
    instead of the user having to know the exact served id. Only meaningful
    when a base_url is set (hosted OpenAI uses fixed, well-known model names).
    """
    base = settings.LLM_BASE_URL or ""
    key = settings.LLM_API_KEY.get_secret_value() or settings.OPENAI_API_KEY.get_secret_value()

    if not base.strip():
        from backend.api.form_model import served
        from backend.applier.harness.form_config import load_form_config

        form = await load_form_config()
        if form.url.strip():
            models, error = await served(form.url, form.plain_http_ok)
            return ModelListResponse(base_url=None, models=models, error=error)
        return ModelListResponse(
            base_url=None, models=[], error="No model server address is configured."
        )

    url = base.rstrip("/") + "/models"
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(url, headers=headers)
        if resp.status_code != 200:
            return ModelListResponse(
                base_url=base, models=[], error=f"{url} returned HTTP {resp.status_code}"
            )
        return ModelListResponse(base_url=base, models=_parse_model_ids(resp.json()))
    except Exception as exc:  # noqa: BLE001
        return ModelListResponse(base_url=base, models=[], error=str(exc)[:300])


@router.get("/status", response_model=SetupStatus)
async def get_setup_status(db: DBSession):
    """Return setup completeness flags."""
    llm_key_set = settings.llm_configured()
    tectonic_name = "tectonic.exe" if platform.system() == "Windows" else "tectonic"
    tectonic_found = (PROJECT_ROOT / "bin" / tectonic_name).exists() or shutil.which(
        "tectonic"
    ) is not None

    # Check if user has uploaded a base CV
    stmt = select(UserProfile).where(UserProfile.id == 1)
    result = await db.execute(stmt)
    profile = result.scalar_one_or_none()

    base_cv_uploaded = False
    if profile and profile.base_cv_path:
        cv_p = Path(profile.base_cv_path)
        resolved = cv_p if cv_p.is_absolute() else DATA_DIR / cv_p
        base_cv_uploaded = resolved.exists()

    if not base_cv_uploaded:
        templates_dir = DATA_DIR / "templates"
        base_cv_uploaded = any(templates_dir.glob("*.tex"))

    setup_complete = llm_key_set and base_cv_uploaded

    return SetupStatus(
        llm_key_set=llm_key_set,
        tectonic_found=bool(tectonic_found),
        base_cv_uploaded=base_cv_uploaded,
        setup_complete=setup_complete,
        auto_submit_enabled=await autopilot.may_press_send(db),
    )


_ALLOWED_CV_EXTENSIONS = {".tex", ".cls", ".pdf", ".docx"}
_CONVERTIBLE_CV_EXTENSIONS = {".pdf", ".docx"}
_MAX_CV_SIZE_BYTES = 5 * 1024 * 1024  # 5 MB (PDFs are larger than .tex)


def _load_cv_template() -> str:
    """Return the bundled LaTeX CV template used as the conversion target."""
    for candidate in (
        DATA_DIR / "templates" / "example_cv.tex",
        PROJECT_ROOT / "scripts" / "defaults" / "templates" / "example_cv.tex",
    ):
        if candidate.exists():
            return candidate.read_text(encoding="utf-8")
    raise HTTPException(status_code=500, detail="Bundled CV template not found.")


async def _compile_check(tex: str, templates_dir: Path) -> None:
    """Compile *tex* in a temp dir (with support files) to validate it; raise on failure."""
    import tempfile

    from backend.latex.compiler import LaTeXCompilationError, LaTeXCompiler
    from backend.latex.support_files import copy_support_files

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        (tmp_dir / "cv.tex").write_text(tex, encoding="utf-8")
        if templates_dir.is_dir():
            copy_support_files(templates_dir, tmp_dir)
        try:
            await LaTeXCompiler().compile(tmp_dir / "cv.tex", tmp_dir / "out")
        except LaTeXCompilationError as exc:
            raise HTTPException(
                status_code=422,
                detail=(
                    "The CV was converted to LaTeX but failed to compile. Try a "
                    "simpler source PDF/DOCX or upload a .tex CV directly."
                ),
            ) from exc


def _sanitize_cv_filename(raw_filename: str) -> str:
    """Slug a user-supplied filename, preserving extension.

    Raises ValueError if the name contains path-traversal sequences before
    or after slugging, or if the slugged stem is empty.
    """
    # Defence layer 1: reject any input containing '..' or a directory separator
    if ".." in raw_filename or "/" in raw_filename or "\\" in raw_filename:
        raise ValueError("Path traversal detected in filename")

    p = Path(raw_filename)
    stem = p.stem
    suffix = p.suffix.lower()  # normalise extension case

    # Slug the stem: replace anything that is not alphanumeric / . / - / _
    slug = re.sub(r"[^a-zA-Z0-9._\-]", "_", stem)
    if not slug.replace("_", ""):
        # stem is all underscores (was all special chars) — reject
        raise ValueError("Filename is empty after sanitisation")

    return slug + suffix


@router.post("/profile/cv-upload", response_model=CvUploadResponse)
async def upload_cv(db: DBSession, file: UploadFile = File(...)) -> CvUploadResponse:
    """Accept a CV upload, persist it, and update UserProfile.base_cv_path.

    Accepts a ready-to-use ``.tex``/``.cls`` CV, or a ``.pdf``/``.docx`` which
    is text-extracted and converted into the bundled LaTeX template via the
    configured LLM (then compile-validated) so non-LaTeX users can onboard.
    """
    raw_filename = file.filename or ""

    # --- Path-traversal guard (pre-slug) ---
    if ".." in raw_filename or "/" in raw_filename or "\\" in raw_filename:
        raise HTTPException(status_code=400, detail="Filename contains path-traversal sequences.")

    # --- Extension check ---
    ext = Path(raw_filename).suffix.lower()
    if ext not in _ALLOWED_CV_EXTENSIONS:
        raise HTTPException(
            status_code=415,
            detail=f"Unsupported file type '{ext}'. Allowed: {', '.join(sorted(_ALLOWED_CV_EXTENSIONS))}",
        )

    # --- Read bytes (check size AFTER reading — file.size can be None) ---
    data = await file.read()
    if len(data) > _MAX_CV_SIZE_BYTES:
        raise HTTPException(
            status_code=413,
            detail=(
                f"File too large ({len(data)} bytes). Maximum allowed size is "
                f"{_MAX_CV_SIZE_BYTES} bytes ({_MAX_CV_SIZE_BYTES // (1024 * 1024)} MB)."
            ),
        )

    # --- Sanitise filename ---
    try:
        safe_name = _sanitize_cv_filename(raw_filename)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    templates_dir = DATA_DIR / "templates"
    templates_dir.mkdir(parents=True, exist_ok=True)

    # --- PDF/DOCX → convert to LaTeX via the configured LLM ---
    if ext in _CONVERTIBLE_CV_EXTENSIONS:
        if not settings.llm_configured():
            raise HTTPException(
                status_code=400,
                detail=(
                    "Converting a PDF/DOCX CV requires a configured LLM. Set up a "
                    "provider in Settings, or upload a .tex CV directly."
                ),
            )
        from backend.latex.cv_import import (
            CVImportError,
            convert_to_latex,
            extract_text,
        )
        from backend.llm.factory import make_llm_client

        try:
            cv_text = extract_text(data, ext)
            tex = await convert_to_latex(cv_text, _load_cv_template(), make_llm_client())
        except CVImportError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        await _compile_check(tex, templates_dir)
        data = tex.encode("utf-8")
        safe_name = Path(safe_name).stem + ".tex"  # persist the converted LaTeX

    # --- Write to data/templates/ ---
    dest = templates_dir / safe_name

    # Defence layer 2: verify resolved path is a descendant of templates_dir
    try:
        dest.resolve().relative_to(templates_dir.resolve())
    except ValueError:
        raise HTTPException(status_code=400, detail="Resolved path escapes templates directory.")

    relative_path = str(dest.relative_to(DATA_DIR))
    if ext == ".cls":
        # A class file supports a CV; it is not the CV.
        dest.write_bytes(data)
        return CvUploadResponse(path=relative_path, filename=safe_name, size_bytes=len(data))

    # --- Atomic write: write to a .tmp file first; rename only after DB commit ---
    dest_tmp = dest.with_suffix(dest.suffix + ".tmp")
    dest_tmp.write_bytes(data)

    # --- Update UserProfile.base_cv_path (relative to data_dir) ---
    stmt = select(UserProfile).where(UserProfile.id == 1)
    result = await db.execute(stmt)
    profile = result.scalar_one_or_none()

    if profile is None:
        profile = UserProfile(
            id=1,
            full_name="",
            email="",
            base_cv_path=relative_path,
        )
        db.add(profile)
    else:
        profile.base_cv_path = relative_path
        profile.updated_at = utc_now()

    try:
        await db.commit()
    except Exception:
        dest_tmp.unlink(missing_ok=True)
        raise
    else:
        dest_tmp.rename(dest)

    await _rescore(db)
    logger.info("CV uploaded: path=%s size=%d", dest, len(data))

    return CvUploadResponse(
        path=relative_path,
        filename=safe_name,
        size_bytes=len(data),
    )


# ─── Helpers ──────────────────────────────────────────────────────────────────


def _mask_email(email: str) -> str:
    parts = email.split("@")
    if len(parts) == 2 and len(parts[0]) >= 2:
        return parts[0][:2] + "***@" + parts[1]
    return "***"


def _has_session(site: str) -> bool:
    base = DATA_DIR
    new_path = base / "browser_profiles" / site / "state.json"
    old_path = base / "browser_sessions" / f"{site}_state.json"
    return new_path.exists() or old_path.exists()


# ─── Pydantic schemas for new routes ──────────────────────────────────────────


class SiteOut(BaseModel):
    name: str
    display_name: str
    type: str
    requires_login: bool
    base_url: str
    enabled: bool
    has_session: bool


class SiteToggle(BaseModel):
    enabled: bool


class CredentialOut(BaseModel):
    site_name: str
    display_name: str
    masked_email: Optional[str]
    has_session: bool


class CredentialUpdate(BaseModel):
    email: str
    password: str


class CustomSiteOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    display_name: Optional[str]
    url: Optional[str]
    enabled: bool


class CustomSiteCreate(BaseModel):
    name: str
    url: str
    display_name: Optional[str] = None


# ─── Sites routes ─────────────────────────────────────────────────────────────


class JobSitePasswordUpdate(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)
    password: SecretStr

    @field_validator("password")
    @classmethod
    def valid_length(cls, value: SecretStr) -> SecretStr:
        if len(value) != 0 and not 8 <= len(value) <= 128:
            raise ValueError("Password must be empty or contain 8–128 characters")
        return value


class JobSitePasswordStatus(BaseModel):
    set: bool
    source: Literal["app", "env"] | None


class _PasswordRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def redacted(request: Request) -> Response:
            try:
                return await handler(request)
            except RequestValidationError:
                # FastAPI otherwise includes raw input (even malformed JSON or
                # a wrong body shape). Keep this local to the password routes.
                return JSONResponse(status_code=422, content={
                    "detail": "Provide a password of 8–128 characters, or an empty string to clear it."
                })
            except HTTPException:
                raise
            except Exception:
                logger.error("Job-site password operation failed")
                return JSONResponse(status_code=500, content={"detail": "Job-site password operation failed"})

        return redacted


_password_router = APIRouter(route_class=_PasswordRoute)


@_password_router.get("/job-site-password", response_model=JobSitePasswordStatus)
async def get_job_site_password_status(db: DBSession) -> JobSitePasswordStatus:
    profile = await db.get(UserProfile, 1)
    if profile is not None and profile.encrypted_job_site_password:
        return JobSitePasswordStatus(set=True, source="app")
    if settings.JOB_SITE_PASSWORD.get_secret_value():
        return JobSitePasswordStatus(set=True, source="env")
    return JobSitePasswordStatus(set=False, source=None)


@_password_router.put("/job-site-password", response_model=JobSitePasswordStatus)
async def update_job_site_password(body: JobSitePasswordUpdate, db: DBSession) -> JobSitePasswordStatus:
    await accounts.set_job_site_password(body.password.get_secret_value())
    return await get_job_site_password_status(db)


@_password_router.post("/job-site-password/generate", response_model=JobSitePasswordStatus)
async def generate_job_site_password(db: DBSession) -> JobSitePasswordStatus:
    """Create a strong password when none is set. It is stored encrypted and never returned."""
    if not await accounts.generate_job_site_password():
        raise HTTPException(status_code=409, detail="A job-site password is already set")
    return await get_job_site_password_status(db)


router.include_router(_password_router)


@router.get("/job-site-accounts", response_model=list[accounts.AccountRow])
async def get_job_site_accounts() -> list[accounts.AccountRow]:
    return await accounts.list_accounts()


@router.delete("/job-site-accounts/{key}", status_code=204)
async def delete_job_site_account(key: str, db: DBSession) -> Response:
    row = (await db.execute(select(SiteCredential).where(
        SiteCredential.site_name == key, SiteCredential.method.is_not(None)
    ))).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Job-site account not found")
    await db.delete(row)
    await db.commit()
    return Response(status_code=204)


@router.get("/sites", response_model=list[SiteOut])
async def get_sites(db: DBSession):
    """Return all known job source sites with enabled state and session presence."""
    # Build a dict of DB-stored enabled states keyed by name
    stmt = select(JobSource)
    result = await db.execute(stmt)
    db_sources: dict[str, JobSource] = {row.name: row for row in result.scalars().all()}

    out = []
    for key, cfg in SITE_CONFIGS.items():
        db_row = db_sources.get(key)
        enabled = db_row.enabled if db_row is not None else True
        out.append(
            SiteOut(
                name=cfg["name"],
                display_name=cfg["display_name"],
                type=cfg["type"],
                requires_login=cfg.get("requires_login", False),
                base_url=cfg.get("base_url", ""),
                enabled=enabled,
                has_session=_has_session(key),
            )
        )
    return out


@router.put("/sites/{site_name}", response_model=SiteToggleResponse)
async def toggle_site(site_name: str, body: SiteToggle, db: DBSession) -> SiteToggleResponse:
    """Enable or disable a job source site."""
    if site_name not in SITE_CONFIGS:
        raise HTTPException(status_code=404, detail=f"Unknown site: {site_name}")

    stmt = select(JobSource).where(JobSource.name == site_name)
    result = await db.execute(stmt)
    row = result.scalar_one_or_none()

    cfg = SITE_CONFIGS[site_name]
    if row is None:
        row = JobSource(
            name=site_name,
            type=cfg["type"],
            url=cfg.get("base_url", ""),
            enabled=body.enabled,
        )
        db.add(row)
    else:
        row.enabled = body.enabled

    await db.commit()
    return SiteToggleResponse(name=site_name, enabled=body.enabled)


# ─── Credentials routes ────────────────────────────────────────────────────────


@router.get("/credentials", response_model=list[CredentialOut])
async def get_credentials(db: DBSession):
    """Return sites that require login, with masked email and session status."""
    login_sites = {k: v for k, v in SITE_CONFIGS.items() if v.get("requires_login", False)}

    stmt = select(SiteCredential)
    result = await db.execute(stmt)
    creds: dict[str, SiteCredential] = {row.site_name: row for row in result.scalars().all()}

    out = []
    for key, cfg in login_sites.items():
        cred_row = creds.get(key)
        masked = None
        if cred_row and cred_row.encrypted_email:
            try:
                from cryptography.fernet import Fernet

                cred_key = settings.CREDENTIAL_KEY.get_secret_value()
                if cred_key:
                    f = Fernet(cred_key.encode())
                    decrypted = f.decrypt(cred_row.encrypted_email.encode()).decode()
                    masked = _mask_email(decrypted)
                else:
                    masked = "***@***"
            except Exception:
                logger.warning("Credential decryption failed for site=%s", key)
                masked = "***@***"
        out.append(
            CredentialOut(
                site_name=key,
                display_name=cfg["display_name"],
                masked_email=masked,
                has_session=_has_session(key),
            )
        )
    return out


@router.put("/credentials/{site_name}", response_model=CredentialSaveResponse)
async def save_credential(
    site_name: str, body: CredentialUpdate, db: DBSession
) -> CredentialSaveResponse:
    """Gone: site passwords are no longer stored. Log in by hand in the JobPilot browser.

    ponytail: the encrypted_* columns stay until a migration drops them.
    """
    raise HTTPException(
        status_code=410,
        detail="Site passwords are no longer stored. Open the JobPilot browser "
        "(Settings → Search → Sites) and log in there once.",
    )


@router.delete("/credentials/{site_name}/session", response_model=SessionClearResponse)
async def clear_session(site_name: str) -> SessionClearResponse:
    """Delete the browser session files for a site."""
    if site_name not in SITE_CONFIGS:
        raise HTTPException(status_code=404, detail=f"Unknown site: {site_name}")

    base = Path(settings.jobpilot_data_dir)
    profile_dir = base / "browser_profiles" / site_name
    old_path = base / "browser_sessions" / f"{site_name}_state.json"

    cleared = False
    if profile_dir.exists():
        shutil.rmtree(profile_dir)
        cleared = True
    if old_path.exists():
        old_path.unlink()
        cleared = True

    return SessionClearResponse(cleared=cleared)


# ─── Custom sites routes ───────────────────────────────────────────────────────


@router.get("/custom-sites", response_model=list[CustomSiteOut])
async def get_custom_sites(db: DBSession):
    """Return custom website job source entries from the DB."""
    stmt = select(JobSource).where(JobSource.type.in_(["lab_url", "custom"]))
    result = await db.execute(stmt)
    rows = result.scalars().all()
    out: list[CustomSiteOut] = []
    for row in rows:
        cfg = row.config if isinstance(row.config, dict) else {}
        display_name = cfg.get("display_name") or row.name
        out.append(
            CustomSiteOut(
                id=row.id,
                name=row.name,
                display_name=display_name,
                url=row.url,
                enabled=row.enabled,
            )
        )
    return out


@router.post("/custom-sites", response_model=CustomSiteOut)
async def add_custom_site(body: CustomSiteCreate, db: DBSession):
    """Add a custom website job source."""
    clean_url = sanitize_url(body.url)
    if not clean_url:
        raise HTTPException(
            status_code=400,
            detail="Invalid URL: only http(s) URLs to a public host are allowed.",
        )
    row = JobSource(
        name=body.name,
        type="lab_url",
        url=clean_url,
        config={"display_name": body.display_name or body.name},
        enabled=True,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return CustomSiteOut(
        id=row.id,
        name=row.name,
        display_name=body.display_name or body.name,
        url=row.url,
        enabled=row.enabled,
    )


@router.delete("/custom-sites/{site_id}", response_model=CustomSiteDeleteResponse)
async def delete_custom_site(site_id: int, db: DBSession) -> CustomSiteDeleteResponse:
    """Delete a custom site by ID."""
    stmt = select(JobSource).where(
        JobSource.id == site_id, JobSource.type.in_(["lab_url", "custom"])
    )
    result = await db.execute(stmt)
    row = result.scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Custom site not found")
    await db.delete(row)
    await db.commit()
    return CustomSiteDeleteResponse(deleted=site_id)
