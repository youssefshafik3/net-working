# =============================================================================
# Shared server configuration constants
# =============================================================================

from pathlib import Path

# SQLite database file location
DB_FILE_PATH = Path("data") / "chat.db"
SCHEMA_FILE_PATH = Path(__file__).resolve().parent / "schema.sql"

# Input validation rules
USERNAME_MIN_LEN = 3
USERNAME_MAX_LEN = 20
PASSWORD_MIN_LEN = 4
MAX_MESSAGE_LEN = 2000
MAX_MSG_ID_LEN = 64

# Protocol A (WebSocket) lifecycle timing
HELLO_TIMEOUT_SEC = 10.0

# Metrics sliding window
STATS_WINDOW_SEC = 5.0
