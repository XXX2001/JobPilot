"""Whether the profile e-mail is the mailbox that JobPilot reads. Addresses are never logged."""

from __future__ import annotations

import sqlite3
from pathlib import Path


def profile_email(data_dir: str | Path) -> str:
    """The address that forms give; empty when there is none or the database cannot be read."""
    database = Path(data_dir).resolve() / "jobpilot.db"
    try:
        connection = sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True, timeout=2)
        try:
            row = connection.execute("SELECT email FROM user_profile WHERE id = 1").fetchone()
        finally:
            connection.close()
    except sqlite3.Error:
        return ""
    return (row[0] or "").strip() if row else ""


def note(email: str, state: str) -> str:
    """What ``setup`` and ``status`` say about *email*: ``same``, ``other`` or ``unknown``."""
    if not email:
        return ""
    if state == "same":
        return "Forms give the address of the mailbox that JobPilot reads."
    if state == "other":
        return (f"Forms give {email}, but JobPilot reads the mailbox of another account: "
                "codes and answers will not be seen.")
    return (f"Forms give {email}. Check that it is the mailbox you signed in to: "
            "codes and answers go there.")
