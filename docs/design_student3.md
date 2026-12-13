## Additional Features (Member 3)

### 1. User Registration, Authentication, and Persistent Storage
* **What it does:** Allows users to create accounts (`POST /api/register`), log in with credentials (`POST /api/login`), and access full message history across multiple devices and server restarts (`last_seq = 0` replay).
* **Main design decisions:**
  * Passwords are never stored or logged in plain text; `auth.py` generates a 16-byte cryptographically random salt (`secrets.token_bytes`) per user and computes a 200,000-iteration PBKDF2-HMAC-SHA256 digest stored in SQLite (`users.pass_hash`), verified in constant time via `secrets.compare_digest`.
  * Successful logins issue a 32-character hex session token (`secrets.token_hex(16)`) persisted in `sessions` with an expiration check (`TOKEN_LIFETIME`), passed via `Authorization: Bearer <token>` on REST routes, `hello` frames on WebSocket, and URL query parameters on SSE.
  * Messages are committed to `data/chat.db` with `UNIQUE (sender, msg_id)` before sending `ack`, guaranteeing zero data loss on Uvicorn restart.
* **Known limits:** Session tokens travel unencrypted over local Wi-Fi HTTP/WS (and in the SSE URL query string because browser `EventSource` cannot set custom headers), which is acceptable for a closed LAN demo.

### 2. Group Chat
* **What it does:** Enables multi-user group conversations (`POST /api/groups`, `GET /api/groups`) with at least three members, live delivery to all online members, and gap-free replay for offline members without mixing messages into one-to-one chat logs.
* **Main design decisions:**
  * Normalized `groups` and `group_members(group_id, user_id)` tables store each group message once (`kind = "group"`, `target = group_id`) rather than duplicating message rows per recipient.
  * `POST /api/groups` automatically includes the creator, deduplicates member IDs, enforces a minimum of 3 distinct members (`400 invalid_input`), and verifies all user IDs exist (`404 user_not_found`).
  * In the send pipeline, `router.validate_group_send` checks group existence (`group_not_found`) and sender membership (`forbidden`) before persisting, and `router.route_group_message` synchronously queues `deliver` frames for all online group members.
  * The frontend keys conversation logs by `(kind, target)` (`group:<id>` vs. `dm:<id>`) so group traffic never leaks into direct chats.
* **Known limits:** Newly added group members receive historical messages from that group upon replay because membership is evaluated at query time rather than tracking per-member join sequence numbers.