"""Normalize raw terminal captures into safe, readable text.

`tmux capture-pane` may include ANSI escape sequences. We strip them so they
can never affect the web client, while preserving line breaks and indentation.
HTML escaping is applied separately at render time (the frontend inserts text
via textContent, but we also expose a helper for server-side rendering).
"""

from __future__ import annotations

import html
import re

# CSI sequences: ESC [ ... final-byte
_CSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
# OSC sequences: ESC ] ... (BEL | ESC \)
_OSC = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
# Other single escape sequences: ESC followed by a single char, or ESC ( / ) charset
_ESC_SIMPLE = re.compile(r"\x1b[@-Z\\-_]|\x1b[()][0-9A-Za-z]")
# Remaining control chars except tab and newline.
_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def strip_ansi(text: str) -> str:
    """Remove ANSI/OSC escape sequences and stray control characters."""
    text = _OSC.sub("", text)
    text = _CSI.sub("", text)
    text = _ESC_SIMPLE.sub("", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = _CTRL.sub("", text)
    return text


def normalize_terminal(raw: str) -> str:
    """Full normalization: strip escapes, drop trailing blank lines."""
    cleaned = strip_ansi(raw)
    lines = cleaned.split("\n")
    while lines and lines[-1].strip() == "":
        lines.pop()
    return "\n".join(lines)


# Characters that make up an agent CLI's input-box border / rule lines.
_BOX_CHARS = frozenset("─━═╌╍┄┅┈┉╭╮╰╯┌┐└┘├┤┬┴┼│┃║╔╗╚╝╠╣╦╩╬▁▔—-·")
# A prompt line: first visible glyph is a prompt marker (optionally after a
# vertical box border), e.g. "❯", "│ > ", "› ".
_PROMPT_LINE = re.compile(r"^\s*[│┃]?\s*[❯›»>]")
# The footer of an interactive selection menu (AskUserQuestion and friends).
# Its presence means the tail is a menu the user must read/navigate — not a
# composer input box — so we must not strip it as chrome.
_MENU_FOOTER = re.compile(r"↑/↓|to navigate|to select", re.I)


def _is_box_line(vis: str) -> bool:
    """True for blank lines and lines made mostly of box-drawing/rule chars."""
    s = vis.strip()
    if not s:
        return True
    box = sum(1 for c in s if c in _BOX_CHARS)
    return box >= max(4, int(len(s) * 0.6))


def strip_input_box(text: str) -> str:
    """Remove the agent's trailing input-composer box for display.

    Coding-agent CLIs draw an input box at the bottom of the screen (a "❯"
    prompt bracketed by horizontal rule lines). It carries no message content
    and eats vertical space, so we drop it from what the phone renders. This is
    display-only; detection still runs on the full buffer.

    Conservative by design: we only strip when a prompt line has a real
    box-drawing *border* directly above it (blank lines alone don't count), so a
    bare shell "> " prompt, a message line, or a selection menu's active row
    ("❯ 1. …" with only a blank line above it) is left intact — deleting a menu's
    options would hide the very choices the user needs to see. Handles input
    carrying escape sequences (classification uses the visible text; the returned
    lines keep their original escapes).
    """
    lines = text.split("\n")
    n = len(lines)
    # If the tail is an interactive selection menu (has a nav footer), it's not a
    # composer box — leave every option and the footer intact so the phone can
    # show and navigate the choices.
    tail = "\n".join(lines[max(0, n - 16):])
    if _MENU_FOOTER.search(strip_ansi(tail)):
        return text
    # Find the last prompt line within the tail of the buffer.
    prompt_idx = None
    for idx in range(n - 1, max(-1, n - 16), -1):
        if _PROMPT_LINE.search(strip_ansi(lines[idx])):
            prompt_idx = idx
            break
    if prompt_idx is None:
        return text

    # Walk upward over the box border / blank lines to find the top of the box,
    # tracking whether we crossed a *real* border (not just blank lines).
    top = prompt_idx
    k = prompt_idx - 1
    saw_border = False
    while k >= 0 and _is_box_line(strip_ansi(lines[k])):
        if strip_ansi(lines[k]).strip():  # non-blank => an actual rule/border
            saw_border = True
        top = k
        k -= 1

    # Require a real border above the prompt; a prompt with only blank lines
    # above it (e.g. a menu's active-choice row) is content, not a composer box.
    if top == prompt_idx or not saw_border:
        return text

    return "\n".join(lines[:top]).rstrip("\n ")


# Box-drawing *horizontal* rules an agent CLI draws around its composer and
# menu/decision widgets. Deliberately excludes ASCII "-", em/en dashes, and "·"
# (all of which appear in real message text) — only true box-drawing glyphs.
_RULE_CHARS = frozenset("─━═╌╍┄┅┈┉▁▔")
# A pure rule shorter than this is treated as message content, not chrome.
_MIN_RULE_LEN = 8


def _is_rule_line(vis: str) -> bool:
    """True for a line made solely of box-drawing horizontal rules (+ spaces)."""
    compact = vis.strip().replace(" ", "")
    return len(compact) >= _MIN_RULE_LEN and all(c in _RULE_CHARS for c in compact)


def strip_menu_chrome(text: str) -> str:
    """Display-only: drop full-width rule lines drawn around menu/decision widgets.

    Coding-agent CLIs draw full-width horizontal rules around their input
    composer and around menu/decision widgets, which render as a stack of
    horizontal lines on the phone. Those are pure chrome, so we drop them.

    The active-row "❯" pointer is deliberately KEPT: it's the only marker of
    which option is currently selected, so removing it would hide navigation
    feedback (pressing ↑/↓ moves the pointer — the user needs to see it move).

    Surgical by design: only box-drawing horizontal rules (U+2500 family) are
    removed — never ASCII "-", so markdown "---" and em-dashes in agent messages
    survive. This is display-only; detection still runs on the full buffer, so
    answer choices are unaffected.
    """
    kept = [ln for ln in text.split("\n") if not _is_rule_line(strip_ansi(ln))]
    return "\n".join(kept)


def to_html(text: str) -> str:
    """HTML-escape already-normalized terminal text for safe embedding."""
    return html.escape(text, quote=True)


# ---- ANSI -> HTML (colorized, but still fully escaped) -------------------
#
# For display we preserve SGR colors/attributes by translating them into a
# *fixed*, safe set of `<span>` wrappers: the literal text is always HTML
# escaped, class names come from a closed set, and the only dynamic values are
# integers we compute ourselves (rgb components). Untrusted content can never
# become markup or an attribute value. Detection/hashing still uses the plain
# `normalize_terminal` output above — this is display-only.

# CSI SGR (colour/attribute) sequences: ESC [ ... m
_SGR = re.compile(r"\x1b\[([0-9;]*)m")

_BASIC_NAMES = {
    0: "black", 1: "red", 2: "green", 3: "yellow",
    4: "blue", 5: "magenta", 6: "cyan", 7: "white",
}


def _xterm256_rgb(n: int) -> tuple[int, int, int]:
    """Map an xterm 256-color index to an (r, g, b) triple."""
    if n < 16:  # the 16 base colors — approximate with standard values
        base = [
            (0, 0, 0), (205, 0, 0), (0, 205, 0), (205, 205, 0),
            (0, 0, 238), (205, 0, 205), (0, 205, 205), (229, 229, 229),
            (127, 127, 127), (255, 0, 0), (0, 255, 0), (255, 255, 0),
            (92, 92, 255), (255, 0, 255), (0, 255, 255), (255, 255, 255),
        ]
        return base[n]
    if n < 232:  # 6x6x6 color cube
        n -= 16
        steps = [0, 95, 135, 175, 215, 255]
        return steps[(n // 36) % 6], steps[(n // 6) % 6], steps[n % 6]
    # 24-step grayscale ramp
    g = 8 + (n - 232) * 10
    return g, g, g


class _SgrState:
    """Current SGR attributes, translated into span classes/inline styles."""

    __slots__ = ("bold", "dim", "italic", "underline", "fg", "bg")

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.bold = self.dim = self.italic = self.underline = False
        self.fg: tuple | None = None
        self.bg: tuple | None = None

    @property
    def active(self) -> bool:
        return bool(
            self.bold or self.dim or self.italic or self.underline
            or self.fg or self.bg
        )

    def _color_css(self, color: tuple, prop: str) -> str | None:
        kind = color[0]
        if kind == "rgb":
            r, g, b = color[1]
            return f"{prop}:rgb({r},{g},{b})"
        if kind == "256":
            r, g, b = _xterm256_rgb(color[1])
            return f"{prop}:rgb({r},{g},{b})"
        return None  # basic colors are handled via classes

    def span_attrs(self) -> str:
        classes: list[str] = []
        styles: list[str] = []
        if self.bold:
            classes.append("ansi-bold")
        if self.dim:
            classes.append("ansi-dim")
        if self.italic:
            classes.append("ansi-italic")
        if self.underline:
            classes.append("ansi-underline")
        if self.fg is not None:
            if self.fg[0] == "basic":
                classes.append(f"ansi-fg-{self.fg[1]}")
            else:
                s = self._color_css(self.fg, "color")
                if s:
                    styles.append(s)
        if self.bg is not None:
            if self.bg[0] == "basic":
                classes.append(f"ansi-bg-{self.bg[1]}")
            else:
                s = self._color_css(self.bg, "background-color")
                if s:
                    styles.append(s)
        attr = ""
        if classes:
            attr += f' class="{" ".join(classes)}"'
        if styles:
            attr += f' style="{";".join(styles)}"'
        return attr


def _apply_sgr(codes: str, st: _SgrState) -> None:
    nums = [int(p) if p.isdigit() else 0 for p in (codes.split(";") if codes else ["0"])]
    if not nums:
        nums = [0]
    i = 0
    while i < len(nums):
        n = nums[i]
        if n == 0:
            st.reset()
        elif n == 1:
            st.bold = True
        elif n == 2:
            st.dim = True
        elif n == 3:
            st.italic = True
        elif n == 4:
            st.underline = True
        elif n == 22:
            st.bold = st.dim = False
        elif n == 23:
            st.italic = False
        elif n == 24:
            st.underline = False
        elif n == 39:
            st.fg = None
        elif n == 49:
            st.bg = None
        elif 30 <= n <= 37:
            st.fg = ("basic", _BASIC_NAMES[n - 30])
        elif 90 <= n <= 97:
            st.fg = ("basic", f"bright-{_BASIC_NAMES[n - 90]}")
        elif 40 <= n <= 47:
            st.bg = ("basic", _BASIC_NAMES[n - 40])
        elif 100 <= n <= 107:
            st.bg = ("basic", f"bright-{_BASIC_NAMES[n - 100]}")
        elif n in (38, 48):
            prop = "fg" if n == 38 else "bg"
            if i + 2 < len(nums) and nums[i + 1] == 5:
                setattr(st, prop, ("256", nums[i + 2]))
                i += 2
            elif i + 4 < len(nums) and nums[i + 1] == 2:
                setattr(st, prop, ("rgb", (nums[i + 2], nums[i + 3], nums[i + 4])))
                i += 4
        i += 1


def ansi_to_html(raw: str) -> str:
    """Convert a raw terminal capture (with SGR escapes) into safe HTML.

    OSC/charset/other escapes and stray control chars are dropped; SGR color and
    attribute runs become `<span>`s; all literal text is HTML-escaped. Suitable
    for insertion via `innerHTML` — no untrusted markup or attributes can leak.
    """
    text = _OSC.sub("", raw)
    text = _ESC_SIMPLE.sub("", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")

    out: list[str] = []
    st = _SgrState()
    pos = 0
    for m in _SGR.finditer(text):
        chunk = text[pos:m.start()]
        if chunk:
            out.append(_emit_chunk(chunk, st))
        _apply_sgr(m.group(1), st)
        pos = m.end()
    tail = text[pos:]
    if tail:
        out.append(_emit_chunk(tail, st))

    html_out = "".join(out)
    # Match normalize_terminal: drop trailing blank lines.
    return html_out.rstrip("\n ")


def _emit_chunk(chunk: str, st: _SgrState) -> str:
    # Strip any non-SGR CSI and remaining control chars from the visible text.
    chunk = _CSI.sub("", chunk)
    chunk = _CTRL.sub("", chunk)
    if not chunk:
        return ""
    esc = html.escape(chunk, quote=True)
    if not st.active:
        return esc
    return f"<span{st.span_attrs()}>{esc}</span>"
