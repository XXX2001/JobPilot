# pyright: strict, reportPrivateUsage=false
"""One line for each step of a form, so that a run can be read afterwards.

A line names the step and what it did. It never holds the value of a field: only its length.
"""

import logging
import re
import unicodedata
from collections.abc import Awaitable, Callable, Iterable
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

LABEL_CHARS = 80
_MAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_NUMBER = re.compile(r"\+?\d[\d\s().-]{5,}\d|\d{4,}")
# A file name on a page is often the owner's own ("CV_<name>.pdf").
_FILE = re.compile(r"[^\s\"'«»]+\.(?:pdf|docx?|odt|rtf|txt|png|jpe?g)\b", re.I)
_YES_NO = {"yes", "no", "oui", "non", "ja", "nein", "true", "false", "none"}


def private_values(values: Iterable[str]) -> list[str]:
    """The owner's values that a label may repeat, longest first; too short to be told apart: none."""
    found: set[str] = set()
    for value in values:
        text = " ".join(str(value or "").split())
        if len(text) >= 2 and text.casefold() not in _YES_NO:
            found.add(text)
    return sorted(found, key=len, reverse=True)


def _plain(text: str) -> str:
    """The text in small letters without accents, one character for each character."""
    out: list[str] = []
    for char in text:
        base = [c for c in unicodedata.normalize("NFKD", char) if not unicodedata.combining(c)]
        out.append((base[0] if base else char).casefold()[:1] or char)
    return "".join(out)


def safe_label(text: str, private: Iterable[str] = ()) -> str:
    """The name of a control without anything the owner entered or stored."""
    text = _FILE.sub("[file]", " ".join(str(text or "").split()))
    for value in private:
        # Accents and capitals are not told apart; a short value counts only as a whole word.
        wanted = re.escape(_plain(value))
        if len(value) < 4:
            wanted = rf"(?<![^\W_]){wanted}(?![^\W_])"
        start = 0
        while (found := re.search(wanted, _plain(text)[start:])) is not None:
            begin, end = start + found.start(), start + found.end()
            text = text[:begin] + "[value]" + text[end:]
            start = begin + len("[value]")
    text = _NUMBER.sub("[number]", _MAIL.sub("[address]", text))
    return text[:LABEL_CHARS]


class StepTrace:
    """Hands each line to *sink* once the next step shows whether the page changed."""

    def __init__(
        self,
        sink: Callable[[dict[str, object]], Awaitable[None]],
        *,
        private: Iterable[str] = (),
        clean: Callable[[str], str] = lambda value: value,
    ):
        self._sink, self._clean = sink, clean
        self._held: dict[str, object] | None = None
        self._private = private_values(private)

    async def add(self, kind: str, target: str = "", result: str = "ok", **more: object) -> None:
        await self.flush()
        self._held = {
            "t": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "kind": kind,
            "target": safe_label(self._clean(target or ""), self._private),
            "result": safe_label(self._clean(result or ""), self._private),
            **{key: value for key, value in more.items() if value is not None},
        }

    def page_changed(self, changed: bool) -> None:
        if self._held is not None and "page_changed" not in self._held:
            self._held["page_changed"] = bool(changed)

    async def flush(self) -> None:
        held, self._held = self._held, None
        if held is None:
            return
        try:
            await self._sink(held)
        except Exception as exc:  # noqa: BLE001 - a trace that cannot be written stops no form
            logger.warning("Could not write a step of the trace: %s", type(exc).__name__)
