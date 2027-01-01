"""Routes for the profile, the search settings, the skills and the writing model."""

from __future__ import annotations

import asyncio
import logging
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, Literal

import httpx
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.deps import DBSession
from backend.api.form_model import served
from backend.applier import autopilot
from backend.applier.harness.form_config import load_form_config
from backend.config import DATA_DIR, PROJECT_ROOT, settings
from backend.llm import factory, usage
from backend.matching.gazetteer import SKILLS_PATH, check_skill_lines
from backend.matching.matcher import skill_files
from backend.models.user import SearchSettings, UserProfile
from backend.monitor.poller import rescore_stale
from backend.utils.time import naive_utc_now, utc_now

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/settings", tags=["settings"], redirect_slashes=False)

_PROBE_TIMEOUT_S = 45.0
Lists = dict[str, Any]  # a keyword list as the page saves it: {"include": [...]}, {"items": [...]}


async def rescore(db: AsyncSession, *, force: bool = False) -> None:
    """Stored scores follow the CV and the search settings just saved. The save is committed
    already: a failure is logged, and the next startup catches up."""
    try:
        await rescore_stale(db, force=force)
    except Exception:
        logger.exception("Rescoring stored matches failed after a settings save")
        await db.rollback()


async def _save[Row: (UserProfile, SearchSettings)](
    db: AsyncSession, model: type[Row], body: BaseModel, first: dict[str, Any]
) -> Row:
    """Write the fields that the request names, also one that it sets to null. *first*: what
    the row holds when it is made now."""
    row, sent = await db.get(model, 1), body.model_dump(exclude_unset=True)
    if row is None:
        row = model(**{"id": 1, **first, **sent})
        db.add(row)
    else:
        for name, value in sent.items():
            setattr(row, name, value)
        if isinstance(row, UserProfile):
            row.updated_at = naive_utc_now()  # a later batch tailors the CVs again
    await db.commit()
    await db.refresh(row)
    return row


# ── Profile ──


class ProfileUpdate(BaseModel):
    full_name: str | None = None
    email: str | None = None
    phone: str | None = None
    location: str | None = None
    linkedin_url: str | None = None
    driver_license: str | None = None
    mobility: str | None = None
    base_cv_path: str | None = None
    base_letter_path: str | None = None
    additional_info: dict[str, Any] | None = None
    #: How written texts refer to the owner; empty means "neutral": no gendered form.
    text_voice: Literal["neutral", "feminine", "masculine"] | None = None
    #: Write in the language of the posting also when the owner's level in it is below B2.
    write_below_b2: bool | None = None


class ProfileOut(ProfileUpdate):
    model_config = ConfigDict(from_attributes=True)
    id: int = 0  # 0: nothing saved yet
    full_name: str | None = ""
    email: str | None = ""
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)


@router.get("/profile")
async def get_profile(db: DBSession) -> ProfileOut:
    profile = await db.get(UserProfile, 1)
    return ProfileOut() if profile is None else ProfileOut.model_validate(profile)


@router.put("/profile")
async def update_profile(body: ProfileUpdate, db: DBSession) -> ProfileOut:
    profile = await _save(db, UserProfile, body, {"full_name": "", "email": ""})
    out = ProfileOut.model_validate(profile)
    if "base_cv_path" in body.model_fields_set:
        await rescore(db)
    return out


# ── Search settings ──


class SearchSettingsUpdate(BaseModel):
    keywords: Lists | None = None
    excluded_keywords: Lists | None = None
    locations: Lists | None = None
    salary_min: int | None = None
    experience_min: int | None = None
    experience_max: int | None = None
    remote_only: bool | None = None
    job_types: Lists | None = None
    languages: Lists | None = None
    excluded_companies: Lists | None = None
    daily_limit: int | None = None
    min_match_score: float | None = None
    countries: Lists | None = None
    cv_modification_sensitivity: Literal["conservative", "balanced", "aggressive"] | None = None
    cv_tailoring_enabled: bool | None = None
    max_results_per_source: int | None = None
    max_job_age_days: int | None = None


class SearchSettingsOut(SearchSettingsUpdate):
    model_config = ConfigDict(from_attributes=True)
    id: int


_FIRST_SEARCH: dict[str, Any] = {
    "keywords": {"include": []},
    "remote_only": False,
    "daily_limit": 10,
    "min_match_score": 30.0,
    "cv_modification_sensitivity": "balanced",
    "cv_tailoring_enabled": True,
    "max_results_per_source": 20,
}


@router.get("/search")
async def get_search_settings(db: DBSession) -> SearchSettingsOut:
    row = await db.get(SearchSettings, 1)
    if row is None:
        raise HTTPException(404, "Search settings not found. Please complete setup first.")
    return SearchSettingsOut.model_validate(row)


@router.put("/search")
async def update_search_settings(body: SearchSettingsUpdate, db: DBSession) -> SearchSettingsOut:
    row = await _save(db, SearchSettings, body, _FIRST_SEARCH)
    out = SearchSettingsOut.model_validate(row)
    # The hard filters are not in ``score_basis``: rescore whatever the basis.
    await rescore(db, force=True)
    return out


# ── The owner's skill file ($DATA/my_skills.txt), which replaces skills read from the CV ──


class SkillsIn(BaseModel):
    my_skills: str = Field(max_length=200_000)


class SkillsOut(BaseModel):
    my_skills: str | None
    vocabulary_overridden: bool
    skill_count: int = 0
    error: str | None = None  # the file was edited by hand into a state that cannot be read


@router.get("/skills", response_model_exclude_unset=True)
async def get_skills() -> SkillsOut:
    path, vocabulary = skill_files()
    text = path.read_text(encoding="utf-8") if path.is_file() else None
    own = vocabulary != SKILLS_PATH
    try:
        count = check_skill_lines(text) if text else 0
    except ValueError as exc:
        return SkillsOut(
            my_skills=text, vocabulary_overridden=own, skill_count=0, error=str(exc)
        )
    return SkillsOut(my_skills=text, vocabulary_overridden=own, skill_count=count)


@router.put("/skills", response_model_exclude_unset=True)
async def put_skills(body: SkillsIn, db: DBSession) -> SkillsOut:
    """Replace the file and rescore. An empty text removes it: back to the CV."""
    try:
        check_skill_lines(body.my_skills)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    path, _ = skill_files()
    if body.my_skills.strip():
        path.parent.mkdir(parents=True, exist_ok=True)
        fresh = path.with_suffix(".tmp")
        fresh.write_text(body.my_skills, encoding="utf-8")
        fresh.replace(path)
    else:
        path.unlink(missing_ok=True)
    await rescore(db)
    return await get_skills()


# ── The writing model and the state of the setup ──


class SourcesOut(BaseModel):
    llm: dict[Literal["configured"], bool]


@router.get("/sources")
async def get_sources() -> SourcesOut:
    """Whether a writing model is set up. The key itself lives in .env."""
    return SourcesOut(llm={"configured": settings.writing_model_available()})


class ProbeResult(BaseModel):
    ok: bool
    latency_ms: int | None = None
    detail: str | None = None
    error: str | None = None


class TestConnectionResponse(BaseModel):
    generation: ProbeResult


@router.post("/test-connection")
async def test_connection() -> TestConnectionResponse:
    """Ask the writing model one word: a wrong address or a slow model shows at setup."""
    started = time.monotonic()
    try:
        with usage.purpose("connection test"):
            async with asyncio.timeout(_PROBE_TIMEOUT_S):
                reply = await factory.make_llm_client().generate_text(
                    "Reply with the single word: OK"
                )
    except TimeoutError:
        result = ProbeResult(
            ok=False,
            error=f"No response within {int(_PROBE_TIMEOUT_S)}s. If this is a local reasoning "
            "model, set LLM_DISABLE_THINKING=true or raise LLM_TIMEOUT_SECONDS.",
        )
    except Exception as exc:  # noqa: BLE001 - the page shows what the provider said
        result = ProbeResult(ok=False, error=str(exc)[:300])
    else:
        result = ProbeResult(
            ok=bool(reply.strip()),
            latency_ms=int((time.monotonic() - started) * 1000),
            detail=f"model responded ({len(reply.strip())} chars)",
        )
    return TestConnectionResponse(generation=result)


class ModelListResponse(BaseModel):
    base_url: str | None = None
    models: list[str] = []
    error: str | None = None


class _Model(BaseModel):
    id: str = ""
    model: str = ""
    name: str = ""


class _Models(BaseModel):
    """What a server lists: in the OpenAI form, or in the one of Ollama."""

    data: list[_Model | str] | None = None
    models: list[_Model | str] | None = None

    def names(self) -> list[str]:
        found = (
            entry if isinstance(entry, str) else entry.id or entry.model or entry.name
            for entry in self.data or self.models or [])
        return [name for name in dict.fromkeys(found) if name]


@router.get("/models")
async def list_models(
    role: Annotated[Literal["llm"], "the only role left"] = "llm",
) -> ModelListResponse:
    """The models that the configured server offers, to fill the setup page. Without
    ``LLM_BASE_URL``, the server of the form model is asked; its address is not returned."""
    base = settings.LLM_BASE_URL.strip()
    if not base:
        form = await load_form_config()
        if not form.url.strip():
            return ModelListResponse(error="No model server address is configured.")
        found = await served(form.url, form.plain_http_ok)
        return ModelListResponse(models=found.models, error=found.error)
    url = base.rstrip("/") + "/models"
    key = settings.LLM_API_KEY.get_secret_value() or settings.OPENAI_API_KEY.get_secret_value()
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            answer = await client.get(
                url, headers={"Authorization": f"Bearer {key}"} if key else {})
        answer.raise_for_status()
        return ModelListResponse(
            base_url=base, models=_Models.model_validate_json(answer.content).names()
        )
    except (httpx.HTTPError, httpx.InvalidURL, ValueError) as exc:
        return ModelListResponse(base_url=base, error=str(exc)[:300])


class SetupStatus(BaseModel):
    llm_key_set: bool
    tectonic_found: bool
    base_cv_uploaded: bool
    setup_complete: bool
    auto_submit_enabled: bool = False


@router.get("/status")
async def get_setup_status(db: DBSession) -> SetupStatus:
    tectonic = "tectonic.exe" if sys.platform == "win32" else "tectonic"
    profile = await db.get(UserProfile, 1)
    base_cv = profile.base_cv_path if profile else None
    has_cv = bool(base_cv and (DATA_DIR / Path(base_cv)).exists()) or any(
        (DATA_DIR / "templates").glob("*.tex")
    )
    has_writer = settings.writing_model_available()
    return SetupStatus(
        llm_key_set=has_writer,
        tectonic_found=(PROJECT_ROOT / "bin" / tectonic).exists()
        or shutil.which("tectonic") is not None,
        base_cv_uploaded=has_cv,
        setup_complete=has_writer and has_cv,
        auto_submit_enabled=await autopilot.may_press_send(db),
    )
