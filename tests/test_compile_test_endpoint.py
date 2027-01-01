"""POST /api/documents/compile-test: a broken base CV is an answer, not an error of the route."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from backend.latex.compiler import LaTeXCompilationError, LaTeXCompiler, LaTeXCompileTimeout


@pytest.fixture
def compiler(monkeypatch, tmp_path):
    monkeypatch.setattr("backend.api.documents.DATA_DIR", tmp_path)
    compile = AsyncMock()
    monkeypatch.setattr(LaTeXCompiler, "compile", compile)
    return compile


@pytest.mark.parametrize("error, answer", [
    (None, {"ok": True, "error_log": None}),
    (LaTeXCompilationError("Undefined \\foo"), {"ok": False, "error_log": "Undefined \\foo"}),
    (LaTeXCompileTimeout("timed out"), {"ok": False, "error_log": "timed out"}),
])
def test_the_base_cv_is_compiled(test_app, compiler, tmp_path, error, answer):
    (tmp_path / "templates").mkdir()
    (tmp_path / "templates" / "base.tex").write_text("x")
    compiler.side_effect = error
    assert test_app.post("/api/documents/compile-test").json() == answer


def test_without_a_base_cv_nothing_is_compiled(test_app, compiler):
    assert test_app.post("/api/documents/compile-test").status_code == 400
    compiler.assert_not_awaited()
