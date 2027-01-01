"""The WebSocket endpoint, the connected clients and the broadcasts to them."""

from __future__ import annotations

import logging
from typing import assert_never

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from pydantic import TypeAdapter, ValidationError

from backend.api.ws_models import (
    CancelApply,
    ClientMessage,
    LoginCancel,
    LoginDone,
    Ping,
    Pong,
    Status,
    WSMessage,
)

router = APIRouter()
logger = logging.getLogger(__name__)
_client_message: TypeAdapter[ClientMessage] = TypeAdapter(ClientMessage)


class ConnectionManager:
    """The open windows of the app. A window that cannot be reached is dropped."""

    def __init__(self) -> None:
        self.clients: set[WebSocket] = set()

    async def broadcast(self, message: WSMessage) -> None:
        payload = message.model_dump_json()
        for client in list(self.clients):
            try:
                await client.send_text(payload)
            except Exception:  # noqa: BLE001 - the window is gone
                self.clients.discard(client)


manager = ConnectionManager()


async def broadcast_status(message: str, progress: float = 0.0) -> None:
    await manager.broadcast(Status(message=message, progress=progress))


async def _answer(websocket: WebSocket, message: ClientMessage) -> None:
    match message:
        case Ping():
            await websocket.send_text(Pong().model_dump_json())
        case CancelApply(job_id=job_id):
            websocket.app.state.apply_engine.signal_cancel(job_id)
        case LoginDone() | LoginCancel():
            pass  # the run looks at the page itself; the window only closes its dialog
        case _:
            assert_never(message)


@router.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket) -> None:
    await websocket.accept()
    manager.clients.add(websocket)
    try:
        runner = websocket.app.state.batch_runner
        if runner.running and runner.last_status:  # a window that reconnects during a run
            await websocket.send_text(runner.last_status.model_dump_json())
        async for data in websocket.iter_text():
            try:
                message = _client_message.validate_json(data)
            except ValidationError:
                logger.warning("WS: a message of an unknown kind was ignored")
                continue
            await _answer(websocket, message)
    except WebSocketDisconnect:
        pass
    finally:
        manager.clients.discard(websocket)
