/**
 * client/js/connection-banner.js -- the connection status banner (Member 2).
 *
 * Shows the phone's state in one slim bar so the user, and the TA, can see at
 * a glance whether messages are flowing. It only displays the status that
 * sync-client.js reports; it makes no decisions.
 *
 *   offline     "Offline. Waiting for the network..."
 *   connecting  "Connecting..."   (first time)   or   "Reconnecting..."
 *   online      "Online"          (replay finished: the phone is up to date)
 *
 * It does not depend on ui.js, so it works as soon as index.html has the
 * element below. The text is written with textContent, never innerHTML.
 *
 * ------------------------------------------------------------------------
 * 1. index.html: put this element at the top of <body>
 *
 *      <div id="conn-banner"></div>
 *
 * 2. style.css: paste this under a "Member 2" comment
 *
 *      #conn-banner {
 *        padding: 6px 12px;
 *        font-size: 14px;
 *        text-align: center;
 *        color: #fff;
 *        transition: background-color 0.2s;
 *      }
 *      #conn-banner[data-status="online"]     { background: #2e7d32; }
 *      #conn-banner[data-status="connecting"] { background: #b26a00; }
 *      #conn-banner[data-status="offline"]    { background: #c62828; }
 *
 * 3. app.js: feed it the status events of the sync client
 *
 *      import { createConnectionBanner } from "./connection-banner.js";
 *      const banner = createConnectionBanner(document.getElementById("conn-banner"));
 *      // inside the sync client's on(event) handler:
 *      if (event.type === "status") banner.setStatus(event.status);
 * ------------------------------------------------------------------------
 */

const KNOWN_STATUSES = ["offline", "connecting", "online"];

/**
 * The text for a status. `wasOnline` is true once the phone has been fully
 * online at least once, which turns "Connecting..." into "Reconnecting...".
 * Returns null for an unknown status.
 */
export function statusLabel(status, wasOnline = false) {
  switch (status) {
    case "online":
      return "Online";
    case "connecting":
      return wasOnline ? "Reconnecting..." : "Connecting...";
    case "offline":
      return "Offline. Waiting for the network...";
    default:
      return null;
  }
}

/**
 * Attach a banner to `element` (a DOM element, or null: then every call does
 * nothing, so a missing element never crashes the app). Starts as "offline",
 * the honest state before the first connection.
 */
export function createConnectionBanner(element) {
  let wasOnline = false;
  let current = null;

  function setStatus(status) {
    if (!KNOWN_STATUSES.includes(status)) return;
    if (status === "online") wasOnline = true;
    if (status === current) return;
    current = status;

    if (!element) return;
    element.setAttribute("data-status", status); // styled by CSS
    element.textContent = statusLabel(status, wasOnline);
  }

  if (element) {
    // role="status" makes screen readers announce changes politely.
    element.setAttribute("role", "status");
    element.setAttribute("aria-live", "polite");
  }
  setStatus("offline");

  return { setStatus, getStatus: () => current };
}
