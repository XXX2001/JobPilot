"""Several models as one writing client: the first one that answers writes.

The form driver asks its models in a fixed order (a local server first, then Claude). A text
or a CV edit for the same form uses the same order, and the caller can read which model wrote.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Iterable
from typing import Any

from pydantic import BaseModel

from backend.llm.base import LLMCallFailed, LLMClient

logger = logging.getLogger(__name__)

TEXT_TOKENS = 700  # a text of 1,200 characters needs about 350
LETTER_TOKENS = 1400  # a letter of 2,400 characters, sent as a file, needs about 700
JSON_TOKENS = 3000  # a job context, or three CV edits that each quote the text they replace


def model_name(model: object) -> str:
    """The name to show for a model: without the folder of a local file."""
    return str(getattr(model, "model", "") or type(model).__name__).rsplit("/", 1)[-1]


class WritingChain:
    """Ask *models* in order until one answers.

    *first* gives the place of the first model to ask (a model that failed on this form is not
    asked again) and *allow* says whether one more call may be made. ``model`` names the model
    of the last answer, ``seconds`` and ``usage`` describe that call, and ``failed_seconds`` adds
    up the time of the calls that failed.
    """

    def __init__(
        self,
        models: Iterable[LLMClient],
        *,
        timeout: float = 45,
        clean: Callable[[str], str] = lambda value: value,
        first: Callable[[], int] = lambda: 0,
        allow: Callable[[], bool] = lambda: True,
    ) -> None:
        self._models = list(models)
        self._timeout, self._clean, self._first, self._allow = timeout, clean, first, allow
        self.model = ""
        self.seconds = 0.0
        self.usage: tuple[int | None, int | None] | None = None
        self.failed_seconds = 0.0
        self.failures: list[str] = []

    async def _ask[R](
        self, call: Callable[[LLMClient, dict[str, Any]], Awaitable[R]], tokens: int
    ) -> R:
        for model in self._models[self._first():]:
            if not self._allow():
                break
            # Only a local server takes these; without them it reasons for most of its time.
            limits = (
                {"max_tokens": tokens, "low_reasoning": True}
                if getattr(model, "bounded", False) else {}
            )
            began = time.monotonic()
            try:
                async with asyncio.timeout(self._timeout):
                    answer = await call(model, limits)
                if answer is None or answer == "":
                    raise LLMCallFailed("empty answer")
            except Exception as exc:  # noqa: BLE001 - the next model is asked
                self.failed_seconds += time.monotonic() - began
                self.failures.append(f"{model_name(model)}: {type(exc).__name__}")
                logger.warning("Writing model failed: %s", type(exc).__name__)
                continue
            self.model, self.seconds = model_name(model), time.monotonic() - began
            self.usage = getattr(model, "last_usage", None)
            return answer
        raise LLMCallFailed("no model wrote: " + ("; ".join(self.failures) or "none was asked"))

    async def generate_text(
        self, prompt: str, *, max_tokens: int = TEXT_TOKENS, **_ignored: object
    ) -> str:
        text = self._clean(prompt)
        return await self._ask(lambda model, limits: model.generate_text(text, **limits),
                               max_tokens)

    async def generate_json[T: BaseModel](self, prompt: str, schema: type[T]) -> T:
        text = self._clean(prompt)
        return await self._ask(lambda model, limits: model.generate_json(text, schema, **limits),
                               JSON_TOKENS)
