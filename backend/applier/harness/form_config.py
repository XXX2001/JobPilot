"""Load the owner's confirmed form model selection for each use."""

import ipaddress
import logging
import re
import unicodedata
from dataclasses import dataclass, replace
from typing import Literal, cast
from urllib.parse import urlsplit

from openai import DefaultAsyncHttpxClient

from backend import database
from backend.config import settings
from backend.llm.providers.cli_agents import ClaudeCLIClient
from backend.llm.providers.openai_compat import OpenAICompatClient
from backend.models.assist import FormModelSetting

# These log the server's address at INFO, and the whole form at DEBUG; both are private.
for _name in ("httpx", "httpcore", "openai"):
    logging.getLogger(_name).setLevel(logging.WARNING)

Mode = Literal["off", "auto", "local", "claude"]


@dataclass(frozen=True)
class FormModelConfig:
    mode: Mode
    url: str
    model: str
    plain_http_ok: bool


PLAIN_HTTP = "Plain HTTP outside loopback or a private encrypted network needs confirmation"


#: What the owner can do when only the local model may be used ("local") and it is not there.
LOCAL_ONLY_HINT = (
    "Start your model server, or choose Automatic under Settings, Form model: then Claude takes "
    "over whenever your server does not answer."
)


async def load_form_config() -> FormModelConfig:
    """Return row 1's configuration, keeping unconfirmed selection switched off."""
    async with database.AsyncSessionLocal() as db:
        row = await db.get(FormModelSetting, 1)
        if row is None:
            return FormModelConfig(mode="off", url="", model="", plain_http_ok=False)
        mode = cast(Mode, row.mode) if row.confirmed_at is not None else "off"
        return FormModelConfig(
            mode=mode, url=row.url, model=row.model, plain_http_ok=row.plain_http_ok
        )


async def form_driver_enabled() -> bool:
    """Enable the driver for a confirmed mode or the existing decision endpoint."""
    config = await load_form_config()
    return config.mode != "off" or bool(settings.DECISION_MODEL_URL)


def address_problem(url: str, plain_http_ok: bool) -> str | None:
    """Why this address may not receive a form, without repeating it."""
    if not url or any(c.isspace() or unicodedata.category(c).startswith("C") for c in url):
        return "Use an HTTP or HTTPS address without spaces or control characters"
    if any(c in url for c in "\\?#"):
        return "The address must not contain a query, fragment or backslash"
    try:
        parsed = urlsplit(url)
        host, port = parsed.hostname, parsed.port
        if (
            parsed.scheme not in {"http", "https"}
            or not host
            or parsed.username is not None
            or parsed.password is not None
            or port == 0
            or parsed.netloc.endswith(":")
        ):
            return "Use an HTTP or HTTPS address with a host and no user information"
        if re.fullmatch(r"[\d.]+", host):
            ipaddress.IPv4Address(host)  # A mistyped number is no host name to confirm.
    except ValueError:
        return "The model address or port is invalid"
    if parsed.scheme == "https" or plain_http_ok or host == "localhost":
        return None
    try:
        address = ipaddress.ip_address(host)
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
            address = address.ipv4_mapped
        if (
            address.is_loopback
            or address in ipaddress.ip_network("100.64.0.0/10")
            or address in ipaddress.ip_network("fd7a:115c:a1e0::/48")
        ):
            return None
    except ValueError:
        pass
    return PLAIN_HTTP


def form_models(config: FormModelConfig) -> list:
    """Clients in the order of use. ValueError when the local address may not receive a form."""
    models = []
    if config.mode in {"auto", "local"}:
        if not config.url.strip() or not config.model.strip():
            raise ValueError("A local form model needs an address and model name")
        problem = address_problem(config.url, config.plain_http_ok)
        if problem:
            raise ValueError(problem)
        # Explicit values prevent the provider from falling back to hosted settings.
        key = settings.FORM_MODEL_API_KEY
        local = OpenAICompatClient(
            base_url=config.url,
            model=config.model,
            api_key=key.get_secret_value() if key and key.get_secret_value() else "not-needed",
        )
        # A redirect would carry the form to an address that was never checked.
        local._client = local._client.with_options(
            http_client=DefaultAsyncHttpxClient(follow_redirects=False)
        )
        models.append(local)
    if config.mode in {"auto", "claude"}:
        models.append(ClaudeCLIClient("sonnet"))
    return models


def usable_models(config: FormModelConfig) -> tuple[list, str]:
    """`form_models` for a job that must go on, and why the server is left out, or "".

    In "auto" a server that may not receive a form is one more that cannot help: Claude does it.
    """
    if config.mode == "off":
        return [], ""
    try:
        return form_models(config), ""
    except ValueError as exc:  # its messages never repeat the address
        if config.mode != "auto":
            raise
        return form_models(replace(config, mode="claude")), str(exc)
