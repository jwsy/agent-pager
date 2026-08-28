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


def test_numbered_choices_with_paren_and_marker():
    text = "❯ 1) Yes\n  2) No\n"
    result = det.detect(text, "claude")
    assert result is not None
    assert result.type == InteractionType.multiple_choice
    assert result.choices[0].label == "Yes"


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
