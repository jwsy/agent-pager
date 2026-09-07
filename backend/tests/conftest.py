from __future__ import annotations

import sys
from pathlib import Path

import pytest

# Ensure `app` package is importable when running pytest from the repo root.
BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.config import Config  # noqa: E402
from app.models import PaneInfo  # noqa: E402


@pytest.fixture
def cfg() -> Config:
    c = Config()
    c.auth.enabled = False
    c.audit.enabled = False
    c.llm.enabled = False
    c.detection.poll_interval_ms = 20
    c.detection.quiet_period_ms = 0
    c.detection.idle_after_ms = 50
    return c


class FakeTmux:
    """In-memory stand-in for TmuxClient used by unit/API tests."""

    def __init__(self) -> None:
        self.panes: list[PaneInfo] = []
        self.captures: dict[str, str] = {}
        self.sent_text: list[tuple[str, str]] = []
        self.sent_keys: list[tuple[str, str]] = []
        self.options: dict[tuple[str, str], str] = {}
        self.killed: list[str] = []
        self.respawned: list[tuple[str, str, str | None]] = []

    def available(self) -> bool:
        return True

    def list_panes(self) -> list[PaneInfo]:
        return list(self.panes)

    def capture(self, target: str, history_lines: int = 200) -> str:
        return self.captures.get(target, "")

    def send_text(self, target: str, text: str) -> None:
        self.sent_text.append((target, text))

    def send_key(self, target: str, key: str) -> None:
        from app.services.keys import canonical_key

        self.sent_keys.append((target, canonical_key(key)))

    def set_option(self, target: str, name: str, value: str) -> None:
        self.options[(target, name)] = value

    def kill_session(self, name: str) -> None:
        self.killed.append(name)

    def respawn_pane(self, target: str, command: str, cwd: str | None = None) -> None:
        self.respawned.append((target, command, cwd))


@pytest.fixture
def fake_tmux() -> FakeTmux:
    return FakeTmux()
