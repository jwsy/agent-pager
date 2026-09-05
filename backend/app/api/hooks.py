"""Agent-agnostic ingest for external completion signals.

Any agent (or tool) that can run a command when a turn finishes can page the
phone by POSTing here — see `scripts/agent-pager-notify`. This is an *observer*
endpoint: it only reports that a turn ended; it never sends input to a session.
Guarded by the same bearer-token auth as the rest of the API.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status

from ..models import TurnCompleteRequest
from ..security.auth import require_auth
from ..services.session_manager import SessionManager

router = APIRouter(prefix="/api/hooks", dependencies=[Depends(require_auth)])


def _manager(request: Request) -> SessionManager:
    return request.app.state.session_manager


@router.post("/turn-complete", status_code=status.HTTP_202_ACCEPTED)
async def turn_complete(
    request: Request,
    body: TurnCompleteRequest | None = None,
    x_agent_pager_tmux_session: str | None = Header(default=None),
) -> dict:
    """Signal that a session's turn finished; fire a turn-complete page."""
    session = (body.session if body else None) or x_agent_pager_tmux_session
    if not session:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="missing session (body.session or X-Agent-Pager-Tmux-Session)",
        )
    try:
        await _manager(request).notify_turn_complete(
            session, body.message if body else None, source="hook"
        )
    except KeyError:
        # The poller may not have discovered the session yet, or it's not one we
        # manage. Best-effort: report cleanly so the caller's hook can shrug it off.
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="unknown session")
    return {"ok": True}
