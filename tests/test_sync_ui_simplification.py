"""Sync page simplification: URL normalizer, single settings writer, routes."""
import importlib
import sys

import pytest

import tablet_sync


@pytest.fixture(autouse=True)
def _no_worker(monkeypatch):
    """Never spawn the real drain thread during route tests."""
    started = []
    monkeypatch.setattr(tablet_sync, 'start_worker',
                        lambda *a, **k: started.append((a, k)))
    monkeypatch.setattr(tablet_sync, 'stop_worker', lambda: None)
    return started


def _client(db, monkeypatch):
    sys.modules.pop('web_server', None)
    import web_server
    importlib.reload(web_server)
    monkeypatch.setattr(web_server, 'get_db', lambda: db)
    web_server.app.config['TESTING'] = True
    return web_server.app.test_client()


def test_normalize_master_url():
    from web_server import _normalize_master_url
    assert _normalize_master_url('192.168.1.50') == 'http://192.168.1.50:5000'
    assert _normalize_master_url(' 192.168.1.50:5001/ ') == 'http://192.168.1.50:5001'
    assert _normalize_master_url('https://master.local') == 'https://master.local:5000'
    assert _normalize_master_url('') is None
    assert _normalize_master_url('   ') is None


def test_apply_sync_settings_derives_mode(db):
    from web_server import _apply_sync_settings
    assert _apply_sync_settings(db, role='standalone') == 'off'
    assert _apply_sync_settings(db, role='master') == 'master'
    assert _apply_sync_settings(db, role='slave', posse=2,
                                master_url='192.168.1.50') == 'slave'
    assert db.getSetting('live_sync_mode') == 'slave'
    assert db.getMasterUrl() == 'http://192.168.1.50:5000'
    # stream off -> derived off while role stays slave
    assert _apply_sync_settings(db, live_stream='off') == 'off'
    assert db.getDeviceRole() == 'slave'
    assert _apply_sync_settings(db, live_stream='on') == 'slave'


def test_set_role_persists_normalized_address(seeded_db, monkeypatch, _no_worker):
    db, _ctx = seeded_db
    c = _client(db, monkeypatch)
    r = c.post('/sync/set_role', data={'role': 'slave', 'posse': '2',
                                       'master_url': '192.168.1.50'})
    assert r.status_code == 302
    assert db.getDeviceRole() == 'slave'
    assert db.getAssignedPosse() == 2
    assert db.getMasterUrl() == 'http://192.168.1.50:5000'
    assert db.getSetting('live_sync_mode') == 'slave'
    assert len(_no_worker) == 1


def test_set_role_stream_toggle_off(seeded_db, monkeypatch):
    db, _ctx = seeded_db
    c = _client(db, monkeypatch)
    c.post('/sync/set_role', data={'role': 'slave', 'posse': '2',
                                   'master_url': '192.168.1.50',
                                   'live_stream_submitted': '1'})
    assert db.getSetting('live_stream') == 'off'
    assert db.getSetting('live_sync_mode') == 'off'


def test_sync_status_reports_role_and_stream(seeded_db, monkeypatch):
    db, _ctx = seeded_db
    db.setDeviceRole('slave', 2)
    db.setSetting('live_stream', 'on')
    db.setSetting('live_sync_mode', 'slave')
    c = _client(db, monkeypatch)
    data = c.get('/sync/status').get_json()
    assert data['role'] == 'slave'
    assert data['live_stream'] == 'on'


def test_fetch_seed_uses_saved_master_url(seeded_db, monkeypatch):
    db, _ctx = seeded_db
    db.setMasterUrl('http://10.0.0.5:5000')
    calls = {}

    class FakeResp:
        status = 500
        def read(self):
            return b'mock failure'

    class FakeConn:
        def __init__(self, host, port, timeout=None):
            calls['host'] = host
            calls['port'] = port
        def request(self, method, path):
            calls['path'] = path
        def getresponse(self):
            return FakeResp()
        def close(self):
            pass

    import http.client
    monkeypatch.setattr(http.client, 'HTTPConnection', FakeConn)
    c = _client(db, monkeypatch)
    r = c.post('/sync/fetch_seed', data={})
    assert r.status_code == 302
    assert calls == {'host': '10.0.0.5', 'port': 5000, 'path': '/sync/download_seed'}


def test_send_now_posts_db_to_saved_master(seeded_db, monkeypatch):
    db, _ctx = seeded_db
    db.setMasterUrl('http://10.0.0.5:5000')
    posted = {}

    class FakeResp:
        ok = True
        status_code = 200
        headers = {'content-type': 'application/json'}
        def json(self):
            return {'ok': True, 'size_kb': 42.0}

    import requests
    def fake_post(url, **kwargs):
        posted['url'] = url
        posted['headers'] = kwargs.get('headers')
        return FakeResp()
    monkeypatch.setattr(requests, 'post', fake_post)
    c = _client(db, monkeypatch)
    r = c.post('/sync/send_now')
    assert r.status_code == 302
    assert posted['url'] == 'http://10.0.0.5:5000/sync/upload'
    assert posted['headers'].get('X-Requested-With') == 'XMLHttpRequest'