"use strict";

const byId = (name) => document.getElementById(name);
const badge = byId("badge");
const overview = byId("overview");
const summary = byId("summary");
const session = byId("session");
const screen = byId("frame");
const waiting = byId("waiting");
const input = byId("input");
const start = byId("start");
const end = byId("end");
const notice = byId("notice");
const keys = new Set([
  "Enter", "Tab", "Shift+Tab", "Escape", "Backspace", "Delete", "Home", "End",
  "ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "PageUp", "PageDown", "Control+a",
]);
let active = null;
let frameURL = null;
let view = null;
let events = Promise.resolve();
let composing = false;
let requestsInQueue = 0;
let signingIn = false;

async function request(path, data, token, currentView) {
  const headers = {};
  if (token) headers["X-Pairing-Session"] = token;
  if (currentView) headers["X-Bridge-View"] = currentView;
  if (data !== undefined) headers["Content-Type"] = "application/json";
  const response = await fetch(path, {
    method: data === undefined ? "GET" : "POST",
    body: data === undefined ? undefined : JSON.stringify(data),
    headers, cache: "no-store", redirect: "manual", mode: "same-origin",
    signal: AbortSignal.timeout(20000),
  });
  if (response.type === "opaqueredirect" && !signingIn) {
    signingIn = true;
    window.location.replace("/");
  }
  return response;
}

function state(label, value) {
  badge.textContent = label;
  badge.dataset.state = value;
}

async function refresh() {
  if (active || overview.hidden || start.dataset.pending || signingIn) return;
  try {
    const response = await request("status");
    if (!response.ok) throw new Error();
    const result = await response.json();
    if (active || start.dataset.pending) return;
    if (result.busy) {
      state("Pairing in progress", "checking");
      summary.textContent = "Another pairing window is open.";
    } else if (result.connected) {
      state("Connected", "connected");
      summary.textContent = "The bridge can see your Google Messages inbox.";
    } else {
      state("Google pairing needed", "disconnected");
      summary.textContent = "Open pairing to link your Android phone.";
    }
    start.disabled = result.busy;
  } catch {
    if (active || start.dataset.pending || signingIn) return;
    start.disabled = true;
    state("Unavailable", "disconnected");
    summary.textContent = "The bridge could not be reached. Checking again shortly.";
  }
}

function clearFrame() {
  screen.hidden = true;
  screen.removeAttribute("src");
  input.value = "";
  input.hidden = true;
  waiting.hidden = false;
  if (frameURL) URL.revokeObjectURL(frameURL);
  frameURL = null;
  view = null;
}

function reset(message) {
  active = null;
  clearFrame();
  session.hidden = true;
  overview.hidden = false;
  end.disabled = false;
  notice.textContent = message;
  void refresh();
}

async function close(message) {
  const token = active;
  if (!token || end.disabled) return;
  end.disabled = true;
  clearFrame();
  waiting.textContent = "Closing Google’s pairing page…";
  try {
    const response = await request("session/end", {}, token);
    if (!response.ok && response.status !== 410) throw new Error();
    if (active === token) reset(message);
  } catch {
    if (active !== token) return;
    end.disabled = false;
    notice.textContent = "Could not close pairing. Try again. The session will expire automatically.";
  }
}

async function frames(token) {
  if (active !== token || end.disabled) return;
  try {
    const response = await request("session/frame", undefined, token);
    if (response.status === 410) {
      if (active === token) reset("The pairing window ended.");
      return;
    }
    if (!response.ok) throw new Error();
    if (response.headers.get("content-type") === "image/jpeg") {
      const nextView = response.headers.get("x-bridge-view");
      if (!nextView) throw new Error();
      const nextURL = URL.createObjectURL(await response.blob());
      const decoded = new Image();
      decoded.src = nextURL;
      try {
        await decoded.decode();
      } catch (error) {
        URL.revokeObjectURL(nextURL);
        throw error;
      }
      if (active !== token || end.disabled) {
        URL.revokeObjectURL(nextURL);
        return;
      }
      const old = frameURL;
      frameURL = nextURL;
      screen.src = frameURL;
      view = nextView;
      screen.hidden = false;
      input.hidden = false;
      waiting.hidden = true;
      if (old) URL.revokeObjectURL(old);
    } else {
      const result = await response.json();
      if (active !== token || end.disabled) return;
      clearFrame();
      if (result.state === "paired") {
        await close("Google paired successfully. Checking that sync has resumed…");
        return;
      }
      waiting.textContent = "Waiting for Google’s pairing page…";
    }
  } catch {
    if (active !== token || end.disabled) return;
    clearFrame();
    waiting.textContent = "Reconnecting to the pairing screen…";
  }
  setTimeout(() => void frames(token), 260);
}

function sendEvent(event) {
  const token = active;
  const currentView = view;
  if (!token || !currentView || end.disabled || screen.hidden || requestsInQueue >= 40) return;
  requestsInQueue += 1;
  events = events.then(async () => {
    if (active !== token || end.disabled) return;
    const response = await request("session/input", event, token, currentView);
    if (response.status === 410 && active === token) reset("The pairing window ended.");
    else if (!response.ok && response.status !== 409) throw new Error();
  }).catch(() => {
    if (active === token) notice.textContent = "A keystroke or click could not be sent. Check the pairing screen.";
  }).finally(() => { requestsInQueue -= 1; });
}

function position(event) {
  const rect = screen.getBoundingClientRect();
  return {
    x: Math.max(0, Math.min(1, (event.clientX - rect.left) / rect.width)),
    y: Math.max(0, Math.min(1, (event.clientY - rect.top) / rect.height)),
  };
}

screen.addEventListener("click", (event) => {
  sendEvent({type: "click", ...position(event)});
  input.focus({preventScroll: true});
});
screen.addEventListener("wheel", (event) => {
  event.preventDefault();
  sendEvent({type: "scroll", ...position(event), delta: Math.max(-1800, Math.min(1800, event.deltaY))});
}, {passive: false});
input.addEventListener("keydown", (event) => {
  if (event.isComposing || composing || event.altKey || event.repeat && event.key === "Enter") return;
  const key = (event.ctrlKey || event.metaKey)
    ? "Control+" + event.key.toLowerCase()
    : event.shiftKey && event.key === "Tab" ? "Shift+Tab" : event.key;
  if (keys.has(key)) {
    event.preventDefault();
    sendEvent({type: "key", key});
  }
});
function sendText() {
  const text = input.value.replace(/[\u0000-\u001f\u007f]/g, "");
  input.value = "";
  for (const part of text.match(/.{1,256}/gu) || []) sendEvent({type: "text", text: part});
}
input.addEventListener("compositionstart", () => { composing = true; });
input.addEventListener("compositionend", () => { composing = false; sendText(); });
input.addEventListener("input", () => { if (!composing) sendText(); });

start.addEventListener("click", async () => {
  start.disabled = true;
  start.dataset.pending = "true";
  notice.textContent = "";
  try {
    const response = await request("session", {});
    if (response.status === 409) {
      notice.textContent = "The browser is busy. Try opening pairing again in a moment.";
      return;
    }
    if (!response.ok) throw new Error();
    active = (await response.json()).token;
    overview.hidden = true;
    session.hidden = false;
    waiting.textContent = "Opening Google Messages…";
    state("Pairing in progress", "checking");
    end.focus();
    void frames(active);
  } catch {
    if (!signingIn) notice.textContent = "Could not open Google Messages pairing. Try again in a moment.";
  } finally {
    delete start.dataset.pending;
    if (!active) void refresh();
  }
});
end.addEventListener("click", () => void close("Pairing window closed."));
window.addEventListener("pagehide", () => {
  if (active) void fetch("session/end", {
    method: "POST", headers: {"Content-Type": "application/json", "X-Pairing-Session": active},
    body: "{}", keepalive: true, redirect: "error", mode: "same-origin",
  }).catch(() => {});
});
void refresh();
setInterval(() => void refresh(), 4000);
