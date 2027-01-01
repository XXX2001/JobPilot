"""Compiles LaTeX sources to PDF."""

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path

from backend.config import PROJECT_ROOT, settings


class LaTeXCompilationError(Exception):
    """Raised when Tectonic compilation fails or Tectonic is not found."""


class LaTeXCompileTimeout(LaTeXCompilationError):
    """Raised when Tectonic exceeds settings.TECTONIC_TIMEOUT_SECONDS."""


class LaTeXCompiler:
    """Async wrapper around the Tectonic LaTeX compiler."""

    def _find_tectonic(self) -> str | None:
        """On the PATH, else the copy that the setup puts in the project's ``bin``."""
        return shutil.which("tectonic") or shutil.which("tectonic", path=PROJECT_ROOT / "bin")

    async def compile(
        self, tex_path: Path, output_dir: Path | None = None, *, untrusted: bool = False
    ) -> Path:
        """The PDF of *tex_path*, in *output_dir* (the folder of the source by default).

        *untrusted*: the source holds text that nobody read (a letter that a model wrote).
        Tectonic then refuses every feature it knows to be insecure, whatever its other options
        say. It still reads and writes files that a command names: such a source must hold no
        command that comes from the text.
        """
        tectonic = self._find_tectonic()
        if tectonic is None:
            raise LaTeXCompilationError(
                "Tectonic not found. Run 'python scripts/download_tectonic.py' or add tectonic "
                "to PATH."
            )
        output_dir = output_dir or tex_path.parent
        output_dir.mkdir(parents=True, exist_ok=True)
        process = await asyncio.create_subprocess_exec(
            tectonic, *(["--untrusted"] if untrusted else []),
            "--outdir", str(output_dir), str(tex_path),
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
        )
        limit = settings.TECTONIC_TIMEOUT_SECONDS
        try:
            _, errors = await asyncio.wait_for(process.communicate(), timeout=limit)
        except TimeoutError as exc:
            process.kill()
            await process.wait()
            raise LaTeXCompileTimeout(
                f"Tectonic timed out after {limit}s compiling {tex_path.name}"
            ) from exc
        if process.returncode != 0:
            text = errors.decode("utf-8", errors="replace")
            raise LaTeXCompilationError(f"Tectonic exited {process.returncode}:\n{text}")
        pdf = output_dir / f"{tex_path.stem}.pdf"
        if not pdf.exists():
            raise LaTeXCompilationError(f"Tectonic made no PDF at {pdf}")
        return pdf
