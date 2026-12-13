"""
tests/test_sync.py -- unit tests for server/sync.py (Member 2).

Run from the repository root:   python -m pytest tests/test_sync.py -v

These tests need no running server, no phones and no database. sync.py talks
to four other modules (registry, db, auth, metrics); here each one is
replaced by a tiny fake, so we test ONLY sync.py's own logic:

  * hello validation              (parse_hello, receive_hello)
  * which cursor SSE should use   (resolve_last_seq)
  * the frames queued on connect  (start_session: order, up_to, rollback)
  * cleanup                       (end_session: only once, counts only once)
  * the no-await invariant        (start_session must stay a plain function)
"""

import asyncio
import inspect
import json
from types import SimpleNamespace

import pytest
from fastapi import WebSocketDisconnect

from server import sync


# --------------------------------------------------------------------------
# Fakes
# --------------------------------------------------------------------------

class FakeConn:
    """Stands in for registry's Connection: only what sync.py reads."""

    def __init__(self, user_id, username, protocol):
        self.user_id = user_id
        self.username = username
        self.protocol = protocol
        self.queue = asyncio.Queue()


class FakeRegistry:
    def __init__(self):
        self.connections = []

    def add(self, user_id, username, protocol):
        conn = FakeConn(user_id, username, protocol)
        self.connections.append(conn)
        return conn

    def enqueue(self, conn, payload):
        conn.queue.put_nowait(payload)

    def remove(self, conn):
        # Same contract as the real one: True only the first time.
        for index, candidate in enumerate(self.connections):
            if candidate is conn:
                del self.connections[index]
                return True
        return False


class FakeMetrics:
    def __init__(self):
        self.opened = []
        self.closed = []

    def record_connect(self, protocol):
        self.opened.append(protocol)

    def record_disconnect(self, protocol):
        self.closed.append(protocol)


def make_row(seq, text="hi"):
    """A row shaped like db.messages_after() returns it."""
    return {"seq": seq, "id": f"id{seq}", "sender": 2, "sender_name": "sara",
            "kind": "dm", "target": 3, "text": text, "ts": 1765100000000}


@pytest.fixture
def env(monkeypatch):
    """Replace sync's collaborators with fakes; return them for inspection."""
    registry, metrics = FakeRegistry(), FakeMetrics()
    rows = []                                    # tests fill this list
    db = SimpleNamespace(messages_after=lambda user_id, seq: list(rows))
    users = {"good-token": {"id": 3, "username": "omar"}}
    auth = SimpleNamespace(user_for_token=users.get)

    monkeypatch.setattr(sync, "registry", registry)
    monkeypatch.setattr(sync, "metrics", metrics)
    monkeypatch.setattr(sync, "db", db)
    monkeypatch.setattr(sync, "auth", auth)
    return SimpleNamespace(registry=registry, metrics=metrics, rows=rows, db=db)


def drain(queue):
    """Everything currently waiting in a queue, in order."""
    frames = []
    while not queue.empty():
        frames.append(queue.get_nowait())
    return frames


USER = {"id": 3, "username": "omar"}


# --------------------------------------------------------------------------
# parse_hello
# --------------------------------------------------------------------------

def test_parse_hello_accepts_valid_frame():
    raw = '{"type":"hello","token":"abc","last_seq":57}'
    assert sync.parse_hello(raw) == {"token": "abc", "last_seq": 57}


def test_parse_hello_accepts_zero_cursor():
    raw = '{"type":"hello","token":"abc","last_seq":0}'
    assert sync.parse_hello(raw)["last_seq"] == 0


@pytest.mark.parametrize("raw, code", [
    ("not json at all",                                   "bad_json"),
    ('{"type":"send","id":"x"}',                          "hello_required"),
    ('[1, 2, 3]',                                         "hello_required"),
    ('{"type":"hello","last_seq":0}',                     "bad_message"),
    ('{"type":"hello","token":"","last_seq":0}',          "bad_message"),
    ('{"type":"hello","token":5,"last_seq":0}',           "bad_message"),
    ('{"type":"hello","token":"t"}',                      "bad_message"),
    ('{"type":"hello","token":"t","last_seq":-1}',        "bad_message"),
    ('{"type":"hello","token":"t","last_seq":"7"}',       "bad_message"),
    ('{"type":"hello","token":"t","last_seq":1.5}',       "bad_message"),
    ('{"type":"hello","token":"t","last_seq":true}',      "bad_message"),
])
def test_parse_hello_rejects_bad_frames(raw, code):
    with pytest.raises(sync.SyncError) as error:
        sync.parse_hello(raw)
    assert error.value.code == code


# --------------------------------------------------------------------------
# receive_hello (timeout)
# --------------------------------------------------------------------------

def test_receive_hello_times_out_on_silent_client(monkeypatch):
    monkeypatch.setattr(sync, "HELLO_TIMEOUT_SEC", 0.05)

    class SilentSocket:
        async def receive_text(self):
            await asyncio.sleep(10)              # never sends anything

    with pytest.raises(sync.SyncError) as error:
        asyncio.run(sync.receive_hello(SilentSocket()))
    assert error.value.code == "hello_required"


def test_receive_hello_returns_parsed_frame():
    class OneFrameSocket:
        async def receive_text(self):
            return '{"type":"hello","token":"t","last_seq":4}'

    assert asyncio.run(sync.receive_hello(OneFrameSocket())) == \
        {"token": "t", "last_seq": 4}


# --------------------------------------------------------------------------
# authenticate
# --------------------------------------------------------------------------

def test_authenticate_returns_user_for_known_token(env):
    assert sync.authenticate("good-token") == USER


def test_authenticate_rejects_unknown_token(env):
    with pytest.raises(sync.SyncError) as error:
        sync.authenticate("nope")
    assert error.value.code == "unauthenticated"


# --------------------------------------------------------------------------
# resolve_last_seq (SSE cursor)
# --------------------------------------------------------------------------

def test_header_wins_over_url_value():
    assert sync.resolve_last_seq("10", "42") == 42


def test_url_value_used_when_no_header():
    assert sync.resolve_last_seq("10", None) == 10


def test_invalid_header_falls_back_to_url():
    assert sync.resolve_last_seq("10", "garbage") == 10
    assert sync.resolve_last_seq("10", "-5") == 10


def test_nothing_valid_means_zero():
    assert sync.resolve_last_seq(None, None) == 0
    assert sync.resolve_last_seq("x", "y") == 0


def test_header_zero_is_valid_and_still_wins():
    assert sync.resolve_last_seq("10", "0") == 0


# --------------------------------------------------------------------------
# start_session
# --------------------------------------------------------------------------

def test_start_session_queues_hello_replay_then_sync_done(env):
    env.rows.extend([make_row(58), make_row(59)])
    conn = sync.start_session(USER, 57, "ws")

    frames = drain(conn.queue)
    assert [f["type"] for f in frames] == \
        ["hello_ok", "deliver", "deliver", "sync_done"]
    assert frames[0] == {"type": "hello_ok", "user_id": 3, "username": "omar"}
    assert [f["seq"] for f in frames[1:3]] == [58, 59]
    assert frames[3] == {"type": "sync_done", "up_to": 59}


def test_deliver_frames_keep_every_field_untouched(env):
    tricky = 'سلام "quoted" {braces} | back\\slash \\n \\t\nline2'
    env.rows.append(make_row(1, text=tricky))
    conn = sync.start_session(USER, 0, "ws")

    deliver = drain(conn.queue)[1]
    assert deliver["type"] == "deliver"
    assert deliver["text"] == tricky             # never trimmed or re-encoded


def test_up_to_equals_last_seq_when_nothing_was_missed(env):
    conn = sync.start_session(USER, 57, "ws")
    frames = drain(conn.queue)
    assert [f["type"] for f in frames] == ["hello_ok", "sync_done"]
    assert frames[1]["up_to"] == 57


def test_start_session_registers_and_counts_the_connection(env):
    conn = sync.start_session(USER, 0, "sse")
    assert env.registry.connections == [conn]
    assert env.metrics.opened == ["sse"]


def test_live_frame_lands_after_sync_done(env):
    """Frames queued after start_session returns (live delivery) must come
    after sync_done, never between replay frames."""
    env.rows.append(make_row(58))
    conn = sync.start_session(USER, 57, "ws")
    conn.queue.put_nowait({"type": "deliver", "seq": 60})   # a live message

    types = [f["type"] for f in drain(conn.queue)]
    assert types == ["hello_ok", "deliver", "sync_done", "deliver"]


def test_failed_replay_rolls_back_registration(env):
    def broken_query(user_id, seq):
        raise RuntimeError("database exploded")
    env.db.messages_after = broken_query

    with pytest.raises(RuntimeError):
        sync.start_session(USER, 0, "ws")

    assert env.registry.connections == []        # no half-registered ghost
    assert env.metrics.opened == ["ws"]
    assert env.metrics.closed == ["ws"]          # count goes back down


def test_start_session_is_not_a_coroutine():
    """The no-await invariant: if someone makes this `async def`, a message
    could slip between the replay query and registration and be lost."""
    assert not inspect.iscoroutinefunction(sync.start_session)


# --------------------------------------------------------------------------
# end_session
# --------------------------------------------------------------------------

def test_end_session_removes_connection_and_counts_it(env):
    conn = sync.start_session(USER, 0, "ws")
    sync.end_session(conn)
    assert env.registry.connections == []
    assert env.metrics.closed == ["ws"]


def test_end_session_twice_counts_only_once(env):
    conn = sync.start_session(USER, 0, "ws")
    sync.end_session(conn)
    sync.end_session(conn)                       # e.g. error AND socket close
    assert env.metrics.closed == ["ws"]          # not ["ws", "ws"]


def test_end_session_leaves_other_connections_alone(env):
    first = sync.start_session(USER, 0, "ws")
    second = sync.start_session(USER, 0, "ws")   # same user, second device
    other = sync.start_session({"id": 4, "username": "sara"}, 0, "sse")

    sync.end_session(first)

    assert env.registry.connections == [second, other]
    assert env.metrics.closed == ["ws"]


# --------------------------------------------------------------------------
# handle_hello / handle_disconnect (called by ws_json.py)
# --------------------------------------------------------------------------

class FakeWebSocket:
    """Records what the server sends; plays back scripted client frames."""

    def __init__(self, incoming=None, disconnect=False, silent=False):
        self.incoming = incoming
        self.disconnect = disconnect
        self.silent = silent
        self.sent = []
        self.closed_with = None

    async def receive_text(self):
        if self.disconnect:
            raise WebSocketDisconnect()
        if self.silent:
            await asyncio.sleep(10)
        return self.incoming

    async def send_text(self, text):
        self.sent.append(json.loads(text))

    async def close(self, code=1000):
        self.closed_with = code


HELLO_OK_FRAME = '{"type":"hello_ok"}'


def test_handle_hello_success_returns_a_ready_connection(env):
    env.rows.append(make_row(58))
    ws = FakeWebSocket('{"type":"hello","token":"good-token","last_seq":57}')

    conn = asyncio.run(sync.handle_hello(ws))

    assert conn is not None
    assert [f["type"] for f in drain(conn.queue)] == \
        ["hello_ok", "deliver", "sync_done"]
    assert ws.sent == [] and ws.closed_with is None      # nothing rejected


def test_handle_hello_bad_token_sends_error_and_closes(env):
    ws = FakeWebSocket('{"type":"hello","token":"wrong","last_seq":0}')

    assert asyncio.run(sync.handle_hello(ws)) is None
    assert ws.sent[0]["type"] == "error"
    assert ws.sent[0]["code"] == "unauthenticated"
    assert ws.closed_with == 1008
    assert env.registry.connections == []                # never registered


def test_handle_hello_wrong_first_frame_is_refused(env):
    ws = FakeWebSocket('{"type":"send","id":"x"}')

    assert asyncio.run(sync.handle_hello(ws)) is None
    assert ws.sent[0]["code"] == "hello_required"
    assert ws.closed_with == 1008


def test_handle_hello_silent_client_times_out(env, monkeypatch):
    monkeypatch.setattr(sync, "HELLO_TIMEOUT_SEC", 0.05)
    ws = FakeWebSocket(silent=True)

    assert asyncio.run(sync.handle_hello(ws)) is None
    assert ws.sent[0]["code"] == "hello_required"
    assert env.registry.connections == []


def test_handle_hello_phone_leaves_before_hello(env):
    ws = FakeWebSocket(disconnect=True)

    assert asyncio.run(sync.handle_hello(ws)) is None    # no crash
    assert ws.sent == []                                 # nobody to tell


def test_handle_hello_database_failure_gives_internal_error(env):
    def broken_query(user_id, seq):
        raise RuntimeError("database exploded")
    env.db.messages_after = broken_query
    ws = FakeWebSocket('{"type":"hello","token":"good-token","last_seq":0}')

    assert asyncio.run(sync.handle_hello(ws)) is None
    assert ws.sent[0]["code"] == "internal_error"
    assert env.registry.connections == []                # rolled back


def test_handle_disconnect_removes_the_connection(env):
    ws = FakeWebSocket('{"type":"hello","token":"good-token","last_seq":0}')
    conn = asyncio.run(sync.handle_hello(ws))

    sync.handle_disconnect(conn)
    sync.handle_disconnect(conn)                         # safe twice

    assert env.registry.connections == []
    assert env.metrics.closed == ["ws"]
