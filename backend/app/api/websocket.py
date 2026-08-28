"""WebSocket endpoint that streams session events to clients.

On connect the client receives a `snapshot` of all current sessions, then live
events from the bus. Optionally filtered to a single session id.
"""

from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect

from ..models import SessionSummary
from ..security.auth import check_ws_token

log = logging.getLogger("agent_pager.ws")

router = APIRouter()


async def _stream(websocket: WebSocket, session_id: str | None) -> None:
    app = websocket.app
    token = websocket.query_params.get("token")
    if not check_ws_token(app, token):
        await websocket.close(code=4401)  # unauthorized
        return

    await websocket.accept()
    mgr = app.state.session_manager
    bus = app.state.event_bus

    # Initial snapshot.
    snapshot = [
        SessionSummary.from_session(s).model_dump(mode="json")
        for s in mgr.list_sessions()
        if session_id is None or s.id == session_id
    ]
    await websocket.send_json({"type": "snapshot", "sessions": snapshot})

    async with bus.subscribe() as queue:
        # Watch for client disconnect concurrently with pumping events.
        receiver = asyncio.create_task(_drain_incoming(websocket))
        try:
            while True:
                get_event = asyncio.create_task(queue.get())
                done, _ = await asyncio.wait(
                    {get_event, receiver}, return_when=asyncio.FIRST_COMPLETED
                )
                if receiver in done:
                    get_event.cancel()
                    break  # client disconnected
                event = get_event.result()
                if session_id is not None and event.get("session_id") not in (session_id, None):
                    continue
                await websocket.send_json(event)
        except WebSocketDisconnect:
            pass
        except Exception as exc:  # connection dropped mid-send
            log.debug("ws send failed: %s", exc)
        finally:
            receiver.cancel()


async def _drain_incoming(websocket: WebSocket) -> None:
    """We don't accept commands over WS (REST only), but we must read to detect
    disconnects."""
    while True:
        await websocket.receive_text()


@router.websocket("/ws")
async def ws_all(websocket: WebSocket) -> None:
    await _stream(websocket, None)


@router.websocket("/ws/sessions/{session_id}")
async def ws_session(websocket: WebSocket, session_id: str) -> None:
    await _stream(websocket, session_id)
