"""
Shared server configuration constants.

Keeping all limits and tunables in one module prevents magic numbers from
drifting between protocols (Protocol A WebSocket, Protocol B SSE) and REST.
"""

from pathlib import Path

# SQLite database file location (created automatically on startup; ignored by Git).
DB_PATH = Path("data") / "chat.db"
SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"

# Input validation rules (Section 6.1 of the team architecture guide).
USERNAME_MIN_LEN = 3
USERNAME_MAX_LEN = 20
PASSWORD_MIN_LEN = 4
MAX_MESSAGE_LEN = 2000
MAX_MSG_ID_LEN = 64

# Protocol A (WebSocket) lifecycle timing.
HELLO_TIMEOUT_SEC = 10.0

# Metrics sliding window (used by Member 4's metrics.py).
STATS_WINDOW_SEC = 5.0
