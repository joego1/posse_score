"""Walk-on shooter sync: slave -> master (walkon event) and master -> slave (ping roster)."""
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
    mid = d.create_match("Walkon Match", "2026-01-01", "Range", 6)
    for n in range(1, 7):
        d.add_stage(mid, n, "Stage %d" % n, 24)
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


@pytest.fixture
def wired(tmp_path, monkeypatch):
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


def _wire_post(monkeypatch, ts, client, sent=None):
    class Resp:
        def __init__(self, r):
            self._r = r

        def raise_for_status(self):
            pass

        def json(self):
            return self._r.get_json()

    def fake_post(url, json=None, timeout=None):
        if sent is not None:
            sent.append((url, json))
        if url.endswith('/collect/events'):
            return Resp(client.post('/collect/events', json={'events': (json or {}).get('events', [])}))
        if url.endswith('/collect/ping'):
            return Resp(client.post('/collect/ping', json=json or {}))
        raise AssertionError("unexpected url %s" % url)

    monkeypatch.setattr(ts, '_post_batch', lambda url, batch, timeout=8, match_id=None:
                        fake_post(url + '/collect/events', json={'events': batch}).json())
    monkeypatch.setattr('requests.post', fake_post)


def _slave_score(alias, stage, raw, device='slaveA', posse=1):
    return {'type': 'score', 'shooter_alias': alias, 'stage_number': stage,
            'raw_time': raw, 'misses': 0, 'penalties': 0, 'bonus': 0,
            'is_sdq': False, 'is_dnf': False, 'device_id': device,
            'device_name': device, 'posse': posse}


def test_slave_walkon_route_then_score_reaches_master(wired, monkeypatch):
    master, slave, client, ts = wired
    import web_server
    holder = {'db': slave}
    monkeypatch.setattr(web_server, 'get_db', lambda: holder['db'])
    _wire_post(monkeypatch, ts, client)

    mid = slave.getNavState()['match_id']
    slave.setDeviceRole('slave')
    slave.setSetting('live_sync_mode', 'slave')
    slave.setSetting('device_id', 'slaveA')
    slave.setMasterUrl('http://master')

    # Add a walk-on through the real route while bound to the slave DB.
    r = client.post('/add_shooter', data={'alias': 'eagle eye', 'posse': '2',
                                          'category': 'Gunfighter'})
    assert r.status_code in (302, 200)
    sh = slave.get_shooter_by_alias('EAGLE EYE')
    assert sh is not None and sh['alias'] == 'EAGLE EYE'
    assert slave.countPending() == 1
    assert slave.getPendingEvents()[0]['event_type'] == 'walkon'

    # Score the walk-on after the roster event.
    slave.enqueueEvent('score', _slave_score('EAGLE EYE', 1, 31.0, posse=2))
    assert slave.countPending() == 2

    holder['db'] = master
    assert ts.drain_once(lambda: slave) == 2
    assert slave.countPending() == 0

    # Master now has the shooter on posse 2 and the score applied.
    msh = master.get_shooter_by_alias('EAGLE EYE')
    assert msh is not None and msh['category'] == 'Gunfighter'
    row = master.conn.execute(
        "SELECT posse_number FROM match_shooters WHERE match_id=? AND shooter_id=?",
        (mid, msh['shooter_id'])).fetchone()
    assert row is not None and row[0] == 2
    st = master.conn.execute(
        "SELECT stage_id FROM stages WHERE match_id=? AND stage_number=1",
        (mid,)).fetchone()
    sc = master.get_shooter_stage_score(mid, msh['shooter_id'], st[0])
    assert sc is not None and abs(sc['raw_time'] - 31.0) < 0.001

    # A legitimate walk-on must not raise unknown_shooter on the master.
    rules = {f['rule'] for f in master.getOpenFlags()}
    assert 'unknown_shooter' not in rules


def test_master_walkon_reaches_slave_via_ping(wired, monkeypatch):
    master, slave, client, ts = wired
    sent = []
    _wire_post(monkeypatch, ts, client, sent=sent)
    mid = slave.getNavState()['match_id']
    slave.setDeviceRole('slave')
    slave.setSetting('live_sync_mode', 'slave')
    slave.setSetting('device_id', 'slaveA')
    slave.setMasterUrl('http://master')

    # Master adds a shooter to the roster.
    master.registerShooterInMatch(mid, 'LATE LARRY', full_name='Larry Late',
                                  sass_number='77777', category='Duelist',
                                  posse_number=3, shooting_order=4)

    assert isinstance(ts.ping_master(lambda: slave), int)
    sh = slave.get_shooter_by_alias('LATE LARRY')
    assert sh is not None and sh['full_name'] == 'Larry Late'
    assert sh['sass_number'] == '77777'
    row = slave.conn.execute(
        "SELECT posse_number, shooting_order FROM match_shooters "
        "WHERE match_id=? AND shooter_id=?", (mid, sh['shooter_id'])).fetchone()
    assert row[0] == 3 and row[1] == 4

    # Second ping carries the cached revision, so the master omits the roster.
    assert isinstance(ts.ping_master(lambda: slave), int)
    ping_bodies = [b for (u, b) in sent if u.endswith('/collect/ping')]
    rev, _ = master.getMatchRosterForSync(mid)
    assert ping_bodies[-1].get('roster_rev') == rev
    resp = client.post('/collect/ping', json=ping_bodies[-1]).get_json()
    assert 'roster' not in resp

    # Add-only: an existing local shooter's posse/order is not overwritten.
    master.change_shooter_posse(mid, master.get_shooter_by_alias('DUSTY')['shooter_id'], 4)
    master.conn.execute("UPDATE match_shooters SET shooting_order=9 WHERE match_id=? "
                        "AND shooter_id=?", (mid, master.get_shooter_by_alias('DUSTY')['shooter_id']))
    master.conn.commit()
    ts.ping_master(lambda: slave)
    drow = slave.conn.execute(
        "SELECT ms.posse_number, ms.shooting_order FROM match_shooters ms "
        "JOIN shooters s ON ms.shooter_id=s.shooter_id "
        "WHERE ms.match_id=? AND s.alias='DUSTY'", (mid,)).fetchone()
    assert drow[0] == 1 and drow[1] == 1


def test_apply_roster_delta_is_idempotent(db):
    mid = db.create_match("M", "2026-01-01", "R", 6)
    db.add_shooter("EXISTING", "Old Name", "111", "Duelist")
    entries = [{'alias': 'NEWBIE', 'full_name': 'New Bee', 'sass_number': '222',
                'category': 'Wrangler', 'email': None, 'posse_number': 2,
                'shooting_order': 5}]
    assert db.applyRosterDelta(mid, entries) == 1
    assert db.applyRosterDelta(mid, entries) == 0
    sh = db.get_shooter_by_alias('NEWBIE')
    assert sh['full_name'] == 'New Bee'
    n = db.conn.execute("SELECT COUNT(*) FROM match_shooters WHERE match_id=?",
                        (mid,)).fetchone()[0]
    assert n == 1


def test_maybe_enqueue_roster_noop_on_master(db):
    import tablet_sync
    mid = db.create_match("M", "2026-01-01", "R", 6)
    assert tablet_sync.maybe_enqueue_roster(db, mid, 'X') is None
    assert db.countPending() == 0
