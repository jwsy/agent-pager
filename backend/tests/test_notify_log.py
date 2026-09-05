import json

from app.audit import AuditLog
from app.models import (
    AgentSession,
    AgentType,
    Choice,
    Interaction,
    InteractionType,
    PaneInfo,
    SessionStatus,
)
from app.services.notify_log import NotificationLog
from app.services.session_manager import SessionManager


class RecordingBus:
    def __init__(self):
        self.events = []

    async def publish(self, event):
        self.events.append(event)


def _pane(name):
    return PaneInfo(
        session_name=name,
        window_index="0",
        pane_index="0",
        pane_pid="111",
        pane_current_command="node",
        pane_current_path="/Users/x/my-api",
    )


def _session() -> AgentSession:
    return AgentSession(
        id="claude-my-api-a1b2c3",
        agent_type=AgentType.claude,
        tmux_session="claude-my-api-a1b2c3",
        tmux_window="0",
        tmux_pane="0",
        cwd="/Users/x/my-api",
        repo_name="my-api",
        status=SessionStatus.waiting,
        last_output="Run the tests?\n  1. Yes\n  2. No\n",
    )


def _read_rows(path):
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def test_disabled_when_path_unset(tmp_path):
    logn = NotificationLog(None)
    assert logn.enabled is False
    # No-op, no crash.
    logn.record_turn_complete(_session())


def test_records_interaction_with_window_and_choices(tmp_path):
    path = tmp_path / "notifications.jsonl"
    logn = NotificationLog(str(path))
    assert logn.enabled is True

    session = _session()
    interaction = Interaction(
        type=InteractionType.multiple_choice,
        prompt="Run the tests?",
        summary="Confirm running tests",
        confidence=0.9,
        choices=[Choice(label="Yes", input="1"), Choice(label="No", input="2")],
    )
    logn.record_interaction(session, interaction)

    rows = _read_rows(path)
    assert len(rows) == 1
    row = rows[0]
    assert row["kind"] == "interaction"
    assert row["session_id"] == session.id
    assert row["agent_type"] == "claude"
    assert row["interaction_type"] == "multiple_choice"
    assert row["confidence"] == 0.9
    assert row["prompt"] == "Run the tests?"
    assert row["choices"] == [
        {"input": "1", "label": "Yes"},
        {"input": "2", "label": "No"},
    ]
    # The full terminal buffer detection ran on is preserved verbatim — that's
    # the value for building detector test cases / analyzer training data.
    assert row["window"] == session.last_output


def test_turn_complete_row(tmp_path):
    path = tmp_path / "notifications.jsonl"
    logn = NotificationLog(str(path))
    session = _session()
    session.summary = "Finished refactor"
    logn.record_turn_complete(session)

    rows = _read_rows(path)
    assert len(rows) == 1
    assert rows[0]["kind"] == "turn_complete"
    assert rows[0]["summary"] == "Finished refactor"
    assert rows[0]["choices"] == []
    assert rows[0]["interaction_type"] is None


def test_appends_one_object_per_line(tmp_path):
    path = tmp_path / "notifications.jsonl"
    logn = NotificationLog(str(path))
    logn.record_turn_complete(_session())
    logn.record_turn_complete(_session())

    assert len(_read_rows(path)) == 2


async def test_session_manager_logs_on_interaction(cfg, fake_tmux, tmp_path):
    path = tmp_path / "notifications.jsonl"
    cfg.logging.notification_log = str(path)
    bus = RecordingBus()
    mgr = SessionManager(cfg, fake_tmux, bus, AuditLog(cfg.audit))

    name = "codex-my-api-a1b2c3"
    target = f"{name}:0.0"
    fake_tmux.panes = [_pane(name)]

    fake_tmux.captures[target] = "working...\n"
    await mgr._poll_once()  # discover, working

    menu = "Would you like me to run the tests?\n\n  1. Run tests\n  2. Skip\n"
    fake_tmux.captures[target] = menu
    await mgr._poll_once()  # output changed -> pending detection
    await mgr._poll_once()  # stable -> detection -> waiting + log row

    rows = _read_rows(path)
    assert len(rows) == 1
    assert rows[0]["kind"] == "interaction"
    # The recorded window is exactly the normalized buffer detection ran on.
    assert rows[0]["window"] == mgr.get_session(name).last_output
