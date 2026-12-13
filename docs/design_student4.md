<!-- Member 4 sections for docs/design.md (Protocol B, Protocol Comparison, Performance Evaluation).
     Formatted as concise bullet points to fit cleanly inside the final 3-page, single-spaced, 11-12 pt PDF. -->

## Protocol B Description (HTTP + Server-Sent Events)

- **Three HTTP endpoints (`server/protocols/sse_http.py`):**
  - `GET /sse/events?token=T&last_seq=N`: opens a persistent `text/event-stream` response (`Cache-Control: no-cache`, `X-Accel-Buffering: no`) for server-to-client delivery; returns HTTP `401` (`unauthenticated`) if the token is missing/invalid so `EventSource` stops retrying and returns to login.
  - `POST /sse/send`: accepts the same JSON `SendMessage` body as WebSocket with `Authorization: Bearer <token>`, runs the shared reliability pipeline, and returns HTTP `200` with the `AckMessage` JSON (or mapped `400`/`401`/`403`/`404` error envelope).
  - `POST /sse/ping`: Bearer-authenticated heartbeat sent every `3 s` by the client; refreshes `conn.last_seen` via `registry.touch_user_sse()`, and the stream closes cleanly if silent for `8.0 s` (`SSE_SILENT_TIMEOUT_SEC`), dropping the active count within ~10 s.
- **Wire format & encapsulation:**
  - `format_sse_event()` emits `id: <seq>` (on `deliver` events), `event: <type>` (`hello_ok`, `deliver`, `sync_done`, `error`), and a single `data:` line containing compact UTF-8 JSON (`ensure_ascii=False`, with `\u2028`/`\u2029` escaped) plus `: keepalive` comments every `1.0 s` (`SSE_POLL_INTERVAL_SEC`) when idle, so multi-line text, Arabic, quotes, and backslashes never split an event.
- **Shared core & reconnection sync:**
  - Reuses `sync.resolve_last_seq()` (preferring the browser's automatic `Last-Event-ID` header over `?last_seq=`), `sync.start_session()` (atomic register + SQLite replay + `sync_done` before any `await`), `reliability.handle_send()`, `router.route_message()`, `sync.end_session()`, and `metrics`, allowing WebSocket and SSE clients to chat seamlessly in the same rooms and DMs.
- **Documented limitation:**
  - Browser `EventSource` cannot set custom HTTP headers, so the session token is passed in the `/sse/events` query string (and HTTP traffic on the local Wi-Fi/LAN is unencrypted), which is acceptable for a local demo and documented here.

---

## Difference Between Protocols (Protocol A vs. Protocol B)

| Aspect | Protocol A (`ws_json.py`) | Protocol B (`sse_http.py`) |
|---|---|---|
| **Transport pattern** | Single full-duplex WebSocket over one upgraded TCP connection (`101 Switching Protocols`) | Unidirectional HTTP SSE stream (`GET /sse/events`) + separate HTTP `POST /sse/send` and `POST /sse/ping` requests |
| **Authentication** | Token sent once in the initial `hello` frame (`HELLO_TIMEOUT_SEC = 10 s`) | Token in query string for `GET /sse/events`, plus `Authorization: Bearer` header on every `POST /sse/send` and `POST /sse/ping` |
| **Send & Ack path** | Client sends JSON `send` frame and receives `ack` asynchronously on the same socket via `_writer_loop` | Client issues HTTP `POST /sse/send` and receives `ack` synchronously in the HTTP `200` response body |
| **Reconnect cursor** | Client explicitly opens a new WebSocket and sends `hello` with saved `last_seq` | Browser `EventSource` reconnects automatically and sends `Last-Event-ID` (preferred over `?last_seq=`) |
| **Dead-client detection** | Uvicorn WebSocket ping/pong every `5 s` with `5 s` timeout | Client `POST /sse/ping` every `3 s`; server drops stream after `8 s` of silence |
| **Per-message overhead** | Minimal WebSocket framing, no per-message HTTP headers or token lookup | HTTP request/response headers, JSON/Bearer parsing, and token lookup on every `POST /sse/send` |

---

## Performance Evaluation

- **Measurement method (`tests/load_clients.py`):**
  - Simulated concurrent `ws` and `sse` clients register/login, complete `hello_ok` → `sync_done`, and send `40` `256 B` DM messages round-robin (`>= 10` samples per condition).
  - **Sender-side RTT** is measured using `time.perf_counter()` on the sending machine from `send` dispatch until `ack` returns (avoiding cross-device clock skew); throughput is `samples_ok / elapsed_sec`. All runs recorded `0` errors (`40/40` acked).

### Metric 1 — Protocol Comparison (`N = 4` clients, `256 B`, `40` samples, localhost)

| Protocol | Median RTT (ms) | p95 RTT (ms) | Throughput (msg/s) | Throughput (B/s) |
|---|---:|---:|---:|---:|
| WebSocket (Protocol A) | 75.924 | 96.439 | 50.92 | 13,034.85 |
| HTTP + SSE (Protocol B) | 80.939 | 106.933 | 47.04 | 12,040.97 |

*Chart:* `tests/results/metric1_protocol_comparison.png`

- **Observation:** WebSocket achieves ~6.2% lower median RTT (`75.9` vs `80.9 ms`) and ~8.2% higher throughput (`50.9` vs `47.0 msg/s`) because messages reuse one authenticated TCP frame stream instead of paying per-message HTTP `POST` header parsing and Bearer-token lookup.

### Metric 2 — Scalability (`N = 2, 5, 10, 20` clients, `256 B`, `40` samples each, localhost)

| Clients (`N`) | WS Median / p95 (ms) | WS Tput (msg/s) | SSE Median / p95 (ms) | SSE Tput (msg/s) |
|---:|---:|---:|---:|---:|
| 2 | 45.776 / 51.296 | 45.13 | 50.861 / 61.450 | 38.67 |
| 5 | 88.681 / 109.723 | 57.31 | 85.732 / 128.064 | 53.21 |
| 10 | 169.135 / 179.671 | 64.35 | 181.395 / 310.558 | 46.70 |
| 20 | 326.735 / 376.894 | 57.35 | 380.242 / 552.044 | 43.15 |

*Chart:* `tests/results/metric2_scalability.png`

- **Observation:** Median RTT scales roughly linearly with `N` (`45.8 -> 326.7 ms` WS; `50.9 -> 380.2 ms` SSE) and aggregate throughput saturates around `N = 5–10` (`~53–64 msg/s`) because synchronous SQLite disk commits (`commit` before `ack`) serialize concurrent writes on the event loop; at `N = 20`, SSE's p95 tail (`552.0 ms`) widens noticeably past WS (`376.9 ms`) due to concurrent HTTP `POST` and auth overhead.

### Metric 3 — Near vs. Far Wi-Fi (`N = 4` clients, WebSocket, `256 B`, `40` samples, Android Termux → Laptop)

| Condition | Median RTT (ms) | p95 RTT (ms) | Throughput (msg/s) | Throughput (B/s) |
|---|---:|---:|---:|---:|
| Near Wi-Fi (`wifi_near`) | 65.793 | 118.681 | 51.61 | 13,213.31 |
| Far Wi-Fi (`wifi_far`) | 65.907 | 113.203 | 53.50 | 13,696.83 |

*Chart:* `tests/results/metric3_wifi_near_far.png`

- **Observation:** With `4` concurrent senders over a clean local Wi-Fi link (zero packet loss), server-side SQLite commit serialization (`~66 ms` median) dominates the small `1–3 ms` RF propagation/airtime difference between near and far positions, leaving median RTT (`65.79` vs `65.91 ms`) and throughput (`51.6` vs `53.5 msg/s`) nearly unchanged.
