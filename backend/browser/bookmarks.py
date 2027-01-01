"""The "JobPilot" bookmark of the JobPilot profile. Edit only while no Chrome uses the profile."""

from __future__ import annotations

import json
import logging
import os
import tempfile
import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

logger = logging.getLogger(__name__)

_EPOCH_1601_S = 11_644_473_600  # Chrome counts microseconds from 1601.


def add_bookmark(data_dir: Path, url: str, name: str = "JobPilot") -> bool:
    """Add *url* to the bookmarks bar when it is not there. True when the file was written.

    A file that cannot be understood is left exactly as it is.
    """
    path = data_dir / "Default" / "Bookmarks"
    if not path.parent.is_dir():
        return False
    temporary = None
    try:
        try:
            book: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            book = _empty()
        bar: list[dict[str, Any]] = book["roots"]["bookmark_bar"]["children"]
        if any(node.get("url") == url for node in _nodes(bar)):
            return False
        roots = [cast(dict[str, Any], r) for r in book["roots"].values() if isinstance(r, dict)]
        ids = [int(node["id"]) for node in _nodes(roots)]
        bar.append({"date_added": str(int((time.time() + _EPOCH_1601_S) * 1_000_000)),
                    "guid": str(uuid.uuid4()), "id": str(max(ids, default=0) + 1),
                    "name": name, "type": "url", "url": url})
        # They cover the old content; Chrome writes new ones.
        book.pop("checksum", None)
        book.pop("checksum_sha256", None)
        handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=".bookmarks-")
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            json.dump(book, out, indent=3, ensure_ascii=False)
        os.replace(temporary, path)
        return True
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        logger.warning("The JobPilot bookmark was not added: %s", exc)
        if temporary:
            Path(temporary).unlink(missing_ok=True)
        return False


def _nodes(children: list[dict[str, Any]]) -> Iterator[dict[str, Any]]:
    for node in children:
        yield node
        yield from _nodes(node.get("children", []))


def _empty() -> dict[str, Any]:
    names = {"bookmark_bar": "Bookmarks bar", "other": "Other bookmarks",
             "synced": "Mobile bookmarks"}
    return {"roots": {key: {"children": [], "id": str(number), "name": name, "type": "folder"}
                      for number, (key, name) in enumerate(names.items(), 1)},
            "version": 1}
