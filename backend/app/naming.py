"""Session naming: hashing, sanitization, and parsing.

Mirrors the logic in scripts/*-wrapper so the backend can interpret the session
names the wrappers create: ``<agent>-<repo>-<path-hash>[-<counter>]``.
"""

from __future__ import annotations

import hashlib
import re

from .models import AgentType

# tmux treats "." and ":" specially in target syntax and disallows some chars in
# session names. Keep names to a safe, predictable alphabet.
_UNSAFE = re.compile(r"[^A-Za-z0-9_-]+")
_KNOWN_AGENTS = {"codex", "claude", "shell"}
_HASH_RE = re.compile(r"^[0-9a-f]{6}$")


def path_hash(path: str, length: int = 6) -> str:
    """Short, stable hash of an absolute path (matches `shasum | cut -c1-N`)."""
    digest = hashlib.sha1(path.encode("utf-8")).hexdigest()
    return digest[:length]


def sanitize_component(text: str) -> str:
    """Make an arbitrary string safe for use inside a tmux session name."""
    cleaned = _UNSAFE.sub("-", text).strip("-")
    return cleaned or "dir"


def build_session_name(agent: str, cwd: str, counter: int | None = None) -> str:
    """Build ``<agent>-<repo>-<hash>[-<counter>]`` from an agent and working dir."""
    import os

    repo = sanitize_component(os.path.basename(os.path.normpath(cwd)) or "root")
    name = f"{sanitize_component(agent)}-{repo}-{path_hash(cwd)}"
    if counter is not None:
        name = f"{name}-{counter}"
    return name


def parse_session_name(name: str) -> tuple[AgentType, str | None]:
    """Extract (agent_type, repo_name) from a managed session name.

    Format: ``<agent>-<repo>-<hash>[-<counter>]``. The repo segment itself may
    contain hyphens, so we peel off the known agent prefix and the trailing
    hash (and optional numeric counter).
    """
    parts = name.split("-")
    if len(parts) < 3:
        return AgentType.unknown, None

    agent_raw = parts[0]
    agent = AgentType(agent_raw) if agent_raw in _KNOWN_AGENTS else AgentType.unknown

    rest = parts[1:]
    # Drop a trailing numeric counter, but only when the segment before it is a
    # 6-hex path hash (so an all-digit hash isn't mistaken for a counter).
    if len(rest) >= 3 and rest[-1].isdigit() and _HASH_RE.match(rest[-2]):
        rest = rest[:-1]
    # Drop the trailing path hash.
    if len(rest) >= 2 and _HASH_RE.match(rest[-1]):
        rest = rest[:-1]
    repo = "-".join(rest) or None
    return agent, repo
