"""Phase 2: tablet_sync slave worker."""
import os

import tablet_sync


def _reset():
    tablet_sync.stop_worker()
    tablet_sync._STATE.update(running=False, last_ok=None, last_err=None,
                              pending=0, sent_total=0, backup_err=None)


def test_drain_once_no_master_is_noop(db):
    _reset()
    db.enqueueEvent("score", {"shooter_alias": "A", "stage_number": 1})
    assert tablet_sync.drain_once(lambda: db) == 0
    assert db.countPending() == 1
    assert "no master_url" in tablet_sync.get_state()["last_err"]


def test_drain_once_marks_sent(db, monkeypatch):
    _reset()
    db.setMasterUrl("http://master:5000")
    eid = db.enqueueEvent("score", {"shooter_alias": "A", "stage_number": 1})
    monkeypatch.setattr(tablet_sync, "_post_batch",
                        lambda url, batch, timeout=8, match_id=None: {"accepted": [eid]})
    n = tablet_sync.drain_once(lambda: db)
    assert n == 1
    assert db.countPending() == 0
    assert tablet_sync.get_state()["last_err"] is None


def test_drain_once_partial_accept(db, monkeypatch):
    _reset()
    db.setMasterUrl("http://master:5000")
    e1 = db.enqueueEvent("score", {"shooter_alias": "A", "stage_number": 1})
    db.enqueueEvent("score", {"shooter_alias": "B", "stage_number": 1})
    monkeypatch.setattr(tablet_sync, "_post_batch",
                        lambda url, batch, timeout=8, match_id=None: {"accepted": [e1]})
    assert tablet_sync.drain_once(lambda: db) == 1
    assert db.countPending() == 1  # the other stays queued


def test_drain_once_survives_failure(db, monkeypatch):
    _reset()
    db.setMasterUrl("http://master:5000")
    db.enqueueEvent("score", {"stage_number": 1})

    def boom(url, batch, timeout=8, match_id=None):
        raise RuntimeError("no route")

    monkeypatch.setattr(tablet_sync, "_post_batch", boom)
    bk = str(db.db_path) + "_bk"
    os.makedirs(bk, exist_ok=True)
    assert tablet_sync.drain_once(lambda: db, backup_dir=bk) == 0
    assert db.countPending() == 1  # nothing lost
    assert "no route" in tablet_sync.get_state()["last_err"]
    # backup artifacts written
    files = os.listdir(bk)
    assert any(f.endswith(".jsonl") for f in files)
    assert any(f.endswith(".db") for f in files)


def test_maybe_enqueue_only_in_slave_mode(db):
    _reset()
    assert tablet_sync.maybe_enqueue(db, "score", {"a": 1}) is None
    assert db.countPending() == 0
    db.setSetting("live_sync_mode", "slave")
    eid = tablet_sync.maybe_enqueue(db, "score", {"shooter_alias": "A"})
    assert eid is not None
    assert db.countPending() == 1
    row = db.getPendingEvents()[0]
    import json
    ev = json.loads(row["payload"])
    assert ev["device_id"]

def test_start_worker_noop_unless_slave(db):
    _reset()
    tablet_sync.start_worker(lambda: db, interval=999)
    assert tablet_sync.get_state()["running"] is False
    db.setSetting("live_sync_mode", "slave")
    tablet_sync.start_worker(lambda: db, interval=999)
    assert tablet_sync.get_state()["running"] is True
    tablet_sync.stop_worker()


def test_ping_master_returns_ms(db, monkeypatch):
    _reset()
    db.setMasterUrl("http://master:5000")

    class R:
        def raise_for_status(self):
            pass

    monkeypatch.setattr("requests.post", lambda *a, **k: R())
    ms = tablet_sync.ping_master(lambda: db)
    assert isinstance(ms, int) and ms >= 0
