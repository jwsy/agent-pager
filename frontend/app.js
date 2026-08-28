// Agent Pager PWA — inbox for coding agents.
// Framework-free; state is a small in-memory store updated by REST + WebSocket.

import { api, getToken, setToken } from "./api.js";
import { connectWs } from "./ws.js";

const appEl = document.getElementById("app");
const connEl = document.getElementById("conn");
const attnBadge = document.getElementById("attn-badge");

const store = {
  sessions: new Map(),   // id -> summary {id, agent_type, repo_name, status, summary, last_activity_at}
  attention: new Map(),  // id -> AttentionItem (includes interaction)
  detail: null,          // currently open SessionDetail
};

// Terminal scroll state: while the user has scrolled up (or hit Pause) we must
// not yank the view or rewrite content — that lets them read and select text.
let termPinned = true;      // is the terminal scrolled to the bottom?
let termPaused = false;     // has the user paused live updates?
let termPending = null;     // latest {html, text} buffered while held back

function setTerminalContent(term, html, text) {
  if (html != null) term.innerHTML = html;
  else term.textContent = text || "";
}

// Update the terminal, but only touch the DOM when live and at the bottom.
function updateTerminal(term, html, text) {
  if (!termPaused && termPinned) {
    setTerminalContent(term, html, text);
    term.scrollTop = term.scrollHeight;
    termPending = null;
  } else {
    termPending = { html, text };  // hold it; flush on resume / scroll-to-bottom
  }
}

// Flush any buffered output and return to following the tail.
function flushTerminal(term) {
  if (termPending) {
    setTerminalContent(term, termPending.html, termPending.text);
    termPending = null;
  }
  term.scrollTop = term.scrollHeight;
  termPinned = true;
}

// ---------- tiny DOM helpers ----------
function el(tag, attrs = {}, children = []) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") node.className = v;
    else if (k === "text") node.textContent = v;
    else if (k === "html") node.innerHTML = v;
    else if (k.startsWith("on") && typeof v === "function") node.addEventListener(k.slice(2), v);
    else if (v === true) node.setAttribute(k, "");
    else if (v !== false && v != null) node.setAttribute(k, v);
  }
  for (const c of [].concat(children)) {
    if (c == null) continue;
    node.append(c.nodeType ? c : document.createTextNode(String(c)));
  }
  return node;
}

let toastTimer;
function toast(msg) {
  let t = document.querySelector(".toast");
  if (!t) { t = el("div", { class: "toast" }); document.body.append(t); }
  t.textContent = msg;
  t.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.remove("show"), 1600);
}

function agentLabel(a) { return a || "agent"; }
function statusText(s) {
  return { waiting: "Waiting for input", working: "Working", idle: "Idle",
    error: "Error", exited: "Exited", unknown: "…" }[s] || s;
}

// ---------- input actions ----------
async function sendChoice(id, choice) {
  try {
    if (choice.input === "") await api.sendKey(id, "Enter");
    else await api.sendInput(id, choice.input, true);
    toast(`Sent: ${choice.label}`);
  } catch (e) { handleError(e); }
}

async function sendText(id, text) {
  if (!text) return;
  try { await api.sendInput(id, text, true); toast("Sent"); }
  catch (e) { handleError(e); }
}

async function sendKey(id, key) {
  try { await api.sendKey(id, key); toast(key); }
  catch (e) { handleError(e); }
}

function handleError(e) {
  if (e && e.status === 401) { location.hash = "#/settings"; toast("Enter your access token"); }
  else toast("Request failed");
}

// ---------- views ----------
function choiceButton(id, c) {
  return el("button", { class: "btn", onclick: () => sendChoice(id, c) }, [
    c.input ? el("span", { class: "choice-input", text: c.input }) : null,
    c.label,
  ]);
}

// Used by the attention list, which has no keypad — there, full buttons are the
// only way to act. The detail view instead highlights the matching keypad keys
// (see mapChoicesToKeys / keyCarousel) rather than duplicating them as buttons.
function choiceButtons(id, interaction) {
  if (!interaction) return [];
  if (interaction.type === "free_text") return [];
  return (interaction.choices || []).map((c) => choiceButton(id, c));
}

// The literal input a choice sends: "" means "just press Enter".
function choiceKeyValue(c) {
  return c.input === "" ? "Enter" : c.input;
}

// Split an interaction's choices into (a) those whose input is already a key on
// the keypad — returned as a value->label map to highlight in place — and (b)
// those with no matching key, which still need a real button so they stay
// reachable.
function mapChoicesToKeys(interaction) {
  const suggested = new Map();  // key value -> choice label (for highlight + title)
  const uncovered = [];         // choices with no keypad key
  if (interaction && interaction.type !== "free_text") {
    for (const c of interaction.choices || []) {
      const kv = choiceKeyValue(c);
      if (KEYPAD_VALUES.has(kv)) suggested.set(kv, c.label);
      else uncovered.push(c);
    }
  }
  return { suggested, uncovered };
}

function renderAttention() {
  const items = [...store.attention.values()];
  const frag = el("div");
  frag.append(el("div", { class: "section-title" }, [
    "Needs you", el("span", {}, [String(items.length)]),
  ]));

  if (items.length === 0) {
    frag.append(el("div", { class: "empty" }, "Nothing needs you right now. 🎉"));
    return frag;
  }

  for (const it of items) {
    const card = el("div", { class: "card" });
    card.append(el("div", { class: "head" }, [
      el("span", { class: "dot waiting" }),
      el("span", { class: "agent", text: agentLabel(it.agent_type) }),
      el("span", { class: "repo", text: it.repo_name ? `· ${it.repo_name}` : "" }),
    ]));
    const msg = (it.summary) || (it.interaction && it.interaction.prompt) || "Waiting for input";
    card.append(el("div", { class: "msg", text: msg }));

    if (it.interaction && it.interaction.type === "free_text") {
      card.append(composer(it.id));
    } else {
      for (const b of choiceButtons(it.id, it.interaction)) card.append(b);
    }
    card.append(el("a", { class: "btn ghost", href: `#/session/${encodeURIComponent(it.id)}` },
      "View terminal →"));
    frag.append(card);
  }
  return frag;
}

function renderSessions() {
  const items = [...store.sessions.values()];
  const frag = el("div");
  frag.append(el("div", { class: "section-title" }, ["Sessions", el("span", {}, [String(items.length)])]));
  if (items.length === 0) {
    frag.append(el("div", { class: "empty" }, "No managed sessions found. Start one with `codex` or `claude`."));
    return frag;
  }
  for (const s of items) {
    frag.append(el("a", { class: "list-row", href: `#/session/${encodeURIComponent(s.id)}` }, [
      el("span", { class: `dot ${s.status}` }),
      el("div", { class: "meta" }, [
        el("div", { class: "title", text: `${agentLabel(s.agent_type)}${s.repo_name ? " · " + s.repo_name : ""}` }),
        el("div", { class: "sub", text: statusText(s.status) }),
      ]),
      el("span", { class: "chev", text: "›" }),
    ]));
  }
  return frag;
}

function composer(id) {
  const input = el("input", { type: "text", placeholder: "Type a response…", enterkeyhint: "send",
    autocapitalize: "off", autocorrect: "off" });
  const send = () => { const v = input.value; input.value = ""; sendText(id, v); };
  input.addEventListener("keydown", (e) => { if (e.key === "Enter") send(); });
  return el("div", { class: "composer" }, [
    input,
    el("button", { class: "btn send", onclick: send }, "Send"),
  ]);
}

// Two swipeable pages of quick keys. Swipe left/right to switch sets.
// Page 2 holds the keys needed to drive interactive prompts (mode switch + nav).
const KEY_PAGES = [
  [
    { label: "1", kind: "text", value: "1" },
    { label: "2", kind: "text", value: "2" },
    { label: "3", kind: "text", value: "3" },
    { label: "y", kind: "text", value: "y" },
    { label: "n", kind: "text", value: "n" },
    { label: "Enter", kind: "key", value: "Enter" },
    { label: "Esc", kind: "key", value: "Escape" },
  ],
  [
    { label: "⇧Tab", kind: "key", value: "BTab" },
    { label: "↑", kind: "key", value: "Up" },
    { label: "↓", kind: "key", value: "Down" },
    { label: "Tab", kind: "key", value: "Tab" },
  ],
];

// Every key value the keypad can send — used to decide which detected choices
// map onto an existing key (highlight) vs. need their own button (fallback).
const KEYPAD_VALUES = new Set(KEY_PAGES.flat().map((k) => k.value));

// `suggested` is a Map(keyValue -> label): those keys are the detected choices,
// so we highlight them in place instead of drawing separate choice buttons.
function keyCarousel(id, suggested = new Map()) {
  const carousel = el("div", { class: "keys-carousel" });
  for (const page of KEY_PAGES) {
    const pageEl = el("div", { class: "keys-page" });
    for (const k of page) {
      const attrs = {
        onclick: () => (k.kind === "key" ? sendKey(id, k.value) : sendText(id, k.value)),
      };
      if (suggested.has(k.value)) {
        attrs.class = "suggested";
        const label = suggested.get(k.value);
        if (label) attrs.title = label;  // hover/long-press shows what it means
      }
      pageEl.append(el("button", attrs, k.label));
    }
    carousel.append(pageEl);
  }
  const dots = el("div", { class: "keys-dots" },
    KEY_PAGES.map((_, i) => el("span", { class: `dot-ind${i === 0 ? " on" : ""}` })));
  carousel.addEventListener("scroll", () => {
    const page = Math.round(carousel.scrollLeft / carousel.clientWidth);
    dots.querySelectorAll(".dot-ind").forEach((d, i) => d.classList.toggle("on", i === page));
  });
  return el("div", {}, [carousel, dots]);
}

async function renderDetail(id) {
  const frag = el("div", { class: "detail-view" });

  // Distinguish a fresh navigation from an in-place re-render (status change):
  // on re-render we preserve the user's pause/scroll state.
  const reopening = !!(store.detail && store.detail.id === id);
  let d = reopening ? store.detail : null;
  if (!d) {
    try { d = await api.getSession(id); store.detail = d; }
    catch (e) {
      handleError(e);
      frag.append(el("a", { class: "back", href: "#/sessions", "aria-label": "Back" }, "‹"));
      frag.append(el("div", { class: "empty" }, "Session unavailable."));
      return frag;
    }
  }

  const term = el("div", { class: "terminal", id: "terminal" });
  if (d.terminal_html != null) term.innerHTML = d.terminal_html;
  else term.textContent = d.terminal || "(no output captured yet)";
  // Fresh navigation resets to live/tail; a re-render keeps the user's state.
  if (!reopening) { termPinned = true; termPaused = false; termPending = null; }
  term.addEventListener("scroll", () => {
    const atBottom = term.scrollHeight - term.scrollTop - term.clientHeight < 24;
    termPinned = atBottom;
    if (atBottom && !termPaused) flushTerminal(term);
  });

  const pauseBtn = el("button", { class: `term-toggle${termPaused ? " paused" : ""}` },
    termPaused ? "Resume" : "Pause");
  pauseBtn.addEventListener("click", () => {
    termPaused = !termPaused;
    pauseBtn.textContent = termPaused ? "Resume" : "Pause";
    pauseBtn.classList.toggle("paused", termPaused);
    if (!termPaused) flushTerminal(term);  // catch up on resume
  });

  const title = `${agentLabel(d.agent_type)}${d.repo_name ? " · " + d.repo_name : ""}`;
  frag.append(el("div", { class: "detail-bar" }, [
    el("a", { class: "back", href: "#/sessions", "aria-label": "Back" }, "‹"),
    el("span", { class: `dot ${d.status}` }),
    el("span", { class: "agent", text: title }),
    el("span", { class: `status-line ${d.status}`, text: statusText(d.status) }),
    pauseBtn,
  ]));
  if (d.summary) frag.append(el("div", { class: "msg", text: d.summary }));

  const interaction = d.status === "waiting" ? d.interaction : null;
  const { suggested, uncovered } = mapChoicesToKeys(interaction);
  // Choices that map to a keypad key are highlighted on the keypad below rather
  // than duplicated as buttons; only choices with no matching key get a button
  // so they stay reachable.
  for (const c of uncovered) frag.append(choiceButton(id, c));

  frag.append(term);

  frag.append(keyCarousel(id, suggested));
  frag.append(composer(id));
  return frag;
}

function renderSettings() {
  const frag = el("div");
  frag.append(el("div", { class: "section-title" }, ["Settings"]));
  const tokenField = el("input", { type: "password", value: getToken(),
    placeholder: "paste access token", autocapitalize: "off", autocorrect: "off" });
  frag.append(el("div", { class: "field" }, [
    el("label", { text: "Access token" }),
    tokenField,
  ]));
  frag.append(el("button", { class: "btn", onclick: async () => {
    setToken(tokenField.value.trim());
    toast("Saved");
    try { await api.health(); location.hash = "#/attention"; } catch (e) { handleError(e); }
  } }, "Save"));
  frag.append(el("button", { class: "btn secondary", onclick: () => { setToken(""); toast("Cleared"); render(); } },
    "Clear token"));
  frag.append(el("p", { class: "muted", html:
    "Agent Pager talks only to this server. Your OpenAI/Anthropic credentials never touch this device." }));
  return frag;
}

// ---------- routing ----------
function currentRoute() {
  const h = location.hash.replace(/^#/, "") || "/attention";
  if (h.startsWith("/session/")) return { name: "detail", id: decodeURIComponent(h.slice("/session/".length)) };
  if (h.startsWith("/sessions")) return { name: "sessions" };
  if (h.startsWith("/settings")) return { name: "settings" };
  return { name: "attention" };
}

function setActiveTab(name) {
  document.querySelectorAll(".tabs a").forEach((a) => {
    a.classList.toggle("active", a.dataset.tab === name || (name === "detail" && a.dataset.tab === "sessions"));
  });
}

async function render() {
  const route = currentRoute();
  setActiveTab(route.name);
  if (route.name !== "detail") store.detail = null;

  let view;
  if (route.name === "attention") view = renderAttention();
  else if (route.name === "sessions") view = renderSessions();
  else if (route.name === "settings") view = renderSettings();
  else if (route.name === "detail") view = await renderDetail(route.id);

  appEl.replaceChildren(view);

  if (route.name === "detail" && termPinned && !termPaused) {
    const term = document.getElementById("terminal");
    if (term) term.scrollTop = term.scrollHeight;
  }
}

// ---------- data loading ----------
async function refresh() {
  try {
    const [sessions, attention] = await Promise.all([api.listSessions(), api.attention()]);
    store.sessions = new Map(sessions.map((s) => [s.id, s]));
    store.attention = new Map(attention.map((a) => [a.id, a]));
    updateBadge();
    const r = currentRoute();
    if (r.name === "attention" || r.name === "sessions") await render();
  } catch (e) {
    if (e.status === 401 && currentRoute().name !== "settings") { location.hash = "#/settings"; }
  }
}

function updateBadge() {
  const n = store.attention.size;
  attnBadge.textContent = String(n);
  attnBadge.hidden = n === 0;
}

// ---------- websocket wiring ----------
function onEvent(ev) {
  switch (ev.type) {
    case "snapshot":
      store.sessions = new Map((ev.sessions || []).map((s) => [s.id, s]));
      break;
    case "session.discovered":
      if (ev.session) store.sessions.set(ev.session.id, ev.session);
      break;
    case "session.status_changed": {
      const s = store.sessions.get(ev.session_id);
      if (s) s.status = ev.status;
      if (store.detail && store.detail.id === ev.session_id) store.detail.status = ev.status;
      if (ev.status !== "waiting") store.attention.delete(ev.session_id);
      break;
    }
    case "session.interaction": {
      const s = store.sessions.get(ev.session_id);
      const item = {
        id: ev.session_id,
        agent_type: s ? s.agent_type : "agent",
        repo_name: s ? s.repo_name : null,
        status: "waiting",
        summary: ev.interaction ? (ev.interaction.summary || ev.interaction.prompt) : null,
        interaction: ev.interaction,
      };
      store.attention.set(ev.session_id, item);
      if (store.detail && store.detail.id === ev.session_id) {
        store.detail.interaction = ev.interaction;
        store.detail.status = "waiting";
        store.detail.summary = item.summary || store.detail.summary;
      }
      break;
    }
    case "session.output":
      if (store.detail && store.detail.id === ev.session_id) {
        store.detail.terminal = ev.output;
        store.detail.terminal_html = ev.output_html;
        const term = document.getElementById("terminal");
        if (term) updateTerminal(term, ev.output_html, ev.output);
      }
      break;
    case "session.removed":
      store.sessions.delete(ev.session_id);
      store.attention.delete(ev.session_id);
      break;
  }
  updateBadge();
  const r = currentRoute();
  // Re-render list views on any change; detail output is patched in place above.
  if (r.name === "attention" || r.name === "sessions") render();
  else if (r.name === "detail" && (ev.type === "session.interaction" || ev.type === "session.status_changed")) render();
}

function setConn(ok) {
  connEl.hidden = ok;
  if (!ok) connEl.textContent = "Reconnecting…";
}

// ---------- boot ----------
window.addEventListener("hashchange", render);

async function boot() {
  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("/sw.js").catch(() => {});
  }
  await render();
  await refresh();
  connectWs({ onEvent, onStatus: setConn });
  // REST fallback in case the socket is unavailable.
  setInterval(refresh, 5000);
}

boot();
