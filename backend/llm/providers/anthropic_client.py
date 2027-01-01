"""Client for the Anthropic API."""

from __future__ import annotations

from anthropic import AnthropicError, APIStatusError, AsyncAnthropic, omit

from backend.config import settings
from backend.llm.base import JSON_ONLY, LLMCallFailed, LLMRateLimitError, Schema, SchemaWriter


class AnthropicClient(SchemaWriter):
    """The Messages API has no JSON switch: it is asked for JSON in the system prompt."""

    def __init__(self, api_key: str | None = None, model: str | None = None) -> None:
        self._model = model or settings.LLM_MODEL or "claude-haiku-4-5-20251001"
        self._client = AsyncAnthropic(
            api_key=api_key
            or settings.LLM_API_KEY.get_secret_value()
            or settings.ANTHROPIC_API_KEY.get_secret_value(),
            timeout=settings.LLM_TIMEOUT_SECONDS,
        )

    async def generate_text(
        self, prompt: str, *, response_mime_type: str | None = None,
        response_schema: Schema | None = None,
    ) -> str:
        try:
            reply = await self._client.messages.create(
                model=self._model,
                max_tokens=4096,
                messages=[{"role": "user", "content": prompt}],
                system=JSON_ONLY if response_mime_type == "application/json" else omit,
            )
        except APIStatusError as exc:
            if exc.status_code == 429:
                raise LLMRateLimitError("Anthropic rate limit") from exc
            raise LLMCallFailed(
                f"Anthropic answered HTTP {exc.status_code}", status=exc.status_code) from exc
        except AnthropicError as exc:
            raise LLMCallFailed(f"Anthropic could not be asked ({type(exc).__name__})") from exc
        return "".join(block.text for block in reply.content if block.type == "text")
