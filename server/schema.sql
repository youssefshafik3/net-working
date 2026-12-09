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