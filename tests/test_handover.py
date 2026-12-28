"""The phone page without a browser: the address rule, who may ask, the link, the events."""

import asyncio
import logging
import time
from concurrent.futures import CancelledError

import pytest
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from backend.api import handover as routes
from backend.applier import handover
from backend.browser import choices

TAILNET = "https://laptop.example.ts.net"
HOSTS = {"localhost", "127.0.0.1", "::1"}


class FakeTab:
    """A tab that gives no picture: enough for everything that happens before the picture."""

    def once(self, *args):
        pass


@pytest.fixture(autouse=True)
def clean():
    yield
    handover.end_all()
    handover._wrong.clear()
    choices.remember_phone_handover(False, "")


@pytest.fixture
def on():
    choices.remember_phone_handover(True, "")


def start(kind="captcha", request_id=7):
    return asyncio.run(handover.start(FakeTab(), kind, request_id=request_id))


def token_of(found):
    return found.link.split("#", 1)[1]


def local(**kwargs) -> TestClient:
    """A client whose connection comes from this computer, as the real server sees it."""
    from backend.main import app

    return TestClient(app, client=("127.0.0.1", 50000), **kwargs)


# ── The address a link starts with ────────────────────────────────────────────


@pytest.mark.parametrize("address", [
    "", TAILNET, TAILNET + "/", "https://laptop.example.ts.net:8443", "http://127.0.0.1:8000",
    "http://localhost:8000", "http://100.64.0.7:8000", "https://100.100.100.100",
    "http://[fd7a:115c:a1e0::7]:8000",
])
def test_private_addresses_are_accepted(address):
    assert handover.link_problem(address) is None


@pytest.mark.parametrize("address", [
    "https://example.com", "http://laptop.example.ts.net", TAILNET + "/jobpilot",
    "https://owner@laptop.example.ts.net", "ftp://laptop.example.ts.net", "https://ts.net",
    "http://10.0.0.5:8000", "https://10.0.0.5", "https://laptop.example.ts.net.example.com",
    "https://example.com/.ts.net", TAILNET + "?next=1", TAILNET + "#x", "laptop.example.ts.net",
    "https://8.8.8.8", "https://bücher.ts.net", "https://ｌaptop.ts.net", "https://..ts.net",
    "https://-.ts.net", "https://a%2eb.ts.net", "https://a_b.ts.net",
])
def test_other_addresses_are_refused(address):
    assert handover.link_problem(address) == handover.ADDRESS_RULE


def test_a_link_starts_on_this_computer_without_an_address(on):
    assert start().link.startswith("http://127.0.0.1:")


def test_a_link_starts_with_the_owners_address():
    choices.remember_phone_handover(True, TAILNET + "/")
    assert start().link.startswith(TAILNET + "/handover#")


def test_a_refused_address_in_the_file_is_not_used():
    choices.remember_phone_handover(True, "https://example.com")
    assert start().link.startswith("http://127.0.0.1:")


# ── Who may ask for the page ──────────────────────────────────────────────────


def test_off_by_default_and_nothing_is_served():
    assert not handover.enabled()
    assert handover.refusal(("127.0.0.1", 1), "", "localhost", HOSTS)
    assert start() is None
    assert local().get("/handover").status_code == 404


@pytest.mark.parametrize("peer, forwarded, host, served", [
    (("127.0.0.1", 1), "", "localhost", True),
    (("::1", 1), "", "127.0.0.1", True),
    (("100.64.0.9", 1), "", "laptop.example.ts.net", True),
    (("fd7a:115c:a1e0::9", 1), "", "laptop.example.ts.net", True),
    (("127.0.0.1", 1), "100.64.0.9", "laptop.example.ts.net", True),
    (("127.0.0.1", 1), "100.64.0.9, 127.0.0.1", "laptop.example.ts.net", True),
    (("10.0.0.9", 1), "", "localhost", False),
    (("203.0.113.9", 1), "", "laptop.example.ts.net", False),
    (None, "", "localhost", False),
    (("testclient", 1), "", "localhost", False),
    (("127.0.0.1", 1), "203.0.113.9", "laptop.example.ts.net", False),
    (("127.0.0.1", 1), "100.64.0.9, 203.0.113.9", "laptop.example.ts.net", False),
    (("127.0.0.1", 1), "unknown", "laptop.example.ts.net", False),
    (("127.0.0.1", 1), "", "other.example.ts.net", False),
    (("127.0.0.1", 1), "", "attacker.example", False),
])
def test_who_is_served(peer, forwarded, host, served):
    choices.remember_phone_handover(True, TAILNET)
    assert (handover.refusal(peer, forwarded, host, HOSTS) is None) is served


def test_the_page_is_served_to_this_computer_and_keeps_nothing(on):
    answer = local().get("/handover")
    assert answer.status_code == 200
    assert answer.headers["cache-control"] == "no-store"
    assert answer.headers["referrer-policy"] == "no-referrer"
    policy = answer.headers["content-security-policy"]
    assert "default-src 'none'" in policy and "frame-ancestors 'none'" in policy
    assert "unsafe" not in policy


def test_the_tailnet_name_reaches_the_phone_page_and_nothing_else():
    choices.remember_phone_handover(True, TAILNET)
    name = {"Host": "laptop.example.ts.net"}
    client = local()
    assert client.get("/handover", headers=name).status_code == 200
    assert client.get("/api/prepare", headers=name).status_code == 403
    assert client.get("/api/handover", headers=name).status_code == 403
    assert client.get("/", headers=name).status_code == 403
    assert client.get("/handover", headers={"Host": "other.example.ts.net"}).status_code == 404
    # Nothing below the page: neither the app's own pages nor a path that climbs out.
    for path in ("/handover/", "/handover/anything", "/handover/../api/prepare",
                 "/handover/ws/x", "/handoverx", "/HANDOVER"):
        assert client.get(path, headers=name).status_code == 403, path
    forwarded = {**name, "X-Forwarded-For": "203.0.113.9"}
    assert client.get("/handover", headers=forwarded).status_code == 404


def test_every_forwarded_address_counts_also_from_a_second_header_line(on):
    from backend.api.access import _forwarded

    lines = [(b"X-Forwarded-For", b"203.0.113.9"), (b"x-forwarded-for", b"100.64.0.9"),
             (b"Forwarded", b'for=198.51.100.7;proto=https, for="[2001:db8::1]"')]
    assert _forwarded(lines) == "203.0.113.9,100.64.0.9,198.51.100.7,[2001:db8::1]"
    assert handover.refusal(("127.0.0.1", 1), _forwarded(lines[:2]), "localhost", HOSTS)
    assert handover.refusal(("127.0.0.1", 1), _forwarded(lines[2:]), "localhost", HOSTS)
    assert handover.refusal(("127.0.0.1", 1), _forwarded(lines[1:2]), "localhost", HOSTS) is None
    assert handover.refusal(
        ("127.0.0.1", 1), _forwarded([(b"forwarded", b"for=100.64.0.9")]), "localhost", HOSTS
    ) is None


def test_another_web_page_cannot_open_the_socket(on):
    found = start()
    for origin, opens in (("https://attacker.example", False), ("http://localhost:8000", True),
                          ("null", False)):
        opened = False
        try:
            with local().websocket_connect(
                "/handover/ws", headers={"Origin": origin, "Host": "localhost:8000"}
            ) as socket:
                socket.send_json({"token": token_of(found)})
                opened = socket.receive_json()["t"] == "hello"
        except WebSocketDisconnect:
            opened = False
        except CancelledError:  # the test client closing a socket that still sends pictures
            pass
        assert opened is opens, origin


def test_another_network_is_not_served(on):
    from backend.main import app

    assert TestClient(app, client=("10.0.0.9", 50000)).get("/handover").status_code == 404
    assert TestClient(app).get("/handover").status_code == 404  # an unknown peer


# ── The setting ───────────────────────────────────────────────────────────────


def test_the_setting_needs_the_local_session_and_a_private_address(test_app):
    assert test_app.get("/api/handover").json() == {
        "on": False, "address": "", "starts_with": handover.address(), "alerts": False,
    }
    assert test_app.put(
        "/api/handover", json={"on": True, "address": "https://example.com"}
    ).status_code == 422
    assert not handover.enabled()
    saved = test_app.put("/api/handover", json={"on": True, "address": TAILNET})
    assert saved.status_code == 200 and saved.json()["starts_with"] == TAILNET
    assert handover.enabled()
    test_app.cookies.clear()
    assert test_app.put("/api/handover", json={"on": False, "address": ""}).status_code == 401
    assert test_app.post("/api/handover/link", json={"request_id": 7}).status_code == 401


def test_switching_off_ends_every_link(test_app, on):
    found = start()
    assert test_app.post("/api/handover/link", json={"request_id": 7}).json()["url"] == found.link
    assert test_app.post("/api/handover/link", json={"request_id": 8}).status_code == 404
    assert test_app.put("/api/handover", json={"on": False, "address": ""}).status_code == 200
    assert not found.live and handover.claim(token_of(found)) is None
    assert test_app.post("/api/handover/link", json={"request_id": 7}).status_code == 404


# ── The link ──────────────────────────────────────────────────────────────────


def test_the_link_is_random_and_only_its_digest_is_compared(on):
    one, other = start(request_id=1), start(request_id=2)
    token = token_of(one)
    assert len(token) >= 43 and token != token_of(other)  # 32 random bytes
    assert token not in repr(one) and token not in str(vars(one) | {"link": ""})
    assert handover.claim(token) is one and handover.claim(token_of(other)) is other
    assert handover.of_request(1) is one


@pytest.mark.parametrize("wrong", ["", "x", None, 7, ["a"], "a" * 43])
def test_a_wrong_link_opens_nothing(on, wrong):
    start()
    assert handover.claim(wrong) is None


def test_a_link_ends_with_done_with_the_wait_and_with_time(on, monkeypatch):
    done, ended, old = start(request_id=1), start(request_id=2), start(request_id=3)
    done.finish()
    ended.end()
    monkeypatch.setattr(old, "until", time.monotonic() - 1)
    for found in (done, ended, old):
        assert handover.claim(token_of(found)) is None
        assert handover.of_request(found.request_id) is None


def test_a_new_wait_of_the_same_tab_ends_the_old_link(on):
    tab = FakeTab()
    first = asyncio.run(handover.start(tab, "captcha", request_id=1))
    second = asyncio.run(handover.start(tab, "captcha", request_id=1))
    assert handover.claim(token_of(first)) is None
    assert handover.claim(token_of(second)) is second


def test_guesses_are_limited_for_the_one_who_guesses(on, monkeypatch):
    found = start()
    for _ in range(handover.WRONG_MAX):
        assert handover.claim("guess", "100.64.0.66") is None
    assert handover.claim(token_of(found), "100.64.0.66") is None  # no more tries for it
    assert handover.claim(token_of(found), "100.64.0.9") is found  # the owner's phone goes on
    for number in range(handover.WRONG_MAX_ALL):
        handover.claim("guess", f"asker {number}")
    assert handover.claim(token_of(found), "100.64.0.9") is None  # too many from everywhere
    clock = time.monotonic()
    monkeypatch.setattr(handover.time, "monotonic", lambda: clock + handover.WRONG_WINDOW_S + 1)
    assert handover.claim(token_of(found), "100.64.0.66") is found
    assert not handover._wrong


def test_the_link_is_in_no_log_line(on, caplog):
    caplog.set_level(logging.DEBUG)
    found = start()
    token = token_of(found)
    client = local()
    with client.websocket_connect("/handover/ws") as socket:
        socket.send_json({"token": token})
        assert socket.receive_json()["t"] == "hello"
        socket.send_json({"t": "down", "x": 1, "y": 1})
        socket.send_json({"t": "done"})
        with pytest.raises(WebSocketDisconnect):
            while True:
                socket.receive_json()
    logger = logging.getLogger("test")
    logger.debug("%r %s", found, vars(found).keys())
    assert found.done.is_set()
    assert token not in caplog.text


def test_the_list_of_forms_says_that_a_form_waits_and_never_holds_the_link(on):
    from backend.api import prepare as listing

    found = start(request_id=7)
    shown = listing._handover(7)
    assert shown.kind == "captcha" and shown.expires_at == found.expires_at
    assert token_of(found) not in shown.model_dump_json()
    assert listing._handover(8) is None
    assert "handover" in listing.RequestOut.model_fields


# ── The socket ────────────────────────────────────────────────────────────────


def closing_code(first, client=None) -> int:
    with (client or local()).websocket_connect("/handover/ws") as socket:
        socket.send_text(first)
        with pytest.raises(WebSocketDisconnect) as closed:
            socket.receive_json()
    return closed.value.code


def test_wrong_old_and_ended_links_get_the_same_answer(on, monkeypatch):
    ended, old = start(request_id=1), start(request_id=2)
    ended.finish()
    monkeypatch.setattr(old, "until", time.monotonic() - 1)
    answers = {
        closing_code('{"token": "guess"}'),
        closing_code('{"token": "%s"}' % token_of(ended)),
        closing_code('{"token": "%s"}' % token_of(old)),
        closing_code("not json"),
        closing_code('["token"]'),
    }
    assert answers == {routes.GONE}


def test_the_socket_is_closed_to_another_network_and_while_off(on):
    from backend.main import app

    found = start()
    far = TestClient(app, client=("10.0.0.9", 50000))
    with pytest.raises(WebSocketDisconnect):
        with far.websocket_connect("/handover/ws") as socket:
            socket.send_json({"token": token_of(found)})
            socket.receive_json()
    choices.remember_phone_handover(False, "")
    with pytest.raises(WebSocketDisconnect):
        with local().websocket_connect("/handover/ws") as socket:
            socket.send_json({"token": token_of(found)})
            socket.receive_json()
    assert not found.opened


def test_the_right_link_opens_the_tab_and_done_ends_it(on):
    found = start(kind="signin")
    with local().websocket_connect("/handover/ws") as socket:
        socket.send_json({"token": token_of(found)})
        hello = socket.receive_json()
        assert hello["t"] == "hello" and hello["kind"] == "signin" and found.opened
        socket.send_json({"t": "done"})
        with pytest.raises(WebSocketDisconnect) as closed:
            while True:
                socket.receive_json()
    assert closed.value.code == routes.DONE
    assert found.done.is_set() and not found.live
    assert closing_code('{"token": "%s"}' % token_of(found)) == routes.GONE


# ── What may be passed on ─────────────────────────────────────────────────────


def command(event, size=(1000.0, 700.0)):
    found = handover.Handover(FakeTab(), "captcha", None)
    found.size = size
    return found._command(event)


def test_one_event_is_one_browser_command():
    assert command({"t": "down", "x": 10, "y": 20}) == ("Input.dispatchMouseEvent", {
        "type": "mousePressed", "x": 10.0, "y": 20.0, "button": "left", "buttons": 1,
        "clickCount": 1})
    assert command({"t": "up", "x": 10, "y": 20}) == ("Input.dispatchMouseEvent", {
        "type": "mouseReleased", "x": 10.0, "y": 20.0, "button": "left", "buttons": 0,
        "clickCount": 1})
    assert command({"t": "move", "x": 5.5, "y": 6, "held": True}) == (
        "Input.dispatchMouseEvent",
        {"type": "mouseMoved", "x": 5.5, "y": 6.0, "button": "left", "buttons": 1})
    assert command({"t": "move", "x": 5, "y": 6})[1]["buttons"] == 0
    assert command({"t": "wheel", "x": 5, "y": 6, "dx": 0, "dy": 120}) == (
        "Input.dispatchMouseEvent",
        {"type": "mouseWheel", "x": 5.0, "y": 6.0, "button": "none", "buttons": 0,
         "deltaX": 0, "deltaY": 120})
    assert command({"t": "text", "text": "Robin 7"}) == ("Input.insertText", {"text": "Robin 7"})
    assert command({"t": "key", "key": "Backspace", "down": True}) == ("Input.dispatchKeyEvent", {
        "type": "rawKeyDown", "key": "Backspace", "code": "Backspace",
        "windowsVirtualKeyCode": 8, "modifiers": 0})
    assert command({"t": "key", "key": "Enter", "down": True})[1]["text"] == "\r"
    assert command({"t": "key", "key": "Enter", "down": False})[1]["type"] == "keyUp"


@pytest.mark.parametrize("event", [
    {"t": "navigate", "url": "https://example.com"}, {"t": "eval", "code": "1"},
    {"t": "back"}, {"t": "reload"}, {"t": "tab", "id": "x"}, {"t": "paste"}, {"t": "file"},
    {"t": "down", "x": -1, "y": 5}, {"t": "down", "x": 1001, "y": 5}, {"t": "down", "x": 5},
    {"t": "down", "x": "5", "y": 5}, {"t": "down", "x": True, "y": 5},
    {"t": "down", "x": float("nan"), "y": 5}, {"t": "wheel", "x": 5, "y": 5, "dy": 1e9},
    {"t": "text", "text": ""}, {"t": "text", "text": "a\nb"}, {"t": "text", "text": "a\tb"},
    {"t": "text", "text": "x" * (handover.TEXT_MAX + 1)}, {"t": "text", "text": 5},
    {"t": "key", "key": "F5", "down": True}, {"t": "key", "key": "a", "down": True},
    {"t": "key", "key": "Control", "down": True}, {"t": "key", "key": "Enter"},
    {"t": "key", "key": ["Enter"], "down": True}, {"method": "Page.navigate"}, "down", None, 5,
    [],
])
def test_nothing_else_is_passed_on(event):
    assert command(event) is None


def test_no_event_carries_control_alt_or_meta():
    for key in handover.KEYS:
        sent = command({"t": "key", "key": key, "down": True, "shift": True, "ctrl": True,
                        "alt": True, "meta": True, "modifiers": 7})
        assert sent[1]["modifiers"] == (8 if key in handover.SHIFT_KEYS else 0)  # Shift at most
    # Shift with Enter opens a link in a window; with Delete it cuts to the clipboard.
    assert not {"Enter", "Delete", "Backspace", " "} & handover.SHIFT_KEYS
    assert command({"t": "down", "x": 1, "y": 1, "button": "right", "modifiers": 2})[1] == {
        "type": "mousePressed", "x": 1.0, "y": 1.0, "button": "left", "buttons": 1,
        "clickCount": 1}


def test_no_event_before_the_first_picture():
    assert command({"t": "down", "x": 1, "y": 1}, size=(0.0, 0.0)) is None
    assert command({"t": "down", "x": 0, "y": 0}, size=(0.0, 0.0)) is None
