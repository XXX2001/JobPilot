"""One JSON object per log line, on stderr and in ``<data>/logs/jobpilot.log``."""

from __future__ import annotations

import json
import logging
import sys
from datetime import UTC, datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import override

#: What every record holds; anything else on it came with ``extra=``.
_STANDARD = {*vars(logging.makeLogRecord({})), "message", "asctime", "taskName"}


#: Libraries that write a line per request (with its whole address) or per tick.
_QUIET = ("httpx", "httpcore", "apscheduler", "scrapling", "browser_use", "openai", "anthropic")


class JSONFormatter(logging.Formatter):
    @override
    def format(self, record: logging.LogRecord) -> str:
        line: dict[str, object] = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
            "module": record.module,
            "line": record.lineno,
        }
        if extra := {key: value for key, value in vars(record).items() if key not in _STANDARD}:
            line["extra"] = extra
        if record.exc_info:
            line["exc_info"] = self.formatException(record.exc_info)
        if record.stack_info:
            line["stack_info"] = self.formatStack(record.stack_info)
        return json.dumps(line, default=repr, ensure_ascii=False)


def _attach(handler: logging.Handler) -> None:
    handler.setFormatter(JSONFormatter())
    logging.getLogger().addHandler(handler)


def configure_logging(data_dir: Path, level: str) -> None:
    """A second call replaces the handlers of the first. An unknown level is INFO."""
    root = logging.getLogger()
    for handler in [one for one in root.handlers if isinstance(one.formatter, JSONFormatter)]:
        root.removeHandler(handler)
        handler.close()
    root.setLevel(logging.getLevelNamesMapping().get(level.strip().upper(), logging.INFO))
    for name in _QUIET:
        logging.getLogger(name).setLevel(max(logging.WARNING, root.level))
    _attach(logging.StreamHandler(sys.stderr))
    try:
        folder = data_dir / "logs"
        folder.mkdir(parents=True, exist_ok=True)
        _attach(RotatingFileHandler(
            folder / "jobpilot.log", maxBytes=10 * 1024 * 1024, backupCount=5, encoding="utf-8"))
    except OSError as exc:
        logging.getLogger(__name__).warning("The log file could not be opened: %s", exc)
