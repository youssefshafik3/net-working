CREATE TABLE IF NOT EXISTS users (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    username   TEXT NOT NULL UNIQUE COLLATE NOCASE,
    pass_hash  TEXT NOT NULL,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS sessions (
    token      TEXT PRIMARY KEY NOT NULL,
    user_id    INTEGER NOT NULL REFERENCES users(id),
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS groups (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT NOT NULL,
    creator_id INTEGER NOT NULL REFERENCES users(id),
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS group_members (
    group_id INTEGER NOT NULL REFERENCES groups(id),
    user_id  INTEGER NOT NULL REFERENCES users(id),
    PRIMARY KEY (group_id, user_id)
);

CREATE INDEX IF NOT EXISTS idx_group_members_user ON group_members(user_id);

-- =========================================================================
-- MEMBER 1: Messages table
-- =========================================================================
-- design choices: 
-- 1. We chose INT for seq as it gets us up to 2.14 billion messages
-- which is more than enough for our project
-- 2. msg_id is the detector for duplicate messages
-- 3. timestamp ts is in BIGINT to store full date_time
-- 4. the kind of message can only be of type dm or group to know whether
-- it is 1:1 message or in group chat
-- the combination of sender and msg_id should be unique ensuring that 
-- there can never exist two rows with the same msg_id and sender

IF OBJECT_ID('messages', 'U') IS NULL
CREATE TABLE messages (
    seq     INT            IDENTITY(1,1) PRIMARY KEY,
    msg_id  VARCHAR(64)    NOT NULL,
    sender  INT            NOT NULL,
    kind    VARCHAR(10)    NOT NULL CHECK (kind IN ('dm', 'group')),
    target  INT            NOT NULL,
    body    NVARCHAR(2000) NOT NULL,
    ts      BIGINT         NOT NULL,
    UNIQUE (sender, msg_id),
    FOREIGN KEY (sender) REFERENCES users(id)
);
GO