"""The quick check picks the right test files, and the shards of CI lose no test."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from tests.shards import in_shard

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("pick_tests", ROOT / "tools" / "pick_tests.py")
pick_tests = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pick_tests)


@pytest.fixture
def repo(tmp_path):
    files = {
        "backend/a/reader.py": "SCRIPT = 'reader.js'\n",
        "backend/a/reader.js": "",
        "tests/test_reader.py": "from backend.a.reader import SCRIPT\n",
        "tests/test_many.py": "from backend.a import (\n    other,\n    reader,\n)\n",
        "tests/test_other.py": "from backend.a import readers\nimport backend.a.reader_two\n",
        "tests/test_touched.py": "",
    }
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    return tmp_path


@pytest.mark.parametrize("changed", ["backend/a/reader.py", "backend/a/reader.js"])
def test_the_tests_that_import_a_changed_module_are_picked(repo, changed):
    picked, notes = pick_tests.pick([changed], 9, repo)
    assert picked == ["tests/test_reader.py", "tests/test_many.py"] and notes == []


def test_a_changed_test_always_runs_and_the_limit_is_told(repo):
    changed = ["tests/test_touched.py", "tests/test_gone.py", "backend/a/reader.py"]
    picked, notes = pick_tests.pick(changed, 1, repo)
    assert picked == ["tests/test_touched.py"]
    assert notes == ["2 more test files name the changed code: left to CI"]


def test_a_module_without_a_test_is_told(repo):
    assert pick_tests.pick(["backend/a/new.py"], 9, repo) == (
        [], ["no test file names backend/a/new.py"])


def test_every_test_is_in_exactly_one_shard():
    ids = [f"tests/test_x.py::test_y[{n}]" for n in range(200)]
    shards = [[name for name in ids if in_shard(name, f"{n}/5")] for n in range(5)]
    assert all(shards) and sorted(sum(shards, [])) == sorted(ids)


@pytest.mark.parametrize("value", ["5/5", "1", "a/b", "/3", "-1/3", "0/0"])
def test_a_wrong_shard_stops_the_run(value):
    with pytest.raises(pytest.UsageError):
        in_shard("tests/test_x.py::test_y", value)
