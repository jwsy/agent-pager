"""Stage-2 optional local-LLM analysis.

Talks to any OpenAI-compatible `/chat/completions` endpoint. The model is an
observer: it returns structured JSON describing whether the agent is waiting,
a short summary, and any visible choices. It never selects or submits anything.

Disabled by default. On any error it returns None so the caller can fall back
to raw terminal control.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

import httpx
from pydantic import BaseModel, Field, ValidationError

from ..config import LLMConfig
from ..models import Choice, Interaction, InteractionType

log = logging.getLogger("agent_pager.analyzer")

_SYSTEM_PROMPT = """\
You observe a terminal containing an interactive coding agent.

Determine whether the coding agent is currently waiting for human input.

If it is waiting:
1. Briefly summarize what the agent has done.
2. Identify the question being asked.
3. Extract visible choices exactly when possible.
4. Determine the exact input required to select each choice (e.g. "1", "y").

Do not invent choices. Do not answer the question yourself. Do not execute anything.

Return ONLY JSON matching this schema:
{
  "waiting": boolean,
  "summary": string | null,
  "question": string | null,
  "type": "multiple_choice" | "yes_no" | "free_text" | "keypress" | "unknown",
  "choices": [ { "input": string, "label": string } ],
  "confidence": number   // 0..1
}
"""


class _LLMChoice(BaseModel):
    input: str = Field(max_length=64)
    label: str = Field(max_length=200)


class LLMAnalysis(BaseModel):
    waiting: bool = False
    summary: str | None = None
    question: str | None = None
    type: str = "unknown"
    choices: list[_LLMChoice] = Field(default_factory=list)
    confidence: float = 0.0


class AnalysisResult(BaseModel):
    waiting: bool
    summary: str | None
    interaction: Interaction | None


def _to_interaction_type(raw: str) -> InteractionType:
    try:
        return InteractionType(raw)
    except ValueError:
        return InteractionType.unknown


class LocalAnalyzer:
    def __init__(self, cfg: LLMConfig, client: httpx.AsyncClient | None = None) -> None:
        self._cfg = cfg
        self._client = client  # injectable for tests

    @property
    def enabled(self) -> bool:
        return self._cfg.enabled

    async def analyze(self, terminal_text: str, agent_type: str) -> AnalysisResult | None:
        if not self._cfg.enabled:
            return None
        try:
            raw = await self._call_model(terminal_text, agent_type)
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            log.warning("LLM analysis failed: %s", exc)
            return None

        try:
            parsed = LLMAnalysis.model_validate(raw)
        except ValidationError as exc:
            log.warning("LLM returned invalid structure: %s", exc)
            return None

        interaction: Interaction | None = None
        if parsed.waiting:
            interaction = Interaction(
                type=_to_interaction_type(parsed.type),
                prompt=parsed.question,
                summary=parsed.summary,
                choices=[Choice(input=c.input, label=c.label) for c in parsed.choices],
                detected_at=datetime.now(timezone.utc),
                confidence=max(0.0, min(1.0, parsed.confidence)),
                source="llm",
            )
        return AnalysisResult(waiting=parsed.waiting, summary=parsed.summary, interaction=interaction)

    async def _call_model(self, terminal_text: str, agent_type: str) -> dict:
        headers = {"Content-Type": "application/json"}
        if self._cfg.api_key:
            headers["Authorization"] = f"Bearer {self._cfg.api_key}"
        payload = {
            "model": self._cfg.model,
            "messages": [
                {"role": "system", "content": _SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": (
                        f"Agent type: {agent_type}\n"
                        f"Terminal output:\n---\n{terminal_text}\n---"
                    ),
                },
            ],
            "temperature": 0,
            "response_format": {"type": "json_object"},
        }
        url = self._cfg.base_url.rstrip("/") + "/chat/completions"

        client = self._client
        owns_client = client is None
        if owns_client:
            client = httpx.AsyncClient(timeout=self._cfg.timeout_s)
        try:
            resp = await client.post(url, json=payload, headers=headers)
            resp.raise_for_status()
            data = resp.json()
        finally:
            if owns_client:
                await client.aclose()

        content = data["choices"][0]["message"]["content"]
        return json.loads(content)
