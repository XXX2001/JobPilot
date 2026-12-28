"""The documentation matches the code, and the checker catches what it should."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "tools" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


check_docs = _load("check_docs")


def _run(*args: str) -> None:
    result = subprocess.run(
        [sys.executable, *args], cwd=ROOT, capture_output=True, text=True, timeout=120
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_generated_reference_is_current():
    _run("tools/gen_reference.py", "--check")


def test_documentation_links_and_anchors():
    _run("tools/check_docs.py")


@pytest.fixture
def repo(tmp_path: Path):
    """A small repository; call it with the text of one architecture page."""
    files = {
        "src/app.py": (
            "LIMIT = 3\n\n\ndef run():\n    local = 1\n\n\n"
            "class Queue:\n    def pop(self):\n        pass\n"
        ),
        "web/Page.svelte": "<script>const openTab = () => 1;</script>\n",
        "docs/other.md": "# Other\n\n## The `run` step, twice\n",
    }
    for name, text in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def problems(page: str) -> list[str]:
        target = tmp_path / "docs/architecture/page.md"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(page, encoding="utf-8")
        return check_docs.check(tmp_path)

    problems.root = tmp_path
    return problems


@pytest.mark.parametrize(
    "page",
    [
        "See `src/app.py#run`, `src/app.py#Queue` and `src/app.py#LIMIT`.",
        "See `src/app.py#Queue.pop`.",
        "See `web/Page.svelte#openTab` and `src/app.py` in `src/`.",
        "[other](../other.md#the-run-step-twice) and [code](../../src/app.py)",
        "```\n`src/gone.py#run` [x](gone.md)\n```",
        "Not paths: `text/html`, `/api/jobs`, `src/*.py`, `data/store.json`, `app.py`.",
    ],
)
def test_checker_accepts(repo, page):
    assert repo(page) == []


@pytest.mark.parametrize(
    ("page", "problem"),
    [
        ("`src/app.py#missing`", "symbol not found"),
        ("`src/app.py#local`", "symbol not found"),
        ("`src/app.py#Queue.push`", "symbol not found"),
        ("`src/moved.py#run`", "anchored file does not exist"),
        ("`src/moved.py`", "path does not exist"),
        ("`web/Page.svelte#closeTab`", "token not found"),
        ("[gone](gone.md)", "broken link"),
        ("[heading](../other.md#no-such-heading)", "missing heading"),
    ],
)
def test_checker_reports(repo, page, problem):
    found = repo(f"# Page\n\n{page}\n")
    assert len(found) == 1
    assert found[0].startswith("docs/architecture/page.md:3: ")
    assert problem in found[0]


def test_changed_lists_the_citing_pages(repo):
    repo("`src/app.py#run`")
    assert check_docs.citing_pages(repo.root, "src/app.py") == ["docs/architecture/page.md"]
    assert check_docs.citing_pages(repo.root, "web/Page.svelte") == []
