"""A record of every model call: when, for what, how long, how many tokens.

One line per call in ``data/usage/calls-YYYY-MM.jsonl``. A line holds numbers and labels only,
never a prompt or an answer. The caller names what the call is for with :func:`purpose`; the
provider writes the line with :func:`record` once the call has ended, also when it failed.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Self

from pydantic import (
    AwareDatetime,
    BaseModel,
    FiniteFloat,
    ValidationError,
    ValidatorFunctionWrapHandler,
    WrapValidator,
)

from backend.config import DATA_DIR

logger = logging.getLogger(__name__)

_PURPOSE: ContextVar[str] = ContextVar("llm_call_purpose", default="other")
_lock = threading.Lock()


def _or_none(value: object, read: ValidatorFunctionWrapHandler) -> object:
    try:
        return None if isinstance(value, bool) else read(value)
    except ValidationError:
        return None


#: On a field that is only counted: a value of another kind is left out, and never fails a call
#: that has its answer.
LEFT_OUT = WrapValidator(_or_none)
Count = Annotated[int | None, LEFT_OUT]


class Counts(BaseModel):
    """What a provider says a call used. None: it does not say."""

    input_tokens: Count = None
    cache_write_tokens: Count = None
    cache_read_tokens: Count = None
    output_tokens: Count = None
    #: Part of the output tokens: what the model reasoned before it answered.
    thinking_tokens: Count = None
    #: What the call would cost at list price; a subscription is not billed per call.
    cost_usd: Annotated[FiniteFloat | None, LEFT_OUT] = None
    api_ms: Count = None
    turns: Count = None
    served_model: Annotated[str | None, LEFT_OUT] = None

    @property
    def read_and_written(self) -> tuple[int | None, int | None] | None:
        """Everything the model read for the call, cached or not, and what it wrote."""
        read = [
            count
            for count in (self.input_tokens, self.cache_write_tokens, self.cache_read_tokens)
            if count is not None
        ]
        if not read and self.output_tokens is None:
            return None
        return (sum(read) if read else None), self.output_tokens


class Call(Counts):
    t: AwareDatetime
    purpose: str = "other"
    provider: str = ""
    model: str = ""
    ok: bool = False
    seconds: float = 0
    error: str | None = None
    image: bool | None = None

    @property
    def day(self) -> str:
        return self.t.date().isoformat()


class Total(BaseModel):
    calls: int
    failed: int
    seconds: float
    cost_usd: float
    input_tokens: int
    cache_write_tokens: int
    cache_read_tokens: int
    output_tokens: int

    @classmethod
    def of(cls, calls: list[Call], **more: str) -> Self:
        return cls(
            calls=len(calls),
            failed=sum(not call.ok for call in calls),
            seconds=round(sum(call.seconds for call in calls), 1),
            cost_usd=round(sum(call.cost_usd or 0 for call in calls), 4),
            input_tokens=sum(call.input_tokens or 0 for call in calls),
            cache_write_tokens=sum(call.cache_write_tokens or 0 for call in calls),
            cache_read_tokens=sum(call.cache_read_tokens or 0 for call in calls),
            output_tokens=sum(call.output_tokens or 0 for call in calls),
            **more,
        )


class NamedTotal(Total):
    name: str


class Summary(BaseModel):
    today: Total
    by_purpose: list[NamedTotal]
    by_model: list[NamedTotal]
    by_day: list[NamedTotal]
    recent: list[Call]


def _folder() -> Path:
    return DATA_DIR / "usage"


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


def record(
    *, provider: str, model: str, seconds: float, counts: Counts | None = None,
    error: str = "", image: bool = False,
) -> None:
    """Append one call. A record that cannot be written never fails the call."""
    call = Call(
        t=datetime.now(UTC).replace(microsecond=0), purpose=current_purpose(), provider=provider,
        model=model.rsplit("/", 1)[-1], ok=not error, seconds=round(seconds, 2),
        error=error[:60] or None, image=image or None,
        **(counts or Counts()).model_dump(),
    )
    try:
        with _lock:
            _folder().mkdir(parents=True, exist_ok=True)
            with (_folder() / f"calls-{call.t:%Y-%m}.jsonl").open("a", encoding="utf-8") as file:
                file.write(call.model_dump_json(exclude_none=True) + "\n")
    except OSError:
        logger.warning("Could not record a model call", exc_info=True)


def read(since: datetime) -> list[Call]:
    """The recorded calls from *since* (UTC) on, oldest first."""
    found: list[Call] = []
    for path in sorted(_folder().glob("calls-*.jsonl")):
        if path.name < f"calls-{since:%Y-%m}.jsonl":
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                call = Call.model_validate_json(line)
            except ValidationError:  # a line that was cut off
                continue
            if call.t >= since:
                found.append(call)
    return found


def _by(calls: list[Call], name_of: Callable[[Call], str]) -> list[NamedTotal]:
    groups: dict[str, list[Call]] = {}
    for call in calls:
        groups.setdefault(name_of(call), []).append(call)
    return [NamedTotal.of(groups[name], name=name) for name in sorted(groups)]


def summary(days: int = 7, *, now: datetime | None = None, recent: int = 30) -> Summary:
    """Totals for today, per purpose today, per model today and per day, with the last calls.

    A day is a UTC day, as in the request budget of the board search.
    """
    start = (now or datetime.now(UTC)).replace(hour=0, minute=0, second=0, microsecond=0)
    calls = read(start - timedelta(days=days - 1))
    today = [call for call in calls if call.day == start.date().isoformat()]
    return Summary(
        today=Total.of(today),
        by_purpose=_by(today, lambda call: call.purpose),
        by_model=_by(today, lambda call: call.served_model or call.model),
        by_day=_by(calls, lambda call: call.day),
        recent=calls[-recent:] if recent else [],
    )
