"""The outcome of an attempt, and the manual way: JobPilot only opens the link."""

from __future__ import annotations

import logging
import shutil
import webbrowser
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, model_validator

logger = logging.getLogger(__name__)

#: Canonical strategy-outcome vocabulary, mirrored as ``RESULT_*`` string
#: constants in ``backend.applier.__init__``. Defined here as the single
#: source of truth for the *typed* surface so call sites can be checked.
ResultStatus = Literal[
    "confirmed", "awaiting_user_submission", "needs_verification", "cancelled", "failed"
]
#: In the message of a form that waits for the owner although something may have sent it.
SENT_PERHAPS = "may already have sent the application"
ResultMethod = Literal["auto", "assisted", "manual"]


class ApplicationResult(BaseModel):
    status: ResultStatus
    method: ResultMethod
    message: str = ""
    #: Destination evidence for ``confirmed`` / reason for ``needs_verification``.
    evidence: str = ""
    #: Where the user continues (the job's apply page) when they must act.
    next_action_url: str = ""
    #: The form may be sent, whatever the status says: nothing may start it again by itself.
    maybe_sent: bool = False

    @model_validator(mode="after")
    def _doubt(self) -> ApplicationResult:
        self.maybe_sent = self.maybe_sent or self.status in {"confirmed", "needs_verification"}
        return self


def open_for_owner(
    apply_url: str, cv_pdf: Path | None = None, letter_pdf: Path | None = None
) -> ApplicationResult:
    """Open the application page for the owner and put his documents in ~/Downloads."""
    downloads = Path.home() / "Downloads"
    downloads.mkdir(exist_ok=True)
    copied: list[str] = []
    for source, label in ((cv_pdf, "CV"), (letter_pdf, "Cover Letter")):
        if source is None or not source.exists():
            continue
        target = downloads / source.name
        if target.exists():
            suffix = label.lower().replace(" ", "_")
            target = downloads / f"{source.stem}_{suffix}{source.suffix}"
        try:
            shutil.copy2(source, target)
        except OSError as exc:
            logger.warning("Failed to copy %s to Downloads: %s", source, exc)
        else:
            copied.append(f"{label}: {target.name}")
    try:
        opened = webbrowser.open(apply_url)  # False when there is none, as in a container
    except Exception as exc:  # noqa: BLE001 - the message then gives him the link
        logger.warning("webbrowser.open failed: %s", exc)
        opened = False
    message = (f"Opened {apply_url} in your browser." if opened else
               f"Could not open a browser automatically. Please visit: {apply_url}.")
    if copied:
        message += f" Documents copied to ~/Downloads: {', '.join(copied)}"
    elif cv_pdf:
        message += f" Documents are in: {cv_pdf.parent}"
    return ApplicationResult(
        status="awaiting_user_submission", method="manual", next_action_url=apply_url,
        message=message + " Mark it as submitted in the tracker once you have applied.")


__all__ = ["ApplicationResult", "open_for_owner"]
