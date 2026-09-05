"""FastAPI application wiring and entrypoint.

Composition root: load config, build services, start the poller, mount the API
and the static PWA. The app never becomes required for tmux sessions to survive
- stopping it leaves every coding-agent session running.
"""

from __future__ import annotations

import hashlib
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from .api import hooks as hooks_api
from .api import labeler as labeler_api
from .api import sessions as sessions_api
from .api import websocket as ws_api
from .audit import AuditLog
from .config import Config, ensure_token, load_config
from .events import EventBus
from .logging_setup import setup_logging
from .services.analyzer import LocalAnalyzer
from .services.label_store import LabelStore
from .services.notifier import NtfyNotifier
from .services.session_manager import SessionManager
from .services.tmux import TmuxClient

log = logging.getLogger("agent_pager")

FRONTEND_DIR = Path(__file__).resolve().parents[2] / "frontend"


def build_app(
    cfg: Config | None = None,
    *,
    tmux: TmuxClient | None = None,
    manager: SessionManager | None = None,
    start_poller: bool = True,
) -> FastAPI:
    cfg = cfg or load_config()
    setup_logging(cfg.logging.level)
    token = ensure_token(cfg)

    tmux = tmux or TmuxClient(socket_name=cfg.tmux.socket_name)
    events = EventBus()
    audit = AuditLog(cfg.audit)
    analyzer = LocalAnalyzer(cfg.llm)
    notifier = NtfyNotifier(cfg.ntfy)
    manager = manager or SessionManager(
        cfg, tmux, events, audit, analyzer=analyzer, notifier=notifier
    )
    events = manager._events  # use the manager's bus if one was injected

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if start_poller:
            if not tmux.available():
                log.warning("tmux not found on PATH; session discovery will be inactive")
            await manager.start()
        try:
            yield
        finally:
            if start_poller:
                await manager.stop()

    app = FastAPI(title="Agent Pager", version="0.1.0", lifespan=lifespan)
    app.state.config = cfg
    app.state.auth_enabled = cfg.auth.enabled
    app.state.auth_token = token
    app.state.session_manager = manager
    app.state.event_bus = events
    app.state.label_store = LabelStore(
        cfg.logging.notification_log, cfg.logging.notification_labels
    )

    app.include_router(sessions_api.router)
    app.include_router(labeler_api.router)
    app.include_router(hooks_api.router)
    app.include_router(ws_api.router)

    @app.get("/api/health")
    def health() -> JSONResponse:
        return JSONResponse(
            {
                "ok": True,
                "tmux": tmux.available(),
                "llm_enabled": cfg.llm.enabled,
                "ntfy_enabled": notifier.enabled,
                "auth_enabled": cfg.auth.enabled,
            }
        )

    # Serve the PWA (if built/present) at the root.
    if FRONTEND_DIR.exists():
        app.mount("/", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="frontend")
    else:  # pragma: no cover
        log.warning("frontend directory not found at %s", FRONTEND_DIR)

    return app


def run() -> None:
    """Console-script entrypoint: `agent-pager`."""
    import uvicorn

    # Use the OS trust store (macOS keychain / system CAs) for all outbound TLS,
    # not just certifi's bundle. On networks with a TLS-intercepting proxy whose
    # CA is trusted by the OS but absent from certifi, this is what lets ntfy
    # push (and any other httpx call) verify successfully — same trust as curl.
    # Verification stays ON; failure to inject degrades to certifi, not to
    # unverified TLS.
    try:
        import truststore

        truststore.inject_into_ssl()
    except Exception as exc:  # pragma: no cover - platform/edge fallback
        log.warning("truststore unavailable; using certifi trust store (%s)", exc)

    app = build_app()
    cfg = app.state.config
    token = app.state.auth_token
    if cfg.auth.enabled and token:
        # Invariant: never log the token itself. Log a short fingerprint so the
        # operator can confirm which token is active, and where to read it.
        fp = hashlib.sha256(token.encode()).hexdigest()[:12]
        log.info(
            "Auth is ENABLED (token sha256:%s). Read it with: cat %s",
            fp,
            cfg.auth.token_file,
        )
    else:
        log.warning("Auth is DISABLED. Anyone who can reach the port has full control.")
    log.info("Serving on http://%s:%d", cfg.server.host, cfg.server.port)
    uvicorn.run(app, host=cfg.server.host, port=cfg.server.port, log_level=cfg.logging.level.lower())


if __name__ == "__main__":
    run()
