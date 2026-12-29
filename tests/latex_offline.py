"""Tectonic for tests: only what it has cached, so that no request leaves the machine."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from backend.latex.compiler import LaTeXCompiler

_PROBE = (
    "\\documentclass[11pt,a4paper]{article}\\usepackage{geometry}\\usepackage{fontspec}"
    "\\begin{document}x\\end{document}\n"
)
_usable: dict[str, bool] = {}


def offline_tectonic(monkeypatch, folder: Path) -> Path:
    """Make every compile of this test run Tectonic with ``--only-cached``.

    Returns the file that receives the arguments of the last run. Skips the test without
    Tectonic, or when its cache does not hold what the letter template needs: the test would
    then have to download it.
    """
    binary = LaTeXCompiler()._find_tectonic()
    if binary is None:
        pytest.skip("Tectonic not installed")
    folder.mkdir(parents=True, exist_ok=True)
    if binary not in _usable:
        probe = folder / "probe.tex"
        probe.write_text(_PROBE, encoding="utf-8")
        done = subprocess.run(
            [binary, "--only-cached", "--outdir", str(folder), str(probe)],
            capture_output=True,
            timeout=120,
        )
        _usable[binary] = done.returncode == 0
    if not _usable[binary]:
        pytest.skip("Tectonic has not cached the files of the letter template")
    said = folder / "tectonic-arguments.txt"
    wrapper = folder / "tectonic-offline"
    wrapper.write_text(
        f'#!/bin/sh\nprintf "%s\\n" "$@" > "{said}"\nexec "{binary}" --only-cached "$@"\n',
        encoding="utf-8",
    )
    wrapper.chmod(0o755)
    monkeypatch.setattr(LaTeXCompiler, "_find_tectonic", lambda self: str(wrapper))
    return said
