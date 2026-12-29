"""Routes for choosing and testing the form model."""

import asyncio
import ipaddress
import re
import shutil
import time
from io import BytesIO
from typing import Annotated, cast
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request
from PIL import Image, ImageDraw
from pydantic import BaseModel, ConfigDict, StringConstraints

from backend import database
from backend.llm import usage
from backend.api.answers import PrivateValidationRoute
from backend.api.deps import DBSession
from backend.applier.harness.form_config import (
    PLAIN_HTTP,
    FormModelConfig,
    Mode,
    address_problem,
    form_models,
    load_form_config,
)
from backend.applier.harness.form_model import (
    _ADDRESS,
    Fact,
    FormModelError,
    build_question,
    parse_step,
)
from backend.applier.harness.marks import draw_marks
from backend.browser import choices
from backend.config import settings
from backend.llm.base import LLMCallFailed, LLMJSONError, LLMRateLimitError
from backend.models import FormModelSetting
from backend.utils.time import naive_utc_now

router = APIRouter(
    prefix="/api/form-model",
    tags=["form-model"],
    redirect_slashes=False,
    route_class=PrivateValidationRoute,
)

_DATA_SENT = [
    "Form text and questions are sent.",
    "Screenshots are sent with password and code fields blacked out.",
    "Stored answers and profile details are sent.",
    "When a form asks an open question, your CV is sent as you stored it, with your contact "
    "details, to write the answer.",
    "New postings, your criteria and the text of your CV, with contact details removed as far as "
    "they can be recognised, are sent in the background to choose jobs for the shortlist.",
]
WHAT_IS_SENT = {
    "off": [
        "The form model receives nothing.",
        "If you start an application, the older form filler sends the form and your details to your "
        "writing model and, when that is not enough, to your browser model.",
        "If DECISION_MODEL_URL is set, the form and your details go to that decision model instead, "
        "and open questions go to your writing model with your CV as you stored it.",
        "The shortlist uses your writing model: it receives new postings, your criteria and the "
        "text of your CV, with contact details removed as far as they can be recognised.",
    ],
    "auto": [
        *_DATA_SENT,
        "Data goes to your configured server first, then through your Claude "
        "account if that server cannot continue.",
    ],
    "local": [*_DATA_SENT, "Data goes to your configured server."],
    "claude": [*_DATA_SENT, "Data goes to Claude through your Claude account."],
}
_NOT_OFFERED = "The configured model is not offered by the server"
_FAILURES = (LLMCallFailed, LLMRateLimitError, LLMJSONError, FormModelError, TimeoutError, OSError)

_CLAUDE_REASONS = (
    (r"timed out", "timed out"),
    (r"could not start", "Claude is not installed"),
    (r"log ?in|sign ?in|auth|api key|credential", "Claude is not signed in"),
    (r"limit|quota|overloaded", "Claude has reached a usage limit"),
)


class FormInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Mode
    url: Annotated[str, StringConstraints(max_length=2048)] | None = None
    model: Annotated[str, StringConstraints(max_length=200)] | None = None
    plain_http_ok: bool = False


class ModelsInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: Annotated[str, StringConstraints(max_length=2048)] | None = None
    plain_http_ok: bool = False


async def served(url: str, plain_http_ok: bool) -> tuple[list[str], str | None]:
    """The model ids that the server at *url* reports, or why there are none."""
    try:
        client = form_models(FormModelConfig("local", url, "-", plain_http_ok))[0]
        async with asyncio.timeout(4):
            models = await client.served_models()
    except ValueError as exc:
        return [], str(exc)
    except _FAILURES as exc:
        return [], _failure(exc)
    return models, None if models else "The server offers no model"


def _now_filling(config, reachable, error, claude):
    """Which model fills forms now, and what to warn about."""
    if config.mode == "off":
        return None, None
    if config.mode == "claude":
        return ("Claude (sonnet)" if claude else None), None
    backup = config.mode == "auto" and claude
    then = "Claude is filling the forms" if backup else "no model is filling the forms"
    if not reachable:
        what = ("does not offer the saved model" if error == _NOT_OFFERED else "is not answering")
        return ("Claude (sonnet)" if backup else None), f"Your server {what}: {then}"
    failed = choices.failed_form_test(config.url, config.model)
    warning = f"Your server failed the form test: {failed}" if failed else None
    return config.model, warning


def _stored(row):
    if row is None:
        return FormModelConfig("off", "", "", False)
    return FormModelConfig(cast(Mode, row.mode), row.url, row.model, row.plain_http_ok)


def _proposed(body, saved):
    config = FormModelConfig(
        body.mode,
        saved.url if body.url is None else body.url,
        saved.model if body.model is None else body.model.strip(),
        # The permission belongs to the saved address: a change of mode alone keeps it.
        body.plain_http_ok or (body.url is None and saved.plain_http_ok),
    )
    if body.url is not None or config.mode in {"auto", "local"}:
        problem = address_problem(config.url, config.plain_http_ok)
        if problem:
            raise HTTPException(422, problem)
    if config.mode in {"auto", "local"} and not config.model.strip():
        raise HTTPException(422, "A local form model needs a model name")
    return config


def _loopback(host):
    if host == "localhost":
        return True
    try:
        address = ipaddress.ip_address(host)
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
            address = address.ipv4_mapped
        return address.is_loopback
    except ValueError:
        return False


def _local_caller(request):
    if not request.client or not _loopback(request.client.host):
        return False
    if any(key in request.headers for key in ("forwarded", "x-forwarded-for", "x-real-ip")):
        return False
    try:
        host = urlsplit("//" + request.headers.get("host", ""))
        return bool(host.hostname and host.username is None and _loopback(host.hostname))
    except ValueError:
        return False


def _failure(exc, provider="local"):
    """Say why it failed ("HTTP 401", "please log in") without showing the address."""
    if isinstance(exc, TimeoutError):
        return "The form model timed out"
    if isinstance(exc, (LLMCallFailed, LLMRateLimitError, LLMJSONError, FormModelError)):
        text = str(exc)
        if provider == "claude" and isinstance(exc, LLMCallFailed):
            # The program's own output may hold an account name, a path or a key.
            text = next(
                (reason for pattern, reason in _CLAUDE_REASONS if re.search(pattern, text, re.I)),
                "Claude could not answer",
            )
        return f"The form model failed: {_ADDRESS.sub('[address]', text)}"[:200]
    return "The form model could not be reached"


async def _offered(client):
    async with asyncio.timeout(4):
        return client.model in await client.served_models()


@router.get("")
async def get_form_model(request: Request):
    config = await load_form_config()
    async with database.AsyncSessionLocal() as db:
        row = await db.get(FormModelSetting, 1)
        confirmed_at = row.confirmed_at if row else None
    available = shutil.which("claude") is not None
    reachable, error = None, None
    if config.mode in {"auto", "local"}:
        try:
            reachable = await _offered(form_models(config)[0])
            if not reachable:
                error = _NOT_OFFERED
        except ValueError as exc:
            reachable, error = False, str(exc)
        except _FAILURES as exc:
            reachable, error = False, _failure(exc)
    elif config.mode == "claude":
        reachable = available
        if not available:
            error = "Claude is not installed"
    visible = _local_caller(request)
    filling, warning = _now_filling(config, reachable, error, available)
    return {
        "mode": config.mode,
        "model": config.model,
        "claude_model": "sonnet",
        "confirmed_at": confirmed_at,
        "plain_http_ok": config.plain_http_ok,
        "key_set": bool(
            settings.FORM_MODEL_API_KEY and settings.FORM_MODEL_API_KEY.get_secret_value()
        ),
        "reachable": reachable,
        "error": error,
        "filling": filling,
        "warning": warning,
        "claude_available": available,
        "what_is_sent": WHAT_IS_SENT,
        "url": config.url if visible else None,
        "url_hidden": bool(config.url and not visible),
        # Says how the hidden address is reached, not where it is.
        "url_plain_http": address_problem(config.url, False) == PLAIN_HTTP,
    }


@router.put("")
async def put_form_model(body: FormInput, request: Request, db: DBSession):
    row = await db.get(FormModelSetting, 1)
    config = _proposed(body, _stored(row))
    if config.mode in {"auto", "local"}:
        await db.close()  # The test can take a while.
        failed = (await _try("local", form_models(config)[0]))["error"]
        choices.remember_form_test(config.url, config.model, failed)
        if failed and config.mode == "local":
            raise HTTPException(422, f"Not saved: {failed}")
        row = await db.get(FormModelSetting, 1)
    if row is None:
        row = FormModelSetting(id=1)
        db.add(row)
    row.mode, row.url, row.model = config.mode, config.url, config.model
    row.plain_http_ok, row.confirmed_at = config.plain_http_ok, naive_utc_now()
    await db.commit()
    await db.close()
    return await get_form_model(request)


def _trial():
    snap = {
        "url": "",
        "title": "Invented application",
        "text": "First name",
        "actions": [
            {
                "id": "e1",
                "node": 1,
                "frame": 0,
                "kind": "fill",
                "type": "text",
                "label": "First name",
                "box": [30, 45, 240, 30],
            }
        ],
    }
    facts = [
        Fact("trial_first_name", "First name", "Mira"),
        Fact("trial_last_name", "Last name", "Fable"),
    ]
    image = Image.new("RGB", (320, 120), "white")
    draw = ImageDraw.Draw(image)
    draw.text((30, 20), "First name", fill="black")
    draw.rectangle((30, 45, 270, 75), outline="black")
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return snap, facts, draw_marks(buffer.getvalue(), snap, scale=1)


@router.post("/models")
async def server_models(body: ModelsInput):
    """The model ids of your server: of the typed address, or of the saved one."""
    async with database.AsyncSessionLocal() as db:
        saved = _stored(await db.get(FormModelSetting, 1))
    url = saved.url if body.url is None else body.url
    plain_http_ok = body.plain_http_ok or (body.url is None and saved.plain_http_ok)
    problem = address_problem(url, plain_http_ok)
    if problem:
        raise HTTPException(422, problem)
    models, error = await served(url, plain_http_ok)
    return {"models": models, "error": error}


async def _try(provider, client):
    """One model on the invented page."""
    snap, facts, image = _trial()
    text, schema, targets = build_question(snap, "Fill the first name field", facts, [], set())
    started = time.perf_counter()
    error = None
    try:
        if provider == "local" and not await _offered(client):
            error = _NOT_OFFERED
        else:
            async with asyncio.timeout(45):
                with usage.purpose("connection test"):
                    answer = await client.complete_json(text, schema, image=image, timeout=45)
            step = parse_step(answer, schema, targets, facts, client.model, 0)
            if (
                step.operation != "TYPE_TEXT"
                or step.action != snap["actions"][0]
                or step.fact_id != facts[0].id
            ):
                error = "The form model did not return the expected answer"
    except _FAILURES as exc:
        error = _failure(exc, provider)
    return {
        "provider": provider,
        "model": client.model,
        "ok": error is None,
        "error": error,
        "seconds": round(time.perf_counter() - started, 3),
    }


@router.post("/test")
async def test_form_model(body: FormInput | None = None):
    async with database.AsyncSessionLocal() as db:
        saved = _stored(await db.get(FormModelSetting, 1))
    config = _proposed(body, saved) if body else saved
    if config.mode == "off":
        raise HTTPException(422, "Choose a form model to test")
    try:
        clients = form_models(config)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    providers = ["local", "claude"] if config.mode == "auto" else [config.mode]
    results = [await _try(provider, client) for provider, client in zip(providers, clients)]
    # Only about the saved choice: a try of another one says nothing about it.
    if config.mode != "claude" and (config.url, config.model) == (saved.url, saved.model):
        choices.remember_form_test(config.url, config.model, results[0]["error"])
    return {"ok": all(result["ok"] for result in results), "results": results}
