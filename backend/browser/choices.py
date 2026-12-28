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
from pathlib import Path

logger = logging.getLogger(__name__)

MARKER = ".jobpilot-profile"  # in every profile that JobPilot started
SITES = ("linkedin", "indeed", "wttj")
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


def _file() -> Path:
    from backend.config import settings

    return Path(settings.jobpilot_data_dir).resolve() / "choices.json"


def _read() -> dict:
    try:
        value = json.loads(_file().read_text(encoding="utf-8"))
        if isinstance(value, dict):
            return value
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        pass
    logger.warning("%s cannot be read: no site is used in the owner's session, and a chosen "
                   "Chrome profile is not known", _file())
    return {"sites": []}


def _write(**changes) -> None:
    path = _file()
    path.parent.mkdir(parents=True, exist_ok=True)
    # Settings and the launcher can write at the same time: a file of its own for each.
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=".choices-")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            remembered = _read()
            if remembered == {"sites": []} and path.exists():
                shutil.copy2(path, path.with_suffix(".old.json"))  # It may be a damaged one.
            out.write(json.dumps(remembered | changes, indent=2) + "\n")
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def signed_in_sites() -> tuple[str, ...]:
    """The sites JobPilot may open in the owner's session: the one rule for every caller."""
    from backend.config import settings

    remembered = _read().get("sites")
    if remembered is not None and not isinstance(remembered, list):
        remembered = []
    if remembered is None:
        remembered = getattr(settings, "SIGNED_IN_SITES", ()) or ()
    return tuple(site for site in SITES if site in remembered)


def parse_sites(text: str) -> tuple[str, ...]:
    """The value of ``--sites``: names, ``all`` or ``none``."""
    names = {name.strip().lower() for name in text.split(",") if name.strip()}
    if names in ({"all"}, {"none"}):
        return SITES if names == {"all"} else ()
    if not names or names - set(SITES):
        raise ValueError("--sites accepts linkedin, indeed and wttj (comma separated), all or none")
    return tuple(site for site in SITES if site in names)


def remember_sites(sites) -> None:
    sites = set(sites)
    _write(sites=[site for site in SITES if site in sites])


def paused_sites() -> set[str]:
    """Sites whose session was found gone, so that the owner is told only once."""
    value = _read().get("paused")
    return set(value) & set(SITES) if isinstance(value, list) else set()


def remember_paused(sites) -> None:
    _write(paused=sorted(sites))


def failed_form_test(url: str, model: str) -> str | None:
    """Why the last test of this server and model failed, kept across restarts."""
    value = _read().get("failed_form_test")
    if isinstance(value, dict) and (value.get("url"), value.get("model")) == (url, model):
        return str(value.get("error"))
    return None


def remember_form_test(url: str, model: str, error: str | None) -> None:
    if error or failed_form_test(url, model):
        _write(failed_form_test={"url": url, "model": model, "error": error} if error else None)


def phone_handover() -> tuple[bool, str]:
    """Whether the owner switched the phone page on, and the address its links start with."""
    value = _read().get("phone_handover")
    if not isinstance(value, dict):
        return False, ""
    chosen = value.get("address")
    return value.get("on") is True, chosen if isinstance(chosen, str) else ""


def remember_phone_handover(on: bool, address: str) -> None:
    _write(phone_handover={"on": bool(on), "address": address})


def mailbox_tracking() -> dict:
    """The owner's switch for reading employers' replies in the JobPilot Chrome ("on"), and
    how the reader got on: "last_attempt", "last_read" (ISO times, UTC) and "problem"."""
    value = _read().get("mailbox_tracking")
    return dict(value) if isinstance(value, dict) else {}


def remember_mailbox_tracking(**changes) -> None:
    _write(mailbox_tracking=mailbox_tracking() | changes)


def chrome_profile() -> Path | None:
    value = _read().get("chrome_profile")
    return Path(value) if isinstance(value, str) and value else None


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


def is_everyday_profile(path) -> bool:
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


def check_profile(path) -> Path:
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
