"""The plain sign-in window and the JobPilot bookmark. No real Chrome is started."""

import json
import os
import socket
import sys

import pytest

from backend.browser import bookmarks, chrome

URL = "http://127.0.0.1:8000/"


@pytest.fixture
def profile(tmp_path, monkeypatch):
    fake = tmp_path / "fake-chrome"
    fake.write_text(f"#!{sys.executable}\nimport json, sys\n"
                    f"open({str(tmp_path / 'argv')!r}, 'w').write(json.dumps(sys.argv[1:]))\n")
    fake.chmod(0o755)
    monkeypatch.setattr(chrome, "CHROME", str(fake))
    monkeypatch.setattr(chrome, "_check_profile", lambda _: None)
    folder = tmp_path / "profile"
    (folder / "Default").mkdir(parents=True)
    return folder


def test_plain_window_has_the_profile_and_no_other_flag(profile, tmp_path):
    chrome.open_plain_window(profile, ["https://example.test/"], bookmark=URL).wait(10)
    argv = json.loads((tmp_path / "argv").read_text())
    assert argv == [f"--user-data-dir={profile}", "https://example.test/"]
    assert (profile / "Default/Bookmarks").exists()


@pytest.mark.parametrize("held_by", ["_active", "my_chrome_pids"])
def test_no_plain_window_while_a_chrome_holds_the_profile(profile, tmp_path, monkeypatch, held_by):
    monkeypatch.setattr(chrome, held_by, lambda *a, **k: [1])
    with pytest.raises(RuntimeError, match="still open"):
        chrome.open_plain_window(profile, [], bookmark=URL)
    assert not (tmp_path / "argv").exists() and not (profile / "Default/Bookmarks").exists()


def test_bookmark_is_added_once_and_others_are_kept(profile):
    path = profile / "Default/Bookmarks"
    other = {"id": "7", "name": "Mine", "type": "url", "url": "https://example.test/", "x": 1}
    book = bookmarks._empty()
    book["checksum"] = "old"
    book["roots"]["bookmark_bar"]["children"] = [other]
    path.write_text(json.dumps(book))
    assert bookmarks.add_bookmark(profile, URL) is True
    after = json.loads(path.read_text())
    first, added = after["roots"]["bookmark_bar"]["children"]
    assert first == other and added["url"] == URL and added["name"] == "JobPilot"
    assert added["id"] == "8" and "checksum" not in after
    text = path.read_text()
    assert bookmarks.add_bookmark(profile, URL) is False and path.read_text() == text


@pytest.mark.parametrize("damaged", ["", "not json", "[]", '{"roots": {}}',
                                     '{"roots": {"bookmark_bar": {"children": [1]}}}'])
def test_a_bookmarks_file_that_is_not_understood_is_left_alone(profile, damaged):
    path = profile / "Default/Bookmarks"
    path.write_text(damaged)
    assert bookmarks.add_bookmark(profile, URL) is False
    assert path.read_text() == damaged
    assert [p.name for p in path.parent.iterdir()] == ["Bookmarks"]


def test_no_bookmarks_in_a_folder_that_chrome_never_used(tmp_path):
    assert bookmarks.add_bookmark(tmp_path, URL) is False
    assert not list(tmp_path.iterdir())


def test_without_proc_the_lock_of_a_live_chrome_still_holds_the_profile(tmp_path):
    lock = tmp_path / "SingletonLock"
    assert chrome._lock_holder(tmp_path) == []
    lock.symlink_to(f"{socket.gethostname()}-{os.getpid()}")
    assert chrome._lock_holder(tmp_path) == [os.getpid()]
