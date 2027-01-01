# pyright: basic
"""Routes for choosing and testing the form model."""

from __future__ import annotations

import asyncio
import re
import shutil
import time
from datetime import datetime
from io import BytesIO
from typing import Annotated, Any, Literal, cast

from fastapi import APIRouter, HTTPException, Request
from PIL import Image, ImageDraw
from pydantic import BaseModel, ConfigDict, StringConstraints

from backend import database
from backend.api.access import asked_on_this_computer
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
from backend.llm import usage
from backend.llm.base import LLMCallFailed, LLMJSONError, LLMRateLimitError
from backend.llm.providers.cli_agents import ClaudeCLIClient
from backend.llm.providers.openai_compat import OpenAICompatClient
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
        "If you start an application, the older form filler sends the form and your details to "
        "your writing model and, when that is not enough, to your browser model.",
        "If DECISION_MODEL_URL is set, the form and your details go to that decision model "
        "instead, and open questions go to your writing model with your CV as you stored it.",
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
Provider = Literal["local", "claude"]
FormModel = OpenAICompatClient | ClaudeCLIClient


class ServerInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: Annotated[str, StringConstraints(max_length=2048)] | None = None
    plain_http_ok: bool = False


class FormInput(ServerInput):
    mode: Mode
    model: Annotated[str, StringConstraints(max_length=200)] | None = None


class ServerModels(BaseModel):
    models: list[str]
    error: str | None


class FormModelOut(BaseModel):
    mode: Mode
    model: str
    claude_model: str = "sonnet"
    confirmed_at: datetime | None
    plain_http_ok: bool
    key_set: bool
    reachable: bool | None
    error: str | None
    filling: str | None  # the model that fills forms now
    warning: str | None
    claude_available: bool
    what_is_sent: dict[str, list[str]] = WHAT_IS_SENT
    url: str | None  # only for a page on this computer
    url_hidden: bool
    url_plain_http: bool  # how the hidden address is reached, not where it is


class TrialOut(BaseModel):
    provider: Provider
    model: str
    ok: bool
    error: str | None
    seconds: float


class TestOut(BaseModel):
    ok: bool
    results: list[TrialOut]


def _failure(exc: Exception, provider: Provider = "local") -> str:
    """Why it failed ("HTTP 401", "please log in"), without the address."""
    match exc:
        case TimeoutError():
            return "The form model timed out"
        case LLMCallFailed() if provider == "claude":
            # The program's own output may hold an account name, a path or a key.
            text = next(
                (why for pattern, why in _CLAUDE_REASONS if re.search(pattern, str(exc), re.I)),
                "Claude could not answer",
            )
        case OSError():
            return "The form model could not be reached"
        case _:
            text = _ADDRESS.sub("[address]", str(exc))
    return f"The form model failed: {text}"[:200]


async def _names(config: FormModelConfig) -> ServerModels:
    """The model ids that the server reports, or why there are none."""
    try:
        client = form_models(config)[0]
        async with asyncio.timeout(4):
            return ServerModels(models=await client.served_models(), error=None)
    except ValueError as exc:
        return ServerModels(models=[], error=str(exc))
    except _FAILURES as exc:
        return ServerModels(models=[], error=_failure(exc))


async def served(url: str, plain_http_ok: bool) -> ServerModels:
    found = await _names(FormModelConfig("local", url, "-", plain_http_ok))
    if not found.models and found.error is None:
        found.error = "The server offers no model"
    return found


async def _missing(config: FormModelConfig) -> str | None:
    """Why the saved model of the server cannot be used now."""
    found = await _names(config)
    return found.error or (None if config.model in found.models else _NOT_OFFERED)


def _stored(row: FormModelSetting | None) -> FormModelConfig:
    if row is None:
        return FormModelConfig("off", "", "", False)
    return FormModelConfig(cast(Mode, row.mode), row.url, row.model, row.plain_http_ok)


async def _saved() -> FormModelConfig:
    """Without a session that stays open: asking a model can take a while."""
    async with database.AsyncSessionLocal() as db:
        return _stored(await db.get(FormModelSetting, 1))


def _address(body: ServerInput, saved: FormModelConfig) -> tuple[str, bool]:
    """The typed address, else the saved one. The permission for plain HTTP belongs to the
    saved address: a change of mode alone keeps it."""
    if body.url is not None:
        return body.url, body.plain_http_ok
    return saved.url, body.plain_http_ok or saved.plain_http_ok


def _check_address(url: str, plain_http_ok: bool) -> None:
    if problem := address_problem(url, plain_http_ok):
        raise HTTPException(422, problem)


def _proposed(body: FormInput, saved: FormModelConfig) -> FormModelConfig:
    url, plain_http_ok = _address(body, saved)
    model = saved.model if body.model is None else body.model.strip()
    uses_server = body.mode in ("auto", "local")
    if uses_server or body.url is not None:
        _check_address(url, plain_http_ok)
    if uses_server and not model.strip():
        raise HTTPException(422, "A local form model needs a model name")
    return FormModelConfig(body.mode, url, model, plain_http_ok)


async def _status(config: FormModelConfig, confirmed_at: datetime | None, *, show: bool
                  ) -> FormModelOut:
    claude = shutil.which("claude") is not None
    reachable: bool | None = None
    error = filling = warning = None
    match config.mode:
        case "off":
            pass
        case "claude":
            reachable = claude
            error = None if claude else "Claude is not installed"
            filling = "Claude (sonnet)" if claude else None
        case "auto" | "local":
            error = await _missing(config)
            reachable = error is None
            if error is None:
                filling = config.model
                failed = choices.failed_form_test(config.url, config.model)
                warning = f"Your server failed the form test: {failed}" if failed else None
            else:
                filling = "Claude (sonnet)" if claude and config.mode == "auto" else None
                what = "does not offer the saved model" if error == _NOT_OFFERED else (
                    "is not answering")
                then = "Claude" if filling else "no model"
                warning = f"Your server {what}: {then} is filling the forms"
    key = settings.FORM_MODEL_API_KEY
    return FormModelOut(
        mode=config.mode, model=config.model, confirmed_at=confirmed_at,
        plain_http_ok=config.plain_http_ok, key_set=bool(key and key.get_secret_value()),
        reachable=reachable, error=error, filling=filling, warning=warning,
        claude_available=claude,
        url=config.url if show else None, url_hidden=bool(config.url and not show),
        url_plain_http=address_problem(config.url, False) == PLAIN_HTTP,
    )


@router.get("")
async def get_form_model(request: Request) -> FormModelOut:
    async with database.AsyncSessionLocal() as db:
        row = await db.get(FormModelSetting, 1)
    return await _status(
        await load_form_config(), row.confirmed_at if row else None,
        show=asked_on_this_computer(request),
    )


@router.put("")
async def put_form_model(body: FormInput, request: Request, db: DBSession) -> FormModelOut:
    config = _proposed(body, await _saved())
    if config.mode in ("auto", "local"):
        failed = (await _try("local", config, form_models(config)[0])).error
        choices.remember_form_test(config.url, config.model, failed)
        if failed and config.mode == "local":
            raise HTTPException(422, f"Not saved: {failed}")
    confirmed_at = naive_utc_now()
    await db.merge(FormModelSetting(
        id=1, mode=config.mode, url=config.url, model=config.model,
        plain_http_ok=config.plain_http_ok, confirmed_at=confirmed_at,
    ))
    await db.commit()
    await db.close()
    return await _status(config, confirmed_at, show=asked_on_this_computer(request))


@router.post("/models")
async def server_models(body: ServerInput) -> ServerModels:
    """The model ids of your server: of the typed address, or of the saved one."""
    url, plain_http_ok = _address(body, await _saved())
    _check_address(url, plain_http_ok)
    return await served(url, plain_http_ok)


def _trial() -> tuple[dict[str, Any], list[Fact], bytes]:
    """An invented page with one field, and what the applicant would answer."""
    field = dict(id="e1", node=1, frame=0, kind="fill", type="text", label="First name",
                 box=[30, 45, 240, 30])
    snap = dict(url="", title="Invented application", text="First name", actions=[field])
    facts = [Fact("trial_first_name", "First name", "Mira"),
             Fact("trial_last_name", "Last name", "Fable")]
    image = Image.new("RGB", (320, 120), "white")
    draw = ImageDraw.Draw(image)
    draw.text((30, 20), "First name", fill="black")
    draw.rectangle((30, 45, 270, 75), outline="black")
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return snap, facts, draw_marks(buffer.getvalue(), snap, scale=1)


async def _wrong(client: FormModel) -> str | None:
    """Ask one question about the invented page; what is wrong with the answer."""
    snap, facts, image = _trial()
    text, schema, targets = build_question(snap, "Fill the first name field", facts, [], set())
    async with asyncio.timeout(45):
        with usage.purpose("connection test"):
            answer = await client.complete_json(text, schema, image=image, timeout=45)
    step = parse_step(answer, schema, targets, facts, client.model, 0)
    right = ("TYPE_TEXT", snap["actions"][0], facts[0].id)
    if (step.operation, step.action, step.fact_id) != right:
        return "The form model did not return the expected answer"
    return None


async def _try(provider: Provider, config: FormModelConfig, client: FormModel) -> TrialOut:
    started = time.perf_counter()
    error = await _missing(config) if provider == "local" else None
    if error is None:
        try:
            error = await _wrong(client)
        except _FAILURES as exc:
            error = _failure(exc, provider)
    return TrialOut(
        provider=provider, model=client.model, ok=error is None, error=error,
        seconds=round(time.perf_counter() - started, 3),
    )


@router.post("/test")
async def test_form_model(body: FormInput | None = None) -> TestOut:
    saved = await _saved()
    config = _proposed(body, saved) if body else saved
    if config.mode == "off":
        raise HTTPException(422, "Choose a form model to test")
    try:
        clients = form_models(config)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    providers: list[Provider] = ["local", "claude"] if config.mode == "auto" else [config.mode]
    results = [await _try(name, config, client)
               for name, client in zip(providers, clients, strict=True)]
    # Only about the saved choice: a try of another one says nothing about it.
    if config.mode != "claude" and (config.url, config.model) == (saved.url, saved.model):
        choices.remember_form_test(config.url, config.model, results[0].error)
    return TestOut(ok=all(result.ok for result in results), results=results)
