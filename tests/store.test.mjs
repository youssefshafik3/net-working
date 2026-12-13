/**
 * tests/store.test.mjs -- tests for client/js/store.js (Member 2).
 *
 * Run from the repository root (Node 18 or newer, nothing to install):
 *     node --test tests/store.test.mjs
 *
 * store.js only needs `localStorage`, so these tests give Node a fake one.
 * Each test imports a FRESH copy of store.js (the ?n=... suffix), which is
 * exactly what a page reload does: module variables are lost, only the saved
 * localStorage data remains.
 */

import test from "node:test";
import assert from "node:assert/strict";
import { pathToFileURL } from "node:url";
import path from "node:path";

const STORE_URL = pathToFileURL(
  path.resolve(import.meta.dirname, "../client/js/store.js")
).href;

let counter = 0;

/** A fake localStorage. `failWhen(key)` makes setItem throw (storage full). */
function makeStorage() {
  const data = new Map();
  const storage = {
    data,
    failWhen: null,
    getItem: (k) => (data.has(k) ? data.get(k) : null),
    setItem(k, v) {
      if (storage.failWhen && storage.failWhen(k)) throw new Error("QuotaExceeded");
      data.set(k, String(v));
    },
    removeItem: (k) => data.delete(k),
  };
  return storage;
}

/** Load a fresh store.js (like a page reload) on top of `storage`. */
async function load(storage) {
  globalThis.localStorage = storage;
  return import(`${STORE_URL}?n=${counter++}`);
}

const msg = (seq, over = {}) => ({
  seq, id: `id${seq}`, sender: 2, sender_name: "sara",
  kind: "dm", target: 1, text: `m${seq}`, ts: 1765100000000, ...over,
});

async function loggedIn(storage = makeStorage(), user = { token: "t", user_id: 1, username: "omar" }) {
  const store = await load(storage);
  store.saveSession(user);
  return { store, storage };
}

// ---------------------------------------------------------------- session

test("session round-trips and clearSession logs out", async () => {
  const store = await load(makeStorage());
  assert.equal(store.getSession(), null);
  store.saveSession({ token: "abc", user_id: 3, username: "omar" });
  assert.deepEqual(store.getSession(), { token: "abc", user_id: 3, username: "omar" });
  store.clearSession();
  assert.equal(store.getSession(), null);
});

test("session survives a reload", async () => {
  const { storage } = await loggedIn();
  const reloaded = await load(storage);
  assert.equal(reloaded.getSession().username, "omar");
});

test("transport defaults to ws and ignores invalid values", async () => {
  const store = await load(makeStorage());
  assert.equal(store.getTransport(), "ws");
  store.setTransport("sse");
  assert.equal(store.getTransport(), "sse");
  store.setTransport("carrier-pigeon");
  assert.equal(store.getTransport(), "sse");
});

// ----------------------------------------------------------------- cursor

test("cursor starts at 0, also when nobody is logged in", async () => {
  const store = await load(makeStorage());
  assert.equal(store.getLastSeq(), 0);
  const { store: s2 } = await loggedIn();
  assert.equal(s2.getLastSeq(), 0);
});

test("cursor only moves forward and ignores invalid values", async () => {
  const { store } = await loggedIn();
  assert.equal(store.advanceLastSeq(10), 10);
  assert.equal(store.advanceLastSeq(4), 10);     // never back
  assert.equal(store.advanceLastSeq(-1), 10);
  assert.equal(store.advanceLastSeq(2.5), 10);
  assert.equal(store.advanceLastSeq("99"), 10);
  assert.equal(store.advanceLastSeq(NaN), 10);
  assert.equal(store.getLastSeq(), 10);
});

test("cursor survives a reload", async () => {
  const { store, storage } = await loggedIn();
  store.addMessages([msg(10)]);
  store.advanceLastSeq(10);
  const reloaded = await load(storage);
  assert.equal(reloaded.getLastSeq(), 10);
});

test("cursors are separate per user", async () => {
  const storage = makeStorage();
  const { store } = await loggedIn(storage);
  store.addMessages([msg(10)]);
  store.advanceLastSeq(10);

  store.saveSession({ token: "t2", user_id: 2, username: "sara" });
  assert.equal(store.getLastSeq(), 0);           // sara starts fresh
  store.saveSession({ token: "t", user_id: 1, username: "omar" });
  assert.equal(store.getLastSeq(), 10);          // omar's is still there
});

test("cursor is never persisted ahead of messages that could not be saved", async () => {
  const storage = makeStorage();
  const { store } = await loggedIn(storage);
  storage.failWhen = (k) => k.endsWith(":messages");   // storage "full" for logs

  store.addMessages([msg(5)]);
  store.advanceLastSeq(5);
  assert.equal(store.getLastSeq(), 5);                 // this page knows it

  const reloaded = await load(storage);                // ...but after a reload
  assert.equal(reloaded.getLastSeq(), 0);              // it asks for it again
});

test("cursor is flushed once the messages can be saved again", async () => {
  const storage = makeStorage();
  const { store } = await loggedIn(storage);
  storage.failWhen = (k) => k.endsWith(":messages");
  store.addMessages([msg(5)]);
  store.advanceLastSeq(5);

  storage.failWhen = null;                             // space is back
  store.addMessages([msg(6)]);
  const reloaded = await load(storage);
  assert.equal(reloaded.getLastSeq(), 5);              // flushed with the save
  assert.equal(reloaded.getConversation("dm:2").length, 2);
});

// ------------------------------------------------------------- chat logs

test("addMessages returns only new messages, sorted by seq", async () => {
  const { store } = await loggedIn();
  const added = store.addMessages([msg(3), msg(1), msg(2)]);
  assert.deepEqual(added.map((m) => m.seq), [1, 2, 3]);
  assert.deepEqual(store.addMessages([msg(2), msg(4)]).map((m) => m.seq), [4]);
});

test("a message with a known seq or known (sender, id) is ignored", async () => {
  const { store } = await loggedIn();
  store.addMessages([msg(1)]);
  assert.equal(store.addMessages([msg(1)]).length, 0);                     // same seq
  assert.equal(store.addMessages([msg(9, { id: "id1" })]).length, 0);      // same sender+id
  assert.equal(store.getConversation("dm:2").length, 1);
});

test("same id from a different sender is a different message", async () => {
  const { store } = await loggedIn();
  store.addMessages([msg(1, { id: "clash", sender: 2 })]);
  const added = store.addMessages([msg(2, { id: "clash", sender: 3 })]);
  assert.equal(added.length, 1);
});

test("invalid messages are skipped without throwing", async () => {
  const { store } = await loggedIn();
  const added = store.addMessages([
    null, "x", {}, msg(1, { kind: "broadcast" }), msg(2, { text: 5 }),
    { ...msg(3), seq: -1 }, msg(4),
  ]);
  assert.deepEqual(added.map((m) => m.seq), [4]);
});

test("each chat is separate; group 1 and user 1 never mix", async () => {
  const { store } = await loggedIn();                  // I am user 1
  store.addMessages([
    msg(1, { sender: 2, target: 1 }),                  // dm from 2 to me
    msg(2, { sender: 1, target: 2 }),                  // dm from me to 2
    msg(3, { sender: 3, target: 1 }),                  // dm from 3
    msg(4, { sender: 2, kind: "group", target: 1 }),   // group number 1
  ]);
  assert.deepEqual(store.getConversation("dm:2").map((m) => m.seq), [1, 2]);
  assert.deepEqual(store.getConversation("dm:3").map((m) => m.seq), [3]);
  assert.deepEqual(store.getConversation("group:1").map((m) => m.seq), [4]);
  assert.deepEqual(store.getConversation("dm:1"), []);
});

test("conversation keys are listed most recently active first", async () => {
  const { store } = await loggedIn();
  store.addMessages([
    msg(1, { sender: 2 }), msg(2, { sender: 3 }), msg(3, { sender: 2 }),
  ]);
  assert.deepEqual(store.getConversationKeys(), ["dm:2", "dm:3"]);
});

test("text is stored exactly as typed", async () => {
  const { store, storage } = await loggedIn();
  const tricky = 'مرحبا "q" {b} | back\\slash \\n \\t\nline2\n\nline4';
  store.addMessages([msg(1, { text: tricky })]);
  assert.equal(store.getConversation("dm:2")[0].text, tricky);
  const reloaded = await load(storage);
  assert.equal(reloaded.getConversation("dm:2")[0].text, tricky);
});

test("chat logs and duplicate protection survive a reload", async () => {
  const { store, storage } = await loggedIn();
  store.addMessages([msg(1), msg(2)]);
  const reloaded = await load(storage);
  assert.deepEqual(reloaded.getConversation("dm:2").map((m) => m.seq), [1, 2]);
  assert.equal(reloaded.addMessages([msg(2)]).length, 0);    // still a duplicate
});

test("the log keeps only the newest 2000 messages", async () => {
  const { store } = await loggedIn();
  store.addMessages(Array.from({ length: 2005 }, (_, i) => msg(i + 1)));
  const log = store.getConversation("dm:2");
  assert.equal(log.length, 2000);
  assert.equal(log[0].seq, 6);
  assert.equal(log.at(-1).seq, 2005);
});

test("a full storage drops old messages instead of failing", async () => {
  const storage = makeStorage();
  const { store } = await loggedIn(storage);
  store.addMessages(Array.from({ length: 10 }, (_, i) => msg(i + 1)));

  // Pretend storage is nearly full: a chat log of more than 5 messages is refused.
  const realSet = storage.setItem;
  storage.setItem = (k, v) => {
    if (k.endsWith(":messages") && JSON.parse(v).length > 5) throw new Error("Quota");
    return realSet(k, v);
  };

  store.addMessages([msg(11)]);
  const kept = store.getConversation("dm:2");
  assert.ok(kept.length <= 6);
  assert.equal(kept.at(-1).seq, 11);                    // the newest survived
});

// ---------------------------------------------------------------- outbox

const out = (id, over = {}) => ({ id, kind: "dm", target: 2, text: `t-${id}`, ts: 1, ...over });

test("outbox keeps order, ignores a repeated id, survives a reload", async () => {
  const { store, storage } = await loggedIn();
  assert.equal(store.addToOutbox(out("a")), true);
  assert.equal(store.addToOutbox(out("b")), true);
  assert.equal(store.addToOutbox(out("a")), false);      // same id
  const reloaded = await load(storage);
  assert.deepEqual(reloaded.getOutbox().map((m) => m.id), ["a", "b"]);
});

test("outbox rejects malformed items", async () => {
  const { store } = await loggedIn();
  assert.equal(store.addToOutbox(out("", {})), false);
  assert.equal(store.addToOutbox(out("x", { kind: "other" })), false);
  assert.equal(store.addToOutbox(out("y", { text: 1 })), false);
  assert.deepEqual(store.getOutbox(), []);
});

test("removeFromOutbox returns the item, or null for an unknown id", async () => {
  const { store } = await loggedIn();
  store.addToOutbox(out("a"));
  assert.equal(store.removeFromOutbox("a").text, "t-a");
  assert.equal(store.removeFromOutbox("a"), null);
  assert.equal(store.getOutbox().length, 0);
});

test("getPending lists unacked messages of one chat only", async () => {
  const { store } = await loggedIn();
  store.addToOutbox(out("a", { target: 2 }));
  store.addToOutbox(out("b", { target: 3 }));
  store.addToOutbox(out("c", { kind: "group", target: 2 }));
  assert.deepEqual(store.getPending("dm:2").map((m) => m.id), ["a"]);
  assert.deepEqual(store.getPending("group:2").map((m) => m.id), ["c"]);
});

test("outbox is separate per user", async () => {
  const { store } = await loggedIn();
  store.addToOutbox(out("a"));
  store.saveSession({ token: "t2", user_id: 2, username: "sara" });
  assert.deepEqual(store.getOutbox(), []);
});

// ----------------------------------------------------------- confirmSent

test("ack moves the message from the outbox into the log, without touching the cursor", async () => {
  const { store } = await loggedIn();
  store.addToOutbox(out("a", { text: "hello" }));

  const confirmed = store.confirmSent("a", 57);

  assert.equal(confirmed.seq, 57);
  assert.equal(confirmed.sender, 1);
  assert.equal(confirmed.sender_name, "omar");
  assert.deepEqual(store.getOutbox(), []);
  assert.deepEqual(store.getConversation("dm:2").map((m) => m.text), ["hello"]);
  assert.equal(store.getLastSeq(), 0);                  // rule 2: ack != cursor
});

test("an ack for an unknown id changes nothing", async () => {
  const { store } = await loggedIn();
  assert.equal(store.confirmSent("ghost", 5), null);
  assert.deepEqual(store.getConversation("dm:2"), []);
});

test("a second ack for a resent message is harmless", async () => {
  const { store } = await loggedIn();
  store.addToOutbox(out("a"));
  store.confirmSent("a", 7);
  assert.equal(store.confirmSent("a", 7), null);
  assert.equal(store.getConversation("dm:2").length, 1);
});

test("my own message coming back in a replay is not shown twice", async () => {
  const { store } = await loggedIn();
  store.addToOutbox(out("a", { text: "hi" }));
  store.confirmSent("a", 7);

  const replayed = store.addMessages([
    { seq: 7, id: "a", sender: 1, sender_name: "omar", kind: "dm", target: 2, text: "hi", ts: 1 },
  ]);
  assert.equal(replayed.length, 0);
  assert.equal(store.getConversation("dm:2").length, 1);
});

test("a message sent from my other device arrives once, in the right chat", async () => {
  const { store } = await loggedIn();
  const fromOtherDevice = msg(8, { sender: 1, target: 2, text: "from laptop" });
  assert.equal(store.addMessages([fromOtherDevice]).length, 1);
  assert.deepEqual(store.getConversation("dm:2").map((m) => m.text), ["from laptop"]);
});

test("the numbered-message scenario: nothing lost, nothing repeated", async () => {
  // Messages 1..6 arrive; the connection drops after 3; the replay after the
  // cursor re-sends 3..6 (3 is a repeat). The log must show 1..6 exactly once.
  const { store } = await loggedIn();
  store.addMessages([msg(1), msg(2), msg(3)]);
  store.advanceLastSeq(3);
  store.addMessages([msg(3), msg(4), msg(5), msg(6)]);   // replay overlaps
  store.advanceLastSeq(6);
  assert.deepEqual(store.getConversation("dm:2").map((m) => m.text),
    ["m1", "m2", "m3", "m4", "m5", "m6"]);
  assert.equal(store.getLastSeq(), 6);
});

// ------------------------------------------------------------ robustness

test("works with no localStorage at all (memory only)", async () => {
  globalThis.localStorage = undefined;
  const store = await import(`${STORE_URL}?n=${counter++}`);
  store.saveSession({ token: "t", user_id: 1, username: "omar" });
  store.addMessages([msg(1)]);
  store.advanceLastSeq(1);
  store.addToOutbox(out("a"));
  assert.equal(store.getConversation("dm:2").length, 1);
  assert.equal(store.getLastSeq(), 1);
  assert.equal(store.getOutbox().length, 1);
});

test("corrupt saved data falls back to empty instead of crashing", async () => {
  const storage = makeStorage();
  const { store } = await loggedIn(storage);
  storage.data.set("chat:u1:messages", "{not json");
  storage.data.set("chat:u1:outbox", "42");
  storage.data.set("chat:u1:last_seq", "banana");
  const reloaded = await load(storage);
  assert.deepEqual(reloaded.getConversation("dm:2"), []);
  assert.deepEqual(reloaded.getOutbox(), []);
  assert.equal(reloaded.getLastSeq(), 0);
});

test("forgetUser wipes one user's data but keeps the session", async () => {
  const { store } = await loggedIn();
  store.addMessages([msg(1)]);
  store.advanceLastSeq(1);
  store.addToOutbox(out("a"));

  store.forgetUser(1);

  assert.equal(store.getLastSeq(), 0);
  assert.deepEqual(store.getOutbox(), []);
  assert.deepEqual(store.getConversation("dm:2"), []);
  assert.equal(store.getSession().username, "omar");
});

test("logging out keeps the chats for the next login", async () => {
  const { store } = await loggedIn();
  store.addMessages([msg(1)]);
  store.advanceLastSeq(1);
  store.clearSession();
  store.saveSession({ token: "new", user_id: 1, username: "omar" });
  assert.equal(store.getLastSeq(), 1);
  assert.equal(store.getConversation("dm:2").length, 1);
});
