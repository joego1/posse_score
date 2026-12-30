"""Phase 7.4 — single-tablet regression.

A lone tablet with live sync off must behave exactly as before: local scoring
works, nothing is queued for a master, no drain thread starts, and the public
display still renders off the local DB.
"""
import importlib
import sys

import pytest


def _client(db, monkeypatch):
    sys.modules.pop('web_server', None)
    import web_server
    importlib.reload(web_server)
    monkeypatch.setattr(web_server, 'get_db', lambda: db)
    web_server.app.config['TESTING'] = True
    return web_server.app.test_client()


def test_offline_scoring_queues_nothing(seeded_db, monkeypatch):
    db, ctx = seeded_db
    assert (db.getSetting('live_sync_mode') or 'off') == 'off'
    db.setNavState(match_id=ctx['match_id'])

    db.score_stage(ctx['match_id'], ctx['shooter_a_id'], ctx['stage_id'],
                   raw_time=30.0, misses=0, penalties=0, bonus=0,
                   changed_by='local')

    # Nothing was queued for a master.
    assert db.countPending() == 0

    # Display renders locally.
    client = _client(db, monkeypatch)
    html = client.get('/display').get_data(as_text=True)
    assert 'DUSTY' in html
    assert 'under review' not in html.lower()


def test_start_worker_noop_when_not_slave(seeded_db):
    import tablet_sync
    importlib.reload(tablet_sync)
    tablet_sync.start_worker(lambda: seeded_db, interval=10)
    assert tablet_sync.get_state()['running'] is False
    tablet_sync.stop_worker()
