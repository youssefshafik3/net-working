"""
Protocol A (WebSocket + JSON) endpoint at /ws.

Uses one reader loop and one dedicated writer task per connection so frames
never interleave and a slow client cannot stall other clients.
"""

import asyncio
import json

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from pydantic import ValidationError

from server import metrics, sync
from server.models import SendMessage, WsErrorMessage
from server.registry import Connection, registry
from server.reliability import SendError, handle_send

router = APIRouter()


async def _writer_loop(websocket: WebSocket, conn: Connection) -> None:
    """Pull outgoing frames from conn.queue one by one and send them over WS."""
    try:
        while True:
            frame = await conn.queue.get()
            if frame is None:
                break
            # ensure_ascii=False keeps UTF-8 text (like Arabic) compact and readable.
            raw = json.dumps(frame, ensure_ascii=False)
            await websocket.send_text(raw)
            metrics.record_bytes_out(len(raw.encode("utf-8")))
    except (WebSocketDisconnect, RuntimeError):
        # Socket closed while sending; reader cleanup will remove this connection.
        pass


@router.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket) -> None:
    await websocket.accept()

    # Member 2 slice: validate hello, authenticate, register conn, enqueue replay.
    conn = await sync.handle_hello(websocket)
    if conn is None:
        return

    writer_task = asyncio.create_task(_writer_loop(websocket, conn))

    try:
        while True:
            raw_text = await websocket.receive_text()
            metrics.record_bytes_in(len(raw_text.encode("utf-8")))

            # Parse JSON frame; bad JSON returns an error without closing the socket.
            try:
                data = json.loads(raw_text)
            except json.JSONDecodeError:
                registry.enqueue(
                    conn,
                    WsErrorMessage(code="bad_json", message="Invalid JSON frame").model_dump(),
                )
                continue

            if not isinstance(data, dict):
                registry.enqueue(
                    conn,
                    WsErrorMessage(code="bad_message", message="Frame must be a JSON object").model_dump(),
                )
                continue

            msg_type = data.get("type")
            if msg_type != "send":
                registry.enqueue(
                    conn,
                    WsErrorMessage(code="bad_message", message="Expected a send frame").model_dump(),
                )
                continue

            # Validate send fields with Pydantic.
            raw_id = data.get("id") if isinstance(data.get("id"), str) else None
            try:
                send_msg = SendMessage.model_validate(data)
            except ValidationError:
                registry.enqueue(
                    conn,
                    WsErrorMessage(
                        code="bad_message",
                        message="Invalid send message fields",
                        ref_id=raw_id,
                    ).model_dump(),
                )
                continue

            # Run reliability pipeline: validate -> store -> route -> ack.
            try:
                ack = handle_send(
                    sender_id=conn.user_id,
                    sender_name=conn.username,
                    msg=send_msg,
                    sender_conn_id=conn.conn_id,
                )
            except SendError as err:
                registry.enqueue(
                    conn,
                    WsErrorMessage(
                        code=err.code,
                        message=err.message,
                        ref_id=err.ref_id,
                    ).model_dump(),
                )
                continue

            # Queue the ack through the same single writer task.
            registry.enqueue(conn, ack.model_dump())

    except WebSocketDisconnect:
        pass
    finally:
        # Stop the writer task and remove ONLY this connection from the registry.
        conn.queue.put_nowait(None)
        writer_task.cancel()
        try:
            await writer_task
        except asyncio.CancelledError:
            pass
        sync.handle_disconnect(conn)
