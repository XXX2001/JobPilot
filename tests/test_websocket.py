"""The WebSocket: what the open pages are told, and what they may ask."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from pydantic import TypeAdapter

from backend.api.ws import ConnectionManager
from backend.api.ws_models import Status, WSMessage


def test_ping_is_answered_and_an_unknown_message_is_ignored(test_app):
    with test_app.websocket_connect("/ws") as ws:
        for bad in ({"type": "unknown_event"}, [], {"type": "cancel_apply"}):
            ws.send_json(bad)
        ws.send_json({"type": "ping"})
        assert ws.receive_json() == {"type": "pong"}


def test_cancel_in_the_review_window_reaches_the_form(test_app, monkeypatch):
    engine = MagicMock()
    monkeypatch.setattr(test_app.app.state, "apply_engine", engine)
    with test_app.websocket_connect("/ws") as ws:
        ws.send_json({"type": "cancel_apply", "job_id": 7})
        ws.send_json({"type": "login_done", "site": "linkedin"})
        ws.send_json({"type": "ping"})
        assert ws.receive_json() == {"type": "pong"}
    engine.signal_cancel.assert_called_once_with(7)


def test_a_page_that_opens_during_a_run_is_told_its_last_line(test_app, monkeypatch):
    runner = SimpleNamespace(running=True, last_status=Status(message="Searching", progress=0.3))
    monkeypatch.setattr(test_app.app.state, "batch_runner", runner)
    with test_app.websocket_connect("/ws") as ws:
        assert ws.receive_json() == {"type": "status", "message": "Searching", "progress": 0.3}


async def test_a_page_that_is_gone_is_dropped_and_the_others_are_told():
    manager = ConnectionManager()
    gone, page = AsyncMock(), AsyncMock()
    gone.send_text.side_effect = RuntimeError("closed")
    manager.clients |= {gone, page}
    await manager.broadcast(Status(message="hello"))
    assert manager.clients == {page}
    sent = TypeAdapter(WSMessage).validate_json(page.send_text.await_args.args[0])
    assert sent == Status(message="hello")


def test_every_declared_server_message_is_sent():
    """A frame that no code sends is a promise the frontend waits on for nothing."""
    from pathlib import Path
    from typing import get_args

    from backend.api import ws_models

    backend = Path(ws_models.__file__).parents[1]
    code = "".join(
        p.read_text(encoding="utf-8") for p in backend.rglob("*.py") if p.name != "ws_models.py"
    )
    models = get_args(get_args(ws_models.WSMessage)[0])
    assert models and [m.__name__ for m in models if f"{m.__name__}(" not in code] == []
