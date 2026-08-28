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


# --- individual rules ----------------------------------------------------
# Each rule: (text_lines_tail: list[str], full_tail: str) -> Interaction | None


def _rule_numbered_choices(lines: list[str], _full: str) -> Interaction | None:
    """Detect a numbered menu like `1. Run tests` / `2) Skip`.

    Requires at least two consecutive numbered options near the end.
    """
    pat = re.compile(r"^\s*(?:[>❯*]\s*)?(\d+)[.)]\s+(.*\S)\s*$")
    choices: list[Choice] = []
    expected = None
    for ln in lines:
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
        expected += 1

    if len(choices) >= 2:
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
        prompt = nonblank[-1].strip()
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

    nonblank = _nonblank_tail(content.split("\n"))
    if not nonblank:
        return None
    last_line = nonblank[-1]
    last = last_line.strip()
    if not last.endswith("?"):
        return None
    # Don't steal a numbered option from the menu rule.
    if re.match(r"^\s*(?:[>❯*]\s*)?\d+[.)]", last_line):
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
    for ln in reversed(_nonblank_tail(lines)):
        if _QUESTION.match(ln):
            return ln.strip()
    # fall back to the last non-blank line that isn't itself a numbered option
    for ln in reversed(_nonblank_tail(lines)):
        if not re.match(r"^\s*(?:[>❯*]\s*)?\d+[.)]", ln):
            return ln.strip()
    return None


# Ordered most-specific first; the open-question rule is the generic fallback.
_RULES = [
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
