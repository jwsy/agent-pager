"""JSONL log of terminal window content captured at each notification.

A tuning/observer aid: every time the session manager fires a page (a new
interaction or a turn-complete), we append one JSON object recording *what was on
screen* plus the detector's verdict. The rows are meant to be replayed into
detector tests and used to train/eval the analyzer — "given this window, a
notification should (not) have fired" — so the `window` field carries the full
normalized terminal buffer detection ran on. One self-contained example per line.

Because it writes full terminal buffers to disk it is an extension of the
`logging.log_terminal_content` concern: off by default (path unset), opt-in per
machine via `logging.notification_log`. Like the audit log and the notifier it is
best-effort — any write error is logged and swallowed so it can never break the
poll loop.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

from ..models import AgentSession, Interaction

log = logging.getLogger("agent_pager.notify_log")


class NotificationLog:
    """Appends one JSONL record per notification. Disabled when `path` is unset."""

    def __init__(self, path: str | None) -> None:
        self._path = Path(os.path.expanduser(path)) if path else None
        if self._path:
            try:
                self._path.parent.mkdir(parents=True, exist_ok=True)
            except OSError as exc:  # never let setup break startup
                log.warning("failed to create notification log dir: %s", exc)
                self._path = None

    @property
    def enabled(self) -> bool:
        return self._path is not None

    def record_interaction(self, session: AgentSession, interaction: Interaction) -> None:
        self._write(
            session,
            kind="interaction",
            interaction_type=interaction.type.value,
            confidence=interaction.confidence,
            prompt=interaction.prompt or "",
            summary=interaction.summary or session.summary or "",
            choices=[{"input": c.input, "label": c.label} for c in interaction.choices],
        )

    def record_turn_complete(self, session: AgentSession) -> None:
        self._write(
            session,
            kind="turn_complete",
            interaction_type=None,
            confidence=None,
            prompt="",
            summary=session.summary or "",
            choices=[],
        )

    def _write(
        self,
        session: AgentSession,
        *,
        kind: str,
        interaction_type: str | None,
        confidence,
        prompt: str,
        summary: str,
        choices: list,
    ) -> None:
        if self._path is None:
            return
        row = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "session_id": session.id,
            "agent_type": session.agent_type.value,
            "kind": kind,  # "interaction" | "turn_complete"
            "interaction_type": interaction_type,
            "confidence": confidence,
            "prompt": prompt,
            "summary": summary,
            "choices": choices,
            # The buffer detection actually saw — the core signal for labeling.
            "window": session.last_output or "",
        }
        try:
            with self._path.open("a") as fh:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        except OSError as exc:
            log.warning("failed to write notification log row: %s", exc)
