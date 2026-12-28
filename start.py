#!/usr/bin/env python3
"""JobPilot launcher — starts backend and opens browser."""

import os
import platform
import shutil
import sys
import webbrowser
from pathlib import Path

import uvicorn  # type: ignore

from backend.config import PROJECT_ROOT


def check_prerequisites():
    """Verify all dependencies are available."""
    checks = {
        "Frontend build": (PROJECT_ROOT / "frontend" / "build").exists(),
        "Tectonic": _find_binary("tectonic"),
    }

    for name, ok in checks.items():
        if not ok:
            print(f"⚠  {name} not found. Run the installer first.")
            sys.exit(1)


def _find_binary(name: str) -> bool:
    """Check if a binary is available (PATH or bundled)."""
    if shutil.which(name):
        return True
    ext = ".exe" if platform.system() == "Windows" else ""
    return (PROJECT_ROOT / "bin" / f"{name}{ext}").exists()


def check_port(port: int) -> None:
    """Stop when something listens on *port*. It may be another program: never kill it."""
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.2)
        if s.connect_ex(("127.0.0.1", port)) != 0:
            return
    print(f"⚠  Port {port} is in use. Stop that program, or set JOBPILOT_PORT.")
    sys.exit(1)


def main():
    check_prerequisites()

    Path(PROJECT_ROOT).mkdir(parents=True, exist_ok=True)

    # Ensure data directories exist
    for d in [
        "data/cvs",
        "data/letters",
        "data/templates",
        "data/browser_sessions",
        "data/browser_profiles",
        "data/logs",
    ]:
        (PROJECT_ROOT / d).mkdir(parents=True, exist_ok=True)

    # T9 (deep-dive CRIT-OPS-7): honor JOBPILOT_HOST / JOBPILOT_PORT so the
    # launcher matches the values backend/config.py already reads. Previously
    # these were hard-coded, silently ignoring .env edits.
    host = os.environ.get("JOBPILOT_HOST", "127.0.0.1")
    try:
        port = int(os.environ.get("JOBPILOT_PORT", "8000"))
    except ValueError:
        print(
            f"⚠  Invalid JOBPILOT_PORT={os.environ.get('JOBPILOT_PORT')!r}; "
            "falling back to 8000."
        )
        port = 8000

    check_port(port)

    print(f"\n  JobPilot starting on http://{host}:{port}\n")

    # Open browser after a short delay. Use the loopback alias when bound to
    # 0.0.0.0 so the tab points at something the user's browser can resolve.
    browser_host = "127.0.0.1" if host in ("0.0.0.0", "::") else host

    import threading

    def open_ui() -> None:
        # The app lives in the JobPilot Chrome, next to the job-site logins; the
        # default browser is only the fallback (no Chrome, Docker, no display).
        from backend.browser.chrome import show_app

        url = f"http://{browser_host}:{port}"
        if not show_app(url):
            webbrowser.open(url)

    threading.Timer(2.0, open_ui).start()

    # Start FastAPI
    uvicorn.run(
        "backend.main:app",
        host=host,
        port=port,
        reload=False,
        log_level="info",
    )


if __name__ == "__main__":
    main()
