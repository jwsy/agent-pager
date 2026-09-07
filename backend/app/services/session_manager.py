"""The core orchestrator.

Discovers managed tmux sessions, captures their output on a poll interval,
runs debounced detection (heuristics, then optional LLM), tracks status
transitions, and pushes events onto the EventBus. It also exposes the input
methods the API calls.

Terminal captures are done in a worker thread so the event loop is never
blocked by subprocess calls.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone

from ..config import Config
from ..events import EventBus
from ..audit import AuditLog
from ..models import AgentSession, AgentType, Interaction, SessionStatus
from ..naming import parse_session_name
from .analyzer import LocalAnalyzer
from .ansi import ansi_to_html, normalize_terminal, strip_input_box, strip_menu_chrome
from .detector import InteractionDetector, interaction_fingerprint
from .keys import canonical_key
from .notifier import NtfyNotifier
from .notify_log import NotificationLog
from .tmux import TmuxClient

log = logging.getLogger("agent_pager.sessions")

_ERROR_RE = re.compile(
    r"Traceback \(most recent call last\)|^panic:|fatal error:|Segmentation fault",
    re.M,
)

# Agent-aware resume commands for the explicit restart action. Restarting re-execs
# the agent in the same tmux pane so a freshly-updated binary is picked up with the
# conversation intact. The command is run via the tmux server's shell, so the bare
# binary name must be on its PATH (it is, since the wrapper launched from that PATH).
# Only agents with a first-class resume flag we can drive appear here; others are
# rejected (see restart_session). Keep this agent-neutral — agent specifics live
# here, not in the endpoint. Codex is intentionally omitted until verified.
_RESUME_COMMANDS: dict[AgentType, str] = {
    AgentType.claude: "claude --continue",
}


class UnsupportedRestartError(RuntimeError):
    """No known resume command for this agent type."""


def _hash(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def _now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class _Track:
    """Per-session runtime bookkeeping not exposed in the API model."""

    last_hash: str = ""
    last_change_at: float = field(default_factory=time.monotonic)
    analyzed_hash: str = ""
    alerted_fingerprint: str = ""
    detection_pending: bool = False
    # Content hash we last sent a "turn complete" (idle) notification for, so a
    # session that simply sits idle is paged once per finished turn, not every
    # poll. Seeded on first capture so content already on screen at startup does
    # not page.
    notified_idle_hash: str = ""
    # True once we've paged a suggestion/interaction for the current stop and the
    # user hasn't responded yet. While set, the generic "turn complete" idle page
    # is suppressed — the interaction page already told them the agent needs input.
    # Reset when the user sends input (a new turn can then page turn-complete).
    interaction_alerted: bool = False
    # Last value written to the tmux `@ap_alert` option (drives the 🔔 in the
    # host terminal's tab title). None = never written; avoids redundant writes.
    alert_flag: bool | None = None


class SessionManager:
    def __init__(
        self,
        cfg: Config,
        tmux: TmuxClient,
        events: EventBus,
        audit: AuditLog,
        detector: InteractionDetector | None = None,
        analyzer: LocalAnalyzer | None = None,
        notifier: NtfyNotifier | None = None,
        notify_log: NotificationLog | None = None,
    ) -> None:
        self._cfg = cfg
        self._tmux = tmux
        self._events = events
        self._audit = audit
        self._detector = detector or InteractionDetector()
        self._analyzer = analyzer or LocalAnalyzer(cfg.llm)
        self._notifier = notifier or NtfyNotifier(cfg.ntfy)
        self._notify_log = notify_log or NotificationLog(cfg.logging.notification_log)
        self._sessions: dict[str, AgentSession] = {}
        self._track: dict[str, _Track] = {}
        self._task: asyncio.Task | None = None
        self._notify_tasks: set[asyncio.Task] = set()
        self._running = False

    # -- lifecycle ---------------------------------------------------------

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._poll_loop(), name="session-poller")
        log.info("session manager started")

    async def stop(self) -> None:
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        log.info("session manager stopped")

    # -- read access -------------------------------------------------------

    def list_sessions(self) -> list[AgentSession]:
        order = {
            SessionStatus.waiting: 0,
            SessionStatus.error: 1,
            SessionStatus.working: 2,
            SessionStatus.idle: 3,
            SessionStatus.exited: 4,
            SessionStatus.unknown: 5,
        }
        return sorted(self._sessions.values(), key=lambda s: order.get(s.status, 9))

    def get_session(self, session_id: str) -> AgentSession | None:
        return self._sessions.get(session_id)

    def attention(self) -> list[AgentSession]:
        return [s for s in self.list_sessions() if s.status == SessionStatus.waiting]

    # -- input actions (called by the API) ---------------------------------

    async def send_input(self, session_id: str, text: str, submit: bool, source: str) -> None:
        session = self._require(session_id)
        target = session.target
        await asyncio.to_thread(self._tmux.send_text, target, text)
        if submit:
            await asyncio.to_thread(self._tmux.send_key, target, "Enter")
        self._audit.record(session_id, "text", text, source)
        log.info("input sent to %s (submit=%s) via %s", session_id, submit, source)
        self._clear_interaction_optimistically(session)

    async def send_key(self, session_id: str, key: str, source: str) -> None:
        session = self._require(session_id)
        canonical = canonical_key(key)  # validate before doing anything
        await asyncio.to_thread(self._tmux.send_key, session.target, canonical)
        self._audit.record(session_id, "key", canonical, source)
        log.info("key %s sent to %s via %s", canonical, session_id, source)
        self._clear_interaction_optimistically(session)

    async def kill_session(self, session_id: str, source: str) -> None:
        """Terminate the tmux session (e.g. to clear a dead pane).

        Explicit, user-initiated cleanup — never automatic. tmux remains the
        source of truth: we ask tmux to kill the session, then drop our
        in-memory state and publish removal so clients update immediately.
        """
        session = self._require(session_id)
        await asyncio.to_thread(self._tmux.kill_session, session.tmux_session)
        self._audit.record(session_id, "kill", session.tmux_session, source)
        log.info("session %s killed via %s", session_id, source)
        await self._mark_exited(session_id)

    async def restart_session(self, session_id: str, source: str) -> None:
        """Restart the agent in place, resuming its conversation.

        Explicit, user-initiated (like `kill_session`): kills the process in the
        pane and reruns the agent's resume command in the SAME tmux session/pane
        via `respawn-pane`, so the session survives and a freshly-updated binary
        is picked up with history intact. Observer semantics hold — this is a
        deliberate control action, never LLM/notifier driven, and it never sends
        input into the agent.
        """
        session = self._require(session_id)
        command = _RESUME_COMMANDS.get(session.agent_type)
        if command is None:
            raise UnsupportedRestartError(
                f"restart/resume is not supported for agent type '{session.agent_type.value}'"
            )
        await asyncio.to_thread(
            self._tmux.respawn_pane, session.target, command, session.cwd
        )
        self._audit.record(session_id, "restart", command, source)
        log.info("session %s restarted (%s) via %s", session_id, command, source)
        # The pane is live again. Clear the dead flag and reset per-session
        # bookkeeping so the next poll re-captures from scratch: last_hash="" makes
        # the next capture a "first capture", which seeds the idle-dedup and so
        # won't spuriously page for whatever the resumed agent first prints.
        session.pane_dead = False
        track = self._track.get(session_id)
        if track is not None:
            track.last_hash = ""
            track.analyzed_hash = ""
            track.alerted_fingerprint = ""
            track.interaction_alerted = False
        session.interaction = None
        await self._set_status(session, SessionStatus.working)

    async def notify_turn_complete(
        self, session_id: str, message: str | None, source: str
    ) -> None:
        """Fire a turn-complete page from an external, event-driven signal.

        Agent-agnostic: any completion hook (a Claude `Stop` hook, a Codex
        equivalent, a Makefile target, cron — anything that can run a command)
        POSTs here via `scripts/agent-pager-notify`. Because the agent told us
        the turn is over, this is authoritative — it bypasses the heuristic
        gates in `_enter_idle` (agent type, idle timer) and fires directly. We
        seed the idle-dedup so the poll loop doesn't also page for the same
        screen. Best-effort, like every other notification path.
        """
        session = self._require(session_id)
        if message:
            session.summary = message
        await self._set_status(session, SessionStatus.idle)
        track = self._track.get(session_id)
        if track is not None:
            track.notified_idle_hash = track.last_hash  # suppress the heuristic
            track.interaction_alerted = False
        self._audit.record(session_id, "turn_complete", message or "", source)
        self._notify_idle(session)

    def _require(self, session_id: str) -> AgentSession:
        session = self._sessions.get(session_id)
        if session is None:
            raise KeyError(session_id)
        return session

    def _clear_interaction_optimistically(self, session: AgentSession) -> None:
        """After we send input, assume the prompt is answered until proven otherwise.

        We deliberately keep `alerted_fingerprint` so that if the *same* prompt is
        still on screen we don't re-notify (spec §20). Re-detection still runs
        when the terminal content actually changes.
        """
        if session.status == SessionStatus.waiting:
            session.interaction = None
            session.status = SessionStatus.working
            session.last_activity_at = _now()
            track = self._track.get(session.id)
            if track:
                track.detection_pending = True
                # User engaged: a future finished turn may page turn-complete again.
                track.interaction_alerted = False

    # -- poll loop ---------------------------------------------------------

    async def _poll_loop(self) -> None:
        interval = self._cfg.detection.poll_interval_ms / 1000.0
        while self._running:
            try:
                await self._poll_once()
            except Exception:  # keep the loop alive no matter what
                log.exception("poll cycle failed")
            await asyncio.sleep(interval)

    async def _poll_once(self) -> None:
        if not self._tmux.available():
            return
        panes = await asyncio.to_thread(self._tmux.list_panes)
        prefixes = tuple(self._cfg.tmux.session_prefixes)

        # Pick one representative pane per managed session.
        reps: dict[str, object] = {}
        for pane in panes:
            if not pane.session_name.startswith(prefixes):
                continue
            key = (pane.window_index, pane.pane_index)
            existing = reps.get(pane.session_name)
            if existing is None or key < (existing.window_index, existing.pane_index):
                reps[pane.session_name] = pane

        seen: set[str] = set()
        for name, pane in reps.items():
            seen.add(name)
            await self._ingest_pane(name, pane)

        # Sessions that disappeared.
        for sid in list(self._sessions):
            if sid not in seen:
                await self._mark_exited(sid)

    async def _ingest_pane(self, name: str, pane) -> None:
        session = self._sessions.get(name)
        if session is None:
            agent_type, repo = parse_session_name(name)
            if agent_type == AgentType.unknown:
                agent_type = self._infer_agent(pane.pane_current_command)
            session = AgentSession(
                id=name,
                agent_type=agent_type,
                tmux_session=name,
                tmux_window=pane.window_index,
                tmux_pane=pane.pane_index,
                cwd=pane.pane_current_path,
                repo_name=repo or _basename(pane.pane_current_path),
                status=SessionStatus.working,
            )
            self._sessions[name] = session
            self._track[name] = _Track()
            log.info("session discovered: %s (%s)", name, session.agent_type.value)
            await self._events.publish(
                {"type": "session.discovered", "session_id": name, "session": _summary(session)}
            )
        else:
            session.tmux_window = pane.window_index
            session.tmux_pane = pane.pane_index
            session.cwd = pane.pane_current_path

        session.pane_dead = bool(getattr(pane, "pane_dead", False))
        await self._capture_and_detect(session)
        await self._sync_alert(session)

    async def _sync_alert(self, session: AgentSession) -> None:
        """Mirror waiting-status into the tmux `@ap_alert` option (title 🔔).

        Best-effort and idempotent: writes only on change, and any tmux error is
        swallowed so title decoration can never disturb the poll loop.
        """
        track = self._track.get(session.id)
        if track is None:
            return
        desired = session.status == SessionStatus.waiting
        if track.alert_flag == desired:
            return
        try:
            await asyncio.to_thread(
                self._tmux.set_option, session.target, "@ap_alert", "1" if desired else "0"
            )
            track.alert_flag = desired
        except Exception as exc:  # never let a title write break polling
            log.debug("failed to set @ap_alert for %s: %s", session.id, exc)

    async def _capture_and_detect(self, session: AgentSession) -> None:
        track = self._track[session.id]
        try:
            raw = await asyncio.to_thread(
                self._tmux.capture, session.target, self._cfg.detection.capture_lines
            )
        except Exception as exc:
            log.debug("capture failed for %s: %s", session.id, exc)
            return

        text = normalize_terminal(raw)
        h = _hash(text)

        if h != track.last_hash:
            first_capture = track.last_hash == ""
            if first_capture:
                # Whatever is already on screen when we first see a session is
                # not a turn that finished on our watch — don't page for it.
                track.notified_idle_hash = h
            track.last_hash = h
            track.last_change_at = time.monotonic()
            track.detection_pending = True
            # Display copies drop the trailing input-composer box and any stray
            # menu/decision chrome (rule lines + "❯" pointer); detection below
            # still uses the full `text`.
            display_raw = strip_menu_chrome(strip_input_box(raw))
            html_out = ansi_to_html(display_raw)
            display_text = normalize_terminal(display_raw)
            session.last_output = text
            session.last_output_html = html_out
            session.last_activity_at = _now()
            if session.status == SessionStatus.waiting:
                # Output changed while we thought the agent was waiting. Detection
                # is debounced (it won't re-run until the screen is stable), so a
                # streaming/"churning" agent would otherwise stay stuck showing
                # stale choices. Do a cheap heuristic re-check now: if the prompt
                # is still on screen (e.g. the user is navigating a menu, which
                # moves the pointer) stay waiting; if it's gone (the agent resumed
                # and is producing output) clear the interaction and go working.
                # alerted_fingerprint is left intact so a menu that merely redraws
                # to the same prompt doesn't re-page.
                if self._detector.detect(text, session.agent_type.value) is None:
                    session.interaction = None
                    await self._set_status(session, SessionStatus.working)
            elif session.status in (SessionStatus.idle, SessionStatus.unknown, SessionStatus.exited):
                await self._set_status(session, SessionStatus.working)
            await self._events.publish(
                {
                    "type": "session.output",
                    "session_id": session.id,
                    "output": display_text,
                    "output_html": html_out,
                    "pane_dead": session.pane_dead,
                }
            )
            return

        # Output is stable. Debounce: only analyze after the quiet period.
        quiet = self._cfg.detection.quiet_period_ms / 1000.0
        idle_after = self._cfg.detection.idle_after_ms / 1000.0
        stable_for = time.monotonic() - track.last_change_at

        if track.detection_pending and stable_for >= quiet:
            track.detection_pending = False
            await self._run_detection(session)
        elif (
            session.status == SessionStatus.working
            and session.interaction is None
            and stable_for >= idle_after
        ):
            await self._enter_idle(session)

    async def _run_detection(self, session: AgentSession) -> None:
        text = session.last_output or ""
        track = self._track[session.id]

        h = _hash(text)
        if track.analyzed_hash == h:
            return  # already analyzed this exact content
        track.analyzed_hash = h

        interaction: Interaction | None = None
        summary: str | None = None

        heuristic = self._detector.detect(text, session.agent_type.value)
        if heuristic and heuristic.type.value != "unknown" and heuristic.confidence >= 0.75:
            interaction = heuristic
        elif self._analyzer.enabled:
            log.info("LLM analysis started for %s", session.id)
            result = await self._analyzer.analyze(text, session.agent_type.value)
            if result is not None:
                log.info("LLM analysis completed for %s (waiting=%s)", session.id, result.waiting)
                summary = result.summary
                if result.waiting:
                    interaction = result.interaction
            else:
                log.info("LLM analysis unavailable for %s; using heuristic", session.id)
                if heuristic and heuristic.type.value != "unknown":
                    interaction = heuristic
        elif heuristic and heuristic.type.value != "unknown":
            interaction = heuristic

        if interaction is not None:
            await self._enter_waiting(session, interaction, summary)
        elif _ERROR_RE.search(text):
            if session.status != SessionStatus.error:
                await self._set_status(session, SessionStatus.error)
        else:
            if session.status == SessionStatus.waiting:
                await self._exit_waiting(session)
            if summary:
                session.summary = summary

    # -- status transitions ------------------------------------------------

    async def _enter_waiting(
        self, session: AgentSession, interaction: Interaction, summary: str | None
    ) -> None:
        session.interaction = interaction
        if summary:
            session.summary = summary
        elif interaction.summary:
            session.summary = interaction.summary
        elif interaction.prompt:
            session.summary = interaction.prompt

        was_waiting = session.status == SessionStatus.waiting
        session.status = SessionStatus.waiting

        track = self._track[session.id]
        fp = interaction_fingerprint(
            session.id, interaction.prompt, [c.input for c in interaction.choices]
        )
        new_interaction = fp != track.alerted_fingerprint
        track.alerted_fingerprint = fp

        if not was_waiting:
            log.info("session %s -> waiting", session.id)
            await self._events.publish(
                {"type": "session.status_changed", "session_id": session.id, "status": "waiting"}
            )
        if new_interaction:
            log.info("interaction detected on %s (%s)", session.id, interaction.type.value)
            await self._events.publish(
                {
                    "type": "session.interaction",
                    "session_id": session.id,
                    "interaction": interaction.model_dump(mode="json"),
                }
            )
            self._notify(session, interaction)
        # Any active interaction (new or repeated) suppresses a turn-complete page
        # for this stop until the user responds — one page per stop, not two.
        track.interaction_alerted = True

    async def _exit_waiting(self, session: AgentSession) -> None:
        session.interaction = None
        self._track[session.id].alerted_fingerprint = ""
        await self._set_status(session, SessionStatus.working)
        log.info("interaction cleared on %s", session.id)

    async def _enter_idle(self, session: AgentSession) -> None:
        """Agent went quiet with no pending prompt: a finished turn.

        Fires a "turn complete" notification once per finished turn (deduped by
        content hash) for agent sessions. Plain shells transition to idle but are
        never paged — a shell going quiet after a command isn't a meaningful turn.
        """
        await self._set_status(session, SessionStatus.idle)
        if not self._cfg.ntfy.notify_on_idle:
            return
        if session.pane_dead:
            return  # the agent process exited; a dead pane isn't a finished turn
        if session.agent_type not in (AgentType.claude, AgentType.codex):
            return
        track = self._track[session.id]
        if track.interaction_alerted:
            return  # a suggestion was already paged for this stop; don't double-page
        if track.notified_idle_hash == track.last_hash:
            return  # already paged for this exact content
        track.notified_idle_hash = track.last_hash
        self._notify_idle(session)

    async def _set_status(self, session: AgentSession, status: SessionStatus) -> None:
        if session.status == status:
            return
        session.status = status
        await self._events.publish(
            {"type": "session.status_changed", "session_id": session.id, "status": status.value}
        )

    async def _mark_exited(self, session_id: str) -> None:
        session = self._sessions.pop(session_id, None)
        self._track.pop(session_id, None)
        if session is None:
            return
        log.info("session disappeared: %s", session_id)
        await self._events.publish(
            {"type": "session.status_changed", "session_id": session_id, "status": "exited"}
        )
        await self._events.publish({"type": "session.removed", "session_id": session_id})

    # -- helpers -----------------------------------------------------------

    def _notify(self, session: AgentSession, interaction: Interaction) -> None:
        """Fire a push notification for a new interaction (fire-and-forget).

        Always logs; also dispatches to ntfy when enabled. The send runs as a
        background task so the poll loop is never blocked or broken by it.
        """
        log.info(
            "NOTIFY %s (%s): %s",
            session.id,
            session.agent_type.value,
            interaction.summary or interaction.prompt or "needs input",
        )
        self._notify_log.record_interaction(session, interaction)
        if not self._notifier.enabled:
            return
        task = asyncio.create_task(self._notifier.notify(session, interaction))
        # Retain a reference until done so the task isn't GC'd mid-flight.
        self._notify_tasks.add(task)
        task.add_done_callback(self._notify_tasks.discard)

    def _notify_idle(self, session: AgentSession) -> None:
        """Fire a "turn complete" push (fire-and-forget), parallel to `_notify`."""
        log.info(
            "NOTIFY(turn-complete) %s (%s): %s",
            session.id,
            session.agent_type.value,
            session.summary or "awaiting input",
        )
        self._notify_log.record_turn_complete(session)
        if not self._notifier.enabled:
            return
        task = asyncio.create_task(self._notifier.notify_idle(session))
        self._notify_tasks.add(task)
        task.add_done_callback(self._notify_tasks.discard)

    @staticmethod
    def _infer_agent(command: str) -> AgentType:
        cmd = (command or "").lower()
        if "codex" in cmd:
            return AgentType.codex
        if "claude" in cmd:
            return AgentType.claude
        return AgentType.shell


def _basename(path: str | None) -> str | None:
    if not path:
        return None
    import os

    return os.path.basename(os.path.normpath(path)) or None


def _summary(session: AgentSession) -> dict:
    from ..models import SessionSummary

    return SessionSummary.from_session(session).model_dump(mode="json")
