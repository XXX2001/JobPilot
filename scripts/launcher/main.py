"""Native launcher controller. Kept separate from bash for safe process bookkeeping."""

from __future__ import annotations

import argparse
import asyncio
import fcntl
import ipaddress
import json
import os
import select
import shutil
import signal
import socket
import subprocess
import sys
import termios
import time
from collections import deque
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

import service
from processes import cancel_launch, descendants, identity, is_backend, owned, stop_owned

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "data"
PIDFILE = DATA / "jobpilot.pid"
LOG = DATA / "logs/backend.out"
AUTOPILOT = DATA / ".autopilot-once"
AUTOPILOT_S = 30  # The service starts within seconds; a later start is not the one asked for.
SITE_NAMES = {"google": "Google", "linkedin": "LinkedIn", "indeed": "Indeed",
              "wttj": "Welcome to the Jungle"}
SESSION_WORDS = {"signed_in": "signed in", "signed_out": "signed out"}
HELP = """Usage: ./jobpilot setup | start | stop [--chrome] | status | logs | help
       ./jobpilot install-service | uninstall-service

setup              Sign in by hand, in a plain Chrome window on the JobPilot profile. It
                   stops JobPilot while that window is open and starts it again after.
start              Start JobPilot and show it in the JobPilot Chrome.

Options of start and setup. Both are remembered for every later command:
  --chrome-profile PATH  Folder of the JobPilot Chrome profile. Never your everyday Chrome.
  --sites LIST           Sites JobPilot may use with your sign-in: linkedin, indeed, wttj
                         (comma separated), all or none. Settings has the same switches.
                         LinkedIn and Indeed prohibit automation and may restrict your account.
Option of start only, for this start alone:
  --autopilot            Start the backend with JOBPILOT_AUTOPILOT=true. It is off again
                         after any restart, also the service's own restart after a crash.
                         Autopilot switched on in Settings stays on.
"""
sys.path.insert(0, str(ROOT))


@contextmanager
def blocked_signals(*, discard=False):
    """Finish spawning/cancelling children before handling another interruption."""
    signals = (signal.SIGINT, signal.SIGTERM)
    previous = signal.pthread_sigmask(signal.SIG_BLOCK, signals)
    handlers = {}
    try:
        if discard:
            handlers = {sig: signal.signal(sig, signal.SIG_IGN) for sig in signals}
        yield previous
    finally:
        # Discard signals received during cancellation before restoring the handlers.
        signal.pthread_sigmask(signal.SIG_SETMASK, previous)
        for sig, handler in handlers.items():
            signal.signal(sig, handler)


def configured_port() -> int:
    # Same dotenv parsing, case folding and env-over-file precedence as backend Settings.
    # Keep help independent of backend.config's credential-generation side effect.
    from pydantic import Field, ValidationError
    from pydantic_settings import BaseSettings, SettingsConfigDict

    class PortSettings(BaseSettings):
        model_config = SettingsConfigDict(env_file=".env", case_sensitive=False, extra="ignore")
        jobpilot_port: int = Field(default=8000, ge=1, le=65535)

    try:
        return PortSettings().jobpilot_port
    except ValidationError:
        raise RuntimeError("Set JOBPILOT_PORT to a port number between 1 and 65535.") from None


def port_conflict(port: int) -> RuntimeError:
    return RuntimeError(
        f"port {port} is in use by another server. "
        "Choose another port: JOBPILOT_PORT=8123 ./jobpilot start"
    )


def backend_exited(code: int | str) -> RuntimeError:
    tail = ""
    if LOG.exists():
        with LOG.open(errors="replace") as log:
            tail = "".join(deque(log, maxlen=20)).rstrip()
    return RuntimeError(f"Backend exited (code {code}). Last 20 lines of {LOG}:\n{tail}")


def read_record() -> dict | None:
    try:
        record = json.loads(PIDFILE.read_text())
        return record if isinstance(record, dict) else None
    except (OSError, ValueError):
        return None


def settings():
    # Reuse the app's .env parser and writer selection; never source .env as shell.
    from backend.config import settings

    return settings


def chrome_binary() -> str | None:
    for name in ("google-chrome", "google-chrome-stable"):
        if path := shutil.which(name):
            return path
    for base in (Path("/Applications"), Path.home() / "Applications"):
        path = base / "Google Chrome.app/Contents/MacOS/Google Chrome"
        if os.access(path, os.X_OK):
            return str(path)
    return None


def browser():
    from backend.browser import chrome

    if binary := chrome_binary():
        chrome.CHROME = binary
    return chrome


def remembered():
    from backend.browser import choices

    return choices


def parse_options(command: str, words: list[str]) -> argparse.Namespace:
    class Parser(argparse.ArgumentParser):
        def error(self, message):
            raise RuntimeError(f"{message}. Run ./jobpilot help")

    parser = Parser(add_help=False, allow_abbrev=False)
    parser.add_argument("--chrome-profile")
    parser.add_argument("--sites")
    if command == "start":
        parser.add_argument("--autopilot", action="store_true")
    return parser.parse_args(words)


def remember_options(options: argparse.Namespace) -> None:
    """Check every option before the first one is written."""
    choices = remembered()
    running = owned(read_record(), ROOT)
    if getattr(options, "autopilot", False) and running:
        raise RuntimeError("--autopilot counts only when the backend starts. "
                           "Run ./jobpilot stop, then ./jobpilot start --autopilot")
    sites = profile = None
    try:
        if options.sites is not None:
            sites = choices.parse_sites(options.sites)
        if options.chrome_profile is not None:
            asked = Path(options.chrome_profile).expanduser() if options.chrome_profile else ""
            if asked:
                asked = Path(os.environ.get("JOBPILOT_CALLER_DIR") or ROOT) / asked
            profile = choices.check_profile(asked)
    except ValueError as exc:
        raise RuntimeError(str(exc)) from None
    if profile is not None and profile != Path(browser().chrome_dir()).resolve():
        # Forms waiting for the owner are in the Chrome that is open now.
        if running or browser().running_endpoint():
            raise RuntimeError("JobPilot is using another Chrome profile now. "
                               "Run ./jobpilot stop --chrome, then try again.")
        choices.remember_profile(profile)
    if sites is not None:
        choices.remember_sites(sites)


def show_choices() -> None:
    sites = [SITE_NAMES[site] for site in remembered().signed_in_sites()]
    profile = Path(browser().chrome_dir()).resolve()
    print(f"Chrome profile: {profile}")
    try:
        remembered().check_profile(profile)
    except ValueError as exc:
        print(f"This profile is not used: {exc}")
    print(f"Sites JobPilot may use with your sign-in: {', '.join(sites) or 'none'}")


def print_sessions(found: dict[str, str]) -> None:
    unseen = []
    for site, name in SITE_NAMES.items():
        if word := SESSION_WORDS.get(found.get(site)):
            print(f"  {name}: {word}")
        else:
            unseen.append(name)
    if unseen:
        print(f"  Sign-in cannot be detected for: {', '.join(unseen)}.")


def show_sessions(port: int) -> dict[str, str]:
    from backend.api import browser as logins

    found = asyncio.run(logins._sessions(port))
    print_sessions(found)
    return found


@contextmanager
def launcher_lock():
    """One start, stop or setup step at a time."""
    DATA.mkdir(parents=True, exist_ok=True)
    # An advisory lock survives crashes without stale lock-file recovery, on both OSes.
    # Keep the lock inode; deleting it would let simultaneous launchers lock different files.
    with (DATA / ".launcher.lock").open("a") as lock:
        # Python opens this close-on-exec: serve's exec releases the launcher lock.
        assert not os.get_inheritable(lock.fileno())
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("JobPilot: waiting for the running start…", flush=True)
            fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def start_again() -> None:
    """``./jobpilot start`` without options, from a command that does not hold the lock."""
    with launcher_lock():
        use_service = service.installed(ROOT)
        if not use_service:
            start()
    if use_service:
        start_service()


def wait_for_window(window: subprocess.Popen) -> None:
    """Until the owner closes the plain window, or presses Enter."""
    if sys.stdin.isatty():
        print("Close that window when you are done (or press Enter here).", flush=True)
        termios.tcflush(sys.stdin, termios.TCIFLUSH)  # An Enter pressed earlier does not count.
        while window.poll() is None:
            if select.select([sys.stdin], [], [], 0.5)[0]:
                sys.stdin.readline()
                break
    else:
        print("Close that window when you are done.", flush=True)
        window.wait()
    if sys.platform == "darwin" and window.poll() is None:
        print("Quitting that Chrome.")
    if window.poll() is None:
        window.terminate()  # Chrome ends as at logout and saves its cookies. Never killed.
    try:
        window.wait(timeout=15)
    except subprocess.TimeoutExpired:
        pass
    if not browser().wait_gone(browser().chrome_dir()):
        raise RuntimeError("Chrome still runs. Close its window, then run ./jobpilot start.")


def show_mailbox(state: str = "unknown", port: int | None = None) -> None:
    """Say whether forms give the address of the mailbox that JobPilot reads."""
    from backend.api import browser as logins
    from backend.browser import account

    email = account.profile_email(settings().jobpilot_data_dir)
    if email and port is not None:
        state = asyncio.run(logins._mailbox(port, email))
    if line := account.note(email, state):
        print(line)


def setup() -> None:
    """Sign in by hand. Nothing is typed there and no account is created there."""
    from backend.api import browser as logins

    if not chrome_binary():
        raise RuntimeError("Chrome not found. Install Google Chrome and retry ./jobpilot setup.")
    show_choices()
    chrome = browser()
    was_running = bool(owned(read_record(), ROOT))
    was_open = chrome.running_endpoint() is not None
    port = chrome.ensure_chrome_running(chrome.chrome_dir())["port"]
    print("Sessions in this Chrome:")
    found = show_sessions(port)
    missing = [site for site in SITE_NAMES if found.get(site) != "signed_in"]
    if missing:
        print("To sign in, JobPilot and its Chrome are closed now and a plain Chrome window opens "
              "on the same profile. No program can control that window.")
        if (was_running or was_open) and sys.stdin.isatty():
            input("Filled forms that wait in its tabs are lost. "
                  "Press Enter to go on, or Ctrl+C to keep them. ")
        with launcher_lock():
            stop(close_browser=True)
        try:
            window = chrome.open_plain_window(
                chrome.chrome_dir(), [logins.LOGIN_PAGES[site] for site in missing],
                bookmark=f"http://127.0.0.1:{configured_port()}/")
            print("Sign in there to: " + ", ".join(SITE_NAMES[site] for site in missing))
            print("With Google signed in, JobPilot can use it on employer sites and read their "
                  "emailed codes.")
            wait_for_window(window)
            if was_running:
                print("Starting JobPilot again (without --autopilot).", flush=True)
                start_again()
                endpoint = chrome.running_endpoint()
            else:
                endpoint = chrome.ensure_chrome_running(chrome.chrome_dir())
            if endpoint:
                print("Sessions in this Chrome:")
                show_sessions(endpoint["port"])
                show_mailbox(port=endpoint["port"])
        except BaseException:
            print("JobPilot may be stopped. Close the sign-in window if it is open, "
                  "then run ./jobpilot start.", file=sys.stderr)
            raise
    if not missing:
        show_mailbox(port=port)
    print("Employer sites without Google sign-in need a job-site password: "
          "Settings, Sites can generate one.")


def check_prerequisites() -> None:
    if not chrome_binary():
        raise RuntimeError("Chrome not found. Install Google Chrome and retry ./jobpilot start.")
    if not (ROOT / "frontend/build/index.html").is_file():
        raise RuntimeError("Frontend build missing. Run: cd frontend && npm ci && npm run build")
    if not (shutil.which("tectonic") or os.access(ROOT / "bin/tectonic", os.X_OK)):
        raise RuntimeError("Tectonic missing. Run: uv run python scripts/download_tectonic.py")
    if not shutil.which("curl"):
        raise RuntimeError("curl not found. Install curl and retry ./jobpilot start.")
    if not settings().writing_model_available():
        print("Warning: no writer configured. Install claude or codex, or set LLM_API_KEY in .env.")


def request(url: str, timeout: float = 2) -> str | None:
    try:
        result = subprocess.run(
            ["curl", "--noproxy", "*", "--fail", "--silent", "--max-time", str(timeout), url],
            capture_output=True, text=True, timeout=timeout + 0.2,
        )
        return result.stdout if result.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def show_app(url: str) -> None:
    try:
        if not browser().show_app(url):
            print("Chrome could not open the app; open the URL below in your browser.")
    except Exception:
        print("Chrome could not open the app; open the URL below in your browser.")
    try:
        remembered().check_profile(browser().chrome_dir())
    except ValueError as exc:
        print(f"The JobPilot Chrome was not started: {exc}")
    print(f"JobPilot: {url}")


def check_port(port: int) -> None:
    with socket.socket() as sock:
        # Match uvicorn: a stopped server's TIME_WAIT sockets are safe to reuse.
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            raise port_conflict(port) from None


def rotate_log() -> None:
    LOG.parent.mkdir(parents=True, exist_ok=True)
    if LOG.exists() and LOG.stat().st_size >= 5 * 1024 * 1024:
        LOG.replace(LOG.with_name(LOG.name + ".1"))


def write_record(record: dict) -> None:
    temporary = PIDFILE.with_suffix(".pid.tmp")
    temporary.write_text(json.dumps(record) + "\n")
    temporary.replace(PIDFILE)


def autopilot_asked() -> bool:
    """Whether this start was asked for with --autopilot. The request is used up here.

    It also expires, so that one left by a killed launcher does not count at the next login.
    """
    try:
        asked = float(AUTOPILOT.read_text())
    except (OSError, ValueError):
        asked = 0.0
    AUTOPILOT.unlink(missing_ok=True)
    return 0 <= time.time() - asked < AUTOPILOT_S


def serve() -> int:
    record = read_record()
    if owned(record, ROOT):
        print(f"Backend already running (pid {record['pid']}).")
        return 0
    PIDFILE.unlink(missing_ok=True)
    port = configured_port()
    check_port(port)
    rotate_log()
    argv = [sys.executable, str(ROOT / ".venv/bin/uvicorn"), "backend.main:app",
            "--host", "127.0.0.1", "--port", str(port)]
    env = {key: value for key, value in os.environ.items() if key != "PYTHONPATH"}
    env.update(JOBPILOT_HOST="127.0.0.1", JOBPILOT_PORT=str(port))
    if autopilot_asked():
        env["JOBPILOT_AUTOPILOT"] = "true"
    local_bin = str(Path.home() / ".local/bin")
    path = env.get("PATH", "")
    if local_bin not in path.split(os.pathsep):
        env["PATH"] = path + os.pathsep + local_bin if path else local_bin
    current = identity(os.getpid())
    if current is None:
        raise RuntimeError("Cannot identify the backend process.")
    try:
        write_record(current | {"root": str(ROOT), "port": port, "command": argv})
        sys.stdout.flush()
        sys.stderr.flush()
        with LOG.open("ab") as log, open(os.devnull, "rb") as stdin:
            os.dup2(stdin.fileno(), 0)
            os.dup2(log.fileno(), 1)
            os.dup2(log.fileno(), 2)
        os.execve(sys.executable, argv, env)
    except BaseException:
        PIDFILE.unlink(missing_ok=True)
        raise


def start_service(autopilot: bool = False) -> None:
    port = configured_port()
    if not service.installed_port(ROOT, port):
        raise RuntimeError(
            f"The service uses another port than {port}. Run ./jobpilot install-service again."
        )
    check_prerequisites()
    check_port(port)
    synced = subprocess.run(["uv", "run", "python", "-c", "pass"], capture_output=True, text=True)
    if synced.returncode:
        raise RuntimeError(f"Dependency sync failed: {synced.stderr.strip()}")
    service.systemctl("reset-failed", "jobpilot.service", check=False)
    try:
        if autopilot:
            # systemd passes no environment on: serve() reads this file.
            AUTOPILOT.write_text(str(time.time()))
        else:
            AUTOPILOT.unlink(missing_ok=True)
        service.systemctl("start", "jobpilot.service")
        wait_for_service()
    finally:
        AUTOPILOT.unlink(missing_ok=True)


def wait_for_service() -> None:
    service.best_effort("start", "jobpilot-check.timer")  # stop() switched it off
    deadline = time.monotonic() + 60
    while True:
        active = service.systemctl("is-active", "jobpilot.service", check=False).stdout.strip()
        if active != "active":
            raise backend_exited(active or "inactive")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise RuntimeError(
                f"Backend did not become healthy within 60 s. Inspect {LOG} and retry."
            )
        record = read_record()
        if owned(record, ROOT):
            url = f"http://127.0.0.1:{record['port']}"
            if request(f"{url}/api/health", min(2, remaining)) is not None and owned(record, ROOT):
                print(f"Backend started (pid {record['pid']}). Log: {LOG}", flush=True)
                show_app(url)
                return
        time.sleep(0.1)


def start(autopilot: bool = False) -> None:
    record = read_record()
    if owned(record, ROOT):
        print(f"Backend already running (pid {record['pid']}).", flush=True)
        url = f"http://127.0.0.1:{record['port']}"
        if service.installed(ROOT):
            # At login the service may still be starting; do not open a dead page.
            deadline = time.monotonic() + 60
            while request(f"{url}/api/health") is None:
                if not owned(record, ROOT):
                    raise backend_exited("unknown")
                if time.monotonic() >= deadline:
                    raise RuntimeError(f"Backend is not healthy. Inspect {LOG} and retry.")
                time.sleep(0.2)
        show_app(url)
        return
    PIDFILE.unlink(missing_ok=True)
    port = configured_port()
    check_prerequisites()
    check_port(port)
    rotate_log()
    url = f"http://127.0.0.1:{port}"
    ready = False
    supervisor = None
    launch = None
    record = None
    try:
        # uv supervises a child on Unix. Persist uvicorn's identity, not uv's PID.
        with blocked_signals() as previous_mask, LOG.open("ab") as log:
            log_start = log.tell()
            supervisor = subprocess.Popen(
                ["nohup", "env", "-u", "PYTHONPATH", "uv", "run", "uvicorn",
                 "backend.main:app", "--host", "127.0.0.1", "--port", str(port)],
                stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True,
                # Only the controller's spawn transaction is protected. The backend
                # must receive TERM normally (signal masks otherwise survive exec).
                preexec_fn=lambda: signal.pthread_sigmask(signal.SIG_SETMASK, previous_mask),
                env={**os.environ, "JOBPILOT_HOST": "127.0.0.1", "JOBPILOT_PORT": str(port),
                     **({"JOBPILOT_AUTOPILOT": "true"} if autopilot else {})},
            )
            launch = identity(supervisor.pid)
        deadline = time.monotonic() + 60
        while True:
            code = supervisor.poll()
            if code is not None:
                raise backend_exited(code)
            if time.monotonic() >= deadline:
                raise RuntimeError(
                    f"Backend did not become healthy within 60 s. Inspect {LOG} and retry."
                )
            if record and not owned(record, ROOT):
                # uv and its child may exec more than once before becoming uvicorn.
                record = None
                PIDFILE.unlink(missing_ok=True)
            if record is None:
                for pid in sorted(descendants(supervisor.pid)):
                    candidate = identity(pid)
                    if candidate and is_backend(candidate, port):
                        record = candidate | {"root": str(ROOT), "port": port}
                        write_record(record)
                        break
            if record:
                if not owned(record, ROOT):
                    record = None
                    PIDFILE.unlink(missing_ok=True)
                    continue
                remaining = deadline - time.monotonic()
                if remaining > 0 and request(f"{url}/api/health", min(2, remaining)) is not None:
                    with LOG.open("rb") as log:
                        log.seek(log_start)
                        started = b"Application startup complete" in log.read()
                    if not started:
                        raise port_conflict(port)
                    if not owned(record, ROOT):
                        current = identity(record["pid"])
                        if current and current["start_time"] == record["start_time"]:
                            # exec may also finish during the health request itself.
                            record = None
                            PIDFILE.unlink(missing_ok=True)
                            continue
                        raise port_conflict(port)
                    print(f"Backend started (pid {record['pid']}). Log: {LOG}", flush=True)
                    show_app(url)
                    ready = True
                    return
            time.sleep(0.1)
    finally:
        if not ready:
            with blocked_signals(discard=True):
                if not cancel_launch(launch, record, ROOT, port):
                    raise RuntimeError(
                        f"Backend failed to stop. Inspect {LOG}; run ./jobpilot stop."
                    )
                PIDFILE.unlink(missing_ok=True)
                if supervisor is not None:
                    try:
                        supervisor.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        raise RuntimeError(f"Backend failed to stop. Inspect {LOG}.") from None


def stop(close_browser: bool) -> None:
    record = read_record()
    stopped = False
    if service.installed(ROOT):
        # Always through systemd: it would restart a backend that we had to kill.
        # Without effect on a backend started before the service was installed.
        running = owned(record, ROOT)
        if running:
            print("Backend: stopping (up to 15 s)…", flush=True)
        # The check first: it would report a deliberate stop as an incident.
        service.best_effort("stop", "jobpilot-check.timer", "jobpilot-check.service")
        service.systemctl("stop", "jobpilot.service", check=False)
        if running and not owned(record, ROOT):
            print("Backend: stopped")
            stopped = True
    if owned(record, ROOT):
        print("Backend: stopping (up to 10 s)…", flush=True)
        with blocked_signals(discard=True):
            if not stop_owned(record, ROOT):
                raise RuntimeError(
                    f"Backend did not stop. Inspect {LOG} and retry ./jobpilot stop."
                )
        print("Backend: stopped")
    elif not stopped:
        print("Backend: stopped (no matching launcher-owned process; stale pid file ignored).")
    PIDFILE.unlink(missing_ok=True)
    if close_browser:
        chrome = browser()
        endpoint = chrome.running_endpoint()
        if endpoint:
            chrome.close_chrome(endpoint["ws"])
            # Chrome writes its cookies while it closes: "closed" only once it is gone.
            if not chrome.wait_gone(chrome.chrome_dir()):
                raise RuntimeError("Chrome is still closing. Wait for its window to go away.")
            print("Chrome: closed (profile and logins kept)")
        elif chrome.my_chrome_pids(chrome.chrome_dir()):
            raise RuntimeError("The JobPilot Chrome runs but does not answer. Close its window "
                               "yourself, so that your sign-ins are saved.")
        else:
            print("Chrome: stopped")


def usage_line(today: dict) -> str:
    """Today's model calls in one line; the cost is the list price, not a bill."""
    if not today.get("calls"):
        return "Model calls today: none"
    read = sum(today.get(key) or 0 for key in (
        "input_tokens", "cache_write_tokens", "cache_read_tokens"))
    failed = f", {today['failed']} failed" if today.get("failed") else ""
    return (
        f"Model calls today: {today['calls']}{failed}; {read:,} tokens read, "
        f"{today.get('output_tokens') or 0:,} written; {today.get('seconds') or 0:.0f} s; "
        f"${today.get('cost_usd') or 0:.2f} at list price"
    )


def status() -> None:
    show_choices()
    if service.installed(ROOT):
        print("Service: installed")
    record = read_record()
    running = owned(record, ROOT)
    healthy = False
    if running:
        url = f"http://127.0.0.1:{record['port']}"
        healthy = request(f"{url}/api/health") is not None
        health = "healthy" if healthy else "not healthy"
        print(f"Backend: running (pid {record['pid']}, {url}, {health})")
    else:
        print("Backend: stopped")
    if healthy:
        try:
            endpoint = browser().running_endpoint()
            print("Chrome: running" if endpoint else "Chrome: stopped")
        except Exception:
            print("Chrome: unavailable (check the JobPilot Chrome profile)")
    else:
        print("Chrome: not checked (backend is not healthy)")
    login_status = None
    if healthy:
        payload = request(f"{url}/api/browser/status", timeout=5)
        try:
            login_status = json.loads(payload)["sessions"] if payload else None
        except (ValueError, KeyError, TypeError):
            pass
    if isinstance(login_status, dict) and login_status:
        print("Logins:")
        print_sessions(login_status)
    else:
        print("Logins: unavailable (start the backend and JobPilot Chrome to check)")
    state = "unknown"
    if healthy and (payload := request(f"{url}/api/browser/mailbox", timeout=35)):
        try:
            state = json.loads(payload)["state"]
        except (ValueError, KeyError, TypeError):
            pass
    show_mailbox(state)
    if healthy and (payload := request(f"{url}/api/usage?days=1&recent=0", timeout=5)):
        try:
            print(usage_line(json.loads(payload)["today"]))
        except (ValueError, KeyError, TypeError):
            pass
    decision_url = settings().DECISION_MODEL_URL
    if not decision_url:
        print("Decision model: not configured (set DECISION_MODEL_URL in .env)")
        return
    # Reachability is a TCP connection, not an inference request or an auth check.
    try:
        parsed = urlsplit(decision_url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ValueError
        host = parsed.hostname
        if host == "localhost":
            host = "127.0.0.1"
        try:
            ipaddress.ip_address(host)
        except ValueError:
            print("Decision model: not checked (DNS lookup skipped; use an IP for TCP status)")
            return
        with socket.create_connection((host, parsed.port or (
            443 if parsed.scheme == "https" else 80
        )), timeout=2):
            print("Decision model: reachable (TCP; authentication/inference not checked)")
    except (OSError, ValueError):
        print("Decision model: unreachable (check DECISION_MODEL_URL and network access)")


def main() -> int:
    def interrupt(*_):
        raise KeyboardInterrupt("Interrupted. Retry with ./jobpilot start.")

    # Install before config/prerequisite checks and before waiting for the start lock.
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, interrupt)
    os.chdir(ROOT)
    os.umask(0o077)
    command = sys.argv[1]
    if command == "help":
        print(HELP)
        print(f"Native JobPilot, bound to 127.0.0.1:{configured_port()}.")
        print("State: data/jobpilot.pid; log: data/logs/backend.out.")
        return 0
    if command == "logs":
        if not LOG.exists():
            raise RuntimeError("No backend log yet. Run ./jobpilot start first.")
        os.execvp("tail", ["tail", "-n", "100", "-f", str(LOG)])
    options = parse_options(command, sys.argv[2:]) if command in ("start", "setup") else None
    use_service = autopilot = False
    with launcher_lock():
        if options is not None:
            remember_options(options)
        if command == "start":
            autopilot = options.autopilot
            use_service = service.installed(ROOT) and not owned(read_record(), ROOT)
            if not use_service:
                start(autopilot)
        elif command == "serve":
            return serve()
        elif command == "stop":
            stop("--chrome" in sys.argv[2:])
        elif command == "status":
            status()
        elif command == "install-service":
            service.install(ROOT, configured_port(), running=owned(read_record(), ROOT))
        elif command == "uninstall-service":
            service.uninstall(ROOT)
    # systemd's serve needs this same lock before it can exec the backend.
    if use_service:
        start_service(autopilot)
    if command == "setup":  # without the lock: it waits for the owner
        setup()
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (RuntimeError, OSError, subprocess.CalledProcessError, KeyboardInterrupt) as exc:
        print(f"JobPilot: {exc}", file=sys.stderr)
        raise SystemExit(1) from None
