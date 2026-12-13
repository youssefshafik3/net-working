# CSEN 503 Real-Time Messaging System

A local-network, mobile-friendly real-time messaging web application built with **Python + FastAPI**, **SQLite**, and **Vanilla HTML5 / CSS3 / ES6+ JavaScript** (no frontend framework or build step). Supports dual application-layer protocols (**Protocol A: WebSocket + JSON** and **Protocol B: HTTP + Server-Sent Events**), reliable message delivery with sequence-based replay and deduplication, live server metrics, user authentication with persistent history, and multi-user group chats.

## Repository Structure

```text
net-working/
├── README.md                 # Setup, run steps, and project overview
├── requirements.txt          # Python dependencies (fastapi, uvicorn[standard])
├── data/                     # Runtime SQLite database (data/chat.db, gitignored)
├── server/
│   ├── main.py               # FastAPI app startup, exception handlers, routers, static mount
│   ├── config.py             # Shared constants (DB paths, length rules, token lifetime)
│   ├── models.py             # Pydantic request/response and frame contracts
│   ├── schema.sql            # SQLite tables (users, sessions, groups, group_members, messages)
│   ├── db.py                 # All SQLite queries (parameterized, single-DB-layer rule)
│   ├── auth.py               # PBKDF2-HMAC password hashing and session token verification
│   ├── routes_http.py        # REST endpoints (/api/register, /api/login, /api/users, /api/groups)
│   ├── registry.py           # In-memory active connections and per-connection queues
│   ├── reliability.py        # Deduplication, seq ordering, DB commit-before-ack, replay
│   ├── router.py             # Recipient resolution (1-to-1 DMs and group membership/routing)
│   ├── metrics.py            # Live sliding-window counters and GET /api/stats
│   └── protocols/
│       ├── ws_json.py        # Protocol A (/ws WebSocket JSON adapter)
│       └── sse_http.py       # Protocol B (GET /sse/events, POST /sse/send, POST /sse/ping)
├── client/
│   ├── index.html            # Single-page mobile web client
│   ├── style.css             # Mobile-first responsive styles
│   ├── stats.html            # Live auto-updating server statistics dashboard
│   └── js/                   # Modular ES6 client (app, ui, api, store, transport-ws, transport-sse, stats)
├── tests/                    # Smoke, reliability, account/group, and load test scripts
└── docs/
    ├── contracts.md          # Frozen wire and REST contracts
    ├── design.md             # Architecture & evaluation write-up source
    ├── design.pdf            # 3-page graded technical report
    └── demo-checklist.md     # Pre-demo hotspot and device checklist
```

## **1\. Design Decisions Across the IP Network Stack**

* **Link and Physical Layer (Local Wi-Fi / Mobile Hotspot):** The system runs over a local Wi-Fi router or mobile phone hotspot without needing internet access. The server binds to 0.0.0.0 on port 8000 so nearby phones can reach it directly over the local wireless network.  
* **Network Layer (IPv4 Addressing):** Phones connect directly to the server laptop's private IPv4 address (such as 192.168.x.x or 172.20.10.x). Using direct local IPv4 avoids external DNS lookups, cloud hosting, or router port forwarding.  
* **Transport Layer (TCP and Heartbeats):** All traffic runs over TCP (under HTTP, WebSockets, and Server-Sent Events) so packets arrive reliably and in order. We run Uvicorn with 5-second WebSocket ping intervals and timeouts (--ws-ping-interval 5 \--ws-ping-timeout 5\) so dropped Wi-Fi connections are detected within about 10 seconds.  
* **Application Layer (JSON Over REST, WebSocket, and SSE):** All messages and API requests use plain UTF-8 JSON payloads. Both real-time chat protocols share the same storage, reliability, and routing modules on the server so protocol switching never changes chat behavior.

## **2\. Application-Layer Protocol Implementations**

* **Shared Message Pipeline and Reliability:** Every chat message carries a unique client id, kind (dm or group), target ID, text, and timestamp. Before sending an ack back to the sender, the server saves the message in SQLite (data/chat.db) with a global sequence number (seq) and ignores duplicate retries using UNIQUE(sender, msg\_id). When a phone reconnects, it sends its last\_seq so the server replays only missed messages in exact seq order.  
* **Protocol A — WebSocket \+ JSON (/ws):** Opens one persistent two-way connection per logged-in browser tab. After connecting, the client sends a hello frame with its session token and last\_seq, receives hello\_ok plus missed messages, sends new texts as send frames, gets ack frames on save, and receives live messages as deliver frames.  
* **Protocol B — HTTP \+ Server-Sent Events (/sse/events, /sse/send, /sse/ping):** Splits sending and receiving into standard HTTP requests for networks that block WebSockets. The client opens a long-lived GET /sse/events stream (passing token and last\_seq in the URL) to receive replayed and live deliver events, sends new messages via POST /sse/send with a Bearer token header, and sends periodic POST /sse/ping heartbeats.  
* **HTTP REST API (/api/...):** Handles stateless account and group setup through POST /api/register, POST /api/login, GET /api/users, POST /api/groups, and GET /api/groups, returning consistent JSON error objects on invalid input or unauthorized requests.

## **3\. Additional Functionalities**

* **User Registration, Login, and Persistent Storage:** Users register with a username (3-20 characters) and password (at least 4 characters). Passwords are never saved in plain text; the server generates a random 16-byte salt and hashes each password with PBKDF2-HMAC-SHA256 (200,000 iterations), checking logins with constant-time comparison.  
* **Session Tokens and Multi-Device Persistence:** Logging in creates a random hex session token saved in the SQLite sessions table. Because all users, groups, and messages live in data/chat.db, logging in on a second phone or restarting the Uvicorn server preserves all accounts and full chat history (replayed when last\_seq \= 0).  
* **Authentication Known Limits:** Session tokens travel over unencrypted local HTTP/WS on the LAN, and SSE passes the token in the URL query string because browser EventSource does not support custom Authorization headers.  
* **Group Chat (Minimum 3 Members):** Groups are stored in normalized groups and group\_members tables so each group message is saved once (kind \= group, target \= group\_id) instead of duplicating rows per member. POST /api/groups includes the creator automatically, removes duplicate IDs, enforces at least 3 distinct members, and checks that all member IDs exist.  
* **Group Access Control and Routing:** Before saving any incoming group message, the server checks that the group exists (group\_not\_found) and that the sender belongs to that group (forbidden). Online group members receive live deliver frames immediately, offline members get missed messages on reconnect, and the client isolates group chats from one-to-one chats by keying logs on (kind, target).  
* **Group Chat Known Limits:** Newly added group members can see earlier messages in that group during history replay because membership is checked at query time rather than storing a per-member join sequence number.

## **4\. Performance Metrics and Protocol Comparisons**

* **Live Metrics Tracking (/api/stats and /stats.html):** The server tracks live operational metrics in memory over a sliding window, including active WebSocket and SSE connections, total messages sent and delivered, delivery latency percentiles (p50 and p95 from server receive to queue push), message throughput per second, and reconnect or duplicate counts.  
* **Latency and Throughput Comparison (Protocol A vs. Protocol B):** Protocol A (WebSocket) reuses one open socket and sends compact JSON frames without per-message HTTP headers, resulting in lower median and tail latency (typically a few milliseconds on LAN) and higher throughput. Protocol B (HTTP \+ SSE) sends a full HTTP POST request with headers for every message, adding extra request-parsing overhead per send.  
* **Reconnect Behavior and Reliability Comparison:** WebSocket detects disconnected phones within roughly 10 seconds using 5-second ping/pong frames, while SSE relies on client EventSource auto-reconnect and POST /sse/ping heartbeats. Under Wi-Fi drops, retries, and server restarts, both protocols achieve zero lost messages and zero duplicate messages on screen because both rely on SQLite sequence numbers and UNIQUE(sender, msg\_id) deduplication.