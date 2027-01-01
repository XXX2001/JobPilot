"""The mail of an application: link, list, unlink."""

from __future__ import annotations

import asyncio

from sqlalchemy import select
from starlette.testclient import TestClient

from backend.database import AsyncSessionLocal
from backend.models.application import Application

from tests.factories import (
    make_application,
    make_gmail_message,
)


async def _seed_app() -> int:
    async with AsyncSessionLocal() as session:
        app = make_application(method="manual", status="applied")
        from tests.factories import _now as factory_now

        app.applied_at = factory_now()
        session.add(app)
        await session.commit()
        return app.id


async def _seed_msg(mid: str, category: str = "ats_ack") -> int:
    async with AsyncSessionLocal() as session:
        msg = make_gmail_message(
            gmail_message_id=mid,
            gmail_thread_id=f"t-{mid}",
            category=category,
        )
        session.add(msg)
        await session.commit()
        return msg.id


def test_unlinked_returns_non_noise_messages_without_link(test_app: TestClient):
    asyncio.run(_seed_msg("m1", category="ats_ack"))
    asyncio.run(_seed_msg("m-noise", category="noise"))
    resp = test_app.get("/api/correspondence/unlinked")
    assert resp.status_code == 200
    items = resp.json()["items"]
    ids = {it["gmail_message_id"] for it in items}
    assert "m1" in ids
    assert "m-noise" not in ids


def test_list_for_application_returns_oldest_first(test_app: TestClient):
    app_id = asyncio.run(_seed_app())
    m1 = asyncio.run(_seed_msg("m-a"))
    m2 = asyncio.run(_seed_msg("m-b"))
    for mid in (m1, m2):
        r = test_app.post(
            "/api/correspondence/link",
            json={"application_id": app_id, "gmail_message_id": mid},
        )
        assert r.status_code == 201

    resp = test_app.get(f"/api/correspondence/{app_id}")
    assert resp.status_code == 200
    msgs = resp.json()["messages"]
    assert [m["gmail_message_id"] for m in msgs] == ["m-a", "m-b"]


def test_gmail_status_returns_not_connected_when_no_credential(test_app: TestClient):
    # T8: the per-test wipe in conftest guarantees a fresh DB here, so this
    # assertion is now deterministic (pre-T8 a prior test could leave a
    # credential row behind and flip ``connected`` to True).
    resp = test_app.get("/api/gmail/status")
    assert resp.status_code == 200
    data = resp.json()
    assert data["connected"] is False
    assert data["email_address"] is None
    assert data["message_count"] == 0


def test_link_twice_is_refused_and_unlink_resets_the_time(test_app: TestClient):
    app_id = asyncio.run(_seed_app())
    msg_id = asyncio.run(_seed_msg("m-dup"))
    body = {"application_id": app_id, "gmail_message_id": msg_id}
    first = test_app.post("/api/correspondence/link", json=body)
    assert first.status_code == 201
    assert test_app.post("/api/correspondence/link", json=body).status_code == 409

    assert test_app.delete(f"/api/correspondence/{first.json()['id']}").status_code == 204

    async def _read():
        async with AsyncSessionLocal() as session:
            return (await session.get(Application, app_id)).last_correspondence_at

    assert asyncio.run(_read()) is None
