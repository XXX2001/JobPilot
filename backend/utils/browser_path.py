"""The Chromium that browser-use starts."""

from __future__ import annotations

import logging
import subprocess
import sys
from functools import cache
from pathlib import Path

logger = logging.getLogger(__name__)


@cache
def get_chromium_executable() -> str | None:
    """Patchright's Chromium when it is installed, else Playwright's; None: neither is."""
    for module in ("patchright", "playwright"):
        # In a process of its own: the sync API does not start inside a running event loop.
        script = (f"from {module}.sync_api import sync_playwright as start\n"
                  "with start() as p: print(p.chromium.executable_path)")
        try:
            found = subprocess.run(
                [sys.executable, "-c", script], capture_output=True, text=True, timeout=15)
        except (OSError, subprocess.TimeoutExpired) as exc:
            logger.debug("No Chromium of %s: %s", module, exc)
            continue
        if (path := found.stdout.strip()) and Path(path).exists():
            return path
    logger.warning("No local Chromium was found: browser-use will install its own.")
    return None
