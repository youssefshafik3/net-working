# =============================================================================
# Shared server configuration constants
# =============================================================================

from pathlib import Path

# SQLite database file location
DB_FILE_PATH = Path("data") / "chat.db"
SCHEMA_FILE_PATH = Path(__file__).resolve().parent / "schema.sql"

# Input validation rules
MIN_USERNAME_LENGTH = 3
MAX_USERNAME_LENGTH = 20
MIN_PASS_LENGTH = 4
MAX_PASS_LENGTH = 128        
TOKEN_LIFETIME = 86400
MAX_MESSAGE_LEN = 2000
MAX_MSG_ID_LEN = 64

# Protocol A (WebSocket) lifecycle timing
HELLO_TIMEOUT_SEC = 10.0

# Metrics sliding window
STATS_WINDOW_SEC = 5.0
