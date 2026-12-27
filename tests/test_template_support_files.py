"""All document paths copy the same top-level template resources."""
from unittest.mock import AsyncMock, MagicMock

import pytest

from backend.latex.pipeline import CVPipeline, LetterPipeline
from backend.models.schemas import JobDetails


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["base", "tailored", "letter"])
async def test_pipeline_copies_fonts(tmp_path, kind):
    source = tmp_path / "templates"
    source.mkdir()
    template = source / "template.tex"
    template.write_text(r"\documentclass{article}\begin{document}Hello\end{document}")
    for name in ("Example.ttf", "Example.OTF", "custom.CLS", "photo.png"):
        (source / name).write_bytes(b"invented fixture")
    (source / "fonts").mkdir()
    (source / "fonts" / "Nested.ttf").write_bytes(b"nested fixture")
    output = tmp_path / "out"
    compiler = MagicMock(compile=AsyncMock(return_value=output / "document.pdf"))
    job = JobDetails(title="Engineer", company="Example Co")
    if kind == "base":
        await CVPipeline(compiler=compiler).generate_base_cv(template, job, output)
    elif kind == "tailored":
        await CVPipeline(compiler=compiler).generate_tailored_cv(template, job, output)
    else:
        await LetterPipeline(compiler=compiler).generate_tailored_letter(template, job, output)
    for name in ("Example.ttf", "Example.OTF", "custom.CLS", "photo.png"):
        assert (output / name).read_bytes() == b"invented fixture"
    assert not (output / "fonts").exists()
    assert not (output / "Nested.ttf").exists()
    compiler.compile.assert_awaited_once()


def test_copy_support_files_skips_directories(tmp_path):
    from backend.latex.support_files import SUPPORT_EXTENSIONS, copy_support_files

    assert SUPPORT_EXTENSIONS == frozenset({".cls", ".sty", ".jpg", ".jpeg", ".png", ".pdf", ".eps", ".ttf", ".otf"})
    source, output = tmp_path / "source", tmp_path / "out"
    source.mkdir()
    output.mkdir()
    (source / "x.ttf").mkdir()
    (source / "x.sty").mkdir()
    (source / "ignored.txt").write_text("Skip")
    for extension in SUPPORT_EXTENSIONS:
        (source / ("asset" + extension.upper())).write_bytes(b"fixture")
    copy_support_files(source, output)
    assert {p.name for p in output.iterdir()} == {"asset" + ext.upper() for ext in SUPPORT_EXTENSIONS}


@pytest.mark.asyncio
async def test_upload_compile_check_copies_fonts(tmp_path, monkeypatch):
    from backend.api.settings import _compile_check
    from backend.latex.compiler import LaTeXCompiler

    (tmp_path / "Example.ttf").write_bytes(b"invented fixture")
    copied = []

    async def compile(self, tex_path, output_dir):
        copied.extend(p.name for p in tex_path.parent.iterdir())

    monkeypatch.setattr(LaTeXCompiler, "compile", compile)
    await _compile_check("invented", tmp_path)
    assert sorted(copied) == ["Example.ttf", "cv.tex"]
    await _compile_check("invented", tmp_path / "missing")
