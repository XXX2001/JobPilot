"""The sync of the connected Gmail account."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import httpx
import pytest
from pydantic import TypeAdapter
from sqlalchemy import select

from backend.api.ws import manager
from backend.api.ws_models import WSMessage
from backend.database import AsyncSessionLocal
from backend.gmail.credentials import save_credential
from backend.gmail.sync import store_mail, sync_account
from backend.models.gmail import GmailCredential, GmailMessage
from backend.utils.time import naive_utc_now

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


async def test_first_run_stores_the_last_weeks_and_tells_the_open_pages():
    await _seed_credential()
    fake = _FakeClient(
        list_pages=[{"messages": [{"id": "m-1"}, {"id": "m-2"}]}],
        history_pages=[],
        get_messages={
            "m-1": _msg_payload("m-1", "t-1", "no-reply@greenhouse.io",
                                "We received your application"),
            "m-2": _msg_payload("m-2", "t-2", "friend@gmail.com", "lunch?"),
        },
    )
    page = AsyncMock()
    with patch.object(manager, "clients", {page}):
        assert await _run_fake(fake) == 2
    assert fake.calls[:2] == ["profile", "list"]
    async with AsyncSessionLocal() as session:
        first, _ = await session.scalars(select(GmailMessage).order_by(GmailMessage.id))
    assert (first.gmail_message_id, first.category, first.classified_by, first.from_domain) == (
        "m-1", "ats_ack", "heuristic", "greenhouse.io")
    cred = await _credential()
    assert cred.history_id == "12345" and cred.last_synced_at is not None
    told = [TypeAdapter(WSMessage).validate_json(c.args[0]) for c in page.send_text.await_args_list]
    assert [message.type for message in told] == [
        "gmail_message_received", "gmail_message_received", "gmail_sync_status"]
    assert told[-1].messages_synced == 2 and told[-1].last_history_id == "12345"


async def test_second_run_asks_for_the_changes_and_stores_a_message_once():
    """Gmail serves a stored message again when its labels change."""
    await _seed_credential()
    await _set_cursor()
    message = _msg_payload("m-3", "t-3", "recruiter@acme.com", "Interview invitation — next steps")

    def fake():
        return _FakeClient(
            list_pages=[],
            history_pages=[{"history": [{"messagesAdded": [{"message": {"id": "m-3"}}]}],
                            "historyId": "150"}],
            get_messages={"m-3": message},
        )

    first = fake()
    assert (await _run_fake(first), first.history_calls) == (1, ["100"])
    assert await _run_fake(fake()) == 0
    async with AsyncSessionLocal() as session:
        assert [m.category for m in await session.scalars(select(GmailMessage))] == [
            "interview_invite"]


async def test_a_mail_that_is_stored_already_is_no_error():
    """The mail list of the JobPilot Chrome may have stored it a moment before."""
    values = dict(gmail_message_id="m", gmail_thread_id="t", account_email=EMAIL,
                  from_address="a@b.c", from_domain="b.c", received_at=naive_utc_now())
    async with AsyncSessionLocal() as db:
        assert await store_mail(db, **values) is not None
        assert await store_mail(db, **values) is None


async def test_sync_skipped_when_credential_disabled():
    await _seed_credential()
    async with AsyncSessionLocal() as session:
        (await session.scalar(select(GmailCredential))).enabled = False
        await session.commit()
    assert await _run_fake(_FakeClient(list_pages=[], history_pages=[], get_messages={})) == 0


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
        tokens = AsyncMock(access_token=AsyncMock(return_value="tok"))
        return await sync_account(tokens, EMAIL)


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
    with patch.object(manager, "broadcast", AsyncMock()) as told:
        assert await _run_fake(fake) == 2
    cred = await _credential()
    expected = ("150" if delta else "12345") if error in {400, 404, 410} else old.history_id
    assert cred.history_id == expected
    assert told.await_args.args[0].last_history_id == expected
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


@pytest.fixture
def alerts(monkeypatch):
    notify = AsyncMock()
    monkeypatch.setattr("backend.gmail.sync.notify_text", notify)
    return notify


def _answer(mid="answer", subject="Invitation à un entretien", internal_date="1767225600000"):
    payload = _msg_payload(mid, "invented-thread", "recruiter@example.test", subject,
                           "Fictional Robotics would like to meet invented candidate Liora.")
    payload["internalDate"] = internal_date
    return payload


def _answers_client(payloads, *, expired=False, first=False):
    ids = list(payloads)
    return _FakeClient(
        list_pages=[{"messages": [{"id": mid} for mid in ids]}] if expired or first else [],
        history_pages=[] if first else [_http_error(404)] if expired else [
            {"historyId": "150", "history": [{"messagesAdded": [
                {"message": {"id": mid}} for mid in ids
            ]}]}
        ],
        get_messages=payloads,
    )


async def test_new_interview_alerts_once(alerts):
    await _seed_credential()
    await _set_cursor()
    payloads = {"one": _answer("one"), "two": _answer("two", "Votre promesse d'embauche")}
    assert await _run_fake(_answers_client(payloads)) == 2
    alerts.assert_awaited_once_with("JobPilot", "An employer answered. Open your mail.")
    alerts.reset_mock()
    assert await _run_fake(_answers_client(payloads)) == 0
    alerts.assert_not_awaited()


async def test_first_sync_sends_no_alert(alerts):
    await _seed_credential()
    await _set_cursor(None)
    assert await _run_fake(_answers_client({"answer": _answer()}, first=True)) == 1
    alerts.assert_not_awaited()


@pytest.mark.parametrize("expired", [False, True])
@pytest.mark.parametrize("received, expected", [
    ("1767225600000", 1),  # At the previous sync; independent of today's date.
    ("1767222000000", 1),  # The one-hour margin is inclusive.
    ("1767221999999", 0),
    ("1767830400000", 1),  # A week offline still alerts.
    (None, 0), ("", 0), ("invalid", 0), (True, 0), (1.5, 0),
    ("99999999999999999999999999999", 0),
])
async def test_alert_uses_internal_date_on_delta_and_expired_cursor(alerts, expired, received, expected):
    await _seed_credential()
    await _set_cursor()
    payload = _answer(internal_date=received)
    assert await _run_fake(_answers_client({"answer": payload}, expired=expired)) == 1
    assert alerts.await_count == expected


async def test_no_previous_sync_time_sends_no_alert(alerts):
    await _seed_credential()
    await _set_cursor()
    async with AsyncSessionLocal() as db:
        cred = (await db.execute(select(GmailCredential))).scalar_one()
        cred.last_synced_at = None
        await db.commit()
    assert await _run_fake(_answers_client({"answer": _answer()})) == 1
    alerts.assert_not_awaited()


async def test_alert_ignores_sender_date_header(alerts):
    await _seed_credential()
    await _set_cursor()
    payload = _answer()
    for header in payload["payload"]["headers"]:
        if header["name"] == "Date":
            header["value"] = "Mon, 01 Jan 2001 00:00:00 +0000"
    assert await _run_fake(_answers_client({"answer": payload})) == 1
    alerts.assert_awaited_once()


async def test_alert_failure_does_not_fail_sync(alerts, caplog):
    await _seed_credential()
    await _set_cursor()
    alerts.side_effect = RuntimeError("Private Fictional Robotics subject")
    payloads = {"one": _answer("one"), "two": _answer("two")}
    assert await _run_fake(_answers_client(payloads)) == 2
    assert alerts.await_count == 1
    assert (await _credential()).history_id == "150"
    assert "RuntimeError" in caplog.text
    assert "Private Fictional Robotics subject" not in caplog.text


async def test_alert_contains_no_private_text(alerts):
    await _seed_credential()
    await _set_cursor()
    assert await _run_fake(_answers_client({"answer": _answer(subject="Offre d'embauche — Liora, Fictional Robotics")})) == 1
    alerts.assert_awaited_once_with("JobPilot", "An employer answered. Open your mail.")


@pytest.mark.parametrize("subject", ["Votre candidature n'a pas été retenue", "Application received", "Lunch?"])
async def test_other_categories_do_not_alert(alerts, subject):
    await _seed_credential()
    await _set_cursor()
    assert await _run_fake(_answers_client({"answer": _answer(subject=subject)})) == 1
    alerts.assert_not_awaited()


async def test_alert_is_sent_after_commit_before_later_failure(alerts, monkeypatch):
    await _seed_credential()
    await _set_cursor()

    async def notified(*args):
        async with AsyncSessionLocal() as db:
            assert (await db.execute(select(GmailMessage.gmail_message_id))).scalars().all() == ["one"]

    alerts.side_effect = notified
    broadcast = AsyncMock(side_effect=RuntimeError("invented broadcast failure"))
    monkeypatch.setattr(manager, "broadcast", broadcast)
    with pytest.raises(RuntimeError, match="invented broadcast failure"):
        await _run_fake(_answers_client({"one": _answer("one"), "two": _answer("two")}))
    alerts.assert_awaited_once()
    assert (await _credential()).history_id == "100"


async def test_expired_cursor_old_mail_does_not_consume_alert(alerts):
    await _seed_credential()
    await _set_cursor()
    payloads = {"old": _answer("old", internal_date="1767221999999"), "new": _answer("new")}
    assert await _run_fake(_answers_client(payloads, expired=True)) == 2
    alerts.assert_awaited_once()


@pytest.mark.parametrize("subject", [
    "Are you available tonight for dinner?", "Book your class on calendly.com/studio",
    "Welcome aboard! Your membership is active.",
])
async def test_private_mail_with_a_matching_word_does_not_alert(alerts, subject):
    await _seed_credential()
    await _set_cursor()
    payload = _answer(subject=subject)
    payload["snippet"] = "See you soon."
    assert await _run_fake(_answers_client({"answer": payload})) == 1
    alerts.assert_not_awaited()


async def test_answer_in_the_thread_of_an_application_alerts(alerts):
    await _seed_credential()
    await _set_cursor()
    first, second = _answer("one", "Your application"), _answer("two", "Are you available on Tuesday?")
    first["snippet"] = second["snippet"] = "Hello."
    assert await _run_fake(_answers_client({"one": first, "two": second})) == 2
    alerts.assert_awaited_once()


async def test_one_account_is_never_synced_twice_at_once():
    """The poll and the "sync now" route each build a worker of their own."""
    import asyncio

    running: list[int] = []
    peak = 0

    async def fake(tokens, email):
        nonlocal peak
        running.append(1)
        peak = max(peak, len(running))
        await asyncio.sleep(0.01)
        running.pop()
        return 0

    with patch("backend.gmail.sync._sync", fake):
        await asyncio.gather(*(sync_account(AsyncMock(), EMAIL) for _ in range(2)))
    assert peak == 1
