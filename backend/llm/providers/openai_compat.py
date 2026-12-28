"""Client for OpenAI-compatible servers."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
from typing import Any, Type, TypeVar

from openai import APIConnectionError, APIStatusError, APITimeoutError, AsyncOpenAI
from pydantic import BaseModel

from backend.config import settings
from backend.llm.base import (
    LLMCallFailed,
    LLMJSONError,
    LLMRateLimitError,
    parse_json_response,
)
from backend.llm.providers.cli_agents import one_at_a_time

logger = logging.getLogger(__name__)
T = TypeVar("T", bound=BaseModel)

_DEFAULT_MODEL = "gpt-4o-mini"


def _resolve_key() -> str:
    return (
        settings.LLM_API_KEY.get_secret_value()
        or settings.OPENAI_API_KEY.get_secret_value()
    )


def _wrap_error(e: Exception, *, base_url: str | None, kind: str) -> Exception:
    """Map a raw SDK error to a neutral LLM exception with an *actionable* message.

    ``kind`` names the call ("generation"); ``base_url`` is the endpoint the
    failing client targets (None == hosted OpenAI). The messages tell a user
    running a local/self-hosted model exactly which knob to turn instead of
    bubbling up an opaque 500.
    """
    where = base_url or "the OpenAI API"
    if isinstance(e, APITimeoutError):
        hint = (
            f"LLM {kind} request to {where} timed out after "
            f"{settings.LLM_TIMEOUT_SECONDS:.0f}s. If this is a local reasoning "
            "model, raise LLM_TIMEOUT_SECONDS or set LLM_DISABLE_THINKING=true "
            "for much faster responses."
        )
        return LLMCallFailed(hint)
    if isinstance(e, APIConnectionError):
        return LLMCallFailed(
            f"Could not reach the LLM endpoint at {where}. Check the server is "
            "running and the *_BASE_URL is correct."
        )
    msg = str(e)
    if "429" in msg or "rate limit" in msg.lower():
        return LLMRateLimitError(msg)
    return LLMCallFailed(msg)


def _form_error(error: Exception, timeout: float) -> Exception:
    """Form errors must not disclose request or response data."""
    if isinstance(error, (TimeoutError, APITimeoutError)):
        return LLMCallFailed(f"timed out after {timeout:g} s")
    if isinstance(error, APIConnectionError):
        return LLMCallFailed("could not reach the model server")
    if isinstance(error, APIStatusError):
        if error.status_code == 429:
            return LLMRateLimitError("model server rate limit")
        return LLMCallFailed(f"the model server answered HTTP {error.status_code}")
    return LLMCallFailed(type(error).__name__)


class OpenAICompatClient:
    """Generation adapter for any OpenAI-compatible endpoint (OpenAI, DeepSeek, local)."""

    def __init__(self, api_key: str | None = None, model: str | None = None,
                 base_url: str | None = None) -> None:
        self._model = model or settings.LLM_MODEL or _DEFAULT_MODEL
        self._base_url = base_url or settings.LLM_BASE_URL or None
        self._client = AsyncOpenAI(
            api_key=api_key or _resolve_key() or "not-needed",
            base_url=self._base_url,
            timeout=settings.LLM_TIMEOUT_SECONDS,
        )

    @property
    def model(self) -> str:
        return self._model

    async def complete_json(
        self, text: str, schema: dict, image: bytes | None = None, timeout: float = 45
    ) -> dict:
        """Use one bounded request so the form owns retries and its call budget."""
        content: list[Any] = [{"type": "text", "text": text}]
        if image is not None:
            content.append({"type": "image_url", "image_url": {
                "url": "data:image/png;base64," + base64.b64encode(image).decode("ascii"),
            }})
        async with one_at_a_time(("openai", str(self._client.base_url))):
            try:
                async with asyncio.timeout(timeout):
                    response = await self._client.with_options(
                        max_retries=0, timeout=timeout,
                    ).chat.completions.create(
                        model=self._model,
                        messages=[{"role": "user", "content": content}],
                        response_format={"type": "json_schema", "json_schema": {
                            "name": "answer", "strict": True, "schema": schema,
                        }},
                        extra_body={"chat_template_kwargs": {"reasoning_effort": "low"}},
                    )
            except Exception as exc:
                raise _form_error(exc, timeout) from None
        choice = response.choices[0] if response.choices else None
        if choice is None or choice.message is None:
            raise LLMJSONError("Missing model answer")
        if choice.finish_reason == "length" or not choice.message.content:
            raise LLMJSONError("Empty or incomplete model answer")
        try:
            result = json.loads(choice.message.content)
        except (ValueError, TypeError):
            raise LLMJSONError("Invalid model JSON") from None
        if not isinstance(result, dict):
            raise LLMJSONError("Model answer must be an object")
        return result

    async def served_models(self) -> list[str]:
        """Bound the availability check without exposing endpoint details."""
        try:
            async with asyncio.timeout(10):
                result = await self._client.with_options(max_retries=0, timeout=10).models.list()
                return [model.id for model in result.data]
        except Exception as exc:
            raise _form_error(exc, 10) from None

    async def generate_text(
        self, prompt: str, *,
        response_mime_type: str | None = None,
        response_schema: dict | None = None,
    ) -> str:
        kwargs: dict = {
            "model": self._model,
            "messages": [{"role": "user", "content": prompt}],
        }
        if response_mime_type == "application/json":
            kwargs["response_format"] = {"type": "json_object"}
        if settings.LLM_DISABLE_THINKING:
            # Ask reasoning-capable servers (Qwen3/DeepSeek via llama.cpp/vLLM/
            # Ollama) to skip the chain-of-thought. Ignored by servers that
            # don't recognise the flag.
            kwargs["extra_body"] = {"chat_template_kwargs": {"enable_thinking": False}}
        try:
            resp = await self._client.chat.completions.create(**kwargs)
            return resp.choices[0].message.content or ""
        except Exception as e:  # noqa: BLE001
            raise _wrap_error(
                e, base_url=getattr(self, "_base_url", None), kind="generation"
            ) from e

    async def generate_json(self, prompt: str, schema: Type[T]) -> T:
        text = await self.generate_text(prompt, response_mime_type="application/json")
        try:
            return schema.model_validate(parse_json_response(text))
        except Exception as first:  # noqa: BLE001
            try:
                text2 = await self.generate_text(prompt)
                return schema.model_validate(parse_json_response(text2))
            except Exception as retry:  # noqa: BLE001
                raise LLMJSONError(
                    f"Invalid JSON from LLM (after retry): {retry}\nRaw: {text[:200]}"
                ) from first
