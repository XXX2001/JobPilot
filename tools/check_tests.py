"""Finds tests that cannot fail, and tests that replace more than they check.

    python tools/check_tests.py

Ruff has no rule for either (docs/development.md#linting-and-tooling). A test must hold a check
that depends on the code: an ``assert`` that is not a constant, ``pytest.raises``, a mock's
``assert_*``, or a call of a helper of the same file that holds one. A test that puts more than
MAX_REPLACED things in the place of the code is a test of its own doubles.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MAX_REPLACED = 10
#: Older tests that break a rule. This list only gets shorter: a name that is clean fails too.
NOT_YET: set[str] = {
    "tests/test_apply_engine.py::test_assisted_apply_tier1_failure_falls_back",
    "tests/test_apply_engine.py::test_engine_cancel_apply_returns_cancelled",
    "tests/test_apply_engine.py::test_engine_signal_unknown_job_no_error",
    "tests/test_apply_safety.py::test_harness_stop_does_not_start_older_filler",
    "tests/test_apply_safety.py::test_tier1_empty_mapping_raises_and_never_clicks",
    "tests/test_autopilot_holds.py::test_a_history_that_cannot_be_written_does_not_change_the_outcome",
    "tests/test_browser_attach.py::test_fill_only_failure_closes_the_tab_not_the_owners_session",
    "tests/test_docker_config.py::test_supervisor_starts_private_display_and_sandboxed_chrome",
    "tests/test_review_fixes.py::"
    "test_local_write_failure_of_a_form_that_was_not_sent_does_not_say_it_was",
    "tests/test_site_policy.py::test_linkedin_and_indeed_open_no_browser",
}
_REPLACES = {"setattr", "setitem", "patch", "Mock", "MagicMock", "AsyncMock"}
_CHECKS = {"raises", "warns", "fail", "expect"}
Function = ast.FunctionDef | ast.AsyncFunctionDef


def _called(node: ast.AST) -> Iterator[str]:
    """The last name of each call: ``setattr`` for ``monkeypatch.setattr(...)``; ``patch`` also
    for ``patch.object(...)`` and ``patch.dict(...)``."""
    for call in ast.walk(node):
        if isinstance(call, ast.Call):
            match call.func:
                case ast.Attribute(value=ast.Name("patch") | ast.Attribute(attr="patch")):
                    yield "patch"
                case ast.Name(name) | ast.Attribute(attr=name):
                    yield name
                case _:
                    pass


def _checks(function: ast.AST, helpers: dict[str, Function], seen: frozenset[str]) -> bool:
    if any(isinstance(node, ast.Assert) and not isinstance(node.test, ast.Constant)
           for node in ast.walk(function)):
        return True
    return any(
        name in _CHECKS or name.startswith("assert")
        or (name in helpers and name not in seen
            and _checks(helpers[name], helpers, seen | {name}))
        for name in _called(function)
    )


def problems(source: str) -> Iterator[tuple[str, int, str]]:
    """The name and the line of each bad test, and what is wrong with it."""
    functions = [node for node in ast.walk(ast.parse(source)) if isinstance(node, Function)]
    helpers = {function.name: function for function in functions}
    for function in functions:
        name = function.name
        if not name.startswith("test"):
            continue
        if not _checks(function, helpers, frozenset({name})):
            yield name, function.lineno, "checks nothing: it cannot fail"
        replaced = sum(called in _REPLACES for called in _called(function))
        if replaced > MAX_REPLACED:
            yield name, function.lineno, f"replaces {replaced} things (at most {MAX_REPLACED})"


def main() -> int:
    found: dict[str, str] = {}
    for path in sorted((ROOT / "tests").rglob("test_*.py")):
        where = path.relative_to(ROOT).as_posix()
        for name, line, text in problems(path.read_text(encoding="utf-8")):
            found[f"{where}::{name}"] = f"{where}:{line}: {name} {text}"
    bad = [text for key, text in found.items() if key not in NOT_YET]
    bad += [f"{key} is clean now: take it out of NOT_YET" for key in sorted(NOT_YET - found.keys())]
    print("\n".join(bad) or "ok")
    return bool(bad)


if __name__ == "__main__":
    raise SystemExit(main())
