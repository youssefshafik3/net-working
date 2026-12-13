/**
 * tests/reconnect.test.mjs -- tests for client/js/reconnect.js (Member 2).
 *
 * Run from the repository root (Node 18 or newer, nothing to install):
 *     node --test tests/reconnect.test.mjs
 *
 * Time and browser events are fake: timers only run when the test says so,
 * and `online` / `visibilitychange` are emitted by hand.
 */

import test from "node:test";
import assert from "node:assert/strict";
import { pathToFileURL } from "node:url";
import path from "node:path";

const { createReconnector } = await import(
  pathToFileURL(path.resolve(import.meta.dirname, "../client/js/reconnect.js")).href
);

/** Fake window/document, fake timers, fake clock, call counters. */
function setup(options = {}) {
  const listeners = { win: new Map(), doc: new Map() };
  const target = (store) => ({
    addEventListener: (name, fn) => store.set(name, fn),
    removeEventListener: (name, fn) => {
      if (store.get(name) === fn) store.delete(name);
    },
  });
  const win = target(listeners.win);
  const doc = { ...target(listeners.doc), visibilityState: "visible" };

  let clock = 0;
  let nextId = 1;
  const timers = [];
  const log = { connects: 0, states: [] };

  const reconnector = createReconnector({
    connect: options.connect ?? (() => { log.connects += 1; }),
    onStateChange: (s) => log.states.push(s),
    win: options.noBrowser ? undefined : win,
    doc: options.noBrowser ? undefined : doc,
    setTimer: (fn, ms) => { const id = nextId++; timers.push({ id, fn, ms }); return id; },
    clearTimer: (id) => { const i = timers.findIndex((t) => t.id === id); if (i >= 0) timers.splice(i, 1); },
    now: () => clock,
    ...options.extra,
  });

  return {
    reconnector, log, timers, doc, listeners,
    advance: (ms) => { clock += ms; },
    /** Run the pending retry timer; returns the delay it had. */
    fire() {
      const timer = timers.shift();
      assert.ok(timer, "expected a pending retry timer");
      timer.fn();
      return timer.ms;
    },
    emitOnline: () => listeners.win.get("online")?.(),
    emitVisibility(state) {
      doc.visibilityState = state;
      listeners.doc.get("visibilitychange")?.();
    },
  };
}

const tick = () => new Promise((resolve) => setImmediate(resolve));

// ---------------------------------------------------------------- start/stop

test("start connects immediately", () => {
  const t = setup();
  t.reconnector.start();
  assert.equal(t.log.connects, 1);
  assert.equal(t.reconnector.getState(), "connecting");
});

test("start twice does not connect twice", () => {
  const t = setup();
  t.reconnector.start();
  t.reconnector.start();
  assert.equal(t.log.connects, 1);
});

test("notifyOpen moves to open and cancels any pending retry", () => {
  const t = setup();
  t.reconnector.start();
  t.reconnector.notifyOpen();
  assert.equal(t.reconnector.getState(), "open");
  assert.equal(t.timers.length, 0);
});

test("nothing happens before start()", () => {
  const t = setup();
  t.reconnector.notifyClosed();
  t.reconnector.notifyOpen();
  assert.equal(t.timers.length, 0);
  assert.equal(t.reconnector.getState(), "idle");
  assert.equal(t.listeners.win.size, 0);                 // no listeners yet
});

// ------------------------------------------------------------------- backoff

test("retry delays grow 1s, 2s, 4s, then stay at 5s", () => {
  const t = setup();
  t.reconnector.start();
  const delays = [];
  for (let i = 0; i < 6; i++) {
    t.reconnector.notifyClosed();                        // the attempt failed
    delays.push(t.fire());
  }
  assert.deepEqual(delays, [1000, 2000, 4000, 5000, 5000, 5000]);
  assert.equal(t.log.connects, 7);                       // 1 first + 6 retries
});

test("a successful connection resets the delay to 1s", () => {
  const t = setup();
  t.reconnector.start();
  t.reconnector.notifyClosed(); t.fire();                // 1s
  t.reconnector.notifyClosed(); t.fire();                // 2s
  t.reconnector.notifyOpen();                            // success

  t.reconnector.notifyClosed();                          // dropped later
  assert.equal(t.fire(), 1000);
});

test("a second close while a retry is waiting does not add a second timer", () => {
  const t = setup();
  t.reconnector.start();
  t.reconnector.notifyClosed();
  t.reconnector.notifyClosed();
  assert.equal(t.timers.length, 1);
});

test("state goes connecting -> waiting -> connecting -> open", () => {
  const t = setup();
  t.reconnector.start();
  t.reconnector.notifyClosed();
  t.fire();
  t.reconnector.notifyOpen();
  assert.deepEqual(t.log.states, ["connecting", "waiting", "connecting", "open"]);
});

// ----------------------------------------------------------- online event

test("online while waiting reconnects at once and clears the timer", () => {
  const t = setup();
  t.reconnector.start();
  t.reconnector.notifyClosed();                          // waiting 1s
  t.emitOnline();
  assert.equal(t.log.connects, 2);
  assert.equal(t.timers.length, 0);
  assert.equal(t.reconnector.getState(), "connecting");
});

test("online resets a long backoff back to 1s", () => {
  const t = setup();
  t.reconnector.start();
  for (let i = 0; i < 4; i++) { t.reconnector.notifyClosed(); t.fire(); }
  t.reconnector.notifyClosed();                          // next would be 5s
  t.emitOnline();                                        // network is back
  t.reconnector.notifyClosed();                          // that attempt failed
  assert.equal(t.fire(), 1000);
});

test("online while 'open' replaces the connection (it saw an outage)", () => {
  const t = setup();
  t.reconnector.start();
  t.reconnector.notifyOpen();
  t.emitOnline();
  assert.equal(t.log.connects, 2);
  assert.equal(t.reconnector.getState(), "connecting");
});

test("online while an attempt is hanging starts a fresh one", () => {
  const t = setup();
  t.reconnector.start();                                 // attempt 1 hangs
  t.emitOnline();
  assert.equal(t.log.connects, 2);
});

// -------------------------------------------------------- visibility event

test("becoming visible while a retry is waiting reconnects at once", () => {
  const t = setup();
  t.reconnector.start();
  t.reconnector.notifyClosed();
  t.emitVisibility("hidden");
  t.emitVisibility("visible");
  assert.equal(t.log.connects, 2);
  assert.equal(t.timers.length, 0);
});

test("a short trip to another tab does not disturb a healthy connection", () => {
  const t = setup();
  t.reconnector.start();
  t.reconnector.notifyOpen();
  t.emitVisibility("hidden");
  t.advance(2000);                                       // 2s < 5s
  t.emitVisibility("visible");
  assert.equal(t.log.connects, 1);
  assert.equal(t.reconnector.getState(), "open");
});

test("after a long sleep (locked phone) an 'open' connection is replaced", () => {
  const t = setup();
  t.reconnector.start();
  t.reconnector.notifyOpen();
  t.emitVisibility("hidden");
  t.advance(60_000);
  t.emitVisibility("visible");
  assert.equal(t.log.connects, 2);
});

test("staleAfterMs is configurable", () => {
  const t = setup({ extra: { staleAfterMs: 500 } });
  t.reconnector.start();
  t.reconnector.notifyOpen();
  t.emitVisibility("hidden");
  t.advance(600);
  t.emitVisibility("visible");
  assert.equal(t.log.connects, 2);
});

test("visible without ever being hidden does nothing when open", () => {
  const t = setup();
  t.reconnector.start();
  t.reconnector.notifyOpen();
  t.emitVisibility("visible");
  assert.equal(t.log.connects, 1);
});

// ----------------------------------------------------------------- stop

test("stop cancels the retry, removes listeners and ignores later events", () => {
  const t = setup();
  t.reconnector.start();
  t.reconnector.notifyClosed();
  t.reconnector.stop();

  assert.equal(t.reconnector.getState(), "idle");
  assert.equal(t.timers.length, 0);
  assert.equal(t.listeners.win.size, 0);
  assert.equal(t.listeners.doc.size, 0);

  t.reconnector.notifyClosed();
  t.reconnector.notifyOpen();
  assert.equal(t.timers.length, 0);
  assert.equal(t.log.connects, 1);                       // never reconnected
});

test("start works again after stop (log out, log in)", () => {
  const t = setup();
  t.reconnector.start();
  t.reconnector.stop();
  t.reconnector.start();
  assert.equal(t.log.connects, 2);
  assert.equal(t.listeners.win.size, 1);                 // exactly one listener
});

// ------------------------------------------------------- failing connect()

test("connect() throwing schedules a retry instead of crashing", () => {
  let calls = 0;
  const t = setup({ connect: () => { calls += 1; throw new Error("boom"); } });
  const originalError = console.error;
  console.error = () => {};
  try {
    t.reconnector.start();
  } finally {
    console.error = originalError;
  }
  assert.equal(calls, 1);
  assert.equal(t.reconnector.getState(), "waiting");
  assert.equal(t.timers[0].ms, 1000);
});

test("connect() returning a rejected promise schedules a retry", async () => {
  const t = setup({ connect: () => Promise.reject(new Error("refused")) });
  const originalError = console.error;
  console.error = () => {};
  try {
    t.reconnector.start();
    await tick();
  } finally {
    console.error = originalError;
  }
  assert.equal(t.reconnector.getState(), "waiting");
});

test("a stale failed attempt does not disturb a newer one", async () => {
  let rejectFirst;
  let calls = 0;
  const t = setup({
    connect: () => {
      calls += 1;
      return calls === 1 ? new Promise((_, reject) => { rejectFirst = reject; }) : undefined;
    },
  });
  const originalError = console.error;
  console.error = () => {};
  try {
    t.reconnector.start();                               // attempt 1 pending
    t.emitOnline();                                      // attempt 2 replaces it
    rejectFirst(new Error("late failure of attempt 1"));
    await tick();
  } finally {
    console.error = originalError;
  }
  assert.equal(t.reconnector.getState(), "connecting");  // still attempt 2
  assert.equal(t.timers.length, 0);
});

// ------------------------------------------------------------ robustness

test("works without window or document (no browser events)", () => {
  const t = setup({ noBrowser: true });
  t.reconnector.start();
  t.reconnector.notifyClosed();
  assert.equal(t.fire(), 1000);
  assert.equal(t.log.connects, 2);
  t.reconnector.stop();
});

test("a crashing onStateChange does not break reconnecting", () => {
  const t = setup({ extra: { onStateChange: () => { throw new Error("UI bug"); } } });
  const originalError = console.error;
  console.error = () => {};
  try {
    t.reconnector.start();
    t.reconnector.notifyClosed();
    t.fire();
  } finally {
    console.error = originalError;
  }
  assert.equal(t.log.connects, 2);
});
