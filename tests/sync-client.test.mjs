/**
 * tests/sync-client.test.mjs -- tests for client/js/sync-client.js (Member 2).
 *
 * Run from the repository root (Node 18 or newer, nothing to install):
 *     node --test tests/sync-client.test.mjs
 *
 * A fake "transport" records the frames the browser sends, and the test plays
 * the server's frames back by hand. Each test is one of the rubric scenarios
 * (loss, duplication, offline sync) at the level of the browser.
 */

import test from "node:test";
import assert from "node:assert/strict";
import { pathToFileURL } from "node:url";
import path from "node:path";

const dir = path.resolve(import.meta.dirname, "../client/js");
const STORE_URL = pathToFileURL(path.join(dir, "store.js")).href;
const SYNC_URL = pathToFileURL(path.join(dir, "sync-client.js")).href;

let counter = 0;

function makeStorage() {
  const data = new Map();
  return {
    data,
    getItem: (k) => (data.has(k) ? data.get(k) : null),
    setItem: (k, v) => data.set(k, String(v)),
    removeItem: (k) => data.delete(k),
  };
}

/** A logged-in phone: fresh store, fake transport, recorded UI events. */
async function phone({ storage = makeStorage(), user_id = 1, username = "omar" } = {}) {
  globalThis.localStorage = storage;
  const store = await import(`${STORE_URL}?n=${counter++}`);
  const { createSyncClient, buildHello } = await import(SYNC_URL);
  store.saveSession({ token: "tok", user_id, username });

  const net = { sent: [], open: true };
  const events = [];
  const sync = createSyncClient({
    store,
    send: (frame) => {
      if (!net.open) return false;
      net.sent.push(frame);
      return true;
    },
    on: (event) => events.push(event),
  });
  const ofType = (type) => events.filter((e) => e.type === type);
  return { store, sync, net, events, ofType, buildHello, storage };
}

const deliver = (seq, over = {}) => ({
  type: "deliver", seq, id: `id${seq}`, sender: 2, sender_name: "sara",
  kind: "dm", target: 1, text: `m${seq}`, ts: 1765100000000, ...over,
});
const item = (id, over = {}) => ({ id, kind: "dm", target: 2, text: `t-${id}`, ts: 1, ...over });

/** The normal start of a connection: open, hello_ok, replay, sync_done. */
function connect(p, replay = [], upTo) {
  p.sync.handleOpen();
  p.sync.handleFrame({ type: "hello_ok", user_id: 1, username: "omar" });
  for (const frame of replay) p.sync.handleFrame(frame);
  const last = replay.length ? replay.at(-1).seq : p.store.getLastSeq();
  p.sync.handleFrame({ type: "sync_done", up_to: upTo ?? last });
}

// ------------------------------------------------------------------ hello

test("buildHello carries the token and the saved cursor", async () => {
  const p = await phone();
  assert.deepEqual(p.buildHello(p.store), { type: "hello", token: "tok", last_seq: 0 });
  p.store.addMessages([deliver(5)]);
  p.store.advanceLastSeq(5);
  assert.equal(p.buildHello(p.store).last_seq, 5);
});

test("buildHello is null when nobody is logged in", async () => {
  const p = await phone();
  p.store.clearSession();
  assert.equal(p.buildHello(p.store), null);
});

// ---------------------------------------------------------------- status

test("status goes offline -> connecting -> online -> offline", async () => {
  const p = await phone();
  assert.equal(p.sync.getStatus(), "offline");
  p.sync.handleOpen();
  assert.equal(p.sync.getStatus(), "connecting");
  p.sync.handleFrame({ type: "sync_done", up_to: 0 });
  assert.equal(p.sync.getStatus(), "online");
  p.sync.handleClose();
  assert.equal(p.sync.getStatus(), "offline");
  assert.deepEqual(p.ofType("status").map((e) => e.status),
    ["connecting", "online", "offline"]);
});

test("a status event is sent only when the status really changes", async () => {
  const p = await phone();
  p.sync.handleClose();
  p.sync.handleClose();
  assert.equal(p.ofType("status").length, 0);
});

// ------------------------------------------------------------ replay/sync

test("replayed messages are shown and the cursor moves at sync_done", async () => {
  const p = await phone();
  connect(p, [deliver(58), deliver(59)]);

  assert.deepEqual(p.store.getConversation("dm:2").map((m) => m.text), ["m58", "m59"]);
  assert.equal(p.store.getLastSeq(), 59);
  const shown = p.ofType("messages");
  assert.equal(shown.length, 2);
  assert.ok(shown.every((e) => e.replay === true));
});

test("the cursor does NOT move during a replay, only at sync_done", async () => {
  const p = await phone();
  p.sync.handleOpen();
  p.sync.handleFrame(deliver(58));
  p.sync.handleFrame(deliver(59));
  assert.equal(p.store.getLastSeq(), 0);                 // not yet
  p.sync.handleFrame({ type: "sync_done", up_to: 59 });
  assert.equal(p.store.getLastSeq(), 59);
});

test("cursor becomes the larger of up_to and the highest applied seq", async () => {
  const p = await phone();
  connect(p, [deliver(10), deliver(12)], 11);
  assert.equal(p.store.getLastSeq(), 12);

  const q = await phone({ user_id: 5, username: "x" });
  connect(q, [], 40);                                     // nothing missed
  assert.equal(q.store.getLastSeq(), 40);
});

test("sync_done with nothing missed keeps the existing cursor", async () => {
  const p = await phone();
  p.store.addMessages([deliver(30)]);
  p.store.advanceLastSeq(30);
  connect(p, [], 30);
  assert.equal(p.store.getLastSeq(), 30);
  assert.equal(p.sync.getStatus(), "online");
});

test("a replay cut short loses nothing: the next replay fills the gap", async () => {
  const p = await phone();
  p.sync.handleOpen();
  p.sync.handleFrame(deliver(1));
  p.sync.handleFrame(deliver(2));
  p.sync.handleClose();                                   // dies before sync_done
  assert.equal(p.store.getLastSeq(), 0);                  // cursor did not jump

  // Reconnect: the server replays everything after cursor 0 again.
  connect(p, [deliver(1), deliver(2), deliver(3)]);

  assert.deepEqual(p.store.getConversation("dm:2").map((m) => m.text), ["m1", "m2", "m3"]);
  assert.equal(p.store.getLastSeq(), 3);
  // Messages 1 and 2 were drawn the first time; only 3 is new now.
  assert.deepEqual(p.ofType("messages").map((e) => e.added[0].seq), [1, 2, 3]);
});

// -------------------------------------------------------------- live mode

test("a live deliver is shown and moves the cursor to its seq", async () => {
  const p = await phone();
  connect(p);
  p.sync.handleFrame(deliver(7));
  assert.equal(p.store.getLastSeq(), 7);
  assert.equal(p.ofType("messages").at(-1).replay, false);
});

test("a duplicate live deliver is shown once", async () => {
  const p = await phone();
  connect(p);
  p.sync.handleFrame(deliver(7));
  p.sync.handleFrame(deliver(7));
  assert.equal(p.ofType("messages").length, 1);
  assert.equal(p.store.getConversation("dm:2").length, 1);
});

test("the cursor never moves backwards on an out-of-order live deliver", async () => {
  const p = await phone();
  connect(p);
  p.sync.handleFrame(deliver(9));
  p.sync.handleFrame(deliver(8));
  assert.equal(p.store.getLastSeq(), 9);
  assert.deepEqual(p.store.getConversation("dm:2").map((m) => m.seq), [8, 9]); // sorted
});

test("malformed or unknown frames are ignored without throwing", async () => {
  const p = await phone();
  connect(p);
  for (const bad of [null, undefined, "text", 5, {}, { type: "weird" },
                     { type: "deliver" }, { type: "ack" }]) {
    p.sync.handleFrame(bad);
  }
  assert.equal(p.store.getLastSeq(), 0);
  assert.deepEqual(p.store.getConversationKeys(), []);
});

// ------------------------------------------------------------------- ack

test("an ack confirms the message and does NOT move the cursor", async () => {
  const p = await phone();
  connect(p);
  p.sync.submit(item("a", { text: "hello" }));
  p.sync.handleFrame({ type: "ack", id: "a", seq: 50 });

  assert.equal(p.store.getLastSeq(), 0);
  assert.deepEqual(p.store.getOutbox(), []);
  assert.equal(p.ofType("confirmed")[0].message.seq, 50);
  assert.deepEqual(p.store.getConversation("dm:2").map((m) => m.text), ["hello"]);
});

test("a message from someone else with a smaller seq than my ack is not skipped", async () => {
  // The reason rule 2 exists: my message got seq 50, but sara's message 49
  // is still on its way. The cursor must still allow it.
  const p = await phone();
  connect(p);
  p.sync.submit(item("a"));
  p.sync.handleFrame({ type: "ack", id: "a", seq: 50 });
  p.sync.handleFrame(deliver(49));
  assert.ok(p.store.getConversation("dm:2").some((m) => m.seq === 49));
});

test("a repeated ack is harmless", async () => {
  const p = await phone();
  connect(p);
  p.sync.submit(item("a"));
  p.sync.handleFrame({ type: "ack", id: "a", seq: 5 });
  p.sync.handleFrame({ type: "ack", id: "a", seq: 5 });
  assert.equal(p.ofType("confirmed").length, 1);
  assert.equal(p.store.getConversation("dm:2").length, 1);
});

// ---------------------------------------------------------------- outbox

test("submit while online sends immediately and keeps it in the outbox", async () => {
  const p = await phone();
  connect(p);
  assert.equal(p.sync.submit(item("a")), true);
  assert.deepEqual(p.net.sent, [
    { type: "send", id: "a", kind: "dm", target: 2, text: "t-a", ts: 1 },
  ]);
  assert.equal(p.store.getOutbox().length, 1);          // until the ack
  assert.equal(p.ofType("pending").length, 1);
});

test("submit while offline only queues; sync_done then sends it", async () => {
  const p = await phone();
  p.sync.submit(item("a"));
  assert.deepEqual(p.net.sent, []);
  connect(p);
  assert.deepEqual(p.net.sent.map((f) => f.id), ["a"]);
});

test("submit before sync_done waits, so a message never overtakes the replay", async () => {
  const p = await phone();
  p.sync.handleOpen();                                   // connecting
  p.sync.submit(item("a"));
  assert.deepEqual(p.net.sent, []);
  p.sync.handleFrame({ type: "sync_done", up_to: 0 });
  assert.deepEqual(p.net.sent.map((f) => f.id), ["a"]);
});

test("unacked messages are resent in order with the same ids after a reconnect", async () => {
  const p = await phone();
  connect(p);
  p.sync.submit(item("a"));
  p.sync.submit(item("b"));
  p.sync.submit(item("c"));
  p.sync.handleFrame({ type: "ack", id: "b", seq: 2 });  // only b was acked
  p.net.sent.length = 0;

  p.sync.handleClose();                                  // phone drops
  connect(p);                                            // and comes back

  assert.deepEqual(p.net.sent.map((f) => f.id), ["a", "c"]);
});

test("the outbox survives a page reload and is resent", async () => {
  const storage = makeStorage();
  const before = await phone({ storage });
  before.sync.submit(item("a", { text: "typed offline" }));

  const after = await phone({ storage });                // "reload"
  connect(after);
  assert.deepEqual(after.net.sent.map((f) => f.text), ["typed offline"]);
});

test("a failed send stays queued and is retried at the next sync_done", async () => {
  const p = await phone();
  connect(p);
  p.net.open = false;                                    // socket died silently
  p.sync.submit(item("a"));
  assert.equal(p.net.sent.length, 0);
  assert.equal(p.store.getOutbox().length, 1);

  p.net.open = true;
  p.sync.handleClose();
  connect(p);
  assert.deepEqual(p.net.sent.map((f) => f.id), ["a"]);
});

test("resending stops at the first frame the connection refuses", async () => {
  const p = await phone();
  p.sync.submit(item("a"));
  p.sync.submit(item("b"));
  p.net.open = false;
  connect(p);                                            // sync_done, socket gone
  assert.equal(p.net.sent.length, 0);
  assert.equal(p.store.getOutbox().length, 2);           // nothing lost
});

test("a malformed or repeated submit is refused", async () => {
  const p = await phone();
  assert.equal(p.sync.submit({ id: "x" }), false);
  assert.equal(p.sync.submit(item("a")), true);
  assert.equal(p.sync.submit(item("a")), false);
  assert.equal(p.store.getOutbox().length, 1);
});

// ---------------------------------------------------------------- errors

test("a refused message (forbidden) leaves the outbox and is reported", async () => {
  const p = await phone();
  connect(p);
  p.sync.submit(item("g", { kind: "group", target: 9 }));
  p.sync.handleFrame({ type: "error", code: "forbidden", message: "Not a member", ref_id: "g" });

  assert.deepEqual(p.store.getOutbox(), []);
  assert.deepEqual(p.ofType("failed")[0],
    { type: "failed", id: "g", code: "forbidden", message: "Not a member" });

  p.net.sent.length = 0;
  p.sync.handleClose();
  connect(p);
  assert.deepEqual(p.net.sent, []);                      // not resent for ever
});

test("a temporary server error keeps the message queued", async () => {
  const p = await phone();
  connect(p);
  p.sync.submit(item("a"));
  p.sync.handleFrame({ type: "error", code: "internal_error", message: "oops", ref_id: "a" });
  assert.equal(p.store.getOutbox().length, 1);
  assert.equal(p.ofType("error").length, 1);
});

test("a rejected token asks the UI to show the login screen", async () => {
  const p = await phone();
  p.sync.handleOpen();
  p.sync.handleFrame({ type: "error", code: "unauthenticated", message: "Unknown token" });
  assert.equal(p.ofType("auth_failed").length, 1);

  const q = await phone({ user_id: 8, username: "y" });
  q.sync.handleFrame({ type: "error", code: "hello_required", message: "x" });
  assert.equal(q.ofType("auth_failed").length, 1);
});

test("an error without a ref_id never touches the outbox", async () => {
  const p = await phone();
  connect(p);
  p.sync.submit(item("a"));
  p.sync.handleFrame({ type: "error", code: "bad_json", message: "x" });
  assert.equal(p.store.getOutbox().length, 1);
});

// ------------------------------------------------------------ robustness

test("a crashing UI handler does not stop synchronisation", async () => {
  globalThis.localStorage = makeStorage();
  const store = await import(`${STORE_URL}?n=${counter++}`);
  const { createSyncClient } = await import(SYNC_URL);
  store.saveSession({ token: "t", user_id: 1, username: "omar" });
  const sync = createSyncClient({
    store, send: () => true,
    on: () => { throw new Error("UI bug"); },
  });

  const originalError = console.error;
  console.error = () => {};                              // keep test output clean
  try {
    sync.handleOpen();
    sync.handleFrame(deliver(1));
    sync.handleFrame({ type: "sync_done", up_to: 1 });
  } finally {
    console.error = originalError;
  }
  assert.equal(store.getLastSeq(), 1);
  assert.equal(sync.getStatus(), "online");
});

test("the airplane-mode scenario end to end", async () => {
  // B is online, goes offline, A sends 3 messages meanwhile, B returns.
  const p = await phone();
  connect(p, [deliver(1)]);                              // B has message 1
  p.sync.handleClose();                                  // airplane mode on
  p.sync.submit(item("mine"));                           // B types while offline

  connect(p, [deliver(2), deliver(3), deliver(4)], 4);   // network back

  assert.deepEqual(p.store.getConversation("dm:2").map((m) => m.text),
    ["m1", "m2", "m3", "m4"]);                           // no gap, no repeat
  assert.deepEqual(p.net.sent.map((f) => f.id), ["mine"]);
  assert.equal(p.store.getLastSeq(), 4);
  assert.equal(p.sync.getStatus(), "online");
});
