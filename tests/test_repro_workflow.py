"""Repro: operator tablet workflow — does stage 1 survive a seed fetch + drain?"""
import importlib
import os
import shutil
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
    d.add_shooter_to_match(mid, a, posse_number=1, shooting_order=1)
    d.setNavState(match_id=mid)
    return mid


def test_workflow_stage1_after_fetch_seed(tmp_path, monkeypatch):
    master = _make_db(tmp_path / "master.db")
    _seed(master)
    slave = _make_db(tmp_path / "slave.db")   # EMPTY tablet

    sys.modules.pop('web_server', None)
    import web_server
    importlib.reload(web_server)
    holder = {'db': slave}
    monkeypatch.setattr(web_server, 'get_db', lambda: holder['db'])
    web_server.app.config['TESTING'] = True
    client = web_server.app.test_client()

    import tablet_sync
    importlib.reload(tablet_sync)

    def fake_post(url, batch, timeout=8, match_id=None):
        body = {'events': batch}
        if match_id is not None:
            body['match_id'] = match_id
        r = client.post('/collect/events', json=body)
        return r.get_json()
    monkeypatch.setattr(tablet_sync, '_post_batch', fake_post)

    # --- Operator configures the tablet as a slave ---
    slave.setDeviceRole('slave')
    slave.setSetting('live_sync_mode', 'slave')
    slave.setSetting('device_id', 'slaveA')
    slave.setMasterUrl('http://master')

    # --- Fetch seed from master via real route ---
    holder['db'] = master
    r = client.get('/sync/download_seed')
    assert r.status_code == 200, r.get_data(as_text=True)[:200]
    seed_bytes = r.get_data()

    holder['db'] = slave
    db_path = os.path.abspath(slave.db_path)
    tmp = db_path + '.seed_tmp'
    with open(tmp, 'wb') as f:
        f.write(seed_bytes)
    saved = web_server._capture_preserve_settings(slave)
    slave.conn.close()
    shutil.move(tmp, db_path)
    slave.connect()
    web_server._restore_preserve_settings(slave, saved)

    print("\nAFTER SEED: live_sync_mode=", slave.getSetting('live_sync_mode'),
          "master_url=", slave.getMasterUrl(),
          "matches=", [m['match_id'] for m in slave.list_matches()])
    mid = slave.list_matches()[0]['match_id']

    # --- Score stages 1, 2, 3 ---
    for stage, t in ((1, 20.0), (2, 23.0), (3, 56.0)):
        r = client.post('/api/score', json={
            'shooter_alias': 'DUSTY', 'stage': stage, 'raw_time': t,
            'misses': 0, 'penalties': 0, 'bonus': 0,
            'is_sdq': False, 'is_dnf': False, 'scorer': 'tester', 'match_id': mid,
        })
        assert r.status_code == 200 and r.get_json().get('success'), r.get_data(as_text=True)

    import json
    queued = sorted(json.loads(r['payload'])['stage_number']
                    for r in map(dict, slave.conn.execute("SELECT payload FROM sync_outbox")))
    print("queued stages:", queued)
    assert queued == [1, 2, 3], f"stage 1 not queued: {queued}"

    # --- Drain into master ---
    holder['db'] = master
    n = tablet_sync.drain_once(lambda: slave)
    print("drained:", n, "master incoming:", master.incomingCount())
    rows = [dict(r) for r in master.conn.execute(
        "SELECT s.stage_number, ss.raw_time FROM stage_scores ss JOIN stages s ON s.stage_id=ss.stage_id")]
    print("MASTER stage_scores:", rows)
    stages_on_master = sorted(r['stage_number'] for r in rows)
    master.close(); slave.close()
    assert stages_on_master == [1, 2, 3], f"stage 1 missing on master: {stages_on_master}"
