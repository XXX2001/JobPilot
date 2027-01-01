"""All document paths copy the same top-level template resources."""
import pytest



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
    from backend.api.cv_upload import _compile_check
    from backend.latex.compiler import LaTeXCompiler

    (tmp_path / "Example.ttf").write_bytes(b"invented fixture")
    copied = []

    async def compile(self, tex_path, output_dir):
        copied.extend(p.name for p in tex_path.parent.iterdir())

    monkeypatch.setattr(LaTeXCompiler, "compile", compile)
    await _compile_check("invented", tmp_path)
    assert sorted(copied) == ["Example.ttf", "cv.tex"]
    await _compile_check("invented", tmp_path / "missing")
