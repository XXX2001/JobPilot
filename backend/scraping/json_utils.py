"""Jobs and dates out of the answer of a model."""

from __future__ import annotations

import json
import logging
import re
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from urllib.parse import urljoin

from backend.models.schemas import RawJob
from backend.security.sanitizer import sanitize_for_prompt, sanitize_url
from backend.utils.time import naive_utc_now

logger = logging.getLogger(__name__)

# What one malformed item can raise while it is turned into a RawJob (pydantic's
# ValidationError is a ValueError). A reader skips that item, never the whole page.
ITEM_ERRORS = (AttributeError, TypeError, ValueError, OverflowError)


def skip_item(source: str, exc: Exception) -> None:
    logger.debug("%s: skipping malformed item: %s: %s", source, type(exc).__name__, exc)

# Where a list or object can start: not "[2 jobs]", "[a link](...)" or "{url}" in a sentence.
_OPENS = re.compile(r"""\[(?=\s*[\[{"\]])|\{(?=\s*["}])""")
_DECODER = json.JSONDecoder()
_RELATIVE_UNITS = (
    (r"minutes?|mins?", timedelta(minutes=1)),
    (r"hours?|heures?|h", timedelta(hours=1)),
    (r"days?|jours?", timedelta(days=1)),
    (r"weeks?|semaines?", timedelta(weeks=1)),
    (r"months?|mois", timedelta(days=30)),
)
# Explicit unit words only, each closed by a word boundary: "12 Dec" is not 12 days.
_RELATIVE_RES = tuple(
    (re.compile(rf"\b(\d+)\+?\s*(?:{words})\b"), step) for words, step in _RELATIVE_UNITS
)


def parse_posted_date(value: object) -> datetime | None:
    """Best-effort parsing of a posted date into naive UTC.

    Handles ISO formats (with ``Z`` or an offset), a few plain date formats and
    relative strings like '2 days ago', 'il y a 3 jours', 'yesterday'.
    Returns None on failure.
    """
    raw = str(value or "").strip()
    try:
        parsed = datetime.fromisoformat(raw)
        return parsed.astimezone(UTC).replace(tzinfo=None) if parsed.tzinfo else parsed
    except OverflowError:  # year 1 or 9999 pushed out of range by the offset
        return None
    except ValueError:
        pass
    words = raw.lower()
    for form in ("%d/%m/%Y", "%m/%d/%Y", "%d-%m-%Y", "%d.%m.%Y", "%B %d, %Y", "%d %B %Y"):
        try:
            return datetime.strptime(words, form)
        except ValueError:
            continue
    now = naive_utc_now()
    if re.search("today|just (posted|now)", words):
        return now
    if "yesterday" in words:
        return now - timedelta(days=1)
    for pattern, step in _RELATIVE_RES:
        if found := pattern.search(words):
            try:
                return now - int(found[1]) * step
            except OverflowError:  # an absurd count
                return None
    return None


def extract_json_from_text(text: str) -> object:
    """The largest list or object in the answer of a model: it may be fenced or have a sentence
    around it. None when a list or object in it is damaged or cut off: its parts are not taken
    for the whole."""
    best, best_length, position = None, 0, 0
    while start := _OPENS.search(text, position):
        try:
            value, position = _DECODER.raw_decode(text, start.start())
        except json.JSONDecodeError:
            return None
        if position - start.start() > best_length:
            best, best_length = value, position - start.start()
    return best


def _job(item: dict[str, Any], page_url: str, source_name: str) -> RawJob:
    def text(name: str, limit: int, default: str = "") -> str:
        return sanitize_for_prompt(str(item.get(name) or default), limit, name)

    def link(name: str) -> str:
        found = str(item.get(name) or "")
        return sanitize_url(urljoin(page_url, found) if found.startswith("/") else found)

    apply_url = link("apply_url")
    # Without a link of its own, the page it was found on: never as the link of its form.
    url = link("url") or apply_url or sanitize_url(page_url)
    return RawJob(
        title=text("title", 300, "Unknown Title"),
        company=text("company", 200, "Unknown Company"),
        location=text("location", 200),
        salary_text=text("salary", 100),
        description=text("description", 5000) or text("description_preview", 5000),
        url=url,
        apply_url=apply_url or url,
        apply_method=text("apply_method", 50),
        posted_at=parse_posted_date(item.get("posted_date") or item.get("posted_at")),
        source_name=source_name,
        raw_data=item,
    )


def parse_jobs_from_json(
    parsed: object, source_url: str = "", source_name: str = ""
) -> list[RawJob]:
    """The jobs of a model's answer: a list, an object that holds one, or a single job.
    What is not a job is left out."""
    if isinstance(parsed, dict):
        answer = cast(dict[str, object], parsed)
        named = [answer.get(name) for name in ("jobs", "results", "listings", "data")]
        lists: list[object] = [found for found in named if isinstance(found, list)]
        parsed = lists[0] if lists else cast(object, [answer])
    if not isinstance(parsed, list):
        logger.warning("No list of jobs in the answer (url=%s)", source_url)
        return []
    jobs: list[RawJob] = []
    for item in cast(list[object], parsed):
        if isinstance(item, dict):
            try:
                jobs.append(_job(cast(dict[str, Any], item), source_url, source_name))
            except ITEM_ERRORS as exc:
                logger.debug("A job of %s is left out: %s", source_url, exc)
    return jobs
