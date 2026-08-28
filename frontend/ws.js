// WebSocket client with automatic reconnect. Optional: the app still works over
// REST alone if the socket never connects.

import { getToken } from "./api.js";

export function connectWs({ onEvent, onStatus }) {
  let ws = null;
  let closedByUs = false;
  let backoff = 1000;

  function url() {
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    const token = getToken();
    const q = token ? `?token=${encodeURIComponent(token)}` : "";
    return `${proto}//${location.host}/ws${q}`;
  }

  function open() {
    try {
      ws = new WebSocket(url());
    } catch {
      scheduleReconnect();
      return;
    }
    ws.onopen = () => {
      backoff = 1000;
      onStatus && onStatus(true);
    };
    ws.onmessage = (ev) => {
      try {
        onEvent && onEvent(JSON.parse(ev.data));
      } catch {
        /* ignore malformed frames */
      }
    };
    ws.onclose = () => {
      onStatus && onStatus(false);
      if (!closedByUs) scheduleReconnect();
    };
    ws.onerror = () => {
      try { ws.close(); } catch {}
    };
  }

  function scheduleReconnect() {
    setTimeout(open, backoff);
    backoff = Math.min(backoff * 2, 15000);
  }

  open();

  return {
    close() {
      closedByUs = true;
      try { ws && ws.close(); } catch {}
    },
  };
}
