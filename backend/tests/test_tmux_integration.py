"""Integration tests against a REAL tmux server on a dedicated socket.

Uses `tmux -L agent-pager-test` so it never touches the user's normal sessions.
Skipped automatically when tmux is not installed.
"""

import time

import pytest

from app.services.tmux import TmuxClient

pytestmark = pytest.mark.skipif(not TmuxClient.available(), reason="tmux not installed")

SOCKET = "agent-pager-test"


@pytest.fixture
def tmux():
    client = TmuxClient(socket_name=SOCKET)
    yield client
    # Tear down the whole isolated server.
    import subprocess

    subprocess.run(["tmux", "-L", SOCKET, "kill-server"], capture_output=True)


def test_create_capture_send_kill(tmux):
    name = "shell-itest-000000"

    # Run a shell that echoes anything typed, so we can verify input arrives.
    tmux.new_session(name, cwd="/tmp", command="cat")
    assert tmux.session_exists(name)

    # It should show up in discovery.
    names = [p.session_name for p in tmux.list_panes()]
    assert name in names

    target = f"{name}:0.0"
    tmux.send_text(target, "hello-from-test")
    tmux.submit(target)  # Enter -> cat echoes the line back

    # Give tmux a moment to render.
    deadline = time.time() + 3
    captured = ""
    while time.time() < deadline:
        captured = tmux.capture(target, history_lines=50)
        if "hello-from-test" in captured:
            break
        time.sleep(0.1)

    assert "hello-from-test" in captured

    tmux.kill_session(name)
    assert not tmux.session_exists(name)


def test_special_key_send(tmux):
    name = "shell-itest-111111"
    tmux.new_session(name, cwd="/tmp", command="cat")
    target = f"{name}:0.0"
    # C-c should terminate cat; the pane command should no longer be `cat`.
    tmux.send_key(target, "C-c")
    time.sleep(0.3)
    tmux.kill_session(name)
