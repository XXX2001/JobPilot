"""Settings → Autopilot: the owner's confirmation, its options, the active hours and Pause."""

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, StringConstraints
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.answers import PrivateValidationRoute
from backend.api.deps import DBSession
from backend.applier import autopilot
from backend.applier.daily_limit import resolve_daily_limit
from backend.config import settings
from backend.models import AutopilotSetting, SearchPlanItem
from backend.utils.time import naive_utc_now

router = APIRouter(
    prefix="/api/autopilot",
    tags=["autopilot"],
    redirect_slashes=False,
    route_class=PrivateValidationRoute,
)
Clock = Annotated[str, StringConstraints(pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")]


class AutopilotInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool
    #: What happens while enabled is false. Not given: as it was.
    stage: Literal["off", "find", "prepare"] | None = None
    accept_terms: bool = False
    auto_pick: bool = False
    send_written: bool = False
    site_profile: bool = False
    declare_notices: bool = False
    verify_forms: bool = False
    active_from: Clock | None = None
    active_until: Clock | None = None
    #: The owner has read what each newly switched-on part does.
    confirm: bool = False


class PauseInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    paused: bool


class AutopilotOut(BaseModel):
    on: bool  # JobPilot sends without a review now
    stage: Literal["off", "find", "prepare", "send"]
    source: Literal["off", "settings", "run"]  # "run": started with --autopilot
    #: Which named level the saved options make: off, careful, full, or a custom mix.
    level: Literal["off", "careful", "full", "custom"]
    chosen: bool  # a level was saved
    paused: bool
    accept_terms: bool
    auto_pick: bool
    send_written: bool
    site_profile: bool
    declare_notices: bool
    verify_forms: bool
    active_from: str
    active_until: str
    confirmed_at: datetime | None
    daily_limit: int
    confirmation: dict[str, list[str]]  # what each part does, to show before the owner confirms
    #: Jobs left for autopilot to pick, and jobs in "Maybe", which it picks after those.
    apply_first: int = 0
    maybe: int = 0
    #: While it is on and outside its active hours: when it starts forms again (UTC).
    opens_at: datetime | None = None


async def _row(db: AsyncSession) -> AutopilotSetting:
    row = await db.get(AutopilotSetting, 1)
    if row is None:
        row = AutopilotSetting(id=1)
        db.add(row)
        await db.flush()
    return row


async def _output(db: AsyncSession) -> AutopilotOut:
    state = await autopilot.load(db)
    row = await db.get(AutopilotSetting, 1)
    apply_first, maybe = await autopilot.left_to_pick(db) if state.picks else (0, 0)
    return AutopilotOut(
        apply_first=apply_first, maybe=maybe,
        on=state.on, stage=state.stage, source=state.source, level=state.level,
        chosen=state.chosen, paused=state.paused,
        **{name: getattr(state, name) for name in autopilot.OPTIONS},
        active_from=state.active_from, active_until=state.active_until,
        confirmed_at=row.confirmed_at if row else None,
        daily_limit=await resolve_daily_limit(db), confirmation=autopilot.CONFIRMATION,
        opens_at=autopilot.opens_at(state, naive_utc_now()) if state.works else None,
    )


@router.get("")
async def get_autopilot(db: DBSession) -> AutopilotOut:
    return await _output(db)


def _minutes(clock: str) -> int:
    return int(clock[:2]) * 60 + int(clock[3:])


def _switched_on(body: AutopilotInput, row: AutopilotSetting) -> bool:
    return any(getattr(body, name) and not getattr(row, name)
               for name in ("enabled", *autopilot.OPTIONS))


def _ends_this_run(body: AutopilotInput, row: AutopilotSetting, hours: tuple[str, str]) -> bool:
    """This run was started with autopilot: "off" must still stop it. Saving an option of the
    run also says enabled=false, and does not mean that."""
    return not body.enabled and settings.jobpilot_autopilot and (
        body.stage == "off" or hours == (row.active_from, row.active_until)
        and all(getattr(body, name) == getattr(row, name) for name in autopilot.OPTIONS))


async def _enter(
    db: AsyncSession, row: AutopilotSetting, stage: Literal["off", "find", "prepare"]
) -> None:
    row.stage, row.stage_since = stage, naive_utc_now()
    if stage == "off":
        await db.execute(
            update(SearchPlanItem).where(SearchPlanItem.pending).values(pending=False))


@router.put("")
async def put_autopilot(body: AutopilotInput, db: DBSession) -> AutopilotOut:
    """Save the switch and its options. Whatever allows more than before needs ``confirm``."""
    before = (await autopilot.load(db)).stage
    stage = None if body.enabled else body.stage
    if stage not in (None, "off") and settings.jobpilot_autopilot:
        raise HTTPException(
            422, "This run was started with --autopilot. Switch it off, or start JobPilot "
            "without it.")
    row = await _row(db)
    starts = stage == "prepare" and before not in ("prepare", "send")
    more = starts or _switched_on(body, row)
    if more and not body.confirm:
        raise HTTPException(422, "Read and confirm what this lets JobPilot do.")
    hours = body.active_from or row.active_from, body.active_until or row.active_until
    if _minutes(hours[1]) - _minutes(hours[0]) < 60:
        raise HTTPException(422, "The active hours must end at least one hour after they begin.")
    if body.enabled and body.stage is not None:
        row.stage = "find"  # Sending goes with the daily search. Down from it, this is left.
    elif stage is not None and (stage != before or row.stage is None):
        await _enter(db, row, stage)
    if starts or body.enabled and not row.enabled:
        row.paused = False
    elif _ends_this_run(body, row, hours):
        row.paused = True
    for name in ("enabled", *autopilot.OPTIONS):
        setattr(row, name, getattr(body, name))
    row.active_from, row.active_until = hours
    if more:
        row.confirmed_at = naive_utc_now()
    await db.commit()
    return await _output(db)


@router.post("/pause")
async def pause_autopilot(body: PauseInput, db: DBSession) -> AutopilotOut:
    """Stop before the next form is sent, or go on. The switch and its options stay."""
    (await _row(db)).paused = body.paused
    await db.commit()
    return await _output(db)
