"""
Routes a stored message to the queues of all online recipients
Synchronous so commit and enqueue stay atomic
"""

from typing import Optional
from server import db
from server.db import StoredMessage
from server.registry import ConnectionRegistry, registry as default_registry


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


def route_message(
    msg: StoredMessage,
    *,
    sender_conn_id: Optional[str] = None,
    reg: ConnectionRegistry = default_registry,
) -> int:
    # Offline users are skipped here; they get missed messages on reconnect.
    deliver_frame = build_deliver_frame(msg)

    # One-to-one (DM) routing
    if msg.kind == "dm":
        # Send to the recipient and the sender other devices.
        recipient_user_ids = {msg.target, msg.sender}
    # Group routing
    elif msg.kind == "group":
        recipient_user_ids = set(db.get_group_members(msg.target))
    else:
        raise ValueError(f"Unsupported message kind: {msg.kind}")

    delivered_count = 0
    for uid in recipient_user_ids:
        for conn in reg.get_user_connections(uid):
            # Do not echo back to the sending connection (it gets an ack instead).
            if sender_conn_id is not None and conn.conn_id == sender_conn_id:
                continue
            reg.enqueue(conn, deliver_frame)
            delivered_count += 1

    return delivered_count