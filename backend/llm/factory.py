"""Builds the configured model clients."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, assert_never

from pydantic import BaseModel

from backend.config import settings
from backend.llm.base import LLMCallFailed, LLMClient, Schema

if TYPE_CHECKING:
    from browser_use.llm.models import ChatOpenAI

logger = logging.getLogger(__name__)


def make_llm_client() -> LLMClient:
    """The writing model of ``LLM_PROVIDER``. Each provider is imported when it is used."""
    limit = settings.LLM_TIMEOUT_SECONDS
    match settings.resolve_llm_provider():
        case "claude":
            from backend.llm.providers.cli_agents import ClaudeCLIClient

            return ClaudeCLIClient(settings.LLM_CLI_MODEL or "sonnet", limit)
        case "codex":
            from backend.llm.providers.cli_agents import CodexCLIClient

            return CodexCLIClient(settings.LLM_CLI_MODEL, limit)
        case "openai":
            from backend.llm.providers.openai_compat import OpenAICompatClient

            return OpenAICompatClient()
        case "anthropic":
            from backend.llm.providers.anthropic_client import AnthropicClient

            return AnthropicClient()
        case "none":
            raise ValueError("no writing model")
        case never:
            assert_never(never)


class NoWriter:
    """Stands in when no writing model is set up: the app starts, and a text says what is
    missing."""

    async def generate_text(
        self, prompt: str, *, response_mime_type: str | None = None,
        response_schema: Schema | None = None,
    ) -> str:
        raise LLMCallFailed("no writing model")

    async def generate_json[T: BaseModel](self, prompt: str, schema: type[T]) -> T:
        raise LLMCallFailed("no writing model")


def writing_client() -> LLMClient:
    """The client for the life of the app."""
    if settings.resolve_llm_provider() == "none":
        logger.warning("no writing model — generation is unavailable")
        return NoWriter()
    return make_llm_client()


def make_browser_llm() -> ChatOpenAI:
    """The model of the browser-use form filler, always over an OpenAI-compatible address."""
    if problems := settings.validate_browser_llm_config():
        raise ValueError("; ".join(problems))
    from browser_use.llm.models import ChatOpenAI

    return ChatOpenAI(
        model=settings.BROWSER_LLM_MODEL or "gpt-4o",
        api_key=settings.BROWSER_LLM_API_KEY.get_secret_value()
        or settings.OPENAI_API_KEY.get_secret_value()
        or settings.ANTHROPIC_API_KEY.get_secret_value(),
        base_url=settings.BROWSER_LLM_BASE_URL or None,
    )
