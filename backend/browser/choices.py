"""The owner's remembered choices: the Chrome profile, the sites JobPilot may use, the phone page.

``./jobpilot start`` and Settings write them to one file in the data folder; .env is never
written. A remembered choice replaces the value from .env, and the last choice wins.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import tempfile
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, cast

from pydantic import (
    AfterValidator,
    BaseModel,
    StrictBool,
    ValidationError,
    ValidationInfo,
    ValidatorFunctionWrapHandler,
    field_validator,
)

from backend.config import settings

logger = logging.getLogger(__name__)

MARKER = ".jobpilot-profile"  # in every profile that JobPilot started
SITES = ("linkedin", "indeed", "wttj")
NaiveUTC = Annotated[datetime, AfterValidator(
    lambda at: at.astimezone(UTC).replace(tzinfo=None) if at.tzinfo else at)]
EVERYDAY_PROFILE = (
    "This is an everyday Chrome or Chromium profile (or a folder in or above one). "
    "Choose a folder that only JobPilot uses."
)
_LINUX = (
    "google-chrome", "google-chrome-beta", "google-chrome-unstable", "google-chrome-for-testing",
    "chromium", "BraveSoftware/Brave-Browser", "microsoft-edge", "vivaldi", "opera",
)
_MAC = (
    "Google/Chrome", "Google/Chrome Beta", "Google/Chrome Dev", "Google/Chrome Canary", "Chromium",
    "BraveSoftware/Brave-Browser", "Microsoft Edge", "Vivaldi", "com.operasoftware.Opera",
)


class _Kept(BaseModel):
    """A part of the file. A value that does not fit counts as not chosen: the owner can edit
    the file, and an older version wrote it."""

    @field_validator("*", mode="wrap")
    @classmethod
    def _or_not_chosen(
        cls, value: object, read: ValidatorFunctionWrapHandler, info: ValidationInfo
    ) -> object:
        try:
            return read(value)
        except ValidationError:
            return cls.model_fields[str(info.field_name)].get_default(call_default_factory=True)


class FormTest(BaseModel):
    """The last test of a model server, when it failed."""

    url: str
    model: str
    error: str


class Phone(_Kept):
    on: StrictBool = False
    address: str = ""  # what its links start with


class Mailbox(_Kept):
    """Reading employers' replies in the JobPilot Chrome: the switch, and how the reader got on.
    Times are naive UTC."""

    on: StrictBool = False
    last_attempt: NaiveUTC | None = None
    last_read: NaiveUTC | None = None
    problem: str = ""
    other_mailbox: StrictBool = False


class Choices(_Kept):
    sites: list[object] | None = None
    paused: list[object] = []
    failed_form_test: FormTest | None = None
    phone_handover: Phone = Phone()
    mailbox_tracking: Mailbox = Mailbox()
    chrome_profile: str | None = None

    @field_validator("sites", mode="before")
    @classmethod
    def _damaged_is_none(cls, value: object) -> object:
        return cast(object, value) if value is None or isinstance(value, list) else []


def _file() -> Path:
    return Path(settings.jobpilot_data_dir).resolve() / "choices.json"


def _read() -> dict[str, Any] | None:
    """None when the file is there and cannot be read."""
    try:
        value = json.loads(_file().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        return None
    return cast(dict[str, Any], value) if isinstance(value, dict) else None


def _choices() -> Choices:
    remembered = _read()
    if remembered is None:
        logger.warning("%s cannot be read: no site is used in the owner's session, and a chosen "
                       "Chrome profile is not known", _file())
        return Choices(sites=[])
    return Choices.model_validate(remembered)


def _write(**changes: object) -> None:
    path = _file()
    path.parent.mkdir(parents=True, exist_ok=True)
    # Settings and the launcher can write at the same time: a file of its own for each.
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=".choices-")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            remembered = _read()
            if remembered is None:
                shutil.copy2(path, path.with_suffix(".old.json"))
                remembered = dict[str, object](sites=[])
            out.write(json.dumps(remembered | changes, indent=2) + "\n")
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def signed_in_sites() -> tuple[str, ...]:
    """The sites JobPilot may open in the owner's session: the one rule for every caller."""
    chosen = _choices().sites
    return tuple(site for site in SITES
                 if site in (settings.SIGNED_IN_SITES if chosen is None else chosen))


def parse_sites(text: str) -> tuple[str, ...]:
    """The value of ``--sites``: names, ``all`` or ``none``."""
    names = {name.strip().lower() for name in text.split(",") if name.strip()}
    if names in ({"all"}, {"none"}):
        return SITES if names == {"all"} else ()
    if not names or names - set(SITES):
        raise ValueError("--sites accepts linkedin, indeed and wttj (comma separated), all or none")
    return tuple(site for site in SITES if site in names)


def remember_sites(sites: Iterable[str]) -> None:
    sites = set(sites)
    _write(sites=[site for site in SITES if site in sites])


def paused_sites() -> set[str]:
    """Sites whose session was found gone, so that the owner is told only once."""
    paused = _choices().paused
    return {site for site in SITES if site in paused}


def remember_paused(sites: Iterable[str]) -> None:
    _write(paused=sorted(sites))


def failed_form_test(url: str, model: str) -> str | None:
    """Why the last test of this server and model failed, kept across restarts."""
    test = _choices().failed_form_test
    return test.error if test and (test.url, test.model) == (url, model) else None


def remember_form_test(url: str, model: str, error: str | None) -> None:
    if error or failed_form_test(url, model):
        _write(failed_form_test={"url": url, "model": model, "error": error} if error else None)


def phone_handover() -> tuple[bool, str]:
    """Whether the owner switched the phone page on, and the address its links start with."""
    phone = _choices().phone_handover
    return phone.on, phone.address


def remember_phone_handover(on: bool, address: str) -> None:
    _write(phone_handover={"on": on, "address": address})


def mailbox_tracking() -> Mailbox:
    return _choices().mailbox_tracking


def remember_mailbox_tracking(**changes: bool | str | datetime) -> None:
    changed = mailbox_tracking().model_copy(update=changes)
    _write(mailbox_tracking=changed.model_dump(mode="json"))


def chrome_profile() -> Path | None:
    chosen = _choices().chrome_profile
    return Path(chosen) if chosen else None


def _everyday_profiles() -> list[Path]:
    home = Path.home()
    config = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config")
    mac = home / "Library/Application Support"
    flatpak = home / ".var/app"
    found = [base / name for base in {config, home / ".config"} for name in _LINUX]
    found += [mac / name for name in _MAC]
    found += [
        home / "snap/chromium/common/chromium",
        flatpak / "com.google.Chrome/config/google-chrome",
        flatpak / "org.chromium.Chromium/config/chromium",
    ]
    found += [Path(os.environ[name]) for name in ("CHROME_USER_DATA_DIR", "CHROME_CONFIG_HOME")
              if os.environ.get(name)]
    return [path.resolve() for path in found]


def is_everyday_profile(path: Path | str) -> bool:
    """Whether *path* leads to, into or above a profile the owner browses with."""
    path = Path(path).resolve()

    def same(one: Path, other: Path) -> bool:
        try:  # Also true for another spelling or a bind mount of the same folder.
            return one == other or one.samefile(other)
        except OSError:
            return False

    return any(
        any(same(folder, everyday) for folder in (path, *path.parents))
        or any(same(folder, path) for folder in everyday.parents)
        for everyday in _everyday_profiles()
    )


def check_profile(path: Path | str) -> Path:
    """The folder to use as JobPilot's Chrome profile, or ValueError with the reason."""
    if not str(path).strip():
        raise ValueError("--chrome-profile needs a folder.")
    path = Path(path).expanduser().resolve()
    if is_everyday_profile(path):
        raise ValueError(f"{path}: {EVERYDAY_PROFILE}")
    if any((folder / "Local State").is_file() for folder in path.parents):
        raise ValueError(f"{path} is inside another Chrome profile. Choose a folder of its own.")
    if path.exists():
        if not path.is_dir():
            raise ValueError(f"{path} is not a folder.")
        if not os.access(path, os.W_OK | os.X_OK) or path.stat().st_uid != os.getuid():
            raise ValueError(f"{path} is not a folder of yours that JobPilot can write in.")
        # A Chrome profile alone is no proof: it may be one the owner browses with.
        default = _file().parent / "jobpilot-chrome"
        if path != default and any(path.iterdir()) and not (path / MARKER).is_file():
            raise ValueError(f"{path} holds other files or another Chrome profile. Choose an "
                             "empty or a new folder.")
    elif not (parent := next(p for p in path.parents if p.exists())).is_dir() or not os.access(
        parent, os.W_OK | os.X_OK
    ):
        raise ValueError(f"{path} cannot be created.")
    return path


def remember_profile(path: Path) -> None:
    _write(chrome_profile=str(path))
