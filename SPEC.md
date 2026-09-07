# Agent Pager — Specification

## 1. Overview

Agent Pager is a lightweight local service that turns persistent CLI-based coding-agent sessions into a mobile-friendly control plane.

The primary use case is running tools such as:

- OpenAI Codex CLI
- Claude Code
- normal interactive shells
- other terminal-based coding agents

on a workstation, while allowing the user to monitor and respond to those sessions from an iPhone without authenticating the phone directly to the AI provider.

The workstation remains the only machine authenticated to Codex, Claude, or other coding-agent services. The phone acts only as a remote control and observation interface.

The initial implementation should use:

- tmux as the persistent session layer
- FastAPI as the backend
- a responsive PWA as the frontend
- WebSockets for live updates
- local LLM inference for optional terminal-state classification, summaries, and choice extraction

The system should initially favor simplicity, observability, and reliability over sophistication.

---

## 2. Core Idea

The workstation should behave like this:

```
                           ┌─────────────────────┐
                           │      iPhone PWA     │
                           │                     │
                           │   Needs Attention   │
                           │                     │
                           │  Codex: Run tests?  │
                           │                     │
                           │   [Yes] [No]        │
                           └──────────┬──────────┘
                                      │
                                HTTPS / WS
                                      │
                                      ▼
                         ┌────────────────────────┐
                         │      Agent Pager       │
                         │                        │
                         │ FastAPI                │
                         │ Session Manager        │
                         │ State Detector         │
                         │ Local LLM Analyzer     │
                         └───────────┬────────────┘
                                     │
                                tmux API
                                     │
                                     ▼
                      ┌──────────────────────────────┐
                      │             tmux             │
                      │                              │
                      │ codex-api-abc123             │
                      │ codex-frontend-def456        │
                      │ claude-infra-789xyz          │
                      └──────────────┬───────────────┘
                                     │
                        ┌────────────┴────────────┐
                        │                         │
                     Ghostty                  Agent Pager
                        │                         │
                   desktop user              mobile user
```

Ghostty is not the automation API. tmux is the source of truth for terminal sessions. Ghostty is simply one client attached to those sessions.

---

## 3. Primary Goals

Agent Pager should enable the user to:

1. Start Codex or Claude normally from a terminal.
2. Automatically place those processes inside persistent, predictably named tmux sessions.
3. Discover all managed agent sessions from a local server.
4. See whether each agent is:
   - working
   - waiting for input
   - idle
   - exited
   - possibly errored
5. View recent terminal output.
6. Send text or keystrokes back to the corresponding terminal.
7. Quickly answer common prompts from a phone.
8. Eventually receive a concise summary instead of reading raw terminal output.
9. Eventually receive extracted multiple-choice options as large mobile-friendly buttons.
10. Preserve all AI-provider authentication and token usage on the workstation.

---

## 4. Non-Goals

The MVP should not attempt to:

- control arbitrary Ghostty windows directly
- scrape the GUI
- use macOS accessibility APIs
- expose a public terminal service
- authenticate the mobile device directly to OpenAI or Anthropic
- replicate VS Code
- provide a complete browser IDE
- replace tmux
- automatically make consequential decisions for the user
- automatically approve arbitrary shell commands
- allow the local LLM to execute commands

The local LLM is an observer and classifier, not an autonomous controller.

---

## 5. Security Model

This requirement is critical.

### 5.1 Authentication Boundary

Codex CLI and Claude Code remain authenticated only on the workstation. The phone must not require:

- OpenAI corporate credentials
- Anthropic corporate credentials
- Codex authentication
- Claude authentication

The PWA talks only to Agent Pager. Agent Pager talks only to local tmux sessions. The AI coding agent running inside the terminal independently talks to its provider.

```
iPhone
  │
  │ Agent Pager protocol
  ▼
Workstation
  │
  ├── Agent Pager
  │
  └── Codex CLI
        │
        │ corporate authentication
        ▼
      OpenAI
```

### 5.2 Network Exposure

The service should default to `127.0.0.1`. It should require explicit configuration to bind to another interface.

Do not automatically:

- create a Cloudflare Tunnel
- expose ports publicly
- configure Tailscale
- configure port forwarding
- disable host firewall rules

The intended deployment is through an already approved private network or corporate WARP environment.

### 5.3 Application Authentication

Even on a private network, Agent Pager should support authentication. For the MVP, implement a simple long-lived bearer token or randomly generated application secret. Store it locally in a configuration file with restrictive permissions. Do not put secrets in frontend source code.

Future versions may support:

- passkeys
- short-lived session tokens
- Cloudflare Access headers
- client certificates

---

## 6. Persistent Agent Sessions

### 6.1 Basic Workflow

The user should be able to type `codex` inside any repository and automatically receive a persistent tmux session.

```
cd ~/src/my-api
codex
```

should transparently launch or reattach to something similar to `codex-my-api-a13f92`. Likewise `claude` might create `claude-my-api-a13f92`.

### 6.2 Session Naming

Use `<agent>-<repo-or-directory>-<path-hash>`. Examples:

```
codex-my-api-a13f92
claude-platform-92ac51
codex-frontend-e149aa
```

The short path hash prevents collisions when different directories share the same basename.

```
repo="$(basename "$PWD")"
hash="$(printf '%s' "$PWD" | shasum | cut -c1-6)"
session="codex-${repo}-${hash}"
```

Session names must be sanitized for tmux compatibility.

### 6.3 Wrapper Implementation

Do not hard-code assumptions about the Codex executable path. Provide an installer or shell snippet that resolves the real executable before replacing the shell command.

**Preferred:** install wrapper executables under a `-pager` name on `$PATH`, so
they sit alongside (rather than shadow) the real binaries:

```
~/.local/bin/codex-pager
~/.local/bin/claude-pager
```

The wrapper determines the underlying real executable by stripping the `-pager`
suffix (`claude-pager` → `claude`). Typing plain `claude`/`codex` still runs the
real binary. The wrapper should preserve arguments exactly (`codex-pager --help`,
`codex-pager resume`, `codex-pager --model ...` must continue to work).

### 6.4 Existing Session Behavior

If the matching session already exists, invoking codex again should attach to it rather than launch a second agent. Provide a way to intentionally create another session later, but this is not necessary for the first MVP.

### 6.5 Restart & Resume (Design Rationale)

Coding agents (Claude Code especially) ship updates frequently. Operators want to
adopt a freshly-installed binary — or recover a crashed one — **without losing the
conversation** and without walking back to the workstation. "Restart & resume"
(`POST /api/sessions/{id}/restart`) is the control action that serves this.

**Why `respawn-pane`, not kill-and-recreate.** The obvious implementation —
`kill-session` then a fresh `new-session` — is rejected because it violates the
project's first invariant (*tmux is the source of truth; Agent Pager must never be
required for a session to survive, and DELETE is the only path that kills a
session*). It would also change the session name/identity, orphan the poller's
in-memory tracking, and drop scrollback. Instead the feature uses tmux's built-in
`respawn-pane -k`, which kills only the **process running in the pane** and
re-execs a new command *in the same pane*. The session, window, pane, and name
all survive; the poller keeps tracking the same `session_id`; scrollback is
preserved. So restart replaces a *process*, never a *session* — it is not a second
way to kill a session, and invariant #1 holds unchanged. (This also mirrors how
the wrappers' `remain-on-exit on` already leaves an inspectable **dead pane** when
an agent exits; restart is the natural "bring that pane back to life" companion to
the Terminate button.)

**Why resume is agent-aware.** A bare `respawn-pane` reruns the pane's *original*
command, which would start the agent **fresh, not resumed**. To resume the
conversation the backend must supply the agent's own resume invocation
(Claude → `claude --continue`). That knowledge is agent-specific, so it lives in a
single mapping (`_RESUME_COMMANDS` in `session_manager.py`), not in the endpoint —
keeping the endpoint agent-neutral and making new agents a one-line addition.
Agents with no known resume command are rejected with **400** rather than guessed
at. Only Claude is wired up initially; Codex is deliberately omitted until its
resume flow can be verified on a machine that has it.

**Observer semantics are preserved.** Like Terminate (DELETE), restart is an
**explicit, user-initiated** control action: it is never triggered by the
detector, the analyzer, or the notifier, and it never injects input into the
agent. It is not part of the LLM/notification observer chain at all — it is
operator tooling. The mobile UI therefore confirms before firing (the running
process is stopped, so any in-flight turn is lost) and exposes it only as a
deliberate tap: a small **↻** control beside Pause on a live session, and a
**Restart & resume** button in the dead-pane banner.

**Operational assumption.** `respawn-pane` runs the resume command through the
tmux server's shell, so the agent binary must be resolvable on that server's
`PATH`. In practice it is, because the `-pager` wrapper launched the session from
a shell where the binary was on `PATH`. An agent reachable only by absolute path
(not on `PATH`) is the known edge case where a respawn would fail to start.

---

## 7. tmux Integration

Create a dedicated Python module that encapsulates all tmux interaction. Do not scatter shell calls throughout the application.

```python
class TmuxClient:
    def list_sessions(self): ...
    def list_panes(self): ...
    def capture(self, target, history_lines=200): ...
    def send_text(self, target, text): ...
    def send_key(self, target, key): ...
    def session_exists(self, name): ...
```

Use subprocess without `shell=True` wherever possible. Commands will include equivalents of:

```
tmux list-sessions
tmux list-panes -a -F '#{session_name}|#{window_index}|#{pane_index}|#{pane_pid}|#{pane_current_command}|#{pane_current_path}'
tmux capture-pane -p -S -200 -t TARGET
tmux send-keys -t TARGET -l -- TEXT
tmux send-keys -t TARGET Enter
```

Special keys (`Enter`, `Escape`, `C-c`, `C-d`, `Up`, `Down`, `Tab`) must use an allowlisted key-sending API. Do not concatenate untrusted strings into tmux shell commands.

---

## 8. Agent Session Model

Introduce a domain object called `AgentSession`.

```python
@dataclass
class AgentSession:
    id: str
    agent_type: str
    tmux_session: str
    tmux_window: str
    tmux_pane: str

    cwd: str | None
    repo_name: str | None

    status: str

    last_activity_at: datetime | None
    last_output: str | None

    summary: str | None
    interaction: "Interaction | None"
```

`agent_type`: `codex`, `claude`, `shell`, `unknown`.
`status`: `working`, `waiting`, `idle`, `exited`, `error`, `unknown`.

---

## 9. Interaction Model

```python
@dataclass
class Interaction:
    type: str
    prompt: str | None
    summary: str | None
    choices: list["Choice"]
    detected_at: datetime
    confidence: float

@dataclass
class Choice:
    input: str
    label: str
```

`type`: `multiple_choice`, `yes_no`, `free_text`, `keypress`, `unknown`.

Example:

```json
{
  "type": "multiple_choice",
  "summary": "Codex finished the implementation and wants to run the integration tests.",
  "prompt": "Would you like me to run the tests?",
  "choices": [
    { "input": "1", "label": "Run tests" },
    { "input": "2", "label": "Continue without running tests" }
  ],
  "confidence": 0.94
}
```

---

## 10. Backend

Use FastAPI.

```
agent-pager/
├── backend/
│   ├── app/
│   │   ├── main.py
│   │   ├── config.py
│   │   ├── models.py
│   │   ├── api/
│   │   │   ├── sessions.py
│   │   │   └── websocket.py
│   │   ├── services/
│   │   │   ├── tmux.py
│   │   │   ├── session_manager.py
│   │   │   ├── detector.py
│   │   │   └── analyzer.py
│   │   └── security/
│   │       └── auth.py
│   └── tests/
│
├── frontend/
│
├── scripts/
│   ├── codex-wrapper
│   └── claude-wrapper
│
├── README.md
└── pyproject.toml
```

---

## 11. REST API

**List sessions** — `GET /api/sessions`

```json
[
  {
    "id": "codex-my-api-a13f92",
    "agent_type": "codex",
    "repo_name": "my-api",
    "cwd": "/Users/example/src/my-api",
    "status": "waiting",
    "summary": "Codex wants permission to run the integration tests.",
    "last_activity_at": "2026-08-26T20:20:00+09:00"
  }
]
```

**Get session** — `GET /api/sessions/{id}` — return metadata, status, interaction, recent terminal content.

**Send text** — `POST /api/sessions/{id}/input`

```json
{ "text": "1", "submit": true }
```

**Send key** — `POST /api/sessions/{id}/key`

```json
{ "key": "Escape" }
```

Allow only supported keys.

**Restart & resume** — `POST /api/sessions/{id}/restart` — restart the agent in
place and resume its conversation. Kills the pane's *process* and re-execs the
agent in the **same** tmux session/pane (`tmux respawn-pane -k`) with an
agent-aware resume command (Claude → `claude --continue`) so a freshly-updated
binary is picked up with history intact. Explicit and user-initiated (like
terminate); it does not kill the session and never sends input. Agents without a
known resume command return 400.

**Attention queue** — `GET /api/attention` — return only sessions currently classified as requiring user input. The primary mobile UX should revolve around an inbox rather than a list of terminals.

---

## 12. WebSockets

Provide `WS /ws` or session-specific endpoints such as `WS /ws/sessions/{id}`.

Events:

```json
{ "type": "session.status_changed", "session_id": "codex-my-api-a13f92", "status": "waiting" }
```

```json
{ "type": "session.output", "session_id": "codex-my-api-a13f92", "output": "..." }
```

```json
{
  "type": "session.interaction",
  "session_id": "codex-my-api-a13f92",
  "interaction": {
    "type": "yes_no",
    "summary": "Codex wants to run pytest.",
    "choices": [
      { "input": "y", "label": "Run tests" },
      { "input": "n", "label": "Don't run tests" }
    ]
  }
}
```

Do not make WebSockets mandatory for basic operation. The REST API should remain usable independently.

---

## 13. Frontend / PWA

Build a mobile-first responsive PWA. The intended primary device is an iPhone.

**Main View: Needs Attention** — the most important screen. Large buttons for one-handed phone use.

**Sessions View** — sorted: 1. waiting, 2. error, 3. working, 4. idle.

**Session Detail** — agent, project, status, summary, detected choices, recent terminal output, text input, quick-key toolbar (`[1] [2] [3] [y] [n] [Enter] [Esc]`). The user should be able to submit arbitrary text.

---

## 14. Terminal Rendering

Do not make full terminal emulation a blocker for MVP. Version 1 can simply show sanitized recent terminal output in a monospace scrolling region. Later, add xterm.js. The backend architecture should not depend on xterm.js.

---

## 15. ANSI Handling

Implement normalization that:

- strips or safely renders ANSI escape sequences
- preserves useful indentation
- preserves line breaks
- prevents terminal escape sequences from affecting the web application
- HTML-escapes user-controlled content

The raw and normalized forms may both be retained internally if useful. Never render arbitrary terminal output as unsanitized HTML.

---

## 16. Session State Detection

### Stage 1: Heuristics

Deterministic rules for obvious situations. Look for patterns such as `Do you want to proceed?`, `Continue?`, `Yes / No`, numbered lists, `Press Enter`, and recognizable Codex/Claude prompt patterns.

```python
class InteractionDetector:
    def detect(self, text: str, agent_type: str) -> Interaction | None:
        ...
```

Avoid a huge hard-coded conditional block. Use separate detector rules or patterns.

### Stage 2: Local LLM

If deterministic detection is uncertain, optionally pass the recent terminal buffer to a local model. The local model must not execute commands. It should return structured JSON.

Prompt concept:

```
You observe a terminal containing an interactive coding agent.
Determine whether the coding agent is currently waiting for human input.
If it is waiting:
1. Briefly summarize what the agent has done.
2. Identify the question being asked.
3. Extract visible choices exactly when possible.
4. Determine the input required to select each choice.
Do not invent choices. Do not answer the question yourself. Do not execute anything.
Return JSON matching the supplied schema.
```

Require structured output. Validate the response before displaying it as actionable choices.

---

## 17. Local Model Support

Initially support an OpenAI-compatible local endpoint.

```yaml
llm:
  enabled: true
  base_url: http://127.0.0.1:11434/v1
  model: qwen3.8:27b
```

Do not tightly couple to Ollama.

```python
class LocalAnalyzer:
    async def analyze(self, terminal_text: str, agent_type: str) -> AnalysisResult:
        ...
```

Allows future adapters for Ollama, LM Studio, llama.cpp, MLX, other OpenAI-compatible endpoints.

---

## 18. Analysis Scheduling

Use a debounce / quiet-period strategy.

```
terminal output → 750 ms quiet → heuristic detector
    → confident result → update state
    → uncertain → local LLM
```

Make the quiet period configurable (`detection.quiet_period_ms: 750`). Avoid re-analyzing identical content — hash the relevant terminal excerpt and reuse results.

---

## 19. Terminal Output Collection

For MVP, periodic capture is acceptable (`tmux capture-pane -p -S -200` every 1–2 seconds). Encapsulate collection behind an interface so it can later be replaced by a more event-driven mechanism (`tmux pipe-pane`). A reliable polling MVP is preferable to a complicated streaming architecture.

---

## 20. Attention State

The most important state transition is `WORKING → WAITING`. When it occurs:

1. record the interaction
2. update the API
3. broadcast through WebSocket
4. eventually send a push notification

Avoid repeatedly notifying for the same prompt. Track an interaction fingerprint: `hash(session_id + normalized_prompt + choice_inputs)`. Only notify again when the interaction meaningfully changes.

---

## 21. Notifications

Push notifications are a stretch goal, not MVP-critical. Design so this can be added later. The PWA should open directly to the relevant session. Do not block initial development on iOS push-notification limitations.

---

## 22. Safety Around Input

- **Arbitrary text:** allow explicit user-entered text.
- **Generated choices:** a local-model-generated button must map to a specific deterministic terminal input. The backend sends only e.g. `1 + Enter`. It must not send model-generated shell commands.
- **Special keys:** only an allowlist (`Enter`, `Escape`, `Tab`, `Up`, `Down`, `Left`, `Right`, `C-c`, `C-d`). Do not expose an API that accepts arbitrary tmux key syntax without validation.

---

## 23. Audit Trail

Record user interactions. At minimum: `timestamp`, `session_id`, `action_type`, `input`, `source`.

```json
{
  "timestamp": "2026-08-26T20:35:02+09:00",
  "session_id": "codex-my-api-a13f92",
  "action_type": "choice",
  "input": "1",
  "source": "mobile"
}
```

Do not persist full terminal histories indefinitely by default. Make retention configurable.

---

## 24. Configuration

```yaml
server:
  host: 127.0.0.1
  port: 8787

auth:
  enabled: true

tmux:
  session_prefixes:
    - codex-
    - claude-

detection:
  poll_interval_ms: 1000
  quiet_period_ms: 750
  capture_lines: 150

llm:
  enabled: false
  base_url: http://127.0.0.1:11434/v1
  model: qwen3.8:27b

logging:
  level: INFO
```

Environment variables should be able to override sensitive values.

---

## 25. MVP Phases

### Phase 1: tmux foundation

Codex wrapper, Claude wrapper, automatic persistent sessions, tmux session discovery, capture terminal output, send text, send common keys.

Acceptance: open Ghostty → cd into repo → run codex → detach → verify Codex continues → reattach → verify same session → programmatically capture output → programmatically send `1` + Enter → verify Codex receives it.

### Phase 2: Web backend

FastAPI, authentication, session inventory, recent output endpoint, input endpoint, keypress endpoint, attention endpoint.

Acceptance: `GET /api/sessions` returns running Codex session; `POST` input `1` causes `1` and Enter to appear in Codex terminal.

### Phase 3: PWA

Mobile UI: Needs Attention, Sessions, Session Detail, terminal excerpt, arbitrary text input, quick buttons, responsive iPhone layout.

Acceptance: from Safari on iPhone — open, select Codex session, read terminal, tap 1, see Codex continue, close Safari, reopen later, reconnect to same session.

### Phase 4: Heuristic detection

Working/waiting state detection, common Codex prompts, common Claude prompts, multiple-choice extraction when deterministic, attention queue.

### Phase 5: Local model

Configurable local LLM, terminal summarization, waiting-state classification, choice extraction, structured-output validation, caching/debounce.

---

## 26. Testing

**Unit tests:** session-name sanitization, path hashing, tmux output parsing, ANSI normalization, interaction detectors, choice extraction, API validation, key allowlisting, duplicate interaction fingerprinting.

**Integration tests:** if tmux installed, run against a dedicated socket (`tmux -L agent-pager-test ...`) — create session, send input, capture input, kill session. Do not interfere with the user's normal tmux sessions.

**Mock LLM tests:** do not require an actual local model; mock structured LLM responses.

---

## 27. Logging and Observability

Structured logs for: session discovered/disappeared, status changed, interaction detected/cleared, input sent, LLM analysis started/completed/failed, authentication failed.

Do not log secrets. Be cautious about logging terminal contents. Default logging should log metadata, not entire captured terminal buffers.

---

## 28. Failure Handling

Degrade gracefully. LLM unavailable → raw terminal control continues. Heuristic fails → show terminal output. WebSocket disconnects → reconnect automatically. PWA disconnects → agents continue. Agent Pager crashes → tmux sessions continue.

**Most important invariant:** Agent Pager must never become required for the underlying coding-agent session to survive.

---

## 29. UX Principles

The product metaphor is an **inbox for coding agents**. Optimize for glancing, approving, selecting, redirecting, returning later — not prolonged terminal interaction. The raw terminal remains available as an escape hatch.

---

## 30. Future Ideas

Git context; agent activity summary; multiple agents per project; new session launch from phone (with confirmation); voice responses (transcription → ordinary text input, not autonomous execution); local semantic summaries; unified agent inbox (Codex, Claude, Gemini CLI, Aider, shell scripts, test suites, deployment tools).

---

## 31. Suggested Technology Stack

**Backend:** Python 3.12+, FastAPI, Pydantic, uvicorn, asyncio, httpx. Managed with [uv](https://docs.astral.sh/uv/) (`uv sync` / `uv run`), deps pinned in `uv.lock`.
**Frontend:** React, TypeScript, Vite, PWA support. Keep dependencies modest. React state + WebSocket events is sufficient for MVP. Later: xterm.js.

> As built: the frontend shipped as framework-free, no-build vanilla ES-module JavaScript rather than React/TS/Vite (see README "Development notes").

---

## 32. Development Constraints

Prefer small modules, typed Python, typed TypeScript, explicit interfaces, readable code, tests for nontrivial parsing, safe subprocess invocation, minimal dependencies.

Avoid unnecessary abstraction, microservices, databases unless needed, Kubernetes, Docker as a requirement, complex message queues, premature event sourcing. SQLite may eventually be useful; MVP should not require a database. In-memory state plus lightweight JSON persistence is acceptable initially.

---

## 33. README Requirements

Explain what Agent Pager is; architecture (`Ghostty → tmux ← Agent Pager`); installation (Python setup, frontend setup, tmux prerequisite, starting backend, installing wrappers, configuring auth); usage; security (no public exposure by default, AI credentials stay on workstation, Agent Pager requires auth, users responsible for employer/network policy).

---

## 34. Initial Deliverable

Implement incrementally, Phase 1 and Phase 2 before UI polish or LLM. First useful milestone: from another browser, see all managed Codex/Claude tmux sessions, read most recent terminal output, and safely send text or common keystrokes back.

---

## 35. Definition of Done for MVP

1. User opens Ghostty.
2. User runs `cd ~/src/my-project && codex`.
3. Persistent tmux session created automatically.
4. User begins a Codex task normally.
5. User leaves the workstation.
6. Codex reaches a prompt requiring human input.
7. User opens Agent Pager on iPhone.
8. Agent Pager shows `Codex · my-project / Waiting for input`.
9. User opens the session and sees recent terminal output.
10. User taps `[1]` or types a response.
11. Agent Pager sends the exact input to the running tmux pane.
12. Codex continues working.
13. Same activity visible in Ghostty on return.
14. No OpenAI/Anthropic credentials on the phone.
15. Disconnecting the phone does not affect the session.
16. Stopping Agent Pager does not affect the session.

---

## 36. Stretch Definition of Done

Step 8 instead shows a summary plus `[ Run tests ]`, `[ Skip tests ]`, `[ View terminal ]`. Summary and buttons may be deterministic or local-model produced. The local model must never independently select or submit a response. The human remains the final decision-maker.
