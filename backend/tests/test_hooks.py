import asyncio

import pytest
from fastapi.testclient import TestClient

from app.audit import AuditLog
from app.events import EventBus
from app.main import build_app
from app.models import AgentSession, AgentType, SessionStatus
from app.services.session_manager import SessionManager, _Track


class RecordingNotifier:
    def __init__(self, enabled=True):
        self._enabled = enabled
        self.idle_calls = []
        self.interaction_calls = []

    @property
    def enabled(self):
        return self._enabled

    async def notify(self, session, interaction):
        self.interaction_calls.append(session.id)
        return True

    async def notify_idle(self, session):
        self.idle_calls.append(session.id)
        return True


def _seed(mgr, agent=AgentType.shell):
    s = AgentSession(
        id="shell-my-api-a1b2c3",
        agent_type=agent,
        tmux_session="shell-my-api-a1b2c3",
        tmux_window="0",
        tmux_pane="0",
        cwd="/Users/x/my-api",
        repo_name="my-api",
        status=SessionStatus.working,
        last_output="build output\n",
    )
    mgr._sessions[s.id] = s
    mgr._track[s.id] = _Track()
    return s


# ---- HTTP layer (sync TestClient): status/auth/validation ------------------

@pytest.fixture
def client(cfg, fake_tmux):
    mgr = SessionManager(cfg, fake_tmux, EventBus(), AuditLog(cfg.audit))
    _seed(mgr)
    app = build_app(cfg, tmux=fake_tmux, manager=mgr, start_poller=False)
    with TestClient(app) as c:
        c._mgr = mgr
        yield c


def test_turn_complete_via_body(client):
    r = client.post("/api/hooks/turn-complete",
                    json={"session": "shell-my-api-a1b2c3", "message": "tests passed"})
    assert r.status_code == 202
    s = client._mgr.get_session("shell-my-api-a1b2c3")
    assert s.status == SessionStatus.idle
    assert s.summary == "tests passed"  # message becomes the page summary


def test_turn_complete_via_header(client):
    r = client.post("/api/hooks/turn-complete",
                    headers={"X-Agent-Pager-Tmux-Session": "shell-my-api-a1b2c3"})
    assert r.status_code == 202
    assert client._mgr.get_session("shell-my-api-a1b2c3").status == SessionStatus.idle


def test_missing_session_is_400(client):
    assert client.post("/api/hooks/turn-complete", json={}).status_code == 400


def test_unknown_session_is_404(client):
    assert client.post("/api/hooks/turn-complete", json={"session": "nope-0000"}).status_code == 404


def test_requires_auth(cfg, fake_tmux):
    cfg.auth.enabled = True
    cfg.auth.token = "secret-token"
    mgr = SessionManager(cfg, fake_tmux, EventBus(), AuditLog(cfg.audit))
    _seed(mgr)
    app = build_app(cfg, tmux=fake_tmux, manager=mgr, start_poller=False)
    with TestClient(app) as c:
        assert c.post("/api/hooks/turn-complete",
                      json={"session": "shell-my-api-a1b2c3"}).status_code == 401
        r = c.post("/api/hooks/turn-complete", json={"session": "shell-my-api-a1b2c3"},
                   headers={"Authorization": "Bearer secret-token"})
        assert r.status_code == 202


# ---- Manager layer (async): the actual paging + dedup ----------------------
# (asyncio_mode=auto runs these without an explicit marker.)


async def test_pages_and_is_agent_agnostic(cfg, fake_tmux):
    # Unlike the heuristic idle path (agents only), the explicit signal pages a
    # plain shell too — whoever installed the hook opted in.
    notifier = RecordingNotifier()
    mgr = SessionManager(cfg, fake_tmux, EventBus(), AuditLog(cfg.audit), notifier=notifier)
    _seed(mgr, agent=AgentType.shell)

    await mgr.notify_turn_complete("shell-my-api-a1b2c3", "done", source="hook")
    await asyncio.sleep(0.01)  # let the fire-and-forget notify task run
    assert notifier.idle_calls == ["shell-my-api-a1b2c3"]


async def test_seeds_dedup_so_poller_does_not_double_page(cfg, fake_tmux):
    notifier = RecordingNotifier()
    mgr = SessionManager(cfg, fake_tmux, EventBus(), AuditLog(cfg.audit), notifier=notifier)
    s = _seed(mgr, agent=AgentType.claude)
    # Simulate the poller having captured the current screen.
    mgr._track[s.id].last_hash = "abc123"

    await mgr.notify_turn_complete(s.id, None, source="hook")
    await asyncio.sleep(0.01)
    assert notifier.idle_calls == [s.id]
    # The heuristic idle path must now no-op for the same screen.
    assert mgr._track[s.id].notified_idle_hash == "abc123"
