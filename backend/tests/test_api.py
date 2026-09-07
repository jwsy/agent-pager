import pytest
from fastapi.testclient import TestClient

from app.audit import AuditLog
from app.config import Config
from app.events import EventBus
from app.main import build_app
from app.models import (
    AgentSession,
    AgentType,
    Choice,
    Interaction,
    InteractionType,
    SessionStatus,
)
from app.services.session_manager import SessionManager, _Track

from .conftest import FakeTmux


def _make_manager(cfg: Config, tmux: FakeTmux) -> SessionManager:
    audit = AuditLog(cfg.audit)
    return SessionManager(cfg, tmux, EventBus(), audit)


def _seed_session(mgr: SessionManager, waiting: bool = False) -> AgentSession:
    s = AgentSession(
        id="codex-my-api-a1b2c3",
        agent_type=AgentType.codex,
        tmux_session="codex-my-api-a1b2c3",
        tmux_window="0",
        tmux_pane="0",
        cwd="/Users/x/my-api",
        repo_name="my-api",
        status=SessionStatus.waiting if waiting else SessionStatus.working,
        last_output="  1. Run tests\n  2. Skip\n",
    )
    if waiting:
        s.interaction = Interaction(
            type=InteractionType.multiple_choice,
            prompt="Run tests?",
            summary="Codex wants to run the tests.",
            choices=[Choice(input="1", label="Run tests"), Choice(input="2", label="Skip")],
            confidence=0.9,
        )
        s.summary = "Codex wants to run the tests."
    mgr._sessions[s.id] = s
    mgr._track[s.id] = _Track()
    return s


@pytest.fixture
def client(cfg, fake_tmux):
    mgr = _make_manager(cfg, fake_tmux)
    _seed_session(mgr, waiting=True)
    app = build_app(cfg, tmux=fake_tmux, manager=mgr, start_poller=False)
    with TestClient(app) as c:
        c._mgr = mgr
        c._tmux = fake_tmux
        yield c


def test_health(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json()["ok"] is True


def test_list_sessions(client):
    r = client.get("/api/sessions")
    assert r.status_code == 200
    data = r.json()
    assert len(data) == 1
    assert data[0]["id"] == "codex-my-api-a1b2c3"
    assert data[0]["status"] == "waiting"
    # list shape is lightweight (no choices)
    assert "interaction" not in data[0]


def test_get_session_detail(client):
    r = client.get("/api/sessions/codex-my-api-a1b2c3")
    assert r.status_code == 200
    data = r.json()
    assert data["interaction"]["choices"][0]["input"] == "1"
    assert data["terminal"].startswith("  1. Run tests")


def test_get_missing_session_404(client):
    assert client.get("/api/sessions/nope").status_code == 404


def test_attention_includes_interaction(client):
    r = client.get("/api/attention")
    assert r.status_code == 200
    data = r.json()
    assert len(data) == 1
    assert data[0]["interaction"]["type"] == "multiple_choice"


def test_send_input_reaches_tmux(client):
    r = client.post("/api/sessions/codex-my-api-a1b2c3/input", json={"text": "1", "submit": True})
    assert r.status_code == 202
    tmux = client._tmux
    assert tmux.sent_text == [("codex-my-api-a1b2c3:0.0", "1")]
    assert tmux.sent_keys == [("codex-my-api-a1b2c3:0.0", "Enter")]


def test_send_input_no_submit(client):
    client.post("/api/sessions/codex-my-api-a1b2c3/input", json={"text": "hello", "submit": False})
    assert client._tmux.sent_text == [("codex-my-api-a1b2c3:0.0", "hello")]
    assert client._tmux.sent_keys == []


def test_send_key_allowed(client):
    r = client.post("/api/sessions/codex-my-api-a1b2c3/key", json={"key": "Escape"})
    assert r.status_code == 202
    assert client._tmux.sent_keys == [("codex-my-api-a1b2c3:0.0", "Escape")]


def test_send_key_rejected(client):
    r = client.post("/api/sessions/codex-my-api-a1b2c3/key", json={"key": "rm -rf"})
    assert r.status_code == 400
    assert client._tmux.sent_keys == []


def test_send_input_missing_session_404(client):
    r = client.post("/api/sessions/nope/input", json={"text": "1"})
    assert r.status_code == 404


# ---- auth ----

def test_auth_required():
    cfg = Config()
    cfg.auth.enabled = True
    cfg.auth.token = "secret-token"
    cfg.audit.enabled = False
    tmux = FakeTmux()
    mgr = _make_manager(cfg, tmux)
    _seed_session(mgr, waiting=True)
    app = build_app(cfg, tmux=tmux, manager=mgr, start_poller=False)
    with TestClient(app) as c:
        assert c.get("/api/sessions").status_code == 401
        ok = c.get("/api/sessions", headers={"Authorization": "Bearer secret-token"})
        assert ok.status_code == 200
        # health stays open
        assert c.get("/api/health").status_code == 200


def test_kill_session_reaches_tmux_and_removes(client):
    r = client.delete("/api/sessions/codex-my-api-a1b2c3")
    assert r.status_code == 202
    assert client._tmux.killed == ["codex-my-api-a1b2c3"]
    # Session is dropped from the manager immediately.
    assert client._mgr.get_session("codex-my-api-a1b2c3") is None
    assert client.get("/api/sessions/codex-my-api-a1b2c3").status_code == 404


def test_kill_missing_session_404(client):
    assert client.delete("/api/sessions/nope").status_code == 404


# ---- restart & resume ----

def _seed_claude(mgr: SessionManager, dead: bool = False) -> AgentSession:
    s = AgentSession(
        id="claude-web-d4e5f6",
        agent_type=AgentType.claude,
        tmux_session="claude-web-d4e5f6",
        tmux_window="0",
        tmux_pane="0",
        cwd="/Users/x/web",
        repo_name="web",
        status=SessionStatus.exited if dead else SessionStatus.working,
        pane_dead=dead,
    )
    mgr._sessions[s.id] = s
    mgr._track[s.id] = _Track()
    return s


def test_restart_claude_respawns_pane(client):
    _seed_claude(client._mgr, dead=True)
    r = client.post("/api/sessions/claude-web-d4e5f6/restart")
    assert r.status_code == 202
    assert client._tmux.respawned == [
        ("claude-web-d4e5f6:0.0", "claude --continue", "/Users/x/web")
    ]
    # Session survives, no longer dead, and back to working.
    s = client._mgr.get_session("claude-web-d4e5f6")
    assert s is not None
    assert s.pane_dead is False
    assert s.status == SessionStatus.working


def test_restart_unsupported_agent_400(client):
    # The seeded fixture session is codex — no known resume command.
    r = client.post("/api/sessions/codex-my-api-a1b2c3/restart")
    assert r.status_code == 400
    assert client._tmux.respawned == []


def test_restart_missing_session_404(client):
    assert client.post("/api/sessions/nope/restart").status_code == 404
