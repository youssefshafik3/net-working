/**
 * client/js/transport-sse.js -- Protocol B (HTTP + SSE + POST) browser transport.
 *
 * Exposes the exact same interface as transport-ws.js:
 *   - connect()      open EventSource to /sse/events?token=...&last_seq=...
 *   - disconnect()   close EventSource and stop the 3s /sse/ping heartbeat
 *   - send(frame)    POST /sse/send with Authorization: Bearer and forward ack
 *   - callbacks:     onOpen, onFrame, onClose
 */

const SSE_PING_INTERVAL_MS = 3000;

export function createSseTransport({ getSession, getLastSeq, onOpen, onFrame, onClose } = {}) {
  let source = null;
  let pingTimer = null;
  let generation = 0;
  let isOpen = false;
  let activeToken = null;

  function stopPing() {
    if (pingTimer !== null) {
      globalThis.clearInterval(pingTimer);
      pingTimer = null;
    }
  }

  async function sendPing(myGen, token) {
    try {
      const res = await fetch("/sse/ping", {
        method: "POST",
        headers: { Authorization: `Bearer ${token}` },
        cache: "no-store",
      });
      if (myGen !== generation) return;
      if (res.status === 401) {
        transport.disconnect();
        transport.onFrame?.({
          type: "error",
          code: "unauthenticated",
          message: "Session expired",
        });
      }
    } catch {
      // Network error during ping: stream error/reconnect handles recovery.
    }
  }

  async function checkAuthAfterError(myGen, token) {
    try {
      const res = await fetch("/sse/ping", {
        method: "POST",
        headers: { Authorization: `Bearer ${token}` },
        cache: "no-store",
      });
      if (myGen !== generation) return;
      if (res.status === 401) {
        transport.onFrame?.({
          type: "error",
          code: "unauthenticated",
          message: "Session token is invalid or expired",
        });
        return;
      }
    } catch {
      // Offline / unreachable: fall through to normal reconnect.
    }
    if (myGen === generation) {
      transport.onClose?.();
    }
  }

  const transport = {
    protocol: "sse",
    onOpen: onOpen || null,
    onFrame: onFrame || null,
    onClose: onClose || null,

    connect() {
      // Discard any older EventSource so stale events cannot trigger retries.
      this.disconnect();
      const myGen = ++generation;

      const session = getSession?.();
      if (!session || !session.token) {
        this.onFrame?.({
          type: "error",
          code: "unauthenticated",
          message: "Missing login session",
        });
        return;
      }

      activeToken = session.token;
      const lastSeq = getLastSeq ? getLastSeq() : 0;
      const url =
        `/sse/events?token=${encodeURIComponent(session.token)}` +
        `&last_seq=${encodeURIComponent(String(lastSeq))}`;

      const es = new EventSource(url);
      source = es;

      const markOpenOnce = () => {
        if (myGen !== generation || source !== es || isOpen) return;
        isOpen = true;
        stopPing();
        pingTimer = globalThis.setInterval(() => {
          sendPing(myGen, session.token);
        }, SSE_PING_INTERVAL_MS);
        this.onOpen?.();
      };

      const handleEvent = (event) => {
        if (myGen !== generation || source !== es) return;
        markOpenOnce();
        let frame;
        try {
          frame = JSON.parse(event.data);
        } catch {
          return;
        }
        this.onFrame?.(frame);
      };

      es.addEventListener("open", () => {
        markOpenOnce();
      });

      for (const eventName of ["hello_ok", "deliver", "sync_done", "error"]) {
        es.addEventListener(eventName, handleEvent);
      }

      es.addEventListener("error", () => {
        if (myGen !== generation || source !== es) return;
        const wasOpen = isOpen;
        isOpen = false;
        stopPing();
        source = null;
        try {
          es.close();
        } catch {
          /* ignore */
        }

        if (!wasOpen) {
          // Could be HTTP 401 (bad token) or an offline/unreachable server.
          checkAuthAfterError(myGen, session.token);
        } else {
          this.onClose?.();
        }
      });
    },

    disconnect() {
      generation += 1;
      isOpen = false;
      activeToken = null;
      stopPing();
      const old = source;
      source = null;
      if (old) {
        try {
          old.close();
        } catch {
          /* ignore */
        }
      }
    },

    send(frame) {
      if (!isOpen || !activeToken) {
        return false;
      }
      const myGen = generation;
      const token = activeToken;

      fetch("/sse/send", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${token}`,
        },
        body: JSON.stringify(frame),
        cache: "no-store",
      })
        .then(async (res) => {
          if (myGen !== generation) return;
          let body = null;
          try {
            body = await res.json();
          } catch {
            body = null;
          }

          if (res.ok && body) {
            this.onFrame?.(body);
            return;
          }

          if (res.status === 401) {
            this.disconnect();
            this.onFrame?.({
              type: "error",
              code: "unauthenticated",
              message: body?.error?.message || "Session expired",
            });
            return;
          }

          this.onFrame?.({
            type: "error",
            code: body?.error?.code || "internal_error",
            message: body?.error?.message || `Send failed (HTTP ${res.status})`,
            ref_id: frame.id,
          });
        })
        .catch(() => {
          // Network failure: item remains in outbox and will be resent after sync_done.
          if (myGen !== generation) return;
          if (source) {
            isOpen = false;
            stopPing();
            try {
              source.close();
            } catch {
              /* ignore */
            }
            source = null;
            this.onClose?.();
          }
        });

      return true;
    },
  };

  return transport;
}
