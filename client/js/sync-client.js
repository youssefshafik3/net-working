/**
 * client/js/sync-client.js -- the browser's side of synchronisation (Member 2).
 *
 * This module implements the "Browser rules" of contract section 6.6. It
 * decides what to do with every frame the server sends, and when to resend
 * the outbox. It knows nothing about WebSocket or SSE and nothing about the
 * DOM, so both transports and any UI can use it, and it can be tested alone.
 *
 *            transport (ws or sse)                 ui / app.js
 *                   |   ^                               ^
 *   handleOpen/     |   | send(frame)                   | on(event)
 *   handleFrame/    v   |                               |
 *   handleClose  +-----------------+   store.js    +----+
 *                |   sync-client   |-------------> chat logs, cursor, outbox
 *                +-----------------+
 *
 * ------------------------------------------------------------------------
 * HOW IT IS WIRED (app.js, ~10 lines)
 * ------------------------------------------------------------------------
 *   const sync = createSyncClient({
 *     send: (frame) => transport.send(frame),   // must return true/false
 *     on:   (event) => ui.handle(event),        // see EVENTS below
 *   });
 *   transport.onOpen  = () => { transport.send(buildHello()); sync.handleOpen(); };
 *   transport.onFrame = (frame) => sync.handleFrame(frame);
 *   transport.onClose = () => sync.handleClose();
 *   sendButton.onclick = () => sync.submit({ id, kind, target, text, ts });
 *
 * What a transport must provide (Member 1: WebSocket, Member 4: SSE):
 *   - call handleOpen() when the connection is open;
 *   - call handleFrame(obj) for EVERY server message, already JSON-parsed:
 *     hello_ok, deliver, sync_done, error, and also ack. For SSE the ack
 *     arrives as the HTTP reply of POST /sse/send; pass it to handleFrame
 *     like any other frame;
 *   - call handleClose() when the connection ends, for any reason;
 *   - send(frame) returns true if it handed the frame to an open
 *     connection, false otherwise.
 *
 * ------------------------------------------------------------------------
 * STATUS (for the banner)        offline -> connecting -> online -> offline
 *   offline     no connection (reconnecting, or never connected)
 *   connecting  connection open, replay not finished yet
 *   online      sync_done received: the phone is fully up to date
 *
 * EVENTS passed to on(event)
 *   { type: "status",    status }                         status changed
 *   { type: "messages",  added: [...], replay: boolean }  NEW messages to draw
 *   { type: "pending",   item }                           queued, not yet acked
 *   { type: "confirmed", message }                        ack received
 *   { type: "failed",    id, code, message }              server refused it
 *   { type: "auth_failed" }                               token rejected: log in
 *   { type: "error",     code, message }                  any other server error
 * ------------------------------------------------------------------------
 */

import * as defaultStore from "./store.js";

/** Errors that will never succeed on a retry: the message leaves the outbox
 *  (otherwise it would be resent after every reconnect for ever). */
const PERMANENT_SEND_ERRORS = new Set([
  "forbidden",
  "message_too_long",
  "bad_message",
  "invalid_input",
  "user_not_found",
  "group_not_found",
]);

/** The first frame of every Protocol A connection (contract 6.4).
 *  Returns null when nobody is logged in. */
export function buildHello(store = defaultStore) {
  const session = store.getSession();
  if (!session) return null;
  return { type: "hello", token: session.token, last_seq: store.getLastSeq() };
}

const isSeq = (n) => Number.isInteger(n) && n >= 0;

export function createSyncClient({ send, on, store = defaultStore }) {
  let status = "offline";
  let replaying = false; // true from handleOpen until sync_done
  let highestApplied = 0; // highest seq seen during the current replay

  function emit(event) {
    try {
      on?.(event);
    } catch (error) {
      // A bug in the UI must never stop synchronisation.
      console.error("sync-client: event handler failed", error);
    }
  }

  function setStatus(next) {
    if (next === status) return;
    status = next;
    emit({ type: "status", status });
  }

  function toFrame(item) {
    return {
      type: "send",
      id: item.id,
      kind: item.kind,
      target: item.target,
      text: item.text,
      ts: item.ts,
    };
  }

  /** Browser rule 5: resend everything still unacknowledged, in the order it
   *  was written, with the SAME ids. The server recognises repeats. */
  function resendOutbox() {
    for (const item of store.getOutbox()) {
      if (!send(toFrame(item))) return; // connection dropped; try next time
    }
  }

  // ---- called by the transport -------------------------------------------

  function handleOpen() {
    replaying = true;
    highestApplied = 0;
    setStatus("connecting");
  }

  function handleClose() {
    replaying = false;
    setStatus("offline");
  }

  function handleFrame(frame) {
    if (frame === null || typeof frame !== "object") return;

    switch (frame.type) {
      case "deliver":
        return onDeliver(frame);
      case "sync_done":
        return onSyncDone(frame);
      case "ack":
        return onAck(frame);
      case "error":
        return onError(frame);
      default:
        return; // hello_ok and unknown types need no action
    }
  }

  function onDeliver(frame) {
    // Rules 2 and 3: a duplicate (same seq, or same sender+id) is ignored by
    // the store. During a replay the cursor is NOT moved per message; it
    // moves once, at sync_done. After sync_done, each live deliver moves it.
    const added = store.addMessages([frame]);

    if (replaying) {
      if (isSeq(frame.seq)) highestApplied = Math.max(highestApplied, frame.seq);
    } else {
      store.advanceLastSeq(frame.seq);
    }

    if (added.length > 0) emit({ type: "messages", added, replay: replaying });
  }

  function onSyncDone(frame) {
    // Rule 3: cursor = the larger of the old value, up_to, and the highest
    // seq applied. advanceLastSeq never moves backwards, so "the larger of
    // the old value" is automatic.
    const upTo = isSeq(frame.up_to) ? frame.up_to : 0;
    store.advanceLastSeq(Math.max(upTo, highestApplied));

    replaying = false;
    setStatus("online");
    resendOutbox();
  }

  function onAck(frame) {
    // Rule 4: an ack NEVER moves the cursor. It only turns a pending message
    // into a confirmed one, and removes it from the outbox (rule 6).
    const message = store.confirmSent(frame.id, frame.seq);
    if (message) emit({ type: "confirmed", message });
  }

  function onError(frame) {
    const code = typeof frame.code === "string" ? frame.code : "internal_error";
    const message = typeof frame.message === "string" ? frame.message : "";

    if (code === "unauthenticated" || code === "hello_required") {
      emit({ type: "auth_failed" });
      return;
    }

    if (frame.ref_id && PERMANENT_SEND_ERRORS.has(code)) {
      store.removeFromOutbox(frame.ref_id);
      emit({ type: "failed", id: frame.ref_id, code, message });
      return;
    }

    emit({ type: "error", code, message });
  }

  // ---- called by the UI --------------------------------------------------

  /**
   * The user pressed Send. `item` is { id, kind, target, text, ts }; the id
   * is a 32-character random hex string created by the caller.
   *
   * The message is ALWAYS saved in the outbox first. If the phone is fully
   * synced (online) it is sent at once; otherwise it waits and is sent right
   * after the next sync_done. Returns false if the item is malformed or its
   * id is already queued.
   */
  function submit(item) {
    if (!store.addToOutbox(item)) return false;
    emit({ type: "pending", item });
    if (status === "online") send(toFrame(item)); // if false, stays queued
    return true;
  }

  return {
    handleOpen,
    handleFrame,
    handleClose,
    submit,
    getStatus: () => status,
  };
}
