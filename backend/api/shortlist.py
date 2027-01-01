"""Expose criteria and owner labels so missed wanted jobs remain visible."""

from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator
from sqlalchemy import select

from backend.api.deps import DBSession
from backend.models.job import Job, JobMatch
from backend.models.user import SearchSettings
from backend.utils.time import naive_utc_now

router = APIRouter(prefix="/api/shortlist", tags=["shortlist"], redirect_slashes=False)
Criterion = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]


class CriteriaIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    contracts: list[Criterion] = Field(default_factory=list, max_length=30)
    levels: list[Criterion] = Field(default_factory=list, max_length=30)
    technician_ok: bool | None = None
    regions: list[Criterion] = Field(default_factory=list, max_length=30)
    salary_floor: int | None = Field(default=None, ge=0)

    @field_validator("contracts", "levels", "regions")
    @classmethod
    def unique(cls, value: list[str]) -> list[str]:
        return list(dict.fromkeys(value))


class CriteriaOut(BaseModel):
    criteria: dict[str, Any] | None


class LabelIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: Literal["want", "reject"] | None


class LabelOut(BaseModel):
    id: int
    owner_label: Literal["want", "reject"] | None


class SampleItem(BaseModel):
    id: int
    job_id: int
    title: str
    company: str
    location: str | None
    url: str
    score: float
    triage: str
    triage_reason: str | None
    triage_quote: str | None
    triage_missing: list[str] | None
    owner_label: str | None


class SampleOut(BaseModel):
    items: list[SampleItem]


class ReportOut(BaseModel):
    wanted_but_skipped: int
    unwanted_but_kept: int
    wanted_labelled: int
    skips_may_hide: bool


@router.get("/criteria", response_model=CriteriaOut)
async def get_criteria(db: DBSession) -> CriteriaOut:
    row = await db.get(SearchSettings, 1)
    return CriteriaOut(criteria=row.criteria if row else None)


@router.put("/criteria", response_model=CriteriaOut)
async def put_criteria(body: CriteriaIn, db: DBSession) -> CriteriaOut:
    row = await db.get(SearchSettings, 1)
    if row is None:
        row = SearchSettings(
            id=1, keywords={"include": []}, remote_only=False, daily_limit=10,
            min_match_score=30.0, cv_modification_sensitivity="balanced",
            cv_tailoring_enabled=True, max_results_per_source=20,
        )
        db.add(row)
    row.criteria = {**body.model_dump(), "confirmed_at": naive_utc_now().isoformat()}
    await db.commit()
    return CriteriaOut(criteria=row.criteria)


@router.put("/{match_id}/label", response_model=LabelOut)
async def put_label(match_id: int, body: LabelIn, db: DBSession) -> LabelOut:
    match = await db.get(JobMatch, match_id)
    if match is None:
        raise HTTPException(status_code=404, detail="Match not found")
    match.owner_label = body.label
    await db.commit()
    return LabelOut(id=match.id, owner_label=body.label)


@router.get("/sample", response_model=SampleOut)
async def get_sample(db: DBSession) -> SampleOut:
    query = (select(JobMatch, Job).join(Job, Job.id == JobMatch.job_id)
             .where(JobMatch.status == "new"))
    kept = (await db.execute(query.where(JobMatch.triage.in_(["apply", "maybe"]))
                             .order_by(JobMatch.score.desc(), JobMatch.id.desc()))).all()
    skipped = (await db.execute(query.where(JobMatch.triage == "skip")
                                .order_by(JobMatch.score.desc(), JobMatch.id.desc())
                                .limit(20))).all()
    return SampleOut(items=[SampleItem(
        id=match.id, job_id=job.id, title=job.title, company=job.company,
        location=job.location, url=job.url, score=match.score, triage=match.triage,
        triage_reason=match.triage_reason, triage_quote=match.triage_quote,
        triage_missing=match.triage_missing, owner_label=match.owner_label,
    ) for match, job in [*kept, *skipped]])


@router.get("/report", response_model=ReportOut)
async def get_report(db: DBSession) -> ReportOut:
    rows = (await db.execute(select(JobMatch.owner_label, JobMatch.triage).where(
        JobMatch.owner_label.is_not(None), JobMatch.triage.in_(["apply", "maybe", "skip"])
    ))).all()
    wanted = sum(label == "want" for label, _ in rows)
    missed = sum(label == "want" and triage == "skip" for label, triage in rows)
    unwanted = sum(label == "reject" and triage in ("apply", "maybe") for label, triage in rows)
    return ReportOut(wanted_but_skipped=missed, unwanted_but_kept=unwanted,
                     wanted_labelled=wanted, skips_may_hide=wanted >= 15 and missed == 0)
