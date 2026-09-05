"""Stage-1 deterministic interaction detection.

Rules are small, independent, and ordered by specificity. Each rule inspects the
tail of the normalized terminal buffer and either returns an `Interaction` or
`None`. The first rule to produce a confident result wins.

This module never sends input and never guesses choices that aren't visible.
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone

from ..models import Choice, Interaction, InteractionType
from .ansi import strip_input_box

# How many trailing lines a rule considers "the current prompt region".
_TAIL_LINES = 40


def interaction_fingerprint(
    session_id: str, prompt: str | None, choice_inputs: list[str]
) -> str:
    """Stable id for an interaction so we don't alert twice for the same prompt."""
    norm_prompt = re.sub(r"\s+", " ", (prompt or "").strip().lower())
    payload = session_id + "|" + norm_prompt + "|" + ",".join(choice_inputs)
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _tail(text: str, n: int = _TAIL_LINES) -> list[str]:
    return text.split("\n")[-n:]


def _nonblank_tail(lines: list[str]) -> list[str]:
    return [ln for ln in lines if ln.strip()]


# Lines that are agent/TUI chrome — spinners, hints, tree-drawing, status
# footers — rather than part of a real prompt. Kept out of prompt/summary
# extraction so a rotating "Tip: …?" hint or a status line ("✻ Cooked for 23s …")
# never becomes a detected question. Ordered/grouped for readability, not speed.
_CHROME_PATTERNS = [
    re.compile(r"^\s*[⎿⌞╰╭│├└┌╮╯]"),            # tree / box-drawing lead-in
    re.compile(r"^\s*[⏵✻✽✢✳●○◍◌·•]\s"),         # spinner / status bullets
    re.compile(r"\bTip:\s", re.I),               # "Tip: Did you know …?"
    re.compile(r"\?\s*for\s+shortcuts", re.I),   # "? for shortcuts"
    re.compile(r"\besc\s+to\s+interrupt\b", re.I),
    re.compile(r"\bctrl\+\w", re.I),
    re.compile(r"\bshift\+tab\b", re.I),
    re.compile(r"\bauto\s+mode\s+on\b", re.I),
    re.compile(r"\bto\s+(?:hide|show)\s+tasks\b", re.I),
    re.compile(r"\bcooked for\b", re.I),         # "✻ Cooked for 23s · done …"
    re.compile(r"\bshells?\s+still\s+running\b", re.I),
]


def _is_chrome(line: str) -> bool:
    return any(p.search(line) for p in _CHROME_PATTERNS)


# The composer/input pointer marks the USER's input line (e.g. "❯ my message"),
# not the agent's output. Whatever sits on such a line is what the user typed —
# never the agent's question — so it must be excluded from prompt/summary
# extraction. (strip_input_box only removes the composer when a box border is
# drawn above it; a bare echoed "❯ …" line in scrollback slips through.)
_COMPOSER_LINE = re.compile(r"^\s*[│┃]?\s*[❯›»]")

# A line made entirely of box-drawing glyphs is a widget border / horizontal
# rule, not a message. On a phone one long rule wraps into many lines, so it must
# never become a prompt/summary. (Excludes ASCII "-"/"·"/em-dash on purpose so
# markdown "---" and dashes in real prose are unaffected.)
_SEP_CHARS = frozenset("─━═╌╍┄┅┈┉╭╮╰╯┌┐└┘├┤┬┴┼│┃║╔╗╚╝╠╣╦╩╬▁▔")


def _is_separator(line: str) -> bool:
    s = line.strip().replace(" ", "")
    return len(s) >= 4 and all(c in _SEP_CHARS for c in s)


def _prompt_tail(lines: list[str]) -> list[str]:
    """Non-blank tail with agent chrome and the user's input line removed.

    What remains are lines that could be the agent's actual message/question.
    """
    return [
        ln
        for ln in _nonblank_tail(lines)
        if not _is_chrome(ln) and not _COMPOSER_LINE.match(ln) and not _is_separator(ln)
    ]


# --- individual rules ----------------------------------------------------
# Each rule: (text_lines_tail: list[str], full_tail: str) -> Interaction | None


# The footer of an interactive selection widget (Claude Code's AskUserQuestion
# and similar): "Enter to select · ↑/↓ to navigate · Esc to cancel". Its presence
# is a strong, precise signal that the agent is waiting on a menu choice.
_MENU_FOOTER = re.compile(r"↑/↓|to navigate|to select", re.I)
# A numbered option row, optionally led by the active-row pointer and indentation:
# "  1. Two commits", "❯ 6. Chat about this", "2) Skip".
_MENU_OPTION = re.compile(r"^\s*(?:[>❯❭›»*]\s*)?(\d+)[.)]\s+(.*\S)\s*$")


def _rule_selection_menu(lines: list[str], _full: str) -> Interaction | None:
    """Detect an interactive selection menu (e.g. Claude Code's AskUserQuestion).

    Gated on the widget's navigation footer, so it fires only for a real menu the
    user must act on — not a numbered list that happens to appear in prose. Unlike
    `_rule_numbered_choices` it tolerates the wrapped description line each option
    carries ("1. Label" / "   longer explanation"), which would otherwise break a
    contiguous run.

    Choices map to the option number; the phone highlights the matching keypad key
    and (like every choice) sends "<n>" + Enter. Arrow-key navigation + Enter also
    works for these menus — this just adds a one-tap path and marks the session as
    waiting so it pages, lists under "Needs you", and shows the title 🔔.
    """
    nonblank = _nonblank_tail(lines)
    if not nonblank:
        return None
    if not _MENU_FOOTER.search("\n".join(nonblank[-4:])):
        return None

    choices: list[Choice] = []
    seen: set[int] = set()
    for ln in lines:
        m = _MENU_OPTION.match(ln)
        if not m:
            continue  # description/indent lines between options are skipped
        num = int(m.group(1))
        if num in seen:
            continue
        seen.add(num)
        choices.append(Choice(input=str(num), label=m.group(2).strip()))
    if len(choices) < 2:
        return None
    choices.sort(key=lambda c: int(c.input))

    return Interaction(
        type=InteractionType.multiple_choice,
        prompt=_menu_question(lines),
        choices=choices,
        detected_at=_now(),
        confidence=0.95,
        source="heuristic",
        arrow_navigable=True,  # footer says ↑/↓ to navigate + Enter to select
    )


def _menu_question(lines: list[str]) -> str | None:
    """The prompt line for a selection menu: the question above the options.

    Skips option rows and the nav footer, then prefers the last line ending in
    "?" (the question), falling back to the last remaining message line.
    """
    cands = [
        ln
        for ln in _prompt_tail(lines)
        if not _MENU_OPTION.match(ln) and not _MENU_FOOTER.search(ln)
    ]
    for ln in reversed(cands):
        if ln.strip().endswith("?"):
            return ln.strip()
    return cands[-1].strip() if cands else None


def _rule_numbered_choices(lines: list[str], _full: str) -> Interaction | None:
    """Detect a numbered menu like `1. Run tests` / `2) Skip`.

    Requires at least two consecutive numbered options near the end.
    """
    pat = re.compile(r"^\s*(?:[>❯*]\s*)?(\d+)[.)]\s+(.*\S)\s*$")
    choices: list[Choice] = []
    expected = None
    last_idx = -1
    for i, ln in enumerate(lines):
        m = pat.match(ln)
        if not m:
            # allow blank lines between the list and the prompt without resetting
            if ln.strip() == "" and choices:
                continue
            # a non-matching non-blank line resets the run (menu must be contiguous-ish)
            if ln.strip() and choices:
                # keep what we have if we already collected >=2; otherwise reset
                if len(choices) >= 2:
                    break
                choices = []
                expected = None
            continue
        num = int(m.group(1))
        label = m.group(2).strip()
        if expected is None:
            expected = num
        if num != expected:
            # not a clean 1,2,3 run; restart from here
            choices = []
            expected = num
        choices.append(Choice(input=str(num), label=label))
        last_idx = i
        expected += 1

    if len(choices) >= 2:
        # A real pick-list sits at the tail; the options are the last content the
        # agent drew before waiting. If substantial prose follows the last option
        # (a paragraph, or a wrapped list item), this is a numbered list *inside*
        # a message, not a menu — defer to the free-text open-question rule. A
        # single trailing "?" line (a prompt printed below the options) is allowed.
        trailing = [
            t for t in _prompt_tail(lines[last_idx + 1:]) if not _MENU_FOOTER.search(t)
        ]
        if len(trailing) > 1 or (trailing and not trailing[0].strip().endswith("?")):
            return None
        prompt = _find_question_line(lines)
        return Interaction(
            type=InteractionType.multiple_choice,
            prompt=prompt,
            choices=choices,
            detected_at=_now(),
            confidence=0.9,
            source="heuristic",
        )
    return None


_YESNO_PATTERNS = [
    re.compile(r"\(y/n\)", re.I),
    re.compile(r"\[y/n\]", re.I),
    re.compile(r"\[y/N\]"),
    re.compile(r"\[Y/n\]"),
    re.compile(r"\byes\s*/\s*no\b", re.I),
    re.compile(r"\bdo you want to (?:proceed|continue)\b", re.I),
    re.compile(r"\bproceed\?\s*$", re.I),
    re.compile(r"\bcontinue\?\s*$", re.I),
    re.compile(r"\boverwrite\?\b", re.I),
]


def _rule_yes_no(lines: list[str], _full: str) -> Interaction | None:
    nonblank = _nonblank_tail(lines)
    if not nonblank:
        return None
    # Look at the last few non-blank lines for a yes/no marker.
    region = "\n".join(nonblank[-4:])
    if any(p.search(region) for p in _YESNO_PATTERNS):
        deco = _prompt_tail(lines)
        prompt = (deco[-1] if deco else nonblank[-1]).strip()
        return Interaction(
            type=InteractionType.yes_no,
            prompt=prompt,
            choices=[
                Choice(input="y", label="Yes"),
                Choice(input="n", label="No"),
            ],
            detected_at=_now(),
            confidence=0.8,
            source="heuristic",
        )
    return None


_PRESS_ENTER = re.compile(r"press\s+(?:enter|return)\b", re.I)


def _rule_press_enter(lines: list[str], _full: str) -> Interaction | None:
    nonblank = _nonblank_tail(lines)
    region = "\n".join(nonblank[-3:])
    if _PRESS_ENTER.search(region):
        return Interaction(
            type=InteractionType.keypress,
            prompt=nonblank[-1].strip() if nonblank else None,
            choices=[Choice(input="", label="Press Enter")],
            detected_at=_now(),
            confidence=0.75,
            source="heuristic",
        )
    return None


def _rule_error(lines: list[str], _full: str) -> Interaction | None:
    """Not an interaction, but surfaces obvious fatal output as low-confidence."""
    region = "\n".join(_nonblank_tail(lines)[-6:])
    if re.search(r"Traceback \(most recent call last\)|^panic:|fatal error:", region, re.M):
        return Interaction(
            type=InteractionType.unknown,
            prompt="An error appears in the terminal output.",
            summary=None,
            choices=[],
            detected_at=_now(),
            confidence=0.4,
            source="heuristic",
        )
    return None


# A composer prompt marker that indicates the agent is awaiting input.
_COMPOSER_PROMPT = re.compile(r"[❯›]")


def _rule_open_question(lines: list[str], full: str) -> Interaction | None:
    """A stable, open-ended question from the agent — expects a free-text answer.

    Coding agents often end a turn with a question that has no menu (e.g. "Want
    me to trim a section, or expand one?") and then wait at their input box. None
    of the choice/yes-no/keypress rules match, so this rule catches it and offers
    a reply composer.

    Precision guards: it only fires when an interactive composer prompt is on
    screen (so a plain shell echoing "?" isn't flagged), and it inspects the last
    message line with the composer box removed. It runs last, so numbered menus,
    yes/no, and press-enter prompts take precedence.
    """
    content = strip_input_box(full)
    box_present = content != full
    if not box_present and not _COMPOSER_PROMPT.search(full):
        return None

    # Ignore agent chrome (tips, spinners, status footers) so a rotating
    # "Tip: …?" line can't be mistaken for the agent's question.
    candidates = _prompt_tail(content.split("\n"))
    if not candidates:
        return None
    last_line = candidates[-1]
    last = last_line.strip()
    if not last.endswith("?"):
        return None
    # Don't steal a numbered option from the menu rule.
    if re.match(r"^\s*(?:[>❯*]\s*)?\d+[.)]", last_line):
        return None
    # Require prose, not a bare fragment like "file?" or "path?"; genuine
    # single-word confirmations ("Proceed?"/"Overwrite?") are the yes/no rule's.
    if len(last.split()) < 2:
        return None

    return Interaction(
        type=InteractionType.free_text,
        prompt=last,
        summary=last,
        choices=[],
        detected_at=_now(),
        confidence=0.75,
        source="heuristic",
    )


_QUESTION = re.compile(r".*\?\s*$")


def _find_question_line(lines: list[str]) -> str | None:
    candidates = _prompt_tail(lines)
    for ln in reversed(candidates):
        if _QUESTION.match(ln):
            return ln.strip()
    # fall back to the last non-chrome line that isn't itself a numbered option
    for ln in reversed(candidates):
        if not re.match(r"^\s*(?:[>❯*]\s*)?\d+[.)]", ln):
            return ln.strip()
    return None


# Ordered most-specific first; the open-question rule is the generic fallback.
_RULES = [
    _rule_selection_menu,
    _rule_numbered_choices,
    _rule_yes_no,
    _rule_press_enter,
    _rule_error,
    _rule_open_question,
]


class InteractionDetector:
    """Runs the ordered rule set against a terminal buffer."""

    def __init__(self, rules=None) -> None:
        self._rules = rules if rules is not None else list(_RULES)

    def detect(self, text: str, agent_type: str = "unknown") -> Interaction | None:
        lines = _tail(text)
        for rule in self._rules:
            result = rule(lines, text)
            if result is not None:
                return result
        return None
