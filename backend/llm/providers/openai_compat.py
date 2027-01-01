# pyright: basic
"""Client for a server that speaks OpenAI's language: OpenAI, DeepSeek, or a local model."""

from __future__ import annotations

import asyncio
import base64
import time
from typing import Any

from openai import APIConnectionError, APIStatusError, APITimeoutError, AsyncOpenAI
from openai.types import CompletionUsage
from openai.types.chat import ChatCompletion, ChatCompletionContentPartParam
from pydantic import BaseModel

from backend.config import settings
from backend.llm import usage
from backend.llm.base import (
    LLMCallFailed,
    LLMJSONError,
    LLMRateLimitError,
    Schema,
    parse_answer,
    parse_json_response,
)
from backend.llm.providers.cli_agents import one_at_a_time

JSON_OBJECT: Schema = {"type": "json_object"}
#: A local reasoning model thinks at length before a short text unless it is told not to.
LOW_REASONING = {"chat_template_kwargs": {"reasoning_effort": "low"}}
#: For a server with a switch for it (``LLM_DISABLE_THINKING``); others ignore the flag.
NO_THINKING = {"chat_template_kwargs": {"enable_thinking": False}}


def _error(error: Exception, timeout: float) -> Exception:
    """The failure in our words: the server's own can repeat the prompt or its address."""
    match error:
        case TimeoutError() | APITimeoutError():
            hint = (" (a local model that reasons needs more LLM_TIMEOUT_SECONDS, or "
                    "LLM_DISABLE_THINKING=true)")  # neither changes the limit of a form step
            return LLMCallFailed(f"timed out after {timeout:g} s"
                                 + hint * (timeout >= settings.LLM_TIMEOUT_SECONDS))
        case APIConnectionError():
            return LLMCallFailed("could not reach the model server")
        case APIStatusError(status_code=429):
            return LLMRateLimitError("model server rate limit")
        case APIStatusError(status_code=status):
            return LLMCallFailed(f"the model server answered HTTP {status}", status=status)
        case _:
            return LLMCallFailed(type(error).__name__)


class OpenAICompatClient:
    #: ``generate_text`` and ``generate_json`` take ``max_tokens`` and ``low_reasoning``.
    bounded = True

    def __init__(
        self, api_key: str | None = None, model: str | None = None, base_url: str | None = None
    ) -> None:
        self._model = model or settings.LLM_MODEL or "gpt-4o-mini"
        self._base_url = base_url or settings.LLM_BASE_URL or None
        #: (prompt tokens, answer tokens) of the last answer, or None.
        self.last_usage: tuple[int | None, int | None] | None = None
        self._takes_schema = True  # until the server refuses one as the answer format
        self._client = AsyncOpenAI(
            api_key=api_key
            or settings.LLM_API_KEY.get_secret_value()
            or settings.OPENAI_API_KEY.get_secret_value()
            or "not-needed",
            base_url=self._base_url,
            timeout=settings.LLM_TIMEOUT_SECONDS,
        )

    @property
    def model(self) -> str:
        return self._model

    async def _chat(
        self, client: AsyncOpenAI, content: str | list[ChatCompletionContentPartParam], *,
        timeout: float, image: bool = False, **options: Any,  # noqa: ANN401 - the SDK's own
    ) -> ChatCompletion:
        """One recorded request."""
        began, counts, failure = time.monotonic(), usage.Counts(), "cancelled"
        try:
            async with asyncio.timeout(timeout):
                reply = await client.chat.completions.create(
                    model=self._model, messages=[{"role": "user", "content": content}], **options
                )
            if isinstance(used := reply.usage, CompletionUsage):
                counts = usage.Counts(
                    input_tokens=used.prompt_tokens, output_tokens=used.completion_tokens
                )
            self.last_usage = counts.read_and_written
            failure = ""
        except Exception as exc:  # noqa: BLE001 - raised again in our words
            failure = type(exc).__name__
            raise _error(exc, timeout) from None
        finally:
            usage.record(
                provider="openai-compatible", model=self._model, counts=counts, error=failure,
                seconds=time.monotonic() - began, image=image,
            )
        return reply

    async def complete_json(
        self, text: str, schema: Schema, image: bytes | None = None, timeout: float = 45
    ) -> Schema:
        """Use one bounded request so the form owns retries and its call budget."""
        content: list[ChatCompletionContentPartParam] = [{"type": "text", "text": text}]
        if image is not None:
            data = base64.b64encode(image).decode("ascii")
            content.append(
                {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{data}"}}
            )
        async with one_at_a_time(("openai", str(self._client.base_url))):
            reply = await self._chat(
                self._client.with_options(max_retries=0, timeout=timeout), content,
                timeout=timeout, image=image is not None, extra_body=LOW_REASONING,
                response_format=_format(schema, strict=True),
            )
        choice = reply.choices[0] if reply.choices else None
        if choice is None or choice.finish_reason == "length" or not choice.message.content:
            raise LLMJSONError("Empty or incomplete model answer")
        return parse_json_response(choice.message.content)

    async def served_models(self) -> list[str]:
        """Bound the availability check without exposing endpoint details."""
        try:
            async with asyncio.timeout(10):
                found = await self._client.with_options(max_retries=0, timeout=10).models.list()
        except Exception as exc:  # noqa: BLE001 - raised again in our words
            raise _error(exc, 10) from None
        return [model.id for model in found.data]

    async def _text(
        self, prompt: str, answer_format: Schema | None, max_tokens: int | None,
        low_reasoning: bool,
    ) -> str:
        options: dict[str, Any] = {}
        if answer_format is not None:
            options["response_format"] = answer_format
        if max_tokens is not None:
            options["max_tokens"] = max_tokens
        if low_reasoning:
            options["extra_body"] = LOW_REASONING
        elif settings.LLM_DISABLE_THINKING:
            options["extra_body"] = NO_THINKING
        # The client tries again by itself, within three times the limit of one try.
        reply = await self._chat(
            self._client, prompt, timeout=3 * settings.LLM_TIMEOUT_SECONDS, **options
        )
        return reply.choices[0].message.content or "" if reply.choices else ""

    async def generate_text(
        self, prompt: str, *, response_mime_type: str | None = None,
        response_schema: Schema | None = None, max_tokens: int | None = None,
        low_reasoning: bool = False,
    ) -> str:
        """Text for *prompt*, held by the server to *response_schema* when one is given.

        *max_tokens* bounds the answer and *low_reasoning* asks a local reasoning model for a
        short chain of thought: without them such a model spends most of its time on reasoning
        that nobody reads. Only the caller knows that the server is such a model.
        """
        answer_format = JSON_OBJECT if response_mime_type == "application/json" else None
        if response_schema is not None:
            answer_format = _format(response_schema)
        return await self._text(prompt, answer_format, max_tokens, low_reasoning)

    async def generate_json[T: BaseModel](
        self, prompt: str, schema: type[T], *, max_tokens: int | None = None,
        low_reasoning: bool = False,
    ) -> T:
        """An answer that fits *schema*.

        A server that holds its answers to the schema cannot return a value outside an allowed
        list. One that refuses the schema as a format gets the next weaker one, and is not sent
        a schema again. So does one whose answer does not fit.
        """
        formats: list[Schema | None] = [JSON_OBJECT, None]
        if self._takes_schema:
            formats.insert(0, _format(schema.model_json_schema()))
        problem: Exception = LLMJSONError("no answer")
        for answer_format in formats:
            try:
                return parse_answer(
                    await self._text(prompt, answer_format, max_tokens, low_reasoning), schema
                )
            except LLMJSONError as exc:
                problem = exc
            except LLMCallFailed as exc:
                if answer_format is None or exc.status not in (400, 404, 422):
                    raise
                problem, self._takes_schema = exc, False
        raise problem


def _format(schema: Schema, *, strict: bool = False) -> Schema:
    named: Schema = {"name": "answer", "schema": schema}
    return {"type": "json_schema", "json_schema": named | ({"strict": True} if strict else {})}
