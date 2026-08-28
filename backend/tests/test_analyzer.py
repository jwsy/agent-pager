import json

import pytest

from app.config import LLMConfig
from app.models import InteractionType
from app.services.analyzer import LocalAnalyzer


class FakeResponse:
    def __init__(self, payload: dict):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


class FakeClient:
    """Minimal async httpx.AsyncClient stand-in."""

    def __init__(self, content: dict):
        self._content = content
        self.calls: list[dict] = []

    async def post(self, url, json=None, headers=None):
        self.calls.append({"url": url, "json": json, "headers": headers})
        return FakeResponse(
            {"choices": [{"message": {"content": json_dumps(self._content)}}]}
        )


def json_dumps(obj):
    return json.dumps(obj)


def _cfg():
    return LLMConfig(enabled=True, base_url="http://x/v1", model="test")


async def test_disabled_returns_none():
    analyzer = LocalAnalyzer(LLMConfig(enabled=False))
    assert await analyzer.analyze("anything", "codex") is None


async def test_waiting_with_choices():
    client = FakeClient(
        {
            "waiting": True,
            "summary": "Finished API changes; wants to run pytest.",
            "question": "Run the tests?",
            "type": "multiple_choice",
            "choices": [{"input": "1", "label": "Run tests"}, {"input": "2", "label": "Skip"}],
            "confidence": 0.9,
        }
    )
    analyzer = LocalAnalyzer(_cfg(), client=client)
    result = await analyzer.analyze("terminal...", "codex")
    assert result is not None
    assert result.waiting is True
    assert result.interaction.type == InteractionType.multiple_choice
    assert [c.input for c in result.interaction.choices] == ["1", "2"]
    assert result.interaction.source == "llm"
    # Correct endpoint used.
    assert client.calls[0]["url"] == "http://x/v1/chat/completions"


async def test_not_waiting_has_no_interaction():
    client = FakeClient({"waiting": False, "summary": "still working", "choices": []})
    analyzer = LocalAnalyzer(_cfg(), client=client)
    result = await analyzer.analyze("terminal...", "claude")
    assert result.waiting is False
    assert result.interaction is None


async def test_invalid_json_returns_none():
    class BadClient(FakeClient):
        async def post(self, url, json=None, headers=None):
            return FakeResponse({"choices": [{"message": {"content": "not json"}}]})

    analyzer = LocalAnalyzer(_cfg(), client=BadClient({}))
    assert await analyzer.analyze("x", "codex") is None
