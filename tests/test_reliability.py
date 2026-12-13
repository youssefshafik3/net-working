"""
tests/test_reliability.py -- database-level reliability tests (Member 2).

Run from the repository root:   python -m pytest tests/test_reliability.py -v

What this proves, without phones or a running server (rubric items):
  * NO DUPLICATION : the same (sender, id) is stored once; a resend returns
                     the ORIGINAL seq (UNIQUE (sender, msg_id)).
  * NO LOSS        : replay after any cursor returns every missed message,
                     with no gaps, even when a replay is cut short.
  * SYNC           : messages_after(user, last_seq) returns exactly what the
                     phone missed, oldest first.
  * NO LEAKAGE     : a message is visible only to the people it was addressed
                     to; group and one-to-one chats never mix.
  * PERSISTENCE    : data survives a server restart (init_db on an existing
                     file keeps everything).
  * ENCAPSULATION  : text comes back exactly as stored.
  * TOKENS         : a real login token is accepted by user_for_token (the
                     function sync.py calls), unknown/expired ones are not.

Each test gets its own fresh database file in a temporary folder, so tests
never affect each other or data/chat.db.

ADAPTER: the only code tied to teammates' function names is the block marked
ADAPTER below (db.insert_message, db.create_user, db.create_group,
db.init_db, db.messages_after, auth.create_token, auth.user_for_token).
"""

import sqlite3

import pytest

from server import auth, db

TS = 1765100000000


# --------------------------------------------------------------------------
# ADAPTER
# --------------------------------------------------------------------------

def send(sender, msg_id, kind, target, text="hello"):
    """Store one message the way reliability.py does. Returns (is_new, seq)."""
    result = db.insert_message(
        msg_id=msg_id, sender=sender, kind=kind,
        target=target, text=text, ts=TS)
    return result.is_new, result.seq


def history(user_id, after=0):
    return db.messages_after(user_id, after)


def add_user(name):
    return db.create_user(name, "test-hash")


def add_group(name, creator_id, member_ids):
    return db.create_group(name, creator_id, member_ids)["group_id"]


def seqs(rows):
    return [row["seq"] for row in rows]


def texts(rows):
    return [row["text"] for row in rows]


# --------------------------------------------------------------------------
# Fixtures
# --------------------------------------------------------------------------

@pytest.fixture
def database(tmp_path, monkeypatch):
    """A fresh database file in a temp folder, created by the real init_db().

    restart() runs init_db() again on the SAME file, which is exactly what
    starting the server a second time does.
    """
    monkeypatch.setattr(db, "DB_FILE_PATH", tmp_path / "chat.db")
    db.init_db()

    class Controller:
        def restart(self):
            db.init_db()

    return Controller()


@pytest.fixture
def people(database):
    """Four users; ids come back in a dict, e.g. people["sara"]."""
    return {name: add_user(name) for name in ("omar", "sara", "lina", "adam")}


# --------------------------------------------------------------------------
# No duplication
# --------------------------------------------------------------------------

def test_new_message_is_stored_and_gets_a_seq(people):
    is_new, seq = send(people["sara"], "a" * 32, "dm", people["omar"])
    assert is_new is True
    assert seq >= 1


def test_seq_strictly_increases(people):
    results = [send(people["sara"], f"id{n}", "dm", people["omar"])
               for n in range(20)]
    assigned = [seq for _, seq in results]
    assert assigned == sorted(assigned)
    assert len(set(assigned)) == 20


def test_resend_is_not_stored_twice_and_returns_original_seq(people):
    first = send(people["sara"], "same-id", "dm", people["omar"], "one")
    # other traffic happens in between, so a new seq would be different
    send(people["lina"], "other", "dm", people["omar"])
    again = send(people["sara"], "same-id", "dm", people["omar"], "one")

    assert first[0] is True
    assert again == (False, first[1])             # not new, SAME seq
    assert len(history(people["omar"])) == 2      # sara's one + lina's one


def test_same_msg_id_from_different_senders_are_both_kept(people):
    """The uniqueness is per sender: two browsers may (very rarely) create the
    same random id, and neither message may be dropped."""
    a = send(people["sara"], "clash", "dm", people["omar"], "from sara")
    b = send(people["lina"], "clash", "dm", people["omar"], "from lina")
    assert a[0] is True and b[0] is True
    assert sorted(texts(history(people["omar"]))) == ["from lina", "from sara"]


def test_repeated_resends_never_create_duplicates(people):
    for _ in range(10):
        send(people["sara"], "spam", "dm", people["omar"])
    assert len(history(people["omar"])) == 1


def test_message_from_an_unknown_sender_is_refused_and_not_stored(people):
    """The messages table has a foreign key on sender. This is why fake
    users (e.g. dev tokens with invented ids) must never reach the send
    path: the insert raises instead of silently storing."""
    with pytest.raises(sqlite3.IntegrityError):
        send(9999, "ghost", "dm", people["omar"], "from nobody")
    assert history(people["omar"]) == []


# --------------------------------------------------------------------------
# Sync / replay and no loss
# --------------------------------------------------------------------------

def test_replay_returns_only_messages_after_the_cursor(people):
    for n in range(1, 6):
        send(people["sara"], f"m{n}", "dm", people["omar"], str(n))

    everything = history(people["omar"], 0)
    cursor = everything[2]["seq"]                 # phone already has first 3
    missed = history(people["omar"], cursor)

    assert texts(missed) == ["4", "5"]
    assert all(seq > cursor for seq in seqs(missed))


def test_replay_is_ordered_oldest_first(people):
    send(people["sara"], "x1", "dm", people["omar"])
    send(people["lina"], "x2", "dm", people["omar"])
    send(people["sara"], "x3", "dm", people["omar"])
    assert seqs(history(people["omar"])) == sorted(seqs(history(people["omar"])))


def test_cursor_at_the_latest_message_returns_nothing(people):
    send(people["sara"], "only", "dm", people["omar"])
    latest = history(people["omar"])[-1]["seq"]
    assert history(people["omar"], latest) == []


def test_offline_phone_gets_every_missed_message_exactly_once(people):
    """Rubric scenario: B offline, A sends numbered messages, B returns."""
    send(people["sara"], "seen", "dm", people["omar"], "0")
    omar_cursor = history(people["omar"])[-1]["seq"]   # omar saw message 0

    for n in range(1, 4):                              # omar is offline now
        send(people["sara"], f"off{n}", "dm", people["omar"], str(n))

    missed = history(people["omar"], omar_cursor)
    assert texts(missed) == ["1", "2", "3"]            # no gap, no repeat


def test_interrupted_replay_loses_nothing(people):
    """The connection dies in the middle of a replay several times. The
    cursor only advances over messages that were really received, so each
    reconnect continues exactly where the last one stopped."""
    for n in range(1, 31):
        sender = people["sara"] if n % 2 else people["lina"]
        send(sender, f"n{n}", "dm", people["omar"], str(n))

    received, cursor = [], 0
    for _ in range(50):                                # many reconnects
        batch = history(people["omar"], cursor)[:4]    # only 4 get through
        if not batch:
            break
        received.extend(batch)
        cursor = batch[-1]["seq"]

    assert texts(received) == [str(n) for n in range(1, 31)]   # no loss
    assert len(set(seqs(received))) == len(received)           # no repeats


def test_new_messages_after_a_replay_are_picked_up_next_time(people):
    send(people["sara"], "a", "dm", people["omar"], "a")
    cursor = history(people["omar"])[-1]["seq"]
    send(people["sara"], "b", "dm", people["omar"], "b")
    assert texts(history(people["omar"], cursor)) == ["b"]


# --------------------------------------------------------------------------
# History on a second device (cursor 0)
# --------------------------------------------------------------------------

def test_cursor_zero_returns_full_history_in_both_directions(people):
    send(people["omar"], "o1", "dm", people["sara"], "omar to sara")
    send(people["sara"], "s1", "dm", people["omar"], "sara to omar")

    rows = history(people["omar"], 0)
    assert texts(rows) == ["omar to sara", "sara to omar"]   # sent AND received


def test_rows_carry_the_deliver_field_names(people):
    send(people["sara"], "idx", "dm", people["omar"], "hi")
    row = history(people["omar"])[0]
    assert set(row) == {"seq", "id", "sender", "sender_name",
                        "kind", "target", "text", "ts"}
    assert row["id"] == "idx"
    assert row["sender"] == people["sara"]
    assert row["sender_name"] == "sara"
    assert row["kind"] == "dm"
    assert row["target"] == people["omar"]
    assert row["ts"] == TS


# --------------------------------------------------------------------------
# No leakage between conversations
# --------------------------------------------------------------------------

def test_third_person_never_sees_a_dm(people):
    send(people["sara"], "private", "dm", people["omar"], "secret")
    assert history(people["lina"]) == []
    assert history(people["adam"]) == []


def test_both_participants_see_the_dm(people):
    send(people["sara"], "p", "dm", people["omar"], "x")
    assert len(history(people["sara"])) == 1
    assert len(history(people["omar"])) == 1


def test_group_message_reaches_members_only(people):
    gid = add_group("study", people["sara"],
                    [people["sara"], people["omar"], people["lina"]])
    send(people["sara"], "g1", "group", gid, "hello group")

    for member in ("sara", "omar", "lina"):
        assert texts(history(people[member])) == ["hello group"]
    assert history(people["adam"]) == []               # not a member


def test_group_id_equal_to_a_user_id_is_not_confused_with_a_dm(people):
    """target is a user id for dm and a group id for group. The two number
    spaces overlap, so the query must also check `kind`.

    Here group 1 and user 1 (omar) share the number 1: omar is NOT a member
    of group 1 and must not see its messages."""
    assert people["omar"] == 1
    gid = add_group("g", people["sara"], [people["sara"], people["lina"]])
    assert gid == 1
    send(people["sara"], "gm", "group", gid, "group only")
    send(people["sara"], "dmmsg", "dm", people["omar"], "dm to omar")

    assert texts(history(people["omar"])) == ["dm to omar"]


def test_group_messages_do_not_appear_in_one_to_one_logs(people):
    gid = add_group("g", people["sara"], [people["sara"], people["omar"]])
    send(people["sara"], "g", "group", gid, "in group")
    send(people["sara"], "d", "dm", people["omar"], "in dm")

    rows = history(people["omar"])
    by_kind = {row["kind"]: row for row in rows}
    assert by_kind["group"]["target"] == gid           # kept separate by kind
    assert by_kind["dm"]["target"] == people["omar"]
    assert len(rows) == 2


def test_offline_group_member_gets_each_group_message_once(people):
    """Rubric group check 2."""
    gid = add_group("g", people["sara"],
                    [people["sara"], people["omar"], people["lina"]])
    send(people["sara"], "g0", "group", gid, "0")
    lina_cursor = history(people["lina"])[-1]["seq"]   # lina saw message 0

    for n in range(1, 4):                              # lina goes offline
        send(people["omar"], f"g{n}", "group", gid, str(n))

    assert texts(history(people["lina"], lina_cursor)) == ["1", "2", "3"]


# --------------------------------------------------------------------------
# Encapsulation
# --------------------------------------------------------------------------

def test_text_comes_back_exactly_as_stored(people):
    tricky = 'مرحبا "quotes" {braces} | pipe \\ back\\slash \\n \\t\nline 2\n\nline 4'
    send(people["sara"], "t", "dm", people["omar"], tricky)
    assert history(people["omar"])[0]["text"] == tricky


def test_special_text_cannot_alter_the_query(people):
    """Placeholders, not string joining: hostile text is just text."""
    nasty = "x'); DROP TABLE messages; --"
    send(people["sara"], "inj", "dm", people["omar"], nasty)
    assert texts(history(people["omar"])) == [nasty]


# --------------------------------------------------------------------------
# Persistence
# --------------------------------------------------------------------------

def test_nothing_is_lost_when_the_server_restarts(database, people):
    send(people["sara"], "keep1", "dm", people["omar"], "one")
    send(people["sara"], "keep2", "dm", people["omar"], "two")
    before = history(people["omar"])

    database.restart()                                 # init_db() on same file

    assert history(people["omar"]) == before


def test_duplicate_is_still_rejected_after_a_restart(database, people):
    first = send(people["sara"], "persist", "dm", people["omar"], "x")
    database.restart()
    again = send(people["sara"], "persist", "dm", people["omar"], "x")

    assert again == (False, first[1])
    assert len(history(people["omar"])) == 1


def test_seq_keeps_counting_after_a_restart(database, people):
    _, before = send(people["sara"], "r1", "dm", people["omar"])
    database.restart()
    _, after = send(people["sara"], "r2", "dm", people["omar"])
    assert after > before                              # never reused


# --------------------------------------------------------------------------
# Token lookup used by sync.py (both protocols)
# --------------------------------------------------------------------------

def test_real_login_token_is_accepted(people):
    token = auth.create_token(people["sara"])
    assert auth.user_for_token(token) == {"id": people["sara"],
                                          "username": "sara"}


def test_unknown_empty_and_dev_tokens_are_rejected(people):
    for bad in ("nope", "", "   ", "dev:sara"):
        assert auth.user_for_token(bad) is None


def test_expired_token_is_rejected_and_deleted(people, monkeypatch):
    token = auth.create_token(people["sara"])
    monkeypatch.setattr(auth, "TOKEN_LIFETIME", -1)    # everything is expired
    assert auth.user_for_token(token) is None
    monkeypatch.setattr(auth, "TOKEN_LIFETIME", 86400)
    assert auth.user_for_token(token) is None          # session was deleted
