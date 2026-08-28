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

# tests (66; run from repo root — the editable install puts `app` on sys.path)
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
  api/websocket.py   WS /ws and /ws/sessions/{id}
  security/auth.py   bearer-token dependency (+ WS query-param token)
  services/
    tmux.py            ALL tmux access lives here (subprocess, no shell)
    session_manager.py poll loop, status transitions, detection orchestration
    detector.py        Stage-1 deterministic rules (extensible)
    analyzer.py        Stage-2 optional local LLM (OpenAI-compatible, off default)
    ansi.py            escape-stripping / normalization
    keys.py            special-key allowlist
frontend/            static PWA (index.html, app.js, api.js, ws.js, sw.js, ...)
scripts/             agent-pager-wrapper + install-wrappers.sh
backend/tests/       pytest (unit + real-tmux integration on an isolated socket)
```

## Invariants — do not break these

1. **Agent Pager must never be required for a session to survive.** tmux is the
   source of truth; all in-memory state is rebuilt from polling. Never persist
   session ownership or kill sessions on shutdown.
2. **All tmux access goes through `services/tmux.py`**, using `subprocess` with an
   argument list — never `shell=True`, never string interpolation of untrusted
   content into a command. Text is sent with `send-keys -l -- TEXT`.
3. **Special keys are allowlisted** (`services/keys.py`). Never add an endpoint
   that forwards arbitrary tmux key syntax.
4. **The LLM is an observer.** It returns structured JSON only; it never selects,
   submits, or executes. Model-suggested choices map to fixed literal inputs
   (e.g. `"1"` + Enter). Validate all LLM output with Pydantic before it becomes
   an actionable button.
5. **Security defaults stay conservative; exposure is the operator's call.** The
   default bind is `127.0.0.1` and auth is on by default — keep both defaults.
   Agent Pager itself must never auto-create tunnels, open ports, or touch the
   firewall. Binding to a trusted private-mesh interface (e.g. a Tailscale
   address, or `0.0.0.0` on a Tailscale-only host) is a supported operator
   choice; auth must stay enforced regardless of bind address. The recommended
   remote setup keeps the bind on loopback and lets `tailscale serve` proxy to
   it (see README → "Access over Tailscale").
6. **Don't log secrets or full terminal buffers.** Terminal content is logged
   only when `logging.log_terminal_content` is true. Never log the token.

## Conventions

- Typed Python, small modules, explicit interfaces; match the existing style.
- tmux subprocess calls are synchronous; the async poll loop calls them via
  `asyncio.to_thread` so the event loop is never blocked. Keep it that way.
- `build_app(...)` is injectable (`tmux=`, `manager=`, `start_poller=False`) for
  tests — use that instead of monkeypatching internals. See `tests/conftest.py`
  (`FakeTmux`) and `tests/test_api.py`.
- Detection is debounced: only analyze output stable for `quiet_period_ms`, skip
  re-analysis when the excerpt hash is unchanged, and dedupe alerts by
  interaction fingerprint (`session_id + normalized_prompt + choice inputs`).
  If you touch `session_manager.py`, keep the no-duplicate-notification behavior
  (`tests/test_session_manager.py::test_no_renotify_when_same_prompt_persists_after_answer`).
- Add a heuristic by adding a small rule function in `detector.py` and appending
  it to `_RULES` (ordered most-specific first) — don't grow a big conditional.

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

## Environment specifics (this machine)

- tmux `/opt/homebrew/bin/tmux` (3.7c). Claude Code at `~/.bun/bin/claude`.
- No Codex CLI and no local LLM endpoint installed here.
