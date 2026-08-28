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


class NtfyNotifier:
    def __init__(self, cfg: NtfyConfig, client: httpx.AsyncClient | None = None) -> None:
        self._cfg = cfg
        self._client = client  # injectable for tests

    @property
    def enabled(self) -> bool:
        return self._cfg.enabled and bool(self._cfg.topic)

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
        msg = interaction.summary or interaction.prompt or "Waiting for input."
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
        if self._cfg.click_url:
            headers["Click"] = self._cfg.click_url
        if self._cfg.token:
            headers["Authorization"] = f"Bearer {self._cfg.token}"
        return title, body, headers

    def _render_idle(self, session: AgentSession) -> tuple[str, str, dict[str, str]]:
        repo = session.repo_name or session.id
        title = _ascii(f"{repo} ({session.agent_type.value}) finished")[:_MAX_TITLE]
        body = (session.summary or "Turn complete — awaiting your input.")[:_MAX_BODY]

        headers: dict[str, str] = {
            "Title": title,
            "Priority": self._cfg.priority,
            "Tags": _ascii(f"white_check_mark,{session.agent_type.value}"),
        }
        if self._cfg.click_url:
            headers["Click"] = self._cfg.click_url
        if self._cfg.token:
            headers["Authorization"] = f"Bearer {self._cfg.token}"
        return title, body, headers
