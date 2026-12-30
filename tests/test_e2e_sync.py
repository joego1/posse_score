"""Phase 7.1 — end-to-end live-sync loop, no hardware.

Two in-process databases (master + slave) wired through the real Flask app.
The slave's HTTP transport is monkeypatched to POST straight into the master's
Flask test client, so the whole ingest -> audit -> display path runs for real
without a socket.
"""
import importlib
import sys

import pytest


def _make_db(path):
    import posse_scoring_db
    importlib.reload(posse_scoring_db)
    d = posse_scoring_db.PosseScoringDB(str(path))
    d.init_database()
    d.ensure_schema_updates()
    return d


def _seed(d):
    mid = d.create_match("E2E Match", "2026-01-01", "Range", 6)
    for n in range(1, 7):
        d.add_stage(mid, n, f"Stage {n}", 24)
    a = d.add_shooter("DUSTY", "Dusty Rhodes", "12345", "Wrangler")
    b = d.add_shooter("SLIM", "Slim Jim", "54321", "Duelist")
    d.add_shooter_to_match(mid, a, posse_number=1, shooting_order=1)
    d.add_shooter_to_match(mid, b, posse_number=1, shooting_order=2)
    d.setNavState(match_id=mid)
    return mid


def _master_client(db, monkeypatch):
    sys.modules.pop('web_server', None)
    import web_server
    importlib.reload(web_server)
    monkeypatch.setattr(web_server, 'get_db', lambda: db)
    web_server.app.config['TESTING'] = True
    return web_server.app.test_client()


def _ev(alias, stage, raw, device, **kw):
    ev = {'type': 'score', 'shooter_alias': alias,
          'stage_number': stage, 'raw_time': raw, 'misses': 0, 'penalties': 0,
          'bonus': 0, 'is_sdq': False, 'is_dnf': False,
          'device_id': device, 'device_name': device, 'posse': 1}
    ev.update(kw)
    return ev


@pytest.fixture
def wired(tmp_path, monkeypatch):
    """Return (master_db, slave_db, master_client, tablet_sync)."""
    master = _make_db(tmp_path / "master.db")
    slave = _make_db(tmp_path / "slave.db")
    _seed(master)
    _seed(slave)
    client = _master_client(master, monkeypatch)

    import tablet_sync
    importlib.reload(tablet_sync)
    yield master, slave, client, tablet_sync
    master.close()
    slave.close()


def _wire(monkeypatch, ts, client):
    """Route the slave's transport into the master's in-process test client."""
    def fake_post(url, batch, timeout=8, match_id=None):
        body = {'events': batch}
        if match_id is not None:
            body['match_id'] = match_id
        r = client.post('/collect/events', json=body)
        if r.status_code >= 400:
            raise RuntimeError(f"master returned {r.status_code}")
        return r.get_json()
    monkeypatch.setattr(ts, '_post_batch', fake_post)


def test_happy_path_ingest_audit_display(wired, monkeypatch):
    master, slave, client, ts = wired
    _wire(monkeypatch, ts, client)
    slave.setDeviceRole('slave')
    slave.setSetting('device_id', 'slaveA')
    slave.setMasterUrl('http://master')

    # 2 clean events + 1 conflicting re-score of DUSTY stage 1 from another device
    for ev in (_ev('DUSTY', 1, 30.0, 'slaveA'),
               _ev('SLIM', 1, 25.0, 'slaveA'),
               _ev('DUSTY', 1, 28.0, 'slaveB')):
        slave.enqueueEvent('score', ev)

    assert slave.countPending() == 3
    accepted = ts.drain_once(lambda: slave)
    assert accepted == 3
    assert slave.countPending() == 0

    # master ingested all three
    assert master.incomingCount() == 3

    # exactly one conflict flag, for DUSTY
    flags = [dict(f) for f in master.getOpenFlags()]
    dupes = [f for f in flags if f['rule'] == 'duplicate_score']
    assert len(dupes) == 1
    assert dupes[0]['shooter_alias'] == 'DUSTY'
    assert dupes[0]['severity'] == 'error'

    # display: two shooters, DUSTY flagged "under review"
    html = client.get('/display').get_data(as_text=True)
    assert 'DUSTY' in html and 'SLIM' in html
    assert 'under review' in html.lower()

    # per-shooter breakdown shows the conflict note
    detail = client.get('/display/shooter/DUSTY').get_data(as_text=True)
    assert 'DUSTY' in detail


def test_conflict_visibility_can_be_turned_off(wired, monkeypatch):
    master, slave, client, ts = wired
    _wire(monkeypatch, ts, client)
    slave.setDeviceRole('slave')
    slave.setSetting('device_id', 'slaveA')
    slave.setMasterUrl('http://master')
    for ev in (_ev('DUSTY', 1, 30.0, 'slaveA'),
               _ev('DUSTY', 1, 28.0, 'slaveB')):
        slave.enqueueEvent('score', ev)
    ts.drain_once(lambda: slave)

    master.setSetting('display_show_flags', 'off')
    html = client.get('/display').get_data(as_text=True)
    assert 'under review' not in html.lower()


def test_failure_path_backs_up_and_retains(wired, tmp_path):
    master, slave, client, ts = wired
    slave.setDeviceRole('slave')
    slave.setSetting('device_id', 'slaveA')
    # Dead master: real transport, connection refused.
    slave.setMasterUrl('http://127.0.0.1:1')
    slave.enqueueEvent('score', _ev('DUSTY', 1, 30.0, 'slaveA'))

    backup_dir = tmp_path / "backups"
    backup_dir.mkdir()
    accepted = ts.drain_once(lambda: slave, backup_dir=str(backup_dir))

    assert accepted == 0
    assert slave.countPending() == 1          # nothing lost
    files = list(backup_dir.iterdir())
    assert any(f.name.endswith('.jsonl') for f in files)
    assert any(f.name.endswith('.db') for f in files)


def test_api_score_enqueues_when_slave(wired, monkeypatch):
    """Regression: the scoring UI saves via POST /api/score.  On a slave that
    route MUST enqueue the score for the master; before the fix it scored
    locally but never enqueued, so the master received nothing.

    Uses one web_server module with a switchable get_db so the slave's score
    route and the master's collector both resolve to the right DB (collector
    does ``from web_server import get_db`` at call time, so reloading web_server
    would hijack it)."""
    master, slave, client, ts = wired
    import web_server
    _wire(monkeypatch, ts, client)            # slave drain -> master test client

    holder = {'db': slave}                    # switch this per phase below
    monkeypatch.setattr(web_server, 'get_db', lambda: holder['db'])

    slave.setDeviceRole('slave')
    slave.setSetting('live_sync_mode', 'slave')
    slave.setSetting('device_id', 'slaveA')
    slave.setMasterUrl('http://master')
    mid = slave.list_matches()[0]['match_id']
    sid = next(r['shooter_id'] for r in slave.get_posse_roster(mid)
               if r['alias'] == 'DUSTY')
    slave.setNavState(match_id=mid, stage=1, posse=1,
                      shooter_id=sid, shooter_alias='DUSTY')

    # Phase 1: slave scores via the real route -> must enter the outbox.
    assert slave.countPending() == 0
    r = client.post('/api/score', json={
        'shooter_alias': 'DUSTY', 'stage': 1, 'raw_time': 30.0,
        'misses': 0, 'penalties': 0, 'bonus': 0,
        'is_sdq': False, 'is_dnf': False, 'scorer': 'tester',
    })
    assert r.status_code == 200, r.get_data(as_text=True)
    assert r.get_json().get('success')
    assert slave.countPending() == 1
    assert slave.getPendingEvents()[0]['event_type'] == 'score'

    # Phase 2: drain it into the master's collector over the in-process transport.
    holder['db'] = master
    assert ts.drain_once(lambda: slave) == 1
    assert master.incomingCount() == 1
