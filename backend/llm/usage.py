"""A record of every model call: when, for what, how long, how many tokens.

One line per call in ``data/usage/calls-YYYY-MM.jsonl``. A line holds numbers and labels only,
never a prompt or an answer. The caller names what the call is for with :func:`purpose`; the
provider writes the line with :func:`record` once the call has ended, also when it failed.
"""

from __future__ import annotations

import json
import math
import logging
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from pathlib import Path

logger = logging.getLogger(__name__)

_PURPOSE: ContextVar[str] = ContextVar("llm_call_purpose", default="other")
_lock = threading.Lock()
_COUNTS = ("input_tokens", "cache_write_tokens", "cache_read_tokens", "output_tokens")


def _folder() -> Path:
    from backend.config import DATA_DIR

    return Path(DATA_DIR) / "usage"


@contextmanager
def purpose(name: str) -> Iterator[None]:
    """Name what the model calls inside this block are for; the innermost name counts."""
    token = _PURPOSE.set(name)
    try:
        yield
    finally:
        _PURPOSE.reset(token)


def current_purpose() -> str:
    return _PURPOSE.get()


def claude_numbers(result: dict | None) -> dict:
    """The counts in the result object that the Claude CLI prints at the end of a call."""
    if not isinstance(result, dict):
        return {}
    raw_used, raw_models = result.get("usage"), result.get("modelUsage")
    used: dict = raw_used if isinstance(raw_used, dict) else {}
    models: dict = raw_models if isinstance(raw_models, dict) else {}
    details = used.get("output_tokens_details")
    numbers = {
        "input_tokens": used.get("input_tokens"),
        "cache_write_tokens": used.get("cache_creation_input_tokens"),
        "cache_read_tokens": used.get("cache_read_input_tokens"),
        "output_tokens": used.get("output_tokens"),
        # Part of the output tokens: what the model reasoned before it answered.
        "thinking_tokens": details.get("thinking_tokens") if isinstance(details, dict) else None,
        # What the call would cost at list price; a subscription is not billed per call.
        "cost_usd": result.get("total_cost_usd"),
        "api_ms": result.get("duration_api_ms"),
        "turns": result.get("num_turns"),
        "served_model": next(iter(models), None),
    }
    return {key: value for key, value in numbers.items() if value is not None}


def prompt_tokens(numbers: dict) -> int | None:
    """Everything the model read for the call: new input and both kinds of cached input."""
    parts = [numbers.get(key) for key in _COUNTS[:3]]
    return sum(part for part in parts if part) if any(part is not None for part in parts) else None


def record(
    *,
    provider: str,
    model: str,
    seconds: float,
    ok: bool,
    error: str = "",
    image: bool = False,
    **numbers,
) -> None:
    """Append one call. A record that cannot be written never fails the call."""
    line = {
        "t": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "purpose": current_purpose(),
        "provider": provider,
        "model": str(model).rsplit("/", 1)[-1],
        "ok": bool(ok),
        "seconds": round(float(seconds), 2),
    }
    if error:
        line["error"] = str(error)[:60]
    if image:
        line["image"] = True
    # A count is a number or it is left out: a server, or a test double, may give anything.
    line.update({key: value for key, value in numbers.items()
                 if isinstance(value, (int, float, str)) and not isinstance(value, bool)
                 and (isinstance(value, str) or math.isfinite(value))})
    try:
        folder = _folder()
        with _lock:
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / f"calls-{line['t'][:7]}.jsonl"
            with path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(line, ensure_ascii=False, separators=(",", ":")) + "\n")
    except Exception as exc:  # noqa: BLE001 - the record is a by-product of the call
        logger.warning("Could not record a model call: %s", type(exc).__name__)


def read(since: datetime) -> list[dict]:
    """The recorded calls from *since* (UTC) on, oldest first."""
    since = since.astimezone(timezone.utc)
    found: list[dict] = []
    folder = _folder()
    if not folder.is_dir():
        return found
    first = since.strftime("calls-%Y-%m.jsonl")
    for path in sorted(folder.glob("calls-*.jsonl")):
        if path.name < first:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        for raw in text.splitlines():
            try:
                line = json.loads(raw)
                when = datetime.fromisoformat(line["t"])
            except (ValueError, KeyError, TypeError):
                continue
            if when >= since:
                found.append(line)
    return found


def _total(lines: list[dict]) -> dict:
    total = {
        "calls": len(lines),
        "failed": sum(1 for line in lines if not line.get("ok")),
        "seconds": round(sum(line.get("seconds") or 0 for line in lines), 1),
        "cost_usd": round(sum(line.get("cost_usd") or 0 for line in lines), 4),
    }
    for key in _COUNTS:
        total[key] = sum(line.get(key) or 0 for line in lines)
    return total


def summary(days: int = 7, *, now: datetime | None = None, recent: int = 30) -> dict:
    """Totals for today, per purpose today, per model today and per day, with the last calls.

    A day is a UTC day, as in the request budget of the board search.
    """
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    lines = read(start - timedelta(days=max(1, days) - 1))
    today = [line for line in lines if line["t"][:10] == start.date().isoformat()]

    def grouped(rows: list[dict], key) -> list[dict]:
        groups: dict[str, list[dict]] = {}
        for row in rows:
            groups.setdefault(key(row), []).append(row)
        return [{"name": name, **_total(group)} for name, group in sorted(groups.items())]

    return {
        "today": _total(today),
        "by_purpose": grouped(today, lambda row: row.get("purpose") or "other"),
        "by_model": grouped(today, lambda row: row.get("served_model") or row.get("model") or ""),
        "by_day": grouped(lines, lambda row: row["t"][:10]),
        "recent": lines[-recent:] if recent > 0 else [],
    }
