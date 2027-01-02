"""Phase 10: auth lite (optional 4-digit match PIN) + offline hardening."""
import importlib
import os
import sqlite3
import sys

import pytest


def _make_db(path):
    import posse_scoring_db
    d = posse_scoring_db.PosseScoringDB(str(path))
    d.init_database()
    d.ensure_schema_updates()
    return d


def _seed_match(d):
    mid = d.create_match("PIN Match", "2026-01-01", "Range", 6)
    for n in range(1, 7):
        d.add_stage(mid, n, f"Stage {n}", 24)
    a = d.add_shooter("DUSTY", "Dusty Rhodes", "12345", "Wrangler")
    b = d.add_shooter("SLIM", "Slim Jim", "54321", "Duelist")
    d.add_shooter_to_match(mid, a, posse_number=1, shooting_order=1)
    d.add_shooter_to_match(mid, b, posse_number=1, shooting_order=2)
    d.setNavState(match_id=mid)
    return mid


def _client(db, monkeypatch):
    """Fresh real web_server app pointing at the fixture DB."""
    sys.modules.pop('web_server', None)
    import web_server
    importlib.reload(web_server)
    monkeypatch.setattr(web_server, 'get_db', lambda: db)
    web_server.app.config['TESTING'] = True
    web_server._pin_attempts.clear()
    return web_server.app.test_client(), web_server


def _shell(db, monkeypatch):
    import posse_scoring_cmd
    import tablet_sync
    monkeypatch.setattr(tablet_sync, 'start_worker', lambda *a, **k: None)
    sh = posse_scoring_cmd.PosseScoringShell(db=db)
    # Keep CLI seed/export tests from writing into the real Downloads folder.
    monkeypatch.setattr(sh, '_get_downloads_dir', lambda: None)
    if not sh.current_match_id:
        matches = db.list_matches()
        if matches:
            sh.current_match_id = matches[0]['match_id']
    return sh


# ----------------------------------------------------------------------
# Default (no PIN): everything open
# ----------------------------------------------------------------------
def test_default_open_no_pin(seeded_db, monkeypatch):
    db, ctx = seeded_db
    db.setNavState(match_id=ctx['match_id'])
    c, ws = _client(db, monkeypatch)
    assert not ws._pinRequired()
    assert c.get('/scoring').status_code == 200
    assert c.get('/sync').status_code == 200
    assert c.get('/api/ping').status_code == 200
    assert c.get('/sync/status').status_code == 200
    assert c.post('/api/score', json={}).status_code != 401


# ----------------------------------------------------------------------
# Gate when PIN is set
# ----------------------------------------------------------------------
def test_pin_set_redirects_html_and_401s_api(seeded_db, monkeypatch):
    db, ctx = seeded_db
    db.setSetting('match_pin', '4271')
    c, ws = _client(db, monkeypatch)
    assert ws._pinRequired()

    r = c.get('/scoring')
    assert r.status_code == 302
    assert '/unlock' in r.headers['Location']

    r = c.get('/sync/status')
    assert r.status_code == 401
    assert r.get_json()['error'] == 'PIN required'

    r = c.get('/api/roster')
    assert r.status_code == 401
    assert r.get_json()['error'] == 'PIN required'

    r = c.get('/collect/status')
    assert r.status_code == 401

    r = c.post('/api/score', json={'raw_time': 30})
    assert r.status_code == 401
    assert r.get_json()['error'] == 'PIN required'

    r = c.post('/sync/upload')
    assert r.status_code == 401


def test_pin_exempt_routes_stay_open(seeded_db, monkeypatch):
    db, ctx = seeded_db
    db.setSetting('match_pin', '4271')
    c, ws = _client(db, monkeypatch)
    assert c.get('/display').status_code == 200
    assert c.get('/display/shooter/DUSTY').status_code == 200
    assert c.get('/api/ping').status_code == 200
    assert c.get('/unlock').status_code == 200
    assert c.get('/unlock').data == c.get('/unlock').data


def test_wrong_pin_rejected_and_rate_limited(seeded_db, monkeypatch):
    db, ctx = seeded_db
    db.setSetting('match_pin', '4271')
    c, ws = _client(db, monkeypatch)

    r = c.post('/unlock', data={'pin': '0000', 'next': '/scoring'})
    assert r.status_code == 200
    assert b'Incorrect PIN' in r.data
    # still locked
    assert c.get('/scoring').status_code == 302

    # 5 failures in the window -> subsequent attempt is rate limited
    for _ in range(4):
        r = c.post('/unlock', data={'pin': '9999'})
        assert r.status_code == 200
    r = c.post('/unlock', data={'pin': '4271'})
    assert r.status_code == 429
    assert c.get('/scoring').status_code == 302


def test_correct_pin_sets_persistent_session_and_allows_writes(seeded_db, monkeypatch):
    db, ctx = seeded_db
    db.setNavState(match_id=ctx['match_id'])
    db.setSetting('match_pin', '4271')
    c, ws = _client(db, monkeypatch)

    r = c.post('/unlock', data={'pin': '4271', 'next': '/scoring'})
    assert r.status_code == 302
    assert r.headers['Location'].endswith('/scoring')
    cookie = r.headers.get('Set-Cookie', '')
    assert 'Expires=' in cookie  # permanent (long-lived) cookie

    assert c.get('/scoring').status_code == 200
    assert c.get('/sync').status_code == 200
    r = c.post('/api/score', json={'raw_time': 30, 'shooter_id': ctx['shooter_a_id'],
                                   'stage_number': 1})
    assert r.status_code != 401

    # logout re-locks
    r = c.post('/logout')
    assert r.status_code == 302
    assert c.get('/scoring').status_code == 302
    assert c.get('/sync/status').status_code == 401


def test_changing_pin_re_locks_existing_session(seeded_db, monkeypatch):
    db, ctx = seeded_db
    db.setNavState(match_id=ctx['match_id'])
    db.setSetting('match_pin', '4271')
    c, ws = _client(db, monkeypatch)
    assert c.post('/unlock', data={'pin': '4271'}).status_code == 302
    assert c.get('/scoring').status_code == 200
    db.setSetting('match_pin', '8888')
    assert c.get('/scoring').status_code == 302
    assert c.get('/sync/status').status_code == 401


def test_x_match_pin_header_accepted(seeded_db, monkeypatch):
    db, ctx = seeded_db
    db.setSetting('match_pin', '4271')
    c, ws = _client(db, monkeypatch)

    assert c.get('/sync/status', headers={'X-Match-Pin': '0000'}).status_code == 401
    r = c.get('/sync/status', headers={'X-Match-Pin': '4271'})
    assert r.status_code == 200
    r = c.get('/api/roster', headers={'X-Match-Pin': '4271'})
    assert r.status_code == 200

    # collector ingest accepted with the matching header
    ev = {'event_id': 'dev1:1', 'device_id': 'dev1', 'device_name': 'T1',
          'type': 'score', 'shooter_alias': 'DUSTY', 'stage_number': 1,
          'match_id': ctx['match_id'], 'posse': 1, 'raw_time': 30,
          'misses': 0, 'penalties': 0, 'bonus': 0,
          'is_sdq': False, 'is_dnf': False, 'ts': '2026-01-01T10:00:00'}
    r = c.post('/collect/events', json={'events': [ev]},
               headers={'X-Match-Pin': '4271'})
    assert r.status_code == 200
    assert 'dev1:1' in r.get_json()['accepted']

    # OPTIONS preflight stays open for cross-device uploads
    assert c.options('/sync/upload').status_code == 200


def test_clear_pin_turns_gate_off(seeded_db, monkeypatch):
    db, ctx = seeded_db
    db.setNavState(match_id=ctx['match_id'])
    db.setSetting('match_pin', '4271')
    c, ws = _client(db, monkeypatch)
    assert c.get('/scoring').status_code == 302
    db.setSetting('match_pin', '')
    assert c.get('/scoring').status_code == 200
    assert c.get('/sync/status').status_code == 200


# ----------------------------------------------------------------------
# CLI PIN management
# ----------------------------------------------------------------------
def test_cli_set_show_clear_pin(db, monkeypatch, capsys):
    sh = _shell(db, monkeypatch)
    sh.do_show_pin('')
    assert 'not set' in capsys.readouterr().out

    sh.do_set_pin('12')
    assert 'Usage' in capsys.readouterr().out
    assert db.getSetting('match_pin') in (None, '')

    sh.do_set_pin('abcd')
    assert 'Usage' in capsys.readouterr().out

    sh.do_set_pin('4271')
    assert db.getSetting('match_pin') == '4271'
    capsys.readouterr()

    sh.do_show_pin('')
    assert '4271' in capsys.readouterr().out

    sh.do_clear_pin('')
    assert not db.getSetting('match_pin')


# ----------------------------------------------------------------------
# Seed propagation + offline gate on slave
# ----------------------------------------------------------------------
def test_cli_seed_carries_pin_and_strips_master_keys(seeded_db, tmp_path, monkeypatch):
    db, ctx = seeded_db
    db.setSetting('match_pin', '4271')
    db.setSetting('device_id', 'master-h1')
    db.setSetting('live_sync_mode', 'master')
    db.setMasterUrl('http://192.168.0.200:5000')
    db.setSetting('device_name', 'Master H1')
    sh = _shell(db, monkeypatch)
    seed_path = str(tmp_path / 'seed.db')
    sh.do_seed(seed_path)

    conn = sqlite3.connect(seed_path)
    conn.row_factory = sqlite3.Row
    meta = {r['key']: r['value'] for r in conn.execute(
        "SELECT key, value FROM database_metadata")}
    assert meta.get('match_pin') == '4271'
    assert meta.get('device_role') == 'slave'
    for key in ('live_sync_mode', 'master_url', 'device_id', 'device_name'):
        assert key not in meta
    assert conn.execute("SELECT COUNT(*) FROM match_shooters").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM stage_scores").fetchone()[0] == 0
    conn.close()


def test_cli_and_web_seed_sanitization_match(seeded_db, tmp_path, monkeypatch):
    db, ctx = seeded_db
    db.setSetting('match_pin', '4271')
    db.setSetting('device_id', 'master-h1')
    db.setSetting('live_sync_mode', 'master')
    db.setMasterUrl('http://192.168.0.200:5000')
    db.setSetting('device_name', 'Master H1')

    # CLI seed copy
    sh = _shell(db, monkeypatch)
    cli_seed = str(tmp_path / 'cli_seed.db')
    sh.do_seed(cli_seed)

    # Web sanitized copy
    web_seed = str(tmp_path / 'web_seed.db')
    dst = sqlite3.connect(web_seed)
    db.conn.backup(dst)
    c, ws = _client(db, monkeypatch)
    ws._sanitize_seed(dst)
    dst.commit()
    dst.close()

    def meta_of(path):
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        rows = {r['key']: r['value'] for r in conn.execute(
            "SELECT key, value FROM database_metadata")}
        conn.close()
        return rows

    a, b = meta_of(cli_seed), meta_of(web_seed)
    assert a == b
    assert a.get('match_pin') == '4271'
    assert a.get('device_role') == 'slave'
    for key in ('live_sync_mode', 'master_url', 'device_id', 'device_name'):
        assert key not in a


def test_seed_pin_gates_slave_local_web_offline(seeded_db, tmp_path, monkeypatch):
    db, ctx = seeded_db
    db.setSetting('match_pin', '4271')
    db.setSetting('device_id', 'master-h1')
    sh = _shell(db, monkeypatch)
    seed_path = str(tmp_path / 'seed.db')
    sh.do_seed(seed_path)

    # Slave loads the seed file (no master connection, no master_url).
    slave = _make_db(tmp_path / 'slave.db')
    slave.close()
    os.replace(seed_path, str(tmp_path / 'slave.db'))
    slave = _make_db(tmp_path / 'slave.db')
    assert slave.getSetting('match_pin') == '4271'
    assert not slave.getMasterUrl()
    matches = slave.list_matches()
    if matches:
        slave.setNavState(match_id=matches[0]['match_id'])

    c, ws = _client(slave, monkeypatch)
    assert ws._pinRequired()
    assert c.get('/scoring').status_code == 302
    assert c.get('/sync/status').status_code == 401

    assert c.post('/unlock', data={'pin': '4271', 'next': '/scoring'}).status_code == 302
    assert c.get('/scoring').status_code == 200

    # Local scoring works with no master connection at all.
    r = c.post('/api/score', json={'raw_time': 31.25,
                                   'shooter_id': ctx['shooter_a_id'],
                                   'stage_number': 1})
    assert r.status_code != 401
    slave.close()


def test_web_load_seed_preserves_pin_and_click_offline_load(seeded_db, tmp_path, monkeypatch):
    db, ctx = seeded_db
    db.setSetting('match_pin', '4271')
    sh = _shell(db, monkeypatch)
    seed_path = str(tmp_path / 'seed.db')
    sh.do_seed(seed_path)

    slave = _make_db(tmp_path / 'slave2.db')
    c, ws = _client(slave, monkeypatch)
    # Before seed: no pin, open.
    assert c.get('/sync').status_code == 200

    with open(seed_path, 'rb') as f:
        r = c.post('/sync/load_seed',
                   data={'seed_file': (f, 'seed.db')},
                   content_type='multipart/form-data')
    assert r.status_code in (200, 302)
    # Reload app against the (now replaced) DB handle.
    slave = _make_db(tmp_path / 'slave2.db')
    matches = slave.list_matches()
    if matches:
        slave.setNavState(match_id=matches[0]['match_id'])
    c, ws = _client(slave, monkeypatch)
    assert ws._pinRequired()
    assert c.get('/scoring').status_code == 302
    assert c.post('/unlock', data={'pin': '4271'}).status_code == 302
    assert c.get('/scoring').status_code == 200
    slave.close()


# ----------------------------------------------------------------------
# Outgoing sync paths present X-Match-Pin
# ----------------------------------------------------------------------
def test_tablet_sync_sends_pin_header(db, monkeypatch):
    db.setMasterUrl('http://master:5000')
    db.setSetting('match_pin', '4271')
    seen = {}

    class R:
        def raise_for_status(self):
            pass
        def json(self):
            return {}

    def fake_post(url, **kwargs):
        seen['url'] = url
        seen['headers'] = kwargs.get('headers')
        return R()

    monkeypatch.setattr('requests.post', fake_post)
    import tablet_sync
    tablet_sync.ping_master(lambda: db)
    assert seen['url'].endswith('/collect/ping')
    assert seen['headers'] == {'X-Match-Pin': '4271'}

    seen.clear()
    tablet_sync._post_batch('http://master:5000', [{'event_id': 'x'}], pin='4271')
    assert seen['url'].endswith('/collect/events')
    assert seen['headers'] == {'X-Match-Pin': '4271'}

    # master_pin overrides the seed pin for outgoing requests
    db.setSetting('master_pin', '1234')
    tablet_sync.ping_master(lambda: db)
    assert seen['headers'] == {'X-Match-Pin': '1234'}


def test_drain_once_passes_pin_when_set(db, monkeypatch):
    import tablet_sync
    tablet_sync.stop_worker()
    db.setMasterUrl('http://master:5000')
    db.setSetting('match_pin', '4271')
    eid = db.enqueueEvent('score', {'shooter_alias': 'A', 'stage_number': 1})
    captured = {}

    def fake_post_batch(url, batch, timeout=8, match_id=None, pin=None):
        captured['pin'] = pin
        return {'accepted': [eid]}

    monkeypatch.setattr(tablet_sync, '_post_batch', fake_post_batch)
    assert tablet_sync.drain_once(lambda: db) == 1
    assert captured['pin'] == '4271'


# ----------------------------------------------------------------------
# Offline file reconciliation (Task 10.7)
# ----------------------------------------------------------------------
def test_export_db_import_db_merge_offline(tmp_path, monkeypatch, capsys):
    master = _make_db(tmp_path / 'master.db')
    slave = _make_db(tmp_path / 'slave.db')
    mid = _seed_match(master)
    _seed_match(slave)
    master.setSetting('match_pin', '4271')
    slave.setSetting('match_pin', '4271')

    # Slave scores locally.
    sh_slave = _shell(slave, monkeypatch)
    stages = slave.get_match_stages(mid)
    shooter = slave.get_shooter_by_alias('DUSTY')
    slave.score_stage(mid, shooter['shooter_id'], stages[0]['stage_id'],
                      32.5, 1, 0, 0)
    export_path = str(tmp_path / 'slave_scored.db')
    sh_slave.do_export_db(export_path)
    assert 'exported' in capsys.readouterr().out.lower()
    assert os.path.exists(export_path)

    # Master imports the file into sync_uploads/ (redirect module path to tmp).
    import posse_scoring_cmd
    monkeypatch.setattr(posse_scoring_cmd, '__file__',
                        str(tmp_path / 'posse_scoring_cmd.py'))
    master.current_match_id = mid
    sh_master = _shell(master, monkeypatch)
    sh_master.current_match_id = mid
    monkeypatch.chdir(tmp_path)
    sh_master.do_import_db(export_path)
    out = capsys.readouterr().out
    assert 'Imported' in out
    uploads = os.path.join(str(tmp_path), 'sync_uploads')
    assert os.listdir(uploads) == ['slave_scored.db']

    # Merge the imported file (accept walk-ons automatically: none here).
    report = master.mergeFromSlaveDb(os.path.join(uploads, 'slave_scored.db'), mid)
    assert report['scores_added'] == 1
    master.close()
    slave.close()


def test_web_master_import_file_and_review_merge(tmp_path, monkeypatch):
    master = _make_db(tmp_path / 'master.db')
    slave = _make_db(tmp_path / 'slave.db')
    mid = _seed_match(master)
    _seed_match(slave)
    stages = slave.get_match_stages(mid)
    shooter = slave.get_shooter_by_alias('DUSTY')
    slave.score_stage(mid, shooter['shooter_id'], stages[0]['stage_id'],
                      40.0, 0, 1, 0)
    slave.close()

    c, ws = _client(master, monkeypatch)
    monkeypatch.setattr(ws, 'SYNC_UPLOAD_DIR', str(tmp_path / 'sync_uploads'))
    os.makedirs(str(tmp_path / 'sync_uploads'), exist_ok=True)
    with open(slave.db_path, 'rb') as f:
        r = c.post('/sync/upload',
                   data={'db_file': (f, 'posse1_scored.db')},
                   content_type='multipart/form-data',
                   headers={'X-Requested-With': 'XMLHttpRequest'})
    assert r.status_code == 200
    assert r.get_json()['ok'] is True
    saved = r.get_json()['filename']
    assert os.path.exists(os.path.join(str(tmp_path / 'sync_uploads'), saved))

    r = c.get('/sync/review')
    assert r.status_code == 200
    r = c.post('/sync/apply')
    assert r.status_code == 302
    # /sync/apply merges and cleans up the uploaded file.
    assert not os.path.exists(os.path.join(str(tmp_path / 'sync_uploads'), saved))
    results = master.get_match_results(mid)
    assert any(row['alias'] == 'DUSTY' for row in results)
    master.close()


def test_web_export_db_downloads(seeded_db, tmp_path, monkeypatch):
    db, ctx = seeded_db
    downloads = tmp_path / 'Downloads'
    downloads.mkdir()
    c, ws = _client(db, monkeypatch)
    monkeypatch.setattr(ws, '_get_downloads_dir', lambda: str(downloads))
    r = c.post('/sync/export_db_downloads')
    assert r.status_code == 302
    files = os.listdir(str(downloads))
    assert len(files) == 1 and files[0].endswith('.db')
