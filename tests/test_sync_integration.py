"""
tests/test_sync_integration.py -- sync.py with the team's REAL modules (Member 2).

Run from the repository root:   python -m pytest tests/test_sync_integration.py -v

test_sync.py checks sync.py against fakes. This file checks the real path a
phone takes, with no fakes except the socket itself:

    token (auth) -> hello -> register (registry) -> replay (db) -> metrics
                                                  -> disconnect cleanup

Only the WebSocket is faked (FakeWebSocket): it plays back the phone's hello
frame and records what the server sends. Everything else is the real code,
on a temporary database, so these tests also catch a mismatch between your
files and your teammates' (names, columns, return values).
"""

import asyncio
import json

import pytest

from server import auth, db, metrics, sync
from server.registry import registry

TS = 1765100000000


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------

class FakeWebSocket:
    """Plays back one hello frame; records frames the server sends/closes."""

    def __init__(self, hello_text):
        self.hello_text = hello_text
        self.sent = []
        self.closed_with = None

    async def receive_text(self):
        return self.hello_text

    async def send_text(self, text):
        self.sent.append(json.loads(text))

    async def close(self, code=1000):
        self.closed_with = code


def hello(token, last_seq=0):
    return FakeWebSocket(json.dumps(
        {"type": "hello", "token": token, "last_seq": last_seq}))


def connect(token, last_seq=0):
    """Run the real hello phase; returns the connection (or None)."""
    return asyncio.run(sync.handle_hello(hello(token, last_seq)))


def drain(queue):
    frames = []
    while not queue.empty():
        frames.append(queue.get_nowait())
    return frames


def send(sender, msg_id, target, text, kind="dm"):
    return db.insert_message(msg_id=msg_id, sender=sender, kind=kind,
                             target=target, text=text, ts=TS)


def active():
    """Active connection counts as /api/stats reports them."""
    return metrics.get_snapshot()["active_connections"]


# --------------------------------------------------------------------------
# Fixtures
# --------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def clean_state(tmp_path, monkeypatch):
    """Fresh database, empty registry and zeroed metrics for every test."""
    monkeypatch.setattr(db, "DB_FILE_PATH", tmp_path / "chat.db")
    db.init_db()
    registry._by_user.clear()
    metrics.reset_metrics()
    yield
    registry._by_user.clear()
    metrics.reset_metrics()


@pytest.fixture
def people():
    """Registered users with a real login token each."""
    users = {}
    for name in ("omar", "sara", "lina"):
        user_id = db.create_user(name, "test-hash")
        users[name] = {"id": user_id, "token": auth.create_token(user_id)}
    return users


# --------------------------------------------------------------------------
# Connect and replay
# --------------------------------------------------------------------------

def test_connect_with_real_token_gets_hello_ok_and_sync_done(people):
    conn = connect(people["omar"]["token"])

    assert conn is not None
    frames = drain(conn.queue)
    assert [f["type"] for f in frames] == ["hello_ok", "sync_done"]
    assert frames[0]["user_id"] == people["omar"]["id"]
    assert frames[0]["username"] == "omar"
    assert frames[1]["up_to"] == 0


def test_connected_phone_is_registered_and_counted(people):
    conn = connect(people["omar"]["token"])

    assert registry.is_online(people["omar"]["id"])
    assert registry.get_user_connections(people["omar"]["id"]) == [conn]
    assert active() == {"total": 1, "ws": 1, "sse": 0}


def test_replay_delivers_exactly_the_missed_messages(people):
    omar, sara = people["omar"]["id"], people["sara"]["id"]
    seen = send(sara, "m0", omar, "0")
    for n in (1, 2, 3):                          # omar is offline for these
        send(sara, f"m{n}", omar, str(n))

    conn = connect(people["omar"]["token"], last_seq=seen.seq)

    frames = drain(conn.queue)
    assert [f["type"] for f in frames] == \
        ["hello_ok", "deliver", "deliver", "deliver", "sync_done"]
    assert [f["text"] for f in frames[1:4]] == ["1", "2", "3"]
    assert frames[4]["up_to"] == frames[3]["seq"]


def test_second_device_with_cursor_zero_gets_full_history(people):
    omar, sara = people["omar"]["id"], people["sara"]["id"]
    send(omar, "a", sara, "omar says hi")
    send(sara, "b", omar, "sara replies")

    conn = connect(people["omar"]["token"], last_seq=0)

    texts = [f["text"] for f in drain(conn.queue) if f["type"] == "deliver"]
    assert texts == ["omar says hi", "sara replies"]


def test_deliver_frame_has_every_contract_field(people):
    omar, sara = people["omar"]["id"], people["sara"]["id"]
    send(sara, "fields", omar, "hi")

    conn = connect(people["omar"]["token"])

    deliver = drain(conn.queue)[1]
    assert set(deliver) == {"type", "seq", "id", "sender", "sender_name",
                            "kind", "target", "text", "ts"}
    assert deliver["sender_name"] == "sara"


def test_live_message_after_replay_comes_after_sync_done(people):
    """What Member 1's router does after a commit: registry.enqueue."""
    omar, sara = people["omar"]["id"], people["sara"]["id"]
    send(sara, "old", omar, "old")
    conn = connect(people["omar"]["token"])

    registry.enqueue(conn, {"type": "deliver", "seq": 99, "text": "live"})

    assert [f["type"] for f in drain(conn.queue)] == \
        ["hello_ok", "deliver", "sync_done", "deliver"]


# --------------------------------------------------------------------------
# Refused connections
# --------------------------------------------------------------------------

def test_unknown_token_is_refused_and_never_counted():
    ws = hello("not-a-real-token")

    assert asyncio.run(sync.handle_hello(ws)) is None
    assert ws.sent[0]["code"] == "unauthenticated"
    assert ws.closed_with == 1008
    assert active()["total"] == 0
    assert registry.online_user_ids() == set()


def test_dev_style_token_is_refused():
    ws = hello("dev:sara")
    assert asyncio.run(sync.handle_hello(ws)) is None
    assert ws.sent[0]["code"] == "unauthenticated"


def test_expired_token_is_refused(people, monkeypatch):
    monkeypatch.setattr(auth, "TOKEN_LIFETIME", -1)
    ws = hello(people["omar"]["token"])

    assert asyncio.run(sync.handle_hello(ws)) is None
    assert ws.sent[0]["code"] == "unauthenticated"


# --------------------------------------------------------------------------
# Disconnect cleanup (rubric: closed sockets must not disturb others)
# --------------------------------------------------------------------------

def test_disconnect_removes_connection_and_lowers_the_count(people):
    conn = connect(people["omar"]["token"])

    sync.handle_disconnect(conn)

    assert not registry.is_online(people["omar"]["id"])
    assert active()["total"] == 0


def test_closing_one_phone_leaves_the_others_untouched(people):
    a = connect(people["omar"]["token"])
    b = connect(people["sara"]["token"])
    c = connect(people["lina"]["token"])
    assert active()["total"] == 3

    sync.handle_disconnect(b)

    assert active()["total"] == 2
    assert registry.online_user_ids() == {people["omar"]["id"],
                                          people["lina"]["id"]}
    registry.enqueue(a, {"type": "deliver", "seq": 1})   # others still work
    registry.enqueue(c, {"type": "deliver", "seq": 2})
    assert a.queue.qsize() > 0 and c.queue.qsize() > 0


def test_two_devices_of_one_user_close_one_keeps_the_other(people):
    phone = connect(people["omar"]["token"])
    laptop = connect(people["omar"]["token"])
    assert active()["total"] == 2

    sync.handle_disconnect(phone)

    assert registry.is_online(people["omar"]["id"])      # laptop remains
    assert registry.get_user_connections(people["omar"]["id"]) == [laptop]
    assert active()["total"] == 1


def test_cleanup_twice_does_not_lower_the_count_twice(people):
    gone = connect(people["omar"]["token"])
    stay = connect(people["sara"]["token"])

    sync.handle_disconnect(gone)
    sync.handle_disconnect(gone)         # error AND socket close both fire

    assert active()["total"] == 1        # sara is still counted
    assert registry.get_user_connections(people["sara"]["id"]) == [stay]


def test_sse_session_is_counted_under_sse(people):
    """Protocol B (Member 3) calls start_session directly."""
    user = auth.user_for_token(people["omar"]["token"])
    conn = sync.start_session(user, 0, "sse")

    assert active() == {"total": 1, "ws": 0, "sse": 1}
    sync.end_session(conn)
    assert active() == {"total": 0, "ws": 0, "sse": 0}
