"""
Send reliability pipeline shared by Protocol A (WebSocket) and Protocol B (SSE/POST)

Order of operations for every send:
  1. Validate length, target existence, and permissions.
  2. Insert into SQLite and commit BEFORE acknowledging.
  3. Build the ack (same seq on duplicate retries).
  4. If the message is new, route it to online recipients and update metrics.

Kept synchronous so DB commit and queue push happen in one atomic step
"""

from typing import Optional

from server import db, metrics
from server.config import MAX_MESSAGE_LEN
from server.db import StoredMessage
from server.models import AckMessage, SendMessage
from server.registry import ConnectionRegistry, registry as default_registry
from server.router import route_message


class SendError(Exception):
    """Protocol-level error raised when a send request fails validation."""

    def __init__(self, code: str, message: str, ref_id: Optional[str] = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.ref_id = ref_id


def handle_send(
    *,
    sender_id: int,
    sender_name: str,
    msg: SendMessage,
    sender_conn_id: Optional[str] = None,
    reg: ConnectionRegistry = default_registry,
) -> AckMessage:
    # 1. Validate message text without trimming or altering it.
    if len(msg.text) == 0:
        raise SendError("bad_message", "Message text cannot be empty", ref_id=msg.id)
    if len(msg.text) > MAX_MESSAGE_LEN:
        raise SendError(
            "message_too_long",
            f"Message exceeds {MAX_MESSAGE_LEN} characters",
            ref_id=msg.id,
        )

    # 2. Validate recipient and membership.
    if msg.kind == "dm":
        if not db.is_registered_user(msg.target):
            raise SendError("user_not_found", "Recipient user does not exist", ref_id=msg.id)
    elif msg.kind == "group":
        if db.get_group(msg.target) is None:
            raise SendError("group_not_found", "Group does not exist", ref_id=msg.id)
        if not db.is_group_member(sender_id, msg.target):
            raise SendError("forbidden", "You are not a member of this group", ref_id=msg.id)
    else:
        raise SendError("bad_message", "Unsupported message kind", ref_id=msg.id)

    # 3. Store and commit to SQLite (UNIQUE (sender, msg_id) suppresses duplicates).
    result = db.insert_message(
        msg_id=msg.id,
        sender=sender_id,
        kind=msg.kind,
        target=msg.target,
        text=msg.text,
        ts=msg.ts,
    )

    # 4. Build the ack with the assigned (or existing) seq.
    ack = AckMessage(id=msg.id, seq=result.seq)

    # 5. Route and count only brand-new messages (never re-deliver duplicates).
    if result.is_new:
        stored = StoredMessage(
            seq=result.seq,
            id=msg.id,
            sender=sender_id,
            sender_name=sender_name,
            kind=msg.kind,
            target=msg.target,
            text=msg.text,
            ts=msg.ts,
        )
        route_message(stored, sender_conn_id=sender_conn_id, reg=reg)
        metrics.record_message()

    return ack
