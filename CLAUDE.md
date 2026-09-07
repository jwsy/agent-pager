# CLAUDE.md

Guidance for Claude Code when working in this repository. Read `SPEC.md` for the
full product spec and `README.md` for user-facing docs; this file captures how to
work in the code and the invariants that must not be broken.

## What this is

Agent Pager: a local FastAPI service + framework-free PWA that turns persistent
tmux-based coding-agent sessions (Codex CLI, Claude Code, shells) into a
phone-friendly inbox. The phone talks only to Agent Pager; AI-provider
credentials never leave the workstation.

## Commands

This project uses **uv** (not pip/venv). Don't `pip install` or create a venv by
hand; use `uv sync` / `uv run`. Don't hand-edit `uv.lock` — regenerate it with
`uv lock` (or `uv add` / `uv remove`) and commit it.

```bash
# setup (once) — creates .venv and installs deps (incl. dev group) from uv.lock
uv sync

# tests (130; run from repo root — the editable install puts `app` on sys.path)
uv run pytest                              # full suite
uv run pytest backend/tests/test_detector.py
uv run pytest -k session_manager

# run the server (serves API + PWA at http://127.0.0.1:8787)
uv run agent-pager                         # or: uv run python -m app.main

# manage dependencies
uv add <pkg>                               # runtime dep -> pyproject + lock
uv add --group dev <pkg>                   # dev-only dep
uv lock                                    # re-resolve after manual edits

# install the codex/claude wrappers into ~/.local/bin
./scripts/install-wrappers.sh
```

There is **no frontend build step** — `frontend/` is static ES modules served by
FastAPI. Edit and reload.

## Layout

```
backend/app/
  main.py            composition root; build_app(cfg, tmux=, manager=, start_poller=)
  config.py          YAML + env config; ensure_token()
  models.py          AgentSession, Interaction, Choice, API schemas (Pydantic)
  naming.py          session-name build/parse + path hashing (mirrors the wrapper)
  events.py          in-process pub/sub bus for WebSocket fan-out
  audit.py           append-only JSONL audit of inputs
  api/sessions.py    REST: /api/sessions, /attention, /input, /key
  api/labeler.py     REST: /api/labeler/examples, /label (notification scoring)
  api/hooks.py       REST: /api/hooks/turn-complete (agent-agnostic completion)
  api/websocket.py   WS /ws and /ws/sessions/{id}
  security/auth.py   bearer-token dependency (+ WS query-param token)
  services/
    tmux.py            ALL tmux access lives here (subprocess, no shell)
    session_manager.py poll loop, status transitions, detection orchestration
    detector.py        Stage-1 deterministic rules (extensible)
    analyzer.py        Stage-2 optional local LLM (OpenAI-compatible, off default)
    notifier.py        ntfy push (observer; off by default; OS trust store)
    notify_log.py      JSONL capture of window+verdict at each page (off default)
    label_store.py     read captures + persist good/false-alarm labels (labeler)
    ansi.py            escape-stripping / normalization
    keys.py            special-key allowlist
frontend/            static PWA (index.html, app.js, api.js, ws.js, sw.js, ...)
scripts/             agent-pager-wrapper, agent-pager-notify, install-wrappers.sh
backend/tests/       pytest (unit + real-tmux integration on an isolated socket)
```

## Invariants — do not break these

1. **Agent Pager must never be required for a session to survive.** tmux is the
   source of truth; all in-memory state is rebuilt from polling. Never persist
   session ownership or kill sessions on shutdown. `DELETE /api/sessions/{id}`
   (→ `kill_session` → `tmux kill-session`) is the *only* place a session is
   killed, and only on an explicit user request — never automatically.
2. **All tmux access goes through `services/tmux.py`**, using `subprocess` with an
   argument list — never `shell=True`, never string interpolation of untrusted
   content into a command. Text is sent with `send-keys -l -- TEXT`.
3. **Special keys are allowlisted** (`services/keys.py`). Never add an endpoint
   that forwards arbitrary tmux key syntax.
4. **The LLM is an observer.** It returns structured JSON only; it never selects,
   submits, or executes. Model-suggested choices map to fixed literal inputs
   (e.g. `"1"` + Enter). Validate all LLM output with Pydantic before it becomes
   an actionable button. The **ntfy notifier is likewise an observer**: it only
   sends push messages, never input, and is best-effort (failures are swallowed).
5. **Security defaults stay conservative; exposure is the operator's call.** The
   default bind is `127.0.0.1` and auth is on by default — keep both defaults.
   Agent Pager itself must never auto-create tunnels, open ports, or touch the
   firewall. Binding to a trusted private-mesh interface (e.g. a Tailscale
   address, or `0.0.0.0` on a Tailscale-only host) is a supported operator
   choice; auth must stay enforced regardless of bind address. The recommended
   remote setup keeps the bind on loopback and lets `tailscale serve` proxy to
   it (see README → "Access over Tailscale").
6. **Don't log secrets or full terminal buffers.** Terminal content is logged
   only when `logging.log_terminal_content` is true. Never log the token — at
   startup `main.py` logs only a `sha256:<12>` fingerprint + the token file path,
   never the value (it previously logged the full token; don't reintroduce that).
   The ntfy token is likewise never logged.

## Conventions

- Typed Python, small modules, explicit interfaces; match the existing style.
- tmux subprocess calls are synchronous; the async poll loop calls them via
  `asyncio.to_thread` so the event loop is never blocked. Keep it that way.
- `build_app(...)` is injectable (`tmux=`, `manager=`, `start_poller=False`) for
  tests — use that instead of monkeypatching internals. See `tests/conftest.py`
  (`FakeTmux`) and `tests/test_api.py`.
- **Restart & resume** (`SessionManager.restart_session`, via
  `POST /api/sessions/{id}/restart`) re-execs the agent in the *same* tmux pane
  with `respawn-pane -k` so a freshly-updated binary is picked up with history
  intact. It does **not** violate invariant #1: it kills the pane's *process*,
  not the tmux session (name/window/pane survive; the poller keeps tracking it).
  It's an explicit, user-initiated control action (like DELETE) — never
  LLM/notifier driven, never sends input. The resume command is agent-aware
  (`_RESUME_COMMANDS`; Claude → `claude --continue`); unknown agents get a 400.
  Keep the mapping here, not in the endpoint. Tests: `tests/test_api.py`
  (`test_restart_*`).
- Detection is debounced: only analyze output stable for `quiet_period_ms`, skip
  re-analysis when the excerpt hash is unchanged, and dedupe alerts by
  interaction fingerprint (`session_id + normalized_prompt + choice inputs`).
  If you touch `session_manager.py`, keep the no-duplicate-notification behavior
  (`tests/test_session_manager.py::test_no_renotify_when_same_prompt_persists_after_answer`).
- Add a heuristic by adding a small rule function in `detector.py` and appending
  it to `_RULES` (ordered most-specific first) — don't grow a big conditional.
  Prompt/summary extraction runs through `_prompt_tail`, which drops agent
  **chrome** (`_is_chrome`: tips/spinners/status footers), pure box-drawing
  **separator** lines (`_is_separator`), and the **user's own input line**
  (`_COMPOSER_LINE`: `❯`/`›`/`»`). Keep new rules using it so UI decoration and
  the user's typed text never become "the agent's question". The open-question
  rule also requires ≥2 words (a bare `file?` is not a prompt).
- **Notification policy** lives in `session_manager.py`. Two kinds: interaction
  pages (`_notify`, on a new fingerprint) and turn-complete pages (`_notify_idle`
  from `_enter_idle`, agents only, gated by `ntfy.notify_on_idle`). Turn-complete
  is suppressed when an interaction was already paged for the stop
  (`_Track.interaction_alerted`, reset on user input) and for a dead pane
  (`session.pane_dead`). Preserve "one page per stop" — see the
  `test_turn_complete_suppressed_after_interaction` / `..._resumes_...` tests.
- **Event-driven turn-complete** (`SessionManager.notify_turn_complete`, via
  `POST /api/hooks/turn-complete`, fed by `scripts/agent-pager-notify`) is the
  authoritative, **agent-agnostic** path: any completion hook (a Claude `Stop`
  hook, a Codex equivalent, a Makefile, cron) POSTs the tmux session name and an
  optional message. It bypasses `_enter_idle`'s heuristic gates (fires for any
  agent type, no idle timer), seeds `notified_idle_hash` so the poller won't
  double-page the same screen, and stays an observer (never sends input). Keep it
  agent-neutral — don't special-case Claude in the endpoint/script; agent
  specifics live in the (documented) hook glue. Tests: `tests/test_hooks.py`.
- `notifier.py` sends via `httpx`; it renders through `_clean` (drops box-drawing
  rule lines so a push is never "just lines") and keeps header values ASCII-safe
  (ntfy metadata rides in latin-1 HTTP headers; the UTF-8 body carries content).
- **Notification log** (`services/notify_log.py`, `NotificationLog`): when
  `logging.notification_log` is set, `_notify`/`_notify_idle` append one JSONL
  object per page — the detector verdict plus the full `session.last_output`
  window — for building detector test cases / analyzer training data. It fires
  regardless of whether ntfy is enabled (logged before the `notifier.enabled`
  check). Off by default because it writes full terminal buffers to disk (same
  concern as `log_terminal_content`); best-effort like the audit log. Tests:
  `tests/test_notify_log.py`.
- **In-app labeler**: score captured windows (good page vs. false alarm) to build
  training data. Backend `services/label_store.py` (`LabelStore`, canonical logic)
  + `api/labeler.py` (`/api/labeler/examples`, `/api/labeler/label`, same bearer
  auth). Frontend `#/labeler` route in `app.js`, reached from ⚙ Settings and
  returned via the `‹` back link / topbar tabs — single origin so it rides the
  existing Tailscale/auth setup with no extra port. Labels persist to
  `logging.notification_labels` (JSONL, self-contained, idempotent by (kind,
  window) hash). Tests: `tests/test_labeler.py`.

## Gotchas learned during the build

- Runs on Python 3.14 (requires 3.12+); uv provisions the interpreter.
  `pytest-asyncio` with `asyncio_mode = auto` is configured in `pyproject.toml`.
  Dev deps are a PEP 735 `[dependency-groups].dev` group (installed by `uv sync`
  by default), not a `[project.optional-dependencies]` extra.
- The wrapper and backend must use the **same tmux server**. If a socket is
  configured, the wrapper reads `AGENT_PAGER_TMUX_SOCKET`; the backend reads
  `tmux.socket_name` (or the same env). Mismatch => backend sees nothing.
- `parse_session_name` distinguishes the 6-hex path hash from a numeric counter;
  keep the `_HASH_RE` guard if you change naming.
- The wrapper creates a **new** session per invocation (unique `-N` suffix) by
  design — it does not reattach. If already inside tmux it just execs the real
  binary.
- No local LLM endpoint is available in this environment, so `analyzer.py` is
  exercised only via mocked tests (`tests/test_analyzer.py`); it ships disabled.
- **`pkill` footgun:** never `pkill -f agent-pager` — it matches the tmux
  client/server argv (sessions are named `<agent>-<repo>-<hash>`, e.g.
  `claude-agent-pager-<hash>`) and any agent/editor whose argv mentions the repo
  path, killing them as collateral. Stop the server with
  `pkill -f 'bin/agent-pager$'` (matches only the Python process) or by PID.
- **TLS on intercepting networks:** `main.py run()` calls
  `truststore.inject_into_ssl()` so outbound TLS (ntfy) uses the OS trust store,
  not just `certifi`. Networks with a TLS-inspecting proxy whose CA the OS trusts
  but `certifi` doesn't will otherwise fail with `CERTIFICATE_VERIFY_FAILED`
  (signature: `curl https://ntfy.sh` works, `httpx.get(...)` fails). `truststore`
  is a runtime dep; keep it. Verification stays on — never `verify=False`.
- **Dead panes:** the wrappers set `remain-on-exit on`, so an exited agent leaves
  a dead pane the poller still sees (`#{pane_dead}` → `PaneInfo.pane_dead` →
  `AgentSession.pane_dead`). It surfaces `pane_dead` in the API and the phone's
  Terminate button; detection/turn-complete treat it as not-a-turn.
- ntfy tests mock `httpx` (`tests/test_notifier.py`); it ships disabled by
  default (`NtfyConfig.enabled = False`), enabled per-machine via `config.yaml`.

## Environment specifics (this machine)

- tmux `/opt/homebrew/bin/tmux` (3.7c). Claude Code at `~/.bun/bin/claude`.
- No Codex CLI and no local LLM endpoint installed here.
