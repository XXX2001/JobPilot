"""The sign-ins that older versions saved per site, and that a solved CAPTCHA still saves
(``backend/applier/captcha_handler.py``). Sites of the JobPilot Chrome have none here."""

from __future__ import annotations

from pathlib import Path

from backend.config import settings


def _files(site: str) -> tuple[Path, Path]:
    data = Path(settings.jobpilot_data_dir)
    return (data / "browser_profiles" / site / "state.json",
            data / "browser_sessions" / f"{site}_state.json")


def has_session(site: str) -> bool:
    return any(path.exists() for path in _files(site))
