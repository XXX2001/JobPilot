"""Optional user units; no backend imports or settings side effects."""

import os
import shutil
import subprocess
from pathlib import Path


def escaped_root(root: Path) -> str:
    value = str(root)
    if any(ord(c) < 32 or 127 <= ord(c) <= 159 or c in "\"'\\$" for c in value):
        raise RuntimeError("Folder contains characters that cannot be used in a user unit.")
    return value.replace("%", "%%")


def unit_files(root: Path, port: int) -> dict[str, str]:
    # graphical-session: Chrome needs the display variables, set only by then.
    # KillMode=process: JobPilot's Chrome holds forms waiting for the owner, so it must
    # outlive a restart. OOMPolicy=continue: one killed Chrome tab must not stop the app.
    folder = escaped_root(root)
    python = f'"{folder}/.venv/bin/python"'
    return {
        "jobpilot.service": f'''[Unit]
Description=JobPilot
PartOf=graphical-session.target
After=graphical-session.target
StartLimitIntervalSec=600
StartLimitBurst=5

[Service]
Type=exec
WorkingDirectory={folder}
Environment=JOBPILOT_PORT={port}
UnsetEnvironment=PYTHONPATH
ExecStart={python} "{folder}/scripts/launcher/main.py" serve
Restart=on-failure
RestartSec=30
TimeoutStopSec=15
KillMode=process
OOMPolicy=continue

[Install]
WantedBy=graphical-session.target
''',
        "jobpilot-check.service": f'''[Unit]
Description=Check JobPilot discovery

[Service]
Type=oneshot
WorkingDirectory={folder}
UnsetEnvironment=PYTHONPATH
TimeoutStartSec=30min
ExecStart={python} "{folder}/scripts/launcher/check_alive.py" "http://127.0.0.1:{port}"
''',
        "jobpilot-check.timer": '''[Unit]
Description=Check JobPilot discovery periodically
PartOf=graphical-session.target

[Timer]
OnActiveSec=5min
OnUnitActiveSec=15min
AccuracySec=1min
WakeSystem=false

[Install]
WantedBy=graphical-session.target
''',
    }


def unit_dir() -> Path:
    config = Path(os.environ.get("XDG_CONFIG_HOME", ""))
    if not config.is_absolute():
        config = Path.home() / ".config"
    return config / "systemd/user"


def installed(root: Path) -> bool:
    path = unit_dir() / "jobpilot.service"
    # Look for the unit first: without one, any folder name must keep working.
    return path.is_file() and (
        f"WorkingDirectory={escaped_root(root)}" in path.read_text().splitlines()
    )


def installed_port(root: Path, port: int) -> bool:
    unit = (unit_dir() / "jobpilot.service").read_text()
    return installed(root) and f"Environment=JOBPILOT_PORT={port}" in unit.splitlines()


def systemctl(*args, check=True):
    try:
        result = subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True)
    except FileNotFoundError as exc:
        raise RuntimeError(str(exc).strip()) from None
    if check and result.returncode:
        raise RuntimeError(result.stderr.strip())
    return result


def best_effort(*args) -> None:
    try:
        systemctl(*args, check=False)
    except RuntimeError:
        pass


def install(root: Path, port: int, running: bool) -> None:
    if not shutil.which("systemctl"):
        raise RuntimeError("Service installation needs Linux with systemd.")
    if not (root / ".venv/bin/python").is_file():
        raise RuntimeError("Missing .venv/bin/python. Run uv sync first.")
    directory = unit_dir()
    if (directory / "jobpilot.service").exists() and not installed(root):
        raise RuntimeError("The JobPilot service belongs to another folder.")
    files = {directory / name: text for name, text in unit_files(root, port).items()}
    for path, text in files.items():
        print(f"{path}\n{text}", flush=True)
    former = {path: path.read_text() if path.exists() else None for path in files}
    written = []
    try:
        directory.mkdir(parents=True, exist_ok=True)
        for path, text in files.items():
            written.append(path)
            path.write_text(text)
        systemctl("daemon-reload")
        systemctl("enable", "jobpilot.service", "jobpilot-check.timer")
    except (RuntimeError, OSError):
        if not any(former.values()):
            best_effort("disable", "jobpilot.service", "jobpilot-check.timer")
        for path in written:
            if former[path] is None:
                path.unlink(missing_ok=True)
            else:
                path.write_text(former[path])
        best_effort("daemon-reload")
        raise
    systemctl("restart", "jobpilot-check.timer")
    if running:
        print("The running backend was left alone. "
              "./jobpilot stop then ./jobpilot start hands it to the service.")
    else:
        systemctl("start", "jobpilot.service")
    print("JobPilot runs while the owner is logged in.")
    print("Run ./jobpilot install-service again after changing the port.")
    print("Alerts need NTFY_URL in .env.")


def uninstall(root: Path) -> None:
    if not installed(root):
        print("JobPilot service is not installed for this folder.")
        return
    print("This stops JobPilot.", flush=True)
    systemctl("disable", "--now", "jobpilot.service", "jobpilot-check.timer")
    systemctl("stop", "jobpilot-check.service")  # it may be waiting to look a second time
    for name in unit_files(root, 8000):
        (unit_dir() / name).unlink(missing_ok=True)
    (root / "data/alive.json").unlink(missing_ok=True)
    systemctl("daemon-reload")
    print("JobPilot service uninstalled.")
