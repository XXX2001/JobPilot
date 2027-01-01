"""What every model client offers, and how a call can fail."""

from __future__ import annotations

import json
from typing import Any, Protocol, cast, runtime_checkable

from pydantic import BaseModel, ValidationError

Schema = dict[str, Any]
#: How a provider without an answer format is asked for JSON.
JSON_ONLY = "Respond with only a single valid JSON object, no prose or code fences."


class LLMRateLimitError(Exception):
    """The provider refuses more calls for now (429)."""


class LLMCallFailed(Exception):
    """No answer: a bad key, the network, the server, a time limit."""

    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class LLMJSONError(Exception):
    """An answer that is not the JSON that was asked for."""


def parse_json_response(raw: str) -> Schema:
    """The object in a model's text, also between code fences."""
    text = raw.strip()
    if text.startswith("```"):
        text = text.partition("\n")[2].rpartition("```")[0]
    try:
        found = json.loads(text)
    except ValueError:
        raise LLMJSONError("The model's answer is not JSON") from None
    if not isinstance(found, dict):
        raise LLMJSONError("The model's answer is not an object")
    return cast(Schema, found)


def parse_answer[T: BaseModel](raw: str, answer: type[T]) -> T:
    """The error names the fields that do not fit and never repeats the answer."""
    try:
        return answer.model_validate(parse_json_response(raw))
    except ValidationError as exc:
        raise LLMJSONError(misfit(answer, exc)) from None


def misfit(answer: type[BaseModel], exc: ValidationError) -> str:
    where = ", ".join(".".join(map(str, error["loc"])) or "answer" for error in exc.errors())
    return f"{answer.__name__}: {where} does not fit"


@runtime_checkable
class LLMClient(Protocol):
    """A model that writes texts."""

    async def generate_text(
        self, prompt: str, *, response_mime_type: str | None = None,
        response_schema: Schema | None = None,
    ) -> str: ...

    async def generate_json[T: BaseModel](self, prompt: str, schema: type[T]) -> T: ...


class SchemaWriter:
    """``generate_json`` for a provider that gets the schema with the request."""

    async def generate_text(
        self, prompt: str, *, response_mime_type: str | None = None,
        response_schema: Schema | None = None,
    ) -> str:
        raise NotImplementedError

    async def generate_json[T: BaseModel](self, prompt: str, schema: type[T]) -> T:
        return parse_answer(
            await self.generate_text(
                prompt, response_mime_type="application/json",
                response_schema=schema.model_json_schema(),
            ),
            schema,
        )
