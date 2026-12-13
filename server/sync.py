import asyncio
import json
import logging

from . import auth, db, metrics, registry
from .config import HELLO_TIMEOUT_SEC

log = logging.getLogger(__name__)


class SyncError(Exception):
    """A protocol-level problem during the hello/replay phase.

    `code` is one of the error codes in contract section 6.3
    (hello_required, bad_json, bad_message, unauthenticated, internal_error).
    The protocol adapter sends it as an `error` message and closes the
    connection.
    """

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


# --------------------------------------------------------------------------
# 1. HELLO
# --------------------------------------------------------------------------

def _is_valid_seq(value) -> bool:
    """True for a non-negative integer. bool is excluded on purpose, because
    in Python True is an int and would otherwise sneak through as 1."""
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def parse_hello(raw: str) -> dict:
    """Validate the text of a hello frame. Returns {"token": str, "last_seq": int}.

    Raises SyncError:
      bad_json        the text is not JSON
      hello_required  it is JSON, but the first frame is not a hello
      bad_message     it is a hello, but token / last_seq are malformed
    """
    try:
        frame = json.loads(raw)
    except ValueError:
        raise SyncError("bad_json", "First frame is not valid JSON")

    if not isinstance(frame, dict) or frame.get("type") != "hello":
        raise SyncError("hello_required", "First frame must be a hello")

    token = frame.get("token")
    last_seq = frame.get("last_seq")
    if not isinstance(token, str) or not token:
        raise SyncError("bad_message", "hello needs a token")
    if not _is_valid_seq(last_seq):
        raise SyncError("bad_message", "hello needs last_seq (integer >= 0)")

    return {"token": token, "last_seq": last_seq}


async def receive_hello(ws) -> dict:
    """WebSocket only: wait for the first text frame and validate it.

    Contract rule 1: the hello must arrive within HELLO_TIMEOUT_SEC.
    A client that connects and stays silent would otherwise hold a slot
    forever.

    `ws` is a FastAPI WebSocket (anything with `async receive_text()`).
    If the client disconnects while we wait, `receive_text` raises
    WebSocketDisconnect; we let it propagate and ws_json.py handles it like
    any other disconnect.
    """
    try:
        raw = await asyncio.wait_for(ws.receive_text(), timeout=HELLO_TIMEOUT_SEC)
    except asyncio.TimeoutError:
        raise SyncError("hello_required", "No hello received in time")
    return parse_hello(raw)


def authenticate(token: str) -> dict:
    """Map a token to {"id", "username"}; raise SyncError(unauthenticated)."""
    user = auth.user_for_token(token)
    if user is None:
        raise SyncError("unauthenticated", "Unknown or expired token")
    return user


def resolve_last_seq(url_value, last_event_id_header) -> int:
    """SSE helper: which cursor should a reconnecting EventSource use?

    Contract 6.5: when the browser reconnects by itself it sends the header
    Last-Event-ID, and the server prefers it over the ?last_seq= value in the
    URL (the URL still holds the value from the FIRST connection, so it is
    stale after the first automatic reconnect).

    Anything that is not a valid non-negative integer is ignored.
    """
    for candidate in (last_event_id_header, url_value):
        try:
            number = int(candidate)
        except (TypeError, ValueError):
            continue
        if number >= 0:
            return number
    return 0


# --------------------------------------------------------------------------
# 2. REGISTER + REPLAY  (atomic: no await in this function)
# --------------------------------------------------------------------------

def start_session(user: dict, last_seq: int, protocol: str):
    """Register a connection and queue hello_ok, the replay, and sync_done.

    Order of frames in the connection's queue (contract 6.6, rule 3):
        hello_ok, deliver (seq ascending)..., sync_done, then live frames.

    Live frames can only be queued AFTER this function returns, because they
    come from other connections' code, which cannot run in the middle of this
    function (no await). So the queue order is always correct.

    Returns the connection object. The caller MUST call end_session(conn) in
    a `finally` block.
    """
    conn = registry.register(user["id"], protocol)
    metrics.connection_opened(protocol)
    try:
        conn.queue.put_nowait(
            {"type": "hello_ok", "user_id": user["id"], "username": user["username"]}
        )

        up_to = last_seq
        for row in db.messages_after(user["id"], last_seq):
            conn.queue.put_nowait({"type": "deliver", **row})
            up_to = max(up_to, row["seq"])

        # up_to is the highest seq the replay covered, or last_seq if the
        # phone missed nothing. The browser moves its cursor to this value
        # when it sees sync_done (never earlier, never on an ack).
        conn.queue.put_nowait({"type": "sync_done", "up_to": up_to})
    except Exception:
        # A half-registered connection must not stay in the registry.
        end_session(conn)
        raise

    log.info("session started: user=%s protocol=%s last_seq=%s up_to=%s",
             user["id"], protocol, last_seq, up_to)
    return conn


# --------------------------------------------------------------------------
# 3. CLEANUP
# --------------------------------------------------------------------------

def end_session(conn) -> None:
    """Remove ONE connection. Safe to call more than once.

    Called from the `finally` block of the protocol handler, so it runs for
    every way a connection can end: clean close, silent disappearance caught
    by the heartbeat, protocol error, or a bug.

    It touches only `conn`. Every other connection has its own queue and
    writer task, so nobody else is disturbed (rubric: closed sockets).
    Messages that were still waiting in this connection's queue are NOT lost:
    they are already committed in the database and will be replayed when the
    phone reconnects with its last_seq.
    """
    if registry.unregister(conn):
        metrics.connection_closed(conn.protocol)
        log.info("session ended: user=%s protocol=%s", conn.user_id, conn.protocol)
