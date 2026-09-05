import asyncio

import pytest

from app.audit import AuditLog
from app.models import AgentType, PaneInfo, SessionStatus
from app.services.session_manager import SessionManager

from .conftest import FakeTmux

pytestmark = pytest.mark.asyncio


class RecordingBus:
    def __init__(self):
        self.events = []

    async def publish(self, event):
        self.events.append(event)

    def types(self):
        return [e["type"] for e in self.events]


class RecordingNotifier:
    """Stand-in notifier that records calls instead of hitting the network."""

    def __init__(self, enabled=True):
        self._enabled = enabled
        self.interaction_calls = []
        self.idle_calls = []

    @property
    def enabled(self):
        return self._enabled

    async def notify(self, session, interaction):
        self.interaction_calls.append(session.id)
        return True

    async def notify_idle(self, session):
        self.idle_calls.append(session.id)
        return True


def _pane(name):
    return PaneInfo(
        session_name=name,
        window_index="0",
        pane_index="0",
        pane_pid="111",
        pane_current_command="node",
        pane_current_path="/Users/x/my-api",
    )


def _manager(cfg, tmux, bus, notifier=None):
    return SessionManager(cfg, tmux, bus, AuditLog(cfg.audit), notifier=notifier)


async def _drive_to_idle(mgr, target, fake_tmux, *, discovered_with, then):
    """Discover a session showing `discovered_with`, then settle on `then`.

    Returns after the session has had a chance to reach idle. The distinct
    initial content ensures the final state is a *new* turn (not startup content),
    so the turn-complete path is exercised.
    """
    fake_tmux.captures[target] = discovered_with
    await mgr._poll_once()  # discover, seed idle-dedup with initial content
    fake_tmux.captures[target] = then
    await mgr._poll_once()  # output changed -> working, detection pending
    await mgr._poll_once()  # stable -> detection (no interaction) -> working
    await mgr._poll_once()  # stable past idle_after -> idle (+ maybe notify)
    await asyncio.sleep(0.01)  # let fire-and-forget notify tasks run


async def test_discovers_and_marks_working(cfg, fake_tmux):
    bus = RecordingBus()
    mgr = _manager(cfg, fake_tmux, bus)
    name = "codex-my-api-a1b2c3"
    fake_tmux.panes = [_pane(name)]
    fake_tmux.captures[f"{name}:0.0"] = "building...\ncompiled ok\n"

    await mgr._poll_once()

    s = mgr.get_session(name)
    assert s is not None
    assert s.agent_type == AgentType.codex
    assert s.repo_name == "my-api"
    assert s.status == SessionStatus.working
    assert "session.discovered" in bus.types()


async def test_transition_to_waiting_and_dedup(cfg, fake_tmux):
    bus = RecordingBus()
    mgr = _manager(cfg, fake_tmux, bus)
    name = "codex-my-api-a1b2c3"
    target = f"{name}:0.0"
    fake_tmux.panes = [_pane(name)]

    fake_tmux.captures[target] = "working...\n"
    await mgr._poll_once()  # discover, working

    menu = "Would you like me to run the tests?\n\n  1. Run tests\n  2. Skip\n"
    fake_tmux.captures[target] = menu
    await mgr._poll_once()  # output changed -> pending detection
    await mgr._poll_once()  # stable -> detection -> waiting

    s = mgr.get_session(name)
    assert s.status == SessionStatus.waiting
    assert s.interaction is not None
    assert [c.input for c in s.interaction.choices] == ["1", "2"]
    assert bus.types().count("session.interaction") == 1

    # Polling again with identical content must not re-alert.
    await mgr._poll_once()
    await mgr._poll_once()
    assert bus.types().count("session.interaction") == 1


async def test_optimistic_clear_on_input(cfg, fake_tmux):
    bus = RecordingBus()
    mgr = _manager(cfg, fake_tmux, bus)
    name = "codex-my-api-a1b2c3"
    target = f"{name}:0.0"
    fake_tmux.panes = [_pane(name)]
    fake_tmux.captures[target] = "  1. Yes\n  2. No\n"
    await mgr._poll_once()
    await mgr._poll_once()
    assert mgr.get_session(name).status == SessionStatus.waiting

    await mgr.send_input(name, "1", submit=True, source="test")
    s = mgr.get_session(name)
    assert s.status == SessionStatus.working
    assert s.interaction is None
    assert fake_tmux.sent_text == [(target, "1")]
    assert fake_tmux.sent_keys == [(target, "Enter")]


async def test_no_renotify_when_same_prompt_persists_after_answer(cfg, fake_tmux):
    bus = RecordingBus()
    mgr = _manager(cfg, fake_tmux, bus)
    name = "codex-my-api-a1b2c3"
    target = f"{name}:0.0"
    fake_tmux.panes = [_pane(name)]
    menu = "Run tests?\n  1. Yes\n  2. No\n"
    fake_tmux.captures[target] = menu
    await mgr._poll_once()
    await mgr._poll_once()
    assert bus.types().count("session.interaction") == 1

    # Answer, but the prompt text is still on screen (unchanged content).
    await mgr.send_input(name, "1", submit=True, source="test")
    await mgr._poll_once()
    await mgr._poll_once()
    # Same fingerprint -> must NOT notify again.
    assert bus.types().count("session.interaction") == 1


async def test_alert_flag_tracks_waiting_status(cfg, fake_tmux):
    bus = RecordingBus()
    mgr = _manager(cfg, fake_tmux, bus)
    name = "codex-my-api-a1b2c3"
    target = f"{name}:0.0"
    fake_tmux.panes = [_pane(name)]

    fake_tmux.captures[target] = "working...\n"
    await mgr._poll_once()  # working -> @ap_alert 0
    assert fake_tmux.options.get((target, "@ap_alert")) == "0"

    fake_tmux.captures[target] = "Run tests?\n  1. Yes\n  2. No\n"
    await mgr._poll_once()
    await mgr._poll_once()  # waiting -> @ap_alert 1
    assert mgr.get_session(name).status == SessionStatus.waiting
    assert fake_tmux.options.get((target, "@ap_alert")) == "1"

    await mgr.send_input(name, "1", submit=True, source="test")
    fake_tmux.captures[target] = "ok, running the tests now\n"
    await mgr._poll_once()  # back to working -> @ap_alert 0
    assert fake_tmux.options.get((target, "@ap_alert")) == "0"


async def test_waiting_clears_when_agent_resumes_output(cfg, fake_tmux):
    bus = RecordingBus()
    mgr = _manager(cfg, fake_tmux, bus)
    name = "codex-my-api-a1b2c3"
    target = f"{name}:0.0"
    fake_tmux.panes = [_pane(name)]
    fake_tmux.captures[target] = "Run tests?\n  1. Yes\n  2. No\n"
    await mgr._poll_once()
    await mgr._poll_once()
    assert mgr.get_session(name).status == SessionStatus.waiting

    # Agent resumes and streams output (no prompt on screen): even though this is
    # a single changing capture (detection wouldn't re-run yet), the stale
    # interaction must clear so the phone stops showing choices mid-turn.
    fake_tmux.captures[target] = "working on it...\nrunning pytest now\nstreaming output\n"
    await mgr._poll_once()
    s = mgr.get_session(name)
    assert s.status == SessionStatus.working
    assert s.interaction is None


async def test_waiting_persists_while_navigating_menu(cfg, fake_tmux):
    bus = RecordingBus()
    mgr = _manager(cfg, fake_tmux, bus)
    name = "codex-my-api-a1b2c3"
    target = f"{name}:0.0"
    fake_tmux.panes = [_pane(name)]
    fake_tmux.captures[target] = (
        "Pick one:\n  1. A\n  2. B\n❯ 3. C\n"
        "Enter to select · ↑/↓ to navigate\n"
    )
    await mgr._poll_once()
    await mgr._poll_once()
    assert mgr.get_session(name).status == SessionStatus.waiting

    # Pointer moves (content changed) but the menu is still on screen: stay waiting.
    fake_tmux.captures[target] = (
        "Pick one:\n  1. A\n❯ 2. B\n  3. C\n"
        "Enter to select · ↑/↓ to navigate\n"
    )
    await mgr._poll_once()
    assert mgr.get_session(name).status == SessionStatus.waiting


async def test_disappearance_marks_exited(cfg, fake_tmux):
    bus = RecordingBus()
    mgr = _manager(cfg, fake_tmux, bus)
    name = "codex-my-api-a1b2c3"
    fake_tmux.panes = [_pane(name)]
    fake_tmux.captures[f"{name}:0.0"] = "hi\n"
    await mgr._poll_once()
    assert mgr.get_session(name) is not None

    fake_tmux.panes = []
    await mgr._poll_once()
    assert mgr.get_session(name) is None
    assert "session.removed" in bus.types()


async def test_ignores_unmanaged_sessions(cfg, fake_tmux):
    bus = RecordingBus()
    mgr = _manager(cfg, fake_tmux, bus)
    fake_tmux.panes = [_pane("random-session")]
    await mgr._poll_once()
    assert mgr.list_sessions() == []


async def test_turn_complete_notifies_agent_once(cfg, fake_tmux):
    cfg.detection.idle_after_ms = 0
    bus = RecordingBus()
    notifier = RecordingNotifier()
    mgr = _manager(cfg, fake_tmux, bus, notifier)
    name = "claude-my-api-a1b2c3"
    target = f"{name}:0.0"
    fake_tmux.panes = [_pane(name)]

    await _drive_to_idle(
        mgr, target, fake_tmux, discovered_with="thinking...\n", then="All done. Anything else?\n"
    )

    s = mgr.get_session(name)
    assert s.status == SessionStatus.idle
    assert notifier.idle_calls == [name]

    # Sitting idle on identical content must not re-page.
    await mgr._poll_once()
    await mgr._poll_once()
    await asyncio.sleep(0.01)
    assert notifier.idle_calls == [name]


async def test_turn_complete_skipped_for_shell(cfg, fake_tmux):
    cfg.detection.idle_after_ms = 0
    bus = RecordingBus()
    notifier = RecordingNotifier()
    mgr = _manager(cfg, fake_tmux, bus, notifier)
    name = "shell-my-api-a1b2c3"
    target = f"{name}:0.0"
    fake_tmux.panes = [_pane(name)]

    await _drive_to_idle(mgr, target, fake_tmux, discovered_with="$ ls\n", then="$ ls\nfile.txt\n")

    assert mgr.get_session(name).status == SessionStatus.idle
    assert notifier.idle_calls == []  # shells never fire turn-complete


async def test_turn_complete_skips_startup_content(cfg, fake_tmux):
    """Content already on screen when a session is first seen is not a fresh turn."""
    cfg.detection.idle_after_ms = 0
    bus = RecordingBus()
    notifier = RecordingNotifier()
    mgr = _manager(cfg, fake_tmux, bus, notifier)
    name = "claude-my-api-a1b2c3"
    target = f"{name}:0.0"
    fake_tmux.panes = [_pane(name)]
    fake_tmux.captures[target] = "All done. Anything else?\n"

    for _ in range(4):
        await mgr._poll_once()
    await asyncio.sleep(0.01)

    assert mgr.get_session(name).status == SessionStatus.idle
    assert notifier.idle_calls == []  # never changed after discovery -> not a new turn


async def test_turn_complete_disabled_by_config(cfg, fake_tmux):
    cfg.detection.idle_after_ms = 0
    cfg.ntfy.notify_on_idle = False
    bus = RecordingBus()
    notifier = RecordingNotifier()
    mgr = _manager(cfg, fake_tmux, bus, notifier)
    name = "claude-my-api-a1b2c3"
    target = f"{name}:0.0"
    fake_tmux.panes = [_pane(name)]

    await _drive_to_idle(mgr, target, fake_tmux, discovered_with="thinking...\n", then="Done.\n")

    assert mgr.get_session(name).status == SessionStatus.idle
    assert notifier.idle_calls == []


async def test_turn_complete_suppressed_after_interaction(cfg, fake_tmux):
    """A paged suggestion suppresses the turn-complete page for the same stop."""
    cfg.detection.idle_after_ms = 0
    bus = RecordingBus()
    notifier = RecordingNotifier()
    mgr = _manager(cfg, fake_tmux, bus, notifier)
    name = "claude-my-api-a1b2c3"
    target = f"{name}:0.0"
    fake_tmux.panes = [_pane(name)]

    fake_tmux.captures[target] = "thinking...\n"
    await mgr._poll_once()  # discover, working

    # A menu appears -> interaction paged, session waiting.
    fake_tmux.captures[target] = "Run tests?\n  1. Yes\n  2. No\n"
    await mgr._poll_once()  # changed
    await mgr._poll_once()  # detect -> waiting + interaction page
    await asyncio.sleep(0.01)  # let the fire-and-forget notify task run
    assert mgr.get_session(name).status == SessionStatus.waiting
    assert notifier.interaction_calls == [name]

    # Detector flaps to no-interaction and the turn settles to idle, but the
    # user has not responded -> no turn-complete page.
    fake_tmux.captures[target] = "working on it, no prompt here\n"
    await mgr._poll_once()  # changed -> working
    await mgr._poll_once()  # detect: none
    await mgr._poll_once()  # idle_after -> idle
    await asyncio.sleep(0.01)

    assert mgr.get_session(name).status == SessionStatus.idle
    assert notifier.idle_calls == []  # suppressed


async def test_turn_complete_resumes_after_user_responds(cfg, fake_tmux):
    """Once the user responds, a later finished turn pages turn-complete again."""
    cfg.detection.idle_after_ms = 0
    bus = RecordingBus()
    notifier = RecordingNotifier()
    mgr = _manager(cfg, fake_tmux, bus, notifier)
    name = "claude-my-api-a1b2c3"
    target = f"{name}:0.0"
    fake_tmux.panes = [_pane(name)]

    fake_tmux.captures[target] = "thinking...\n"
    await mgr._poll_once()
    fake_tmux.captures[target] = "Run tests?\n  1. Yes\n  2. No\n"
    await mgr._poll_once()
    await mgr._poll_once()
    await asyncio.sleep(0.01)  # let the fire-and-forget notify task run
    assert notifier.interaction_calls == [name]

    await mgr.send_input(name, "1", submit=True, source="test")  # lifts suppression

    fake_tmux.captures[target] = "All finished, ran everything.\n"
    await mgr._poll_once()  # changed -> working
    await mgr._poll_once()  # detect none
    await mgr._poll_once()  # idle
    await asyncio.sleep(0.01)
    assert mgr.get_session(name).status == SessionStatus.idle
    assert notifier.idle_calls == [name]


async def test_dead_pane_flag_and_no_turn_complete(cfg, fake_tmux):
    """A dead pane is surfaced as pane_dead and never pages a turn-complete."""
    cfg.detection.idle_after_ms = 0
    bus = RecordingBus()
    notifier = RecordingNotifier()
    mgr = _manager(cfg, fake_tmux, bus, notifier)
    name = "claude-my-api-a1b2c3"
    target = f"{name}:0.0"
    dead = _pane(name)
    dead.pane_dead = True
    fake_tmux.panes = [dead]

    await _drive_to_idle(
        mgr, target, fake_tmux,
        discovered_with="working...\n",
        then="Pane is dead (status 0, Mon Aug 31 16:13:10 2026)\n",
    )

    s = mgr.get_session(name)
    assert s.pane_dead is True
    assert notifier.idle_calls == []  # dead pane isn't a finished turn


async def test_kill_session_calls_tmux_and_publishes_removed(cfg, fake_tmux):
    bus = RecordingBus()
    mgr = _manager(cfg, fake_tmux, bus)
    name = "claude-my-api-a1b2c3"
    fake_tmux.panes = [_pane(name)]
    fake_tmux.captures[f"{name}:0.0"] = "hi\n"
    await mgr._poll_once()
    assert mgr.get_session(name) is not None

    await mgr.kill_session(name, source="test")
    assert fake_tmux.killed == [name]
    assert mgr.get_session(name) is None
    assert "session.removed" in bus.types()
