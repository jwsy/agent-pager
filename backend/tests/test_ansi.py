from app.services.ansi import (
    ansi_to_html,
    normalize_terminal,
    strip_ansi,
    strip_input_box,
    strip_menu_chrome,
    to_html,
)


def test_strip_csi_color_codes():
    raw = "\x1b[31mred\x1b[0m normal"
    assert strip_ansi(raw) == "red normal"


def test_strip_osc_sequence():
    raw = "\x1b]0;window title\x07hello"
    assert strip_ansi(raw) == "hello"


def test_preserves_newlines_and_indentation():
    raw = "line1\n    indented\nline3"
    assert strip_ansi(raw) == "line1\n    indented\nline3"


def test_normalizes_crlf():
    assert strip_ansi("a\r\nb\rc") == "a\nb\nc"


def test_removes_stray_control_chars_but_keeps_tab():
    raw = "col1\tcol2\x00\x07end"
    out = strip_ansi(raw)
    assert "\t" in out
    assert "\x00" not in out and "\x07" not in out


def test_normalize_trims_trailing_blank_lines():
    assert normalize_terminal("hello\n\n\n") == "hello"


def test_to_html_escapes():
    assert to_html("<script>&") == "&lt;script&gt;&amp;"


def test_ansi_to_html_basic_color():
    out = ansi_to_html("\x1b[35mpurple\x1b[0m plain")
    assert '<span class="ansi-fg-magenta">purple</span>' in out
    assert out.endswith("plain")


def test_ansi_to_html_bright_and_attrs():
    out = ansi_to_html("\x1b[1;92mok\x1b[0m")
    assert "ansi-bold" in out and "ansi-fg-bright-green" in out


def test_ansi_to_html_truecolor_uses_integer_rgb():
    out = ansi_to_html("\x1b[38;2;10;20;30mx\x1b[0m")
    assert 'style="color:rgb(10,20,30)"' in out


def test_ansi_to_html_escapes_untrusted_text():
    # Angle brackets in terminal text must never become markup.
    out = ansi_to_html("\x1b[31m<script>\x1b[0m")
    assert "<script>" not in out
    assert "&lt;script&gt;" in out


def test_ansi_to_html_strips_non_sgr_and_control():
    # Cursor moves (non-SGR CSI) and OSC titles are dropped, text preserved.
    out = ansi_to_html("\x1b]0;title\x07\x1b[2Jhello\x1b[K")
    assert out == "hello"


def test_ansi_to_html_trims_trailing_blank_lines():
    assert ansi_to_html("hi\n\n\n") == "hi"


def test_strip_input_box_removes_prompt_composer():
    rule = "─" * 40
    text = f"last message line\nmore output\n{rule}\n❯ \n{rule}\n? for shortcuts"
    assert strip_input_box(text) == "last message line\nmore output"


def test_strip_input_box_handles_bordered_box():
    text = "hello\n╭" + "─" * 20 + "╮\n│ > type here          │\n╰" + "─" * 20 + "╯"
    assert strip_input_box(text) == "hello"


def test_strip_input_box_keeps_bare_prompt_without_border():
    # A plain shell prompt with no rule line above it must be left intact.
    text = "$ echo hi\nhi\n> "
    assert strip_input_box(text) == text


def test_strip_input_box_noop_without_prompt():
    text = "just\nsome\noutput"
    assert strip_input_box(text) == text


def test_strip_input_box_ignores_prompt_like_message_content():
    # A '>' quote high in the buffer (not bracketed by a box at the tail) stays.
    text = "> quoted early\nreal work happening\nstill working"
    assert strip_input_box(text) == text


def test_strip_input_box_keeps_menu_options_below_active_row():
    # A selection menu (AskUserQuestion) has an active row marked with "❯" but
    # only a blank line above it — not a composer box. Its options must NOT be
    # deleted, or the phone shows the question with no choices under it.
    text = (
        "Where should this go?\n"
        "\n"
        "❯ 1. New private GitHub repo\n"
        "  2. Keep local only\n"
        "  3. New public GitHub repo\n"
        "\n"
        "Enter to select · ↑/↓ to navigate · Esc to cancel"
    )
    assert strip_input_box(text) == text


def test_strip_menu_chrome_drops_rules_but_keeps_pointer():
    # Mirrors the batch-decision widget: stacked full-width rule lines plus a
    # "❯" pointer row. Rules are chrome and dropped; the pointer is kept because
    # it shows which option is selected (navigation feedback).
    rule = "─" * 60
    text = (
        "let me lock the two decisions that are yours to make:\n"
        f"{rule}\n{rule}\n{rule}\n"
        "❯ dsp02 IP  ☐ Bundle  ✓ Submit\n"
        "Which static IP should dsp02 use?"
    )
    assert strip_menu_chrome(text) == (
        "let me lock the two decisions that are yours to make:\n"
        "❯ dsp02 IP  ☐ Bundle  ✓ Submit\n"
        "Which static IP should dsp02 use?"
    )


def test_strip_input_box_keeps_full_selection_menu_with_rule_separator():
    # AskUserQuestion menus put a full-width rule above the last ("Chat about
    # this") option and end with a nav footer. That rule must not be mistaken for
    # a composer border — the whole menu, pointer, and footer must survive.
    rule = "─" * 80
    text = (
        "How should I scope the commit?\n"
        "  1. Two commits\n"
        "  2. One commit\n"
        "  5. Type something.\n"
        f"{rule}\n"
        "❯ 6. Chat about this\n"
        "Enter to select · ↑/↓ to navigate · Esc to cancel"
    )
    from app.services.ansi import strip_menu_chrome
    out = strip_menu_chrome(strip_input_box(text))
    assert "❯ 6. Chat about this" in out
    assert "to navigate" in out
    assert rule not in out  # the rule line is still dropped as chrome


def test_strip_menu_chrome_keeps_markdown_hr_and_em_dashes():
    # ASCII "---", an em-dash line, and a bullet must survive — only box-drawing
    # rules (U+2500 family) are chrome.
    text = "intro\n---\n— an aside —\n· a point\nbody"
    assert strip_menu_chrome(text) == text


def test_strip_menu_chrome_keeps_short_pure_rules():
    # A short pure box-rule (below the length threshold) is treated as content,
    # not full-width chrome, and is left alone.
    text = "before\n───\nafter"
    assert strip_menu_chrome(text) == text


def test_strip_menu_chrome_noop_on_plain_text():
    text = "just\nsome\noutput"
    assert strip_menu_chrome(text) == text
