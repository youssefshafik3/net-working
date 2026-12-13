/**
 * client/js/transport-ws.js -- Protocol A (WebSocket + JSON) browser transport.
 *
 * Exposes the same transport interface as transport-sse.js:
 *   - connect()      start a fresh WebSocket (discarding any stale one first)
 *   - disconnect()   close cleanly without triggering reconnect callbacks
 *   - send(frame)    send a JSON frame if open; returns true/false
 *   - callbacks:     onOpen, onFrame, onClose
 */

function buildWsUrl() {
  const proto = globalThis.location.protocol === "https:" ? "wss:" : "ws:";
  return `${proto}//${globalThis.location.host}/ws`;
}

export function createWsTransport({ getHello, onOpen, onFrame, onClose } = {}) {
  let socket = null;
  let generation = 0;

  const transport = {
    protocol: "ws",
    onOpen: onOpen || null,
    onFrame: onFrame || null,
    onClose: onClose || null,

    connect() {
      // Discard any previous socket so late close events from it are ignored.
      this.disconnect();
      const myGen = ++generation;

      const hello = getHello?.();
      if (!hello) {
        this.onFrame?.({
          type: "error",
          code: "unauthenticated",
          message: "Missing login session",
        });
        return;
      }

      const ws = new WebSocket(buildWsUrl());
      socket = ws;

      ws.addEventListener("open", () => {
        if (myGen !== generation || socket !== ws) return;
        try {
          ws.send(JSON.stringify(hello));
        } catch {
          ws.close();
          return;
        }
        this.onOpen?.();
      });

      ws.addEventListener("message", (event) => {
        if (myGen !== generation || socket !== ws) return;
        let frame;
        try {
          frame = JSON.parse(event.data);
        } catch {
          return;
        }
        this.onFrame?.(frame);
      });

      ws.addEventListener("close", () => {
        if (myGen !== generation || socket !== ws) return;
        socket = null;
        this.onClose?.();
      });

      ws.addEventListener("error", () => {
        if (myGen !== generation || socket !== ws) return;
        try {
          ws.close();
        } catch {
          /* ignore */
        }
      });
    },

    disconnect() {
      generation += 1;
      const old = socket;
      socket = null;
      if (old) {
        try {
          old.close();
        } catch {
          /* ignore */
        }
      }
    },

    send(frame) {
      if (!socket || socket.readyState !== WebSocket.OPEN) {
        return false;
      }
      try {
        socket.send(JSON.stringify(frame));
        return true;
      } catch {
        return false;
      }
    },
  };

  return transport;
}
