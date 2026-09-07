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
let keysPage = 0;           // which keypad carousel page the user last viewed
let shownMenuKey = null;    // identity of the arrow-menu we last auto-switched pages for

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

async function killSession(id) {
  // Destructive: confirm first. Kills the whole tmux session (clears a dead pane).
  if (!confirm("Terminate this session? The tmux session will be closed.")) return;
  try {
    await api.killSession(id);
    toast("Session terminated");
    location.hash = "#/sessions";
  } catch (e) { handleError(e); }
}

async function restartSession(id) {
  // Explicit control action: stops the agent process and relaunches it in the
  // same tmux session with `--continue`, so an updated binary is picked up with
  // history intact. Not destructive to the session, but confirm since it kills
  // the running process (any in-flight turn is lost).
  if (!confirm("Restart the agent and resume the conversation? The current process is stopped and relaunched with history intact.")) return;
  try {
    await api.restartSession(id);
    toast("Restarting & resuming…");
  } catch (e) {
    if (e && e.status === 400) toast("Restart not supported for this agent");
    else handleError(e);
  }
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
  // A free-text reply to the agent: enable the platform's normal typing help
  // (autocorrect, sentence capitalization, QuickType suggestions, spellcheck).
  // (The token field deliberately turns these off — a reply is prose, not a secret.)
  const input = el("input", { type: "text", placeholder: "Type a response…", enterkeyhint: "send",
    autocapitalize: "sentences", autocorrect: "on", autocomplete: "on", spellcheck: "true" });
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
  // Navigation page for arrow-driven menus — includes Enter/Esc so you can
  // navigate, confirm, and cancel without swiping back to page one.
  [
    { label: "⇧Tab", kind: "key", value: "BTab" },
    { label: "↑", kind: "key", value: "Up" },
    { label: "↓", kind: "key", value: "Down" },
    { label: "Tab", kind: "key", value: "Tab" },
    { label: "Enter", kind: "key", value: "Enter" },
    { label: "Esc", kind: "key", value: "Escape" },
  ],
];

// Every key value the keypad can send — used to decide which detected choices
// map onto an existing key (highlight) vs. need their own button (fallback).
const KEYPAD_VALUES = new Set(KEY_PAGES.flat().map((k) => k.value));
// The carousel page that holds the arrow keys, for arrow-navigable menus.
const ARROWS_PAGE = KEY_PAGES.findIndex((p) => p.some((k) => k.value === "Up"));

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
    KEY_PAGES.map((_, i) => el("span", { class: `dot-ind${i === keysPage ? " on" : ""}` })));
  carousel.addEventListener("scroll", () => {
    const page = Math.round(carousel.scrollLeft / carousel.clientWidth);
    keysPage = page;  // remember the page so a re-render doesn't snap back to 0
    dots.querySelectorAll(".dot-ind").forEach((d, i) => d.classList.toggle("on", i === page));
  });
  // Restore the last-viewed page after layout (a rebuild resets scrollLeft to 0,
  // which otherwise yanks the user back to the first page mid-interaction).
  requestAnimationFrame(() => {
    if (carousel.clientWidth) carousel.scrollLeft = keysPage * carousel.clientWidth;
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

  // Small restart pill next to Pause: relaunch the agent in place (resume with
  // history) so a freshly-updated binary is picked up. Live sessions only — a
  // dead pane offers the same action in its banner. Claude-only for now.
  const canRestart = d.agent_type === "claude";
  const restartBtn = !d.pane_dead && canRestart
    ? el("button", {
        class: "term-toggle restart",
        title: "Restart the agent and resume the conversation",
        onclick: () => restartSession(id),
      }, "↻")
    : null;

  const title = `${agentLabel(d.agent_type)}${d.repo_name ? " · " + d.repo_name : ""}`;
  frag.append(el("div", { class: "detail-bar" }, [
    el("a", { class: "back", href: "#/sessions", "aria-label": "Back" }, "‹"),
    el("span", { class: `dot ${d.status}` }),
    el("span", { class: "agent", text: title }),
    el("span", { class: `status-line ${d.status}`, text: statusText(d.status) }),
    restartBtn,
    pauseBtn,
  ]));
  // The header message is the current prompt — only meaningful while waiting.
  // Once a session goes idle/working, a leftover prompt is stale, so drop it.
  if (d.status === "waiting" && d.summary) frag.append(el("div", { class: "msg", text: d.summary }));

  // A dead pane means the agent process exited; offer to restart (resume with
  // history, for agents that support it) or terminate the session.
  if (d.pane_dead) {
    frag.append(el("div", { class: "dead-banner" }, [
      el("span", { text: "The agent process has exited." }),
      canRestart
        ? el("button", { class: "btn", onclick: () => restartSession(id) }, "↻ Restart & resume")
        : null,
      el("button", { class: "btn danger", onclick: () => killSession(id) }, "Terminate session"),
    ]));
  }

  const interaction = d.status === "waiting" ? d.interaction : null;
  if (interaction && interaction.arrow_navigable) {
    // Arrow-driven menu (e.g. AskUserQuestion): the choices are picked with ↑/↓
    // + Enter, not by typing a number. Don't draw choice buttons; jump the
    // keypad to the arrows page once per new prompt so navigation is ready.
    const key = (interaction.prompt || "") +
      "|" + (interaction.choices || []).map((c) => c.input).join(",");
    if (key !== shownMenuKey) { keysPage = ARROWS_PAGE; shownMenuKey = key; }
    frag.append(term);
    frag.append(keyCarousel(id));  // no per-key highlight; navigate with arrows
  } else {
    shownMenuKey = null;
    const { suggested, uncovered } = mapChoicesToKeys(interaction);
    // Choices that map to a keypad key are highlighted on the keypad rather than
    // duplicated as buttons; only choices with no matching key get a button so
    // they stay reachable.
    for (const c of uncovered) frag.append(choiceButton(id, c));
    frag.append(term);
    frag.append(keyCarousel(id, suggested));
  }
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
  frag.append(el("div", { class: "section-title" }, ["Tools"]));
  frag.append(el("a", { class: "btn secondary", href: "#/labeler" }, "Notification labeler →"));
  frag.append(el("p", { class: "muted", html:
    "Score captured notifications (good page vs. false alarm) to build training data for the detector." }));
  return frag;
}

// ---------- notification labeler ----------
// A small scoring tool served by the same server (single origin/auth). Reachable
// from Settings; return via the ‹ back link or the topbar tabs.
const labeler = { items: [], meta: {}, idx: 0, onlyUnlabeled: false, note: "" };

function labelerVisible() {
  return labeler.onlyUnlabeled
    ? labeler.items.filter((i) => i.should_notify == null)
    : labeler.items;
}

async function loadLabeler() {
  const data = await api.labelerExamples();
  labeler.items = data.items || [];
  labeler.meta = data;
  const n = labelerVisible().length;
  if (labeler.idx >= n) labeler.idx = Math.max(0, n - 1);
}

async function scoreLabel(body, val) {
  const it = labelerVisible()[labeler.idx];
  if (!it) return;
  try { await api.labelerLabel(it.id, val, labeler.note); }
  catch (e) { handleError(e); return; }
  it.should_notify = val;
  it.note = labeler.note;
  labeler.meta.labeled = labeler.items.filter((i) => i.should_notify != null).length;
  // In "unlabeled only" mode a scored item leaves the list, so idx already points
  // at the next one; otherwise advance manually.
  if (val != null && !labeler.onlyUnlabeled && labeler.idx < labelerVisible().length - 1) labeler.idx++;
  paintLabeler(body);
}

function paintLabeler(body) {
  const countEl = document.getElementById("lab-count");
  if (countEl) countEl.textContent = `${labeler.meta.labeled || 0}/${labeler.meta.total || 0}`;

  const filter = el("label", { class: "lab-filter" }, [
    el("input", { type: "checkbox", checked: labeler.onlyUnlabeled, onchange: (e) => {
      labeler.onlyUnlabeled = e.target.checked; labeler.idx = 0; paintLabeler(body);
    } }),
    " unlabeled only",
  ]);

  const list = labelerVisible();
  if (!list.length) {
    body.replaceChildren(
      el("div", { class: "lab-bar" }, [filter]),
      el("div", { class: "empty" }, labeler.meta.total
        ? "🎉 Nothing left to label with this filter."
        : "No notifications captured yet. Enable logging.notification_log."),
    );
    return;
  }
  if (labeler.idx >= list.length) labeler.idx = list.length - 1;
  const it = list[labeler.idx];
  labeler.note = it.note || "";

  const v = it.should_notify;
  const verdict = v === true ? el("span", { class: "verdict yes", text: "SHOULD PAGE" })
    : v === false ? el("span", { class: "verdict no", text: "FALSE ALARM" })
    : el("span", { class: "verdict none", text: "unlabeled" });

  const conf = (it.confidence != null && it.confidence !== "") ? `conf ${it.confidence}` : null;
  const tags = el("div", { class: "lab-tags" }, [
    it.kind ? el("span", { class: "tag", text: it.kind }) : null,
    it.agent_type ? el("span", { class: "tag", text: it.agent_type }) : null,
    it.interaction_type ? el("span", { class: "tag", text: it.interaction_type }) : null,
    conf ? el("span", { class: "tag", text: conf }) : null,
    verdict,
  ]);

  const fields = el("div", {});
  const field = (k, node) => el("div", { class: "lab-field" }, [el("div", { class: "k", text: k }), node]);
  if (it.prompt) fields.append(field("prompt", el("div", { text: it.prompt })));
  if (it.summary) fields.append(field("summary", el("div", { text: it.summary })));
  const choiceText = Array.isArray(it.choices) ? it.choices.map((c) => `${c.input}) ${c.label}`).join("\n") : "";
  if (choiceText) fields.append(field("choices", el("pre", { class: "lab-window", text: choiceText })));

  const note = el("input", { type: "text", class: "lab-note", placeholder: "note (optional)…",
    value: labeler.note, autocapitalize: "sentences", autocorrect: "on",
    oninput: (e) => { labeler.note = e.target.value; } });

  const good = el("button", { class: `btn lab-good${v === true ? " on" : ""}`, onclick: () => scoreLabel(body, true) }, "👍 Should page");
  const bad = el("button", { class: `btn lab-bad${v === false ? " on" : ""}`, onclick: () => scoreLabel(body, false) }, "👎 False alarm");
  const clear = el("button", { class: "btn secondary", onclick: () => scoreLabel(body, null) }, "Clear");
  const prev = el("button", { class: "btn ghost", onclick: () => { if (labeler.idx > 0) { labeler.idx--; paintLabeler(body); } } }, "‹ Prev");
  const next = el("button", { class: "btn ghost", onclick: () => { if (labeler.idx < labelerVisible().length - 1) { labeler.idx++; paintLabeler(body); } } }, "Next ›");

  body.replaceChildren(
    el("div", { class: "lab-bar" }, [el("span", { class: "lab-pos", text: `#${labeler.idx + 1} / ${list.length}` }), filter]),
    tags,
    fields,
    field("window", el("pre", { class: "lab-window", text: it.window || "" })),
    el("div", { class: "lab-actions" }, [good, bad, clear]),
    note,
    el("div", { class: "lab-nav" }, [prev, next]),
  );
}

async function renderLabeler() {
  const frag = el("div", { class: "labeler detail-view" });
  frag.append(el("div", { class: "detail-bar" }, [
    el("a", { class: "back", href: "#/settings", "aria-label": "Back to settings" }, "‹"),
    el("span", { class: "agent", text: "Notification labeler" }),
    el("span", { class: "status-line", id: "lab-count" }),
  ]));
  const body = el("div", { class: "labeler-body" });
  frag.append(body);
  try { await loadLabeler(); }
  catch (e) {
    handleError(e);
    body.append(el("div", { class: "empty" }, "Could not load notifications."));
    return frag;
  }
  paintLabeler(body);
  return frag;
}

// ---------- routing ----------
function currentRoute() {
  const h = location.hash.replace(/^#/, "") || "/attention";
  if (h.startsWith("/session/")) return { name: "detail", id: decodeURIComponent(h.slice("/session/".length)) };
  if (h.startsWith("/sessions")) return { name: "sessions" };
  if (h.startsWith("/settings")) return { name: "settings" };
  if (h.startsWith("/labeler")) return { name: "labeler" };
  return { name: "attention" };
}

function setActiveTab(name) {
  document.querySelectorAll(".tabs a").forEach((a) => {
    a.classList.toggle("active", a.dataset.tab === name
      || (name === "detail" && a.dataset.tab === "sessions")
      || (name === "labeler" && a.dataset.tab === "settings"));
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
  else if (route.name === "labeler") view = await renderLabeler();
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
      if (store.detail && store.detail.id === ev.session_id) {
        store.detail.status = ev.status;
        // Leaving "waiting" means the prompt is resolved — clear the stale
        // summary/interaction so the header doesn't keep showing an old prompt.
        if (ev.status !== "waiting") {
          store.detail.summary = null;
          store.detail.interaction = null;
        }
      }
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
        // If the pane just died (or revived), re-render so the terminate
        // banner appears/disappears — the terminal itself is patched above.
        if (typeof ev.pane_dead === "boolean" && store.detail.pane_dead !== ev.pane_dead) {
          store.detail.pane_dead = ev.pane_dead;
          if (currentRoute().name === "detail") render();
        }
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

// Labeler keyboard shortcuts (only while on that route; ignored in text fields).
document.addEventListener("keydown", (e) => {
  if (currentRoute().name !== "labeler") return;
  if (e.target && e.target.tagName === "INPUT") { if (e.key === "Enter") e.target.blur(); return; }
  const body = document.querySelector(".labeler-body");
  if (!body) return;
  if (e.key === "g") scoreLabel(body, true);
  else if (e.key === "b") scoreLabel(body, false);
  else if (e.key === "u") scoreLabel(body, null);
  else if (e.key === "j" || e.key === "ArrowRight") { if (labeler.idx < labelerVisible().length - 1) { labeler.idx++; paintLabeler(body); } }
  else if (e.key === "k" || e.key === "ArrowLeft") { if (labeler.idx > 0) { labeler.idx--; paintLabeler(body); } }
});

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
