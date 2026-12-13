"""Protocol B (HTTP + Server-Sent Events) endpoints.

Endpoints:
  - GET  /sse/events?token=T&last_seq=N  SSE stream (with Last-Event-ID support)
  - POST /sse/send                       Send a message (Authorization: Bearer)
  - POST /sse/ping                       Client heartbeat (drops silent streams after 8s)

Reuses auth, sync, reliability, router, registry, models, and metrics identically
to Protocol A (WebSocket).
"""

import asyncio
import json
import time
from typing import Optional

from fastapi import APIRouter, Header, Query, Request, Response, status
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import ValidationError

from server import auth, metrics, sync
from server.models import SendMessage
from server.registry import registry
from server.reliability import SendError, handle_send

router = APIRouter()

SSE_SILENT_TIMEOUT_SEC = 8.0
SSE_POLL_INTERVAL_SEC = 1.0

# Track last heartbeat per SSE conn_id locally so registry.py needs no changes.
_sse_last_seen: dict[str, float] = {}

_SEND_ERROR_STATUS = {
    "bad_json": status.HTTP_400_BAD_REQUEST,
    "bad_message": status.HTTP_400_BAD_REQUEST,
    "invalid_input": status.HTTP_400_BAD_REQUEST,
    "message_too_long": status.HTTP_400_BAD_REQUEST,
    "forbidden": status.HTTP_403_FORBIDDEN,
    "user_not_found": status.HTTP_404_NOT_FOUND,
    "group_not_found": status.HTTP_404_NOT_FOUND,
}


def _error_response(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"error": {"code": code, "message": message}},
    )


def _authenticate_bearer(authorization: Optional[str]) -> dict:
    """Validate Authorization: Bearer <token> via auth.get_current_user."""
    return auth.get_current_user(authorization)


def _mark_sse_seen(conn_id: str) -> None:
    _sse_last_seen[conn_id] = time.monotonic()


def _remove_sse_seen(conn_id: str) -> None:
    _sse_last_seen.pop(conn_id, None)


def touch_user_sse(user_id: int) -> int:
    """Refresh last_seen for all active SSE connections belonging to user_id."""
    now = time.monotonic()
    touched = 0
    for conn in registry.get_user_connections(user_id):
        if conn.protocol == "sse":
            _sse_last_seen[conn.conn_id] = now
            touched += 1
    return touched


def format_sse_event(frame: dict) -> str:
    """Serialize a server frame as a single-line JSON SSE event with trailing blank line."""
    data_json = json.dumps(frame, ensure_ascii=False, separators=(",", ":"))
    # Escape Unicode line/paragraph separators so no raw newline variant can split an SSE line.
    data_json = data_json.replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")

    event_name = frame.get("type", "message")
    lines: list[str] = []
    if event_name == "deliver" and frame.get("seq") is not None:
        lines.append(f"id: {frame['seq']}")
    lines.append(f"event: {event_name}")
    lines.append(f"data: {data_json}")
    return "\n".join(lines) + "\n\n"


@router.get("/sse/events")
async def sse_events(
    request: Request,
    token: Optional[str] = Query(default=None),
    last_seq: Optional[str] = Query(default=None),
    last_event_id: Optional[str] = Header(default=None, alias="Last-Event-ID"),
):
    """Open a server-to-client SSE stream, replay missed messages, and push live events."""
    user = auth.user_for_token(token)
    if user is None:
        return _error_response(
            status.HTTP_401_UNAUTHORIZED,
            "unauthenticated",
            "Invalid or missing token",
        )

    cursor = sync.resolve_last_seq(last_seq, last_event_id)

    async def event_generator():
        # Register + replay + sync_done synchronously before any await (critical invariant).
        conn = sync.start_session(user, cursor, "sse")
        _mark_sse_seen(conn.conn_id)
        try:
            while True:
                if await request.is_disconnected():
                    break

                elapsed = time.monotonic() - _sse_last_seen.get(conn.conn_id, 0.0)
                remaining = SSE_SILENT_TIMEOUT_SEC - elapsed
                if remaining <= 0:
                    break

                wait_timeout = min(SSE_POLL_INTERVAL_SEC, remaining)
                try:
                    frame = await asyncio.wait_for(conn.queue.get(), timeout=wait_timeout)
                except asyncio.TimeoutError:
                    if await request.is_disconnected():
                        break
                    if time.monotonic() - _sse_last_seen.get(conn.conn_id, 0.0) >= SSE_SILENT_TIMEOUT_SEC:
                        break
                    yield ": keepalive\n\n"
                    continue

                if frame is None:
                    break

                payload = format_sse_event(frame)
                metrics.record_bytes_out(len(payload.encode("utf-8")))
                yield payload
        except asyncio.CancelledError:
            pass
        finally:
            _remove_sse_seen(conn.conn_id)
            sync.end_session(conn)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/sse/send", status_code=status.HTTP_200_OK)
async def sse_send(
    request: Request,
    authorization: Optional[str] = Header(default=None),
):
    """Accept a chat message over HTTP POST and return its ack JSON."""
    try:
        current_user = _authenticate_bearer(authorization)
    except auth.AuthError as exc:
        return _error_response(status.HTTP_401_UNAUTHORIZED, exc.code, exc.message)

    raw_body = await request.body()
    if raw_body:
        metrics.record_bytes_in(len(raw_body))

    try:
        data = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return _error_response(
            status.HTTP_400_BAD_REQUEST,
            "bad_json",
            "Invalid JSON request body",
        )

    if not isinstance(data, dict):
        return _error_response(
            status.HTTP_400_BAD_REQUEST,
            "bad_message",
            "Request body must be a JSON object",
        )

    try:
        send_msg = SendMessage.model_validate(data)
    except ValidationError:
        return _error_response(
            status.HTTP_400_BAD_REQUEST,
            "bad_message",
            "Invalid send message fields",
        )

    try:
        ack = handle_send(
            sender_id=current_user["id"],
            sender_name=current_user["username"],
            msg=send_msg,
            sender_conn_id=None,
        )
    except SendError as err:
        status_code = _SEND_ERROR_STATUS.get(err.code, status.HTTP_400_BAD_REQUEST)
        return _error_response(status_code, err.code, err.message)

    body_bytes = json.dumps(
        ack.model_dump(),
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    metrics.record_bytes_out(len(body_bytes))
    return Response(
        content=body_bytes,
        status_code=status.HTTP_200_OK,
        media_type="application/json",
    )


@router.post("/sse/ping", status_code=status.HTTP_200_OK)
def sse_ping(authorization: Optional[str] = Header(default=None)):
    """Keep the caller's SSE connection(s) alive."""
    try:
        current_user = _authenticate_bearer(authorization)
    except auth.AuthError as exc:
        return _error_response(status.HTTP_401_UNAUTHORIZED, exc.code, exc.message)

    touch_user_sse(current_user["id"])
    return {"ok": True}
