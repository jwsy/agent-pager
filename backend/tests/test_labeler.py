import json

from fastapi.testclient import TestClient

from app.main import build_app
from app.services.label_store import LabelStore

from .conftest import FakeTmux


def _write_jsonl(path, rows):
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n")


def _rows():
    return [
        {"kind": "interaction", "agent_type": "claude", "interaction_type": "multiple_choice",
         "confidence": 0.9, "prompt": "Run tests?", "summary": "", "choices": [{"input": "1", "label": "Yes"}],
         "window": "Run tests?\n 1. Yes\n"},
        {"kind": "turn_complete", "agent_type": "claude", "interaction_type": None, "confidence": None,
         "prompt": "", "summary": "Done", "choices": [], "window": "All done.\n"},
        # duplicate window of row 0 -> should dedupe
        {"kind": "interaction", "agent_type": "claude", "interaction_type": "multiple_choice",
         "confidence": 0.9, "prompt": "Run tests?", "summary": "", "choices": [{"input": "1", "label": "Yes"}],
         "window": "Run tests?\n 1. Yes\n"},
    ]


def test_label_store_roundtrip(tmp_path):
    inp = tmp_path / "notifications.jsonl"
    lab = tmp_path / "labels.jsonl"
    _write_jsonl(inp, _rows())

    store = LabelStore(str(inp), str(lab))
    data = store.examples()
    assert data["total"] == 2  # deduped
    assert data["labeled"] == 0

    first = data["items"][0]["id"]
    store.set_label(first, True, "clear prompt")

    # Persisted as a self-contained JSONL record.
    recs = [json.loads(l) for l in lab.read_text().splitlines() if l.strip()]
    assert len(recs) == 1
    assert recs[0]["id"] == first
    assert recs[0]["should_notify"] is True
    assert recs[0]["window"] == "Run tests?\n 1. Yes\n"
    assert recs[0]["note"] == "clear prompt"

    # Re-scoring the same window is idempotent (updates, not appends).
    store.set_label(first, False, "")
    recs = [json.loads(l) for l in lab.read_text().splitlines() if l.strip()]
    assert len(recs) == 1
    assert recs[0]["should_notify"] is False

    # Clearing removes it.
    store.set_label(first, None, "")
    assert lab.read_text().strip() == ""


def test_labeler_api(cfg, fake_tmux, tmp_path):
    inp = tmp_path / "notifications.jsonl"
    lab = tmp_path / "labels.jsonl"
    _write_jsonl(inp, _rows())
    cfg.logging.notification_log = str(inp)
    cfg.logging.notification_labels = str(lab)

    app = build_app(cfg, tmux=fake_tmux, start_poller=False)
    with TestClient(app) as c:
        r = c.get("/api/labeler/examples")
        assert r.status_code == 200
        data = r.json()
        assert data["total"] == 2
        ex_id = data["items"][0]["id"]

        r = c.post("/api/labeler/label", json={"id": ex_id, "should_notify": True, "note": "ok"})
        assert r.status_code == 200

        data = c.get("/api/labeler/examples").json()
        assert data["labeled"] == 1
        scored = next(i for i in data["items"] if i["id"] == ex_id)
        assert scored["should_notify"] is True
        assert scored["note"] == "ok"


def test_labeler_requires_auth(cfg, fake_tmux, tmp_path):
    cfg.auth.enabled = True
    cfg.auth.token = "secret-token"
    cfg.logging.notification_log = str(tmp_path / "n.jsonl")
    cfg.logging.notification_labels = str(tmp_path / "l.jsonl")

    app = build_app(cfg, tmux=fake_tmux, start_poller=False)
    with TestClient(app) as c:
        assert c.get("/api/labeler/examples").status_code == 401
        r = c.get("/api/labeler/examples", headers={"Authorization": "Bearer secret-token"})
        assert r.status_code == 200
