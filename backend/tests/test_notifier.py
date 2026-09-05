from datetime import datetime, timezone

import httpx
import pytest

from app.config import NtfyConfig
from app.models import AgentSession, AgentType, Choice, Interaction, InteractionType, SessionStatus
from app.services.notifier import NtfyNotifier


class FakeResponse:
    def __init__(self, status: int = 200):
        self.status_code = status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError("boom", request=None, response=None)


class FakeClient:
    """Minimal async httpx.AsyncClient stand-in."""

    def __init__(self, status: int = 200, raise_transport: bool = False):
        self.status = status
        self.raise_transport = raise_transport
        self.calls: list[dict] = []

    async def post(self, url, content=None, headers=None):
        self.calls.append({"url": url, "content": content, "headers": headers})
        if self.raise_transport:
            raise httpx.ConnectError("no route")
        return FakeResponse(self.status)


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
    )


def _interaction() -> Interaction:
    return Interaction(
        type=InteractionType.multiple_choice,
        prompt="Run the tests?",
        summary="Finished API changes; wants to run pytest.",
        choices=[Choice(input="1", label="Run tests"), Choice(input="2", label="Skip")],
        detected_at=datetime.now(timezone.utc),
        confidence=0.9,
        source="heuristic",
    )


def _cfg(**kw) -> NtfyConfig:
    base = dict(enabled=True, server="https://ntfy.sh/", topic="agent-pager-26")
    base.update(kw)
    return NtfyConfig(**base)


async def test_disabled_when_off():
    n = NtfyNotifier(NtfyConfig(enabled=False, topic="x"))
    assert n.enabled is False
    assert await n.notify(_session(), _interaction()) is False


async def test_disabled_without_topic():
    assert NtfyNotifier(NtfyConfig(enabled=True, topic=None)).enabled is False


async def test_sends_expected_request():
    client = FakeClient()
    n = NtfyNotifier(_cfg(click_url="https://pager.example.ts.net"), client=client)

    assert await n.notify(_session(), _interaction()) is True
    call = client.calls[0]
    # Trailing/leading slashes are normalized into a single join.
    assert call["url"] == "https://ntfy.sh/agent-pager-26"
    assert call["headers"]["Title"] == "my-api (claude) needs input"
    assert call["headers"]["Priority"] == "high"
    assert call["headers"]["Click"] == "https://pager.example.ts.net"
    body = call["content"].decode("utf-8")
    assert "wants to run pytest" in body
    assert "1) Run tests" in body and "2) Skip" in body


async def test_app_url_builds_session_deep_link():
    client = FakeClient()
    n = NtfyNotifier(_cfg(app_url="https://pager.example.ts.net/"), client=client)
    await n.notify(_session(), _interaction())
    # Trailing slash normalized; links to the frontend hash route for this id.
    assert client.calls[0]["headers"]["Click"] == (
        "https://pager.example.ts.net/#/session/claude-my-api-a1b2c3"
    )


async def test_app_url_takes_precedence_over_click_url():
    client = FakeClient()
    n = NtfyNotifier(
        _cfg(app_url="https://pager.example.ts.net", click_url="https://static"),
        client=client,
    )
    await n.notify(_session(), _interaction())
    assert client.calls[0]["headers"]["Click"].startswith(
        "https://pager.example.ts.net/#/session/"
    )


async def test_deep_link_url_encodes_session_id():
    client = FakeClient()
    s = _session()
    s.id = "shell-my repo-9x/9"  # space + slash must be percent-encoded
    n = NtfyNotifier(_cfg(app_url="https://p.ts.net"), client=client)
    await n.notify(s, _interaction())
    assert client.calls[0]["headers"]["Click"] == (
        "https://p.ts.net/#/session/shell-my%20repo-9x%2F9"
    )


async def test_idle_notification_also_gets_deep_link():
    client = FakeClient()
    n = NtfyNotifier(_cfg(app_url="https://p.ts.net"), client=client)
    await n.notify_idle(_session())
    assert client.calls[0]["headers"]["Click"] == (
        "https://p.ts.net/#/session/claude-my-api-a1b2c3"
    )


async def test_token_becomes_bearer_header():
    client = FakeClient()
    n = NtfyNotifier(_cfg(token="tk_secret"), client=client)
    await n.notify(_session(), _interaction())
    assert client.calls[0]["headers"]["Authorization"] == "Bearer tk_secret"


async def test_no_auth_header_without_token():
    client = FakeClient()
    n = NtfyNotifier(_cfg(), client=client)
    await n.notify(_session(), _interaction())
    assert "Authorization" not in client.calls[0]["headers"]


async def test_http_error_returns_false_and_never_raises():
    n = NtfyNotifier(_cfg(), client=FakeClient(status=500))
    assert await n.notify(_session(), _interaction()) is False


async def test_transport_error_returns_false_and_never_raises():
    n = NtfyNotifier(_cfg(), client=FakeClient(raise_transport=True))
    assert await n.notify(_session(), _interaction()) is False


async def test_title_is_ascii_safe():
    client = FakeClient()
    s = _session()
    s.repo_name = "café-über"  # non-ascii repo name
    n = NtfyNotifier(_cfg(), client=client)
    await n.notify(s, _interaction())
    title = client.calls[0]["headers"]["Title"]
    title.encode("latin-1")  # would raise if non-latin1 leaked into a header


async def test_body_drops_box_drawing_rule_lines():
    from app.services.notifier import _clean
    assert _clean("──────────\n────────") == ""
    assert _clean("Proceed with the deploy?\n──────────") == "Proceed with the deploy?"


async def test_notification_body_never_just_lines():
    client = FakeClient()
    n = NtfyNotifier(_cfg(), client=client)
    it = _interaction()
    it.summary = "────────────────────"  # detector slipped a rule line through
    it.prompt = None
    await n.notify(_session(), it)
    body = client.calls[0]["content"].decode("utf-8")
    assert "─" not in body
    assert body.startswith("Waiting for input.")
