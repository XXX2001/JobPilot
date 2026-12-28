"""The owner's remembered Chrome profile and sites: one rule, one file, no everyday profile."""

from pathlib import Path

import pytest

from backend.browser import choices, chrome
from backend.config import settings


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    (tmp_path / ".config/google-chrome/Default").mkdir(parents=True)
    return tmp_path


def test_a_remembered_choice_replaces_env_and_the_last_one_wins(monkeypatch):
    monkeypatch.setitem(settings.__dict__, "SIGNED_IN_SITES", ("indeed",))
    assert choices.signed_in_sites() == ("indeed",)
    choices.remember_sites(["wttj", "linkedin"])
    assert choices.signed_in_sites() == ("linkedin", "wttj")
    choices.remember_sites([])  # "none" also replaces .env
    assert choices.signed_in_sites() == ()
    assert not chrome.signed_in_site_enabled("indeed")


def test_an_unreadable_file_switches_every_site_off(monkeypatch):
    monkeypatch.setitem(settings.__dict__, "SIGNED_IN_SITES", ("indeed",))
    choices._file().write_text("{not json")
    assert choices.signed_in_sites() == ()
    assert choices.chrome_profile() is None


def test_unknown_remembered_sites_are_ignored():
    choices._write(sites=["linkedin", "monster"])
    assert choices.signed_in_sites() == ("linkedin",)


@pytest.mark.parametrize("text,sites", [
    ("all", choices.SITES), ("none", ()), (" Indeed , linkedin", ("linkedin", "indeed")),
])
def test_parse_sites(text, sites):
    assert choices.parse_sites(text) == sites


@pytest.mark.parametrize("text", ["", ",", "all,none", "linkedin,all", "monster"])
def test_parse_sites_refuses(text):
    with pytest.raises(ValueError):
        choices.parse_sites(text)


def test_profile_is_kept_beside_the_sites(home):
    choices.remember_sites(["wttj"])
    choices.remember_profile(choices.check_profile(home / "jobs"))
    assert chrome.chrome_dir() == home / "jobs"
    assert choices.signed_in_sites() == ("wttj",)


def test_a_container_keeps_its_own_profile(home, monkeypatch):
    choices.remember_profile(home / "jobs")
    monkeypatch.setattr(settings, "JOBPILOT_CHROME_VIEW_URL", "http://127.0.0.1:6080/")
    assert chrome.chrome_dir().name == "jobpilot-chrome"


def test_everyday_profiles(home):
    (home / "link").symlink_to(home / ".config")
    for path in (".config/google-chrome", ".config/google-chrome/Default", ".config",
                 "link/google-chrome", ".", "/", ".config/chromium",
                 "Library/Application Support/Google/Chrome"):
        assert choices.is_everyday_profile(home / path), path
    for path in ("jobs", ".config/jobpilot", ".config/google-chrome-jobpilot"):
        assert not choices.is_everyday_profile(home / path), path


def test_a_folder_that_became_a_link_is_never_started_or_used(home, monkeypatch):
    choices.remember_profile(choices.check_profile(home / "jobs"))
    (home / "jobs").symlink_to(home / ".config/google-chrome")
    monkeypatch.setattr(chrome, "_active", lambda _: pytest.fail("the everyday Chrome was asked"))
    monkeypatch.setattr(chrome.subprocess, "Popen", lambda *a, **k: pytest.fail("Chrome started"))
    assert chrome.running_endpoint() is None
    with pytest.raises(RuntimeError, match="everyday"):
        chrome.ensure_chrome_running(chrome.chrome_dir())


def test_a_file_is_no_profile(home):
    (home / "file").touch()
    for path in (home / "file", home / "file/inside"):
        with pytest.raises(ValueError):
            choices.check_profile(Path(path))


def test_a_folder_inside_any_chrome_profile_is_refused(home):
    other = home / "work-chrome"
    (other / "Default").mkdir(parents=True)
    (other / "Local State").touch()
    with pytest.raises(ValueError, match="inside another Chrome profile"):
        choices.check_profile(other / "Default" / "jobs")


def test_a_folder_that_cannot_be_written_is_refused(home):
    locked = home / "locked"
    locked.mkdir(mode=0o500)
    for path in (locked, locked / "jobs"):
        with pytest.raises(ValueError, match="cannot be created|can write in"):
            choices.check_profile(path)


def test_another_chrome_profile_is_refused_wherever_it_is(home):
    other = home / "somewhere"
    other.mkdir()
    (other / "Local State").touch()
    with pytest.raises(ValueError, match="another Chrome profile"):
        choices.check_profile(other)
    (other / choices.MARKER).touch()
    assert choices.check_profile(other) == other


@pytest.mark.parametrize("text", ['{"sites": 5}', "{broken"])
def test_a_damaged_file_switches_the_sites_off_and_is_kept(home, text):
    file = choices._file()
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text)
    assert choices.signed_in_sites() == ()
    if text == "{broken":
        choices.remember_sites(["wttj"])
        assert file.with_suffix(".old.json").read_text() == text
