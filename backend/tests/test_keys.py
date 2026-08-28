import pytest

from app.services.keys import InvalidKeyError, canonical_key, is_allowed


@pytest.mark.parametrize("key", ["Enter", "Escape", "Tab", "BTab", "Up", "Down", "C-c", "C-d"])
def test_allowed_canonical(key):
    assert canonical_key(key) == key


@pytest.mark.parametrize(
    "alias,expected",
    [
        ("esc", "Escape"),
        ("return", "Enter"),
        ("ctrl+c", "C-c"),
        ("UP", "Up"),
        ("shift-tab", "BTab"),
        ("shift+tab", "BTab"),
        ("S-Tab", "BTab"),
    ],
)
def test_aliases(alias, expected):
    assert canonical_key(alias) == expected


@pytest.mark.parametrize("bad", ["rm -rf", "C-x", "F1", "; ls", "", "kill-session"])
def test_rejects_unknown(bad):
    assert not is_allowed(bad)
    with pytest.raises(InvalidKeyError):
        canonical_key(bad)
