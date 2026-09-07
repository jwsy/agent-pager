"""REST endpoints for listing sessions and sending input."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, status

from ..models import (
    AttentionItem,
    InputRequest,
    KeyRequest,
    SessionDetail,
    SessionSummary,
)
from ..security.auth import require_auth
from ..services.keys import InvalidKeyError
from ..services.session_manager import SessionManager, UnsupportedRestartError

router = APIRouter(prefix="/api", dependencies=[Depends(require_auth)])


def _manager(request: Request) -> SessionManager:
    return request.app.state.session_manager


@router.get("/sessions", response_model=list[SessionSummary])
def list_sessions(request: Request) -> list[SessionSummary]:
    mgr = _manager(request)
    return [SessionSummary.from_session(s) for s in mgr.list_sessions()]


@router.get("/attention", response_model=list[AttentionItem])
def attention(request: Request) -> list[AttentionItem]:
    mgr = _manager(request)
    return [AttentionItem.from_session(s) for s in mgr.attention()]


@router.get("/sessions/{session_id}", response_model=SessionDetail)
def get_session(session_id: str, request: Request) -> SessionDetail:
    mgr = _manager(request)
    session = mgr.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="session not found")
    return SessionDetail.from_session(session)


@router.delete("/sessions/{session_id}", status_code=status.HTTP_202_ACCEPTED)
async def kill_session(session_id: str, request: Request) -> dict:
    """Terminate the tmux session — used to clear a dead pane / finished agent."""
    mgr = _manager(request)
    try:
        await mgr.kill_session(session_id, source="api")
    except KeyError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="session not found")
    return {"ok": True}


@router.post("/sessions/{session_id}/restart", status_code=status.HTTP_202_ACCEPTED)
async def restart_session(session_id: str, request: Request) -> dict:
    """Restart the agent in place and resume its conversation (agent-aware).

    Explicit control action (like DELETE): re-execs the agent in the same tmux
    session so a freshly-updated binary is picked up with history intact. Rejects
    agents without a known resume command (400).
    """
    mgr = _manager(request)
    try:
        await mgr.restart_session(session_id, source="api")
    except KeyError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="session not found")
    except UnsupportedRestartError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    return {"ok": True}


@router.post("/sessions/{session_id}/input", status_code=status.HTTP_202_ACCEPTED)
async def send_input(session_id: str, body: InputRequest, request: Request) -> dict:
    mgr = _manager(request)
    try:
        await mgr.send_input(session_id, body.text, body.submit, source="api")
    except KeyError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="session not found")
    return {"ok": True}


@router.post("/sessions/{session_id}/key", status_code=status.HTTP_202_ACCEPTED)
async def send_key(session_id: str, body: KeyRequest, request: Request) -> dict:
    mgr = _manager(request)
    try:
        await mgr.send_key(session_id, body.key, source="api")
    except KeyError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="session not found")
    except InvalidKeyError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    return {"ok": True}
