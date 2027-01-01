"""The scripts beside the app: start, backup, and the migration of old application states."""

from __future__ import annotations

import sqlite3
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]


# ─── Backup script ────────────────────────────────────────────────────────────


def test_backup_db_creates_readable_copy(tmp_path: Path) -> None:
    """``scripts/backup_db.py`` produces a SQLite snapshot that opens cleanly."""
    src_db = tmp_path / "jobpilot.db"
    src_conn = sqlite3.connect(str(src_db))
    src_conn.executescript(
        """
        CREATE TABLE widgets (id INTEGER PRIMARY KEY, name TEXT);
        INSERT INTO widgets (name) VALUES ('alpha'), ('beta'), ('gamma');
        """
    )
    src_conn.commit()
    src_conn.close()

    out_dir = tmp_path / "backups"

    result = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "backup_db.py"),
            "--db",
            str(src_db),
            "--out",
            str(out_dir),
        ],
        capture_output=True,
        text=True,
        check=True,
    )

    snapshot_line = result.stdout.strip().splitlines()[-1]
    snapshot_path = Path(snapshot_line)
    assert snapshot_path.exists(), f"Backup file not created: {result.stdout!r}"
    assert snapshot_path.parent == out_dir
    assert snapshot_path.name.startswith("jobpilot-") and snapshot_path.suffix == ".db"

    # The snapshot must be a valid SQLite DB with the same data.
    snap_conn = sqlite3.connect(str(snapshot_path))
    try:
        rows = snap_conn.execute("SELECT name FROM widgets ORDER BY id").fetchall()
    finally:
        snap_conn.close()
    assert rows == [("alpha",), ("beta",), ("gamma",)]


def test_backup_db_missing_source_returns_nonzero(tmp_path: Path) -> None:
    """Missing source DB → non-zero exit, no crash."""
    result = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "backup_db.py"),
            "--db",
            str(tmp_path / "does-not-exist.db"),
            "--out",
            str(tmp_path / "backups"),
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0


# ─── start.py ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("env, expected", [
    ({"JOBPILOT_HOST": "0.0.0.0", "JOBPILOT_PORT": "9000"}, ("0.0.0.0", 9000)),
    ({"JOBPILOT_PORT": "not-a-number"}, ("127.0.0.1", 8000)),
])
def test_start_binds_where_the_environment_says(
    monkeypatch: pytest.MonkeyPatch, env: dict[str, str], expected: tuple[str, int]
) -> None:
    monkeypatch.syspath_prepend(str(REPO_ROOT))
    import start

    monkeypatch.delenv("JOBPILOT_HOST", raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    bound = {}
    monkeypatch.setattr(start, "uvicorn", SimpleNamespace(run=lambda _, **kw: bound.update(kw)))
    monkeypatch.setattr(start, "check_prerequisites", lambda *_: None)
    monkeypatch.setattr(start, "check_port", lambda *_: None)
    monkeypatch.setattr("threading.Timer", lambda *_: SimpleNamespace(start=lambda: None))
    start.main()
    assert (bound["host"], bound["port"]) == expected


# ─── Legacy-applied data migration ────────────────────────────────────────────


def test_migrate_legacy_applied_updates_rows(tmp_path: Path) -> None:
    """The migration UPDATEs legacy alias rows to 'applied' and is idempotent."""
    db = tmp_path / "jobpilot.db"
    conn = sqlite3.connect(str(db))
    conn.executescript(
        """
        CREATE TABLE applications (id INTEGER PRIMARY KEY, status TEXT);
        INSERT INTO applications (status) VALUES
            ('manual'), ('assisted'), ('applied'), ('pending'), ('manual');
        """
    )
    conn.commit()
    conn.close()

    result = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "migrate_legacy_applied.py"),
            "--db",
            str(db),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    # 3 rows were legacy ('manual', 'assisted', 'manual').
    assert "Migrated 3" in result.stderr or "Migrated 3" in result.stdout

    conn = sqlite3.connect(str(db))
    try:
        rows = sorted(r[0] for r in conn.execute("SELECT status FROM applications"))
    finally:
        conn.close()
    assert rows == ["applied", "applied", "applied", "applied", "pending"]

    # Idempotent — running again should report 0 and exit cleanly.
    result2 = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "migrate_legacy_applied.py"),
            "--db",
            str(db),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "Nothing to migrate" in (result2.stderr + result2.stdout)
