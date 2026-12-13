/**
 * client/js/ui.js -- Pure DOM renderer for the chat application.
 *
 * Knows nothing about WebSocket, SSE, or fetch. Every user-provided string
 * (usernames, group names, message bodies, error messages) is written strictly
 * with textContent (never innerHTML) so messages appear verbatim and safely.
 */

function formatTime(ts) {
  if (!Number.isFinite(ts) || ts <= 0) return "";
  try {
    const d = new Date(ts);
    return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  } catch {
    return "";
  }
}

export function createUi(doc = document) {
  const el = {
    connBanner: doc.getElementById("conn-banner"),
    toast: doc.getElementById("toast"),

    authScreen: doc.getElementById("auth-screen"),
    tabLogin: doc.getElementById("tab-login"),
    tabRegister: doc.getElementById("tab-register"),
    authForm: doc.getElementById("auth-form"),
    authUsername: doc.getElementById("auth-username"),
    authPassword: doc.getElementById("auth-password"),
    authFeedback: doc.getElementById("auth-feedback"),
    authSubmit: doc.getElementById("auth-submit"),
    transportWs: doc.getElementById("transport-ws"),
    transportSse: doc.getElementById("transport-sse"),

    chatScreen: doc.getElementById("chat-screen"),
    meUsername: doc.getElementById("me-username"),
    protocolBadge: doc.getElementById("protocol-badge"),
    topbarTransport: doc.getElementById("topbar-transport"),
    btnRefresh: doc.getElementById("btn-refresh"),
    btnLogout: doc.getElementById("btn-logout"),

    usersCount: doc.getElementById("users-count"),
    usersList: doc.getElementById("users-list"),
    usersEmpty: doc.getElementById("users-empty"),
    groupsList: doc.getElementById("groups-list"),
    groupsEmpty: doc.getElementById("groups-empty"),
    btnNewGroup: doc.getElementById("btn-new-group"),

    chatEmptyState: doc.getElementById("chat-empty-state"),
    chatActiveView: doc.getElementById("chat-active-view"),
    btnBack: doc.getElementById("btn-back"),
    chatTitle: doc.getElementById("chat-title"),
    chatSubtitle: doc.getElementById("chat-subtitle"),
    chatKindPill: doc.getElementById("chat-kind-pill"),
    messageList: doc.getElementById("message-list"),

    composerForm: doc.getElementById("composer-form"),
    messageInput: doc.getElementById("message-input"),
    charCounter: doc.getElementById("char-counter"),
    btnSend: doc.getElementById("btn-send"),

    groupModal: doc.getElementById("group-modal"),
    groupForm: doc.getElementById("group-form"),
    groupNameInput: doc.getElementById("group-name-input"),
    groupMembersList: doc.getElementById("group-members-list"),
    groupFeedback: doc.getElementById("group-feedback"),
    btnCloseModal: doc.getElementById("btn-close-modal"),
    btnCancelGroup: doc.getElementById("btn-cancel-group"),
    btnCreateGroup: doc.getElementById("btn-create-group"),
  };

  let toastTimer = null;

  function showToast(message, durationMs = 4000) {
    if (!el.toast) return;
    el.toast.textContent = message;
    el.toast.classList.remove("hidden");
    if (toastTimer !== null) clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
      el.toast.classList.add("hidden");
      toastTimer = null;
    }, durationMs);
  }

  function showAuthScreen({ mode = "login", transport = "ws" } = {}) {
    el.authScreen.classList.remove("hidden");
    el.chatScreen.classList.add("hidden");
    el.connBanner.classList.add("hidden");
    setAuthMode(mode);
    setSelectedTransport(transport);
  }

  function setAuthMode(mode) {
    const isRegister = mode === "register";
    el.tabLogin.classList.toggle("active", !isRegister);
    el.tabLogin.setAttribute("aria-selected", String(!isRegister));
    el.tabRegister.classList.toggle("active", isRegister);
    el.tabRegister.setAttribute("aria-selected", String(isRegister));
    el.authSubmit.textContent = isRegister ? "Create Account" : "Log In";
    el.authPassword.setAttribute("autocomplete", isRegister ? "new-password" : "current-password");
    setAuthFeedback("");
  }

  function setAuthFeedback(message, isSuccess = false) {
    if (!message) {
      el.authFeedback.textContent = "";
      el.authFeedback.classList.add("hidden");
      el.authFeedback.classList.remove("success");
      return;
    }
    el.authFeedback.textContent = message;
    el.authFeedback.classList.remove("hidden");
    el.authFeedback.classList.toggle("success", isSuccess);
  }

  function setSelectedTransport(transport) {
    if (transport === "sse") {
      el.transportSse.checked = true;
    } else {
      el.transportWs.checked = true;
    }
    el.topbarTransport.value = transport === "sse" ? "sse" : "ws";
    el.protocolBadge.textContent = transport === "sse" ? "SSE" : "WS";
    el.protocolBadge.classList.toggle("sse", transport === "sse");
  }

  function getSelectedAuthTransport() {
    return el.transportSse.checked ? "sse" : "ws";
  }

  function showChatScreen({ username, transport }) {
    el.authScreen.classList.add("hidden");
    el.chatScreen.classList.remove("hidden");
    el.connBanner.classList.remove("hidden");
    el.meUsername.textContent = username;
    setSelectedTransport(transport);
  }

  function setMobileChatOpen(isOpen) {
    el.chatScreen.classList.toggle("chat-open", Boolean(isOpen));
  }

  function buildConvItem({ name, preview, dotClass, active, unread, onClick }) {
    const li = doc.createElement("li");
    const btn = doc.createElement("button");
    btn.type = "button";
    btn.className = "conv-item" + (active ? " active" : "");

    const main = doc.createElement("span");
    main.className = "conv-main";

    const dot = doc.createElement("span");
    dot.className = `status-dot ${dotClass}`;
    dot.setAttribute("aria-hidden", "true");

    const textWrap = doc.createElement("span");
    textWrap.className = "conv-text";

    const nameEl = doc.createElement("span");
    nameEl.className = "conv-name";
    nameEl.textContent = name;

    const previewEl = doc.createElement("span");
    previewEl.className = "conv-preview";
    previewEl.textContent = preview;

    textWrap.append(nameEl, previewEl);
    main.append(dot, textWrap);
    btn.append(main);

    if (unread > 0) {
      const badge = doc.createElement("span");
      badge.className = "unread-badge";
      badge.textContent = String(unread);
      btn.append(badge);
    }

    btn.addEventListener("click", onClick);
    li.append(btn);
    return li;
  }

  function renderSidebar({
    meId,
    users,
    groups,
    activeKey,
    unreadByKey,
    lastPreviewByKey,
    onSelectConversation,
  }) {
    const otherUsers = users.filter((u) => u.id !== meId);
    el.usersCount.textContent = String(otherUsers.length);
    el.usersList.replaceChildren();
    el.usersEmpty.classList.toggle("hidden", otherUsers.length > 0);

    for (const u of otherUsers) {
      const key = `dm:${u.id}`;
      const preview = lastPreviewByKey.get(key) || (u.online ? "Online" : "Offline");
      el.usersList.append(
        buildConvItem({
          name: u.username,
          preview,
          dotClass: u.online ? "online" : "offline",
          active: activeKey === key,
          unread: unreadByKey.get(key) || 0,
          onClick: () => onSelectConversation({ kind: "dm", target: u.id, key }),
        })
      );
    }

    el.groupsList.replaceChildren();
    el.groupsEmpty.classList.toggle("hidden", groups.length > 0);

    for (const g of groups) {
      const key = `group:${g.id}`;
      const memberCount = Array.isArray(g.member_ids) ? g.member_ids.length : 0;
      const preview = lastPreviewByKey.get(key) || `${memberCount} members`;
      el.groupsList.append(
        buildConvItem({
          name: g.name,
          preview,
          dotClass: "group",
          active: activeKey === key,
          unread: unreadByKey.get(key) || 0,
          onClick: () => onSelectConversation({ kind: "group", target: g.id, key }),
        })
      );
    }
  }

  function renderActiveChat({ conversation, meId, messages, pending }) {
    if (!conversation) {
      el.chatEmptyState.classList.remove("hidden");
      el.chatActiveView.classList.add("hidden");
      return;
    }

    el.chatEmptyState.classList.add("hidden");
    el.chatActiveView.classList.remove("hidden");

    el.chatTitle.textContent = conversation.title;
    el.chatSubtitle.textContent = conversation.subtitle;
    el.chatKindPill.textContent = conversation.kind === "group" ? "Group" : "DM";

    el.messageList.replaceChildren();

    if (messages.length === 0 && pending.length === 0) {
      const empty = doc.createElement("p");
      empty.className = "msg-empty";
      empty.textContent = "No messages yet. Say hello!";
      el.messageList.append(empty);
      return;
    }

    const fragment = doc.createDocumentFragment();

    for (const m of messages) {
      const isMine = m.sender === meId;
      const row = doc.createElement("div");
      row.className = "msg-row " + (isMine ? "out" : "in");

      if (conversation.kind === "group" && !isMine) {
        const sender = doc.createElement("span");
        sender.className = "msg-sender";
        sender.textContent = m.sender_name || `User #${m.sender}`;
        row.append(sender);
      }

      const bubble = doc.createElement("div");
      bubble.className = "msg-bubble";

      const body = doc.createElement("p");
      body.className = "msg-text";
      body.setAttribute("dir", "auto");
      body.textContent = m.text;

      const meta = doc.createElement("div");
      meta.className = "msg-meta";
      const timeSpan = doc.createElement("span");
      timeSpan.textContent = formatTime(m.ts);
      const seqSpan = doc.createElement("span");
      seqSpan.textContent = `#${m.seq}`;
      meta.append(timeSpan, seqSpan);

      bubble.append(body, meta);
      row.append(bubble);
      fragment.append(row);
    }

    for (const item of pending) {
      const row = doc.createElement("div");
      row.className = "msg-row out pending";

      const bubble = doc.createElement("div");
      bubble.className = "msg-bubble";

      const body = doc.createElement("p");
      body.className = "msg-text";
      body.setAttribute("dir", "auto");
      body.textContent = item.text;

      const meta = doc.createElement("div");
      meta.className = "msg-meta";
      const statusSpan = doc.createElement("span");
      statusSpan.textContent = "Sending...";
      meta.append(statusSpan);

      bubble.append(body, meta);
      row.append(bubble);
      fragment.append(row);
    }

    el.messageList.append(fragment);
    el.messageList.scrollTop = el.messageList.scrollHeight;
  }

  function updateCharCounter(length, maxLen = 2000) {
    el.charCounter.textContent = `${length} / ${maxLen}`;
    el.charCounter.classList.toggle("over", length > maxLen);
  }

  function openGroupModal(otherUsers) {
    el.groupNameInput.value = "";
    setGroupFeedback("");
    el.groupMembersList.replaceChildren();

    if (otherUsers.length === 0) {
      const p = doc.createElement("p");
      p.className = "empty-hint";
      p.textContent = "No other users available yet.";
      el.groupMembersList.append(p);
    } else {
      for (const u of otherUsers) {
        const label = doc.createElement("label");
        label.className = "member-check-row";

        const checkbox = doc.createElement("input");
        checkbox.type = "checkbox";
        checkbox.name = "member_ids";
        checkbox.value = String(u.id);

        const nameSpan = doc.createElement("span");
        nameSpan.textContent = u.username + (u.online ? " (online)" : "");

        label.append(checkbox, nameSpan);
        el.groupMembersList.append(label);
      }
    }

    el.groupModal.classList.remove("hidden");
    el.groupNameInput.focus();
  }

  function closeGroupModal() {
    el.groupModal.classList.add("hidden");
    setGroupFeedback("");
  }

  function setGroupFeedback(message) {
    if (!message) {
      el.groupFeedback.textContent = "";
      el.groupFeedback.classList.add("hidden");
      return;
    }
    el.groupFeedback.textContent = message;
    el.groupFeedback.classList.remove("hidden");
  }

  function getSelectedGroupMemberIds() {
    const checked = el.groupMembersList.querySelectorAll('input[type="checkbox"]:checked');
    return Array.from(checked).map((input) => Number(input.value));
  }

  return {
    el,
    showToast,
    showAuthScreen,
    setAuthMode,
    setAuthFeedback,
    setSelectedTransport,
    getSelectedAuthTransport,
    showChatScreen,
    setMobileChatOpen,
    renderSidebar,
    renderActiveChat,
    updateCharCounter,
    openGroupModal,
    closeGroupModal,
    setGroupFeedback,
    getSelectedGroupMemberIds,
  };
}
