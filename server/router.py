from typing import Any
import server.db as db
import server.registry as reg


# =============================================================================
# MEMBER 1: One-to-one (DM) routing
# =============================================================================
# Member 1: add one-to-one DM routing functions here.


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


def _get_field(message: Any, key: str) -> Any:
    """Read a field from either a StoredMessage dataclass/object or a dict."""
    if isinstance(message, dict):
        return message[key]
    return getattr(message, key)


def _enqueue_for_user(user_id: int, frame: dict[str, Any]) -> None:
    """
    Synchronously push a deliver frame into every open connection queue
    for `user_id` (no await allowed between DB commit and queue push).
    """
    if hasattr(reg, "push_to_user"):
        reg.push_to_user(user_id, frame)
    elif hasattr(reg, "send_to_user"):
        reg.send_to_user(user_id, frame)
    elif hasattr(reg, "enqueue_user"):
        reg.enqueue_user(user_id, frame)
    else:
        raise AttributeError(
            "server.registry must define push_to_user(user_id, frame)"
        )


def route_group_message(message: Any) -> list[int]:
    """
    Resolve all members of the target group and synchronously place a
    `deliver` frame into each online member's outgoing connection queue.
    Offline members are skipped because replay covers them on reconnect.
    """
    kind = _get_field(message, "kind")
    if kind != "group":
        raise ValueError(f"route_group_message expected kind='group', got {kind!r}")

    group_id = _get_field(message, "target")
    member_ids = list(dict.fromkeys(db.get_group_members(group_id)))

    deliver_frame = {
        "type": "deliver",
        "seq": _get_field(message, "seq"),
        "id": _get_field(message, "id"),
        "sender": _get_field(message, "sender"),
        "sender_name": _get_field(message, "sender_name"),
        "kind": "group",
        "target": group_id,
        "text": _get_field(message, "text"),
        "ts": _get_field(message, "ts"),
    }

    for member_id in member_ids:
        _enqueue_for_user(member_id, deliver_frame)

    return member_ids