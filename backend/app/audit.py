"""Append-only audit trail of user-initiated inputs.

Records metadata about every input/keypress sent through the API. Terminal
buffers are never written here. Old entries are pruned by age on startup.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .config import AuditConfig

log = logging.getLogger("agent_pager.audit")


class AuditLog:
    def __init__(self, cfg: AuditConfig) -> None:
        self._cfg = cfg
        self._path = Path(os.path.expanduser(cfg.file)) if cfg.enabled else None
        if self._path:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._prune()

    def record(self, session_id: str, action_type: str, input_value: str, source: str) -> None:
        if not self._cfg.enabled or not self._path:
            return
        entry = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "session_id": session_id,
            "action_type": action_type,
            "input": input_value,
            "source": source,
        }
        try:
            with self._path.open("a") as fh:
                fh.write(json.dumps(entry) + "\n")
        except OSError as exc:
            log.warning("failed to write audit entry: %s", exc)

    def _prune(self) -> None:
        if not self._path or not self._path.exists() or self._cfg.retention_days <= 0:
            return
        cutoff = datetime.now(timezone.utc) - timedelta(days=self._cfg.retention_days)
        try:
            kept: list[str] = []
            for line in self._path.read_text().splitlines():
                try:
                    ts = datetime.fromisoformat(json.loads(line)["timestamp"])
                except (ValueError, KeyError, json.JSONDecodeError):
                    continue
                if ts >= cutoff:
                    kept.append(line)
            self._path.write_text("\n".join(kept) + ("\n" if kept else ""))
        except OSError as exc:
            log.warning("failed to prune audit log: %s", exc)
