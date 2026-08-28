"""A tiny in-process pub/sub bus for pushing events to WebSocket clients.

Subscribers get an asyncio.Queue. Slow or dead subscribers are dropped rather
than allowed to block the publisher.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from typing import Any

log = logging.getLogger("agent_pager.events")


class EventBus:
    def __init__(self, max_queue: int = 100) -> None:
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()
        self._max_queue = max_queue

    async def publish(self, event: dict[str, Any]) -> None:
        for q in list(self._subscribers):
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                log.warning("dropping event for slow subscriber: %s", event.get("type"))

    @asynccontextmanager
    async def subscribe(self):
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=self._max_queue)
        self._subscribers.add(q)
        try:
            yield q
        finally:
            self._subscribers.discard(q)
