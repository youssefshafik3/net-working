/**
 * client/js/stats.js -- Polls GET /api/stats every 1000 ms and updates
 * client/stats.html live without reloading the page.
 */

const POLL_INTERVAL_MS = 1000;
const HISTORY_LEN = 30;

const el = {
  status: document.getElementById("stats-status"),
  updated: document.getElementById("stats-updated"),
  connTotal: document.getElementById("stat-conn-total"),
  connBreakdown: document.getElementById("stat-conn-breakdown"),
  msgRate: document.getElementById("stat-msg-rate"),
  msgTotal: document.getElementById("stat-msg-total"),
  bytesIn: document.getElementById("stat-bytes-in"),
  bytesOut: document.getElementById("stat-bytes-out"),
  uptime: document.getElementById("stat-uptime"),
  uptimeSec: document.getElementById("stat-uptime-sec"),
  sparkline: document.getElementById("sparkline"),
};

const rateHistory = new Array(HISTORY_LEN).fill(0);

function formatRate(bytesPerSec) {
  const value = Number(bytesPerSec) || 0;
  if (value >= 1024 * 1024) {
    return `${(value / (1024 * 1024)).toFixed(2)} MB/s`;
  }
  if (value >= 1024) {
    return `${(value / 1024).toFixed(2)} KB/s`;
  }
  return `${value.toFixed(1)} B/s`;
}

function formatUptime(totalSeconds) {
  const sec = Math.max(0, Math.floor(Number(totalSeconds) || 0));
  const h = Math.floor(sec / 3600);
  const m = Math.floor((sec % 3600) / 60);
  const s = sec % 60;
  return [h, m, s].map((v) => String(v).padStart(2, "0")).join(":");
}

function renderSparkline() {
  if (!el.sparkline) return;
  const maxVal = Math.max(1, ...rateHistory);
  el.sparkline.replaceChildren();

  const frag = document.createDocumentFragment();
  for (const val of rateHistory) {
    const bar = document.createElement("div");
    bar.className = "spark-bar";
    const pct = Math.max(4, Math.round((val / maxVal) * 100));
    bar.style.height = `${pct}%`;
    bar.title = `${val.toFixed(2)} msg/s`;
    frag.append(bar);
  }
  el.sparkline.append(frag);
}

function renderSnapshot(data) {
  const active = data.active_connections || { total: 0, ws: 0, sse: 0 };
  const msgPerSec = Number(data.messages_per_sec) || 0;
  const msgTotal = Number(data.messages_total) || 0;
  const bytesIn = Number(data.bytes_in_per_sec) || 0;
  const bytesOut = Number(data.bytes_out_per_sec) || 0;
  const uptimeSec = Number(data.uptime_sec) || 0;

  el.connTotal.textContent = String(active.total);
  el.connBreakdown.textContent = `WS: ${active.ws} \u00B7 SSE: ${active.sse}`;
  el.msgRate.textContent = msgPerSec.toFixed(2);
  el.msgTotal.textContent = `Total stored: ${msgTotal}`;
  el.bytesIn.textContent = formatRate(bytesIn);
  el.bytesOut.textContent = formatRate(bytesOut);
  el.uptime.textContent = formatUptime(uptimeSec);
  el.uptimeSec.textContent = `${uptimeSec.toFixed(2)} s`;

  rateHistory.push(msgPerSec);
  if (rateHistory.length > HISTORY_LEN) {
    rateHistory.shift();
  }
  renderSparkline();

  el.status.textContent = "Live";
  el.status.classList.remove("error");
  el.updated.textContent = `Updated ${new Date().toLocaleTimeString()}`;
}

async function pollStats() {
  try {
    const res = await fetch("/api/stats", { cache: "no-store" });
    if (!res.ok) {
      throw new Error(`HTTP ${res.status}`);
    }
    const data = await res.json();
    renderSnapshot(data);
  } catch {
    el.status.textContent = "Server unreachable";
    el.status.classList.add("error");
  }
}

renderSparkline();
pollStats();
setInterval(pollStats, POLL_INTERVAL_MS);
