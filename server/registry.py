"""
registry of online connections, each with its own outgoing queue.

Each connection gets its own asyncio.Queue and writer task so a slow client
doesn't block other clients, and frames on a socket never interleave.
"""

import time
import asyncio
from dataclasses import dataclass, field
from typing import Literal, Optional
from uuid import uuid4

ProtocolType = Literal["ws", "sse"]


@dataclass
class Connection:
    user_id: int
    username: str
    protocol: ProtocolType = "ws"
    conn_id: str = field(default_factory=lambda: uuid4().hex)
    # Outgoing frames for this socket; None signals the writer task to stop.
    queue: asyncio.Queue[Optional[dict]] = field(default_factory=asyncio.Queue)
    # Monotonic timestamp of the last heartbeat (used to time out silent SSE streams).
    last_seen: float = field(default_factory=time.monotonic)


class ConnectionRegistry:
    """Tracks active connections per user_id."""

    def __init__(self) -> None:
        # List per user so one account can stay logged in on multiple devices.
        self._by_user: dict[int, list[Connection]] = {}

    def add(
        self,
        user_id: int,
        username: str,
        protocol: ProtocolType = "ws",
    ) -> Connection:
        """Register a new connection and create its outgoing queue"""
        conn = Connection(user_id=user_id, username=username, protocol=protocol)
        self._by_user.setdefault(user_id, []).append(conn)
        return conn

    def remove(self, conn: Connection) -> bool:
        """Remove only this connection. return False if it was already removed"""
        conns = self._by_user.get(conn.user_id)
        if not conns:
            return False

        for idx, existing in enumerate(conns):
            if existing.conn_id == conn.conn_id:
                conns.pop(idx)
                if not conns:
                    del self._by_user[conn.user_id]
                return True
        return False

    def get_user_connections(self, user_id: int) -> list[Connection]:
        return list(self._by_user.get(user_id, ()))

    def is_online(self, user_id: int) -> bool:
        return bool(self._by_user.get(user_id))

    def online_user_ids(self) -> set[int]:
        return set(self._by_user.keys())

    def enqueue(self, conn: Connection, payload: dict) -> None:
        # Non-blocking put so commit + enqueue stays atomic with no await in between.
        conn.queue.put_nowait(payload)

    def touch_user_sse(self, user_id: int) -> int:
            # Refresh last_seen on this user SSE streams when POST /sse/ping arrives.
            now = time.monotonic()
            updated = 0
            for conn in self._by_user.get(user_id, ()):
                if conn.protocol == "sse":
                    conn.last_seen = now
                    updated += 1
            return updated

    def counts_by_protocol(self) -> dict[str, int]:
        ws_count = 0
        sse_count = 0
        for conns in self._by_user.values():
            for c in conns:
                if c.protocol == "ws":
                    ws_count += 1
                elif c.protocol == "sse":
                    sse_count += 1
        return {"total": ws_count + sse_count, "ws": ws_count, "sse": sse_count}


registry = ConnectionRegistry()
