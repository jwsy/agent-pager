"""All tmux interaction is encapsulated here.

Commands are invoked via subprocess with an argument list (never a shell string),
so untrusted content can never be interpreted by a shell. Text sent to a pane is
passed literally with `send-keys -l -- TEXT`.

Methods are synchronous; the async poller calls them via `asyncio.to_thread` so
the event loop is never blocked.
"""

from __future__ import annotations

import shutil
import subprocess

from ..models import PaneInfo
from .keys import canonical_key

# A delimiter unlikely to appear in any field (unit separator).
_FS = "\x1f"

_PANE_FORMAT = _FS.join(
    [
        "#{session_name}",
        "#{window_index}",
        "#{pane_index}",
        "#{pane_pid}",
        "#{pane_current_command}",
        "#{pane_current_path}",
        "#{pane_dead}",
    ]
)
_PANE_FIELDS = 7


class TmuxError(RuntimeError):
    """A tmux command failed."""


class TmuxClient:
    def __init__(self, socket_name: str | None = None, binary: str = "tmux") -> None:
        self._socket = socket_name
        self._binary = binary

    # -- low level ---------------------------------------------------------

    def _base(self) -> list[str]:
        cmd = [self._binary]
        if self._socket:
            cmd += ["-L", self._socket]
        return cmd

    def _run(self, args: list[str], check: bool = True) -> subprocess.CompletedProcess[str]:
        proc = subprocess.run(
            self._base() + args,
            capture_output=True,
            text=True,
            check=False,
        )
        if check and proc.returncode != 0:
            raise TmuxError(
                f"tmux {' '.join(args)} failed ({proc.returncode}): {proc.stderr.strip()}"
            )
        return proc

    @staticmethod
    def available() -> bool:
        """True if a tmux binary is on PATH."""
        return shutil.which("tmux") is not None

    def server_running(self) -> bool:
        """True if the tmux server for this socket is up (has any sessions)."""
        proc = self._run(["list-sessions"], check=False)
        return proc.returncode == 0

    # -- discovery ---------------------------------------------------------

    def list_sessions(self) -> list[str]:
        proc = self._run(["list-sessions", "-F", "#{session_name}"], check=False)
        if proc.returncode != 0:
            return []
        return [line for line in proc.stdout.splitlines() if line]

    def list_panes(self) -> list[PaneInfo]:
        proc = self._run(["list-panes", "-a", "-F", _PANE_FORMAT], check=False)
        if proc.returncode != 0:
            return []
        panes: list[PaneInfo] = []
        for line in proc.stdout.splitlines():
            if not line:
                continue
            fields = line.split(_FS)
            if len(fields) != _PANE_FIELDS:
                continue
            panes.append(
                PaneInfo(
                    session_name=fields[0],
                    window_index=fields[1],
                    pane_index=fields[2],
                    pane_pid=fields[3],
                    pane_current_command=fields[4],
                    pane_current_path=fields[5],
                    pane_dead=fields[6] == "1",
                )
            )
        return panes

    def session_exists(self, name: str) -> bool:
        proc = self._run(["has-session", "-t", name], check=False)
        return proc.returncode == 0

    # -- capture -----------------------------------------------------------

    def capture(self, target: str, history_lines: int = 200) -> str:
        # `-e` preserves SGR escape sequences so the UI can render colors; the
        # detector strips them via normalize_terminal, so detection is unaffected.
        proc = self._run(
            ["capture-pane", "-p", "-e", "-S", f"-{history_lines}", "-t", target],
            check=False,
        )
        if proc.returncode != 0:
            raise TmuxError(f"capture failed for {target}: {proc.stderr.strip()}")
        return proc.stdout

    # -- input -------------------------------------------------------------

    def send_text(self, target: str, text: str) -> None:
        """Send literal text (no interpretation, no trailing Enter)."""
        # `-l` = literal; `--` ends option parsing so text starting with `-` is safe.
        self._run(["send-keys", "-t", target, "-l", "--", text])

    def send_key(self, target: str, key: str) -> None:
        """Send a single allowlisted special key (e.g. Enter, Escape, C-c)."""
        canonical = canonical_key(key)  # raises InvalidKeyError if not allowed
        self._run(["send-keys", "-t", target, canonical])

    def submit(self, target: str) -> None:
        """Press Enter."""
        self.send_key(target, "Enter")

    def set_option(self, target: str, name: str, value: str) -> None:
        """Set a tmux option on a target (e.g. a session user option `@ap_alert`).

        Used only for display metadata (never to send input). Argument list, no
        shell; `name` is a fixed literal from our own code, never user content.
        """
        self._run(["set-option", "-t", target, name, value])

    # -- lifecycle (used by tests and the wrappers' fallbacks) -------------

    def new_session(self, name: str, cwd: str | None = None, command: str | None = None) -> None:
        args = ["new-session", "-d", "-s", name]
        if cwd:
            args += ["-c", cwd]
        if command:
            args += [command]
        self._run(args)

    def kill_session(self, name: str) -> None:
        self._run(["kill-session", "-t", name], check=False)

    def respawn_pane(self, target: str, command: str, cwd: str | None = None) -> None:
        """Kill whatever runs in a pane and rerun `command` in the SAME pane.

        Used only by the explicit, user-initiated restart action. `-k` kills the
        running (or already-dead) pane's process first, then tmux re-execs the
        pane with `command` — the tmux session/window/pane (and its name) all
        survive, so the poller keeps tracking the same session. `command` is a
        fixed, agent-derived string from our own code, never raw user content.
        """
        args = ["respawn-pane", "-k", "-t", target]
        if cwd:
            args += ["-c", cwd]
        args.append(command)
        self._run(args)
