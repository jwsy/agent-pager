# Agent Pager

**A mobile control plane for persistent terminal-based coding-agent sessions.**

Run Codex CLI, Claude Code, or any interactive shell on your workstation, then
monitor and respond to those sessions from your phone — without ever putting your
AI-provider credentials on the phone.

The workstation stays the only machine authenticated to Codex / Claude / etc.
The phone is just a remote control.

<img width="603" height="1311" alt="Agent Pager Screenshot 0821-1554" src="https://github.com/user-attachments/assets/96e6aa5d-d8e8-4220-bfc2-657e3cd5d6de" />
---

## Architecture

```
Ghostty  ──┐
           ├──►  tmux  ◄──  Agent Pager  ◄── HTTPS/WS ──  iPhone PWA
CLI agent ─┘     (source          │
                  of truth)       └── optional local LLM (observer only)
```

Ghostty is **not** remotely controlled. **tmux is the source of truth** for
terminal sessions; Ghostty is simply one client attached to them, and Agent
Pager is another. If Agent Pager stops, your coding-agent sessions keep running.

- **Backend:** FastAPI + a tmux client + a poll/detect loop.
- **Frontend:** a framework-free, install-to-home-screen PWA.
- **Detection:** deterministic heuristics first; an optional local LLM only when
  heuristics are uncertain. The LLM is an observer — it never sends input.

---

## Requirements

- [uv](https://docs.astral.sh/uv/) (`brew install uv`) — manages Python and deps.
- Python 3.12+ (developed and tested on 3.14; uv will fetch it if missing).
- tmux (`brew install tmux`; tested against 3.7c).
- Node is **not** required — the PWA is plain ES-module JavaScript served as
  static files with **no build step**. Edit files in `frontend/` and reload.
- (Optional) an OpenAI-compatible local LLM endpoint (Ollama, LM Studio, …) for
  summaries and choice extraction. Off by default.

---

## Installation

```bash
# 1. Backend — creates .venv and installs deps (incl. the dev group) from uv.lock
uv sync

# 2. Configuration
cp config.example.yaml config.yaml
#   edit as needed; defaults bind to 127.0.0.1:8787 with auth enabled.

# 3. Install the codex-pager/claude-pager wrappers into ~/.local/bin
./scripts/install-wrappers.sh
#   ensure ~/.local/bin is on your PATH:
#   export PATH="$HOME/.local/bin:$PATH"
```

`uv sync` reads `pyproject.toml` + `uv.lock` and provisions everything (Python
included). You don't need to activate the venv — prefix commands with
`uv run`. To add or change a dependency, edit `pyproject.toml` and run
`uv lock` (or `uv add <pkg>`), which updates `uv.lock`; commit the lockfile.

---

## Running

```bash
uv run agent-pager     # or: uv run python -m app.main
```

The same server serves the API **and** the PWA, so just open
<http://127.0.0.1:8787> in a browser (or on your phone, using the workstation's
private-network address).

On first run with auth enabled, a random bearer token is generated and stored at
`~/.agent-pager/token` (mode 0600) and printed to the log. Open the PWA, go to
**Settings** (⚙), and paste the token once — it's kept in the browser's
`localStorage` and sent as `Authorization: Bearer …` (and as a `?token=` query
param on the WebSocket, since browsers can't set WS headers).

Then, from any repo:

```bash
cd ~/src/my-project
claude-pager   # (or codex-pager) -> starts a persistent, paged tmux session
```

Plain `claude` / `codex` still run the real binaries unchanged — reach for the
`-pager` commands only when you want the session to show up in Agent Pager.

Open Agent Pager on your phone and the session appears under **Sessions**; when
the agent needs you it moves to **Needs You** with tappable answer buttons.

---

## Access over Tailscale

[Tailscale](https://tailscale.com) is a WireGuard-based private mesh: your
workstation and phone join the same tailnet and reach each other directly, with
no ports opened to the public internet. That makes it the easiest way to use
Agent Pager from your phone when you're off your home/office LAN — the phone
still talks only to Agent Pager, and your AI-provider credentials never leave the
workstation.

**Two ways to do it. The first is recommended.**

### Option A — `tailscale serve` (recommended: HTTPS, bind stays on loopback)

Keep Agent Pager on its default `127.0.0.1` bind and let Tailscale proxy to it.
Tailscale terminates TLS with an automatic cert on your machine's MagicDNS name,
so the phone gets a **secure context** — which the PWA needs to install to the
home screen and run its service worker (plain `http://` over a raw IP does not
count as secure, so installability/offline won't work there).

```bash
# 0. Install Tailscale on the workstation and the phone; sign both into the
#    same tailnet. Ensure MagicDNS and HTTPS certs are enabled for the tailnet
#    (Tailscale admin console → DNS → "HTTPS Certificates").

# 1. Start Agent Pager normally (loopback bind, auth on — the defaults).
uv run agent-pager

# 2. Proxy the tailnet to it. This serves HTTPS on your MagicDNS name and
#    forwards to 127.0.0.1:8787. Reachable only within your tailnet.
tailscale serve --bg 8787
#    (older CLIs: `tailscale serve https / http://127.0.0.1:8787`;
#     check `tailscale serve --help` / `tailscale serve status`.)
```

Then on the phone open `https://<workstation>.<your-tailnet>.ts.net` (find the
name with `tailscale status` or `tailscale serve status`), go to **Settings**
(⚙), and paste the bearer token once.

> ⚠️ Use `tailscale serve`, **not** `tailscale funnel`. Funnel exposes the
> service to the **public internet**; serve keeps it inside your tailnet. Agent
> Pager is a remote control for live coding-agent sessions — keep it private.

**Userspace-networking mode works too.** `tailscale serve` does *not* need the
TUN device — the proxy runs inside `tailscaled`, terminating TLS on the tailnet
side and dialing `127.0.0.1:8787` as an ordinary loopback connection. So a
daemon started with `--tun=userspace-networking` (common on macOS/Homebrew and
in containers) serves fine. Two things to know in that setup:

- **Point the CLI at your custom socket.** A userspace daemon usually runs with
  `--socket=<path>` (e.g. `~/.config/tailscale/tailscaled.sock`); the `tailscale`
  CLI defaults to `/var/run/tailscaled.socket` and will report "not running"
  unless you pass the same socket (or set `TS_SOCKET`):

  ```bash
  tailscale --socket="$HOME/.config/tailscale/tailscaled.sock" serve --bg 8787
  ```

- **Enable HTTPS certs for the tailnet.** The first `serve` provisions a
  Let's Encrypt cert for your MagicDNS name, which requires **MagicDNS + HTTPS
  Certificates** turned on in the admin console (DNS settings). Without them,
  serve errors when fetching the cert.

#### Field quickstart (userspace daemon, server detached)

A full mobile setup, start to finish. Assumes a userspace `tailscaled` already
running with a custom socket — substitute your own socket path, MagicDNS name,
and repo path.

```bash
SOCK="$HOME/.config/tailscale/tailscaled.sock"   # your userspace socket

# 1. Confirm the daemon is up and logged in (note the MagicDNS name it prints):
tailscale --socket="$SOCK" status

# 2. Start Agent Pager detached so it survives your terminal:
cd /path/to/agent-pager
nohup uv run agent-pager >> "$HOME/.agent-pager/server.log" 2>&1 & disown

# 3. Proxy the tailnet to it (HTTPS on your MagicDNS name, tailnet-only):
tailscale --socket="$SOCK" serve --bg 8787
tailscale --socket="$SOCK" serve status        # prints the https URL

# 4. On the phone: open https://<workstation>.<tailnet>.ts.net/, open Settings
#    (gear), and paste the token from ~/.agent-pager/token once.

# Teardown when you leave. Anchor the pattern to the server binary — a bare
# `pkill -f agent-pager` also matches the tmux client/server argv (sessions are
# named `<agent>-<repo>-<hash>`, e.g. claude-agent-pager-<hash>) AND any editor
# or agent whose command line mentions this repo path, killing them as collateral.
pkill -f 'bin/agent-pager$'
tailscale --socket="$SOCK" serve --https=443 off
```

> **Note:** the `tailscale` CLI defaults to `/var/run/tailscaled.socket`; a
> userspace daemon on a custom socket needs `--socket=<path>` on *every* call
> (the `TS_SOCKET` env var is not honored by all CLI builds — prefer the flag).
>
> **On captive/intercepting Wi-Fi** (many cafes and hotels), outbound push to
> ntfy can fail with `CERTIFICATE_VERIFY_FAILED: self-signed certificate in
> certificate chain` — that's the network inspecting TLS, not an Agent Pager
> bug. The app still works over `serve`; routing through a Tailscale **exit
> node** you trust restores clean push.

### Option B — bind to the Tailscale interface directly

Simpler, but plain HTTP means no secure context (no PWA install / service
worker), and every device on your tailnet can reach the port — so this only
makes sense on a machine whose tailnet you fully trust.

```bash
# Bind to all interfaces (reachable via the Tailscale IP) — env override:
AGENT_PAGER_HOST=0.0.0.0 uv run agent-pager
#   or set server.host in config.yaml to the machine's Tailscale IP
#   (`tailscale ip -4`) to bind that interface only.
```

Then open `http://<tailscale-ip>:8787` (or the MagicDNS name) on the phone.

**Either way:** keep `auth.enabled: true`. A tailnet is private, but the bearer
token is still your last line of defense if a device on the tailnet is
compromised. Agent Pager never opens ports or creates the tunnel for you — you
run Tailscale yourself.

---

## How the wrappers work

The wrappers add **new** commands — `codex-pager` and `claude-pager` — that sit
**alongside** the real `codex`/`claude`. They don't shadow anything: typing
`claude` still runs the real claude directly; type `claude-pager` when you want a
persistent, paged session. No `$PATH` ordering games, nothing to un-shadow.

### What `install-wrappers.sh` does

`scripts/install-wrappers.sh` is a one-time installer. It:

1. creates the install directory — `~/.local/bin` by default, or `$AGENT_PAGER_BIN`
   if you set it — and makes `agent-pager-wrapper` executable,
2. symlinks `codex-pager` and `claude-pager` in that directory to
   `agent-pager-wrapper`, so running either name invokes the wrapper, and
3. checks whether the install directory is on your `$PATH` and prints the
   `export PATH=…` line to add to `~/.zshrc` if it isn't.

Re-running the script is safe — it just refreshes the symlinks. It won't clobber
a real file: if `codex-pager`/`claude-pager` already exists as a regular file
(not a symlink), it skips that one and tells you to remove it first.

### What the wrapper does at runtime

Once installed, running `codex-pager` or `claude-pager` invokes
`agent-pager-wrapper`, which:

1. resolves the **real** executable by stripping the `-pager` suffix
   (`claude-pager` → the real `claude` on your `$PATH`),
2. creates a fresh, predictably named tmux session
   `<agent>-<repo>-<pathhash>[-N]` (named for the real agent, e.g. `claude-…`,
   so the backend recognizes it), and
3. attaches to it, running your command with **arguments preserved exactly**
   (`codex-pager --help`, `codex-pager resume`, `codex-pager --model …` all work).

Each invocation creates a **new** session (unique `-N` suffix). If you're already
inside tmux, the wrapper just runs the real binary (you're already persistent).
It also sets tmux `remain-on-exit on` for the session (a crashed/exited agent
leaves a readable **dead pane** you can inspect and then
[terminate](#terminating-a-session), instead of the session silently
disappearing) and `exit-empty off` on the server (one dead session can't take
the whole tmux server — and other sessions — down with it).

> Using a dedicated tmux socket? Set `tmux.socket_name` in `config.yaml` **and**
> export `AGENT_PAGER_TMUX_SOCKET=<name>` before running the wrappers so both see
> the same server.

---

## Turn-complete notifications (event-driven, agent-agnostic)

By default Agent Pager *infers* when a turn finished by watching the terminal —
best-effort, and inherently a heuristic (a streaming pause or a running test can
look like "done"). If your agent can run a command when its turn ends, you can
skip the guessing and have it tell Agent Pager **exactly** when to page.

The mechanism is deliberately **not tied to any one agent**: a single endpoint
plus a tiny client script.

- **Endpoint:** `POST /api/hooks/turn-complete` (auth'd like everything else).
  Identify the session by the `X-Agent-Pager-Tmux-Session` header or a
  `{"session": "<tmux-session>", "message": "<optional summary>"}` body. It's an
  **observer** — it only reports completion, it never sends input to a session.
- **Client:** `agent-pager-notify` (installed by `install-wrappers.sh` into
  `~/.local/bin`). Run it from inside a paged tmux session; it resolves the
  session from `$TMUX_PANE`, reads the token, and POSTs. Best-effort by design
  (3 s timeout, always exits 0), so a down pager never disrupts your agent.

```bash
agent-pager-notify                      # page "turn complete" for this session
agent-pager-notify -m "tests passed"    # ...with a summary line
echo "tests passed" | agent-pager-notify   # summary from stdin
```

Wire it to whatever "I'm done" signal your agent emits. Examples:

**Claude Code** — add a `Stop` hook (fires once when a turn ends) in
`~/.claude/settings.json`:

```json
{
  "hooks": {
    "Stop": [
      { "hooks": [ { "type": "command", "command": "agent-pager-notify" } ] }
    ]
  }
}
```

**Anything else** — a Codex/other-agent completion hook, a shell alias, a
Makefile target, a CI step, cron: just call `agent-pager-notify` (optionally with
`-m`/stdin). Because it keys off the tmux session, the page names the right
session automatically.

The signal is authoritative: it pages regardless of agent type (even plain
shells) and suppresses the heuristic idle page for the same screen, so you get
exactly one page per finished turn. Sessions not running under a paged tmux
session (no `$TMUX_PANE`) are simply skipped. The heuristic poller stays on as a
fallback for agents that can't emit a completion signal.

---

## API (summary)

All endpoints require `Authorization: Bearer <token>` when auth is enabled
(`/api/health` is open).

| Method | Path | Purpose |
| ------ | ---- | ------- |
| GET  | `/api/sessions` | list managed sessions |
| GET  | `/api/sessions/{id}` | detail incl. interaction + recent terminal |
| GET  | `/api/attention` | only sessions waiting for input (incl. choices) |
| POST | `/api/sessions/{id}/input` | `{ "text": "1", "submit": true }` |
| POST | `/api/sessions/{id}/key` | `{ "key": "Escape" }` (allowlisted keys only) |
| POST | `/api/sessions/{id}/restart` | restart the agent in place & resume its conversation (agent-aware) |
| DELETE | `/api/sessions/{id}` | terminate the tmux session (e.g. to clear a dead pane) |
| POST | `/api/hooks/turn-complete` | agent-agnostic "a turn finished" signal (see below) |
| GET  | `/api/labeler/examples` | captured notifications + labels (labeler tool) |
| POST | `/api/labeler/label` | score a captured notification good/false-alarm |
| WS   | `/ws`, `/ws/sessions/{id}` | live status/output/interaction events |

`/api/health` also reports `ntfy_enabled`. `GET /api/sessions/{id}` includes a
`pane_dead` flag when the agent's process has exited but tmux is holding the pane
open (see [Terminating a session](#terminating-a-session)).

---

## Security

- **No public exposure by default.** Binds to `127.0.0.1`; change the bind
  address only if you understand the exposure. Agent Pager will not create
  tunnels, open ports, or touch your firewall for you. Intended deployment is an
  already-approved private network / corporate WARP, or a private mesh like
  **Tailscale** (see [Access over Tailscale](#access-over-tailscale)). Whatever
  the bind address, keep auth enabled.
- **AI credentials stay on the workstation.** The phone talks only to Agent
  Pager; the coding agent talks to its provider independently.
- **Agent Pager itself requires authentication** (bearer token) even on a
  private network. The token lives in `~/.agent-pager/token` (0600) or the
  `AGENT_PAGER_TOKEN` env var — never in frontend code.
- **Input is constrained.** Special keys are allowlisted; model-suggested choices
  map only to fixed literal inputs (e.g. `1` + Enter). The LLM never runs
  commands and never submits on your behalf.
- **You are responsible** for complying with your employer's and network's
  security policies.

---

## Detection

1. **Heuristics** (deterministic): numbered menus, yes/no prompts, "press Enter",
   and open-ended agent questions. Extensible via small rules in
   `app/services/detector.py`. Prompt extraction filters out agent **chrome**
   (rotating "Tip: …?" hints, spinners/status footers, box-drawing rules) and the
   **user's own input line** (a `❯`/`›` composer line) so your typed text and UI
   decoration are never mistaken for the agent's question.
2. **Local LLM** (optional, off by default): when heuristics are uncertain, the
   stable terminal buffer is sent to an OpenAI-compatible endpoint that returns
   structured JSON (waiting?, summary, choices). Responses are validated before
   anything is shown as an actionable button. Analysis is debounced (quiet
   period) and de-duplicated by content hash.

### Status & notification behavior

- The poll loop only analyzes output that has been **stable** for
  `quiet_period_ms`, and skips re-analysis when the captured excerpt's hash is
  unchanged — so a static prompt is processed once, not every tick.
- Each detected prompt has a **fingerprint**
  (`session_id + normalized_prompt + choice inputs`). You are notified only when
  the fingerprint changes, so an unchanging prompt never re-alerts.
- After you send input, the session is **optimistically** moved back to
  `working` and its interaction cleared — but the fingerprint is retained. If the
  *same* prompt is still on screen (e.g. a tool that doesn't redraw), it will not
  re-notify; re-detection only fires when the terminal content actually changes.
- **Turn-complete pages.** When an agent (Claude/Codex only — never a plain
  shell) finishes a turn and goes quiet with no detected prompt, you get one
  "turn complete — awaiting input" page (deduped by content, controlled by
  `ntfy.notify_on_idle`). It is **suppressed when a suggestion was already
  paged** for the same stop (until you respond) and for a **dead pane** — so you
  never get two pages for one stop, or a page for an agent that has exited.

### Push notifications (ntfy)

Agent Pager can push each new interaction to your phone via
[ntfy](https://ntfy.sh). It's **off by default**; enable it under `ntfy:` in
`config.yaml` (or via `AGENT_PAGER_NTFY_*` env vars) and set a topic:

```yaml
ntfy:
  enabled: true
  server: https://ntfy.sh      # or your self-hosted ntfy
  topic: agent-pager-26        # pick an unguessable name — it's a shared secret
  priority: high               # min | low | default | high | max
  token: null                  # bearer token for a protected topic
  notify_on_idle: true         # also page on "turn complete" (see above)
  app_url: null                # PWA base URL for tap-to-open deep links
  click_url: null              # static fallback URL if app_url is unset
```

Subscribe to the same topic in the ntfy app (or `https://ntfy.sh/<topic>`).
Notes:

- The send is **best-effort and fire-and-forget**: failures are logged and never
  block or break the poll loop. It respects the same fingerprint de-duplication,
  so you get one push per new prompt.
- The notifier is a pure **observer** — like the LLM analyzer, it never sends
  input to a session. The token is never logged.
- **Tap-to-open:** set `app_url` to your PWA's externally reachable base (e.g.
  your Tailscale HTTPS URL) and a tapped push deep-links straight to that
  session (`{app_url}/#/session/<id>`). `click_url` is a static fallback.
- On public ntfy.sh the topic name is the only access control; keep it secret or
  self-host with a protected topic + `token`.

> **TLS on intercepting networks.** Push uses the **OS trust store** (via
> `truststore`), so on a network with a TLS-inspecting proxy whose CA your OS
> trusts — but Python's bundled `certifi` does not — pushes still verify and
> succeed (the same trust `curl`/your browser use). Symptom if this ever breaks:
> `curl https://ntfy.sh` works but the log shows `CERTIFICATE_VERIFY_FAILED`.
> Verification stays **on**; a trusted Tailscale exit node is a fallback.

---

## Terminating a session

Agent Pager wrappers set tmux `remain-on-exit on`, so when an agent process
exits (cleanly or by crashing) the pane stays open as a **dead pane** ("Pane is
dead (status …)") instead of vanishing — you keep the final output. Such a
session is flagged `pane_dead` in the API, and the phone shows a **Terminate
session** button in its detail view that calls `DELETE /api/sessions/{id}`
(`tmux kill-session`, after a confirmation). This is the only way Agent Pager
kills a session: **explicit and user-initiated** — it never terminates sessions
automatically or on shutdown.

---

## Restarting & resuming a session

Coding agents ship updates often, and sometimes you just want to pick up a
freshly-installed binary without losing your place. **Restart & resume** does
exactly that: it stops the agent process and relaunches it **in the same tmux
pane**, resuming the conversation with history intact.

- **Phone:** in a session's detail view, tap the small **↻** button next to
  Pause (live sessions), or the **↻ Restart & resume** button in the dead-pane
  banner (after the agent has exited). Both ask for confirmation first — the
  running process is stopped, so any in-flight turn is lost.
- **Endpoint:** `POST /api/sessions/{id}/restart` (auth'd like everything else).
  Under the hood it runs `tmux respawn-pane -k` with an **agent-aware resume
  command** — Claude → `claude --continue`. Agents without a known resume
  command return **400**; the resume-command map lives in
  `session_manager.py` (`_RESUME_COMMANDS`).

This does **not** kill the tmux session — the session name, window, and pane all
survive, and the poller keeps tracking the same session. Only the pane's
*process* is replaced. Like Terminate, it is an **explicit, user-initiated**
control action: never LLM- or notifier-driven, and it never sends input into the
agent.

> The resume command runs via the tmux server's shell, so the agent binary must
> be on that server's `PATH` (it is, since the wrapper launched from there). If
> Claude isn't on `PATH` — e.g. it's only reachable by an absolute path — the
> respawned pane will fail to find it.

Currently only Claude Code is supported; Codex is intentionally omitted until its
resume flow is verified.

---

## Testing

```bash
uv sync          # if you haven't already
uv run pytest
```

- 66 tests total. Unit tests cover naming, ANSI normalization, detectors, key
  allowlisting, tmux output parsing, the API, the session manager (discovery,
  waiting transitions, dedup), and the LLM adapter (mocked — no model needed).
- Integration tests run against a dedicated tmux socket
  (`tmux -L agent-pager-test`) and are skipped automatically if tmux is absent.
- `pytest-asyncio` (a dev dependency) is required; `asyncio_mode = auto` is set
  in `pyproject.toml`.

---

## Configuration

See `config.example.yaml`. Environment variables override sensitive values
(`AGENT_PAGER_TOKEN`, `AGENT_PAGER_LLM_*`, `AGENT_PAGER_TMUX_SOCKET`, …).

---

## Development notes

- **Frontend is vanilla JS, not TypeScript, and has no build step.** This was a
  deliberate call for zero-dependency reliability ("just open it on the phone").
  If you want real types, add `typescript` as the single dev dependency and a
  `tsc` step — the code is structured to migrate cleanly.
- **uv manages the environment.** `uv sync` builds the project as an editable
  install, which puts the `app` package on `sys.path`, so `uv run python -m
  app.main`, `uv run pytest`, and `uv run agent-pager` all work from the repo
  root without `cd backend`. Dev deps live in `[dependency-groups].dev` and are
  installed by default; `uv.lock` is committed for reproducible installs.
- **Wrapper and backend must share the same tmux server.** If you set
  `tmux.socket_name`, also export `AGENT_PAGER_TMUX_SOCKET=<name>` for the shell
  that runs the wrappers, or the backend won't see the sessions they create.
- **The app never owns the sessions.** tmux is the source of truth; stopping the
  backend leaves every session running. `SessionManager` holds only in-memory
  state rebuilt from tmux on each poll.
- **Layout:** `backend/app/services/` holds the logic (tmux, detector, analyzer,
  session_manager, ansi, keys); `backend/app/api/` holds the routers;
  `frontend/` is the static PWA; `scripts/` holds the wrappers. See `CLAUDE.md`
  for a fuller map and conventions.

## Non-goals

Agent Pager does not control GUI windows, scrape the screen, use macOS
accessibility APIs, expose a public terminal, authenticate the phone to any AI
provider, or let the local LLM take actions. It never becomes required for the
underlying coding-agent session to survive.
