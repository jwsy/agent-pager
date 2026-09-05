"""REST endpoints for the in-app notification labeler.

Reads captured notifications and persists `should_notify` scores via
`LabelStore`. Guarded by the same bearer-token auth as the rest of the API, so it
rides the existing single-origin Tailscale setup with no extra port. The PWA
reaches it at the `#/labeler` route from the settings screen.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from ..models import LabelRequest
from ..security.auth import require_auth
from ..services.label_store import LabelStore

router = APIRouter(prefix="/api/labeler", dependencies=[Depends(require_auth)])


def _store(request: Request) -> LabelStore:
    return request.app.state.label_store


@router.get("/examples")
def examples(request: Request) -> dict:
    return _store(request).examples()


@router.post("/label")
def label(body: LabelRequest, request: Request) -> dict:
    _store(request).set_label(body.id, body.should_notify, body.note)
    return {"ok": True}
