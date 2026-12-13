/**
 * client/js/store.js -- the phone's memory (Member 2: lifecycle and sync).
 *
 * Everything the browser must remember across page reloads and dropped
 * connections lives here, saved in localStorage:
 *
 *   session   token, user_id, username          (who is logged in)
 *   cursor    last_seq                          (newest message the phone HAS)
 *   outbox    messages sent but not yet acked   (resent until acknowledged)
 *   messages  the chat logs, deduplicated and sorted by seq
 *   transport "ws" or "sse"                     (which protocol the user chose)
 *
 * This file contains no network code and touches no DOM. app.js calls it;
 * transports and ui.js never need to know how data is saved.
 *
 * ------------------------------------------------------------------------
 * RULES (contract section 6.6, "Browser rules")
 * ------------------------------------------------------------------------
 *  1. last_seq starts at 0 and NEVER goes down.
 *  2. An ack NEVER moves last_seq. Otherwise a message from someone else with
 *     a smaller seq could be skipped for ever. (confirmSent does not touch it.)
 *  3. The cursor moves only after the messages it covers are saved. A cursor
 *     ahead of the saved messages would make the server skip history the
 *     phone no longer has.
 *  4. A message leaves the outbox only when its ack arrives.
 *  5. A message is shown once: duplicates are ignored by seq, and by
 *     (sender, id).
 *
 * Per-user storage: cursor, outbox and messages are saved per user id. If a
 * second person logs in on the same phone, they never inherit the first
 * person's cursor (which would hide their own history).
 *
 * Why the chat logs are saved here too: the cursor survives a page reload,
 * so the messages it covers must survive as well. Otherwise a reload would
 * show empty chats, and the server would not resend them.
 *
 * ------------------------------------------------------------------------
 * PUBLIC API (what app.js calls)
 * ------------------------------------------------------------------------
 *  Session      getSession, saveSession, clearSession, forgetUser
 *  Transport    getTransport, setTransport
 *  Cursor       getLastSeq, advanceLastSeq
 *  Outbox       getOutbox, addToOutbox, removeFromOutbox, getPending
 *  Chat logs    addMessages, confirmSent, getConversation,
 *               getConversationKeys, conversationKey
 */

const PREFIX = "chat:";
const MAX_CACHED_MESSAGES = 2000;
const TRANSPORTS = ["ws", "sse"];

// --------------------------------------------------------------------------
// Low-level storage: localStorage with an in-memory fallback
// --------------------------------------------------------------------------
// localStorage can be missing (private mode), can throw (disabled by the
// browser), or can be full. In all of those cases the app must keep working
// for the current page, so a failed write is kept in `memory` instead.
// Reads check `memory` first because it always holds the newest value.

const memory = new Map();

function backend() {
  try {
    return globalThis.localStorage ?? null;
  } catch {
    return null;
  }
}

function read(key) {
  if (memory.has(key)) return memory.get(key);
  try {
    return backend()?.getItem(PREFIX + key) ?? null;
  } catch {
    return null;
  }
}

/** Returns true if the value reached real storage, false if only in memory. */
function write(key, value) {
  try {
    const storage = backend();
    if (!storage) throw new Error("no storage");
    storage.setItem(PREFIX + key, value);
    memory.delete(key);
    return true;
  } catch {
    memory.set(key, value);
    return false;
  }
}

function remove(key) {
  memory.delete(key);
  try {
    backend()?.removeItem(PREFIX + key);
  } catch {
    /* nothing to do */
  }
}

function readJson(key, fallback) {
  const raw = read(key);
  if (raw === null) return fallback;
  try {
    return JSON.parse(raw);
  } catch {
    return fallback; // corrupt data must never crash the app
  }
}

const isSeq = (n) => Number.isInteger(n) && n >= 0;

// --------------------------------------------------------------------------
// Session
// --------------------------------------------------------------------------

/** The saved login, or null. */
export function getSession() {
  const token = read("token");
  const userId = Number(read("user_id"));
  const username = read("username");
  if (!token || !Number.isInteger(userId) || userId <= 0 || !username) {
    return null;
  }
  return { token, user_id: userId, username };
}

/** Save a login (the body of a successful POST /api/login). */
export function saveSession({ token, user_id, username }) {
  write("token", String(token));
  write("user_id", String(user_id));
  write("username", String(username));
}

/** Log out. The user's cursor, outbox and chat logs are KEPT, so logging in
 *  again shows the same chats. Use forgetUser() to wipe them. */
export function clearSession() {
  remove("token");
  remove("user_id");
  remove("username");
}

function currentUserId() {
  const id = Number(read("user_id"));
  return Number.isInteger(id) && id > 0 ? id : 0;
}

function userKey(userId, name) {
  return `u${userId}:${name}`;
}

/** Wipe one user's saved cursor, outbox and chat logs (e.g. on a shared
 *  phone). Does not touch the session. */
export function forgetUser(userId) {
  for (const name of ["last_seq", "outbox", "messages"]) {
    remove(userKey(userId, name));
  }
  cursorMemory.delete(userId);
  if (cache && cache.userId === userId) cache = null;
}

// --------------------------------------------------------------------------
// Transport choice
// --------------------------------------------------------------------------

/** "ws" (Protocol A) or "sse" (Protocol B). Defaults to "ws". */
export function getTransport() {
  const saved = read("transport");
  return TRANSPORTS.includes(saved) ? saved : "ws";
}

/** Ignores any value that is not "ws" or "sse". */
export function setTransport(transport) {
  if (TRANSPORTS.includes(transport)) write("transport", transport);
}

// --------------------------------------------------------------------------
// Cursor (last_seq)
// --------------------------------------------------------------------------
// `cursorMemory` holds the newest value this page has seen. It is written to
// storage only while the chat logs are also safely saved (rule 3), so after a
// reload the cursor can be BEHIND the saved messages (harmless: duplicates
// are ignored) but never AHEAD of them (which would lose messages).

const cursorMemory = new Map(); // user id -> number
let messagesSaved = true;       // false while the chat logs could not be saved

function storedCursor(userId) {
  const n = Number(read(userKey(userId, "last_seq")));
  return isSeq(n) ? n : 0;
}

/** The newest message number the phone has. 0 on a brand-new device. */
export function getLastSeq() {
  const userId = currentUserId();
  if (!userId) return 0;
  return Math.max(storedCursor(userId), cursorMemory.get(userId) ?? 0);
}

/**
 * Move the cursor forward to `seq`. Never moves it back; ignores anything
 * that is not a non-negative integer. Returns the cursor after the call.
 *
 * Call it (a) when sync_done arrives, with the larger of up_to and the
 * highest seq applied, and (b) after each live deliver. NEVER call it for
 * an ack (rule 2).
 */
export function advanceLastSeq(seq) {
  const userId = currentUserId();
  if (!userId || !isSeq(seq)) return getLastSeq();

  const current = getLastSeq();
  if (seq <= current) return current;

  cursorMemory.set(userId, seq);
  if (messagesSaved) write(userKey(userId, "last_seq"), String(seq));
  return seq;
}

function flushCursor(userId) {
  const wanted = cursorMemory.get(userId) ?? 0;
  if (wanted > storedCursor(userId)) {
    write(userKey(userId, "last_seq"), String(wanted));
  }
}

// --------------------------------------------------------------------------
// Chat logs
// --------------------------------------------------------------------------
// A message is exactly the `deliver` shape of the contract:
//   { seq, id, sender, sender_name, kind, target, text, ts }
// `text` is stored untouched, so Arabic, quotes, backslashes and line breaks
// come back exactly as typed.

let cache = null; // { userId, all: [...sorted by seq], seqs: Set, keys: Set }

const bySeq = (a, b) => a.seq - b.seq;
const identity = (m) => `${m.sender}:${m.id}`; // ids are unique per sender

function isMessage(m) {
  return (
    m !== null &&
    typeof m === "object" &&
    isSeq(m.seq) &&
    typeof m.id === "string" &&
    m.id !== "" &&
    Number.isInteger(m.sender) &&
    (m.kind === "dm" || m.kind === "group") &&
    Number.isInteger(m.target) &&
    typeof m.text === "string"
  );
}

function pickFields(m) {
  return {
    seq: m.seq,
    id: m.id,
    sender: m.sender,
    sender_name: typeof m.sender_name === "string" ? m.sender_name : "",
    kind: m.kind,
    target: m.target,
    text: m.text,
    ts: Number.isFinite(m.ts) ? m.ts : 0,
  };
}

function loadCache() {
  const userId = currentUserId();
  if (!userId) return null;
  if (cache && cache.userId === userId) return cache;

  const saved = readJson(userKey(userId, "messages"), []);
  const all = (Array.isArray(saved) ? saved : []).filter(isMessage).map(pickFields);
  all.sort(bySeq);
  cache = {
    userId,
    all,
    seqs: new Set(all.map((m) => m.seq)),
    keys: new Set(all.map(identity)),
  };
  return cache;
}

/** Save the whole chat log. If storage is full, drop the oldest half once
 *  and retry; if that fails too, keep working from memory only. */
function persistMessages(c) {
  const name = userKey(c.userId, "messages");
  let ok = write(name, JSON.stringify(c.all));
  if (!ok && c.all.length > 1) {
    dropOldest(c, Math.floor(c.all.length / 2));
    ok = write(name, JSON.stringify(c.all));
  }
  messagesSaved = ok;
  if (ok) flushCursor(c.userId);
}

function dropOldest(c, count) {
  for (const m of c.all.splice(0, count)) {
    c.seqs.delete(m.seq);
    c.keys.delete(identity(m));
  }
}

/**
 * Add messages to the chat logs. Returns ONLY the ones that were new, sorted
 * by seq, so app.js knows exactly what to draw. A message whose seq OR
 * (sender, id) is already known is ignored (rule 5).
 */
export function addMessages(messages) {
  const c = loadCache();
  if (!c) return [];

  const added = [];
  for (const m of messages) {
    if (!isMessage(m)) continue;
    if (c.seqs.has(m.seq) || c.keys.has(identity(m))) continue;
    const stored = pickFields(m);
    c.all.push(stored);
    c.seqs.add(stored.seq);
    c.keys.add(identity(stored));
    added.push(stored);
  }
  if (added.length === 0) return [];

  c.all.sort(bySeq);
  if (c.all.length > MAX_CACHED_MESSAGES) {
    dropOldest(c, c.all.length - MAX_CACHED_MESSAGES);
  }
  persistMessages(c);
  return added.sort(bySeq);
}

/**
 * The key of the chat log a message belongs to:
 *   "dm:<other user's id>"   one-to-one chat (the OTHER person, whichever
 *                            direction the message went)
 *   "group:<group id>"       group chat
 * Group 3 and user 3 are different keys, so the two never mix.
 */
export function conversationKey(message, myId = currentUserId()) {
  if (message.kind === "group") return `group:${message.target}`;
  const other = message.sender === myId ? message.target : message.sender;
  return `dm:${other}`;
}

/** The messages of one chat log, oldest first (sorted by seq). */
export function getConversation(key) {
  const c = loadCache();
  if (!c) return [];
  return c.all.filter((m) => conversationKey(m, c.userId) === key);
}

/** Keys of every chat that has messages, most recently active first. */
export function getConversationKeys() {
  const c = loadCache();
  if (!c) return [];
  const lastSeqOf = new Map();
  for (const m of c.all) lastSeqOf.set(conversationKey(m, c.userId), m.seq);
  return [...lastSeqOf.entries()].sort((a, b) => b[1] - a[1]).map(([k]) => k);
}

// --------------------------------------------------------------------------
// Outbox
// --------------------------------------------------------------------------
// An outbox item is what the phone sends: { id, kind, target, text, ts }.
// It stays here until its ack arrives (rule 4), and is resent with the SAME
// id after every reconnect, so the server can recognise a repeat and store
// it only once.

function isOutboxItem(m) {
  return (
    m !== null &&
    typeof m === "object" &&
    typeof m.id === "string" &&
    m.id !== "" &&
    (m.kind === "dm" || m.kind === "group") &&
    Number.isInteger(m.target) &&
    typeof m.text === "string"
  );
}

/** Unacknowledged messages, in the order they were written. */
export function getOutbox() {
  const userId = currentUserId();
  if (!userId) return [];
  const saved = readJson(userKey(userId, "outbox"), []);
  return (Array.isArray(saved) ? saved : []).filter(isOutboxItem);
}

function saveOutbox(userId, items) {
  write(userKey(userId, "outbox"), JSON.stringify(items));
}

/** Queue a message before sending it. Adding the same id twice is ignored. */
export function addToOutbox({ id, kind, target, text, ts }) {
  const userId = currentUserId();
  const item = { id, kind, target, text, ts };
  if (!userId || !isOutboxItem(item)) return false;

  const items = getOutbox();
  if (items.some((m) => m.id === id)) return false;
  items.push(item);
  saveOutbox(userId, items);
  return true;
}

/** Remove one item. Returns the item that was removed, or null. */
export function removeFromOutbox(id) {
  const userId = currentUserId();
  if (!userId) return null;
  const items = getOutbox();
  const index = items.findIndex((m) => m.id === id);
  if (index === -1) return null;
  const [removed] = items.splice(index, 1);
  saveOutbox(userId, items);
  return removed;
}

/** Pending (not yet acknowledged) messages of one chat, for drawing them as
 *  "sending..." under the confirmed ones. */
export function getPending(key) {
  return getOutbox().filter((m) => `${m.kind === "group" ? "group" : "dm"}:${m.target}` === key);
}

/**
 * The server acknowledged message `id` and gave it number `seq`.
 *
 * Moves it from the outbox into the chat log as a normal message sent by me,
 * and returns that message (or null if `id` was not in the outbox, e.g. a
 * second ack for a resend). It deliberately does NOT move the cursor
 * (rule 2). If the same message already arrived through a replay, the log
 * ignores the duplicate.
 */
export function confirmSent(id, seq) {
  const session = getSession();
  const item = removeFromOutbox(id);
  if (!session || !item || !isSeq(seq)) return null;

  const message = {
    seq,
    id: item.id,
    sender: session.user_id,
    sender_name: session.username,
    kind: item.kind,
    target: item.target,
    text: item.text,
    ts: item.ts,
  };
  addMessages([message]);
  return message;
}
