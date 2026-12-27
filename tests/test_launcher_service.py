"""User units and discovery alerts, with isolated commands and loopback HTTP."""

import asyncio
import builtins
import importlib
import json
import os
import secrets
import shutil
import subprocess
import sys
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts/launcher"


@pytest.fixture
def modules(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    return importlib.import_module("service"), importlib.import_module("check_alive")


@pytest.fixture
def health_server():
    reply = {"status": 200, "body": {"monitor_enabled": True, "last_poll_ok_at": None}}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            assert self.path == "/api/health"
            self.send_response(reply["status"])
            self.end_headers()
            body = reply["body"]
            self.wfile.write(body if isinstance(body, bytes) else json.dumps(body).encode())

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", reply
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def test_units_contain_no_secret_or_address(modules, tmp_path):
    service, _ = modules
    root = tmp_path / "repo with spaces %"
    root.mkdir()
    secret = secrets.token_hex(24)
    topic = f"http://127.0.0.1/{secrets.token_hex(12)}"
    (root / ".env").write_text(f"LLM_API_KEY={secret}\nNTFY_URL={topic}\n")
    units = service.unit_files(root, 8123)
    assert set(units) == {"jobpilot.service", "jobpilot-check.service", "jobpilot-check.timer"}
    all_text = "".join(units.values())
    assert secret not in all_text and topic not in all_text
    assert "WakeSystem=true" not in all_text
    assert "WakeSystem=false" in all_text
    escaped = str(root).replace("%", "%%")
    app = units["jobpilot.service"]
    for line in (
        "After=graphical-session.target", "PartOf=graphical-session.target",
        "StartLimitIntervalSec=600", "StartLimitBurst=5",
        "Type=exec", f"WorkingDirectory={escaped}", "Environment=JOBPILOT_PORT=8123",
        "UnsetEnvironment=PYTHONPATH", "Restart=on-failure", "RestartSec=30",
        "TimeoutStopSec=15", "KillMode=process", "OOMPolicy=continue",
        "WantedBy=graphical-session.target",
        f'ExecStart="{escaped}/.venv/bin/python" "{escaped}/scripts/launcher/main.py" serve',
    ):
        assert line in app.splitlines()
    assert '"http://127.0.0.1:8123"' in units["jobpilot-check.service"]
    assert "TimeoutStartSec=30min" in units["jobpilot-check.service"]
    for line in ("OnActiveSec=5min", "OnUnitActiveSec=15min", "AccuracySec=1min"):
        assert line in units["jobpilot-check.timer"]


@pytest.mark.parametrize("char", ['"', "'", "\\", "$", "\n", "\r", "\t", "\x00", "\x7f"])
def test_units_reject_unsafe_paths(modules, tmp_path, char):
    with pytest.raises(RuntimeError):
        modules[0].unit_files(tmp_path / ("repo" + char), 8000)


def test_dead_app_gives_one_alert(modules, tmp_path):
    _, alive = modules
    state = tmp_path / "data/alive.json"
    messages, sleeps = [], []
    reason = "JobPilot is not answering."
    current = [reason]
    success = [True]

    def notify(title, body):
        messages.append((title, body))
        return success[0]

    def run():
        return alive.run("", state, notify=notify, sleep=sleeps.append, check=lambda _: current[0])

    assert run() == 0
    assert state.exists()
    assert datetime.fromisoformat(json.loads(state.read_text())["since"]).tzinfo
    assert run() == 0
    current[0] = "JobPilot cannot read its database."
    assert run() == 0
    assert len(messages) == 1 and sleeps == [alive.SETTLE_S]
    current[0] = None
    success[0] = False
    assert run() == 1
    assert state.exists()
    success[0] = True
    assert run() == 0
    assert not state.exists()
    assert run() == 0
    assert messages[-1] == ("JobPilot works again", "The problem reported earlier is over.")
    current[0] = reason
    success[0] = False
    assert run() == 1
    assert not state.exists()
    success[0] = True
    assert run() == 0
    assert state.exists()
    assert len(messages) == 5


def test_one_recovery_message(modules, tmp_path):
    alive = modules[1]
    state = tmp_path / "alive.json"
    state.touch()
    messages = []
    for _ in range(2):
        assert alive.run("", state, notify=lambda *args: messages.append(args) or True,
                         check=lambda _: None) == 0
    assert messages == [("JobPilot works again", "The problem reported earlier is over.")]


def test_short_restart_gives_no_alert(modules, tmp_path):
    answers = iter(["JobPilot is not answering.", None])
    sleeps = []
    assert modules[1].run("", tmp_path / "alive.json", check=lambda _: next(answers),
                          sleep=sleeps.append, notify=lambda *_: pytest.fail("alert")) == 0
    assert sleeps == [modules[1].SETTLE_S]


def test_suspend_while_settling_gives_the_app_its_time_again(modules, tmp_path, monkeypatch):
    alive = modules[1]
    slept, sleeps = [0], []

    def sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) == 1:
            slept[0] = 8 * 3600

    monkeypatch.setattr(alive.time, "clock_gettime",
                        lambda clock: slept[0] if clock == alive.time.CLOCK_BOOTTIME else 0)
    answers = iter(["JobPilot is not answering.", None])
    assert alive.run("", tmp_path / "alive.json", check=lambda _: next(answers), sleep=sleep,
                     notify=lambda *_: pytest.fail("alert")) == 0
    assert sleeps == [alive.SETTLE_S] * 2


def test_any_folder_name_works_without_a_unit(unit_sandbox, tmp_path):
    assert not unit_sandbox[0].installed(tmp_path / "it's here")


@pytest.mark.parametrize("value", ["old", "naive", "invalid", 13, [], {}])
def test_old_poll_gives_alert(modules, health_server, value):
    url, reply = health_server
    old = datetime.now(timezone.utc) - timedelta(hours=4)
    if value == "old":
        value = old.isoformat()
    elif value == "naive":
        value = old.replace(tzinfo=None).isoformat()
    reply["body"]["last_poll_ok_at"] = value
    assert modules[1].check_alive(url) == "JobPilot has found no working job source for 3 hours."


def test_disabled_monitor_gives_no_alert(modules, health_server):
    url, reply = health_server
    reply["body"]["monitor_enabled"] = False
    assert modules[1].check_alive(url) is None


@pytest.mark.parametrize("hours", [-1, 1])
def test_recent_or_future_poll_gives_no_alert(modules, health_server, hours):
    url, reply = health_server
    reply["body"]["last_poll_ok_at"] = (
        datetime.now(timezone.utc) + timedelta(hours=hours)
    ).isoformat()
    assert modules[1].check_alive(url + "/") is None


def test_no_poll_yet(modules, health_server):
    assert modules[1].check_alive(health_server[0]) == (
        "JobPilot has not completed any job search yet."
    )


def test_database_503(modules, health_server):
    url, reply = health_server
    reply.update(status=503, body={"db": "error", "monitor_enabled": False})
    assert modules[1].check_alive(url) == "JobPilot cannot read its database."


@pytest.mark.parametrize("body", [{"status": "ok"}, [], None, b"not json", b"\xff"])
def test_foreign_or_bad_answer(modules, health_server, body):
    url, reply = health_server
    reply["body"] = body
    assert modules[1].check_alive(url) == "JobPilot is not answering."


def test_no_answer(modules, health_server):
    url, reply = health_server
    reply["status"] = 500
    reply["body"] = b""
    assert modules[1].check_alive(url) == "JobPilot is not answering."


@pytest.fixture
def unit_sandbox(modules, tmp_path, monkeypatch):
    service, _ = modules
    root = tmp_path / "repo with spaces"
    (root / ".venv/bin").mkdir(parents=True)
    (root / ".venv/bin/python").symlink_to(sys.executable)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    calls = tmp_path / "calls.jsonl"
    script = bin_dir / "systemctl"
    script.write_text(f"#!{sys.executable}\n" + '''
import json, os, sys
from pathlib import Path
with Path(os.environ["CALLS"]).open("a") as out:
    out.write(json.dumps(sys.argv[1:]) + "\\n")
if os.environ.get("FAIL_COMMAND") in sys.argv[2:3]:
    print("simulated failure", file=sys.stderr)
    sys.exit(1)
''')
    script.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("CALLS", str(calls))
    return service, root, calls


def test_install_prints_all_before_writing(unit_sandbox, monkeypatch, capsys):
    service, root, calls = unit_sandbox
    units = service.unit_files(root, 8123)
    original = Path.write_text

    def write(path, text, *args, **kwargs):
        if path.name in units:
            output = capsys.readouterr().out if not written else printed[0]
            for name, content in units.items():
                assert str(service.unit_dir() / name) in output
                assert content in output
            printed[:] = [output]
            written.append(path)
        return original(path, text, *args, **kwargs)

    written, printed = [], []
    monkeypatch.setattr(Path, "write_text", write)
    service.install(root, 8123, running=True)
    assert service.installed(root)
    assert len(written) == 3
    assert [json.loads(line)[1:] for line in calls.read_text().splitlines()] == [
        ["daemon-reload"], ["enable", "jobpilot.service", "jobpilot-check.timer"],
        ["restart", "jobpilot-check.timer"],
    ]
    output = capsys.readouterr().out
    for text in ("logged in", "./jobpilot install-service", "NTFY_URL", "./jobpilot stop"):
        assert text in output


@pytest.mark.parametrize("reinstall", [False, True])
@pytest.mark.parametrize("failure", ["daemon-reload", "enable"])
def test_install_rolls_back(unit_sandbox, monkeypatch, reinstall, failure):
    service, root, calls = unit_sandbox
    before = service.unit_files(root, 8122) if reinstall else {}
    service.unit_dir().mkdir(parents=True)
    for name, text in before.items():
        (service.unit_dir() / name).write_text(text)
    monkeypatch.setenv("FAIL_COMMAND", failure)
    with pytest.raises(RuntimeError, match="simulated failure"):
        service.install(root, 8123, running=False)
    assert {p.name: p.read_text() for p in service.unit_dir().iterdir()} == before
    commands = [json.loads(line)[1] for line in calls.read_text().splitlines()]
    # A failed reinstall must not switch off the service that was there.
    assert ("disable" in commands) is not reinstall and commands[-1] == "daemon-reload"


def test_other_checkout_untouched(unit_sandbox):
    service, root, calls = unit_sandbox
    service.unit_dir().mkdir(parents=True)
    unit = service.unit_dir() / "jobpilot.service"
    text = service.unit_files(root / "other", 8123)[unit.name]
    unit.write_text(text)
    assert not service.installed(root)
    with pytest.raises(RuntimeError):
        service.install(root, 8123, running=False)
    service.uninstall(root)
    assert unit.read_text() == text and not calls.exists()


def test_install_start_and_uninstall(unit_sandbox):
    service, root, calls = unit_sandbox
    service.install(root, 8123, running=False)
    assert json.loads(calls.read_text().splitlines()[-1])[1:] == ["start", "jobpilot.service"]
    state = root / "data/alive.json"
    state.parent.mkdir()
    state.touch()
    service.uninstall(root)
    assert not state.exists() and not list(service.unit_dir().iterdir())
    assert [json.loads(line)[1:] for line in calls.read_text().splitlines()[-3:]] == [
        ["disable", "--now", "jobpilot.service", "jobpilot-check.timer"],
        ["stop", "jobpilot-check.service"], ["daemon-reload"],
    ]


def test_missing_systemctl_or_python(unit_sandbox, monkeypatch):
    service, root, calls = unit_sandbox
    (root / ".venv/bin/python").unlink()
    with pytest.raises(RuntimeError, match="python"):
        service.install(root, 8123, running=False)
    monkeypatch.setenv("PATH", "")
    with pytest.raises(RuntimeError, match="systemd"):
        service.install(root, 8123, running=False)
    with pytest.raises(RuntimeError):
        service.systemctl("status")
    assert not calls.exists()


def test_unit_dir_relative_xdg_falls_back(unit_sandbox, monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", "relative")
    assert unit_sandbox[0].unit_dir() == tmp_path / ".config/systemd/user"


def test_systemd_verify(modules, tmp_path):
    binary = shutil.which("systemd-analyze")
    if not binary:
        pytest.skip("systemd-analyze missing")
    root = tmp_path / "repo with spaces %"
    (root / ".venv/bin").mkdir(parents=True)
    (root / ".venv/bin/python").symlink_to(sys.executable)
    (root / "scripts/launcher").mkdir(parents=True)
    for name in ("main.py", "check_alive.py"):
        (root / "scripts/launcher" / name).touch()
    paths = []
    for name, text in modules[0].unit_files(root, 8123).items():
        path = tmp_path / name
        path.write_text(text)
        paths.append(str(path))
    result = subprocess.run([binary, "--user", "verify", *paths], capture_output=True,
                            text=True, env={**os.environ, "HOME": str(tmp_path)}, timeout=10)
    assert result.returncode == 0, result.stdout + result.stderr


def test_health_monitor_fields_and_newest_poll(test_app, monkeypatch):
    from backend.config import settings
    from backend.database import AsyncSessionLocal
    from backend.models.job import JobSource

    monkeypatch.setattr(settings, "MONITOR_ENABLED", True)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    expected = now - timedelta(hours=1)

    async def seed():
        async with AsyncSessionLocal() as db:
            for i, (config, date, enabled) in enumerate([
                ({"adapter": "stub"}, now - timedelta(hours=2), True),
                ({"adapter": "stub"}, expected, False),
                ({}, now, True), ([], now, True), (None, now, True),
            ]):
                db.add(JobSource(name=f"source-{i}", type="stub", config=config,
                                 last_scraped_at=date, enabled=enabled))
            await db.commit()

    assert test_app.get("/api/health").json()["last_poll_ok_at"] is None
    asyncio.run(seed())
    data = test_app.get("/api/health").json()
    assert data["monitor_enabled"] is True
    assert datetime.fromisoformat(data["last_poll_ok_at"]) == expected.replace(tzinfo=timezone.utc)
    monkeypatch.setattr(settings, "MONITOR_ENABLED", False)
    assert test_app.get("/api/health").json()["monitor_enabled"] is False


@pytest.mark.parametrize("mode,local,claude,ok,error", [
    ("off", False, False, None, None),
    ("local", True, False, True, None),
    ("local", False, True, False, "local_model_not_set"),
    ("claude", True, False, False, "claude_not_found"),
    ("claude", False, True, True, None),
    ("auto", True, False, True, None),
    ("auto", False, True, False, "local_model_not_set"),
    ("auto", False, False, False, "local_model_not_set"),
])
def test_health_form_model_settings_only(test_app, monkeypatch, mode, local, claude, ok, error):
    from backend.applier.harness import form_config

    config = SimpleNamespace(mode=mode, url="http://127.0.0.1" if local else "",
                             model="stub" if local else "")
    load = AsyncMock(return_value=config)
    monkeypatch.setattr(form_config, "load_form_config", load)
    monkeypatch.setattr(shutil, "which",
                        lambda name: "stub" if name == "claude" and claude else None)
    original = builtins.__import__

    def guarded(name, *args, **kwargs):
        if name.startswith(("backend.applier.harness.providers", "backend.llm")):
            pytest.fail("health must not import model clients")
        return original(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", guarded)
    response = test_app.get("/api/health")
    assert response.status_code == 200
    data = response.json()
    assert (data["form_model_ok"], data["form_model_error"]) == (ok, error)
    assert config.url not in response.text if config.url else True
    load.assert_awaited_once()


def test_health_unreadable_form_settings(test_app, monkeypatch):
    from backend.applier.harness import form_config

    monkeypatch.setattr(form_config, "load_form_config", AsyncMock(side_effect=RuntimeError("bad")))
    response = test_app.get("/api/health")
    assert response.status_code == 200
    assert response.json()["form_model_error"] == "settings_unreadable"
    assert response.json()["form_model_ok"] is False


def test_health_poll_query_failure_skips_model(test_app, monkeypatch):
    from backend import database
    from backend.applier.harness import form_config

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            pass

        async def execute(self, query):
            if str(query) == "SELECT 1":
                return SimpleNamespace(scalar_one=lambda: 1)
            raise RuntimeError("poll query failed")

    load = AsyncMock()
    monkeypatch.setattr(form_config, "load_form_config", load)
    monkeypatch.setattr(database, "AsyncSessionLocal", Session)
    response = test_app.get("/api/health")
    assert response.status_code == 503
    assert response.json()["form_model_ok"] is None
    assert response.json()["form_model_error"] is None
    load.assert_not_called()


def test_send_posts_and_hides_failed_topic(modules, monkeypatch, capsys):
    alive = modules[1]
    seen = []

    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

    def opened(request, timeout):
        seen.append((request, timeout))
        return Response()

    monkeypatch.setattr(alive, "urlopen", opened)
    topic = f"http://127.0.0.1/{secrets.token_hex(16)}"
    assert alive.send(topic, "JobPilot needs you", "JobPilot is not answering.")
    request, timeout = seen[0]
    assert request.method == "POST" and timeout == 10
    assert request.get_header("Title") == "JobPilot needs you"
    assert request.data == b"JobPilot is not answering."

    def failed(*args, **kwargs):
        raise OSError(topic)

    monkeypatch.setattr(alive, "urlopen", failed)
    assert not alive.send(topic, "title", "body")
    assert capsys.readouterr().out == "OSError\n"


def test_ntfy_reads_dotenv_and_env_wins(modules, tmp_path, monkeypatch):
    _, alive = modules
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("NTFY_URL")
    topic = f"http://127.0.0.1/{secrets.token_hex(16)}"
    (tmp_path / ".env").write_text(f'export ntfy_url="{topic}"\n')
    assert alive.ntfy_url() == topic
    monkeypatch.setenv("NTFY_URL", "")
    assert alive.ntfy_url() == ""


def test_main_without_ntfy_sends_nothing(modules, tmp_path, monkeypatch, capsys):
    _, alive = modules
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("NTFY_URL", "")
    monkeypatch.setattr(sys, "argv", ["check_alive.py", "http://127.0.0.1"])
    monkeypatch.setattr(alive, "ROOT", tmp_path)

    def run(url, state, *, notify):
        assert url == "http://127.0.0.1" and state == tmp_path / "data/alive.json"
        assert notify("title", "body") is False
        return 1

    monkeypatch.setattr(alive, "run", run)
    assert alive.main() == 1
    assert capsys.readouterr().out == "NTFY_URL is not set; no alert sent\n"


def test_check_bypasses_proxies(modules, health_server, monkeypatch):
    url, reply = health_server
    reply["body"]["monitor_enabled"] = False
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("no_proxy", "")
    monkeypatch.setenv("NO_PROXY", "")
    assert modules[1].check_alive(url) is None
