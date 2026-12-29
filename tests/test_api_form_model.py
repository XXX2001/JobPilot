import json
from pathlib import Path
from unittest.mock import Mock

import pytest
from pydantic import SecretStr
from sqlalchemy import select
from starlette.requests import Request

from backend import database
from backend.api import form_model as api
from backend.applier.harness import form_config
from backend.config import settings
from backend.models import FormModelSetting, StoredAnswer


@pytest.fixture(autouse=True)
def fake_providers(monkeypatch):
    calls = []

    class Client:
        offered = ["test-model"]
        failure = None
        wrong_answer = False

        def __init__(self, model="sonnet", **kw):
            self.model = model
            self.kw = kw
            self._client = Mock()

        async def served_models(self):
            return self.offered

        async def complete_json(self, text, schema, image=None, timeout=45):
            calls.append((text, schema, image, timeout))
            if self.failure:
                raise self.failure
            facts = json.loads(
                text.split("Facts (id, meaning, value): ")[1].split("\n<page_data>")[0]
            )
            first = next(f for f in facts if f["meaning"] == "First name")
            return {
                "page_kind": "application_form",
                "operation": "TYPE_TEXT",
                "target": "1",
                "value_source": facts[1]["id"] if self.wrong_answer else first["id"],
            }

    monkeypatch.setattr(form_config, "OpenAICompatClient", Client)
    monkeypatch.setattr(form_config, "ClaudeCLIClient", Client)
    monkeypatch.setattr(api.shutil, "which", lambda _: "/fake/claude")
    return Client, calls


@pytest.mark.parametrize(
    "url,allowed",
    [
        ("https://example.test/v1", True),
        ("http://localhost:8000/v1", True),
        ("http://127.0.0.1/v1", True),
        ("http://[::1]/v1", True),
        ("http://100.64.0.1/v1", True),
        ("http://[fd7a:115c:a1e0::1]/v1", True),
        ("http://[::ffff:100.64.0.1]/v1", True),
        ("http://192.0.2.1/v1", False),
        ("http://example.test/v1", False),
        ("https://user@example.test", False),
        ("ftp://example.test", False),
        ("http://100.128.0.1/v1", False),
        ("https://example.test:bad", False),
        ("https://example.test:65536", False),
        ("https://example.test/?x=1", False),
        ("https://example.test/#x", False),
        ("https://example.test/?", False),
        ("https://example.test/#", False),
        ("https://example.test/\n", False),
        ("https://example.test/\\x", False),
        ("https:///v1", False),
    ],
)
def test_address_table(url, allowed):
    error = form_config.address_problem(url, False)
    assert (error is None) is allowed
    if error:
        assert url not in error


@pytest.mark.parametrize("host", ["192.0.2.300", "999.1.1.1", "1.2.3.4.5", "192.0.2.08"])
def test_mistyped_ipv4_is_invalid_and_not_a_question(host):
    for confirmed in (False, True):
        problem = form_config.address_problem(f"http://{host}:8000/v1", confirmed)
        assert problem == "The model address or port is invalid"


async def test_hidden_address_says_whether_it_uses_plain_http(test_app):
    payload = {"mode": "local", "url": "http://example.test/v1", "model": "test-model",
               "plain_http_ok": True}
    data = test_app.put("/api/form-model", json=payload).json()
    assert data["url"] is None and data["url_hidden"] and data["url_plain_http"]
    assert "example.test" not in str(data)
    data = test_app.put("/api/form-model", json={**payload, "url": "https://example.test"}).json()
    assert data["url_plain_http"] is False


def test_off_does_not_claim_that_nothing_is_sent(test_app):
    text = " ".join(test_app.get("/api/form-model").json()["what_is_sent"]["off"])
    assert "No form data is sent" not in text and "older form filler" in text


@pytest.mark.parametrize("mode", ["auto", "local", "claude"])
def test_the_screen_says_that_the_whole_cv_can_be_sent(test_app, mode):
    text = " ".join(test_app.get("/api/form-model").json()["what_is_sent"][mode])
    assert "your CV is sent as you stored it, with your contact details" in text


def test_plain_http_needs_second_yes(test_app):
    payload = {"mode": "local", "url": "http://example.test/v1", "model": "test-model"}
    assert test_app.put("/api/form-model", json=payload).status_code == 422
    assert (
        test_app.put("/api/form-model", json={**payload, "plain_http_ok": True}).status_code == 200
    )


def test_a_change_of_mode_keeps_the_yes_of_the_saved_address(test_app):
    """Live: going to Claude and back lost the permission, and the local server was refused."""
    payload = {"mode": "local", "url": "http://example.test/v1", "model": "test-model"}
    assert test_app.put(
        "/api/form-model", json={**payload, "plain_http_ok": True}).status_code == 200
    assert test_app.put("/api/form-model", json={"mode": "claude"}).status_code == 200
    assert test_app.put("/api/form-model", json={"mode": "local"}).status_code == 200
    # The yes was for that address: another one needs its own.
    other = {**payload, "url": "http://other.test/v1"}
    assert test_app.put("/api/form-model", json=other).status_code == 422


async def test_mode_stays_off_until_put(test_app):
    async with database.AsyncSessionLocal() as db:
        db.add(FormModelSetting(mode="local", url="https://example.test/v1", model="test-model"))
        await db.commit()
    response = test_app.get("/api/form-model").json()
    assert response["mode"] == "off" and response["reachable"] is None
    response = test_app.put("/api/form-model", json={"mode": "local"})
    assert response.status_code == 200
    data = response.json()
    assert data["mode"] == "local" and data["reachable"] is True and data["confirmed_at"]
    assert data["claude_model"] == "sonnet"
    assert set(data["what_is_sent"]) == {"off", "auto", "local", "claude"}


def test_hosted_key_never_passed(monkeypatch):
    constructor = Mock()
    monkeypatch.setattr(form_config, "OpenAICompatClient", constructor)
    monkeypatch.setattr(settings, "LLM_API_KEY", SecretStr("fake-hosted-key"))
    monkeypatch.setattr(settings, "FORM_MODEL_API_KEY", None)
    config = form_config.FormModelConfig("local", "https://example.test/v1", "test-model", False)
    form_config.form_models(config)
    assert constructor.call_args.kwargs["api_key"] == "not-needed"
    monkeypatch.setattr(settings, "FORM_MODEL_API_KEY", SecretStr("fake-form-key"))
    form_config.form_models(config)
    assert constructor.call_args.kwargs["api_key"] == "fake-form-key"


@pytest.mark.parametrize(
    "url,model",
    [
        ("http://example.test", "test-model"),
        ("", "test-model"),
        ("https://example.test", " "),
    ],
)
def test_unsafe_stored_row_refused(url, model):
    with pytest.raises(ValueError):
        form_config.form_models(form_config.FormModelConfig("auto", url, model, False))


@pytest.mark.parametrize(
    "mode,expected",
    [
        ("off", []),
        ("auto", ["test-model", "sonnet"]),
        ("local", ["test-model"]),
        ("claude", ["sonnet"]),
    ],
)
def test_client_order(mode, expected):
    config = form_config.FormModelConfig(mode, "https://example.test/v1", "test-model", False)
    assert [c.model for c in form_config.form_models(config)] == expected


@pytest.mark.parametrize(
    "peer,host,forwarded,visible",
    [
        ("127.0.0.1", "localhost:8000", None, True),
        ("::1", "[::1]:8000", None, True),
        ("192.0.2.1", "localhost", None, False),
        ("127.0.0.1", "example.test", None, False),
        ("127.0.0.1", "localhost", "forwarded", False),
        ("127.0.0.1", "localhost", "x-forwarded-for", False),
        ("127.0.0.1", "localhost", "x-real-ip", False),
    ],
)
async def test_address_visibility(peer, host, forwarded, visible):
    async with database.AsyncSessionLocal() as db:
        db.add(FormModelSetting(mode="off", url="https://example.test/v1", model="test-model"))
        await db.commit()
    headers = [(b"host", host.encode())]
    if forwarded:
        headers.append((forwarded.encode(), b""))
    request = Request({"type": "http", "client": (peer, 1), "headers": headers})
    result = await api.get_form_model(request)
    assert result["url"] == ("https://example.test/v1" if visible else None)
    assert result["url_hidden"] is (not visible)


@pytest.mark.parametrize("failure", ["success", "wrong_model", "wrong_answer", "timeout"])
async def test_test_route_uses_invented_facts_and_saves_nothing(test_app, fake_providers, failure):
    client, calls = fake_providers
    if failure == "wrong_model":
        client.offered = ["other-model"]
    if failure == "wrong_answer":
        client.wrong_answer = True
    if failure == "timeout":
        client.failure = TimeoutError("private address https://example.test")
    async with database.AsyncSessionLocal() as db:
        db.add(
            StoredAnswer(
                meaning="Secret fact",
                value="private-owner-value",
                answer_class="fact",
                source="owner",
            )
        )
        await db.commit()
    result = test_app.post(
        "/api/form-model/test",
        json={
            "mode": "auto",
            "url": "https://example.test/v1",
            "model": "test-model",
        },
    )
    assert result.status_code == 200
    data = result.json()
    assert data["ok"] is (failure == "success")
    assert [r["provider"] for r in data["results"]] == ["local", "claude"]
    for r in data["results"]:
        assert r["seconds"] >= 0
        assert not r["error"] or (len(r["error"]) <= 200 and "example.test" not in r["error"])
    for text, schema, image, timeout in calls:
        assert "private-owner-value" not in text and "Secret fact" not in text
        assert image.startswith(b"\x89PNG") and timeout == 45
    assert len(calls) == (1 if failure == "wrong_model" else 2)
    async with database.AsyncSessionLocal() as db:
        assert await db.get(FormModelSetting, 1) is None
        assert len(list(await db.scalars(select(StoredAnswer)))) == 1


async def test_test_uses_unconfirmed_saved_mode(test_app):
    async with database.AsyncSessionLocal() as db:
        db.add(FormModelSetting(mode="local", url="https://example.test/v1", model="test-model"))
        await db.commit()
    assert test_app.post("/api/form-model/test").json()["ok"] is True
    assert test_app.get("/api/form-model").json()["mode"] == "off"


def test_setup_validation(test_app):
    assert test_app.post("/api/form-model/test").status_code == 422
    assert test_app.put("/api/form-model", json={"mode": "local"}).status_code == 422
    assert test_app.put("/api/form-model", json={"mode": "off", "extra": 1}).status_code == 422
    assert (
        test_app.put(
            "/api/form-model",
            json={
                "mode": "off",
                "url": "ftp://example.test",
            },
        ).status_code
        == 422
    )


@pytest.mark.parametrize(
    "error_type",
    ["LLMCallFailed", "LLMRateLimitError", "LLMJSONError", "FormModelError", "OSError"],
)
def test_provider_errors_give_the_reason_without_the_address(test_app, fake_providers, error_type):
    from backend.applier.harness.form_model import FormModelError
    from backend.llm import base

    errors = {"FormModelError": FormModelError, "OSError": OSError}
    exception = errors.get(error_type) or getattr(base, error_type)
    fake_providers[0].failure = exception("https://example.test/v1 answered HTTP 401")
    payload = {"mode": "local", "url": "https://example.test/v1", "model": "test-model"}
    response = test_app.post("/api/form-model/test", json=payload)
    assert response.status_code == 200
    result = response.json()
    assert result["ok"] is False
    assert "example.test" not in response.text
    if error_type != "OSError":
        assert "HTTP 401" in result["results"][0]["error"]


async def test_checks_release_db_session(test_app, fake_providers, monkeypatch):
    from contextlib import asynccontextmanager

    factory = database.AsyncSessionLocal
    active = []

    @asynccontextmanager
    async def tracked():
        async with factory() as db:
            active.append(db)
            try:
                yield db
            finally:
                active.remove(db)

    async def served_models(self):
        assert not any(db.in_transaction() for db in active)
        return ["test-model"]

    monkeypatch.setattr(database, "AsyncSessionLocal", tracked)
    monkeypatch.setattr(fake_providers[0], "served_models", served_models)
    payload = {"mode": "local", "url": "https://example.test/v1", "model": "test-model"}
    assert test_app.put("/api/form-model", json=payload).status_code == 200
    assert test_app.get("/api/form-model").json()["reachable"] is True
    assert test_app.post("/api/form-model/test").json()["ok"] is True


async def test_redirect_is_not_followed_and_address_is_not_logged(monkeypatch, caplog):
    import httpx

    from backend.llm.base import LLMCallFailed
    from backend.llm.providers.openai_compat import OpenAICompatClient

    seen = []

    async def answer(self, request):
        seen.append(request.url.scheme)
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"object": "list", "data": []}, request=request)
        return httpx.Response(
            307, headers={"location": "http://other.example.test/v1"}, request=request
        )

    monkeypatch.setattr(form_config, "OpenAICompatClient", OpenAICompatClient)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", answer)
    caplog.set_level("DEBUG")
    config = form_config.FormModelConfig("local", "https://model.example.test/v1", "m", False)
    [client] = form_config.form_models(config)
    assert await client.served_models() == []
    with pytest.raises(LLMCallFailed, match="HTTP 307"):
        await client.complete_json("invented", {"type": "object"})
    assert seen == ["https", "https"]
    assert "example.test" not in caplog.text and "invented" not in caplog.text


def test_claude_output_is_not_repeated(test_app, fake_providers):
    from backend.llm.base import LLMCallFailed

    fake_providers[0].failure = LLMCallFailed("mira@example.test: invalid API key abc-invented")
    text = test_app.post("/api/form-model/test", json={"mode": "claude"}).text
    assert "Claude is not signed in" in text
    assert "mira" not in text and "abc-invented" not in text


def _save(app, mode, model):
    body = {"mode": mode, "url": "https://example.test/v1", "model": model}
    return app.put("/api/form-model", json=body)


def test_local_mode_refuses_a_model_that_the_server_does_not_offer(test_app):
    response = _save(test_app, "local", "wrong-name")
    assert response.status_code == 422 and "not offered" in response.json()["detail"]
    assert test_app.get("/api/form-model").json()["mode"] == "off"


def test_local_mode_refuses_a_model_that_fails_the_test(test_app, fake_providers):
    fake_providers[0].wrong_answer = True
    assert _save(test_app, "local", "test-model").status_code == 422
    assert test_app.get("/api/form-model").json()["mode"] == "off"


def test_auto_mode_saves_an_unreachable_model_with_a_warning(test_app):
    data = _save(test_app, "auto", "wrong-name").json()
    assert data["mode"] == "auto" and data["filling"] == "Claude (sonnet)"
    assert data["warning"] == (
        "Your server does not offer the saved model: Claude is filling the forms")
    assert test_app.get("/api/form-model").json()["warning"] == data["warning"]


def test_auto_mode_warns_after_a_failed_test_of_an_offered_model(test_app, fake_providers):
    fake_providers[0].wrong_answer = True
    data = _save(test_app, "auto", "test-model").json()
    assert data["warning"].startswith("Your server failed the form test")
    assert test_app.post("/api/form-model/test", json={
        "mode": "auto", "url": "https://other.example.test", "model": "test-model"}).status_code == 200
    assert test_app.get("/api/form-model").json()["warning"] == data["warning"]
    stored = json.loads((Path(settings.jobpilot_data_dir) / "choices.json").read_text())
    assert stored["failed_form_test"]["model"] == "test-model"  # it survives a restart
    fake_providers[0].wrong_answer = False
    data = _save(test_app, "auto", "test-model").json()
    assert data["warning"] is None and data["filling"] == "test-model"


def test_models_of_the_typed_and_of_the_saved_address(test_app):
    body = {"url": "https://example.test/v1"}
    found = test_app.post("/api/form-model/models", json=body).json()
    assert found == {"models": ["test-model"], "error": None}
    assert test_app.post("/api/form-model/models", json={}).status_code == 422
    _save(test_app, "local", "test-model")
    assert test_app.post("/api/form-model/models", json={}).json() == found
    bad = {"url": "http://example.test/v1"}
    assert test_app.post("/api/form-model/models", json=bad).status_code == 422
    listed = test_app.get("/api/settings/models?role=llm").json()
    assert listed == {"base_url": None, "models": ["test-model"], "error": None}
