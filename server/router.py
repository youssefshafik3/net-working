"""
Routes a stored message to the queues of all online recipients.
Synchronous so commit and enqueue stay atomic.
"""

from typing import Optional
from server import db
from server.db import StoredMessage
from server.registry import ConnectionRegistry, registry as default_registry


# =============================================================================
# SHARED HELPER & MEMBER 1: One-to-one (DM) routing
# =============================================================================

def build_deliver_frame(msg: StoredMessage) -> dict:
    return {
        "type": "deliver",
        "seq": msg.seq,
        "id": msg.id,
        "sender": msg.sender,
        "sender_name": msg.sender_name,
        "kind": msg.kind,
        "target": msg.target,
        "text": msg.text,
        "ts": msg.ts,
    }


def _deliver_to_users(
    user_ids: set[int],
    deliver_frame: dict,
    *,
    sender_conn_id: Optional[str] = None,
    reg: ConnectionRegistry = default_registry,
) -> int:
    delivered_count = 0
    for uid in user_ids:
        for conn in reg.get_user_connections(uid):
            # Do not echo back to the sending connection (it gets an ack instead).
            if sender_conn_id is not None and conn.conn_id == sender_conn_id:
                continue
            reg.enqueue(conn, deliver_frame)
            delivered_count += 1
    return delivered_count


def route_dm_message(
    msg: StoredMessage,
    *,
    sender_conn_id: Optional[str] = None,
    reg: ConnectionRegistry = default_registry,
) -> int:
    # Send to the recipient and the sender's other devices.
    recipient_user_ids = {msg.target, msg.sender}
    return _deliver_to_users(
        recipient_user_ids,
        build_deliver_frame(msg),
        sender_conn_id=sender_conn_id,
        reg=reg,
    )


# =============================================================================
# MEMBER 3: Group validation and group routing
# =============================================================================

class GroupRouteError(Exception):
    """Raised when a group send fails existence or membership checks."""
    def __init__(self, code: str, message: str):
        self.code = code
        self.message = message
        super().__init__(message)


def validate_group_send(sender_id: int, group_id: int) -> None:
    """
    Verify before storing a group message that:
    1. The target group exists (otherwise raise group_not_found).
    2. The sender is a member of that group (otherwise raise forbidden).
    """
    if db.get_group(group_id) is None:
        raise GroupRouteError("group_not_found", "Group does not exist")

    if not db.is_group_member(sender_id, group_id):
        raise GroupRouteError("forbidden", "Not a member of this group")


def route_group_message(
    msg: StoredMessage,
    *,
    sender_conn_id: Optional[str] = None,
    reg: ConnectionRegistry = default_registry,
) -> int:
    # Offline members are skipped here; replay covers them on reconnect.
    recipient_user_ids = set(db.get_group_members(msg.target))
    return _deliver_to_users(
        recipient_user_ids,
        build_deliver_frame(msg),
        sender_conn_id=sender_conn_id,
        reg=reg,
    )


# =============================================================================
# UNIFIED ENTRY POINT (called by reliability.py)
# =============================================================================

def route_message(
    msg: StoredMessage,
    *,
    sender_conn_id: Optional[str] = None,
    reg: ConnectionRegistry = default_registry,
) -> int:
    if msg.kind == "dm":
        return route_dm_message(msg, sender_conn_id=sender_conn_id, reg=reg)
    if msg.kind == "group":
        return route_group_message(msg, sender_conn_id=sender_conn_id, reg=reg)
    raise ValueError(f"Unsupported message kind: {msg.kind}")