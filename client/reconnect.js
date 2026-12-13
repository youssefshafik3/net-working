/**
 * client/js/reconnect.js -- automatic reconnection (Member 2).
 *
 * Keeps the phone connected without the user doing anything (rubric: after
 * airplane mode, "missed messages appear by themselves, no manual refresh").
 * It only decides WHEN to call connect(); what connecting means (opening a
 * WebSocket, starting an EventSource) is the transport's job. Because it has
 * no dependency on a transport, one copy serves Protocol A and Protocol B.
 *
 * ------------------------------------------------------------------------
 * WHEN IT RECONNECTS
 * ------------------------------------------------------------------------
 *  1. After a connection ends or an attempt fails, with growing delays:
 *        1 s, 2 s, 4 s, 5 s, 5 s, ...        (contract 6.6: "about 1 second,
 *                                              growing to at most 5 seconds")
 *     The delay restarts at 1 s after any successful connection.
 *  2. At once when the browser fires its `online` event (the network is back):
 *     no waiting for the timer, even if the old socket still claims to be
 *     open. A socket that lived through a network outage is not trusted.
 *  3. At once when the page becomes visible again, if a retry is pending.
 *     Also if the page was hidden for staleAfterMs (default 5 s) or more, even
 *     if the socket claims to be open: a locked phone often loses its
 *     connection without the page ever being told.
 *
 * Reconnecting when it was not needed is always safe: the next hello carries
 * last_seq, and the server replays only what is missing.
 *
 * ------------------------------------------------------------------------
 * WHAT THE TRANSPORT MUST DO
 * ------------------------------------------------------------------------
 *   connect()        start a NEW connection. If an older one is still around
 *                    (this is also called to replace a connection suspected
 *                    dead), close and discard it first.
 *   Events from a replaced connection must be ignored by the transport, so
 *   a late "closed" from the old socket cannot trigger a needless retry.
 *
 *   The transport (or app.js) calls:
 *     reconnector.notifyOpen()     when a connection is open
 *     reconnector.notifyClosed()   when a connection ends or fails
 *
 * ------------------------------------------------------------------------
 * USE
 * ------------------------------------------------------------------------
 *   const reconnector = createReconnector({
 *     connect: () => transport.connect(),
 *     onStateChange: (s) => console.debug("reconnect:", s),
 *   });
 *   transport.onOpen  = () => { reconnector.notifyOpen();   ... };
 *   transport.onClose = () => { reconnector.notifyClosed(); ... };
 *   reconnector.start();        // after login
 *   reconnector.stop();         // on logout or auth_failed (do NOT retry a
 *                               // rejected token)
 *
 * States: "idle" (stopped), "connecting", "open", "waiting" (retry scheduled).
 * ------------------------------------------------------------------------
 */

export function createReconnector({
  connect,
  onStateChange,
  minDelay = 1000,
  maxDelay = 5000,
  staleAfterMs = 5000,
  // Everything below is injectable so the logic can be tested without a
  // browser and without waiting for real time.
  win = globalThis.window,
  doc = globalThis.document,
  setTimer = (fn, ms) => globalThis.setTimeout(fn, ms),
  clearTimer = (id) => globalThis.clearTimeout(id),
  now = () => Date.now(),
}) {
  let state = "idle";
  let enabled = false;
  let failures = 0; // consecutive failed attempts since the last success
  let timer = null;
  let attemptId = 0; // identifies the newest attempt; older ones are stale
  let hiddenAt = null; // when the page was hidden, or null

  function setState(next) {
    if (next === state) return;
    state = next;
    try {
      onStateChange?.(state);
    } catch (error) {
      console.error("reconnect: onStateChange failed", error);
    }
  }

  function clearPending() {
    if (timer !== null) {
      clearTimer(timer);
      timer = null;
    }
  }

  function nextDelay() {
    return Math.min(maxDelay, minDelay * 2 ** failures);
  }

  function scheduleRetry() {
    if (!enabled) return;
    clearPending();
    const delay = nextDelay();
    failures += 1;
    setState("waiting");
    timer = setTimer(() => {
      timer = null;
      attempt();
    }, delay);
  }

  /** Start a connection attempt now, replacing whatever is pending. */
  function attempt() {
    if (!enabled) return;
    clearPending();
    const mine = ++attemptId;
    setState("connecting");

    let result;
    try {
      result = connect();
    } catch (error) {
      console.error("reconnect: connect() threw", error);
      scheduleRetry();
      return;
    }
    // connect() may be async. If it fails, retry, but only if this attempt
    // is still the newest one (a newer attempt may already be running).
    Promise.resolve(result).catch((error) => {
      if (enabled && mine === attemptId && state === "connecting") {
        console.error("reconnect: connect() failed", error);
        scheduleRetry();
      }
    });
  }

  // ---- browser events ----------------------------------------------------

  function onOnline() {
    if (!enabled) return;
    failures = 0; // the network is back: start again with short delays
    attempt(); // even when "open": a socket that saw the outage is suspect
  }

  function onVisibility() {
    if (!doc) return;
    if (doc.visibilityState === "hidden") {
      hiddenAt = now();
      return;
    }
    const hiddenFor = hiddenAt === null ? 0 : now() - hiddenAt;
    hiddenAt = null;
    if (!enabled) return;

    if (state === "open") {
      if (hiddenFor >= staleAfterMs) attempt(); // may have died while asleep
    } else {
      attempt(); // do not make a returning user wait for the timer
    }
  }

  function addListeners() {
    win?.addEventListener?.("online", onOnline);
    doc?.addEventListener?.("visibilitychange", onVisibility);
  }

  function removeListeners() {
    win?.removeEventListener?.("online", onOnline);
    doc?.removeEventListener?.("visibilitychange", onVisibility);
  }

  // ---- public API --------------------------------------------------------

  /** Connect now and keep the connection alive. Calling it twice is safe. */
  function start() {
    if (enabled) return;
    enabled = true;
    failures = 0;
    addListeners();
    attempt();
  }

  /** Stop for good: no more retries and no reaction to browser events. */
  function stop() {
    enabled = false;
    attemptId += 1; // makes every pending attempt stale
    clearPending();
    removeListeners();
    hiddenAt = null;
    setState("idle");
  }

  /** The transport reports: a connection is open. */
  function notifyOpen() {
    if (!enabled) return;
    clearPending();
    failures = 0;
    setState("open");
  }

  /** The transport reports: the connection ended, or an attempt failed. */
  function notifyClosed() {
    if (!enabled) return;
    if (state === "waiting") return; // a retry is already scheduled
    scheduleRetry();
  }

  return { start, stop, notifyOpen, notifyClosed, getState: () => state };
}
