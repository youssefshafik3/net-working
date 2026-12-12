"""In-memory live server metrics, sliding-window rates, and GET /api/stats route.

Published counter functions (call from registry, reliability, and protocol adapters):
    - record_connect(protocol: str) -> None        # protocol in {"ws", "sse"}
    - record_disconnect(protocol: str) -> None     # protocol in {"ws", "sse"}
    - record_message(count: int = 1) -> None       # call on each newly stored/accepted message
    - record_bytes_in(num_bytes: int) -> None      # call in ws_json / sse_http on incoming payloads
    - record_bytes_out(num_bytes: int) -> None     # call in ws_json / sse_http on outgoing payloads
    - get_snapshot() -> dict                       # returns the JSON dict served by GET /api/stats
    - reset_metrics() -> None                      # resets all counters (for tests)
"""

from collections import deque
from threading import Lock
import time
from fastapi import APIRouter, status

try:
    import server.config as _config
    STATS_WINDOW_SEC = float(getattr(_config, "STATS_WINDOW_SEC", 5.0))
except ImportError:
    STATS_WINDOW_SEC = 5.0

VALID_PROTOCOLS = ("ws", "sse")

router = APIRouter()

_lock = Lock()
_start_time: float = time.monotonic()
_active_connections: dict[str, int] = {"ws": 0, "sse": 0}
_messages_total: int = 0
_message_events: deque[tuple[float, int]] = deque()
_bytes_in_events: deque[tuple[float, int]] = deque()
_bytes_out_events: deque[tuple[float, int]] = deque()


def _validate_protocol(protocol: str) -> str:
    normalized = protocol.strip().lower()
    if normalized not in VALID_PROTOCOLS:
        raise ValueError(f"Unsupported protocol {protocol!r}; expected one of {VALID_PROTOCOLS}")
    return normalized


def _prune(events: deque[tuple[float, int]], cutoff: float) -> None:
    while events and events[0][0] < cutoff:
        events.popleft()


def _sum_window(events: deque[tuple[float, int]], cutoff: float) -> int:
    _prune(events, cutoff)
    return sum(value for _, value in events)


def record_connect(protocol: str) -> None:
    """Increment active connection count for 'ws' or 'sse'."""
    proto = _validate_protocol(protocol)
    with _lock:
        _active_connections[proto] += 1


def record_disconnect(protocol: str) -> None:
    """Decrement active connection count for 'ws' or 'sse', clamped at 0."""
    proto = _validate_protocol(protocol)
    with _lock:
        if _active_connections[proto] > 0:
            _active_connections[proto] -= 1


def record_message(count: int = 1) -> None:
    """Record newly accepted message(s) for total count and messages/sec rate."""
    if count <= 0:
        return
    now = time.monotonic()
    with _lock:
        global _messages_total
        _messages_total += count
        _message_events.append((now, count))
        _prune(_message_events, now - STATS_WINDOW_SEC)


def record_bytes_in(num_bytes: int) -> None:
    """Record incoming payload byte count for bytes_in_per_sec rate."""
    if num_bytes <= 0:
        return
    now = time.monotonic()
    with _lock:
        _bytes_in_events.append((now, num_bytes))
        _prune(_bytes_in_events, now - STATS_WINDOW_SEC)


def record_bytes_out(num_bytes: int) -> None:
    """Record outgoing payload byte count for bytes_out_per_sec rate."""
    if num_bytes <= 0:
        return
    now = time.monotonic()
    with _lock:
        _bytes_out_events.append((now, num_bytes))
        _prune(_bytes_out_events, now - STATS_WINDOW_SEC)


def get_snapshot() -> dict:
    """Return a consistent snapshot matching the GET /api/stats contract."""
    now = time.monotonic()
    cutoff = now - STATS_WINDOW_SEC
    with _lock:
        ws_count = _active_connections["ws"]
        sse_count = _active_connections["sse"]
        msg_sum = _sum_window(_message_events, cutoff)
        bytes_in_sum = _sum_window(_bytes_in_events, cutoff)
        bytes_out_sum = _sum_window(_bytes_out_events, cutoff)
        total_msgs = _messages_total
        uptime = now - _start_time

    return {
        "active_connections": {
            "total": ws_count + sse_count,
            "ws": ws_count,
            "sse": sse_count,
        },
        "messages_total": total_msgs,
        "messages_per_sec": round(msg_sum / STATS_WINDOW_SEC, 2),
        "bytes_in_per_sec": round(bytes_in_sum / STATS_WINDOW_SEC, 2),
        "bytes_out_per_sec": round(bytes_out_sum / STATS_WINDOW_SEC, 2),
        "uptime_sec": round(max(0.0, uptime), 2),
    }


def reset_metrics() -> None:
    """Reset all counters and sliding windows (intended for tests)."""
    global _start_time, _messages_total
    with _lock:
        _start_time = time.monotonic()
        _active_connections["ws"] = 0
        _active_connections["sse"] = 0
        _messages_total = 0
        _message_events.clear()
        _bytes_in_events.clear()
        _bytes_out_events.clear()


@router.get("/api/stats", status_code=status.HTTP_200_OK)
def get_stats() -> dict:
    """Public live server statistics endpoint (no auth required for TA monitoring)."""
    return get_snapshot()
