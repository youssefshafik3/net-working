"""Unit and integration tests for Protocol B (server/protocols/sse_http.py).

Uses a standalone test FastAPI app so server/main.py, server/routes_http.py,
and server/registry.py remain untouched.
"""

import asyncio
import json
from typing import Optional
from urllib.parse import urlencode

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from server import auth, db, metrics, routes_http
from server.protocols import sse_http, ws_json
from server.registry import registry

TS = 1765100000000


def _build_test_app() -> FastAPI:
    app = FastAPI()
    app.include_router(routes_http.router)
    app.include_router(metrics.router)
    app.include_router(ws_json.router)
    app.include_router(sse_http.router)
    return app


def _parse_sse_block(raw_block: str) -> dict:
    """Parse one non-comment SSE event block into id/event/data/json fields."""
    parsed: dict[str, str] = {}
    for line in raw_block.splitlines():
        if line.startswith(":"):
            continue
        key, _, value = line.partition(":")
        parsed[key.strip()] = value.lstrip(" ")
    if "data" in parsed:
        parsed["json"] = json.loads(parsed["data"])
    return parsed


class LiveSseStream:
    """Drives the ASGI app directly so SSE chunks stream concurrently in real time."""

    def __init__(
        self,
        app: FastAPI,
        token: str,
        last_seq: str = "0",
        last_event_id: Optional[str] = None,
    ) -> None:
        self.app = app
        self.token = token
        self.last_seq = last_seq
        self.last_event_id = last_event_id
        self.status_code: Optional[int] = None
        self.headers: dict[str, str] = {}
        self.chunks: asyncio.Queue[Optional[bytes]] = asyncio.Queue()
        self._headers_ready = asyncio.Event()
        self._disconnect = asyncio.Event()
        self._buffer = ""
        self._task: Optional[asyncio.Task] = None

    async def __aenter__(self) -> "LiveSseStream":
        headers = [(b"host", b"test")]
        if self.last_event_id is not None:
            headers.append((b"last-event-id", self.last_event_id.encode("utf-8")))

        query = urlencode({"token": self.token, "last_seq": self.last_seq}).encode("utf-8")
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "headers": headers,
            "scheme": "http",
            "path": "/sse/events",
            "raw_path": b"/sse/events",
            "query_string": query,
            "server": ("test", 80),
        }

        request_sent = False

        async def receive():
            nonlocal request_sent
            if not request_sent:
                request_sent = True
                return {"type": "http.request", "body": b"", "more_body": False}
            await self._disconnect.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            if message["type"] == "http.response.start":
                self.status_code = message["status"]
                self.headers = {
                    k.decode("latin-1").lower(): v.decode("latin-1")
                    for k, v in message.get("headers", [])
                }
                self._headers_ready.set()
            elif message["type"] == "http.response.body":
                body = message.get("body", b"")
                if body:
                    await self.chunks.put(body)
                if not message.get("more_body", False):
                    await self.chunks.put(None)

        self._task = asyncio.create_task(self.app(scope, receive, send))
        await asyncio.wait_for(self._headers_ready.wait(), timeout=2.0)
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        self._disconnect.set()
        if self._task is not None:
            try:
                await asyncio.wait_for(self._task, timeout=2.0)
            except asyncio.TimeoutError:
                self._task.cancel()
                await asyncio.gather(self._task, return_exceptions=True)

    async def read_events(self, count: int, timeout: float = 2.0) -> list[dict]:
        events: list[dict] = []
        while len(events) < count:
            while "\n\n" in self._buffer:
                block, self._buffer = self._buffer.split("\n\n", 1)
                if block.strip() and not all(line.startswith(":") for line in block.splitlines()):
                    events.append(_parse_sse_block(block))
                    if len(events) >= count:
                        return events
            chunk = await asyncio.wait_for(self.chunks.get(), timeout=timeout)
            if chunk is None:
                break
            self._buffer += chunk.decode("utf-8")
        return events

    async def wait_until_closed(self, timeout: float = 2.0) -> None:
        assert self._task is not None
        await asyncio.wait_for(self._task, timeout=timeout)


@pytest.fixture(autouse=True)
def clean_state(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_FILE_PATH", tmp_path / "chat.db")
    db.init_db()
    registry._by_user.clear()
    metrics.reset_metrics()
    yield
    registry._by_user.clear()
    metrics.reset_metrics()


@pytest.fixture
def people():
    users = {}
    for name in ("omar", "sara", "lina"):
        uid = db.create_user(name, "test-hash")
        users[name] = {"id": uid, "username": name, "token": auth.create_token(uid)}
    return users


def test_sse_endpoints_reject_missing_or_bad_tokens():
    client = TestClient(_build_test_app())

    r_events_missing = client.get("/sse/events")
    assert r_events_missing.status_code == 401
    assert r_events_missing.json()["error"]["code"] == "unauthenticated"

    r_events_bad = client.get("/sse/events", params={"token": "bad-token"})
    assert r_events_bad.status_code == 401
    assert r_events_bad.json()["error"]["code"] == "unauthenticated"

    r_send_missing = client.post("/sse/send", json={"id": "x"})
    assert r_send_missing.status_code == 401
    assert r_send_missing.json()["error"]["code"] == "unauthenticated"

    r_send_bad = client.post(
        "/sse/send",
        headers={"Authorization": "Bearer wrong"},
        json={"id": "x"},
    )
    assert r_send_bad.status_code == 401
    assert r_send_bad.json()["error"]["code"] == "unauthenticated"

    r_ping_bad = client.post("/sse/ping", headers={"Authorization": "Bearer wrong"})
    assert r_ping_bad.status_code == 401
    assert r_ping_bad.json()["error"]["code"] == "unauthenticated"

    assert metrics.get_snapshot()["active_connections"] == {"total": 0, "ws": 0, "sse": 0}


def test_sse_events_streams_hello_replay_and_sync_done_and_prefers_last_event_id(people):
    omar = people["omar"]
    sara = people["sara"]

    r1 = db.insert_message(msg_id="m1", sender=sara["id"], kind="dm", target=omar["id"], text="first", ts=TS)
    r2 = db.insert_message(msg_id="m2", sender=sara["id"], kind="dm", target=omar["id"], text="second", ts=TS + 1)
    r3 = db.insert_message(msg_id="m3", sender=sara["id"], kind="dm", target=omar["id"], text="third", ts=TS + 2)

    async def run():
        app = _build_test_app()
        async with LiveSseStream(app, omar["token"], last_seq="0") as stream:
            assert stream.status_code == 200
            assert stream.headers["content-type"].startswith("text/event-stream")
            events = await stream.read_events(5)
            assert [e["event"] for e in events] == ["hello_ok", "deliver", "deliver", "deliver", "sync_done"]
            assert events[0]["json"] == {"type": "hello_ok", "user_id": omar["id"], "username": "omar"}
            assert [e["id"] for e in events[1:4]] == [str(r1.seq), str(r2.seq), str(r3.seq)]
            assert [e["json"]["text"] for e in events[1:4]] == ["first", "second", "third"]
            assert events[4]["json"] == {"type": "sync_done", "up_to": r3.seq}

        # Reconnect with Last-Event-ID header: must override URL ?last_seq=0
        async with LiveSseStream(app, omar["token"], last_seq="0", last_event_id=str(r2.seq)) as stream2:
            assert stream2.status_code == 200
            events2 = await stream2.read_events(3)
            assert [e["event"] for e in events2] == ["hello_ok", "deliver", "sync_done"]
            assert events2[1]["json"]["seq"] == r3.seq
            assert events2[1]["json"]["text"] == "third"
            assert events2[2]["json"] == {"type": "sync_done", "up_to": r3.seq}

    asyncio.run(run())
    assert metrics.get_snapshot()["active_connections"] == {"total": 0, "ws": 0, "sse": 0}


def test_sse_send_ack_dedup_and_error_cases(people):
    omar = people["omar"]
    sara = people["sara"]
    lina = people["lina"]
    gid = db.create_group("study", sara["id"], [sara["id"], lina["id"]])["group_id"]

    client = TestClient(_build_test_app())
    headers = {"Authorization": f"Bearer {omar['token']}"}

    # Valid send + duplicate resend returns identical seq without storing twice
    payload = {"type": "send", "id": "msg-1", "kind": "dm", "target": sara["id"], "text": "hello", "ts": TS}
    r_ok = client.post("/sse/send", headers=headers, json=payload)
    assert r_ok.status_code == 200
    ack1 = r_ok.json()
    assert ack1["type"] == "ack" and ack1["id"] == "msg-1" and ack1["seq"] >= 1

    r_dup = client.post("/sse/send", headers=headers, json=payload)
    assert r_dup.status_code == 200
    assert r_dup.json() == ack1
    assert len(db.messages_after(sara["id"], 0)) == 1
    assert metrics.get_snapshot()["messages_total"] == 1

    # Invalid JSON
    r_bad_json = client.post("/sse/send", headers=headers, content=b"{not-json")
    assert r_bad_json.status_code == 400
    assert r_bad_json.json()["error"]["code"] == "bad_json"

    # Empty message -> bad_message
    r_empty = client.post(
        "/sse/send",
        headers=headers,
        json={"type": "send", "id": "m-empty", "kind": "dm", "target": sara["id"], "text": "", "ts": TS},
    )
    assert r_empty.status_code == 400
    assert r_empty.json()["error"]["code"] == "bad_message"

    # Too long -> message_too_long
    r_long = client.post(
        "/sse/send",
        headers=headers,
        json={"type": "send", "id": "m-long", "kind": "dm", "target": sara["id"], "text": "x" * 2001, "ts": TS},
    )
    assert r_long.status_code == 400
    assert r_long.json()["error"]["code"] == "message_too_long"

    # Unknown recipient -> 404 user_not_found
    r_no_user = client.post(
        "/sse/send",
        headers=headers,
        json={"type": "send", "id": "m-nouser", "kind": "dm", "target": 9999, "text": "hi", "ts": TS},
    )
    assert r_no_user.status_code == 404
    assert r_no_user.json()["error"]["code"] == "user_not_found"

    # Unknown group -> 404 group_not_found
    r_no_group = client.post(
        "/sse/send",
        headers=headers,
        json={"type": "send", "id": "m-nogrp", "kind": "group", "target": 9999, "text": "hi", "ts": TS},
    )
    assert r_no_group.status_code == 404
    assert r_no_group.json()["error"]["code"] == "group_not_found"

    # Non-member group send -> 403 forbidden
    r_forbidden = client.post(
        "/sse/send",
        headers=headers,
        json={"type": "send", "id": "m-forb", "kind": "group", "target": gid, "text": "hi", "ts": TS},
    )
    assert r_forbidden.status_code == 403
    assert r_forbidden.json()["error"]["code"] == "forbidden"


def test_sse_preserves_special_characters_on_single_data_line(people):
    omar = people["omar"]
    sara = people["sara"]
    tricky = 'مرحبا "quotes" {braces} | pipe \\ back\\slash \\n \\t\nline 2\n\nline 4\u2028end'

    async def run():
        app = _build_test_app()
        client = TestClient(app)
        r = client.post(
            "/sse/send",
            headers={"Authorization": f"Bearer {sara['token']}"},
            json={"type": "send", "id": "enc-1", "kind": "dm", "target": omar["id"], "text": tricky, "ts": TS},
        )
        assert r.status_code == 200

        async with LiveSseStream(app, omar["token"], last_seq="0") as stream:
            events = await stream.read_events(3)
            deliver = events[1]
            assert deliver["event"] == "deliver"
            assert "\n" not in deliver["data"]
            assert "\r" not in deliver["data"]
            assert deliver["json"]["text"] == tricky

    asyncio.run(run())


def test_cross_protocol_ws_and_sse_dm_and_group(people):
    omar = people["omar"]  # Protocol B (SSE)
    sara = people["sara"]  # Protocol A (WebSocket)
    lina = people["lina"]
    gid = db.create_group("all", omar["id"], [sara["id"], lina["id"]])["group_id"]

    # 1. SSE -> WS (DM and group)
    client = TestClient(_build_test_app())
    with client.websocket_connect("/ws") as ws:
        ws.send_json({"type": "hello", "token": sara["token"], "last_seq": 0})
        assert ws.receive_json()["type"] == "hello_ok"
        assert ws.receive_json()["type"] == "sync_done"

        ack_res = client.post(
            "/sse/send",
            headers={"Authorization": f"Bearer {omar['token']}"},
            json={"type": "send", "id": "sse-to-ws", "kind": "dm", "target": sara["id"], "text": "from sse", "ts": TS},
        )
        assert ack_res.status_code == 200
        ws_deliver = ws.receive_json()
        assert ws_deliver["type"] == "deliver"
        assert ws_deliver["text"] == "from sse"
        assert ws_deliver["sender_name"] == "omar"

        grp_res = client.post(
            "/sse/send",
            headers={"Authorization": f"Bearer {omar['token']}"},
            json={"type": "send", "id": "sse-grp", "kind": "group", "target": gid, "text": "group msg", "ts": TS + 1},
        )
        assert grp_res.status_code == 200
        ws_grp_deliver = ws.receive_json()
        assert ws_grp_deliver["kind"] == "group"
        assert ws_grp_deliver["target"] == gid
        assert ws_grp_deliver["text"] == "group msg"

    # 2. WS -> SSE live delivery (DM and group)
    async def run_live_ws_to_sse():
        from server.models import SendMessage
        from server.reliability import handle_send

        app = _build_test_app()
        async with LiveSseStream(app, omar["token"], last_seq="2") as stream:
            initial = await stream.read_events(2)
            assert [e["event"] for e in initial] == ["hello_ok", "sync_done"]
            assert metrics.get_snapshot()["active_connections"] == {"total": 1, "ws": 0, "sse": 1}

            handle_send(
                sender_id=sara["id"],
                sender_name="sara",
                msg=SendMessage(id="ws-to-sse", kind="dm", target=omar["id"], text="from ws", ts=TS + 2),
            )
            handle_send(
                sender_id=lina["id"],
                sender_name="lina",
                msg=SendMessage(id="ws-grp-to-sse", kind="group", target=gid, text="grp from ws", ts=TS + 3),
            )

            live = await stream.read_events(2)
            assert [e["event"] for e in live] == ["deliver", "deliver"]
            assert live[0]["json"]["text"] == "from ws"
            assert live[0]["json"]["sender_name"] == "sara"
            assert live[1]["json"]["kind"] == "group"
            assert live[1]["json"]["text"] == "grp from ws"

    asyncio.run(run_live_ws_to_sse())


def test_sse_silent_timeout_drops_connection_and_ping_keeps_alive(people, monkeypatch):
    monkeypatch.setattr(sse_http, "SSE_SILENT_TIMEOUT_SEC", 0.15)
    monkeypatch.setattr(sse_http, "SSE_POLL_INTERVAL_SEC", 0.05)

    omar = people["omar"]

    async def run():
        app = _build_test_app()
        async with LiveSseStream(app, omar["token"], last_seq="0") as stream:
            initial = await stream.read_events(2)
            assert [e["event"] for e in initial] == ["hello_ok", "sync_done"]
            assert metrics.get_snapshot()["active_connections"]["sse"] == 1

            # Calling POST /sse/ping (via sse_ping) refreshes conn.last_seen past 0.15s
            conn = registry.get_user_connections(omar["id"])[0]
            for _ in range(3):
                prev_seen = conn.last_seen
                await asyncio.sleep(0.08)
                res = sse_http.sse_ping(authorization=f"Bearer {omar['token']}")
                assert res == {"ok": True}
                assert conn.last_seen > prev_seen
                assert metrics.get_snapshot()["active_connections"]["sse"] == 1

            # Stop pinging -> stream closes automatically after ~0.15s
            await stream.wait_until_closed(timeout=1.0)

        assert metrics.get_snapshot()["active_connections"] == {"total": 0, "ws": 0, "sse": 0}
        assert not registry.is_online(omar["id"])

    asyncio.run(run())
