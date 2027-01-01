"""W07 / F11 — review decisions name the reviewed snapshot and are acknowledged once."""

from __future__ import annotations

import pytest
from starlette.testclient import TestClient

from backend.applier.engine import ApplicationEngine, ReviewConflict
from backend.applier.review import Attempt

MID = 4242


@pytest.fixture
def engine() -> ApplicationEngine:
    e = ApplicationEngine(daily_limit=10)
    e._attempts[MID] = Attempt(MID)
    return e


def _review(engine: ApplicationEngine) -> dict:
    return engine._attempts[MID].record({"#name": "Ada"}, None)


def _approve(engine, snap, key="key-one", fields=None):
    return engine.decide(
        MID,
        review_id=snap["review_id"],
        revision=snap["revision"],
        decision="approve",
        fields=fields or {},
        idempotency_key=key,
    )


def test_premature_approval_before_any_review_is_rejected(engine):
    with pytest.raises(ReviewConflict):
        engine.decide(
            MID, review_id="x", revision=1, decision="approve", fields={}, idempotency_key="k"
        )
    assert not engine._attempts[MID].confirm.is_set()


def test_approval_of_the_current_review_confirms_and_carries_corrections(engine):
    snap = _review(engine)
    ack = _approve(engine, snap, fields={"#name": "Ada L."})
    assert ack["decision"] == "approve" and ack["revision"] == snap["revision"]
    assert engine._attempts[MID].confirm.is_set()
    assert engine._attempts[MID].corrections == {"#name": "Ada L."}


def test_stale_revision_is_rejected(engine):
    """Two tabs: tab A still shows revision 1 after the snapshot changed."""
    old = _review(engine)
    _review(engine)  # page re-filled → revision 2
    with pytest.raises(ReviewConflict):
        _approve(engine, old)
    assert not engine._attempts[MID].confirm.is_set()


def test_duplicate_command_returns_the_saved_ack_once(engine):
    snap = _review(engine)
    first = _approve(engine, snap, key="same-key")
    assert _approve(engine, snap, key="same-key") == first
    with pytest.raises(ReviewConflict):  # same key, different payload
        _approve(engine, snap, key="same-key", fields={"#name": "Other"})
    with pytest.raises(ReviewConflict):  # consumed review, new key
        _approve(engine, snap, key="another-key")


def test_cancel_decision_cancels(engine):
    snap = _review(engine)
    engine.decide(
        MID,
        review_id=snap["review_id"],
        revision=snap["revision"],
        decision="cancel",
        fields={},
        idempotency_key="c",
    )
    assert engine._attempts[MID].cancel.is_set() and not engine._attempts[MID].confirm.is_set()


def test_http_decision_returns_ack_and_409_on_conflict(test_app: TestClient):
    eng: ApplicationEngine = test_app.app.state.apply_engine  # type: ignore[attr-defined]
    attempt = eng._attempts[MID] = Attempt(MID)
    snap = attempt.record({}, None)
    body = {
        "review_id": snap["review_id"],
        "revision": snap["revision"],
        "decision": "approve",
        "fields": {},
        "idempotency_key": "http-key-1",
    }
    try:
        state = test_app.get(f"/api/applications/{MID}/review-state").json()
        assert state["review_id"] == snap["review_id"] and state["revision"] == snap["revision"]

        ok = test_app.post(f"/api/applications/{MID}/review-decision", json=body)
        assert ok.status_code == 200, ok.text
        assert ok.json()["decision"] == "approve"
        assert (
            test_app.post(f"/api/applications/{MID}/review-decision", json=body).json() == ok.json()
        )
        stale = test_app.post(
            f"/api/applications/{MID}/review-decision", json={**body, "idempotency_key": "http-key-2"}
        )
        assert stale.status_code == 409
    finally:
        del eng._attempts[MID]
    assert test_app.get(f"/api/applications/{MID}/review-state").status_code == 404


def test_legacy_ws_confirm_no_longer_approves(test_app: TestClient):
    eng: ApplicationEngine = test_app.app.state.apply_engine  # type: ignore[attr-defined]
    attempt = eng._attempts[MID] = Attempt(MID)
    try:
        attempt.record({}, None)
        with test_app.websocket_connect("/ws", headers={"Origin": "http://localhost:8000"}) as ws:
            ws.send_json({"type": "confirm_submit", "job_id": MID})
            ws.send_json({"type": "ping"})
            assert ws.receive_json()["type"] == "pong"
        assert not attempt.confirm.is_set()
    finally:
        del eng._attempts[MID]


# ── W08: corrections are bound to the server's field inventory ───────────────


def test_correction_to_a_field_outside_the_snapshot_is_rejected(engine):
    snap = _review(engine)  # inventory: {"#name"}
    with pytest.raises(ReviewConflict):
        _approve(engine, snap, fields={"input[type=file]": "/etc/passwd"})
    assert not engine._attempts[MID].confirm.is_set()


def test_only_changed_values_become_corrections(engine):
    snap = _review(engine)
    _approve(engine, snap, fields={"#name": "Ada"})  # unchanged echo of the snapshot
    assert engine._attempts[MID].corrections == {}
