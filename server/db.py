
from typing import Optional
from dataclasses import dataclass
import sqlite3
from pathlib import Path
from server.config import DB_FILE_PATH, SCHEMA_FILE_PATH
from contextlib import closing


@dataclass(frozen=True)
class StoredMessage:
    """Internal representation of a persisted message row (uses JSON field names)."""
    seq: int
    id: str          # Stored as `msg_id` in SQLite
    sender: int
    sender_name: str
    kind: str        # "dm" or "group"
    target: int
    text: str        # Stored as `body` in SQLite
    ts: int

@dataclass(frozen=True)
class InsertMessageResult:
    """Result of inserting a message into SQLite."""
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
    conn: Optional[sqlite3.Connection] = None,
) -> InsertMessageResult:
    if conn is None:
            with closing(connect()) as db:
                return insert_message(
                msg_id=msg_id,
                sender=sender,
                kind=kind,
                target=target,
                text=text,
                ts=ts,
                conn=db,
            )
    db = conn
    try:
        cursor = db.execute(
            """
            INSERT INTO messages (msg_id, sender, kind, target, body, ts)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (msg_id, sender, kind, target, text, ts),
        )
        db.commit()
        return InsertMessageResult(is_new=True, seq=int(cursor.lastrowid))
    except sqlite3.IntegrityError:
        db.rollback()
        # Verify the IntegrityError came from UNIQUE (sender, msg_id) rather
        # than a foreign key or CHECK constraint violation.
        row = db.execute(
            "SELECT seq FROM messages WHERE sender = ? AND msg_id = ?",
            (sender, msg_id),
        ).fetchone()
        if row is not None:
            return InsertMessageResult(is_new=False, seq=int(row["seq"]))
        raise

# =============================================================================
# MEMBER 3: functions for users, sessions, groups, group_members
# =============================================================================

# --- Connection & initialization ---

def connect():
    con = sqlite3.connect(DB_FILE_PATH)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    return con

def init_db():
    DB_FILE_PATH.parent.mkdir(parents=True, exist_ok=True)
    with closing(connect()) as con:
        with open(SCHEMA_FILE_PATH, 'r',encoding="utf-8") as file:
            sql_script = file.read()
        cur = con.cursor()
        cur.executescript(sql_script)
        con.commit()


# --- Users ---

CREATE_USER_QUERY = "INSERT INTO users (username, pass_hash) VALUES (?, ?);"
USER_EXISTENCE_QUERY = "SELECT 1 FROM users U WHERE U.id = (?);"
GET_USER_ID_QUERY = "SELECT U.id FROM users U WHERE U.username = (?);"
GET_USER_INFO_QUERY = "SELECT U.id, U.username, U.pass_hash FROM users U WHERE U.username = (?);"
GET_USERS_QUERY = "SELECT U.id, U.username FROM users U;"

def create_user(username_var, password_var):
    try:
        with closing(connect()) as con:
            cur = con.cursor()
            cur.execute(CREATE_USER_QUERY,[username_var,password_var])
            con.commit()
            user_id = cur.lastrowid
        return user_id
    except sqlite3.IntegrityError:
        return None

def is_registered_user(user_id):
    with closing(connect()) as con:
        cur = con.cursor()
        user_reg = cur.execute(USER_EXISTENCE_QUERY,[user_id]).fetchone()
    return True if user_reg is not None else False

def get_user_id(username):
    with closing(connect()) as con:
        cur = con.cursor()
        user_id = cur.execute(GET_USER_ID_QUERY,[username]).fetchone()
    return user_id["id"] if user_id is not None else None

def get_user_info(username):
    with closing(connect()) as con:
        cur = con.cursor()
        user_info = cur.execute(GET_USER_INFO_QUERY,[username]).fetchone()
    return dict(user_info) if user_info is not None else None

def list_users():
    with closing(connect()) as con:
        cur = con.cursor()
        users = cur.execute(GET_USERS_QUERY).fetchall()
    user_non_secret_info = [dict(row) for row in users]
    return user_non_secret_info


# --- Sessions ---

CREATE_SESSION_QUERY = "INSERT INTO sessions (token, user_id) VALUES (?, ?);"
LOOKUP_USER_QUERY = "SELECT U.id, U.username, S.created_at FROM users U JOIN sessions S ON U.id = S.user_id WHERE S.token = (?);"
DELETE_SESSION_QUERY = "DELETE FROM sessions WHERE token = (?);"

def create_session(token_var, user_id_var):
    with closing(connect()) as con:
        cur = con.cursor()
        cur.execute(CREATE_SESSION_QUERY,[token_var,user_id_var])
        con.commit()

def lookup_user(token_var):
    with closing(connect()) as con:
        cur = con.cursor()
        user_id = cur.execute(LOOKUP_USER_QUERY,[token_var]).fetchone()
    return dict(user_id) if user_id is not None else None

def delete_session(token):
    with closing(connect()) as con:
        cur = con.cursor()
        cur.execute(DELETE_SESSION_QUERY,[token])
        con.commit()


# --- Groups ---

CREATE_GROUP_QUERY = "INSERT INTO groups (name, creator_id) VALUES (?, ?);"
SHOW_GROUPS_QUERY = "SELECT g.id, g.name, gm.user_id FROM groups g JOIN group_members gm ON g.id = gm.group_id WHERE g.id IN (SELECT group_id FROM group_members WHERE user_id = (?));"
GET_GROUP_QUERY = "SELECT id, name FROM groups WHERE id = (?);"

def create_group(group_name_var, creator_id_var, member_id_list):
    modified_list = set(member_id_list)
    if creator_id_var not in modified_list:
        modified_list.add(creator_id_var)
    modified_list = list(modified_list)
    with closing(connect()) as con:
        try:
            cur = con.cursor()
            cur.execute(CREATE_GROUP_QUERY,[group_name_var, creator_id_var])
            group_id = cur.lastrowid
            for member_id in modified_list:
                cur.execute(ADD_GROUP_MEMBER_QUERY,[group_id,member_id])
            con.commit()
            return {
                "group_id" : group_id,
                "member_ids" : modified_list
            }
        except sqlite3.IntegrityError:
            con.rollback()
            return None

def show_groups(user_id_var):
    with closing(connect()) as con:
        cur = con.cursor()
        group_list = cur.execute(SHOW_GROUPS_QUERY,[user_id_var]).fetchall()
    groups = {}
    for group_id, group_name, member_id in group_list:
        if group_id not in groups:
            groups[group_id] = {
                "id": group_id,
                "name": group_name,
                "member_ids": []
            }
        groups[group_id]["member_ids"].append(member_id)
    return list(groups.values())

def get_group(group_id):
    with closing(connect()) as con:
        cur = con.cursor()
        group = cur.execute(GET_GROUP_QUERY,[group_id]).fetchone()
    return dict (group) if group is not None else None


# --- Group members ---

ADD_GROUP_MEMBER_QUERY = "INSERT INTO group_members (group_id,user_id) VALUES (?, ?);"
GROUP_MEMBERSHIP_QUERY = "SELECT 1 FROM group_members WHERE user_id = (?) AND group_id = (?);"
GET_GROUP_MEMBERS_QUERY = "SELECT user_id FROM group_members WHERE group_id = (?);"

def is_group_member(user_id, group_id):
    with closing(connect()) as con:
        cur = con.cursor()
        group_membership = cur.execute(GROUP_MEMBERSHIP_QUERY,[user_id,group_id]).fetchone()
    if (group_membership):
        return True
    else:
        return False

def get_group_members(group_id):
    with closing(connect()) as con:
        cur = con.cursor()
        group_members = cur.execute(GET_GROUP_MEMBERS_QUERY,[group_id]).fetchall()
    member_ids = [row["user_id"] for row in group_members]
    return member_ids
# member 2
_MESSAGES_AFTER_SQL = """
SELECT m.seq        AS seq,
       m.msg_id     AS id,
       m.sender     AS sender,
       u.username   AS sender_name,
       m.kind       AS kind,
       m.target     AS target,
       m.body       AS text,
       m.ts         AS ts
FROM messages AS m
JOIN users    AS u ON u.id = m.sender
WHERE m.seq > ?
  AND (
        (m.kind = 'dm' AND (m.sender = ? OR m.target = ?))
     OR (m.kind = 'group' AND m.target IN (
            SELECT group_id FROM group_members WHERE user_id = ?))
      )
ORDER BY m.seq ASC
"""


def messages_after(user_id: int, seq: int) -> list:
    cur = get_conn().execute(
        _MESSAGES_AFTER_SQL, (seq, user_id, user_id, user_id)
    )
    columns = [description[0] for description in cur.description]
    return [dict(zip(columns, row)) for row in cur.fetchall()]