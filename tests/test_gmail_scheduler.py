from __future__ import annotations

from unittest.mock import AsyncMock, patch

from backend.database import AsyncSessionLocal
from backend.gmail.credentials import save_credential
from backend.main import _run_gmail_poll


async def test_the_poll_asks_every_enabled_account_and_survives_one_that_fails():
    async with AsyncSessionLocal() as session:
        for name in ("a", "b"):
            await save_credential(session, f"{name}@example.com", "rt", ["gmail.readonly"])
        off = await save_credential(session, "off@example.com", "rt", ["gmail.readonly"])
        off.enabled = False
        await session.commit()
    with patch("backend.main.sync_account", AsyncMock(side_effect=RuntimeError("down"))) as sync:
        await _run_gmail_poll()
    assert [call.args[1] for call in sync.await_args_list] == ["a@example.com", "b@example.com"]
