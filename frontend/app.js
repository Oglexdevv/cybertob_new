/* Cybertob Frontend JavaScript
 * Extracted from index.html for stricter CSP (no 'unsafe-inline' needed) */

// API base: use absolute URL from meta tag, fallback to window.location.origin
const API_BASE = (() => {
  const meta = document.querySelector('meta[name="api-domain"]');
  if (meta && meta.content) return meta.content;
  return window.location.origin;
})();

// Access token lives in memory only; the refresh token is an HttpOnly
// cookie the page can neither read nor forge. Nothing auth-related is
// written to localStorage anymore.
let accessToken = null;
let currentUser = null;
let authMode = "login";
// Show the web-search disclosure once per page load on the first live
// search answer. Deliberately not persisted: it is UI state, not data,
// and localStorage must never hold anything credential-adjacent.
let searchNoticeShown = false;
// 'user' or 'admin'. Read from the server, never trusted for anything the
// backend enforces; it only decides whether the Admin link is visible.
let currentRole = "user";

// Phase 2C: null means "the server has not answered yet". Only an explicit
// false opens the welcome guide, so a missing field can never surprise an
// existing account with a first-run screen.
let onboardingSeen = null;
let welcomeShownThisSession = false;

// Slice 2: the chat currently on screen, plus the cached sidebar list.
let currentConversationId = null;
let conversationsCache = [];
let showArchived = false;
let threadSearchTimer = null;

// Per-message regeneration context, kept out of the DOM.
const regenerateContext = new WeakMap();

// First-login 2FA setup state. The enrollment token is held only in
// memory and is never written to localStorage; a page reload simply
// sends the user back to the login form for a fresh token.
let enrollmentToken = null;
let backupContinuation = null;

// One-time cleanup for sessions created by the pre-cookie frontend: the
// old refresh token is a real credential and would otherwise stay valid
// server-side for days, so revoke it before erasing local storage.
(function purgeLegacyStoredTokens() {
  try {
    const legacyRefresh = localStorage.getItem("cybertob_refresh");
    localStorage.removeItem("cybertob_access");
    localStorage.removeItem("cybertob_refresh");
    localStorage.removeItem("cybertob_user");
    if (legacyRefresh) {
      fetch(API_BASE + "/logout", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "include",
        body: JSON.stringify({ refresh_token: legacyRefresh }),
        keepalive: true,
      }).catch(() => {});
    }
  } catch {
    // localStorage can be blocked; the app works without it.
  }
})();

async function apiFetch(path, options = {}, retry = true) {
  const headers = options.headers || {};
  if (accessToken) headers["Authorization"] = "Bearer " + accessToken;
  if (options.body && !(options.body instanceof FormData)) {
    headers["Content-Type"] = "application/json";
  }
  // The daily message quota follows the user's local midnight, not the
  // server's UTC midnight. getTimezoneOffset() is minutes *behind* UTC
  // (UTC+2 -> -120), so the sign is flipped for the server.
  headers["X-Client-UTC-Offset"] = String(-new Date().getTimezoneOffset());

  const res = await fetch(API_BASE + path, {
    ...options,
    headers,
    credentials: "include",
  });

  if (res.status === 401 && retry && res.headers.get("X-2FA-Required") !== "true") {
    const refreshed = await tryRefresh();
    if (refreshed) return apiFetch(path, options, false);
    logout();
    throw new Error("Session expired. Please log in again.");
  }

  return res;
}

async function tryRefresh() {
  try {
    const res = await fetch(API_BASE + "/refresh", {
      method: "POST",
      credentials: "include",
    });
    if (!res.ok) return false;
    const data = await res.json();
    accessToken = data.access_token;
    if (data.username) currentUser = data.username;
    currentRole = data.role || "user";
    updateRoleUi();
    return true;
  } catch {
    return false;
  }
}

function switchTab(mode) {
  authMode = mode;
  document.getElementById("tab-login").classList.toggle("active", mode === "login");
  document.getElementById("tab-signup").classList.toggle("active", mode === "signup");
  document.getElementById("auth-submit").textContent = mode === "login" ? "Log in" : "Create account";
  document.getElementById("password").autocomplete = mode === "login" ? "current-password" : "new-password";
  document.getElementById("password-hint").textContent =
    mode === "signup" ? "At least 12 characters." : "";
  document.getElementById("invite-code-field").classList.toggle("hidden", mode !== "signup");
  document.getElementById("enrollment-panel")?.classList.add("hidden");
  document.getElementById("auth-form")?.classList.remove("hidden");
  document.querySelector(".auth-tabs")?.classList.remove("hidden");
  reset2FAChallenge();
  hideAuthError();
  // Turnstile widget is rendered explicitly via initTurnstile()
  // No need to re-render on tab switch
}

// Get Turnstile token from the explicit render widget
function getTurnstileToken() {
  // Explicit render: use turnstile.getResponse with widget ID
  if (typeof turnstile !== "undefined" && turnstileWidgetId !== null) {
    return turnstile.getResponse(turnstileWidgetId) || "";
  }
  // Fallback: hidden input (for any legacy implicit render)
  const hiddenInput = document.querySelector('input[name="cf-turnstile-response"]');
  if (hiddenInput && hiddenInput.value) {
    return hiddenInput.value;
  }
  return "";
}

function showAuthError(msg) {
  const el = document.getElementById("auth-error");
  el.textContent = msg;
  el.classList.remove("hidden");
}
function hideAuthError() {
  document.getElementById("auth-error").classList.add("hidden");
}

async function handleAuthSubmit(event) {
  event.preventDefault();
  hideAuthError();
  const username = document.getElementById("username").value.trim();
  const password = document.getElementById("password").value;
  const submitBtn = document.getElementById("auth-submit");
  submitBtn.disabled = true;

  // Get Turnstile token if widget is present
  const turnstileToken = getTurnstileToken();

  // If Turnstile is enabled and no token, show error. Distinguish "not
  // loaded" from "not completed": a blank widget and "complete the captcha"
  // sent people in circles when the script itself was blocked.
  const turnstileEnabled = !document.getElementById("turnstile-widget").classList.contains("hidden");
  if (turnstileEnabled && !turnstileToken) {
    const container = document.getElementById("turnstile-container");
    const failed = container && container.dataset.failed === "1";
    showAuthError(
      failed
        ? "Human verification could not load. Please refresh the page."
        : "Please complete the human verification check."
    );
    submitBtn.disabled = false;
    return false;
  }

  try {
    if (authMode === "signup") {
      const inviteCode = document.getElementById("invite-code").value.trim();
      const res = await fetch(API_BASE + "/signup", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "include",
        body: JSON.stringify({ username, password, invite_code: inviteCode, turnstile_token: turnstileToken }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Signup failed");
    }

    const loginRes = await fetch(API_BASE + "/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      credentials: "include",
      body: JSON.stringify({ username, password, turnstile_token: turnstileToken }),
    });
    const loginData = await loginRes.json();

    if (!loginRes.ok) throw new Error(loginData.detail || "Login failed");

    accessToken = loginData.access_token;
    currentUser = loginData.username || username;
    currentRole = loginData.role || "user";

    enterChatView();
  } catch (err) {
    // A TypeError here is a fetch that never reached the server (offline,
    // DNS, or a security policy blocking api.cybertob.com). "Failed to
    // fetch" is not something a visitor can act on.
    showAuthError(
      err instanceof TypeError
        ? "Could not reach the server. Please refresh the page and try again."
        : err.message
    );
  } finally {
    // Reset Turnstile token after every attempt (single-use) - ALWAYS runs
    if (typeof turnstile !== "undefined" && turnstileWidgetId !== null) {
      try {
        turnstile.reset(turnstileWidgetId);
      } catch (e) {
        // Ignore reset errors
      }
    }
    submitBtn.disabled = false;
  }
  return false;
}

function show2FAChallenge() {
  // Hide password field, show 2FA code field
  const passwordField = document.getElementById("password").parentElement;
  passwordField.classList.add("hidden");

  const totpField = document.getElementById("totp-field");
  if (totpField) {
    totpField.classList.remove("hidden");
  } else {
    // Create 2FA field dynamically
    const fieldDiv = document.createElement("div");
    fieldDiv.className = "field";
    fieldDiv.id = "totp-field";
    fieldDiv.innerHTML = `
      <label for="totp-code">2FA Code or Backup Code</label>
      <input id="totp-code" type="text" autocomplete="one-time-code" maxlength="8" pattern="[0-9]{6}|[A-Za-z0-9]{8}" placeholder="123456 or ABCD2345" />
      <div class="hint">Enter the 6-digit code from your authenticator app, or one 8-character backup code</div>
    `;
    document.getElementById("auth-form").insertBefore(fieldDiv, document.getElementById("auth-submit"));
  }
  document.getElementById("auth-submit").textContent = "Verify";
  document.getElementById("totp-code")?.focus();
}

function reset2FAChallenge() {
  const passwordField = document.getElementById("password").parentElement;
  passwordField.classList.remove("hidden");
  const totpField = document.getElementById("totp-field");
  if (totpField) totpField.classList.add("hidden");
  document.getElementById("auth-submit").textContent = authMode === "login" ? "Log in" : "Create account";
}

// ── First-login 2FA enrollment ────────────────────────────────────────
//
// An invited account starts with a password but no authenticator. The
// server answers the first login with a 202 and a 10-minute enrollment
// token; no access token or refresh cookie exists until the user proves
// the new authenticator with a 6-digit code.

async function startEnrollment(token) {
  enrollmentToken = token;
  try {
    const res = await fetch(API_BASE + "/login/enroll/start", {
      method: "POST",
      headers: { "Authorization": "Bearer " + token },
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "Could not start 2FA setup");

    document.getElementById("auth-form").classList.add("hidden");
    document.querySelector(".auth-tabs").classList.add("hidden");
    document.getElementById("auth-error").classList.add("hidden");
    document.getElementById("enrollment-panel").classList.remove("hidden");
    document.getElementById("enroll-qr").src = data.qr_code;
    document.getElementById("enroll-secret").textContent = data.secret;
    document.getElementById("enroll-code").value = "";
    document.getElementById("enroll-error").classList.add("hidden");
    document.getElementById("enroll-code").focus();
  } catch (err) {
    enrollmentToken = null;
    showAuthError(err.message);
  }
}

function cancelEnrollment() {
  enrollmentToken = null;
  document.getElementById("enrollment-panel")?.classList.add("hidden");
  document.getElementById("auth-form")?.classList.remove("hidden");
  document.querySelector(".auth-tabs")?.classList.remove("hidden");
  document.getElementById("enroll-error")?.classList.add("hidden");
  hideAuthError();
  reset2FAChallenge();
}

async function submitEnrollment() {
  const errorEl = document.getElementById("enroll-error");
  errorEl.classList.add("hidden");

  if (!enrollmentToken) {
    cancelEnrollment();
    showAuthError("Your 2FA setup session expired. Please log in again.");
    return;
  }

  const code = document.getElementById("enroll-code").value.trim();
  if (!/^\d{6}$/.test(code)) {
    errorEl.textContent = "Enter the 6-digit code from your authenticator app.";
    errorEl.classList.remove("hidden");
    return;
  }

  const btn = document.getElementById("enroll-submit");
  btn.disabled = true;
  try {
    const res = await fetch(API_BASE + "/login/enroll/verify", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "Authorization": "Bearer " + enrollmentToken,
      },
      credentials: "include",
      body: JSON.stringify({ totp_code: code }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "Could not enable 2FA");

    enrollmentToken = null;
    currentUser = data.username;
    currentRole = data.role || "user";
    const freshAccessToken = data.access_token;

    // Show the recovery codes before entering the chat view. The callback
    // runs only after the user confirms they have saved them.
    cancelEnrollment();
    showBackupCodes(data.backup_codes || [], () => {
      accessToken = freshAccessToken;
      enterChatView();
    });
  } catch (err) {
    errorEl.textContent = err.message;
    errorEl.classList.remove("hidden");
  } finally {
    btn.disabled = false;
  }
}

function showBackupCodes(codes, onContinue) {
  const list = document.getElementById("backup-codes-list");
  list.innerHTML = "";
  codes.forEach((code) => {
    const li = document.createElement("li");
    li.textContent = code;
    list.appendChild(li);
  });
  backupContinuation = typeof onContinue === "function" ? onContinue : null;
  document.getElementById("backup-modal").classList.remove("hidden");
}

function continueAfterBackupCodes() {
  document.getElementById("backup-modal").classList.add("hidden");
  const callback = backupContinuation;
  backupContinuation = null;
  if (callback) callback();
}

function hideBackupModal() {
  document.getElementById("backup-modal")?.classList.add("hidden");
  backupContinuation = null;
}

async function logout() {
  // Clear the page state first, then ask the server to revoke the refresh
  // token and expire the HttpOnly cookie. The page itself cannot delete an
  // HttpOnly cookie — only the server can.
  accessToken = null;
  currentUser = null;
  currentRole = "user";
  currentConversationId = null;
  conversationsCache = [];
  const threadList = document.getElementById("thread-list");
  if (threadList) threadList.innerHTML = "";
  closeMemoryViewer();
  closeKnowledgeViewer();
  closeAdminConsole();
  updateRoleUi();
  try {
    localStorage.removeItem("cybertob_access");
    localStorage.removeItem("cybertob_refresh");
    localStorage.removeItem("cybertob_user");
  } catch {}
  document.getElementById("chat-view").classList.remove("active");
  document.getElementById("auth-view").style.display = "flex";
  closeDrawer();
  hideBackupModal();
  cancelEnrollment();
  resetMessages();

  try {
    await fetch(API_BASE + "/logout", {
      method: "POST",
      credentials: "include",
    });
  } catch {
    // Offline / server unreachable: local logout still completed.
  }
}

// ── Mobile drawer ────────────────────────────────────────────────────
// On a phone the sidebar slides in over the chat. It stays in the DOM (and
// in the accessibility tree only while open) so logout is always reachable.
function openDrawer() {
  const sidebar = document.getElementById("sidebar");
  const backdrop = document.getElementById("drawer-backdrop");
  const menuBtn = document.getElementById("menu-btn");
  if (!sidebar) return;
  sidebar.classList.add("open");
  if (backdrop) backdrop.classList.remove("hidden");
  if (menuBtn) menuBtn.setAttribute("aria-expanded", "true");
}

function closeDrawer() {
  const sidebar = document.getElementById("sidebar");
  const backdrop = document.getElementById("drawer-backdrop");
  const menuBtn = document.getElementById("menu-btn");
  if (sidebar) sidebar.classList.remove("open");
  if (backdrop) backdrop.classList.add("hidden");
  if (menuBtn) menuBtn.setAttribute("aria-expanded", "false");
}

// On a phone, stealing focus pops the on-screen keyboard at moments the
// person did not ask for (page load, opening a chat, sending a message).
// Keep the keyboard out of the way until they tap an input or an example
// prompt; on desktop this is a no-op that still focuses normally.
function isCoarsePointer() {
  return typeof window.matchMedia === "function" &&
    window.matchMedia("(pointer: coarse)").matches;
}
function focusComposer() {
  if (isCoarsePointer()) return;
  const input = document.getElementById("message-input");
  if (input) input.focus();
}

// Keep the composer above the on-screen keyboard. visualViewport shrinks when
// the keyboard opens; mirror that height into --app-height so #chat-view
// (fixed on mobile) tracks it. Ignore heavy pinch-zoom only. Toggle a
// keyboard-open class so safe-area padding can be dropped (avoids an empty
// gap between the composer and the keyboard).
let lastAppHeight = 0;
// Set once the composer menus exist, so a layout change can re-anchor an open
// menu without this early function having to know about them.
let repositionMenusHook = null;
function updateAppHeight() {
  const vv = window.visualViewport;
  if (!vv || vv.scale > 1.1) return;
  const h = Math.round(vv.height);
  if (Math.abs(h - lastAppHeight) >= 4) {
    lastAppHeight = h;
    document.documentElement.style.setProperty("--app-height", h + "px");
    if (repositionMenusHook) repositionMenusHook();
  }
  const keyboardOpen = vv.height < window.innerHeight * 0.75;
  document.documentElement.classList.toggle("keyboard-open", keyboardOpen);
}
if (window.visualViewport) {
  window.visualViewport.addEventListener("resize", updateAppHeight);
  window.visualViewport.addEventListener("scroll", updateAppHeight);
  document.addEventListener("focusin", () => setTimeout(updateAppHeight, 50));
  document.addEventListener("focusout", () => setTimeout(updateAppHeight, 50));
  updateAppHeight();
}

function enterChatView() {
  closeDrawer();
  document.getElementById("auth-view").style.display = "none";
  document.getElementById("chat-view").classList.add("active");
  const usernameDisplay = document.getElementById("username-display");
  if (usernameDisplay) usernameDisplay.textContent = currentUser || "";
  const avatar = document.getElementById("avatar-circle");
  if (avatar && currentUser) avatar.textContent = currentUser.charAt(0).toUpperCase();
  updateRoleUi();
  reset2FAChallenge();
  // Do not leave the password or a one-time code sitting in hidden form
  // fields after a successful login or enrollment.
  const passwordField = document.getElementById("password");
  if (passwordField) passwordField.value = "";
  const totpField = document.getElementById("totp-code");
  if (totpField) totpField.value = "";
  const enrollField = document.getElementById("enroll-code");
  if (enrollField) enrollField.value = "";
  checkStatus();
  loadConversationList().then(() => {
    if (conversationsCache.length > 0 && conversationsCache[0].message_count > 0) {
      openConversation(conversationsCache[0].id);
    } else {
      startNewChat();
    }
  });
  loadUploads();
  loadSessions();
  loadSecurity();
  loadUsage();
  loadPreferences();
  loadModelPicker();
  loadChatOptions();
  focusComposer();
}

async function checkStatus() {
  const dot = document.getElementById("status-dot");
  const mobileDot = document.getElementById("mobile-status-dot");
  const text = document.getElementById("status-text");
  try {
    const res = await fetch(API_BASE + "/health");
    if (res.ok) {
      dot?.classList.add("online");
      dot?.classList.remove("offline");
      mobileDot?.classList.add("online");
      mobileDot?.classList.remove("offline");
      if (text) text.textContent = "Online";
      return;
    }
  } catch {}
  dot?.classList.remove("online");
  dot?.classList.add("offline");
  mobileDot?.classList.remove("online");
  mobileDot?.classList.add("offline");
  if (text) text.textContent = "Offline";
}

function resetMessages() {
  const name = currentUser ? currentUser.split("@")[0] : "";
  const greeting = name ? `How can I help you today, ${escapeHtml(name)}?` : "How can I help you today?";
  const html = `<div class="empty-state" id="empty-state">
      <div class="empty-emblem">
        <svg class="seal empty-seal" viewBox="0 0 28 28" aria-hidden="true">
          <circle class="ring" cx="14" cy="14" r="11"/>
          <path d="M14 7 L14 14 L19 17" stroke="currentColor" stroke-width="1.5" fill="none" stroke-linecap="round"/>
        </svg>
      </div>
      <h3>${greeting}</h3>
      <p>Your conversation is stored on this laptop. Cybertob is an AI assistant and can be wrong.</p>
      <div class="example-prompts">
        <button type="button" class="example-prompt" data-prompt="What is happening in the news today?">
          <span class="example-icon" aria-hidden="true">
            <svg viewBox="0 0 20 20"><circle cx="10" cy="10" r="7" stroke="currentColor" stroke-width="1.3" fill="none"/><path d="M3 10h14M10 3a11 11 0 010 14M10 3a11 11 0 000 14" stroke="currentColor" stroke-width="1.3" fill="none"/></svg>
          </span>
          <span class="example-title">Search the web</span>
          <span class="example-sub">Current info with sources</span>
        </button>
        <button type="button" class="example-prompt" data-prompt="Summarise the key points of a document I upload.">
          <span class="example-icon" aria-hidden="true">
            <svg viewBox="0 0 20 20"><path d="M5.5 2.5h6l3.5 3.5v11h-9.5z" stroke="currentColor" stroke-width="1.3" fill="none" stroke-linejoin="round"/><path d="M11.5 2.5V6H15" stroke="currentColor" stroke-width="1.3" fill="none" stroke-linejoin="round"/></svg>
          </span>
          <span class="example-title">Summarise a file</span>
          <span class="example-sub">Upload a PDF or Word file</span>
        </button>
        <button type="button" class="example-prompt" data-prompt="What is the weather like today?">
          <span class="example-icon" aria-hidden="true">
            <svg viewBox="0 0 20 20"><circle cx="10" cy="10" r="6" stroke="currentColor" stroke-width="1.3" fill="none"/><path d="M10 2v2M10 16v2M2 10h2M16 10h2M4.3 4.3l1.4 1.4M14.3 14.3l1.4 1.4M4.3 15.7l1.4-1.4M14.3 5.7l1.4-1.4" stroke="currentColor" stroke-width="1.3" fill="none" stroke-linecap="round"/></svg>
          </span>
          <span class="example-title">Check the weather</span>
          <span class="example-sub">Any city, today or forecast</span>
        </button>
        <button type="button" class="example-prompt" data-prompt="Help me write a polite email declining a meeting.">
          <span class="example-icon" aria-hidden="true">
            <svg viewBox="0 0 20 20"><rect x="2.5" y="4.5" width="15" height="11" rx="1.5" stroke="currentColor" stroke-width="1.3" fill="none"/><path d="M3 5.5l7 5 7-5" stroke="currentColor" stroke-width="1.3" fill="none" stroke-linejoin="round"/></svg>
          </span>
          <span class="example-title">Help me write</span>
          <span class="example-sub">Clear, polite writing</span>
        </button>
      </div>
    </div>`;
  document.getElementById("messages-inner").innerHTML = html;
}

// ── Conversation threads ────────────────────────────────────────────
// Each chat is its own thread. The server owns ownership checks; this
// layer only ever sends the numeric thread ID it was given.

async function loadConversationList(query = "", includeArchived = showArchived) {
  try {
    const path = query
      ? "/chat/conversations?q=" + encodeURIComponent(query) +
        (includeArchived ? "&include_archived=true" : "")
      : "/chat/conversations" + (includeArchived ? "?include_archived=true" : "");
    const res = await apiFetch(path);
    if (!res.ok) return;
    const data = await res.json();
    conversationsCache = data.conversations || [];
    renderConversationList();
    updateArchivedToggle();
  } catch {
    // The sidebar list is a convenience; chat still works without it.
  }
}

function renderConversationList() {
  const list = document.getElementById("thread-list");
  if (!list) return;
  list.innerHTML = "";
  if (!conversationsCache.length) {
    const empty = document.createElement("li");
    empty.className = "thread-item muted-item";
    empty.textContent = showArchived ? "No chats" : "No chats yet";
    list.appendChild(empty);
    return;
  }

  // Group threads by time
  const now = new Date();
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  const yesterday = new Date(today.getTime() - 86400000);
  const weekAgo = new Date(today.getTime() - 7 * 86400000);

  const groups = { today: [], yesterday: [], week: [], older: [] };
  conversationsCache.forEach((thread) => {
    const d = new Date(thread.updated_at || thread.created_at || Date.now());
    const day = new Date(d.getFullYear(), d.getMonth(), d.getDate());
    if (day >= today) groups.today.push(thread);
    else if (day >= yesterday) groups.yesterday.push(thread);
    else if (day >= weekAgo) groups.week.push(thread);
    else groups.older.push(thread);
  });

  const groupLabels = {
    today: "Today",
    yesterday: "Yesterday",
    week: "Previous 7 days",
    older: "Older",
  };

  Object.keys(groups).forEach((key) => {
    if (!groups[key].length) return;
    const label = document.createElement("li");
    label.className = "thread-group-label";
    label.textContent = groupLabels[key];
    list.appendChild(label);

    groups[key].forEach((thread, idx) => {
      const li = document.createElement("li");
      li.className = "thread-item";
      // Staggered entrance (capped at 8 items for long lists)
      const delay = Math.min(idx, 8) * 35;
      li.style.animationDelay = delay + "ms";
      if (thread.pinned) li.classList.add("pinned");
      if (thread.archived) li.classList.add("archived");
      li.dataset.id = String(thread.id);

      const openBtn = document.createElement("button");
      openBtn.type = "button";
      openBtn.className = "thread-open";
      openBtn.dataset.action = "open-thread";

      const title = document.createElement("span");
      title.className = "thread-title";
      title.textContent = thread.title || "Chat";
      openBtn.appendChild(title);
      openBtn.addEventListener("click", () => openConversation(thread.id));
      li.appendChild(openBtn);

      const actions = document.createElement("div");
      actions.className = "thread-actions";

      const pinBtn = document.createElement("button");
      pinBtn.type = "button";
      pinBtn.dataset.action = "pin-thread";
      pinBtn.title = thread.pinned ? "Unpin chat" : "Pin chat";
      pinBtn.setAttribute("aria-label", thread.pinned ? "Unpin chat" : "Pin chat");
      pinBtn.appendChild(createIcon(thread.pinned ? "pin" : "pin"));
      pinBtn.addEventListener("click", () => pinThread(thread.id, !thread.pinned));
      actions.appendChild(pinBtn);

      const archiveBtn = document.createElement("button");
      archiveBtn.type = "button";
      archiveBtn.dataset.action = "archive-thread";
      archiveBtn.title = thread.archived ? "Unarchive chat" : "Archive chat";
      archiveBtn.setAttribute("aria-label", thread.archived ? "Unarchive chat" : "Archive chat");
      archiveBtn.appendChild(createIcon("archive"));
      archiveBtn.addEventListener("click", () => archiveThread(thread.id, !thread.archived));
      actions.appendChild(archiveBtn);

      const renameBtn = document.createElement("button");
      renameBtn.type = "button";
      renameBtn.dataset.action = "rename-thread";
      renameBtn.title = "Rename chat";
      renameBtn.setAttribute("aria-label", "Rename chat");
      renameBtn.appendChild(createIcon("pencil"));
      renameBtn.addEventListener("click", () => renameThread(thread.id));

      const deleteBtn = document.createElement("button");
      deleteBtn.type = "button";
      deleteBtn.dataset.action = "delete-thread";
      deleteBtn.title = "Delete chat";
      deleteBtn.setAttribute("aria-label", "Delete chat");
      deleteBtn.appendChild(createIcon("trash"));
      deleteBtn.addEventListener("click", () => deleteThread(thread.id));

      actions.appendChild(renameBtn);
      actions.appendChild(deleteBtn);
      li.appendChild(actions);
      list.appendChild(li);
    });
  });

  highlightActiveThread();
}

function updateArchivedToggle() {
  const btn = document.getElementById("toggle-archived-btn");
  if (!btn) return;
  btn.hidden = false;
  btn.textContent = showArchived ? "Hide archived" : "Show archived";
}

function updateTopbarTitle() {
  const el = document.getElementById("topbar-chat-title");
  if (!el) return;
  const active = conversationsCache.find(
    (thread) => thread.id === currentConversationId
  );
  const title = currentConversationId === null
    ? "New chat"
    : (active && active.title) || "Chat";
  el.textContent = title;
  el.title = title;
}

function highlightActiveThread() {
  document.querySelectorAll("#thread-list .thread-item").forEach((item) => {
    item.classList.toggle(
      "active",
      currentConversationId !== null && item.dataset.id === String(currentConversationId)
    );
  });
  updateTopbarTitle();
}

async function openConversation(conversationId) {
  answerRecoveryToken += 1;
  try {
    const res = await apiFetch("/chat/conversations/" + conversationId + "/messages");
    if (res.status === 404) {
      showToast("That chat no longer exists.");
      await loadConversationList();
      startNewChat();
      return;
    }
    if (!res.ok) throw new Error("Could not open that chat.");
    const data = await res.json();
    const messages = data.messages || [];
    let feedbackByMessage = {};
    try {
      const feedbackRes = await apiFetch(
        "/chat/conversations/" + conversationId + "/feedback"
      );
      if (feedbackRes.ok) {
        const feedbackData = await feedbackRes.json();
        (feedbackData.feedback || []).forEach((item) => {
          feedbackByMessage[item.message_id] = item;
        });
      }
    } catch {
      // Ratings are optional; history still opens if they cannot be loaded.
    }

    currentConversationId = conversationId;
    const messagesInner = document.getElementById("messages-inner");
    // Cross-fade: fade out old content briefly, then fade in new.
    if (messagesInner) {
      messagesInner.classList.add("fading-out");
      await new Promise((r) => setTimeout(r, 100));
    }
    resetMessages();
    if (messagesInner) {
      messagesInner.classList.remove("fading-out");
      messagesInner.classList.add("fading-in");
    }

    const lastIndex = messages.length - 1;
    const latestUser = [...messages].reverse().find((message) => message.role === "user");
    let lastUserId = null;
    let lastUserText = null;
    messages.forEach((message, index) => {
      if (message.role === "user") {
        lastUserId = message.id;
        lastUserText = message.content;
        renderMessage("user", message.content, false, null, {
          id: message.id,
          conversationId,
          createdAt: message.created_at,
          editable:
            latestUser &&
            latestUser.id === message.id &&
            index === lastIndex - 1 &&
            messages[lastIndex]?.role === "assistant",
        });
        return;
      }
      const meta = {
        id: message.id,
        source: message.source,
        sources: message.sources,
        verification: message.verification,
        follow_ups: message.follow_ups,
        feedback: feedbackByMessage[message.id] || null,
        createdAt: message.created_at,
      };
      // Only the newest answer has a preceding answer to replace; the
      // backend rejects regenerating anything older than the last turn.
      if (index === lastIndex && lastUserId !== null) {
        meta.regenerable = true;
        meta.userMessageId = lastUserId;
        meta.userText = lastUserText;
      }
      renderMessage("assistant", message.content, false, null, meta);
    });

    scrollToBottom();
    const mi = document.getElementById("messages-inner");
    if (mi) mi.classList.remove("fading-in");
    highlightActiveThread();
    closeDrawer();
    focusComposer();
  } catch (err) {
    showToast(err.message || "Could not open that chat.");
  }
}

function startNewChat() {
  answerRecoveryToken += 1;
  currentConversationId = null;
  resetMessages();
  highlightActiveThread();
  closeDrawer();
  focusComposer();
}

async function renameThread(conversationId) {
  const current = conversationsCache.find((thread) => thread.id === conversationId);
  const answer = prompt("Rename this chat:", current ? current.title : "");
  if (answer === null) return;
  const title = answer.trim();
  if (!title) {
    showToast("A chat name cannot be empty.");
    return;
  }
  try {
    const res = await apiFetch(
      "/chat/conversations/" + conversationId + "/rename",
      { method: "POST", body: JSON.stringify({ title }) }
    );
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "Could not rename the chat.");
    await loadConversationList(document.getElementById("thread-search")?.value.trim() || "");
    showToast("Chat renamed.");
  } catch (err) {
    showToast(err.message);
  }
}

async function deleteThread(conversationId) {
  const current = conversationsCache.find((thread) => thread.id === conversationId);
  const label = current ? '"' + current.title + '"' : "this chat";
  if (!confirm("Delete " + label + "? The conversation and everything in it will be removed.")) {
    return;
  }
  try {
    const res = await apiFetch("/chat/conversations/" + conversationId, {
      method: "DELETE",
    });
    if (res.status === 409) {
      showToast("Wait for the current answer to finish first.");
      return;
    }
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "Could not delete the chat.");
    if (currentConversationId === conversationId) startNewChat();
    // Animate collapse before removing
    const item = document.querySelector('.thread-item[data-id="' + conversationId + '"]');
    if (item) {
      item.classList.add("collapsing");
      await new Promise((r) => setTimeout(r, 200));
    }
    await loadConversationList(document.getElementById("thread-search")?.value.trim() || "");
    showToast("Chat deleted.");
  } catch (err) {
    showToast(err.message);
  }
}

async function pinThread(conversationId, pinned) {
  try {
    const res = await apiFetch("/chat/conversations/" + conversationId + "/pin?pinned=" + (pinned ? "true" : "false"), {
      method: "POST",
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "Could not update the chat.");
    await loadConversationList(document.getElementById("thread-search")?.value.trim() || "");
  } catch (err) {
    showToast(err.message);
  }
}

async function archiveThread(conversationId, archived) {
  try {
    const res = await apiFetch("/chat/conversations/" + conversationId + "/archive?archived=" + (archived ? "true" : "false"), {
      method: "POST",
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "Could not update the chat.");
    if (archived && currentConversationId === conversationId) startNewChat();
    await loadConversationList(document.getElementById("thread-search")?.value.trim() || "");
    showToast(archived ? "Chat archived." : "Chat restored.");
  } catch (err) {
    showToast(err.message);
  }
}

async function toggleArchived() {
  showArchived = !showArchived;
  await loadConversationList(document.getElementById("thread-search")?.value.trim() || "");
}

async function clearAllChats() {
  if (!confirm("Delete ALL chats? This cannot be undone.")) return;
  try {
    const res = await apiFetch("/chat/conversations", { method: "DELETE" });
    if (res.status === 409) {
      showToast("Wait for the current answer to finish first.");
      return;
    }
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "Could not clear chats.");
    startNewChat();
    await loadConversationList(document.getElementById("thread-search")?.value.trim() || "");
    showToast("All chats cleared.");
  } catch (err) {
    showToast(err.message);
  }
}

// ── Answer receipts (Slice 3) ───────────────────────────────────────
// Sources, verification and follow-ups come from the stored message meta.
// They are built with DOM calls, never HTML strings, so a URL or filename
// from a tool result cannot inject markup.

const SOURCE_LABELS = {
  search: "Searched the web",
  file: "From your file",
  knowledge_base: "From knowledge base",
  weather: "Weather",
  memory: "From your past chats",
};

let selectedModel = null;
let defaultModel = null;
let selectedPersona = null;
let defaultPersona = null;
let selectedTier = null;
let defaultTier = null;
let localOnly = false;
let localOnlyAvailable = false;
const openUIRoots = new WeakMap();

// OpenUI is vendored locally (MIT, @openuidev/browser-bundle 0.2.2). It is
// used for the follow-up component rather than model-generated arbitrary UI;
// plain Markdown remains the safe renderer for normal assistant prose.
function renderFollowUpControls(container, suggestions, onSelect) {
  const openUI = window.__OpenUI;
  if (openUI && container) {
    try {
      const statements = suggestions.map((text, index) => {
        return "item" + index + " = FollowUpItem(" + JSON.stringify(text) + ")";
      });
      const refs = suggestions.map((_text, index) => "item" + index).join(", ");
      statements.push("root = FollowUpBlock([" + refs + "])");
      const previous = openUIRoots.get(container);
      if (previous) previous.unmount();
      const root = openUI.createRoot(container);
      openUIRoots.set(container, root);
      root.render(openUI.React.createElement(openUI.Renderer, {
        response: statements.join("\n"),
        library: openUI.openuiChatLibrary,
        onAction: (event) => onSelect(event.humanFriendlyMessage || ""),
      }));
      return;
    } catch (error) {
      console.warn("OpenUI follow-up rendering fell back to plain buttons", error);
    }
  }

  suggestions.forEach((suggestion) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "follow-up-btn";
    button.textContent = suggestion;
    button.addEventListener("click", () => onSelect(suggestion));
    container.appendChild(button);
  });
}

function fillComposer(suggestion) {
  const input = document.getElementById("message-input");
  if (!input || !suggestion) return;
  input.value = suggestion;
  autoGrow(input);
  input.focus();
  showToast("Added to the composer — press Enter to send.");
}

function updateRoleUi() {
  const section = document.getElementById("admin-section");
  if (section) section.classList.toggle("hidden", currentRole !== "admin");
}

function hostLabel(url) {
  try {
    return new URL(url).hostname.replace(/^www\./, "") || "source";
  } catch {
    return "source";
  }
}

function ensureSourceBadge(wrapper, source) {
  const label = SOURCE_LABELS[source];
  if (!wrapper || !label) return;
  const msgInner = wrapper.querySelector(".msg-inner");
  if (!msgInner) return;
  let badge = msgInner.querySelector(".source-badge");
  if (!badge) {
    badge = document.createElement("div");
    badge.className = "source-badge";
    const msgBody = msgInner.querySelector(".msg-body");
    if (msgBody) {
      msgBody.insertBefore(badge, msgBody.firstChild);
    } else {
      msgInner.insertBefore(badge, msgInner.firstChild);
    }
  }
  badge.textContent = label;
}

function maybeShowSearchDisclosure(msgInner, meta) {
  if (!msgInner || !meta || meta.source !== "search") return;
  if (searchNoticeShown) return;
  searchNoticeShown = true;
  const note = document.createElement("p");
  note.className = "search-disclosure";
  note.textContent =
    "This answer used a web search, so the question was sent to search engines.";
  const actions = msgInner.querySelector(".msg-actions");
  if (actions) {
    const parent = actions.parentElement || msgInner;
    parent.insertBefore(note, actions);
  } else {
    msgInner.appendChild(note);
  }
}

function addAnswerMeta(wrapper, meta) {
  if (!wrapper || !meta) return;
  const msgInner = wrapper.querySelector(".msg-inner");
  if (!msgInner) return;
  msgInner.querySelectorAll(".answer-receipts").forEach((node) => node.remove());
  ensureSourceBadge(wrapper, meta.source);

  const sources = Array.isArray(meta.sources) ? meta.sources : [];
  const verification = meta.verification || null;
  const followUps = Array.isArray(meta.follow_ups) ? meta.follow_ups : [];
  if (!sources.length && !verification && !followUps.length) return;

  const panel = document.createElement("div");
  panel.className = "answer-receipts";

  if (sources.length) {
    const chips = document.createElement("div");
    chips.className = "source-chips";
    sources.forEach((source) => {
      const chip = document.createElement("div");
      chip.className = "source-chip";
      const label = document.createElement("span");
      label.className = "source-chip-label";
      label.textContent = source.label || "Source";
      chip.appendChild(label);
      const detail = source.filename || source.query || "";
      if (detail) {
        const detailEl = document.createElement("span");
        detailEl.className = "source-chip-detail";
        const pages = (Array.isArray(source.pages) ? source.pages : [])
          .filter((page) => Number.isInteger(page) && page > 0);
        let detailText = detail;
        if (pages.length === 1) detailText += " · p. " + pages[0];
        else if (pages.length > 1) detailText += " · pp. " + pages.join(", ");
        detailEl.textContent = detailText;
        chip.appendChild(detailEl);
      }
      (Array.isArray(source.urls) ? source.urls : []).slice(0, 3).forEach((url) => {
        if (!/^https?:\/\//i.test(String(url)) || !safeHref(url)) return;
        const link = document.createElement("a");
        link.href = safeHref(url);
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        link.textContent = hostLabel(url);
        chip.appendChild(link);
      });
      chips.appendChild(chip);
    });
    panel.appendChild(chips);
  }

  if (verification) {
    const note = document.createElement("div");
    note.className = "verification-note " + (verification.status || "");
    const labels = {
      verified: "Verified across sources",
      conflicted: "Sources disagree",
      insufficient_sources: "Limited verification",
      unverifiable: "Could not verify",
    };
    let text = labels[verification.status] || "Verification";
    if (typeof verification.confidence === "number") {
      text += " · " + verification.confidence + "% confidence";
    }
    note.textContent = text;
    panel.appendChild(note);
  }

  if (followUps.length) {
    const row = document.createElement("div");
    row.className = "follow-ups";
    renderFollowUpControls(row, followUps, fillComposer);
    panel.appendChild(row);
  }

  // Receipts sit between the answer and the action row, so the action row
  // stays the last thing under a reply (the familiar modern chat order).
  const actions = msgInner.querySelector(".msg-actions");
  if (actions) {
    const parent = actions.parentElement || msgInner;
    parent.insertBefore(panel, actions);
  } else {
    msgInner.appendChild(panel);
  }
}

// ── Shared knowledge browser (Slice 4) ──────────────────────────────

function openKnowledgeViewer() {
  const modal = document.getElementById("knowledge-modal");
  if (modal) modal.classList.remove("hidden");
  loadKnowledgeEntries();
}

function closeKnowledgeViewer() {
  const modal = document.getElementById("knowledge-modal");
  if (modal) modal.classList.add("hidden");
}

async function loadKnowledgeEntries(query = "") {
  const list = document.getElementById("knowledge-list");
  if (!list) return;
  list.innerHTML = "";
  const status = document.createElement("p");
  status.className = "muted-item";
  status.textContent = "Loading verified answers…";
  list.appendChild(status);
  try {
    const res = await apiFetch(
      "/knowledge/search?limit=30&q=" + encodeURIComponent(query || "")
    );
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "Could not load shared knowledge.");
    list.innerHTML = "";
    const entries = data.entries || [];
    if (!entries.length) {
      const empty = document.createElement("p");
      empty.className = "muted-item";
      empty.textContent = "No verified answers match yet.";
      list.appendChild(empty);
      return;
    }
    entries.forEach((entry) => {
      const card = document.createElement("div");
      card.className = "knowledge-entry";
      const question = document.createElement("div");
      question.className = "knowledge-question";
      question.textContent = entry.question;
      card.appendChild(question);
      const answer = document.createElement("div");
      answer.className = "knowledge-answer";
      setMessageContent(answer, entry.answer || "");
      card.appendChild(answer);
      const footer = document.createElement("div");
      footer.className = "knowledge-footer";
      const confidence = document.createElement("span");
      confidence.textContent = "Verified · " + Math.round((entry.confidence || 0) * 100) + "%";
      footer.appendChild(confidence);
      (Array.isArray(entry.source_urls) ? entry.source_urls : []).slice(0, 3).forEach((url) => {
        if (!/^https?:\/\//i.test(String(url)) || !safeHref(url)) return;
        const link = document.createElement("a");
        link.href = safeHref(url);
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        link.textContent = hostLabel(url);
        footer.appendChild(link);
      });
      card.appendChild(footer);
      list.appendChild(card);
    });
  } catch (err) {
    list.innerHTML = "";
    const failed = document.createElement("p");
    failed.className = "muted-item";
    failed.textContent = err.message;
    list.appendChild(failed);
  }
}

// ── Admin console (Slice 4) ─────────────────────────────────────────

let adminActiveTab = "overview";
let lastCreatedInvite = null;

function openAdminConsole() {
  if (currentRole !== "admin") return;
  const modal = document.getElementById("admin-modal");
  if (modal) modal.classList.remove("hidden");
  loadAdminTab(adminActiveTab);
}

function closeAdminConsole() {
  const modal = document.getElementById("admin-modal");
  if (modal) modal.classList.add("hidden");
  // A plaintext invite is shown once; do not keep it in memory after close.
  lastCreatedInvite = null;
}

function setAdminTab(tab) {
  adminActiveTab = tab;
  document.querySelectorAll(".admin-tab").forEach((button) => {
    const selected = button.dataset.adminTab === tab;
    button.classList.toggle("active", selected);
    // The tabs declare role="tab"; without aria-selected a screen reader
    // cannot tell which panel is showing, and every tab staying in the
    // tab order makes arrow keys meaningless.
    button.setAttribute("aria-selected", selected ? "true" : "false");
    button.tabIndex = selected ? 0 : -1;
  });
  loadAdminTab(tab);
}

function adminElement(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function adminMessage(container, text, isError = false) {
  container.innerHTML = "";
  const p = adminElement("p", "muted-item" + (isError ? " error-text" : ""), text);
  container.appendChild(p);
}

async function adminRequest(path, options = {}) {
  const res = await apiFetch(path, options);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || "Admin request failed.");
  return data;
}

async function loadAdminTab(tab) {
  if (currentRole !== "admin") return;
  const content = document.getElementById("admin-content");
  if (!content) return;
  adminMessage(content, "Loading…");
  try {
    if (tab === "overview") return await renderAdminOverview(content);
    if (tab === "activity") return await renderAdminActivity(content);
    if (tab === "users") return await renderAdminUsers(content);
    if (tab === "invites") return await renderAdminInvites(content);
    if (tab === "knowledge") return await renderAdminKnowledge(content);
    if (tab === "audit") return await renderAdminAudit(content);
  } catch (err) {
    adminMessage(content, err.message, true);
  }
}

async function renderAdminOverview(content) {
  const data = await adminRequest("/admin/overview");
  content.innerHTML = "";
  const grid = adminElement("div", "admin-stats");
  [
    ["Accounts", data.users],
    ["Admins", data.admins],
    ["Chats", data.threads],
    ["Messages", data.messages],
    ["Files", data.uploads],
    ["Live sessions", data.active_sessions],
    ["Messages today", data.messages_today],
    ["Verified answers", data.knowledge_verified],
    ["Knowledge total", data.knowledge_total],
    ["Pending invites", data.pending_invites],
  ].forEach(([label, value]) => {
    const card = adminElement("div", "admin-stat");
    card.appendChild(adminElement("span", "admin-stat-value", value));
    card.appendChild(adminElement("span", "admin-stat-label", label));
    grid.appendChild(card);
  });
  content.appendChild(grid);
}

async function renderAdminActivity(content) {
  const data = await adminRequest("/admin/activity");
  content.innerHTML = "";

  const instance = data.instance || {};
  const limitValue = (used, limit) => {
    if (limit === 0 || limit === null || limit === undefined) return String(used) + " / unlimited";
    return String(used) + " / " + String(limit);
  };
  const grid = adminElement("div", "admin-stats");
  [
    ["Messages today", limitValue(instance.messages_today || 0, instance.global_limit)],
    ["Global remaining", instance.global_remaining === null ? "unlimited" : instance.global_remaining],
    ["Waiting now", instance.queue_waiting || 0],
    ["Processing", instance.queue_processing || 0],
    ["Searches today", limitValue(instance.searches_today || 0, instance.search_limit)],
    ["Live sessions", instance.active_sessions || 0],
    ["Files", instance.uploads || 0],
    ["API keys", instance.active_api_keys || 0],
  ].forEach(([label, value]) => {
    const card = adminElement("div", "admin-stat");
    card.appendChild(adminElement("span", "admin-stat-value", value));
    card.appendChild(adminElement("span", "admin-stat-label", label));
    grid.appendChild(card);
  });
  content.appendChild(grid);
  content.appendChild(adminElement("p", "muted-item", "Today is " + data.date + " (UTC)."));

  const accounts = data.accounts || [];
  if (!accounts.length) {
    content.appendChild(adminElement("p", "muted-item", "No accounts yet."));
    return;
  }
  const table = adminElement("div", "admin-table");
  accounts.forEach((account) => {
    const row = adminElement("div", "admin-row");
    const identity = adminElement("div", "admin-cell admin-identity");
    identity.appendChild(adminElement("strong", null, account.username));
    identity.appendChild(
      adminElement(
        "span",
        "muted-item",
        (account.role === "admin" ? "Admin" : "User") +
          " · " +
          (account.two_factor_enabled ? "2FA on" : "2FA off") +
          " · shared answers " +
          (account.shared_cache_enabled ? "on" : "off")
      )
    );
    identity.appendChild(
      adminElement(
        "span",
        "muted-item",
        (account.messages_today || 0) +
          (account.daily_limit ? " / " + account.daily_limit : "") +
          " today · " +
          (account.active_sessions || 0) +
          " sessions · " +
          (account.upload_count || 0) +
          " files · " +
          (account.active_api_keys || 0) +
          " keys"
      )
    );
    row.appendChild(identity);
    row.appendChild(
      adminElement(
        "div",
        "admin-cell admin-actions",
        account.last_login ? "Last login " + formatDateTime(account.last_login) : "No login yet"
      )
    );
    table.appendChild(row);
  });
  content.appendChild(table);
}

async function renderAdminUsers(content) {
  const data = await adminRequest("/admin/users");
  content.innerHTML = "";
  const users = data.users || [];
  if (!users.length) {
    adminMessage(content, "No accounts yet.");
    return;
  }
  const table = adminElement("div", "admin-table");
  users.forEach((user) => {
    const row = adminElement("div", "admin-row");
    const identity = adminElement("div", "admin-cell admin-identity");
    identity.appendChild(adminElement("strong", null, user.username));
    identity.appendChild(
      adminElement(
        "span",
        "muted-item",
        (user.role === "admin" ? "Admin" : "User") +
          " · " +
          (user.two_factor_enabled ? "2FA on" : "2FA off") +
          " · " +
          user.messages_today +
          " today"
      )
    );
    row.appendChild(identity);

    const actions = adminElement("div", "admin-cell admin-actions");
    const roleButton = adminElement(
      "button",
      "link-btn",
      user.role === "admin" ? "Make user" : "Make admin"
    );
    roleButton.type = "button";
    roleButton.addEventListener("click", async () => {
      const nextRole = user.role === "admin" ? "user" : "admin";
      if (!confirm("Change " + user.username + "'s role to " + nextRole + "?")) return;
      try {
        await adminRequest(
          "/admin/users/" + encodeURIComponent(user.username) + "/role",
          { method: "POST", body: JSON.stringify({ role: nextRole }) }
        );
        showToast("Role updated.");
        loadAdminTab("users");
      } catch (err) {
        showToast(err.message);
      }
    });
    actions.appendChild(roleButton);

    const revokeButton = adminElement("button", "link-btn danger", "Sign out everywhere");
    revokeButton.type = "button";
    revokeButton.addEventListener("click", async () => {
      if (!confirm("Revoke every session for " + user.username + "?")) return;
      try {
        await adminRequest(
          "/admin/users/" + encodeURIComponent(user.username) + "/sessions",
          { method: "DELETE" }
        );
        showToast("Sessions revoked.");
        loadAdminTab("users");
      } catch (err) {
        showToast(err.message);
      }
    });
    actions.appendChild(revokeButton);
    row.appendChild(actions);
    table.appendChild(row);
  });
  content.appendChild(table);
}

async function renderAdminInvites(content) {
  const data = await adminRequest("/admin/invites");
  content.innerHTML = "";

  if (lastCreatedInvite) {
    const box = adminElement("div", "invite-result");
    box.appendChild(adminElement("p", null, lastCreatedInvite.message));
    box.appendChild(adminElement("code", "invite-code", lastCreatedInvite.code));
    content.appendChild(box);
  }

  const form = adminElement("div", "admin-invite-form");
  const note = document.createElement("input");
  note.type = "text";
  note.className = "thread-search";
  note.placeholder = "Note (e.g. beta - Maria)";
  note.maxLength = 200;
  note.setAttribute("aria-label", "Invite note");
  const createButton = adminElement("button", "btn-primary", "Create invite code");
  createButton.type = "button";
  createButton.addEventListener("click", async () => {
    createButton.disabled = true;
    try {
      const created = await adminRequest("/admin/invites", {
        method: "POST",
        body: JSON.stringify({ note: note.value.trim() }),
      });
      lastCreatedInvite = { code: created.code, message: created.message };
      note.value = "";
      loadAdminTab("invites");
    } catch (err) {
      showToast(err.message);
    } finally {
      createButton.disabled = false;
    }
  });
  form.appendChild(note);
  form.appendChild(createButton);
  content.appendChild(form);

  const invites = data.invites || [];
  if (!invites.length) {
    content.appendChild(adminElement("p", "muted-item", "No invite codes yet."));
    return;
  }
  const table = adminElement("div", "admin-table");
  invites.forEach((invite) => {
    const row = adminElement("div", "admin-row");
    let status = "Unused";
    if (invite.revoked) status = "Revoked";
    else if (invite.used_at) status = "Used by " + (invite.used_by || "unknown");
    const identity = adminElement("div", "admin-cell admin-identity");
    identity.appendChild(adminElement("strong", null, invite.id));
    identity.appendChild(
      adminElement(
        "span",
        "muted-item",
        status + " · " + (invite.note || "no note") + " · created " + (invite.created_at || "")
      )
    );
    row.appendChild(identity);

    if (!invite.revoked && !invite.used_at) {
      const actions = adminElement("div", "admin-cell admin-actions");
      const revoke = adminElement("button", "link-btn danger", "Revoke");
      revoke.type = "button";
      revoke.addEventListener("click", async () => {
        if (!confirm("Revoke invite " + invite.id + "?")) return;
        try {
          await adminRequest("/admin/invites/" + encodeURIComponent(invite.id), {
            method: "DELETE",
          });
          showToast("Invite revoked.");
          loadAdminTab("invites");
        } catch (err) {
          showToast(err.message);
        }
      });
      actions.appendChild(revoke);
      row.appendChild(actions);
    }
    table.appendChild(row);
  });
  content.appendChild(table);
}

async function renderAdminKnowledge(content) {
  const data = await adminRequest("/admin/knowledge?limit=100");
  content.innerHTML = "";
  const entries = data.entries || [];
  if (!entries.length) {
    adminMessage(content, "The shared knowledge base is empty.");
    return;
  }
  const toolbar = adminElement("div", "knowledge-toolbar");
  const purge = adminElement(
    "button",
    "link-btn danger",
    "Clear all shared answers"
  );
  purge.type = "button";
  purge.addEventListener("click", async () => {
    if (
      !confirm(
        "Delete every shared answer? Private conversations are not touched."
      )
    ) {
      return;
    }
    try {
      const result = await adminRequest("/admin/knowledge/purge", {
        method: "POST",
      });
      showToast("Shared answers cleared (" + (result.removed || 0) + ").");
      loadAdminTab("knowledge");
    } catch (err) {
      showToast(err.message);
    }
  });
  toolbar.appendChild(purge);
  content.appendChild(toolbar);
  entries.forEach((entry) => {
    const card = adminElement("div", "knowledge-entry");
    const head = adminElement("div", "knowledge-question");
    head.textContent = entry.question;
    card.appendChild(head);
    card.appendChild(
      adminElement(
        "div",
        "muted-item",
        (entry.verification_status || "unverified") +
          " · " +
          Math.round((entry.confidence || 0) * 100) +
          "% · " +
          entry.hit_count +
          " uses"
      )
    );
    const actions = adminElement("div", "knowledge-footer");
    const remove = adminElement("button", "link-btn danger", "Delete");
    remove.type = "button";
    remove.addEventListener("click", async () => {
      if (!confirm("Delete this shared answer permanently?")) return;
      try {
        await adminRequest("/admin/knowledge/" + entry.id, { method: "DELETE" });
        showToast("Knowledge entry deleted.");
        loadAdminTab("knowledge");
      } catch (err) {
        showToast(err.message);
      }
    });
    actions.appendChild(remove);
    card.appendChild(actions);
    content.appendChild(card);
  });
}

async function renderAdminAudit(content) {
  const data = await adminRequest("/admin/audit?limit=100");
  content.innerHTML = "";
  const events = data.events || [];
  if (!events.length) {
    adminMessage(content, "No audit events yet.");
    return;
  }
  const table = adminElement("div", "admin-table");
  events.forEach((event) => {
    const row = adminElement("div", "admin-row audit-row");
    const identity = adminElement("div", "admin-cell admin-identity");
    identity.appendChild(adminElement("strong", null, event.event_type));
    identity.appendChild(
      adminElement(
        "span",
        "muted-item",
        (event.username || "anonymous") +
          " · " +
          (event.outcome || "") +
          " · " +
          (event.created_at || "")
      )
    );
    row.appendChild(identity);
    table.appendChild(row);
  });
  content.appendChild(table);
}

// ── Memory viewer ───────────────────────────────────────────────────
// Facts Cybertob explicitly remembered. This is not the raw transcript;
// removing one here removes the stored fact from future answers.

function openMemoryViewer() {
  const modal = document.getElementById("memory-modal");
  if (modal) modal.classList.remove("hidden");
  loadMemoryItems();
}

function closeMemoryViewer() {
  const modal = document.getElementById("memory-modal");
  if (modal) modal.classList.add("hidden");
}

const MEMORY_LABELS = {
  name: "Name",
  location: "Location",
  job: "Work",
  language: "Language",
  timezone: "Time zone",
  likes: "Likes",
  learning: "Learning",
  favorite_color: "Favourite colour",
};

function memoryLabel(key) {
  const clean = String(key || "").trim();
  if (MEMORY_LABELS[clean]) return MEMORY_LABELS[clean];
  if (clean.indexOf("favorite_") === 0) {
    return "Favourite " + clean.slice(9).replace(/_/g, " ");
  }
  const words = clean.replace(/_/g, " ");
  return words.charAt(0).toUpperCase() + words.slice(1);
}

async function loadMemoryItems() {
  const list = document.getElementById("memory-list");
  if (!list) return;
  const note = document.getElementById("memory-note");
  const clearBtn = document.getElementById("memory-clear");
  list.innerHTML = "";
  const loading = document.createElement("li");
  loading.className = "memory-item muted-item";
  loading.textContent = "Loading…";
  list.appendChild(loading);

  try {
    const res = await apiFetch("/account/memory");
    if (!res.ok) throw new Error("Could not load memory.");
    const data = await res.json();
    const items = data.memory || [];
    list.innerHTML = "";
    if (clearBtn) clearBtn.hidden = items.length === 0;
    if (note) {
      note.textContent = items.length
        ? "Cybertob remembers " + items.length +
          (items.length === 1 ? " thing" : " things") + " about you."
        : "";
    }
    if (!items.length) {
      const empty = document.createElement("li");
      empty.className = "memory-item muted-item";
      empty.textContent =
        "Nothing remembered yet. Tell Cybertob your name, where you live " +
        "or what you like, and it will appear here.";
      list.appendChild(empty);
      return;
    }

    items.forEach((item) => {
      const li = document.createElement("li");
      li.className = "memory-item";

      const text = document.createElement("div");
      text.className = "memory-text";
      const key = document.createElement("span");
      key.className = "memory-key";
      key.textContent = memoryLabel(item.key);
      const value = document.createElement("span");
      value.className = "memory-value";
      value.textContent = item.value;
      text.appendChild(key);
      text.appendChild(value);

      const forget = document.createElement("button");
      forget.type = "button";
      forget.className = "memory-forget";
      forget.dataset.action = "forget-memory";
      forget.title = "Forget this";
      forget.setAttribute("aria-label", "Forget this fact");
      forget.textContent = "×";
      forget.addEventListener("click", () => forgetMemoryItem(item.id));

      li.appendChild(text);
      li.appendChild(forget);
      list.appendChild(li);
    });
  } catch (err) {
    list.innerHTML = "";
    if (clearBtn) clearBtn.hidden = true;
    if (note) note.textContent = "";
    const failed = document.createElement("li");
    failed.className = "memory-item muted-item";
    failed.textContent = err.message || "Could not load memory.";
    list.appendChild(failed);
  }
}

async function forgetMemoryItem(memoryId) {
  if (!confirm("Forget this fact?")) return;
  try {
    const res = await apiFetch("/account/memory/" + memoryId, { method: "DELETE" });
    if (!res.ok) throw new Error("Could not remove that fact.");
    await loadMemoryItems();
    showToast("Forgotten.");
  } catch (err) {
    showToast(err.message);
  }
}

async function forgetAllMemory() {
  const ok = confirm(
    "Forget everything Cybertob remembers about you?\n\n" +
    "Your conversations stay. Only the saved facts are deleted."
  );
  if (!ok) return;
  try {
    const res = await apiFetch("/account/memory", { method: "DELETE" });
    if (!res.ok) throw new Error("Could not clear memory.");
    await loadMemoryItems();
    showToast("Memory cleared.");
  } catch (err) {
    showToast(err.message);
  }
}

// ── Message action icons ─────────────────────────────────────────────
// Small inline SVG icons drawn with currentColor. No icon font, no CDN
// request and no emoji, so the controls look the same on every device and
// stay crisp at any zoom. Paths live here as plain data; nothing from the
// model or the user ever passes through them.
const ICON_PATHS = {
  copy: [
    ["rect", { x: "8", y: "8", width: "9", height: "9", rx: "2" }],
    ["path", {
      d: "M5 12.5h-.5A1.5 1.5 0 0 1 3 11V4.5A1.5 1.5 0 0 1 4.5 3H11a1.5 1.5 0 0 1 1.5 1.5V5",
    }],
  ],
  thumbsUp: [
    ["path", {
      d: "M6.2 16.5V9.7l3.3-5.3a1.2 1.2 0 0 1 2.2.6v3.4h3.3a1.5 1.5 0 0 1 1.5 1.8l-1 4.4a1.5 1.5 0 0 1-1.5 1.2z",
    }],
    ["path", { d: "M6.2 9.7H4.1a1 1 0 0 0-1 1v4.8a1 1 0 0 0 1 1h2.1" }],
  ],
  refresh: [
    ["path", { d: "M16.2 10a6.2 6.2 0 1 1-1.9-4.4" }],
    ["path", { d: "M16.3 3.6v4h-4" }],
  ],
  pencil: [
    ["path", { d: "M12.6 3.9l3.5 3.5L7.2 16.3l-4.1 1 1-4.1z" }],
    ["path", { d: "M10.9 5.6l3.5 3.5" }],
  ],
  check: [["path", { d: "M4.5 10.4l3.4 3.4 7.6-8.2" }]],
  trash: [
    ["path", { d: "M3.5 5.5h13" }],
    ["path", { d: "M7 5.5V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v1.5" }],
    ["path", { d: "M5.5 5.5l.7 11a1 1 0 0 0 1 .9h5.6a1 1 0 0 0 1-.9l.7-11" }],
    ["path", { d: "M8.5 9v5M11.5 9v5" }],
  ],
  pin: [
    ["path", { d: "M10 3v7" }],
    ["path", { d: "M6 10h8" }],
    ["path", { d: "M7.5 10l-1.5 4h8l-1.5-4" }],
    ["path", { d: "M10 14v3" }],
  ],
  archive: [
    ["path", { d: "M3 5.5h14v2H3z" }],
    ["path", { d: "M4 7.5v8a1 1 0 0 0 1 1h10a1 1 0 0 0 1-1v-8" }],
    ["path", { d: "M8 11h4" }],
  ],
  pencil: [
    ["path", { d: "M12.6 3.9l3.5 3.5L7.2 16.3l-4.1 1 1-4.1z" }],
    ["path", { d: "M10.9 5.6l3.5 3.5" }],
  ],
  device: [
    ["rect", { x: "3.5", y: "4", width: "13", height: "9", rx: "2" }],
    ["path", { d: "M7 16h6" }],
    ["path", { d: "M10 13v3" }],
  ],
};

const SVG_NS = "http://www.w3.org/2000/svg";

function createIcon(name) {
  const svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("viewBox", "0 0 20 20");
  svg.setAttribute("fill", "none");
  svg.setAttribute("stroke", "currentColor");
  svg.setAttribute("stroke-width", "1.5");
  svg.setAttribute("stroke-linecap", "round");
  svg.setAttribute("stroke-linejoin", "round");
  svg.setAttribute("aria-hidden", "true");
  svg.setAttribute("focusable", "false");
  (ICON_PATHS[name] || []).forEach(([tag, attrs]) => {
    const node = document.createElementNS(SVG_NS, tag);
    Object.keys(attrs).forEach((key) => node.setAttribute(key, attrs[key]));
    svg.appendChild(node);
  });
  return svg;
}

function createActionButton(iconName, label, ariaLabel) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = "msg-action";
  button.setAttribute("aria-label", ariaLabel || label);
  button.title = ariaLabel || label;
  button.appendChild(createIcon(iconName));
  const text = document.createElement("span");
  text.className = "msg-action-label";
  text.textContent = label;
  button.appendChild(text);
  return button;
}

// badgeLabel is a UI-only decoration (e.g. "Searched the web") shown
// ABOVE the bubble, in its own element — deliberately never merged into
// the bubble's text content, since that text is what gets saved as
// conversation history and fed back to the model on future turns.
//
// meta = { id, regenerable, userMessageId, userText } when the message
// came from the database. Regenerate is only offered for the newest
// answer in the thread, because that is the only one the server replaces.
function renderMessage(role, content, animate = true, badgeLabel = null, meta = null) {
  document.getElementById("empty-state")?.remove();
  const inner = document.getElementById("messages-inner");

  const wrapper = document.createElement("div");
  wrapper.className = "msg " + (role === "user" ? "user" : "assistant");
  if (meta && meta.id !== undefined && meta.id !== null) {
    wrapper.dataset.messageId = String(meta.id);
  }

  const msgInner = document.createElement("div");
  msgInner.className = "msg-inner";

  if (role === "assistant") {
    const avatar = document.createElement("div");
    avatar.className = "msg-avatar";
    avatar.innerHTML = `<svg viewBox="0 0 28 28" aria-hidden="true"><circle class="ring" cx="14" cy="14" r="11" fill="none" stroke="currentColor" stroke-width="1.5"/><path d="M14 7 L14 14 L19 17" stroke="currentColor" stroke-width="1.5" fill="none" stroke-linecap="round"/></svg>`;
    msgInner.appendChild(avatar);
  }

  const msgBody = document.createElement("div");
  msgBody.className = "msg-body";

  const effectiveBadge =
    badgeLabel || (meta && SOURCE_LABELS[meta.source]) || null;
  if (effectiveBadge) {
    const badge = document.createElement("div");
    badge.className = "source-badge";
    badge.textContent = effectiveBadge;
    msgBody.appendChild(badge);
  }

  const bubble = document.createElement("div");
  bubble.className = "msg-content";
  if (role === "user") {
    bubble.textContent = content;
    rawMessageText.set(bubble, content);
  } else {
    setMessageContent(bubble, content);
  }
  msgBody.appendChild(bubble);

  // Timestamp (shown on hover)
  if (meta && meta.createdAt) {
    const ts = document.createElement("div");
    ts.className = "msg-timestamp";
    try {
      const d = new Date(meta.createdAt);
      ts.textContent = d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    } catch { ts.textContent = ""; }
    msgBody.appendChild(ts);
  }

  const actions = document.createElement("div");
  actions.className = "msg-actions";
  if (!content) actions.classList.add("hidden");
  const copyBtn = createActionButton("copy", "Copy", "Copy this message");
  copyBtn.dataset.action = "copy-message";
  copyBtn.addEventListener("click", () => copyMessage(bubble, copyBtn));
  actions.appendChild(copyBtn);
  msgBody.appendChild(actions);

  msgInner.appendChild(msgBody);
  wrapper.appendChild(msgInner);
  inner.appendChild(wrapper);

  if (role !== "user" && meta) {
    addAnswerMeta(wrapper, {
      source: meta.source,
      sources: meta.sources,
      verification: meta.verification,
      follow_ups: meta.follow_ups,
    });
    if (meta.id) attachFeedback(wrapper, meta.id, meta.feedback || null);
  }

  if (role === "user" && meta && meta.editable && meta.id) {
    attachEditUserMessage(wrapper, {
      conversationId: meta.conversationId || currentConversationId,
      messageId: meta.id,
      userText: content,
    });
  }

  if (role !== "user" && meta && meta.regenerable && meta.userMessageId) {
    attachRegenerate(wrapper, {
      userMessageId: meta.userMessageId,
      userText: meta.userText,
    });
  }
  return wrapper;
}

// ── Message rendering ────────────────────────────────────────────────
// The model writes Markdown. Showing raw "**" and "|" made good answers
// look broken, so a deliberately small subset is rendered: headings,
// bold/italic/strikethrough, lists, blockquotes, rules, tables, links and
// code. Safety rule: the whole reply is HTML-escaped BEFORE any tag is
// inserted, so a reply containing <script> can never become markup.
// Links are restricted to http(s), mailto and same-site paths — never
// javascript:, data: or protocol-relative URLs.

const rawMessageText = new WeakMap();

function escapeHtml(text) {
  return String(text)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function safeHref(rawUrl) {
  const url = String(rawUrl).trim();
  if (/^https?:\/\//i.test(url)) return url;
  if (/^mailto:/i.test(url)) return url;
  // Same-site paths only; "//evil.example" is protocol-relative and rejected.
  if (url.startsWith("/") && !url.startsWith("//")) return url;
  return null;
}

function renderInline(text) {
  let out = text;
  out = out.replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, (match, label, url) => {
    const href = safeHref(url);
    if (!href) return match;
    return `<a href="${href}" target="_blank" rel="noopener noreferrer">${label}</a>`;
  });
  out = out.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  out = out.replace(/__([^_]+)__/g, "<strong>$1</strong>");
  out = out.replace(/(^|[^*])\*([^*\n]+)\*/g, "$1<em>$2</em>");
  out = out.replace(/~~([^~]+)~~/g, "<del>$1</del>");
  return out;
}

function splitTableRow(row) {
  const cells = row.split("|").map((cell) => cell.trim());
  if (cells.length && cells[0] === "") cells.shift();
  if (cells.length && cells[cells.length - 1] === "") cells.pop();
  return cells;
}

function renderTable(header, rows) {
  const head = `<thead><tr>${header
    .map((cell) => `<th>${renderInline(cell)}</th>`)
    .join("")}</tr></thead>`;
  const body = rows.length
    ? `<tbody>${rows
        .map(
          (row) =>
            `<tr>${row.map((cell) => `<td>${renderInline(cell)}</td>`).join("")}</tr>`
        )
        .join("")}</tbody>`
    : "";
  return `<div class="table-wrap"><table>${head}${body}</table></div>`;
}

function renderMarkdownLite(text) {
  if (!text) return "";
  const source = escapeHtml(String(text).replace(/\u0000/g, ""));
  const codeBlocks = [];
  const codeSpans = [];

  // Pull code out first so the inline rules cannot touch it.
  let working = source.replace(/```([a-zA-Z0-9_+-]*)\n?([\s\S]*?)```/g, (match, lang, code) => {
    const langLabel = lang || "code";
    const escapedCode = code.replace(/\n$/, "");
    codeBlocks.push(
      `<div class="code-block">` +
      `<div class="code-header"><span class="code-lang">${langLabel}</span>` +
      `<button type="button" class="code-copy-btn" data-code-idx="${codeBlocks.length}">Copy</button></div>` +
      `<pre><code>${escapedCode}</code></pre></div>`
    );
    return `\u0000B${codeBlocks.length - 1}\u0000`;
  });
  working = working.replace(/`([^`\n]+)`/g, (match, code) => {
    codeSpans.push(`<code>${code}</code>`);
    return `\u0000I${codeSpans.length - 1}\u0000`;
  });

  const lines = working.split("\n");
  const out = [];
  let paragraph = [];
  let list = null;
  let quote = [];

  const flushParagraph = () => {
    if (!paragraph.length) return;
    out.push(`<p>${paragraph.map(renderInline).join("<br>")}</p>`);
    paragraph = [];
  };
  const flushList = () => {
    if (!list) return;
    out.push(
      `<${list.type}>${list.items
        .map((item) => `<li>${renderInline(item)}</li>`)
        .join("")}</${list.type}>`
    );
    list = null;
  };
  const flushQuote = () => {
    if (!quote.length) return;
    out.push(`<blockquote>${quote.map(renderInline).join("<br>")}</blockquote>`);
    quote = [];
  };
  const flushAll = () => {
    flushParagraph();
    flushList();
    flushQuote();
  };

  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    const trimmed = line.trim();

    if (!trimmed) {
      flushAll();
      continue;
    }

    // Table: a row containing pipes, followed by a separator row.
    if (
      trimmed.includes("|") &&
      i + 1 < lines.length &&
      /^\s*\|?[\s:|-]+\|[\s:|-]*$/.test(lines[i + 1]) &&
      lines[i + 1].includes("-")
    ) {
      const header = splitTableRow(trimmed);
      const rows = [];
      i += 2;
      while (i < lines.length && lines[i].trim().includes("|")) {
        rows.push(splitTableRow(lines[i].trim()));
        i++;
      }
      i--;
      flushAll();
      out.push(renderTable(header, rows));
      continue;
    }

    const blockPlaceholder = trimmed.match(/^\u0000B(\d+)\u0000$/);
    if (blockPlaceholder) {
      flushAll();
      out.push(codeBlocks[Number(blockPlaceholder[1])] || "");
      continue;
    }

    const heading = trimmed.match(/^(#{1,4})\s+(.*)$/);
    if (heading) {
      flushAll();
      const level = heading[1].length;
      out.push(`<h${level}>${renderInline(heading[2])}</h${level}>`);
      continue;
    }

    if (/^(-{3,}|\*{3,}|_{3,})$/.test(trimmed)) {
      flushAll();
      out.push("<hr>");
      continue;
    }

    const bullet = line.match(/^\s*[-*+]\s+(.*)$/);
    if (bullet) {
      flushParagraph();
      flushQuote();
      if (!list || list.type !== "ul") {
        flushList();
        list = { type: "ul", items: [] };
      }
      list.items.push(bullet[1]);
      continue;
    }

    const numbered = line.match(/^\s*\d+[.)]\s+(.*)$/);
    if (numbered) {
      flushParagraph();
      flushQuote();
      if (!list || list.type !== "ol") {
        flushList();
        list = { type: "ol", items: [] };
      }
      list.items.push(numbered[1]);
      continue;
    }

    const quoted = line.match(/^\s*&gt;\s?(.*)$/);
    if (quoted) {
      flushParagraph();
      flushList();
      quote.push(quoted[1]);
      continue;
    }

    flushList();
    flushQuote();
    paragraph.push(trimmed);
  }

  flushAll();

  let html = out.join("");
  html = html.replace(/\u0000B(\d+)\u0000/g, (match, index) => codeBlocks[Number(index)] || "");
  html = html.replace(/\u0000I(\d+)\u0000/g, (match, index) => codeSpans[Number(index)] || "");
  return html;
}

function addCodeCopyButtons(bubble) {
  bubble.querySelectorAll(".code-block").forEach((block) => {
    const btn = block.querySelector(".code-copy-btn");
    if (!btn || btn.dataset.wired === "1") return;
    btn.dataset.wired = "1";
    btn.addEventListener("click", async () => {
      const code = block.querySelector("code")?.textContent || "";
      const ok = await copyToClipboard(code);
      btn.textContent = ok ? "Copied" : "Copy failed";
      setTimeout(() => { btn.textContent = "Copy"; }, 1500);
    });
  });
  // Fallback for plain <pre> blocks without a header.
  bubble.querySelectorAll("pre").forEach((pre) => {
    if (pre.closest(".code-block")) return;
    if (pre.querySelector(".code-copy-btn")) return;
    const button = document.createElement("button");
    button.type = "button";
    button.className = "code-copy-btn";
    button.textContent = "Copy";
    button.setAttribute("aria-label", "Copy this code block");
    button.addEventListener("click", async () => {
      const code = pre.querySelector("code")?.textContent || pre.textContent;
      const ok = await copyToClipboard(code);
      button.textContent = ok ? "Copied" : "Copy failed";
      setTimeout(() => { button.textContent = "Copy"; }, 1500);
    });
    pre.appendChild(button);
  });
}

function setMessageContent(bubble, text) {
  rawMessageText.set(bubble, text);
  bubble.innerHTML = renderMarkdownLite(text);
  addCodeCopyButtons(bubble);
  const actions = bubble.parentElement?.querySelector(".msg-actions");
  if (actions && text.trim()) actions.classList.remove("hidden");
}

async function copyToClipboard(text) {
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // Fall through to the old selection-based path.
  }
  try {
    const helper = document.createElement("textarea");
    helper.value = text;
    helper.setAttribute("readonly", "");
    helper.className = "copy-helper";
    document.body.appendChild(helper);
    helper.select();
    const ok = document.execCommand("copy");
    helper.remove();
    return ok;
  } catch {
    return false;
  }
}

async function copyMessage(bubble, button) {
  const text = rawMessageText.get(bubble) || bubble.textContent || "";
  if (!text.trim()) return;
  const ok = await copyToClipboard(text);
  showToast(ok ? "Copied." : "Could not copy.");
  if (!ok) return;
  // Morph icon to checkmark
  const svg = button.querySelector("svg");
  if (svg) {
    svg.innerHTML = '<path d="M4.5 10.4l3.4 3.4 7.6-8.2" stroke="currentColor" stroke-width="2" fill="none" stroke-linecap="round" stroke-linejoin="round"/>';
  }
  button.classList.add("is-copied");
  setTimeout(() => {
    if (svg) {
      svg.innerHTML = '<rect x="8" y="8" width="9" height="9" rx="2" stroke="currentColor" stroke-width="1.5" fill="none"/><path d="M5 12.5h-.5A1.5 1.5 0 0 1 3 11V4.5A1.5 1.5 0 0 1 4.5 3H11a1.5 1.5 0 0 1 1.5 1.5V5" stroke="currentColor" stroke-width="1.5" fill="none"/>';
    }
    button.classList.remove("is-copied");
  }, 1500);
}

let userScrolledUp = false;

function scrollToBottom(force = false) {
  const el = document.getElementById("messages");
  if (!el) return;
  if (!force && userScrolledUp) return;
  el.scrollTo({ top: el.scrollHeight, behavior: "smooth" });
  const btn = document.getElementById("scroll-bottom-btn");
  if (btn) btn.classList.add("hidden");
}

function updateScrollButton() {
  const el = document.getElementById("messages");
  const btn = document.getElementById("scroll-bottom-btn");
  if (!el || !btn) return;
  const atBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 40;
  if (atBottom) {
    userScrolledUp = false;
    btn.classList.add("hidden");
  } else {
    btn.classList.remove("hidden");
  }
}

function autoGrow(el) {
  el.style.height = "auto";
  el.style.height = Math.min(el.scrollHeight, 140) + "px";
  const sendBtn = document.getElementById("send-btn");
  if (sendBtn) {
    const generating = sendBtn.dataset.generating === "1";
    const hasText = el.value.trim().length > 0;
    sendBtn.disabled = generating || !hasText;
    sendBtn.classList.toggle("has-text", hasText && !generating);
  }
}

function handleComposerKeydown(event) {
  if (event.key === "Enter" && !event.shiftKey) {
    const sendBtn = document.getElementById("send-btn");
    if (sendBtn.disabled) return;
    event.preventDefault();
    sendMessage();
  }
}

// Only one answer may be streaming at a time. The Stop button aborts the
// browser's read loop; the queued backend job still finishes on the GPU.
let activeStreamController = null;

function setGenerating(on) {
  const sendBtn = document.getElementById("send-btn");
  const input = document.getElementById("message-input");
  const stopBtn = document.getElementById("stop-btn");
  if (sendBtn) {
    sendBtn.disabled = on;
    sendBtn.dataset.generating = on ? "1" : "0";
    sendBtn.classList.toggle("has-text", !on && !!input?.value.trim());
  }
  if (stopBtn) stopBtn.classList.toggle("hidden", !on);
  // The composer stays usable while an answer streams: the person can type
  // the next question, and Enter is already blocked by sendBtn.disabled.
  if (input) input.setAttribute("aria-busy", on ? "true" : "false");
  const modelSelect = document.getElementById("model-select");
  if (modelSelect) modelSelect.disabled = on;
  const personaBtn = document.getElementById("persona-btn");
  if (personaBtn) personaBtn.disabled = on;
  const tierBtn = document.getElementById("tier-btn");
  if (tierBtn) tierBtn.disabled = on;
  const localToggle = document.getElementById("local-only-toggle");
  if (localToggle) localToggle.disabled = on;
  if (on) closeComposerMenus(null);
}

async function loadModelPicker() {
  const wrap = document.getElementById("model-picker-wrap");
  const select = document.getElementById("model-select");
  if (!wrap || !select) return;
  try {
    const res = await apiFetch("/chat/models");
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "Could not load local models.");
    defaultModel = data.default || null;
    selectedModel = selectedModel || defaultModel;
    select.innerHTML = "";
    (data.models || []).forEach((name) => {
      const option = document.createElement("option");
      option.value = name;
      option.textContent = name;
      option.selected = name === selectedModel;
      select.appendChild(option);
    });
    wrap.classList.toggle("hidden", !data.enabled || !data.models || data.models.length < 2);
  } catch {
    wrap.classList.add("hidden");
  }
}

function updateLocalOnlyBadge() {
  const badge = document.getElementById("local-only-badge");
  if (badge) badge.classList.toggle("hidden", !(localOnly && localOnlyAvailable));
  const wrap = document.getElementById("local-only-wrap");
  if (wrap) wrap.classList.toggle("active", Boolean(localOnly && localOnlyAvailable));
}

// ── Composer option menus ───────────────────────────────────────────
// A native <select> cannot show a description or match the vault palette,
// so Style and Speed use a small accessible listbox built from DOM nodes.
// The panel is positioned with fixed coordinates: on a phone the options
// row scrolls horizontally, and an absolutely positioned child would be
// clipped by that overflow.

const composerMenus = new Map();

function closeComposerMenus(exceptPanel) {
  composerMenus.forEach((menu, panel) => {
    if (panel !== exceptPanel) menu.close();
  });
}

function createComposerMenu({ buttonId, panelId, valueId, onPick }) {
  const button = document.getElementById(buttonId);
  const panel = document.getElementById(panelId);
  const valueEl = document.getElementById(valueId);
  if (!button || !panel || !valueEl) return null;

  // iOS Safari makes any ancestor with -webkit-overflow-scrolling: touch the
  // containing block for position: fixed descendants. The menu lived inside
  // the horizontally scrolling .composer-options row, so on a phone it was
  // clipped to that ~37px strip and never appeared even though it was open.
  // Reparenting the panel to <body> puts it beyond every ancestor's overflow
  // and scrolling clip. IDs, listeners and positioning are unchanged.
  if (panel.parentElement !== document.body) {
    document.body.appendChild(panel);
  }

  const state = { options: [], value: null, open: false };
  let lastPlacement = null;

  function currentLabel() {
    const match = state.options.find((option) => option.id === state.value);
    return match ? match.label : "";
  }

  function syncLabel() {
    valueEl.textContent = currentLabel() || "Choose";
    button.disabled = state.options.length < 2;
  }

  function placePanel() {
    panel.classList.remove("hidden");
    try {
      panel.style.visibility = "hidden";
      panel.style.maxHeight = "";
      panel.style.overflowY = "";

      const rect = button.getBoundingClientRect();
      const margin = 12;
      const gap = 8;
      const width = panel.offsetWidth;
      let height = panel.offsetHeight;

      // The composer is pinned to the bottom of the screen, so a menu opened
      // downward runs off the viewport (worse on a phone). Anchor the panel's
      // bottom edge to the trigger and open upward on every screen size, and
      // only fall back to opening below when there is no usable room above.
      // Measure against the *visual* viewport so an on-screen keyboard does not
      // push the panel out of the visible area.
      const vv = window.visualViewport;
      const viewport = vv && vv.scale <= 1.1
        ? { top: vv.offsetTop, left: vv.offsetLeft, width: vv.width, height: vv.height }
        : { top: 0, left: 0, width: window.innerWidth, height: window.innerHeight };
      const viewTop = viewport.top;
      const viewBottom = viewport.top + viewport.height;
      const viewLeft = viewport.left;
      const viewRight = viewport.left + viewport.width;

      const left = Math.min(
        Math.max(viewLeft + margin, rect.left),
        Math.max(viewLeft + margin, viewRight - width - margin)
      );

      const spaceAbove = rect.top - gap - (viewTop + margin);
      const spaceBelow = viewBottom - margin - (rect.bottom + gap);
      const openUp = spaceAbove >= Math.min(height, 180) || spaceAbove > spaceBelow;
      const available = Math.max(120, openUp ? spaceAbove : spaceBelow);

      if (height > available) {
        panel.style.maxHeight = Math.round(available) + "px";
        panel.style.overflowY = "auto";
        // re-measure after constraining
        height = panel.offsetHeight;
      }

      let top = openUp ? rect.top - gap - height : rect.bottom + gap;
      top = Math.min(
        Math.max(viewTop + margin, top),
        Math.max(viewTop + margin, viewBottom - height - margin)
      );

      panel.dataset.side = openUp ? "above" : "below";
      panel.style.left = Math.round(left) + "px";
      panel.style.top = Math.round(top) + "px";
      lastPlacement = {
        top: rect.top,
        left: rect.left,
        width: rect.width,
        viewWidth: Math.round(viewport.width),
        viewHeight: Math.round(viewport.height),
      };
    } finally {
      // Never leave the panel stuck invisible if a measurement throws.
      panel.style.visibility = "";
    }
  }

  function renderPanel() {
    panel.innerHTML = "";
    state.options.forEach((option, index) => {
      const item = document.createElement("button");
      item.type = "button";
      item.className = "menu-option";
      item.id = panelId + "-option-" + index;
      item.setAttribute("role", "option");
      item.setAttribute(
        "aria-selected",
        option.id === state.value ? "true" : "false"
      );
      item.tabIndex = -1;

      item.appendChild(createIcon("check")).classList.add("menu-option-check");

      const text = document.createElement("span");
      text.className = "menu-option-text";
      const label = document.createElement("span");
      label.className = "menu-option-label";
      label.textContent = option.label;
      text.appendChild(label);
      if (option.description) {
        const desc = document.createElement("span");
        desc.className = "menu-option-desc";
        desc.textContent = option.description;
        text.appendChild(desc);
      }
      item.appendChild(text);

      item.addEventListener("click", () => choose(option.id));
      item.addEventListener("keydown", onPanelKeydown);
      panel.appendChild(item);
    });
  }

  function optionNodes() {
    return Array.from(panel.querySelectorAll(".menu-option"));
  }

  function focusOption(index) {
    const nodes = optionNodes();
    if (!nodes.length) return;
    const bounded = Math.min(Math.max(0, index), nodes.length - 1);
    nodes.forEach((node, i) => { node.tabIndex = i === bounded ? 0 : -1; });
    panel.setAttribute("aria-activedescendant", nodes[bounded].id);
    const picked = nodes[bounded];
    picked.focus({ preventScroll: true });
    // On a very short window the panel scrolls internally, so keep the
    // highlighted option visible without moving the page itself.
    if (panel.scrollHeight > panel.clientHeight + 1) {
      const top = picked.offsetTop;
      const bottom = top + picked.offsetHeight;
      if (top < panel.scrollTop) panel.scrollTop = top;
      else if (bottom > panel.scrollTop + panel.clientHeight) {
        panel.scrollTop = bottom - panel.clientHeight;
      }
    }
  }

  function openMenu(focusLast) {
    if (!state.options.length) return;
    closeComposerMenus(panel);
    panel.classList.remove("hidden");
    panel.classList.add("open");
    placePanel();
    state.open = true;
    button.setAttribute("aria-expanded", "true");
    const selectedIndex = Math.max(
      0,
      state.options.findIndex((option) => option.id === state.value)
    );
    focusOption(focusLast ? state.options.length - 1 : selectedIndex);
  }

  function closeMenu(returnFocus) {
    if (!state.open) return;
    state.open = false;
    lastPlacement = null;
    panel.classList.add("hidden");
    panel.classList.remove("open");
    panel.removeAttribute("aria-activedescendant");
    button.setAttribute("aria-expanded", "false");
    if (returnFocus) button.focus({ preventScroll: true });
  }

  function choose(id) {
    if (!state.options.some((option) => option.id === id)) return;
    state.value = id;
    syncLabel();
    renderPanel();
    closeMenu(true);
    if (typeof onPick === "function") onPick(id);
  }

  function onPanelKeydown(event) {
    const nodes = optionNodes();
    const index = nodes.indexOf(event.currentTarget);
    if (event.key === "ArrowDown") {
      event.preventDefault();
      focusOption(index + 1);
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      focusOption(index - 1);
    } else if (event.key === "Home") {
      event.preventDefault();
      focusOption(0);
    } else if (event.key === "End") {
      event.preventDefault();
      focusOption(nodes.length - 1);
    } else if (event.key === "Escape") {
      event.preventDefault();
      closeMenu(true);
    } else if (event.key === "Tab") {
      closeMenu(false);
    }
  }

  button.addEventListener("click", (event) => {
    event.stopPropagation();
    if (state.open) closeMenu(true);
    else openMenu(false);
  });
  button.addEventListener("keydown", (event) => {
    if (["ArrowDown", "ArrowUp", "Enter", " "].includes(event.key)) {
      event.preventDefault();
      openMenu(event.key === "ArrowUp");
    } else if (event.key === "Escape") {
      closeMenu(true);
    }
  });

  const menu = {
    setOptions(options, value) {
      state.options = Array.isArray(options) ? options.slice() : [];
      const known = state.options.some((option) => option.id === value);
      state.value = known ? value : (state.options[0] || {}).id || null;
      syncLabel();
      renderPanel();
    },
    getValue() {
      return state.value;
    },
    close() {
      closeMenu(false);
    },
    // Re-anchor an open menu after a scroll/resize (keyboard, address bar).
    // Doing nothing when the trigger has not moved avoids fighting scrolls
    // inside the panel itself.
    reposition() {
      if (!state.open) return;
      const rect = button.getBoundingClientRect();
      const vv = window.visualViewport;
      const viewWidth = Math.round(vv ? vv.width : window.innerWidth);
      const viewHeight = Math.round(vv ? vv.height : window.innerHeight);
      if (
        lastPlacement &&
        Math.abs(rect.top - lastPlacement.top) < 1 &&
        Math.abs(rect.left - lastPlacement.left) < 1 &&
        Math.abs(rect.width - lastPlacement.width) < 1 &&
        viewWidth === lastPlacement.viewWidth &&
        viewHeight === lastPlacement.viewHeight
      ) {
        return;
      }
      placePanel();
    },
    button,
    panel,
  };
  composerMenus.set(panel, menu);
  return menu;
}

let personaMenu = null;
let tierMenu = null;

function setupComposerMenus() {
  personaMenu = createComposerMenu({
    buttonId: "persona-btn",
    panelId: "persona-menu",
    valueId: "persona-value",
    onPick: (id) => { selectedPersona = id; },
  });
  tierMenu = createComposerMenu({
    buttonId: "tier-btn",
    panelId: "tier-menu",
    valueId: "tier-value",
    onPick: (id) => { selectedTier = id; },
  });

  document.addEventListener("click", () => closeComposerMenus(null));
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") closeComposerMenus(null);
  });

  // A phone closing its keyboard, or Chrome hiding the address bar, fires a
  // resize/scroll right as the menu opens. Closing on those events made the
  // menu vanish before it could be seen, so an open menu is re-anchored to
  // its trigger instead. Scrolls inside the menu itself are ignored.
  function repositionOpenMenus() {
    composerMenus.forEach((menu) => menu.reposition());
  }
  repositionMenusHook = repositionOpenMenus;
  window.addEventListener("resize", repositionOpenMenus);
  document.addEventListener("scroll", (event) => {
    const target = event.target;
    if (target instanceof Element && target.closest(".menu-panel")) return;
    repositionOpenMenus();
  }, true);
  if (window.visualViewport) {
    window.visualViewport.addEventListener("resize", repositionOpenMenus);
    window.visualViewport.addEventListener("scroll", repositionOpenMenus);
  }
}

async function loadChatOptions() {
  const personaWrap = document.getElementById("persona-picker");
  const tierWrap = document.getElementById("tier-picker");
  const localWrap = document.getElementById("local-only-wrap");
  const localToggle = document.getElementById("local-only-toggle");

  try {
    const res = await apiFetch("/chat/options");
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "Could not load reply options.");

    const personas = data.personas || {};
    const personaOptions = (personas.options || []).map((persona) => ({
      id: persona.id,
      label: persona.label,
      description: persona.description || "",
    }));
    defaultPersona = personas.default || null;
    selectedPersona = selectedPersona || defaultPersona;
    if (personaMenu) {
      personaMenu.setOptions(personaOptions, selectedPersona);
      selectedPersona = personaMenu.getValue();
    }
    if (personaWrap) {
      personaWrap.classList.toggle(
        "hidden",
        !personas.enabled || personaOptions.length < 2
      );
    }

    const tiers = data.tiers || {};
    const tierOptions = (tiers.options || []).map((tier) => ({
      id: tier.id,
      label: tier.label,
      description: tier.description || "",
    }));
    defaultTier = tiers.default || null;
    selectedTier = selectedTier || defaultTier;
    if (tierMenu) {
      tierMenu.setOptions(tierOptions, selectedTier);
      selectedTier = tierMenu.getValue();
    }
    if (tierWrap) {
      tierWrap.classList.toggle(
        "hidden",
        !tiers.enabled || tierOptions.length < 2
      );
    }

    localOnlyAvailable = Boolean((data.local_only || {}).enabled);
    if (localWrap) localWrap.classList.toggle("hidden", !localOnlyAvailable);
    if (!localOnlyAvailable && localToggle) localToggle.checked = false;
    updateLocalOnlyBadge();
  } catch {
    if (personaWrap) personaWrap.classList.add("hidden");
    if (tierWrap) tierWrap.classList.add("hidden");
    if (localWrap) localWrap.classList.add("hidden");
  }
}

async function ensureConversation() {
  if (currentConversationId) return currentConversationId;
  const res = await apiFetch("/chat/conversations", {
    method: "POST",
    body: JSON.stringify({}),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok || !data.conversation) {
    throw new Error(data.detail || "Could not start a new chat.");
  }
  currentConversationId = data.conversation.id;
  return currentConversationId;
}

async function sendMessage() {
  const sendBtn = document.getElementById("send-btn");
  if (sendBtn.disabled) return;

  const input = document.getElementById("message-input");
  const text = input.value.trim();
  if (!text) return;
  if (text.length > 4000) {
    showToast("Message is too long (max 4000 characters).");
    return;
  }

  input.value = "";
  autoGrow(input);

  // Render user message
  const inner = document.getElementById("messages-inner");
  const emptyState = document.getElementById("empty-state");
  if (emptyState) emptyState.remove();

  const wrapper = document.createElement("div");
  wrapper.className = "msg user";
  const msgInner = document.createElement("div");
  msgInner.className = "msg-inner";
  const msgBody = document.createElement("div");
  msgBody.className = "msg-body";
  const bubble = document.createElement("div");
  bubble.className = "msg-content";
  bubble.textContent = text;
  msgBody.appendChild(bubble);
  msgInner.appendChild(msgBody);
  wrapper.appendChild(msgInner);
  inner.appendChild(wrapper);

  scrollToBottom();

  try {
    await streamAnswer({ message: text });
  } catch (err) {
    console.error("sendMessage error:", err);
    showToast("Error: " + (err.message || "unknown"));
  }
}

function attachFeedback(wrapper, messageId, feedback = null) {
  if (!wrapper || !messageId) return;
  const actions = wrapper.querySelector(".msg-actions");
  if (!actions) return;
  actions.querySelector(".feedback-actions")?.remove();
  const group = document.createElement("span");
  group.className = "feedback-actions";
  group.dataset.messageId = String(messageId);

  [
    { rating: 1, icon: "thumbsUp", label: "Helpful", aria: "Mark this answer as helpful" },
    { rating: -1, icon: "thumbsUp", label: "Not helpful", aria: "Mark this answer as not helpful" },
  ].forEach(({ rating, icon, label, aria }) => {
    const button = createActionButton(icon, label, aria);
    button.classList.add("feedback-btn");
    if (rating === -1) button.classList.add("feedback-down");
    button.setAttribute("aria-pressed", feedback && feedback.rating === rating ? "true" : "false");
    if (feedback && feedback.rating === rating) button.classList.add("active");
    button.addEventListener("click", async () => {
      try {
        if (feedback && feedback.rating === rating) {
          const res = await apiFetch("/chat/messages/" + messageId + "/feedback", {
            method: "DELETE",
          });
          if (!res.ok) throw new Error("Could not remove that rating.");
          attachFeedback(wrapper, messageId, null);
          showToast("Feedback removed.");
          return;
        }
        let note = "";
        if (rating === -1) {
          const answer = prompt("What was wrong? (optional)", feedback?.note || "");
          if (answer === null) return;
          note = answer.trim().slice(0, 1000);
        }
        const res = await apiFetch("/chat/messages/" + messageId + "/feedback", {
          method: "PUT",
          body: JSON.stringify({ rating, note, consent: true }),
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) throw new Error(data.detail || "Could not save feedback.");
        attachFeedback(wrapper, messageId, data.feedback);
        showToast("Thanks — your feedback was saved.");
      } catch (err) {
        showToast(err.message);
      }
    });
    group.appendChild(button);
  });
  actions.appendChild(group);
  actions.classList.remove("hidden");
}

function attachEditUserMessage(wrapper, { conversationId, messageId, userText }) {
  if (!wrapper || !messageId || !conversationId) return;
  const actions = wrapper.querySelector(".msg-actions");
  if (!actions) return;
  actions.querySelector('[data-action="edit-message"]')?.remove();
  const button = createActionButton("pencil", "Edit", "Edit this message and rerun");
  button.dataset.action = "edit-message";
  button.addEventListener("click", async () => {
    const edited = prompt("Edit your message:", userText);
    if (edited === null) return;
    const text = edited.trim();
    if (!text || text === userText) return;
    if (text.length > 4000) {
      showToast("Message is too long (max 4000 characters).");
      return;
    }
    const assistantWrapper = wrapper.nextElementSibling;
    if (!assistantWrapper || !assistantWrapper.classList.contains("assistant")) {
      showToast("There is no answer to rerun.");
      return;
    }
    try {
      const res = await apiFetch(
        "/chat/conversations/" + conversationId + "/messages/" + messageId,
        { method: "PATCH", body: JSON.stringify({ message: text }) }
      );
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || "Could not edit that message.");
      const bubble = wrapper.querySelector(".msg-content");
      bubble.textContent = text;
      rawMessageText.set(bubble, text);
      regenerateContext.set(assistantWrapper, { userMessageId: messageId, userText: text });
      await regenerateAnswer(assistantWrapper);
    } catch (err) {
      showToast(err.message);
    }
  });
  actions.appendChild(button);
  actions.classList.remove("hidden");
}

async function regenerateAnswer(assistantWrapper) {
  const sendBtn = document.getElementById("send-btn");
  if (sendBtn.disabled) return;

  const context = regenerateContext.get(assistantWrapper);
  if (!context || !context.userMessageId || !currentConversationId) {
    showToast("Reopen this chat to regenerate that answer.");
    return;
  }

  // The server replaces the stored answer in place, so the old bubble is
  // removed here and the fresh answer takes its position.
  assistantWrapper.remove();
  await streamAnswer({
    message: context.userText,
    regenerateFromMessageId: context.userMessageId,
  });
}

function attachRegenerate(wrapper, { userMessageId, userText }) {
  if (!wrapper || !userMessageId) return;
  regenerateContext.set(wrapper, { userMessageId, userText });
  const actions = wrapper.querySelector(".msg-actions");
  if (!actions) return;
  if (actions.querySelector('[data-action="regenerate"]')) return;

  const button = createActionButton("refresh", "Regenerate", "Regenerate this answer");
  button.dataset.action = "regenerate";
  button.addEventListener("click", () => regenerateAnswer(wrapper));
  actions.appendChild(button);
  actions.classList.remove("hidden");
}

// A dropped connection must not cost the person an answer the server
// already saved. An SSE POST cannot be resumed, so after a failure that
// happened before any text arrived the page polls the thread and renders
// the stored reply. The token cancels polling as soon as the person sends
// something else, opens another chat, or starts a new one.
const LOST_ANSWER_POLL_MS = 2000;
const LOST_ANSWER_MAX_WAIT_MS = 45000;
let answerRecoveryToken = 0;

function latestKnownMessageId() {
  let latest = 0;
  document.querySelectorAll("#messages-inner .msg[data-message-id]").forEach((node) => {
    const value = Number(node.dataset.messageId);
    if (Number.isFinite(value) && value > latest) latest = value;
  });
  return latest;
}

function waitMs(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function findSavedTurn(conversationId, sinceMessageId, text) {
  const res = await apiFetch(
    "/chat/conversations/" + conversationId + "/messages"
  );
  if (!res.ok) return null;
  const data = await res.json();
  const messages = data.messages || [];
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    const message = messages[index];
    if (message.role !== "user") continue;
    if (Number(message.id) <= sinceMessageId) break;
    if (message.content !== text) continue;
    const next = messages[index + 1];
    return {
      user: message,
      assistant: next && next.role === "assistant" ? next : null,
    };
  }
  return null;
}

function startLostAnswerRecovery({ conversationId, sinceMessageId, message }) {
  const warningWrapper = renderMessage("assistant", "⚠ Connection lost. Please try again.");
  scrollToBottom();
  const notice = warningWrapper.querySelector(".msg-content");
  if (notice) {
    setMessageContent(
      notice,
      "⚠ The connection dropped while Cybertob was answering. " +
      "Checking whether the answer was saved…"
    );
  }
  recoverLostAnswer({
    conversationId,
    sinceMessageId,
    text: message,
    wrapper: warningWrapper,
  });
}

async function recoverLostAnswer({ conversationId, sinceMessageId, text, wrapper }) {
  const token = ++answerRecoveryToken;
  const deadline = Date.now() + LOST_ANSWER_MAX_WAIT_MS;
  while (Date.now() < deadline) {
    if (token !== answerRecoveryToken) return;
    let turn = null;
    try {
      turn = await findSavedTurn(conversationId, sinceMessageId, text);
    } catch {
      turn = null;
    }
    if (token !== answerRecoveryToken) return;
    if (turn && turn.assistant) {
      if (currentConversationId === conversationId) {
        await openConversation(conversationId);
        loadUsage();
        loadConversationList(
          document.getElementById("thread-search")?.value.trim() || ""
        );
        showToast("Recovered the answer that was saved when the connection dropped.");
      } else {
        showToast("Your earlier answer arrived and is saved in that chat.");
      }
      return;
    }
    await waitMs(LOST_ANSWER_POLL_MS);
  }
  if (token !== answerRecoveryToken) return;
  const content = wrapper && wrapper.querySelector(".msg-content");
  if (content) {
    setMessageContent(
      content,
      "⚠ The connection dropped before the answer arrived. Reopen this " +
      "chat in a moment to check whether it was saved, or ask again."
    );
  }
}

async function streamAnswer({ message, regenerateFromMessageId = null }) {
  answerRecoveryToken += 1;
  const sinceMessageId = latestKnownMessageId();
  const controller = new AbortController();
  activeStreamController = controller;
  setGenerating(true);

  const queueStatus = document.getElementById("queue-status");
  const queueStatusText = queueStatus ? queueStatus.querySelector(".status-text") : null;

  // Show queue status immediately
  queueStatus?.classList.remove("hidden", "processing");
  if (queueStatusText) queueStatusText.textContent = "Joining queue...";

  // Use searching indicator for queries that will likely trigger web search
  const isSearchQuery = looksLikeSearchQuery(message);
  const indicatorWrapper = isSearchQuery ? showSearchingIndicator() : showTypingIndicator();
  let bubble = null;
  let assistantWrapper = null;
  let accumulated = "";
  let gotAnyChunk = false;
  let responseStarted = false;
  let doneInfo = null;
  let conversationId = currentConversationId;
  const input = document.getElementById("message-input");

  try {
    conversationId = await ensureConversation();
    const payload = { message, conversation_id: conversationId };
    if (selectedModel && selectedModel !== defaultModel) payload.model = selectedModel;
    if (selectedPersona && selectedPersona !== defaultPersona) {
      payload.persona = selectedPersona;
    }
    if (selectedTier) payload.tier = selectedTier;
    if (localOnly && localOnlyAvailable) payload.local_only = true;
    if (regenerateFromMessageId) {
      payload.regenerate_from_message_id = regenerateFromMessageId;
    }

    const res = await apiFetch("/chat/stream", {
      method: "POST",
      body: JSON.stringify(payload),
      signal: controller.signal,
    });

    // Read source header before consuming body
    const source = res.headers.get("X-Cybertob-Source");
    const badgeLabel =
      source === "search" ? "Searched the web" :
      source === "file" ? "From your file" :
      source === "knowledge_base" ? "From knowledge base" :
      null;

    if (!res.ok) {
      let detail = "Something went wrong.";
      try {
        const errData = await res.json();
        detail = errData.detail || detail;
      } catch {}
      indicatorWrapper.remove();
      queueStatus?.classList.add("hidden");
      if (res.status >= 500 && !regenerateFromMessageId && conversationId) {
        // A gateway error can arrive after the answer was stored.
        startLostAnswerRecovery({ conversationId, sinceMessageId, message });
      } else {
        renderMessage("assistant", "⚠ " + detail);
        scrollToBottom();
      }
      focusComposer();
      return;
    }

    const reader = res.body.getReader();
    const decoder = new TextDecoder();

    // Parse SSE events
    let buffer = "";
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });

      // Process complete SSE events (separated by \n\n)
      const events = buffer.split("\n\n");
      buffer = events.pop() || ""; // Keep incomplete event in buffer

      for (const event of events) {
        if (!event.trim()) continue;

        // Parse SSE format: "data: {...}\n\n"
        const dataMatch = event.match(/^data:\s*(.+)$/m);
        if (!dataMatch) continue;

        try {
          const data = JSON.parse(dataMatch[1]);

          if (data.type === "status") {
            // Queue status update
            updateQueueStatus(queueStatus, queueStatusText, data, responseStarted);
          } else if (data.type === "chunk") {
            // Response chunk - start showing the response
            if (!responseStarted) {
              responseStarted = true;
              indicatorWrapper.remove();
              queueStatus?.classList.add("processing");
              if (queueStatusText) queueStatusText.textContent = "Generating response...";

              assistantWrapper = renderMessage("assistant", "", true, badgeLabel);
              assistantWrapper.classList.add("generating");
              const avatar = assistantWrapper.querySelector(".msg-avatar");
              if (avatar) avatar.classList.add("generating");
              bubble = assistantWrapper.querySelector(".msg-content");
              bubble.classList.add("generating");
            }
            gotAnyChunk = true;
            accumulated += data.content;
            setMessageContent(bubble, accumulated);
            scrollToBottom();
          } else if (data.type === "done") {
            // Final IDs: lets the browser offer Regenerate without a refetch.
            doneInfo = data;
          } else if (data.type === "error") {
            indicatorWrapper.remove();
            queueStatus?.classList.add("hidden");
            // If part of an answer already arrived, keep it and add the
            // warning below it instead of throwing the text away.
            if (bubble && accumulated) {
              setMessageContent(bubble, accumulated + "\n\n⚠ " + data.message);
            } else {
              renderMessage("assistant", "⚠ " + data.message);
            }
            scrollToBottom();
            focusComposer();
            return;
          } else if (data.type === "heartbeat") {
            // The server keeps the connection warm while the model thinks.
            if (responseStarted) {
              queueStatus?.classList.remove("hidden");
              queueStatus?.classList.add("processing");
              if (queueStatusText) queueStatusText.textContent = "Still working…";
            }
          } else if (data.type === "queue_info") {
            // Initial queue info - could show overall stats
            console.log("Queue info:", data);
          }
        } catch (e) {
          console.warn("Failed to parse SSE event:", event, e);
        }
      }
    }

    if (assistantWrapper) {
      assistantWrapper.classList.remove("generating");
      const avatar = assistantWrapper.querySelector(".msg-avatar");
      if (avatar) avatar.classList.remove("generating");
      if (bubble) bubble.classList.remove("generating");
    }

    if (!gotAnyChunk) {
      indicatorWrapper.remove();
      queueStatus?.classList.add("hidden");
      renderMessage("assistant", "⚠ The answer didn't arrive. Please try again.");
    } else if (!doneInfo && assistantWrapper) {
      // The server's last event is "done". If the connection ends without
      // it, the text above is only part of an answer. Say so instead of
      // presenting a cut-off sentence as if it were complete.
      const inner = assistantWrapper.querySelector(".msg-inner");
      const note = document.createElement("p");
      note.className = "stream-cutoff";
      note.textContent =
        "The connection ended before this answer finished. Reopen the chat " +
        "to see the saved answer, or ask again.";
      if (inner) inner.appendChild(note);
      showToast("The answer was cut off. Please try again.");
    }
  } catch (err) {
    indicatorWrapper.remove();
    queueStatus?.classList.add("hidden");
    if (err && err.name === "AbortError") {
      // The person pressed Stop. Keep whatever had already been rendered;
      // this is not an error, so no warning line and no ⚠.
      if (!gotAnyChunk) {
        bubble?.closest(".msg")?.remove();
        renderMessage("assistant", "Stopped.");
        scrollToBottom();
      }
      showToast("Stopped.");
    } else if (bubble) {
      const detail = err && err.message ? err.message : "Connection lost.";
      setMessageContent(bubble, (accumulated ? accumulated + "\n\n" : "") + "⚠ " + detail);
      scrollToBottom();
    } else {
      let detail = err && err.message ? err.message : "Connection lost.";
      const networkDrop = /load failed|failed to fetch|networkerror|network error|connection (?:closed|reset)/i.test(detail);
      if (networkDrop && !regenerateFromMessageId && conversationId) {
        // The server may already have stored the answer. Say what is
        // happening, then look for it instead of asking the person to
        // retype a question the model already answered.
        startLostAnswerRecovery({ conversationId, sinceMessageId, message });
      } else {
        if (networkDrop) detail = "Connection lost. Please try again.";
        renderMessage("assistant", "⚠ " + detail);
        scrollToBottom();
      }
    }
  } finally {
    if (activeStreamController === controller) activeStreamController = null;
    setGenerating(false);
    focusComposer();

    // Only the newest answer stays regenerable; older buttons would fail
    // the server's "latest exchange only" rule.
    if (doneInfo && assistantWrapper) {
      if (doneInfo.assistant_message_id) {
        assistantWrapper.dataset.messageId = String(doneInfo.assistant_message_id);
      }
      addAnswerMeta(assistantWrapper, doneInfo);
      maybeShowSearchDisclosure(
        assistantWrapper.querySelector(".msg-inner"),
        doneInfo
      );
      if (doneInfo.assistant_message_id) {
        attachFeedback(assistantWrapper, doneInfo.assistant_message_id);
      }
      const userWrappers = document.querySelectorAll(".msg.user");
      const latestUserWrapper = userWrappers[userWrappers.length - 1];
      document.querySelectorAll('[data-action="edit-message"]').forEach((button) => button.remove());
      attachEditUserMessage(latestUserWrapper, {
        conversationId: doneInfo.conversation_id,
        messageId: doneInfo.user_message_id,
        userText: message,
      });
      document.querySelectorAll('[data-action="regenerate"]').forEach((button) => {
        if (!assistantWrapper.contains(button)) button.remove();
      });
      attachRegenerate(assistantWrapper, {
        userMessageId: doneInfo.user_message_id,
        userText: message,
      });
    }

    loadConversationList(document.getElementById("thread-search")?.value.trim() || "");
    loadUsage();
    // Hide queue status after a delay
    setTimeout(() => {
      queueStatus?.classList.add("hidden");
      queueStatus?.classList.remove("processing");
    }, 3000);
  }
}

function updateQueueStatus(queueStatusEl, textEl, data, responseStarted) {
  if (responseStarted) {
    // Already generating response
    queueStatusEl.classList.add("processing");
    textEl.textContent = "Generating response...";
    return;
  }

  const status = data.status;
  const position = data.position;
  const wait = data.estimated_wait_seconds;

  queueStatusEl.classList.remove("processing");

  if (status === "waiting" || status === "queued") {
    if (position <= 0) {
      textEl.textContent = "Waiting for previous requests to complete...";
    } else if (position === 1) {
      textEl.textContent = "You're next! Generating response...";
    } else {
      const mins = Math.floor(wait / 60);
      const secs = Math.floor(wait % 60);
      if (mins > 0) {
        textEl.textContent = `${position} people ahead of you. Estimated wait: ${mins}m ${secs}s`;
      } else {
        textEl.textContent = `${position} people ahead of you. Estimated wait: ${secs}s`;
      }
    }
  } else if (status === "processing") {
    queueStatusEl.classList.add("processing");
    textEl.textContent = "Generating response...";
  } else if (status === "completed") {
    textEl.textContent = "Response ready";
  } else if (status === "failed") {
    textEl.textContent = `Error: ${data.error || "Unknown error"}`;
  } else if (status === "cancelled") {
    textEl.textContent = "Request cancelled";
  } else {
    textEl.textContent = "Unknown status";
  }
}

function showTypingIndicator() {
  const inner = document.getElementById("messages-inner");
  const wrapper = document.createElement("div");
  wrapper.className = "msg assistant";
  wrapper.innerHTML = `<div class="typing-indicator"><span></span><span></span><span></span></div>`;
  inner.appendChild(wrapper);
  scrollToBottom();
  return wrapper;
}

function showSearchingIndicator() {
  const inner = document.getElementById("messages-inner");
  const wrapper = document.createElement("div");
  wrapper.className = "msg assistant";
  wrapper.innerHTML = `
    <div class="searching-indicator">
      <div class="spinner"></div>
      <span>Searching the web</span>
      <span class="pulse-dots"><span></span><span></span><span></span></span>
    </div>`;
  inner.appendChild(wrapper);
  scrollToBottom();
  return wrapper;
}

// Client-side heuristic: does this message look like it will trigger a web search?
function looksLikeSearchQuery(text) {
  const lower = text.toLowerCase().trim();
  // Explicit search triggers
  if (/^(search for|search:|search|look up|look for|google)\s*:?\s/.test(lower)) return true;
  // Time-sensitive patterns (matches backend _TIME_SENSITIVE_PATTERN)
  if (/\b(who (is|are) the current|who won|who is currently|latest|most recent|this year|right now|as of (today|now)|currently|today's|current (president|prime minister|ceo|champion|pope|king|queen|leader)|202[4-9]|203\d)\b/i.test(text)) return true;
  return false;
}

function triggerUpload() {
  document.getElementById("file-input").click();
}

async function handleFileSelected(event) {
  const file = event.target.files[0];
  event.target.value = "";
  if (!file) return;

  const formData = new FormData();
  formData.append("file", file);

  try {
    const res = await apiFetch("/upload", { method: "POST", body: formData });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "Upload failed");
    showToast(data.note || `Uploaded "${data.filename}"`);
    loadUploads();
  } catch (err) {
    showToast(err.message);
  }
}

async function loadUploads() {
  try {
    const res = await apiFetch("/uploads");
    if (!res.ok) return;
    const uploads = await res.json();
    const list = document.getElementById("upload-list");
    list.innerHTML = "";
    if (uploads.length === 0) {
      list.innerHTML = `<li class="upload-item muted-item">No files yet</li>`;
      return;
    }
    uploads.forEach(u => {
      const li = document.createElement("li");
      li.className = "upload-item";
      li.innerHTML = `<span title="${escapeAttr(u.filename)}">${escapeAttr(u.filename)}</span>
        <button type="button" title="Delete" aria-label="Delete file" data-action="delete-upload">
          <svg viewBox="0 0 20 20" aria-hidden="true" style="width:14px;height:14px;stroke:currentColor;fill:none;stroke-width:1.5;stroke-linecap:round;stroke-linejoin:round">
            <path d="M3.5 5.5h13"/><path d="M7 5.5V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v1.5"/>
            <path d="M5.5 5.5l.7 11a1 1 0 0 0 1 .9h5.6a1 1 0 0 0 1-.9l.7-11"/>
            <path d="M8.5 9v5M11.5 9v5"/>
          </svg>
        </button>`;
      // CSP is nonce/strict for scripts: no inline onclick handlers allowed.
      const deleteButton = li.querySelector('button[data-action="delete-upload"]');
      if (deleteButton) {
        deleteButton.addEventListener("click", () => deleteUpload(u.upload_id));
      }
      list.appendChild(li);
    });
  } catch {}
}

async function deleteUpload(id) {
  try {
    const res = await apiFetch("/uploads/" + id, { method: "DELETE" });
    if (!res.ok) throw new Error("Could not delete file");
    loadUploads();
  } catch (err) {
    showToast(err.message);
  }
}

function escapeAttr(str) {
  return String(str)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

async function exportAccount() {
  try {
    const res = await apiFetch("/account/export");
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "Export failed");

    const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "cybertob-data-export.json";
    a.click();
    URL.revokeObjectURL(url);
    showToast("Your data export has downloaded.");
  } catch (err) {
    showToast(err.message);
  }
}

function confirmDeleteAccount() {
  const sure = confirm(
    "Delete your Cybertob account? This permanently removes your account, " +
    "memory, conversation history, and uploaded files. This cannot be undone."
  );
  if (!sure) return;
  const reallySure = confirm("Are you absolutely sure? This is your last chance to cancel.");
  if (!reallySure) return;
  deleteAccount();
}

async function deleteAccount() {
  try {
    let res = await apiFetch("/account/delete", { method: "DELETE" });

    // If the account has 2FA enabled, the server asks for a fresh code
    // instead of treating this as an expired session (apiFetch is
    // deliberately told not to refresh here).
    if (res.status === 401 && res.headers.get("X-2FA-Required") === "true") {
      const code = prompt(
        "Enter your 6-digit authenticator code (or one backup code) to delete your account:"
      );
      if (!code) return;
      res = await apiFetch("/account/delete", {
        method: "DELETE",
        headers: { "X-2FA-Code": code.trim() },
      });
    }

    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      throw new Error(data.detail || "Could not delete account");
    }

    showToast("Account deleted.");
    setTimeout(logout, 800);
  } catch (err) {
    showToast(err.message);
  }
}

// Session management
async function loadPreferences() {
  const toggle = document.getElementById("shared-cache-toggle");
  try {
    const res = await apiFetch("/account/preferences");
    if (!res.ok) return;
    const data = await res.json();
    if (toggle) toggle.checked = data.shared_cache_enabled !== false;
    onboardingSeen = data.onboarding_seen;
    maybeShowWelcome();
  } catch {}
}

async function saveSharedCachePreference(toggle) {
  const desired = toggle.checked;
  toggle.disabled = true;
  try {
    const res = await apiFetch("/account/preferences", {
      method: "PUT",
      body: JSON.stringify({ shared_cache_enabled: desired }),
    });
    if (!res.ok) throw new Error("Could not save this setting.");
    const data = await res.json();
    toggle.checked = data.shared_cache_enabled !== false;
    if (typeof data.onboarding_seen === "boolean") {
      onboardingSeen = data.onboarding_seen;
    }
    showToast(
      desired
        ? "Shared answers are on."
        : "Shared answers are off. Your searches stay out of the shared cache."
    );
  } catch (err) {
    toggle.checked = !desired;
    showToast(err.message || "Could not save this setting.");
  } finally {
    toggle.disabled = false;
  }
}

// ── Welcome guide and modal behaviour (Phase 2C) ─────────────────────
//
// The guide is shown once per account. The flag lives in the database, so
// a second device does not repeat it, and localStorage stays free of app
// state. It remains available from Tools → How it works for anyone who
// wants it again.

async function markOnboardingSeen() {
  if (onboardingSeen === true) return;
  onboardingSeen = true;
  try {
    await apiFetch("/account/preferences", {
      method: "PUT",
      body: JSON.stringify({ onboarding_seen: true }),
    });
  } catch {
    // The guide is a courtesy, not a gate. If the request fails the note
    // may appear once more on the next login, which is harmless.
  }
}

function openWelcomeModal() {
  const modal = document.getElementById("welcome-modal");
  if (!modal) return;
  modal.classList.remove("hidden");
}

function closeWelcomeModal() {
  const modal = document.getElementById("welcome-modal");
  if (modal) modal.classList.add("hidden");
  markOnboardingSeen();
}

function maybeShowWelcome() {
  if (welcomeShownThisSession) return;
  if (onboardingSeen !== false) return;
  // Do not stack the guide on a panel the user is already reading; the
  // backup-code screen right after enrollment is the common case. The
  // guide will appear on the next visit instead.
  if (document.querySelector(".modal-backdrop:not(.hidden)")) return;
  welcomeShownThisSession = true;
  openWelcomeModal();
}

// Escape used to close only the memory viewer, and opening a panel did not
// move keyboard focus at all. One observer now covers every backdrop:
// focus moves onto the card when it opens, returns to the button that
// opened it when it closes, and Escape dismisses the topmost panel. The
// backup-code screen deliberately has no closer: it is the only way to
// continue first-login enrollment, so Escape must not strand the user.

const modalOpeners = new WeakMap();

const MODAL_CLOSERS = {
  "memory-modal": closeMemoryViewer,
  "knowledge-modal": closeKnowledgeViewer,
  "api-keys-modal": closeApiKeysModal,
  "admin-modal": closeAdminConsole,
  "welcome-modal": closeWelcomeModal,
};

function setupModalBehaviour() {
  const backdrops = Array.from(document.querySelectorAll(".modal-backdrop"));
  if (!backdrops.length) return;

  const sync = (modal) => {
    const open = !modal.classList.contains("hidden");
    const wasOpen = modalOpeners.has(modal);
    if (open && !wasOpen) {
      modalOpeners.set(modal, document.activeElement);
      const card = modal.querySelector(".modal-card");
      if (card && typeof card.focus === "function") card.focus();
    } else if (!open && wasOpen) {
      const opener = modalOpeners.get(modal);
      modalOpeners.delete(modal);
      if (opener && opener.isConnected && typeof opener.focus === "function") {
        opener.focus();
      }
    }
  };

  backdrops.forEach(sync);
  const observer = new MutationObserver((entries) => {
    entries.forEach((entry) => sync(entry.target));
  });
  backdrops.forEach((modal) => {
    observer.observe(modal, { attributes: true, attributeFilter: ["class"] });
  });

  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    const open = Array.from(
      document.querySelectorAll(".modal-backdrop:not(.hidden)")
    );
    for (let i = open.length - 1; i >= 0; i -= 1) {
      const closer = MODAL_CLOSERS[open[i].id];
      if (closer) {
        closer();
        return;
      }
    }
  });
}

// ── Personal API keys ────────────────────────────────────────────────

// The plaintext key lives in this variable only until the modal closes.
// It is deliberately never written to localStorage or sessionStorage.
let lastApiKeyPlaintext = "";

function openApiKeysModal() {
  const modal = document.getElementById("api-keys-modal");
  if (!modal) return;
  modal.classList.remove("hidden");
  const result = document.getElementById("api-key-result");
  if (result) result.classList.add("hidden");
  const secret = document.getElementById("api-key-secret");
  if (secret) secret.textContent = "";
  lastApiKeyPlaintext = "";
  loadApiKeys();
}

function closeApiKeysModal() {
  const modal = document.getElementById("api-keys-modal");
  if (modal) modal.classList.add("hidden");
  lastApiKeyPlaintext = "";
  const secret = document.getElementById("api-key-secret");
  if (secret) secret.textContent = "";
  const result = document.getElementById("api-key-result");
  if (result) result.classList.add("hidden");
}

function apiKeyNode(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

async function loadApiKeys() {
  const list = document.getElementById("api-key-list");
  const status = document.getElementById("api-key-status");
  if (!list) return;
  try {
    const res = await apiFetch("/account/api-keys");
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "Could not load keys.");
    const keys = data.keys || [];
    list.innerHTML = "";
    if (status) {
      status.textContent =
        (data.active || 0) + " of " + (data.limit || 0) + " active keys.";
    }
    if (!keys.length) {
      list.appendChild(apiKeyNode("li", "muted-item", "No API keys yet."));
      return;
    }
    keys.forEach((key) => {
      const item = apiKeyNode(
        "li",
        "api-key-item" + (key.revoked ? " revoked" : "")
      );
      const text = apiKeyNode("div", "api-key-text");
      text.appendChild(
        apiKeyNode("span", "api-key-prefix", key.prefix + "…")
      );
      text.appendChild(
        apiKeyNode(
          "span",
          "api-key-meta",
          (key.label || "API key") +
            " · created " +
            formatDateTime(key.created_at) +
            (key.last_used_at
              ? " · last used " + formatDateTime(key.last_used_at)
              : " · never used") +
            (key.revoked ? " · revoked" : "")
        )
      );
      item.appendChild(text);
      if (!key.revoked) {
        const revoke = apiKeyNode("button", "link-btn danger", "Revoke");
        revoke.type = "button";
        revoke.addEventListener("click", () =>
          revokeApiKey(key.id, key.prefix)
        );
        item.appendChild(revoke);
      }
      list.appendChild(item);
    });
  } catch (err) {
    list.innerHTML = "";
    list.appendChild(apiKeyNode("li", "muted-item error-text", err.message));
  }
}

async function createApiKey() {
  const labelInput = document.getElementById("api-key-label");
  const button = document.getElementById("api-key-create");
  const label = (labelInput && labelInput.value.trim()) || "";
  if (button) button.disabled = true;
  try {
    let res = await apiFetch("/account/api-keys", {
      method: "POST",
      body: JSON.stringify({ label: label }),
    });

    // A key would outlive a stolen short-lived access token, so the server
    // asks for a fresh 2FA code when the account has 2FA enabled.
    if (res.status === 401 && res.headers.get("X-2FA-Required") === "true") {
      const code = prompt(
        "Enter your 6-digit authenticator code (or one backup code) to create an API key:"
      );
      if (!code) return;
      res = await apiFetch("/account/api-keys", {
        method: "POST",
        body: JSON.stringify({ label: label, totp_code: code.trim() }),
      });
    }

    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "Could not create the key.");
    lastApiKeyPlaintext = data.key || "";
    const result = document.getElementById("api-key-result");
    const secret = document.getElementById("api-key-secret");
    const resultText = document.getElementById("api-key-result-text");
    if (secret) secret.textContent = lastApiKeyPlaintext;
    if (resultText) resultText.textContent = data.message || "Copy this key now.";
    if (result) result.classList.remove("hidden");
    if (labelInput) labelInput.value = "";
    await loadApiKeys();
    showToast("API key created. Copy it now.");
  } catch (err) {
    showToast(err.message || "Could not create the key.");
  } finally {
    if (button) button.disabled = false;
  }
}

async function revokeApiKey(keyId, prefix) {
  if (!confirm("Revoke the key " + prefix + "…? It will stop working immediately.")) {
    return;
  }
  try {
    const res = await apiFetch("/account/api-keys/" + encodeURIComponent(keyId), {
      method: "DELETE",
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "Could not revoke the key.");
    showToast("Key revoked.");
    await loadApiKeys();
  } catch (err) {
    showToast(err.message || "Could not revoke the key.");
  }
}

async function copyApiKey() {
  if (!lastApiKeyPlaintext) return;
  try {
    await copyToClipboard(lastApiKeyPlaintext);
    showToast("Key copied.");
  } catch {
    showToast("Could not copy. Select the key and copy it manually.");
  }
}

async function loadSessions() {
  try {
    const res = await apiFetch("/account/sessions");
    if (!res.ok) return;
    const data = await res.json();
    const sessions = data.sessions || [];
    const list = document.getElementById("session-list");
    if (!list) return;
    list.innerHTML = "";
    if (sessions.length === 0) {
      const empty = document.createElement("li");
      empty.className = "session-item muted-item";
      empty.textContent = "No active sessions";
      list.appendChild(empty);
      return;
    }

    sessions.forEach((s) => {
      const li = document.createElement("li");
      li.className = "session-item" + (s.is_current ? " session-item-current" : "");

      const info = document.createElement("div");
      info.className = "session-info";

      const head = document.createElement("div");
      head.className = "session-head";
      const device = document.createElement("span");
      device.className = "session-device";
      device.title = s.user_agent || "";
      device.textContent = s.device_name || "Unknown device";
      head.appendChild(device);
      if (s.is_current) {
        const badge = document.createElement("span");
        badge.className = "session-current";
        badge.textContent = "This device";
        head.appendChild(badge);
      }
      info.appendChild(head);

      const meta = document.createElement("div");
      meta.className = "session-meta-row";
      const lastUsed = document.createElement("span");
      lastUsed.className = "session-meta";
      lastUsed.textContent = `Last active ${formatDateTime(s.last_used_at)}`;
      meta.appendChild(lastUsed);
      info.appendChild(meta);

      if (s.ip_address) {
        const ip = document.createElement("div");
        ip.className = "session-meta-row";
        const ipLabel = document.createElement("span");
        ipLabel.className = "session-meta";
        ipLabel.textContent = "IP ";
        const ipValue = document.createElement("span");
        ipValue.className = "session-meta session-ip";
        ipValue.textContent = s.ip_address;
        ip.appendChild(ipLabel);
        ip.appendChild(ipValue);
        info.appendChild(ip);
      }

      const created = document.createElement("div");
      created.className = "session-meta-row";
      const createdLabel = document.createElement("span");
      createdLabel.className = "session-meta";
      createdLabel.textContent = `Created ${formatDateTime(s.created_at)}`;
      created.appendChild(createdLabel);
      info.appendChild(created);

      li.appendChild(info);

      if (!s.is_current) {
        const revokeButton = document.createElement("button");
        revokeButton.type = "button";
        revokeButton.className = "session-revoke";
        revokeButton.setAttribute("data-action", "revoke-session");
        revokeButton.title = "Revoke session";
        revokeButton.setAttribute("aria-label", "Revoke session");
        const icon = createIcon("trash");
        icon.setAttribute("width", "14");
        icon.setAttribute("height", "14");
        revokeButton.appendChild(icon);
        revokeButton.addEventListener("click", () => revokeSession(s.jti));
        li.appendChild(revokeButton);
      }

      list.appendChild(li);
    });
  } catch {
    // The sidebar list is a convenience; chat still works without it.
  }
}

function getCurrentSessionJTI() {
  // We can't easily know the current session's JTI from the frontend
  // since we only store the refresh token, not its JTI.
  // This is a limitation - we'll show all sessions with revoke buttons
  // and the user can revoke any including the current one (they'll just need to log in again)
  return null;
}

function formatDateTime(isoString) {
  if (!isoString) return "Unknown";
  try {
    const date = new Date(isoString);
    return date.toLocaleString();
  } catch {
    return isoString;
  }
}

async function revokeSession(jti) {
  const confirmMsg = "Revoke this session? You will be logged out on that device.";
  if (!confirm(confirmMsg)) return;
  try {
    const res = await apiFetch("/account/sessions/" + jti, { method: "DELETE" });
    if (!res.ok) throw new Error("Could not revoke session");
    showToast("Session revoked.");
    loadSessions();
  } catch (err) {
    showToast(err.message);
  }
}

async function revokeAllSessions() {
  const confirmMsg = "Revoke ALL sessions? You will be logged out everywhere, including this device.";
  if (!confirm(confirmMsg)) return;
  const reallySure = confirm("Are you sure? You'll need to log in again on all devices.");
  if (!reallySure) return;
  try {
    const res = await apiFetch("/account/sessions", { method: "DELETE" });
    if (!res.ok) throw new Error("Could not revoke sessions");
    showToast("All sessions revoked.");
    setTimeout(logout, 800);
  } catch (err) {
    showToast(err.message);
  }
}

// ── Security panel ────────────────────────────────────────────────────

async function loadSecurity() {
  try {
    const res = await apiFetch("/account/2fa/status");
    if (!res.ok) return;
    const data = await res.json();
    const el = document.getElementById("two-factor-status");
    if (!el) return;
    if (data.enabled) {
      el.textContent = `2FA on · ${data.backup_codes_remaining} backup codes left`;
    } else {
      el.textContent = "2FA off";
    }
  } catch {
    // The security line is informational; the chat keeps working.
  }
}

async function regenerateBackupCodes() {
  const code = prompt(
    "Enter your 6-digit authenticator code (or one backup code) to create new backup codes:"
  );
  if (!code) return;
  try {
    const res = await apiFetch("/account/2fa/backup-codes/regenerate", {
      method: "POST",
      body: JSON.stringify({ totp_code: code.trim() }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "Could not create new backup codes");
    showBackupCodes(data.backup_codes || [], () => {
      showToast("Old backup codes are now invalid.");
      loadSecurity();
    });
  } catch (err) {
    showToast(err.message);
  }
}

async function changePassword() {
  const current = prompt("Current password:");
  if (!current) return;
  const next = prompt("New password (at least 12 characters):");
  if (!next) return;

  const body = { current_password: current, new_password: next };
  try {
    let res = await apiFetch("/account/password", {
      method: "POST",
      body: JSON.stringify(body),
    });

    if (res.status === 401 && res.headers.get("X-2FA-Required") === "true") {
      const code = prompt(
        "Enter your 6-digit authenticator code (or one backup code) to confirm:"
      );
      if (!code) return;
      res = await apiFetch("/account/password", {
        method: "POST",
        body: JSON.stringify({ ...body, totp_code: code.trim() }),
      });
    }

    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "Could not change password");
    showToast("Password changed. Please log in again.");
    setTimeout(logout, 1200);
  } catch (err) {
    showToast(err.message);
  }
}

// ── Daily message quota ───────────────────────────────────────────────

async function loadUsage() {
  try {
    const res = await apiFetch("/account/usage");
    if (!res.ok) return;
    const usage = await res.json();
    const el = document.getElementById("usage-hint");
    if (!el) return;
    if (usage.limit > 0) {
      el.textContent = `${usage.remaining} of ${usage.limit} messages left today`;
      if (usage.remaining <= Math.ceil(usage.limit * 0.2)) {
        el.classList.add("near-limit");
      } else {
        el.classList.remove("near-limit");
      }
      if (usage.reset_at) {
        const reset = new Date(usage.reset_at);
        el.title = `Your allowance resets at ${reset.toLocaleTimeString([], {
          hour: "2-digit",
          minute: "2-digit",
        })} your time.`;
      }
    } else {
      el.textContent = "";
      el.removeAttribute("title");
    }
  } catch {
    // Usage is a hint, not a gate; the server enforces the real limit.
  }
}

let toastTimer = null;
function showToast(msg) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove("show"), 3200);
}

// A page load has no access token in memory. If the HttpOnly refresh
// cookie is still valid, mint a fresh access token and go straight to the
// chat view; otherwise stay on the login screen.
(async function bootstrapSession() {
  if (await tryRefresh()) {
    enterChatView();
  }
})();

// Global Turnstile widget ID (set after explicit render)
let turnstileWidgetId = null;
let turnstileSitekey = null;
let turnstileConfigLoaded = false;

// Turnstile loads asynchronously and can finish before or after app.js runs.
// The old build relied on the script tag's `onload=onTurnstileLoad` query
// parameter, which raced with this file: Cloudflare warned that the callback
// was still undefined, and a second render attempt was rejected. Polling for
// the API is deterministic and needs no inline handler (the page's CSP
// forbids inline scripts).
function waitForTurnstile(timeoutMs = 8000) {
  return new Promise((resolve) => {
    if (typeof turnstile !== "undefined") {
      resolve(true);
      return;
    }
    const started = Date.now();
    const timer = setInterval(() => {
      if (typeof turnstile !== "undefined") {
        clearInterval(timer);
        resolve(true);
        return;
      }
      if (Date.now() - started >= timeoutMs) {
        clearInterval(timer);
        resolve(false);
      }
    }, 100);
  });
}

// A short, honest message when the widget cannot load at all. A blank gap
// above the Log in button looks like a broken page and gives the visitor no
// way forward; this says what happened and offers a retry.
function showTurnstileUnavailable() {
  const host = document.getElementById("turnstile-container");
  if (!host || host.dataset.failed === "1") return;
  host.dataset.failed = "1";
  host.innerHTML = "";
  const box = document.createElement("div");
  box.className = "turnstile-fallback";
  const text = document.createElement("p");
  text.textContent =
    "Human verification could not load. Please refresh the page.";
  const retry = document.createElement("button");
  retry.type = "button";
  retry.className = "btn-ghost";
  retry.textContent = "Try again";
  retry.addEventListener("click", () => {
    host.dataset.failed = "";
    host.innerHTML = "";
    initTurnstile();
  });
  box.appendChild(text);
  box.appendChild(retry);
  host.appendChild(box);
}

// Render the Turnstile widget with the sitekey
function renderTurnstileWidget() {
  if (typeof turnstile === "undefined") {
    console.error("[Cybertob] Turnstile global not available");
    showTurnstileUnavailable();
    return;
  }
  if (!turnstileSitekey) {
    console.warn("[Cybertob] No sitekey available for Turnstile render");
    return;
  }
  // The widget must not be rendered twice into the same container: Cloudflare
  // rejects the second attempt and the first one is the live widget.
  if (turnstileWidgetId !== null) return;

  const host = document.getElementById("turnstile-container");
  const available = host ? host.clientWidth : 0;
  // "flexible" fills the card but never goes below 300px. On a narrow phone
  // the card is thinner than that, so use the compact widget instead of
  // letting the 300px box bleed past the card edge.
  const widgetSize = available && available < 300 ? "compact" : "flexible";

  try {
    turnstileWidgetId = turnstile.render("#turnstile-container", {
      sitekey: turnstileSitekey,
      theme: "dark",
      size: widgetSize,
      // Widget-level errors (network blocked, invalid sitekey, hostname not
      // allowed, etc.) — log so failures are diagnosable in the console.
      "error-callback": function (code) {
        console.error("[Cybertob] Turnstile widget error code:", code);
      },
      // Token expired (Turnstile tokens live 5 minutes) — get a fresh one.
      "expired-callback": function () {
        console.warn("[Cybertob] Turnstile token expired — resetting widget");
        try { turnstile.reset(turnstileWidgetId); } catch (e) { /* noop */ }
      }
    });
    console.log("[Cybertob] Turnstile widget rendered explicitly");
  } catch (err) {
    console.error("[Cybertob] Turnstile render error:", err);
    showTurnstileUnavailable();
  }
}

// Initialize Turnstile by fetching config
async function initTurnstile() {
  try {
    const res = await fetch(API_BASE + "/config");
    if (!res.ok) {
      console.warn("[Cybertob] Failed to fetch config:", res.status);
      showTurnstileUnavailable();
      return;
    }
    const config = await res.json();

    if (!config.turnstile_enabled) {
      // Turnstile disabled - hide the widget container
      const widget = document.getElementById("turnstile-widget");
      if (widget) widget.classList.add("hidden");
      console.log("[Cybertob] Turnstile disabled via config");
      return;
    }

    turnstileSitekey = config.turnstile_site_key;
    if (!turnstileSitekey) {
      console.warn("[Cybertob] Turnstile enabled but no site key provided");
      showTurnstileUnavailable();
      return;
    }

    turnstileConfigLoaded = true;

    const ready = await waitForTurnstile(8000);
    if (ready) {
      renderTurnstileWidget();
    } else {
      console.error(
        "[Cybertob] Turnstile script did not load (blocked or offline)"
      );
      showTurnstileUnavailable();
    }
  } catch (err) {
    console.error("[Cybertob] Turnstile initialization error:", err);
    showTurnstileUnavailable();
  }
}

// Initialize auth UI after DOM is ready
document.addEventListener("DOMContentLoaded", () => {
  const loginTab = document.getElementById("tab-login");
  const signupTab = document.getElementById("tab-signup");
  const authForm = document.getElementById("auth-form");
  const revokeAllBtn = document.getElementById("revoke-all-sessions-btn");
  const enrollSubmit = document.getElementById("enroll-submit");
  const enrollCancel = document.getElementById("enroll-cancel");
  const enrollCode = document.getElementById("enroll-code");
  const backupContinue = document.getElementById("backup-continue");
  const backupCodesBtn = document.getElementById("backup-codes-btn");
  const changePasswordBtn = document.getElementById("change-password-btn");

  // Sidebar footer buttons
  const uploadBtn = document.getElementById("upload-btn");
  const exportBtn = document.getElementById("export-btn");
  const deleteAccountBtn = document.getElementById("delete-account-btn");
  const usernameDisplay = document.getElementById("username-display");

  // Composer elements
  const attachBtn = document.getElementById("attach-btn");
  const messageInput = document.getElementById("message-input");
  const sendBtn = document.getElementById("send-btn");
  const fileInput = document.getElementById("file-input");

  if (loginTab && signupTab && authForm) {
    loginTab.addEventListener("click", () => switchTab("login"));
    signupTab.addEventListener("click", () => switchTab("signup"));
    authForm.addEventListener("submit", handleAuthSubmit);
    if (revokeAllBtn) {
      revokeAllBtn.addEventListener("click", revokeAllSessions);
    }
    console.log("[Cybertob] Auth UI initialized");
  } else {
    console.error("[Cybertob] Auth elements not found:", { loginTab, signupTab, authForm });
  }

  // Sidebar footer event listeners
  if (uploadBtn) uploadBtn.addEventListener("click", triggerUpload);
  if (exportBtn) exportBtn.addEventListener("click", exportAccount);
  const apiKeysBtn = document.getElementById("api-keys-btn");
  const apiKeysClose = document.getElementById("api-keys-close");
  const apiKeysDone = document.getElementById("api-keys-done");
  const apiKeyCreate = document.getElementById("api-key-create");
  const apiKeyCopy = document.getElementById("api-key-copy");
  if (apiKeysBtn) apiKeysBtn.addEventListener("click", openApiKeysModal);
  if (apiKeysClose) apiKeysClose.addEventListener("click", closeApiKeysModal);
  if (apiKeysDone) apiKeysDone.addEventListener("click", closeApiKeysModal);
  if (apiKeyCreate) apiKeyCreate.addEventListener("click", createApiKey);
  if (apiKeyCopy) apiKeyCopy.addEventListener("click", copyApiKey);
  const sharedCacheToggle = document.getElementById("shared-cache-toggle");
  if (sharedCacheToggle) {
    sharedCacheToggle.addEventListener("change", () =>
      saveSharedCachePreference(sharedCacheToggle)
    );
  }
  if (deleteAccountBtn) deleteAccountBtn.addEventListener("click", confirmDeleteAccount);
  if (usernameDisplay) {
    usernameDisplay.addEventListener("click", (e) => {
      e.stopPropagation();
      const dropdown = document.getElementById("account-menu-dropdown");
      if (dropdown) dropdown.classList.toggle("open");
    });
  }
  const logoutBtn = document.getElementById("logout-btn");
  if (logoutBtn) logoutBtn.addEventListener("click", logout);
  const accountSettingsBtn = document.getElementById("account-settings-btn");
  if (accountSettingsBtn) {
    accountSettingsBtn.addEventListener("click", () => {
      const dropdown = document.getElementById("account-menu-dropdown");
      if (dropdown) dropdown.classList.remove("open");
      // Open account/preferences modal if exists, otherwise just close
    });
  }
  // Close dropdown on outside click
  document.addEventListener("click", (e) => {
    const dropdown = document.getElementById("account-menu-dropdown");
    if (dropdown && !e.target.closest(".account-menu")) {
      dropdown.classList.remove("open");
    }
  });
  if (backupCodesBtn) backupCodesBtn.addEventListener("click", regenerateBackupCodes);
  if (changePasswordBtn) changePasswordBtn.addEventListener("click", changePassword);
  if (backupContinue) backupContinue.addEventListener("click", continueAfterBackupCodes);

  // Conversation threads and memory viewer
  const newChatBtn = document.getElementById("new-chat-btn");
  const threadSearch = document.getElementById("thread-search");
  const memoryBtn = document.getElementById("memory-btn");
  const memoryClose = document.getElementById("memory-close");
  if (newChatBtn) newChatBtn.addEventListener("click", startNewChat);
  const toggleArchivedBtn = document.getElementById("toggle-archived-btn");
  if (toggleArchivedBtn) toggleArchivedBtn.addEventListener("click", toggleArchived);
  const clearAllChatsBtn = document.getElementById("clear-all-chats-btn");
  if (clearAllChatsBtn) clearAllChatsBtn.addEventListener("click", clearAllChats);
  if (threadSearch) {
    threadSearch.addEventListener("input", () => {
      clearTimeout(threadSearchTimer);
      threadSearchTimer = setTimeout(
        () => loadConversationList(threadSearch.value.trim()),
        250
      );
    });
  }
  if (memoryBtn) memoryBtn.addEventListener("click", openMemoryViewer);
  if (memoryClose) memoryClose.addEventListener("click", closeMemoryViewer);
  const memoryClear = document.getElementById("memory-clear");
  if (memoryClear) memoryClear.addEventListener("click", forgetAllMemory);

  // Phase 2C: the welcome guide is reachable again from Tools, and every
  // modal gets focus handling and Escape support from one setup function.
  const helpBtn = document.getElementById("help-btn");
  const welcomeStart = document.getElementById("welcome-start");
  const welcomeClose = document.getElementById("welcome-close");
  if (helpBtn) helpBtn.addEventListener("click", openWelcomeModal);
  if (welcomeStart) welcomeStart.addEventListener("click", closeWelcomeModal);
  if (welcomeClose) welcomeClose.addEventListener("click", closeWelcomeModal);
  setupModalBehaviour();

  // Slice 3/4: shared knowledge and the admin console.
  const knowledgeBtn = document.getElementById("knowledge-btn");
  const knowledgeClose = document.getElementById("knowledge-close");
  const knowledgeDone = document.getElementById("knowledge-done");
  const knowledgeSearch = document.getElementById("knowledge-search");
  const adminBtn = document.getElementById("admin-btn");
  const adminClose = document.getElementById("admin-close");
  if (knowledgeBtn) knowledgeBtn.addEventListener("click", openKnowledgeViewer);
  if (knowledgeClose) knowledgeClose.addEventListener("click", closeKnowledgeViewer);
  if (knowledgeDone) knowledgeDone.addEventListener("click", closeKnowledgeViewer);
  if (knowledgeSearch) {
    let knowledgeTimer = null;
    knowledgeSearch.addEventListener("input", () => {
      clearTimeout(knowledgeTimer);
      knowledgeTimer = setTimeout(
        () => loadKnowledgeEntries(knowledgeSearch.value.trim()),
        300
      );
    });
  }
  if (adminBtn) adminBtn.addEventListener("click", openAdminConsole);
  if (adminClose) adminClose.addEventListener("click", closeAdminConsole);
  document.querySelectorAll(".admin-tab").forEach((button) => {
    button.addEventListener("click", () => setAdminTab(button.dataset.adminTab));
  });
  const adminTabs = document.querySelector(".admin-tabs");
  if (adminTabs) {
    // Roving focus, matching role="tab": Left/Right move between sections,
    // Home/End jump to the edges. Without this the arrow keys a screen
    // reader announces would do nothing.
    adminTabs.addEventListener("keydown", (event) => {
      const handled = ["ArrowLeft", "ArrowRight", "Home", "End"];
      if (!handled.includes(event.key)) return;
      const tabs = Array.from(adminTabs.querySelectorAll(".admin-tab"));
      const index = tabs.indexOf(document.activeElement);
      if (index === -1) return;
      event.preventDefault();
      let next = index;
      if (event.key === "ArrowLeft") {
        next = (index - 1 + tabs.length) % tabs.length;
      } else if (event.key === "ArrowRight") {
        next = (index + 1) % tabs.length;
      } else if (event.key === "Home") {
        next = 0;
      } else if (event.key === "End") {
        next = tabs.length - 1;
      }
      tabs[next].focus();
      setAdminTab(tabs[next].dataset.adminTab);
    });
  }

  // First-login 2FA enrollment
  if (enrollSubmit) enrollSubmit.addEventListener("click", submitEnrollment);
  if (enrollCancel) enrollCancel.addEventListener("click", cancelEnrollment);
  if (enrollCode) {
    enrollCode.addEventListener("keydown", (event) => {
      if (event.key === "Enter") {
        event.preventDefault();
        submitEnrollment();
      }
    });
  }

  // Composer event listeners
  if (attachBtn) attachBtn.addEventListener("click", triggerUpload);
  if (messageInput) {
    messageInput.addEventListener("keydown", handleComposerKeydown);
    messageInput.addEventListener("input", () => autoGrow(messageInput));
  }
  if (sendBtn) sendBtn.addEventListener("click", sendMessage);
  const modelSelect = document.getElementById("model-select");
  if (modelSelect) {
    modelSelect.addEventListener("change", () => { selectedModel = modelSelect.value; });
  }
  setupComposerMenus();
  const localToggle = document.getElementById("local-only-toggle");
  if (localToggle) {
    localToggle.addEventListener("change", () => {
      localOnly = localToggle.checked;
      updateLocalOnlyBadge();
      const indicator = document.getElementById("local-only-indicator");
      if (indicator) indicator.classList.toggle("hidden", !localOnly);
    });
  }
  // Settings popover toggle
  const settingsBtn = document.getElementById("settings-btn");
  const settingsPopover = document.getElementById("settings-popover");
  if (settingsBtn && settingsPopover) {
    settingsBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      settingsPopover.classList.toggle("open");
    });
    document.addEventListener("click", (e) => {
      if (!e.target.closest("#settings-btn") && !e.target.closest("#settings-popover")) {
        settingsPopover.classList.remove("open");
      }
    });
  }
  // Show composer hint on focus
  if (messageInput) {
    const hint = document.getElementById("composer-hint");
    messageInput.addEventListener("focus", () => hint?.classList.add("visible"));
    messageInput.addEventListener("blur", () => hint?.classList.remove("visible"));
  }
  if (fileInput) fileInput.addEventListener("change", handleFileSelected);

  // Stop the current stream. The queued backend job finishes on its own,
  // but this browser stops listening and the composer unlocks.
  const stopBtn = document.getElementById("stop-btn");
  if (stopBtn) {
    stopBtn.addEventListener("click", () => {
      if (activeStreamController) activeStreamController.abort();
    });
  }

  // Mobile sidebar drawer
  const menuBtn = document.getElementById("menu-btn");
  const sidebarClose = document.getElementById("sidebar-close");
  const drawerBackdrop = document.getElementById("drawer-backdrop");
  if (menuBtn) menuBtn.addEventListener("click", openDrawer);
  if (sidebarClose) sidebarClose.addEventListener("click", closeDrawer);
  if (drawerBackdrop) drawerBackdrop.addEventListener("click", closeDrawer);
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      closeDrawer();
      // Open modals close through setupModalBehaviour(), which also
      // covers the panels this handler never knew about.
    }
  });

  // Example prompts fill the composer instead of sending immediately:
  // several of them need a file or a detail added first.
  const messagesInner = document.getElementById("messages-inner");
  if (messagesInner) {
    messagesInner.addEventListener("click", (event) => {
      const promptBtn = event.target.closest("[data-prompt]");
      if (!promptBtn || !messageInput) return;
      messageInput.value = promptBtn.getAttribute("data-prompt") || "";
      autoGrow(messageInput);
      messageInput.focus();
    });
  }

  // Scroll tracking: stop auto-scroll when user scrolls up, show button
  const messagesEl = document.getElementById("messages");
  if (messagesEl) {
    messagesEl.addEventListener("scroll", () => {
      const atBottom = messagesEl.scrollHeight - messagesEl.scrollTop - messagesEl.clientHeight < 40;
      userScrolledUp = !atBottom;
      updateScrollButton();
      // Toggle topbar border on scroll
      const topbar = document.querySelector(".chat-topbar");
      if (topbar) {
        topbar.classList.toggle("scrolled", messagesEl.scrollTop > 0);
      }
    });
  }
  const scrollBottomBtn = document.getElementById("scroll-bottom-btn");
  if (scrollBottomBtn) {
    scrollBottomBtn.addEventListener("click", () => {
      userScrolledUp = false;
      scrollToBottom(true);
    });
  }

  // Theme toggle
  const themeToggle = document.getElementById("theme-toggle");
  if (themeToggle) {
    // Load saved preference or respect system preference
    const saved = document.cookie.match(/cybertob_theme=(\w+)/)?.[1];
    if (saved === "light") {
      document.documentElement.classList.add("light");
    } else if (saved === "dark") {
      document.documentElement.classList.remove("light");
    } else {
      // Respect system preference
      if (window.matchMedia("(prefers-color-scheme: light)").matches) {
        document.documentElement.classList.add("light");
      }
    }
    themeToggle.addEventListener("click", () => {
      document.documentElement.classList.add("theme-switching");
      const isLight = document.documentElement.classList.toggle("light");
      document.cookie = "cybertob_theme=" + (isLight ? "light" : "dark") + ";path=/;max-age=31536000;SameSite=Strict";
      setTimeout(() => document.documentElement.classList.remove("theme-switching"), 260);
    });
  }
  const togglePassword = document.getElementById("toggle-password");
  const passwordInput = document.getElementById("password");
  const capsHint = document.getElementById("caps-hint");
  if (togglePassword && passwordInput) {
    togglePassword.addEventListener("click", () => {
      const showing = passwordInput.type === "text";
      passwordInput.type = showing ? "password" : "text";
      togglePassword.textContent = showing ? "Show" : "Hide";
      togglePassword.setAttribute("aria-pressed", showing ? "false" : "true");
      togglePassword.setAttribute(
        "aria-label",
        showing ? "Show password" : "Hide password"
      );
      passwordInput.focus();
    });
  }
  if (passwordInput && capsHint) {
    const updateCapsHint = (event) => {
      const on =
        typeof event.getModifierState === "function" &&
        event.getModifierState("CapsLock");
      capsHint.classList.toggle("hidden", !on);
    };
    passwordInput.addEventListener("keydown", updateCapsHint);
    passwordInput.addEventListener("keyup", updateCapsHint);
    passwordInput.addEventListener("blur", () => capsHint.classList.add("hidden"));
  }

  // Initialize Turnstile after auth UI
  initTurnstile();
});