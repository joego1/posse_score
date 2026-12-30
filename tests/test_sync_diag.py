"""Phase 4.5.6: sync_diag diagnostic report."""
import socket

import sync_diag


def test_report_text_renders():
    r = sync_diag.Report()
    r.ok("a", "detail-a")
    r.bad("b", "detail-b")
    txt = r.as_text()
    assert "[OK ] a" in txt
    assert "[FAIL] b" in txt
    assert "1/2 checks passed" in txt


def test_diag_mode_off_short_circuits(db):
    db.setSetting("live_sync_mode", "off")
    db.setDeviceRole("standalone")
    rep = sync_diag.run_diag(lambda: db)
    txt = rep.as_text()
    assert "sync not active" in txt
    # no network checks attempted
    assert "TCP connect" not in txt


def test_diag_slave_without_master_url_fails(db):
    db.setSetting("live_sync_mode", "slave")
    db.setDeviceRole("slave")
    rep = sync_diag.run_diag(lambda: db)
    txt = rep.as_text()
    assert "[FAIL] master_url configured" in txt


def test_diag_slave_unreachable_master(db, monkeypatch):
    db.setSetting("live_sync_mode", "slave")
    db.setDeviceRole("slave")
    db.setMasterUrl("http://master.local:5000")
    monkeypatch.setattr(socket, "gethostbyname", lambda h: "10.0.0.9")

    def boom(addr, timeout=None):
        raise OSError("connection refused")

    monkeypatch.setattr(socket, "create_connection", boom)
    rep = sync_diag.run_diag(lambda: db)
    txt = rep.as_text()
    assert "[FAIL] TCP connect" in txt


def test_diag_slave_http_ping_ok(db, monkeypatch):
    db.setSetting("live_sync_mode", "slave")
    db.setDeviceRole("slave")
    db.setMasterUrl("http://master.local:5000")
    monkeypatch.setattr(socket, "gethostbyname", lambda h: "10.0.0.9")
    monkeypatch.setattr(socket, "create_connection",
                        lambda addr, timeout=None: _FakeSock())

    class _Resp:
        status = 200

        def read(self):
            return b'{"pong": true, "now": "2026-01-01T00:00:00"}'

    class _Conn:
        def __init__(self, *a, **k):
            pass

        def request(self, *a, **k):
            pass

        def getresponse(self):
            return _Resp()

        def close(self):
            pass

    monkeypatch.setattr(sync_diag.http.client, "HTTPConnection", _Conn)
    rep = sync_diag.run_diag(lambda: db)
    txt = rep.as_text()
    assert "[OK ] HTTP /collect/ping" in txt
    assert "clock skew" in txt


def test_diag_master_reports_devices(db):
    db.setSetting("live_sync_mode", "master")
    db.setDeviceRole("master")
    rep = sync_diag.run_diag(lambda: db)
    txt = rep.as_text()
    assert "[OK ] local DB open" in txt
    assert "open audit flags" in txt
    # master path must not attempt a TCP probe
    assert "TCP connect" not in txt


class _FakeSock:
    def close(self):
        pass
