"""Allowlist for special keys that may be sent to a tmux pane.

We never pass arbitrary tmux key syntax through. Only these canonical keys (and
a few friendly aliases) are accepted; everything else is rejected.
"""

from __future__ import annotations

# Canonical tmux key names we permit.
ALLOWED_KEYS: frozenset[str] = frozenset(
    {
        "Enter",
        "Escape",
        "Tab",
        "BTab",  # Shift+Tab (tmux name) — used to cycle modes in interactive prompts
        "Up",
        "Down",
        "Left",
        "Right",
        "C-c",
        "C-d",
        "Space",
        "BSpace",
    }
)

# Case-insensitive friendly aliases -> canonical name.
_ALIASES: dict[str, str] = {
    "enter": "Enter",
    "return": "Enter",
    "esc": "Escape",
    "escape": "Escape",
    "tab": "Tab",
    "btab": "BTab",
    "shift-tab": "BTab",
    "shift+tab": "BTab",
    "s-tab": "BTab",
    "up": "Up",
    "down": "Down",
    "left": "Left",
    "right": "Right",
    "ctrl-c": "C-c",
    "ctrl+c": "C-c",
    "c-c": "C-c",
    "ctrl-d": "C-d",
    "ctrl+d": "C-d",
    "c-d": "C-d",
    "space": "Space",
    "backspace": "BSpace",
    "bspace": "BSpace",
}


class InvalidKeyError(ValueError):
    """Raised when a key is not in the allowlist."""


def canonical_key(key: str) -> str:
    """Return the canonical tmux key name or raise InvalidKeyError."""
    if key in ALLOWED_KEYS:
        return key
    alias = _ALIASES.get(key.strip().lower())
    if alias:
        return alias
    raise InvalidKeyError(f"key not allowed: {key!r}")


def is_allowed(key: str) -> bool:
    try:
        canonical_key(key)
        return True
    except InvalidKeyError:
        return False
