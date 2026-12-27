"""Load the owner's confirmed form model selection for each use."""

from dataclasses import dataclass
from typing import Literal, cast

from backend import database
from backend.config import settings
from backend.models.assist import FormModelSetting

Mode = Literal["off", "auto", "local", "claude"]


@dataclass(frozen=True)
class FormModelConfig:
    mode: Mode
    url: str
    model: str
    plain_http_ok: bool


async def load_form_config() -> FormModelConfig:
    """Return row 1's configuration, keeping unconfirmed selection switched off."""
    async with database.AsyncSessionLocal() as db:
        row = await db.get(FormModelSetting, 1)
        if row is None:
            return FormModelConfig(mode="off", url="", model="", plain_http_ok=False)
        mode = cast(Mode, row.mode) if row.confirmed_at is not None else "off"
        return FormModelConfig(
            mode=mode, url=row.url, model=row.model, plain_http_ok=row.plain_http_ok
        )


async def form_driver_enabled() -> bool:
    """Enable the driver for a confirmed mode or the existing decision endpoint."""
    config = await load_form_config()
    return config.mode != "off" or bool(settings.DECISION_MODEL_URL)
