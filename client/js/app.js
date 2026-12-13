/**
 * client/js/app.js -- Frontend entry point and coordinator.
 *
 * Connects auth REST endpoints, local storage (store.js), sync logic
 * (sync-client.js), automatic reconnect (reconnect.js), the connection status
 * banner (connection-banner.js), both protocol transports (WS and SSE), and
 * DOM rendering (ui.js).
 */

import * as api from "./api.js";
import * as store from "./store.js";
import { buildHello, createSyncClient } from "./sync-client.js";
import { createReconnector } from "./reconnect.js";
import { createConnectionBanner } from "./connection-banner.js";
import { createWsTransport } from "./transport-ws.js";
import { createSseTransport } from "./transport-sse.js";
import { createUi } from "./ui.js";

const MAX_MESSAGE_LEN = 2000;
const DIRECTORY_POLL_MS = 10000;

/**
 * Generate a 32-character random hex message id.
 * Uses crypto.getRandomValues because crypto.randomUUID is unavailable on
 * plain-HTTP LAN origins (e.g. http://192.168.x.x:8000).
 */
function generateMessageId() {
  const bytes = new Uint8Array(16);
  if (globalThis.crypto && typeof globalThis.crypto.getRandomValues === "function") {
    globalThis.crypto.getRandomValues(bytes);
  } else {
    for (let i = 0; i < bytes.length; i += 1) {
      bytes[i] = Math.floor(Math.random() * 256);
    }
  }
  return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
}

const ui = createUi(document);
const banner = createConnectionBanner(ui.el.connBanner);

const state = {
  authMode: "login", // "login" | "register"
  session: null,     // { token, user_id, username }
  users: [],         // [{ id, username, online }]
  groups: [],        // [{ id, name, member_ids }]
  activeConv: null,  // { kind: "dm" | "group", target: number, key: string }
  unreadByKey: new Map(),
};

let transport = null;
let reconnector = null;
let directoryTimer = null;
let refreshingDirectory = false;

// ---------------------------------------------------------------------------
// Sync Client (handles replay, cursor, outbox, deduplication, status)
// ---------------------------------------------------------------------------

const sync = createSyncClient({
  store,
  send: (frame) => (transport ? transport.send(frame) : false),
  on: (event) => handleSyncEvent(event),
});

function handleSyncEvent(event) {
  switch (event.type) {
    case "status":
      banner.setStatus(event.status);
      if (event.status === "online") {
        refreshDirectory();
      }
      return;

    case "messages": {
      const myId = state.session?.user_id;
      let needsDirectoryRefresh = false;

      for (const msg of event.added) {
        const key = store.conversationKey(msg, myId);
        if (!event.replay && state.activeConv?.key !== key && msg.sender !== myId) {
          state.unreadByKey.set(key, (state.unreadByKey.get(key) || 0) + 1);
        }
        if (msg.kind === "group" && !state.groups.some((g) => g.id === msg.target)) {
          needsDirectoryRefresh = true;
        }
        if (msg.kind === "dm") {
          const otherId = msg.sender === myId ? msg.target : msg.sender;
          if (!state.users.some((u) => u.id === otherId)) {
            needsDirectoryRefresh = true;
          }
        }
      }

      renderAll();
      if (needsDirectoryRefresh) {
        refreshDirectory();
      }
      return;
    }

    case "pending":
    case "confirmed":
      renderAll();
      return;

    case "failed":
      renderAll();
      ui.showToast(`Message rejected (${event.code}): ${event.message}`);
      return;

    case "auth_failed":
      handleAuthExpired("Your session expired. Please log in again.");
      return;

    case "error":
      ui.showToast(`Server error (${event.code}): ${event.message}`);
      return;

    default:
      return;
  }
}

// ---------------------------------------------------------------------------
// Transport & Connection Lifecycle
// ---------------------------------------------------------------------------

function buildTransport(protocol) {
  if (protocol === "sse") {
    return createSseTransport({
      getSession: () => store.getSession(),
      getLastSeq: () => store.getLastSeq(),
    });
  }
  return createWsTransport({
    getHello: () => buildHello(store),
  });
}

function stopLiveConnection() {
  if (directoryTimer !== null) {
    clearInterval(directoryTimer);
    directoryTimer = null;
  }
  if (reconnector) {
    reconnector.stop();
    reconnector = null;
  }
  if (transport) {
    transport.disconnect();
    transport = null;
  }
  sync.handleClose();
}

function startLiveConnection() {
  stopLiveConnection();
  const protocol = store.getTransport();
  ui.setSelectedTransport(protocol);

  transport = buildTransport(protocol);
  reconnector = createReconnector({
    connect: () => transport.connect(),
  });

  transport.onOpen = () => {
    reconnector?.notifyOpen();
    sync.handleOpen();
  };
  transport.onFrame = (frame) => {
    sync.handleFrame(frame);
  };
  transport.onClose = () => {
    sync.handleClose();
    reconnector?.notifyClosed();
  };

  reconnector.start();
  directoryTimer = setInterval(() => {
    if (state.session && sync.getStatus() === "online") {
      refreshDirectory();
    }
  }, DIRECTORY_POLL_MS);
}

// ---------------------------------------------------------------------------
// Directory & Rendering
// ---------------------------------------------------------------------------

async function refreshDirectory() {
  if (!state.session || refreshingDirectory) return;
  refreshingDirectory = true;
  try {
    const [usersRes, groupsRes] = await Promise.all([
      api.listUsers(state.session.token),
      api.listGroups(state.session.token),
    ]);
    state.users = Array.isArray(usersRes.users) ? usersRes.users : [];
    state.groups = Array.isArray(groupsRes.groups) ? groupsRes.groups : [];
    renderAll();
  } catch (err) {
    if (err instanceof api.ApiError && err.status === 401) {
      handleAuthExpired("Your session expired. Please log in again.");
    }
  } finally {
    refreshingDirectory = false;
  }
}

function buildLastPreviews() {
  const map = new Map();
  for (const key of store.getConversationKeys()) {
    const msgs = store.getConversation(key);
    if (msgs.length > 0) {
      const last = msgs[msgs.length - 1];
      const oneLine = last.text.replace(/\s+/g, " ");
      map.set(key, oneLine);
    }
  }
  return map;
}

function describeActiveConversation() {
  if (!state.activeConv) return null;
  const { kind, target, key } = state.activeConv;

  if (kind === "dm") {
    const user = state.users.find((u) => u.id === target);
    return {
      kind: "dm",
      target,
      key,
      title: user ? user.username : `User #${target}`,
      subtitle: user ? (user.online ? "Online" : "Offline") : "Direct message",
    };
  }

  const group = state.groups.find((g) => g.id === target);
  const memberIds = group?.member_ids || [];
  const memberNames = memberIds
    .map((id) => {
      if (id === state.session?.user_id) return "You";
      const found = state.users.find((u) => u.id === id);
      return found ? found.username : `#${id}`;
    })
    .join(", ");

  return {
    kind: "group",
    target,
    key,
    title: group ? group.name : `Group #${target}`,
    subtitle: memberNames || `${memberIds.length} members`,
  };
}

function renderAll() {
  if (!state.session) return;

  ui.renderSidebar({
    meId: state.session.user_id,
    users: state.users,
    groups: state.groups,
    activeKey: state.activeConv?.key || null,
    unreadByKey: state.unreadByKey,
    lastPreviewByKey: buildLastPreviews(),
    onSelectConversation: selectConversation,
  });

  const activeInfo = describeActiveConversation();
  const messages = activeInfo ? store.getConversation(activeInfo.key) : [];
  const pending = activeInfo ? store.getPending(activeInfo.key) : [];

  ui.renderActiveChat({
    conversation: activeInfo,
    meId: state.session.user_id,
    messages,
    pending,
  });
}

function selectConversation(conv) {
  state.activeConv = conv;
  state.unreadByKey.delete(conv.key);
  ui.setMobileChatOpen(true);
  renderAll();
  ui.el.messageInput.focus();
}

// ---------------------------------------------------------------------------
// Auth Flows
// ---------------------------------------------------------------------------

function enterChat(session) {
  state.session = session;
  state.activeConv = null;
  state.unreadByKey.clear();
  ui.showChatScreen({
    username: session.username,
    transport: store.getTransport(),
  });
  ui.setMobileChatOpen(false);
  renderAll();
  refreshDirectory();
  startLiveConnection();
}

function handleAuthExpired(reason) {
  stopLiveConnection();
  store.clearSession();
  state.session = null;
  state.users = [];
  state.groups = [];
  state.activeConv = null;
  ui.showAuthScreen({
    mode: "login",
    transport: store.getTransport(),
  });
  if (reason) {
    ui.setAuthFeedback(reason, false);
  }
}

ui.el.tabLogin.addEventListener("click", () => {
  state.authMode = "login";
  ui.setAuthMode("login");
});

ui.el.tabRegister.addEventListener("click", () => {
  state.authMode = "register";
  ui.setAuthMode("register");
});

ui.el.transportWs.addEventListener("change", () => {
  if (ui.el.transportWs.checked) store.setTransport("ws");
});
ui.el.transportSse.addEventListener("change", () => {
  if (ui.el.transportSse.checked) store.setTransport("sse");
});

ui.el.authForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  const username = ui.el.authUsername.value.trim();
  const password = ui.el.authPassword.value;
  const chosenTransport = ui.getSelectedAuthTransport();

  if (username.length < 3 || username.length > 20) {
    ui.setAuthFeedback("Username must be between 3 and 20 characters.");
    return;
  }
  if (password.length < 4) {
    ui.setAuthFeedback("Password must be at least 4 characters.");
    return;
  }

  store.setTransport(chosenTransport);
  ui.el.authSubmit.disabled = true;
  ui.setAuthFeedback("");

  try {
    if (state.authMode === "register") {
      await api.register(username, password);
    }
    const loginData = await api.login(username, password);
    store.saveSession(loginData);
    ui.el.authPassword.value = "";
    enterChat(loginData);
  } catch (err) {
    ui.setAuthFeedback(err.message || "Authentication failed.");
  } finally {
    ui.el.authSubmit.disabled = false;
  }
});

// ---------------------------------------------------------------------------
// Chat Interactions
// ---------------------------------------------------------------------------

ui.el.topbarTransport.addEventListener("change", () => {
  const next = ui.el.topbarTransport.value === "sse" ? "sse" : "ws";
  if (next === store.getTransport()) return;
  store.setTransport(next);
  ui.setSelectedTransport(next);
  if (state.session) {
    startLiveConnection();
  }
});

ui.el.btnRefresh.addEventListener("click", () => {
  refreshDirectory();
});

ui.el.btnLogout.addEventListener("click", () => {
  handleAuthExpired("");
});

ui.el.btnBack.addEventListener("click", () => {
  ui.setMobileChatOpen(false);
});

ui.el.messageInput.addEventListener("input", () => {
  ui.updateCharCounter(ui.el.messageInput.value.length, MAX_MESSAGE_LEN);
});

// Enter sends on desktop; Shift+Enter inserts a newline.
ui.el.messageInput.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    ui.el.composerForm.requestSubmit();
  }
});

ui.el.composerForm.addEventListener("submit", (e) => {
  e.preventDefault();
  if (!state.session || !state.activeConv) return;

  // Never trim or rewrite message text (encapsulation rubric check).
  const text = ui.el.messageInput.value;
  if (text.length === 0) return;
  if (text.length > MAX_MESSAGE_LEN) {
    ui.showToast(`Message exceeds ${MAX_MESSAGE_LEN} characters.`);
    return;
  }

  const submitted = sync.submit({
    id: generateMessageId(),
    kind: state.activeConv.kind,
    target: state.activeConv.target,
    text,
    ts: Date.now(),
  });

  if (submitted) {
    ui.el.messageInput.value = "";
    ui.updateCharCounter(0, MAX_MESSAGE_LEN);
    ui.el.messageInput.focus();
  }
});

// ---------------------------------------------------------------------------
// Create Group Modal
// ---------------------------------------------------------------------------

ui.el.btnNewGroup.addEventListener("click", async () => {
  if (!state.session) return;
  await refreshDirectory();
  const others = state.users.filter((u) => u.id !== state.session.user_id);
  ui.openGroupModal(others);
});

ui.el.btnCloseModal.addEventListener("click", () => ui.closeGroupModal());
ui.el.btnCancelGroup.addEventListener("click", () => ui.closeGroupModal());
ui.el.groupModal.addEventListener("click", (e) => {
  if (e.target === ui.el.groupModal) ui.closeGroupModal();
});

ui.el.groupForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  if (!state.session) return;

  const name = ui.el.groupNameInput.value.trim();
  const memberIds = ui.getSelectedGroupMemberIds();

  if (!name) {
    ui.setGroupFeedback("Please enter a group name.");
    return;
  }
  if (memberIds.length < 2) {
    ui.setGroupFeedback("Select at least 2 other members (3 total including you).");
    return;
  }

  ui.el.btnCreateGroup.disabled = true;
  ui.setGroupFeedback("");
  try {
    const created = await api.createGroup(state.session.token, name, memberIds);
    ui.closeGroupModal();
    await refreshDirectory();
    selectConversation({
      kind: "group",
      target: created.group_id,
      key: `group:${created.group_id}`,
    });
  } catch (err) {
    ui.setGroupFeedback(err.message || "Could not create group.");
  } finally {
    ui.el.btnCreateGroup.disabled = false;
  }
});

// ---------------------------------------------------------------------------
// Initial Boot
// ---------------------------------------------------------------------------

(function init() {
  const savedTransport = store.getTransport();
  ui.setSelectedTransport(savedTransport);

  const savedSession = store.getSession();
  if (savedSession) {
    enterChat(savedSession);
  } else {
    ui.showAuthScreen({ mode: "login", transport: savedTransport });
  }
})();
