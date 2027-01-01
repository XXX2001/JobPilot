"""One typed answer of a model: the schema it gets and the check of what came back."""

from __future__ import annotations

from typing import Protocol

import httpx
from pydantic import BaseModel, ValidationError

from backend.llm.base import LLMCallFailed, LLMJSONError, LLMRateLimitError, Schema, misfit

# The model did not answer. Another model may; asking again in a moment does not help.
NO_ANSWER = (LLMCallFailed, LLMRateLimitError, TimeoutError, OSError, httpx.HTTPError)


class JSONModel(Protocol):
    """A model that answers with one JSON object of a given schema."""

    @property
    def model(self) -> str: ...

    async def complete_json(self, text: str, schema: Schema, *, timeout: float) -> Schema: ...


async def ask[T: BaseModel](
    model: JSONModel, prompt: str, answer: type[T], *, timeout: float, schema: Schema | None = None
) -> T:
    """Raises ``LLMJSONError`` for an answer that does not fit, and ``NO_ANSWER`` for none.
    ``schema``: a narrower one than the type itself says."""
    raw = await model.complete_json(prompt, schema or answer.model_json_schema(), timeout=timeout)
    try:
        return answer.model_validate(raw, strict=True)
    except ValidationError as exc:
        raise LLMJSONError(misfit(answer, exc)) from None
