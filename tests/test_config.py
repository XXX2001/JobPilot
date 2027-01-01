"""The settings: what the environment gives, what an empty value means, what stops the start."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from backend.config import Settings

PROVIDER_NAMES = (
    "LLM_PROVIDER", "LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL", "LLM_CLI_MODEL",
    "BROWSER_LLM_PROVIDER", "BROWSER_LLM_BASE_URL", "BROWSER_LLM_API_KEY",
    "OPENAI_API_KEY", "ANTHROPIC_API_KEY",
)


@pytest.fixture
def read(monkeypatch, tmp_path):
    """Settings from these variables alone; no CLI is on the PATH."""
    monkeypatch.setenv("PATH", str(tmp_path))
    for name in PROVIDER_NAMES:
        monkeypatch.delenv(name, raising=False)

    def settings(**env):
        for name, value in env.items():
            monkeypatch.setenv(name, value)
        return Settings(_env_file=None)

    return settings


@pytest.mark.parametrize("name, text, attribute, value", [
    ("JOBPILOT_SCRAPER_HEADLESS", "false", "jobpilot_scraper_headless", False),
    ("LLM_PROVIDER", "Claude", "LLM_PROVIDER", "claude"),
    ("LLM_PROVIDER", "", "LLM_PROVIDER", "auto"),
    ("SIGNED_IN_SITES", "LinkedIn, indeed,,linkedin", "SIGNED_IN_SITES", ("linkedin", "indeed")),
    ("SIGNED_IN_SITES", "", "SIGNED_IN_SITES", ()),
    ("CHROME_SEARCH_SITES", "", "CHROME_SEARCH_SITES", ()),
    ("CHROME_SEARCH_SITES", "Indeed", "CHROME_SEARCH_SITES", ("indeed",)),
    ("BOARD_GAP_SECONDS", "10,20", "BOARD_GAP_SECONDS", (10, 20)),
    ("BOARD_GAP_SECONDS", "", "BOARD_GAP_SECONDS", (480, 720)),
    ("FORM_MODEL_API_KEY", "", "FORM_MODEL_API_KEY", None),
])
def test_what_a_variable_becomes(read, name, text, attribute, value):
    assert getattr(read(**{name: text}), attribute) == value


@pytest.mark.parametrize("name, text", [
    ("LLM_PROVIDER", "bogus"),
    ("SIGNED_IN_SITES", "linkedin,monster"),
    ("CHROME_SEARCH_SITES", "linkedin,monster"),
    ("BOARD_GAP_SECONDS", "20,10"),
    ("BOARD_GAP_SECONDS", "10"),
])
def test_a_value_that_does_not_fit_is_refused_by_name(read, name, text):
    with pytest.raises(ValidationError, match=name):
        read(**{name: text})


@pytest.mark.parametrize("env, problem", [
    ({"LLM_PROVIDER": "openai", "LLM_BASE_URL": "http://localhost:8080/v1"}, None),
    ({"LLM_PROVIDER": "openai", "OPENAI_API_KEY": "sk-test"}, None),
    ({"LLM_PROVIDER": "openai", "OPENAI_API_KEY": "placeholder"}, "LLM_BASE_URL"),
    ({"LLM_PROVIDER": "anthropic"}, "ANTHROPIC_API_KEY"),
    ({"LLM_PROVIDER": "claude"}, "claude on PATH"),
    ({"LLM_PROVIDER": "auto"}, None),
    ({"LLM_PROVIDER": "openai", "OPENAI_API_KEY": "k", "BROWSER_LLM_PROVIDER": "bogus"}, None),
])
def test_only_what_the_chosen_writer_needs_is_required(read, env, problem):
    problems = read(**env).validate_runtime_config()
    assert problems == [] if problem is None else problem in problems[0]


def test_names_of_an_older_version_do_not_stop_the_app(read, tmp_path):
    (tmp_path / ".env").write_text(
        "EMBEDDING_PROVIDER=anthropic\nADZUNA_APP_KEY=old\nSERPAPI_KEY=old\nOPENAI_API_KEY=new\n")
    read()
    settings = Settings(_env_file=tmp_path / ".env")
    assert settings.OPENAI_API_KEY.get_secret_value() == "new"
    assert "new" not in repr(settings)
