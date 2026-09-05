from app.models import InteractionType
from app.services.detector import InteractionDetector, interaction_fingerprint

det = InteractionDetector()


def test_numbered_choices():
    text = (
        "Implemented the endpoint.\n"
        "Would you like me to run the tests?\n"
        "\n"
        "  1. Run tests\n"
        "  2. Skip\n"
        "\n"
    )
    result = det.detect(text, "codex")
    assert result is not None
    assert result.type == InteractionType.multiple_choice
    assert [c.input for c in result.choices] == ["1", "2"]
    assert result.choices[0].label == "Run tests"
    assert result.prompt and "run the tests" in result.prompt.lower()
    assert result.arrow_navigable is False  # number-typeable menu, no nav footer


def test_numbered_choices_with_paren_and_marker():
    text = "❯ 1) Yes\n  2) No\n"
    result = det.detect(text, "claude")
    assert result is not None
    assert result.type == InteractionType.multiple_choice
    assert result.choices[0].label == "Yes"


def test_selection_menu_with_descriptions_and_pointer():
    # Claude Code's AskUserQuestion: each option carries a wrapped description
    # line, the active row has a "❯" pointer, a rule separates the last option,
    # and a nav footer closes it. The older numbered-choices rule resets on the
    # description lines; the selection-menu rule tolerates them.
    text = (
        " Commit scope\n"
        "\n"
        "How should I scope the commit(s) on feat/gateway-mailpit?\n"
        "\n"
        "  1. Two commits (Recommended)\n"
        "     Commit 1: the domain work. Commit 2: the Headlamp app.\n"
        "  2. One commit, everything\n"
        "     Single commit with all changes together.\n"
        "  3. Headlamp only\n"
        "     Commit just the Headlamp work.\n"
        "  5. Type something.\n"
        "─" * 60 + "\n"
        "❯ 6. Chat about this\n"
        "Enter to select · ↑/↓ to navigate · Esc to cancel\n"
    )
    result = det.detect(text, "claude")
    assert result is not None
    assert result.type == InteractionType.multiple_choice
    assert [c.input for c in result.choices] == ["1", "2", "3", "5", "6"]
    assert result.choices[0].label == "Two commits (Recommended)"
    assert result.choices[-1].label == "Chat about this"
    assert result.prompt == "How should I scope the commit(s) on feat/gateway-mailpit?"
    assert result.arrow_navigable is True  # driven by ↑/↓ + Enter


def test_selection_menu_needs_two_options():
    # Footer present but only one option -> not a menu.
    text = "Pick one:\n  1. Only choice\nEnter to select · ↑/↓ to navigate\n"
    result = det.detect(text, "claude")
    assert result is None or result.type != InteractionType.multiple_choice


def test_yes_no_parenthetical():
    result = det.detect("Do you want to proceed? (y/n)", "codex")
    assert result is not None
    assert result.type == InteractionType.yes_no
    assert [c.input for c in result.choices] == ["y", "n"]


def test_press_enter():
    result = det.detect("All done.\nPress Enter to continue", "shell")
    assert result is not None
    assert result.type == InteractionType.keypress


def test_no_interaction_on_plain_output():
    assert det.detect("just some logs\nrunning build...\ncompiled ok", "codex") is None


def test_open_question_at_composer_is_free_text():
    rule = "─" * 60
    text = (
        "Here's the quick-start guide for gitops-argocd-gitea.\n"
        "Want me to trim any part into a shorter quick-start, or expand a section?\n"
        f"{rule}\n"
        "❯ \n"
        f"{rule}\n"
    )
    result = det.detect(text, "codex")
    assert result is not None
    assert result.type == InteractionType.free_text
    assert result.choices == []
    assert result.prompt and result.prompt.endswith("expand a section?")


def test_open_question_requires_a_composer_prompt():
    # A trailing '?' with no interactive composer on screen must not be flagged.
    assert det.detect("Some notes.\nWant me to expand this?", "shell") is None


def test_open_question_yields_to_menu_and_yes_no():
    # When a menu or yes/no is present, those still win over the generic rule.
    menu = "Pick one?\n❯ 1) Yes\n  2) No\n"
    assert det.detect(menu, "claude").type == InteractionType.multiple_choice


def test_single_number_is_not_a_menu():
    assert det.detect("Step 1. do the thing and finish", "codex") is None


def test_fingerprint_stability_and_sensitivity():
    a = interaction_fingerprint("s1", "Run tests?", ["1", "2"])
    b = interaction_fingerprint("s1", "run   tests?", ["1", "2"])  # whitespace/case normalized
    c = interaction_fingerprint("s1", "Run tests?", ["1", "2", "3"])
    assert a == b
    assert a != c


# --- agent chrome filtering (Claude Code tips / status footers) -----------

_BOX = "╭──────────╮\n│ > │\n╰──────────╯\n"


def test_ignores_agent_chrome_question():
    """A rotating "Tip: …?" hint next to the composer is not the agent's prompt."""
    text = (
        "Done applying the patch.\n"
        "⎿ Tip: Did you know you can drag and drop image files into your terminal?\n"
        + _BOX
    )
    assert det.detect(text, "claude") is None


def test_detects_real_question_buried_under_chrome():
    """The real trailing question is found even when chrome lines follow it."""
    text = (
        "Want me to save that as a note so it's the default going forward?\n"
        "✻ Cooked for 23s · done 3:25 PM · 1 shell still running\n"
        "⎿ Tip: Did you know you can drag and drop image files into your terminal?\n"
        + _BOX
    )
    result = det.detect(text, "claude")
    assert result is not None
    assert result.type == InteractionType.free_text
    assert result.prompt == "Want me to save that as a note so it's the default going forward?"


def test_open_question_ignores_single_word_fragment():
    """A bare fragment like "file?" is not treated as an open question."""
    text = "file?\n" + _BOX
    assert det.detect(text, "claude") is None


def test_user_input_on_composer_line_is_not_a_question():
    """The user's own submitted text (on a "❯ …?" line) must never be detected."""
    # Echoed input while the agent is still working.
    working = (
        "✻ Brewed for 1m 42s · done 3:43 PM · 2 shells still running\n"
        "\n"
        "❯ uhh did we go over?\n"
        "\n"
        "◉ Let me check the current state before answering:\n"
        "✻ Percolating… (21s · ↓ 725 tokens)\n"
    )
    assert det.detect(working, "claude") is None

    # And the instant after submit, when the "❯ …?" line is last on screen.
    just_submitted = "earlier agent output\n\n❯ uhh did we go over?\n"
    assert det.detect(just_submitted, "claude") is None


def test_separator_lines_are_not_used_as_prompt():
    """A box-drawing horizontal rule must never be picked as the question."""
    text = (
        "Where things stand:\n"
        "────────────────────────────────────────────\n"
        "1) Gitea on the box has the two deploy commits.\n"
        "2) Your Mac copy has the same edits, uncommitted.\n"
        "────────────────────────────────────────────\n"
        "Which path do you want to take?\n"
    )
    result = det.detect(text, "claude")
    assert result is not None
    assert [c.input for c in result.choices] == ["1", "2"]
    assert result.prompt == "Which path do you want to take?"
