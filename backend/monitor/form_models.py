"""The models that judge jobs: those of the owner's form settings, in order of preference."""

from __future__ import annotations

import asyncio
import json
import logging
import shutil
from typing import cast

from backend.applier.harness.form_config import load_form_config, usable_models
from backend.config import settings
from backend.llm.base import LLMClient, LLMJSONError, parse_json_response
from backend.llm.factory import make_llm_client
from backend.llm.providers.cli_agents import ClaudeCLIClient
from backend.llm.providers.openai_compat import OpenAICompatClient
from backend.llm.structured import JSONModel, Schema

logger = logging.getLogger(__name__)


class _WriterJSON:
    """Writing providers need a text request without local-server-only options."""

    def __init__(self, client: LLMClient) -> None:
        self.client = client
        self.model = str(getattr(client, "model", None) or getattr(client, "_model", "writer"))

    async def complete_json(self, text: str, schema: Schema, *, timeout: float) -> Schema:
        prompt = (f"{text}\nAnswer with one JSON object matching this JSON schema: "
                  f"{json.dumps(schema)}")
        async with asyncio.timeout(timeout):
            raw = await self.client.generate_text(
                prompt, response_mime_type="application/json", response_schema=schema)
        try:
            return parse_json_response(raw)
        except (ValueError, IndexError) as exc:
            raise LLMJSONError("Invalid writing model JSON") from exc


async def _serves(client: JSONModel, name: str) -> bool:
    try:
        if name in await client.served_models():  # type: ignore[attr-defined]
            return True
        logger.warning("Shortlist: configured form model is not served")
    except Exception as exc:  # noqa: BLE001 - its text could name a private address
        logger.warning("Shortlist: form model check failed: %s", type(exc).__name__)
    return False


async def available() -> list[JSONModel]:
    """Respects a local-only selection and never sends a writing key to a form server."""
    config = await load_form_config()
    if config.mode == "off":
        if not settings.writing_model_available():
            return []
        client = make_llm_client()
        return [client if isinstance(client, ClaudeCLIClient) else _WriterJSON(client)]
    try:
        found, refused = usable_models(config)
        offered = cast(list[OpenAICompatClient | ClaudeCLIClient], found)
    except ValueError as exc:  # its messages never repeat the address
        offered, refused = [], str(exc)
    if refused:
        logger.warning("Shortlist: local form model not used: %s", refused)
    return [
        client for client in offered
        if (shutil.which("claude") if isinstance(client, ClaudeCLIClient)
            else await _serves(client, config.model))
    ]
