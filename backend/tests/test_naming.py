from app.models import AgentType
from app.naming import (
    build_session_name,
    parse_session_name,
    path_hash,
    sanitize_component,
)


def test_path_hash_is_stable_and_short():
    h = path_hash("/Users/x/src/my-api")
    assert len(h) == 6
    assert h == path_hash("/Users/x/src/my-api")
    assert h != path_hash("/Users/x/src/other")


def test_sanitize_component():
    assert sanitize_component("my api!") == "my-api"
    assert sanitize_component("...weird//name..") == "weird-name"
    assert sanitize_component("") == "dir"
    assert sanitize_component("///") == "dir"


def test_build_session_name_format():
    name = build_session_name("codex", "/Users/x/src/my-api")
    assert name.startswith("codex-my-api-")
    assert len(name.split("-")[-1]) == 6


def test_build_session_name_with_counter():
    name = build_session_name("claude", "/Users/x/platform", counter=3)
    assert name.startswith("claude-platform-")
    assert name.endswith("-3")


def test_parse_roundtrip_simple():
    name = build_session_name("codex", "/Users/x/src/my-api")
    agent, repo = parse_session_name(name)
    assert agent == AgentType.codex
    assert repo == "my-api"


def test_parse_roundtrip_with_counter():
    name = build_session_name("claude", "/Users/x/platform", counter=2)
    agent, repo = parse_session_name(name)
    assert agent == AgentType.claude
    assert repo == "platform"


def test_parse_repo_with_hyphens():
    agent, repo = parse_session_name("codex-my-cool-api-a1b2c3")
    assert agent == AgentType.codex
    assert repo == "my-cool-api"


def test_parse_numeric_hash_not_treated_as_counter():
    # 6-digit hash must not be mistaken for a counter.
    agent, repo = parse_session_name("codex-my-api-123456")
    assert agent == AgentType.codex
    assert repo == "my-api"


def test_parse_unknown_agent():
    agent, repo = parse_session_name("weird-thing-a1b2c3")
    assert agent == AgentType.unknown
