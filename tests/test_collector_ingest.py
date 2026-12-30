"""Phase 3: collector ingest blueprint (integration, stubbed web_server)."""
import sys
import types

import pytest


def _client(db):
    """Flask test client with collector registered and web_server stubbed."""
    stub = types.ModuleType('web_server')
    stub.get_db = lambda: db
    stub.state = {}
    stub.invalidate_all_db_connections = lambda: None
    stub.log_score_action = lambda *a, **k: None
    sys.modules['web_server'] = stub
    sys.modules.pop('collector', None)
    import collector
    from flask import Flask
    app = Flask(__name__)
    app.register_blueprint(collector.collector)
    return app.test_client()


def _score(alias, stage, raw_time, dev='d1', eid=None, **kw):
    ev = {'event_id': eid or f'{dev}:{alias}:{stage}:{raw_time}', 'device_id': dev,
          'device_name': dev, 'type': 'score', 'shooter_alias': alias,
          'stage_number': stage, 'raw_time': raw_time, 'misses': kw.get('misses', 0),
          'penalties': kw.get('penalties', 0)}
    ev.update({k: v for k, v in kw.items() if k in ('is_sdq', 'is_dnf', 'bonus')})
    return ev


def test_events_endpoint_ingests_and_dedupes(seeded_db):
    db, ctx = seeded_db
    db.setNavState(match_id=ctx['match_id'])
    c = _client(db)
    ev = _score(ctx['alias_a'], 1, 30.0)
    r1 = c.post('/collect/events', json={'events': [ev]})
    assert r1.status_code == 200
    assert ev['event_id'] in r1.get_json()['accepted']
    r2 = c.post('/collect/events', json={'events': [ev]})
    assert ev['event_id'] in r2.get_json()['duplicate']
    assert db.incomingCount() == 1


def test_event_applied_to_master_with_source_device(seeded_db):
    db, ctx = seeded_db
    db.setNavState(match_id=ctx['match_id'])
    c = _client(db)
    ev = _score(ctx['alias_a'], 1, 42.5, dev='tabletA')
    c.post('/collect/events', json={'events': [ev]})
    sc = db.get_shooter_stage_score(ctx['match_id'], ctx['shooter_a_id'], ctx['stage_id'])
    assert sc is not None
    assert sc['source_device_id'] == 'tabletA'


def test_conflicting_score_from_other_device_flags(seeded_db):
    db, ctx = seeded_db
    db.setNavState(match_id=ctx['match_id'])
    c = _client(db)
    c.post('/collect/events', json={'events': [_score(ctx['alias_a'], 1, 40.0, dev='dA')]})
    c.post('/collect/events', json={'events': [_score(ctx['alias_a'], 1, 25.0, dev='dB')]})
    rules = {f['rule'] for f in db.getOpenFlags()}
    assert 'duplicate_score' in rules


def test_ping_records_heartbeat_and_status(seeded_db):
    db, ctx = seeded_db
    c = _client(db)
    r = c.post('/collect/ping', json={'device_id': 'tab1', 'device_name': 'Tablet 1', 'posse': 1})
    assert r.get_json().get('pong') is True
    devs = {d['device_id'] for d in db.getDevicesWithComms()}
    assert 'tab1' in devs
    s = c.get('/collect/status').get_json()
    assert s['incoming_count'] == 0
    assert any(d['device_id'] == 'tab1' for d in s['devices'])


def test_heartbeat_alias(seeded_db):
    db, ctx = seeded_db
    c = _client(db)
    r = c.post('/collect/heartbeat', json={'device_id': 'tab2', 'device_name': 'T2'})
    assert r.get_json().get('ok') is True
    assert 'tab2' in {d['device_id'] for d in db.getDevicesWithComms()}


def test_options_cors_preflight(seeded_db):
    db, ctx = seeded_db
    c = _client(db)
    r = c.options('/collect/events')
    assert r.headers.get('Access-Control-Allow-Origin') == '*'
