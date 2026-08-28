"""Bearer-token authentication.

The token is compared in constant time. Browsers cannot set custom headers on
WebSocket connections, so the WS endpoint also accepts the token as a query
parameter. When auth is disabled (config), all requests pass.
"""

from __future__ import annotations

import secrets

from fastapi import Depends, Header, HTTPException, Request, status


def _configured_token(request: Request) -> str | None:
    return getattr(request.app.state, "auth_token", None)


def _auth_enabled(request: Request) -> bool:
    return bool(getattr(request.app.state, "auth_enabled", False))


def _extract_bearer(authorization: str | None) -> str | None:
    if not authorization:
        return None
    parts = authorization.split(" ", 1)
    if len(parts) == 2 and parts[0].lower() == "bearer":
        return parts[1].strip()
    return None


async def require_auth(
    request: Request,
    authorization: str | None = Header(default=None),
) -> None:
    """FastAPI dependency guarding REST endpoints."""
    if not _auth_enabled(request):
        return
    expected = _configured_token(request)
    provided = _extract_bearer(authorization) or request.query_params.get("token")
    if not expected or not provided or not secrets.compare_digest(provided, expected):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="invalid or missing token",
            headers={"WWW-Authenticate": "Bearer"},
        )


def check_ws_token(app, token: str | None) -> bool:
    """Validate a token for a WebSocket connection (query param)."""
    if not bool(getattr(app.state, "auth_enabled", False)):
        return True
    expected = getattr(app.state, "auth_token", None)
    return bool(expected and token and secrets.compare_digest(token, expected))


AuthDep = Depends(require_auth)
