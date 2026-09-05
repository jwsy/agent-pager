import subprocess

from app.services.tmux import TmuxClient


def _completed(stdout: str, returncode: int = 0):
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr="")


def test_list_panes_parses_fields(monkeypatch):
    client = TmuxClient()
    fs = "\x1f"
    row = fs.join(["codex-my-api-a1b2c3", "0", "1", "12345", "node", "/Users/x/my-api", "0"])
    dead = fs.join(["claude-x-b2c3d4", "0", "0", "222", "bash", "/Users/x/y", "1"])
    monkeypatch.setattr(client, "_run", lambda args, check=True: _completed(row + "\n" + dead + "\n"))

    panes = client.list_panes()
    assert len(panes) == 2
    p = panes[0]
    assert p.session_name == "codex-my-api-a1b2c3"
    assert p.pane_current_command == "node"
    assert p.pane_current_path == "/Users/x/my-api"
    assert p.target == "codex-my-api-a1b2c3:0.1"
    assert p.pane_dead is False
    assert panes[1].pane_dead is True  # "#{pane_dead}" == "1"


def test_list_panes_skips_malformed_rows(monkeypatch):
    client = TmuxClient()
    monkeypatch.setattr(client, "_run", lambda args, check=True: _completed("bad|row\n\n"))
    assert client.list_panes() == []


def test_list_sessions_empty_when_no_server(monkeypatch):
    client = TmuxClient()
    monkeypatch.setattr(client, "_run", lambda args, check=True: _completed("", returncode=1))
    assert client.list_sessions() == []


def test_socket_name_in_base():
    client = TmuxClient(socket_name="agent-pager-test")
    assert client._base()[:3] == ["tmux", "-L", "agent-pager-test"]
