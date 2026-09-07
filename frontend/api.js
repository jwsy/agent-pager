// REST + config helpers. Talks only to Agent Pager (never to any AI provider).

const TOKEN_KEY = "agent-pager-token";

export function getToken() {
  return localStorage.getItem(TOKEN_KEY) || "";
}

export function setToken(token) {
  if (token) localStorage.setItem(TOKEN_KEY, token);
  else localStorage.removeItem(TOKEN_KEY);
}

function headers() {
  const h = { "Content-Type": "application/json" };
  const t = getToken();
  if (t) h["Authorization"] = `Bearer ${t}`;
  return h;
}

async function req(path, opts = {}) {
  const res = await fetch(path, { headers: headers(), ...opts });
  if (res.status === 401) {
    const err = new Error("unauthorized");
    err.status = 401;
    throw err;
  }
  if (!res.ok) {
    const err = new Error(`request failed: ${res.status}`);
    err.status = res.status;
    throw err;
  }
  const ct = res.headers.get("content-type") || "";
  return ct.includes("application/json") ? res.json() : null;
}

export const api = {
  health: () => req("/api/health"),
  listSessions: () => req("/api/sessions"),
  attention: () => req("/api/attention"),
  getSession: (id) => req(`/api/sessions/${encodeURIComponent(id)}`),
  sendInput: (id, text, submit = true) =>
    req(`/api/sessions/${encodeURIComponent(id)}/input`, {
      method: "POST",
      body: JSON.stringify({ text, submit }),
    }),
  sendKey: (id, key) =>
    req(`/api/sessions/${encodeURIComponent(id)}/key`, {
      method: "POST",
      body: JSON.stringify({ key }),
    }),
  killSession: (id) =>
    req(`/api/sessions/${encodeURIComponent(id)}`, { method: "DELETE" }),
  restartSession: (id) =>
    req(`/api/sessions/${encodeURIComponent(id)}/restart`, { method: "POST" }),
  labelerExamples: () => req("/api/labeler/examples"),
  labelerLabel: (id, should_notify, note = "") =>
    req("/api/labeler/label", {
      method: "POST",
      body: JSON.stringify({ id, should_notify, note }),
    }),
};
