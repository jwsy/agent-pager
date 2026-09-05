"""Read captured notifications and persist human `should_notify` scores.

Backs the in-app labeler (see `api/labeler.py` and the `#/labeler` PWA route).
The capture JSONL written by `notify_log.py` is the source of examples; labels
persist to a separate JSONL, one self-contained example per line, keyed by a
stable hash of (kind, window) so re-scoring is idempotent and identical windows
dedupe. Each label record copies the feature fields too, so the labels file is a
ready-to-use training/eval set even if the capture log is later pruned.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
from datetime import datetime, timezone
from pathlib import Path

log = logging.getLogger("agent_pager.label_store")

# Feature fields copied into each label record so the JSONL is self-contained.
_FEATURES = (
    "kind",
    "agent_type",
    "interaction_type",
    "confidence",
    "prompt",
    "summary",
    "choices",
    "window",
)


def _example_id(row: dict) -> str:
    """Stable id for a captured window; identical (kind, window) => same id."""
    basis = f"{row.get('kind', '')}\n{row.get('window', '')}"
    return hashlib.sha1(basis.encode("utf-8")).hexdigest()[:16]


class LabelStore:
    def __init__(self, input_path: str | None, labels_path: str | None) -> None:
        self._input = Path(os.path.expanduser(input_path)) if input_path else None
        self._labels_path = Path(os.path.expanduser(labels_path)) if labels_path else None
        self._lock = threading.Lock()
        self._labels: dict[str, dict] = self._load_labels()

    def _load_labels(self) -> dict[str, dict]:
        out: dict[str, dict] = {}
        if self._labels_path and self._labels_path.exists():
            for line in self._labels_path.read_text().splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(rec, dict) and rec.get("id"):
                    out[rec["id"]] = rec
        return out

    def _rows(self) -> list[dict]:
        """Read the capture log fresh each call so new pages appear live."""
        rows: list[dict] = []
        seen: set[str] = set()
        if not self._input or not self._input.exists():
            return rows
        for line in self._input.read_text().splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(row, dict):
                continue
            ex_id = _example_id(row)
            if ex_id in seen:
                continue
            seen.add(ex_id)
            row["id"] = ex_id
            rows.append(row)
        return rows

    def examples(self) -> dict:
        with self._lock:
            items = []
            for row in self._rows():
                lab = self._labels.get(row["id"])
                item = {k: row.get(k, None) for k in _FEATURES}
                item["id"] = row["id"]
                item["should_notify"] = lab.get("should_notify") if lab else None
                item["note"] = (lab.get("note", "") if lab else "")
                items.append(item)
            labeled = sum(1 for i in items if i["should_notify"] is not None)
            return {
                "items": items,
                "total": len(items),
                "labeled": labeled,
                "input": str(self._input) if self._input else None,
                "labels": str(self._labels_path) if self._labels_path else None,
            }

    def set_label(self, ex_id: str, should_notify: bool | None, note: str) -> None:
        with self._lock:
            row = next((r for r in self._rows() if r["id"] == ex_id), None)
            if should_notify is None:
                self._labels.pop(ex_id, None)
            else:
                rec = {"id": ex_id, "should_notify": bool(should_notify)}
                if row:
                    rec.update({k: row.get(k) for k in _FEATURES})
                rec["note"] = note or ""
                rec["labeled_at"] = datetime.now(timezone.utc).isoformat()
                self._labels[ex_id] = rec
            self._flush()

    def _flush(self) -> None:
        if not self._labels_path:
            return
        try:
            self._labels_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._labels_path.with_suffix(self._labels_path.suffix + ".tmp")
            with tmp.open("w") as fh:
                for rec in self._labels.values():
                    fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
            tmp.replace(self._labels_path)  # atomic
        except OSError as exc:
            log.warning("failed to write labels: %s", exc)
