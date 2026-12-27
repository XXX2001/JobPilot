"""Shared copying rules for resources beside a LaTeX template."""
import shutil
from pathlib import Path

SUPPORT_EXTENSIONS = frozenset({
    ".cls", ".sty", ".jpg", ".jpeg", ".png", ".pdf", ".eps", ".ttf", ".otf",
})


def copy_support_files(source_dir: Path, dest_dir: Path) -> None:
    """Copy supported top-level files, without traversing template subfolders."""
    for source in source_dir.iterdir():
        if source.is_file() and source.suffix.lower() in SUPPORT_EXTENSIONS:
            shutil.copy2(source, dest_dir / source.name)
