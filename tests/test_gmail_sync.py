"""Gmail sync worker tests — refactored to drop the ``sync-uN`` prefix workaround.

Pre-T8 every credential email was prefixed (``sync-u1``, ``sync-u2``, …) so
the unique constraint on ``gmail_credentials.email_address`` wouldn't
collide across the shared session-DB. T8's per-test wipe means every test
starts at a clean DB; the plain ``user@example.com`` address is enough.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import httpx
import pytest

from sqlalchemy import select

from backend.database import AsyncSessionLocal
from backend.gmail.credentials import save_credential
from backend.gmail.sync import GmailSyncWorker
from backend.models.gmail import GmailCredential, GmailMessage

EMAIL = "user@example.com"


async def _seed_credential() -> None:
    async with AsyncSessionLocal() as session:
        await save_credential(session, EMAIL, "rt", ["gmail.readonly"])
        await session.commit()


def _msg_payload(mid: str, thread: str, sender: str, subject: str, snippet: str = "..."):
    return {
        "id": mid,
        "threadId": thread,
        "snippet": snippet,
        "payload": {"headers": [
            {"name": "From", "value": sender},
            {"name": "Subject", "value": subject},
            {"name": "Date", "value": "Fri, 23 May 2026 10:00:00 +0000"},
            {"name": "To", "value": "user@example.com"},
        ]},
        "internalDate": "1748000000000",
    }


class _FakeClient:
    """Async-context-manager-shaped stub for backend.gmail.client.GmailRestClient.

    NOTE: when this fake gets used in two places (here + test_gmail_ws.py +
    test_gmail_smoke.py) it should move to ``tests/fakes/gmail.py``. We
    keep it inline here as the exemplar refactor; the broader DRY pass is
    out of scope for T8.
    """

    def __init__(self, *, list_pages, history_pages, get_messages):
        self._list_pages = list_pages
        self._history_pages = history_pages
        self._get = get_messages
        self.history_calls: list[str] = []
        self.calls: list[str] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return None

    async def get_profile(self):
        self.calls.append("profile")
        return {"historyId": 12345}

    async def messages_list(self, q: str | None = None, page_token: str | None = None):
        self.calls.append("list")
        page = self._list_pages.pop(0)
        if isinstance(page, Exception):
            raise page
        return page

    async def history_list(self, start_history_id: str, page_token: str | None = None):
        self.history_calls.append(start_history_id)
        self.calls.append("history")
        page = self._history_pages.pop(0)
        if isinstance(page, Exception):
            raise page
        return page

    async def messages_get(self, message_id: str):
        self.calls.append("get:" + message_id)
        payload = self._get[message_id]
        if isinstance(payload, Exception):
            raise payload
        return payload


@pytest.fixture(autouse=True)
def _no_retry_delay(monkeypatch):
    monkeypatch.setattr("backend.gmail.sync._RETRY_DELAYS_S", (0, 0))


async def test_first_run_backfills_from_messages_list():
    await _seed_credential()

    fake_msgs = {
        "m-1": _msg_payload(
            "m-1", "t-1", "no-reply@greenhouse.io", "We received your application"
        ),
        "m-2": _msg_payload("m-2", "t-2", "friend@gmail.com", "lunch?"),
    }
    fake = _FakeClient(
        list_pages=[
            {
                "messages": [{"id": "m-1"}, {"id": "m-2"}],
                "nextPageToken": None,
            }
        ],
        history_pages=[],
        get_messages=fake_msgs,
    )

    with patch("backend.gmail.sync.GmailRestClient", return_value=fake):
        worker = GmailSyncWorker(
            token_manager=AsyncMock(access_token=AsyncMock(return_value="tok"))
        )
        synced = await worker.sync_now(EMAIL)
    assert synced == 2
    assert fake.calls[:2] == ["profile", "list"]

    async with AsyncSessionLocal() as session:
        rows = (
            await session.execute(
                select(GmailMessage).where(GmailMessage.account_email == EMAIL)
            )
        ).scalars().all()
        assert {r.gmail_message_id for r in rows} == {"m-1", "m-2"}
        m1 = next(r for r in rows if r.gmail_message_id == "m-1")
        assert m1.category == "ats_ack"
        assert m1.classified_by == "heuristic"
        assert m1.from_domain == "greenhouse.io"
        cred = (
            await session.execute(
                select(GmailCredential).where(GmailCredential.email_address == EMAIL)
            )
        ).scalar_one()
        assert cred.history_id == "12345"
        assert cred.last_synced_at is not None


async def test_second_run_uses_history_list_delta():
    await _seed_credential()
    # Pre-seed history_id so we go down the delta path.
    async with AsyncSessionLocal() as session:
        cred = (
            await session.execute(
                select(GmailCredential).where(GmailCredential.email_address == EMAIL)
            )
        ).scalar_one()
        cred.history_id = "100"
        await session.commit()

    fake = _FakeClient(
        list_pages=[],
        history_pages=[
            {
                "history": [
                    {"messagesAdded": [{"message": {"id": "m-3", "threadId": "t-3"}}]}
                ],
                "historyId": "150",
            }
        ],
        get_messages={
            "m-3": _msg_payload(
                "m-3", "t-3", "recruiter@acme.com", "Interview invitation — next steps"
            )
        },
    )
    with patch("backend.gmail.sync.GmailRestClient", return_value=fake):
        worker = GmailSyncWorker(
            token_manager=AsyncMock(access_token=AsyncMock(return_value="tok"))
        )
        synced = await worker.sync_now(EMAIL)
    assert synced == 1
    assert fake.history_calls == ["100"]

    async with AsyncSessionLocal() as session:
        m3 = (
            await session.execute(
                select(GmailMessage).where(GmailMessage.gmail_message_id == "m-3")
            )
        ).scalar_one()
        assert m3.category == "interview_invite"


async def test_dedup_via_unique_constraint_doesnt_crash():
    """Re-syncing a message we've already stored is a no-op, not a crash."""
    await _seed_credential()
    fake_msgs = {
        "m-4": _msg_payload(
            "m-4", "t-4", "no-reply@greenhouse.io", "We received your app"
        )
    }
    fake_a = _FakeClient(
        list_pages=[
            {
                "messages": [{"id": "m-4"}],
                "nextPageToken": None,
            }
        ],
        history_pages=[],
        get_messages=fake_msgs,
    )
    with patch("backend.gmail.sync.GmailRestClient", return_value=fake_a):
        worker = GmailSyncWorker(
            token_manager=AsyncMock(access_token=AsyncMock(return_value="tok"))
        )
        await worker.sync_now(EMAIL)

    # Pretend Gmail re-served the same message via history.list (it does this
    # when labels change). The second sync MUST swallow the IntegrityError.
    fake_b = _FakeClient(
        list_pages=[],
        history_pages=[
            {
                "history": [
                    {"messagesAdded": [{"message": {"id": "m-4", "threadId": "t-4"}}]}
                ],
                "historyId": "20",
            }
        ],
        get_messages=fake_msgs,
    )
    with patch("backend.gmail.sync.GmailRestClient", return_value=fake_b):
        worker = GmailSyncWorker(
            token_manager=AsyncMock(access_token=AsyncMock(return_value="tok"))
        )
        synced = await worker.sync_now(EMAIL)
    assert synced == 0  # zero NEW rows


async def test_sync_skipped_when_credential_disabled():
    await _seed_credential()
    async with AsyncSessionLocal() as session:
        cred = (
            await session.execute(
                select(GmailCredential).where(GmailCredential.email_address == EMAIL)
            )
        ).scalar_one()
        cred.enabled = False
        await session.commit()

    fake = _FakeClient(list_pages=[], history_pages=[], get_messages={})
    with patch("backend.gmail.sync.GmailRestClient", return_value=fake):
        worker = GmailSyncWorker(token_manager=AsyncMock())
        synced = await worker.sync_now(EMAIL)
    assert synced == 0


def _http_error(status):
    return httpx.HTTPStatusError("invented failure", request=httpx.Request("GET", "https://example.test"),
                                 response=httpx.Response(status))


async def _set_cursor(value="100"):
    from datetime import datetime

    async with AsyncSessionLocal() as db:
        cred = (await db.execute(select(GmailCredential))).scalar_one()
        cred.history_id = value
        cred.last_synced_at = datetime(2026, 1, 1)
        await db.commit()


async def _credential():
    async with AsyncSessionLocal() as db:
        return (await db.execute(select(GmailCredential))).scalar_one()


async def _run_fake(fake):
    with patch("backend.gmail.sync.GmailRestClient", return_value=fake):
        worker = GmailSyncWorker(AsyncMock(access_token=AsyncMock(return_value="tok")))
        return await worker.sync_now(EMAIL)


async def test_profile_client_endpoint():
    from backend.gmail.client import GMAIL_BASE, GmailRestClient

    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"historyId": "123"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = GmailRestClient("invented-token")
        client._client = http
        assert await client.get_profile() == {"historyId": "123"}
    assert requests[0].method == "GET" and str(requests[0].url) == GMAIL_BASE + "/profile"


async def test_expired_history_falls_back_to_profile_then_backfill():
    await _seed_credential()
    await _set_cursor()
    fake = _FakeClient(list_pages=[{"messages": [{"id": "m"}]}], history_pages=[_http_error(404)],
                       get_messages={"m": _msg_payload("m", "t", "sender@example.test", "Hello")})
    assert await _run_fake(fake) == 1
    assert fake.calls == ["history", "profile", "list", "get:m"]
    assert (await _credential()).history_id == "12345"


@pytest.mark.parametrize("status", [403, 429, 500])
async def test_other_history_errors_propagate_without_cursor_change(status):
    await _seed_credential()
    await _set_cursor()
    old = await _credential()
    fake = _FakeClient(list_pages=[], history_pages=[_http_error(status)], get_messages={})
    with pytest.raises(httpx.HTTPStatusError):
        await _run_fake(fake)
    cred = await _credential()
    assert (cred.history_id, cred.last_synced_at) == (old.history_id, old.last_synced_at)
    assert fake.calls == ["history"]


async def test_list_404_is_not_an_expired_history_cursor():
    await _seed_credential()
    fake = _FakeClient(list_pages=[_http_error(404)], history_pages=[], get_messages={})
    with pytest.raises(httpx.HTTPStatusError):
        await _run_fake(fake)
    assert fake.calls == ["profile", "list"]
    assert (await _credential()).history_id is None


@pytest.mark.parametrize("delta", [False, True])
async def test_scope_and_ordered_dedup_across_pages(delta):
    await _seed_credential()
    if delta:
        await _set_cursor()
    labels = [None, [], ["INBOX", "CATEGORY_PERSONAL"], ["SENT"], ["DRAFT"],
              ["SPAM"], ["TRASH"], ["CATEGORY_PROMOTIONS"], ["CATEGORY_SOCIAL"],
              ["CATEGORY_UPDATES"], ["CATEGORY_FORUMS"], ["CATEGORY_PERSONAL", "CATEGORY_UPDATES"]]
    payloads = {}
    for i, label in enumerate(labels):
        payloads[str(i)] = _msg_payload(str(i), "t", "sender@example.test", "Hello")
        if label is not None:
            payloads[str(i)]["labelIds"] = label
    ids = list(payloads)
    pages = [ids[:5], ids[3:]]
    if delta:
        history = [{"history": [{"messagesAdded": [{"message": {"id": mid}} for mid in page]}],
                    "historyId": "150", "nextPageToken": "next" if i == 0 else None}
                   for i, page in enumerate(pages)]
        listing = []
    else:
        history = []
        listing = [{"messages": [{"id": mid} for mid in page],
                    "nextPageToken": "next" if i == 0 else None} for i, page in enumerate(pages)]
    fake = _FakeClient(list_pages=listing, history_pages=history, get_messages=payloads)
    assert await _run_fake(fake) == 3
    assert [c for c in fake.calls if c.startswith("get:")] == ["get:" + mid for mid in ids]
    async with AsyncSessionLocal() as db:
        assert set((await db.execute(select(GmailMessage.gmail_message_id))).scalars()) == {"0", "1", "2"}
    assert (await _credential()).history_id == ("150" if delta else "12345")


@pytest.mark.parametrize("delta", [False, True])
@pytest.mark.parametrize("error", [400, 404, 410, 401, 403, 429, 500, "timeout"])
async def test_download_errors_persist_others_and_only_permanent_ones_allow_cursor_advance(delta, error):
    await _seed_credential()
    if delta:
        await _set_cursor()
    old = await _credential()
    ids = ["first", "missing", "last"]
    fake = _FakeClient(
        list_pages=[] if delta else [{"messages": [{"id": mid} for mid in ids]}],
        history_pages=[{"historyId": "150", "history": [{"messagesAdded": [
            {"message": {"id": mid}} for mid in ids]}]}] if delta else [],
        get_messages={mid: _msg_payload(mid, "t", "sender@example.test", "Hello") for mid in ids},
    )
    fake._get["missing"] = httpx.ReadTimeout("timeout") if error == "timeout" else _http_error(error)
    with patch("backend.gmail.sync.broadcast_gmail_sync_status", new_callable=AsyncMock) as status:
        assert await _run_fake(fake) == 2
    cred = await _credential()
    expected = ("150" if delta else "12345") if error in {400, 404, 410} else old.history_id
    assert cred.history_id == expected
    assert status.await_args.kwargs["last_history_id"] == expected
    if error not in {400, 404, 410}:
        assert cred.last_synced_at == old.last_synced_at
    else:
        assert cred.last_synced_at is not None
    async with AsyncSessionLocal() as db:
        assert set((await db.execute(select(GmailMessage.gmail_message_id))).scalars()) == {"first", "last"}


async def test_empty_first_run_still_saves_profile_cursor():
    await _seed_credential()
    fake = _FakeClient(list_pages=[{}], history_pages=[], get_messages={})
    assert await _run_fake(fake) == 0
    assert fake.calls == ["profile", "list"]
    assert (await _credential()).history_id == "12345"


async def test_retry_downloads_only_what_is_missing():
    await _seed_credential()
    ids = [f"m{i}" for i in range(12)]

    def fake(broken):
        client = _FakeClient(
            list_pages=[{"messages": [{"id": mid} for mid in ids]}], history_pages=[],
            get_messages={mid: _msg_payload(mid, "t", "sender@example.test", "Hi") for mid in ids},
        )
        if broken:
            client._get["m5"] = _http_error(429)
        return client

    assert await _run_fake(fake(broken=True)) == 11
    assert (await _credential()).history_id is None
    second = fake(broken=False)
    assert await _run_fake(second) == 1
    assert [c for c in second.calls if c not in {"profile", "list"}] == ["get:m5"]
    assert (await _credential()).history_id == "12345"


async def test_transient_error_is_retried_in_the_same_sync():
    await _seed_credential()
    fake = _FakeClient(list_pages=[{"messages": [{"id": "m"}]}], history_pages=[],
                       get_messages={"m": _msg_payload("m", "t", "sender@example.test", "Hi")})
    download = fake.messages_get
    failures = [_http_error(429), httpx.ReadTimeout("timeout")]

    async def flaky(mid):
        if failures:
            raise failures.pop(0)
        return await download(mid)

    fake.messages_get = flaky
    assert await _run_fake(fake) == 1
    assert (await _credential()).history_id == "12345"
