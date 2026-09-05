"""Domain models and API schemas.

The rest of the application thinks in terms of `AgentSession` and `Interaction`,
never raw tmux panes.
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum

from pydantic import BaseModel, Field


class AgentType(str, Enum):
    codex = "codex"
    claude = "claude"
    shell = "shell"
    unknown = "unknown"


class SessionStatus(str, Enum):
    working = "working"
    waiting = "waiting"
    idle = "idle"
    exited = "exited"
    error = "error"
    unknown = "unknown"


class InteractionType(str, Enum):
    multiple_choice = "multiple_choice"
    yes_no = "yes_no"
    free_text = "free_text"
    keypress = "keypress"
    unknown = "unknown"


class Choice(BaseModel):
    input: str  # the exact, deterministic terminal input that selects this choice
    label: str


class Interaction(BaseModel):
    type: InteractionType = InteractionType.unknown
    prompt: str | None = None
    summary: str | None = None
    choices: list[Choice] = Field(default_factory=list)
    detected_at: datetime | None = None
    confidence: float = 0.0
    source: str = "heuristic"  # "heuristic" | "llm"
    # True for a menu driven by ↑/↓ navigation + Enter (e.g. Claude Code's
    # AskUserQuestion), as opposed to one where typing the option number selects
    # it. The phone hides choice buttons and switches to the arrow keypad for these.
    arrow_navigable: bool = False

    def fingerprint(self, session_id: str) -> str:
        """Stable identity for an interaction, used to avoid duplicate alerts."""
        from .services.detector import interaction_fingerprint

        return interaction_fingerprint(session_id, self.prompt, [c.input for c in self.choices])


class PaneInfo(BaseModel):
    """A parsed tmux pane row. Internal to the tmux/session layers."""

    session_name: str
    window_index: str
    pane_index: str
    pane_pid: str
    pane_current_command: str
    pane_current_path: str
    pane_dead: bool = False  # the pane's process has exited (remain-on-exit keeps it)

    @property
    def target(self) -> str:
        return f"{self.session_name}:{self.window_index}.{self.pane_index}"


class AgentSession(BaseModel):
    id: str
    agent_type: AgentType = AgentType.unknown
    tmux_session: str
    tmux_window: str
    tmux_pane: str

    cwd: str | None = None
    repo_name: str | None = None

    status: SessionStatus = SessionStatus.unknown
    pane_dead: bool = False  # the agent process exited; the pane lingers, killable

    last_activity_at: datetime | None = None
    last_output: str | None = None
    last_output_html: str | None = None  # colorized display copy of last_output

    summary: str | None = None
    interaction: Interaction | None = None

    @property
    def target(self) -> str:
        return f"{self.tmux_session}:{self.tmux_window}.{self.tmux_pane}"


class SessionSummary(BaseModel):
    """Lightweight shape returned by the list endpoint."""

    id: str
    agent_type: AgentType
    repo_name: str | None
    cwd: str | None
    status: SessionStatus
    summary: str | None
    pane_dead: bool = False
    last_activity_at: datetime | None

    @classmethod
    def from_session(cls, s: AgentSession) -> "SessionSummary":
        return cls(
            id=s.id,
            agent_type=s.agent_type,
            repo_name=s.repo_name,
            cwd=s.cwd,
            status=s.status,
            summary=s.summary,
            pane_dead=s.pane_dead,
            last_activity_at=s.last_activity_at,
        )


class AttentionItem(BaseModel):
    """A session that needs input, including its interaction (but not the full
    terminal buffer) so the mobile inbox can render buttons directly."""

    id: str
    agent_type: AgentType
    repo_name: str | None
    status: SessionStatus
    summary: str | None
    interaction: Interaction | None
    last_activity_at: datetime | None

    @classmethod
    def from_session(cls, s: AgentSession) -> "AttentionItem":
        return cls(
            id=s.id,
            agent_type=s.agent_type,
            repo_name=s.repo_name,
            status=s.status,
            summary=s.summary,
            interaction=s.interaction,
            last_activity_at=s.last_activity_at,
        )


class SessionDetail(BaseModel):
    """Full shape returned by the detail endpoint."""

    id: str
    agent_type: AgentType
    repo_name: str | None
    cwd: str | None
    status: SessionStatus
    summary: str | None
    interaction: Interaction | None
    pane_dead: bool = False
    last_activity_at: datetime | None
    terminal: str | None  # normalized recent terminal output
    terminal_html: str | None  # colorized (safe) HTML copy of `terminal`

    @classmethod
    def from_session(cls, s: AgentSession) -> "SessionDetail":
        from .services.ansi import strip_input_box, strip_menu_chrome

        return cls(
            id=s.id,
            agent_type=s.agent_type,
            repo_name=s.repo_name,
            cwd=s.cwd,
            status=s.status,
            summary=s.summary,
            interaction=s.interaction,
            pane_dead=s.pane_dead,
            last_activity_at=s.last_activity_at,
            terminal=strip_menu_chrome(strip_input_box(s.last_output)) if s.last_output else None,
            terminal_html=s.last_output_html,
        )


# ---- API request bodies -------------------------------------------------

class InputRequest(BaseModel):
    text: str
    submit: bool = True  # if true, press Enter after sending the text


class KeyRequest(BaseModel):
    key: str


class TurnCompleteRequest(BaseModel):
    """An agent-agnostic 'a turn finished' signal, fed by any completion hook.

    `session` is the tmux session name (== the pager's session id); it may also
    be supplied via the `X-Agent-Pager-Tmux-Session` header. `message` is an
    optional human-readable summary shown in the page.
    """

    session: str | None = None
    message: str | None = None


class LabelRequest(BaseModel):
    """Score for one captured notification (the labeler tool).

    `should_notify=None` clears the label; True = should have paged,
    False = false alarm.
    """

    id: str
    should_notify: bool | None = None
    note: str = ""
