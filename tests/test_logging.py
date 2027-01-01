"""Tests for backend.logging_config.

Covers:
  * JSON file output is valid JSON with the documented fields.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from backend.database import init_db
from backend.logging_config import configure_logging


@pytest.fixture(autouse=True)
def _reset_logging():
    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    yield
    for handler in [one for one in root.handlers if one not in handlers]:
        root.removeHandler(handler)
        handler.close()
    root.setLevel(level)


def test_json_line_written_to_rotating_file(tmp_path: Path):
    configure_logging(tmp_path, "info")

    logger = logging.getLogger("jobpilot.test")
    logger.info("hello world", extra={"job_id": 42})

    # Flush all handlers so the file is on disk.
    for h in logging.getLogger().handlers:
        h.flush()

    log_path = tmp_path / "logs" / "jobpilot.log"
    assert log_path.exists(), "rotating file handler did not create log file"

    lines = [ln for ln in log_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert lines, "no log lines were written"

    record = None
    for ln in lines:
        parsed = json.loads(ln)
        if parsed.get("msg") == "hello world":
            record = parsed
            break
    assert record is not None, f"target log line not found in {lines}"

    # Documented fields are present.
    for key in ("ts", "level", "logger", "msg", "module", "line"):
        assert key in record, f"missing field {key!r} in {record}"

    assert record["level"] == "INFO"
    assert record["logger"] == "jobpilot.test"
    assert record["msg"] == "hello world"
    assert isinstance(record["line"], int)

    # Caller extras land under "extra".
    assert record.get("extra", {}).get("job_id") == 42


def test_exc_info_is_serialized_as_string(tmp_path: Path):
    configure_logging(tmp_path, "info")
    logger = logging.getLogger("jobpilot.test.exc")
    try:
        raise ValueError("boom")
    except ValueError:
        logger.exception("caught it")

    for h in logging.getLogger().handlers:
        h.flush()

    log_path = tmp_path / "logs" / "jobpilot.log"
    payloads = [
        json.loads(ln)
        for ln in log_path.read_text(encoding="utf-8").splitlines()
        if ln.strip()
    ]
    target = next((p for p in payloads if p.get("msg") == "caught it"), None)
    assert target is not None
    assert "exc_info" in target
    assert "ValueError" in target["exc_info"]
    assert "boom" in target["exc_info"]


async def test_the_migration_at_startup_keeps_the_log_file_and_the_level(tmp_path: Path):
    configure_logging(tmp_path, "info")
    await init_db()
    logging.getLogger("backend.applier").info("after the migration")
    logging.getLogger("httpx").info("GET https://site.test/?key=secret")
    written = (tmp_path / "logs" / "jobpilot.log").read_text(encoding="utf-8")
    assert "after the migration" in written and "secret" not in written
