"""Push notifications via ntfy (https://ntfy.sh or self-hosted).

A thin, best-effort sender: it POSTs a short message to `{server}/{topic}` when a
session enters a new waiting interaction. It is an *observer* of state, exactly
like the LLM analyzer — it never sends input to a session or influences control
flow. Any failure is logged and swallowed so notification problems can never
break the poll loop.

Disabled by default; see `NtfyConfig`.
"""

from __future__ import annotations

import logging
from urllib.parse import quote

import httpx

from ..config import NtfyConfig
from ..models import AgentSession, Interaction

log = logging.getLogger("agent_pager.notifier")

# ntfy carries metadata in HTTP headers, which httpx encodes as latin-1. Keep
# header values (title/tags) ASCII-safe; the rich body goes in the UTF-8 payload.
_MAX_TITLE = 120
_MAX_BODY = 800


def _ascii(text: str) -> str:
    return text.encode("ascii", "replace").decode("ascii")


# Box-drawing glyphs that make up widget borders / horizontal rules. A line that
# is nothing but these is chrome, not a message — on a phone one long rule wraps
# into many lines, so we drop such lines to never send a push that's "just lines".
_SEP_CHARS = frozenset("─━═╌╍┄┅┈┉╭╮╰╯┌┐└┘├┤┬┴┼│┃║╔╗╚╝╠╣╦╩╬▁▔")


def _clean(text: str) -> str:
    """Strip pure box-drawing / horizontal-rule lines from notification text."""
    kept = []
    for ln in text.split("\n"):
        compact = ln.strip().replace(" ", "")
        if compact and all(c in _SEP_CHARS for c in compact):
            continue
        kept.append(ln)
    return "\n".join(kept).strip()


class NtfyNotifier:
    def __init__(self, cfg: NtfyConfig, client: httpx.AsyncClient | None = None) -> None:
        self._cfg = cfg
        self._client = client  # injectable for tests

    @property
    def enabled(self) -> bool:
        return self._cfg.enabled and bool(self._cfg.topic)

    def _click(self, session: AgentSession) -> str | None:
        """A tap target for the push: deep-link to this session in the PWA.

        Uses `app_url` (the PWA's externally-reachable base) to build
        `{app_url}/#/session/<id>`, matching the frontend hash route so the phone
        opens straight to that session. Falls back to a static `click_url` if set,
        else no click action.
        """
        if self._cfg.app_url:
            base = self._cfg.app_url.rstrip("/")
            return f"{base}/#/session/{quote(session.id, safe='')}"
        return self._cfg.click_url or None

    async def notify(self, session: AgentSession, interaction: Interaction) -> bool:
        """Send an interaction (prompt/menu) notification.

        Returns True on success, False otherwise. Never raises: transport/HTTP
        errors are logged and reported as False.
        """
        if not self.enabled:
            return False
        title, body, headers = self._render(session, interaction)
        return await self._post(session, title, body, headers)

    async def notify_idle(self, session: AgentSession) -> bool:
        """Send a "turn complete" notification (agent finished, awaiting input).

        Same contract as `notify`: returns True/False, never raises.
        """
        if not self.enabled:
            return False
        title, body, headers = self._render_idle(session)
        return await self._post(session, title, body, headers)

    async def _post(
        self, session: AgentSession, title: str, body: str, headers: dict[str, str]
    ) -> bool:
        url = self._cfg.server.rstrip("/") + "/" + self._cfg.topic.lstrip("/")

        client = self._client
        owns_client = client is None
        if owns_client:
            client = httpx.AsyncClient(timeout=self._cfg.timeout_s)
        try:
            resp = await client.post(url, content=body.encode("utf-8"), headers=headers)
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            # Never log the token; headers are not included in the message.
            log.warning("ntfy notification failed for %s: %s", session.id, exc)
            return False
        finally:
            if owns_client:
                await client.aclose()

        log.info("ntfy notification sent for %s (title=%r)", session.id, title)
        return True

    def _render(
        self, session: AgentSession, interaction: Interaction
    ) -> tuple[str, str, dict[str, str]]:
        repo = session.repo_name or session.id
        title = _ascii(f"{repo} ({session.agent_type.value}) needs input")[:_MAX_TITLE]

        lines: list[str] = []
        msg = _clean(interaction.summary or interaction.prompt or "") or "Waiting for input."
        lines.append(msg)
        if interaction.choices:
            lines.append("")
            for c in interaction.choices:
                lines.append(f"{c.input}) {c.label}")
        body = "\n".join(lines)[:_MAX_BODY] or "Waiting for input."

        headers: dict[str, str] = {
            "Title": title,
            "Priority": self._cfg.priority,
            "Tags": _ascii(f"robot,{session.agent_type.value}"),
        }
        click = self._click(session)
        if click:
            headers["Click"] = click
        if self._cfg.token:
            headers["Authorization"] = f"Bearer {self._cfg.token}"
        return title, body, headers

    def _render_idle(self, session: AgentSession) -> tuple[str, str, dict[str, str]]:
        repo = session.repo_name or session.id
        title = _ascii(f"{repo} ({session.agent_type.value}) finished")[:_MAX_TITLE]
        body = (_clean(session.summary or "") or "Turn complete — awaiting your input.")[:_MAX_BODY]

        headers: dict[str, str] = {
            "Title": title,
            "Priority": self._cfg.priority,
            "Tags": _ascii(f"white_check_mark,{session.agent_type.value}"),
        }
        click = self._click(session)
        if click:
            headers["Click"] = click
        if self._cfg.token:
            headers["Authorization"] = f"Bearer {self._cfg.token}"
        return title, body, headers
