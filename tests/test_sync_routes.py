"""Sync route render smoke tests.

Regression guard: every GET route the sync UI can reach must render a template
that actually exists.  /sync/send_to_master renders templates/sync_send.html,
which was missing from the repo and the shipped bundle, so hitting the route
returned a 500 Internal Server Error instead of a page.
"""
import sys
import importlib


def _client(db, monkeypatch):
    """Flask test client for the real web_server app, DB swapped to the fixture."""
    sys.modules.pop('web_server', None)
    import web_server
    importlib.reload(web_server)
    monkeypatch.setattr(web_server, 'get_db', lambda: db)
    web_server.app.config['TESTING'] = True
    return web_server.app.test_client()


# GET pages that render without any session/navigation prerequisites.
GET_PAGES = [
    '/sync',
    '/diag',
    '/qrcode_page',
    '/sync/status',
    '/collect/status',
    '/display',
    '/collector',
]


def test_sync_get_pages_render(seeded_db, monkeypatch):
    db, _ctx = seeded_db
    db.setNavState(match_id=_ctx['match_id'])
    c = _client(db, monkeypatch)
    for path in GET_PAGES:
        r = c.get(path)
        assert r.status_code == 200, f"{path} -> {r.status_code}"


def test_send_to_master_redirects(seeded_db, monkeypatch):
    """The old standalone send page is retired; the route redirects to /sync."""
    db, _ctx = seeded_db
    db.setDeviceRole('slave')
    c = _client(db, monkeypatch)
    r = c.get('/sync/send_to_master')
    assert r.status_code == 302
    assert '/sync' in r.headers['Location']


def test_slave_sync_page_has_single_master_field(seeded_db, monkeypatch):
    db, _ctx = seeded_db
    db.setDeviceRole('slave', 2)
    c = _client(db, monkeypatch)
    html = c.get('/sync').get_data(as_text=True)
    assert html.count('name="master_url"') == 1
    assert 'id="master_ip"' not in html
    assert 'localStorage' not in html
    assert '/sync/fetch_seed' in html
    assert '/sync/send_now' in html
    assert '/sync/upload' not in html


def test_master_sync_page_has_no_master_ip_input(seeded_db, monkeypatch):
    db, _ctx = seeded_db
    db.setDeviceRole('master')
    c = _client(db, monkeypatch)
    html = c.get('/sync').get_data(as_text=True)
    assert 'name="master_url"' not in html
    assert '/sync/export_seed' in html
    assert '/sync/upload' in html


def test_standalone_sync_page_is_minimal(seeded_db, monkeypatch):
    db, _ctx = seeded_db
    db.setDeviceRole('standalone')
    c = _client(db, monkeypatch)
    html = c.get('/sync').get_data(as_text=True)
    assert 'name="master_url"' not in html
    assert 'name="live_sync_mode"' not in html
    assert '/sync/fetch_seed' not in html
    assert 'Show QR Code' not in html
    assert 'Solo mode' in html


def test_sync_page_has_device_name_field(seeded_db, monkeypatch):
    """The sync window must let the operator name the device (default pN/m1)."""
    db, _ctx = seeded_db
    db.setDeviceRole('slave', 2)
    c = _client(db, monkeypatch)
    r = c.get('/sync')
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    assert 'name="device_name"' in html
    assert 'Auto: p2' in html


def test_sync_config_sets_and_clears_device_name(seeded_db, monkeypatch):
    db, _ctx = seeded_db
    db.setDeviceRole('slave', 3)
    c = _client(db, monkeypatch)
    c.post('/sync/config', data={'live_sync_mode': 'off',
                                 'device_name': 'North Bay'})
    assert db.getDeviceName() == 'North Bay'
    # blank field clears the custom name, default p3 takes over
    c.post('/sync/config', data={'live_sync_mode': 'off', 'device_name': ''})
    assert db.getSetting('device_name') is None
    assert db.getDeviceName() == 'p3'


def _score_event(match_id, eid, device_id='dev-abc123', raw=23.0,
                 misses=1, pen=1, bonus=0, alias='DUSTY', stage=1):
    return {
        'event_id': eid,
        'device_id': device_id,
        'device_name': device_id,
        'type': 'score',
        'shooter_alias': alias,
        'stage_number': stage,
        'match_id': match_id,
        'posse': 1,
        'raw_time': raw,
        'misses': misses,
        'penalties': pen,
        'bonus': bonus,
        'is_sdq': False,
        'is_dnf': False,
        'ts': '2026-12-30T10:00:00',
    }


def test_collector_logs_before_after_score_entries(seeded_db, monkeypatch):
    """Each applied event logs exact before/after (time miss pen bon) plus
    device name -- and never the raw device id."""
    db, ctx = seeded_db
    db.setNavState(match_id=ctx['match_id'])
    c = _client(db, monkeypatch)

    r = c.post('/collect/events', json={
        'events': [_score_event(ctx['match_id'], 'ev1')],
        'match_id': ctx['match_id']})
    assert r.status_code == 200
    log = db.getScoreEntryLog()
    assert len(log) == 1
    assert log[0]['before_text'] is None            # new score
    assert log[0]['after_text'] == '23 1 1 0'       # time miss pen bon
    assert log[0]['device_name'] == 'p1'            # posse-derived name
    assert log[0]['time_local']

    # A second event for the same shooter+stage records the prior values.
    r = c.post('/collect/events', json={
        'events': [_score_event(ctx['match_id'], 'ev2', raw=30.0,
                                misses=2, pen=0, bonus=1)],
        'match_id': ctx['match_id']})
    assert r.status_code == 200
    log = db.getScoreEntryLog()
    assert len(log) == 2
    assert log[0]['before_text'] == '23 1 1 0'
    assert log[0]['after_text'] == '30 2 0 1'

    html = c.get('/collector').get_data(as_text=True)
    assert 'Score Entry Log' in html
    assert '23 1 1 0' in html
    assert '30 2 0 1' in html
    assert 'p1' in html
    assert 'dev-abc123' not in html


def test_collector_logs_mdq_as_mdq_not_sdq(seeded_db, monkeypatch):
    """An applied MDQ event logs 'MDQ' in the Score Entry Log, not SDQ."""
    db, ctx = seeded_db
    db.setNavState(match_id=ctx['match_id'])
    c = _client(db, monkeypatch)
    ev = _score_event(ctx['match_id'], 'ev-mdq')
    ev.update({'type': 'mdq', 'raw_time': 0, 'misses': 0, 'pen': 0,
               'bonus': 0, 'reason': 'DQ'})
    r = c.post('/collect/events', json={
        'events': [ev], 'match_id': ctx['match_id']})
    assert r.status_code == 200
    log = db.getScoreEntryLog()
    assert len(log) == 1
    assert log[0]['after_text'] == 'MDQ'
    html = c.get('/collector').get_data(as_text=True)
    assert '>MDQ<' in html
