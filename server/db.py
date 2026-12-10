
from typing import Optional
from dataclasses import dataclass


@dataclass(frozen=True)
class StoredMessage:
    """Internal representation of a persisted message row (uses JSON field names)."""
    seq: int
    id: str          # Stored as `msg_id` in SQL Server
    sender: int
    sender_name: str
    kind: str        # "dm" or "group"
    target: int
    text: str        # Stored as `body` in SQL Server
    ts: int

@dataclass(frozen=True)
class InsertMessageResult:
    """Result of inserting a message into SQL Server."""
    is_new: bool     # True if newly inserted; False if duplicate (sender, msg_id)
    seq: int         # Global server-assigned sequence number (new or existing)


# =============================================================================
# MEMBER 1: Messages insert with UNIQUE (sender, msg_id) deduplication
# =============================================================================
# notes: 
# the * forces passing the keywords to get rid of accidents of swapping the items by position

def insert_message(
    *,
    msg_id: str,
    sender: int,
    kind: str,
    target: int,
    text: str,
    ts: int,
    conn: Optional[pyodbc.Connection] = None,
) -> InsertMessageResult:
        db = conn or get_conn()
        cursor = db.cursor()
        try:
            cursor.execute(
                """
                INSERT INTO messages (msg_id, sender, kind, target, body, ts)
                OUTPUT INSERTED.seq
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (msg_id, sender, kind, target, text, ts),
            )
            seq = int(cursor.fetchone()[0])
            db.commit()
            return InsertMessageResult(is_new=True, seq=seq)
        except pyodbc.IntegrityError:
            db.rollback()
            # Verify the IntegrityError came from UNIQUE (sender, msg_id) rather
            # than a foreign key or CHECK constraint violation.
            cursor.execute(
                "SELECT seq FROM messages WHERE sender = ? AND msg_id = ?",
                (sender, msg_id),
            )
            row = cursor.fetchone()
            if row is not None:
                return InsertMessageResult(is_new=False, seq=int(row[0]))
            raise
        finally:
            cursor.close()

    