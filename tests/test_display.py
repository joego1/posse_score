"""Phase 5: public read-only display routes + templates."""
import pytest


def _client(db, monkeypatch):
    """Flask test client for the real web_server app, DB swapped to the fixture.

    test_collector_ingest replaces sys.modules['web_server'] with a stub and does
    not restore it, so force a clean re-import of the real module here.
    """
    import sys
    import importlib
    sys.modules.pop('web_server', None)
    import web_server
    importlib.reload(web_server)
    monkeypatch.setattr(web_server, 'get_db', lambda: db)
    web_server.app.config['TESTING'] = True
    return web_server.app.test_client()


def _score(db, ctx, alias='DUSTY', stage=1, t=30.0):
    sid = ctx['shooter_a_id'] if alias == ctx['alias_a'] else ctx['shooter_b_id']
    db.score_stage(ctx['match_id'], sid, ctx['stage_id'], t, 0, 0, 0)


def test_display_empty_state(db, monkeypatch):
    c = _client(db, monkeypatch)
    r = c.get('/display')
    assert r.status_code == 200
    assert b'No scores yet' in r.data


def test_display_shows_scored_shooter(seeded_db, monkeypatch):
    db, ctx = seeded_db
    db.setNavState(match_id=ctx['match_id'])
    _score(db, ctx, 'DUSTY', 1, 30.0)
    c = _client(db, monkeypatch)
    r = c.get('/display')
    assert r.status_code == 200
    assert b'DUSTY' in r.data
    assert b'30.00' in r.data
    assert b'under review' not in r.data


def test_display_falls_back_to_latest_match_without_nav(seeded_db, monkeypatch):
    """Regression: on a master whose nav_match_id was never set (match created
    via the web UI, or DB carried over), /display MUST still render the match's
    scores instead of an empty board."""
    db, ctx = seeded_db
    # NOTE: deliberately do NOT set nav state here.
    _score(db, ctx, 'DUSTY', 1, 30.0)
    c = _client(db, monkeypatch)
    r = c.get('/display')
    assert r.status_code == 200
    assert b'DUSTY' in r.data
    assert b'30.00' in r.data
    # per-shooter breakdown resolves the same way
    r2 = c.get('/display/shooter/DUSTY')
    assert r2.status_code == 200
    assert b'DUSTY' in r2.data
    assert b'Stage 1' in r2.data


def test_display_flag_badge(seeded_db, monkeypatch):
    db, ctx = seeded_db
    db.setNavState(match_id=ctx['match_id'])
    _score(db, ctx, 'DUSTY', 1, 30.0)
    db.createFlag('duplicate_score', 'error',
                  {'device_id': 'd1', 'shooter_alias': 'DUSTY', 'stage_number': 1,
                   'event_id': 'e1'}, 'DUSTY stage 1 scored twice')
    c = _client(db, monkeypatch)
    r = c.get('/display')
    assert b'under review' in r.data


def test_display_flags_off_hides_badge(seeded_db, monkeypatch):
    db, ctx = seeded_db
    db.setNavState(match_id=ctx['match_id'])
    _score(db, ctx, 'DUSTY', 1, 30.0)
    db.createFlag('duplicate_score', 'error',
                  {'device_id': 'd1', 'shooter_alias': 'DUSTY', 'stage_number': 1,
                   'event_id': 'e1'}, 'conflict')
    db.setSetting('display_show_flags', 'off')
    c = _client(db, monkeypatch)
    r = c.get('/display')
    assert b'under review' not in r.data


def test_display_flags_details_shows_message(seeded_db, monkeypatch):
    db, ctx = seeded_db
    db.setNavState(match_id=ctx['match_id'])
    _score(db, ctx, 'DUSTY', 1, 30.0)
    db.createFlag('duplicate_score', 'error',
                  {'device_id': 'd1', 'shooter_alias': 'DUSTY', 'stage_number': 1,
                   'event_id': 'e1'}, 'DUSTY stage 1 scored twice')
    db.setSetting('display_show_flags', 'details')
    c = _client(db, monkeypatch)
    r = c.get('/display')
    assert b'scored twice' in r.data


def test_display_shooter_breakdown(seeded_db, monkeypatch):
    db, ctx = seeded_db
    db.setNavState(match_id=ctx['match_id'])
    _score(db, ctx, 'DUSTY', 1, 30.0)
    c = _client(db, monkeypatch)
    r = c.get('/display/shooter/DUSTY')
    assert r.status_code == 200
    assert b'DUSTY' in r.data
    assert b'Stage 1' in r.data


def test_display_config_sets_setting(seeded_db, monkeypatch):
    db, ctx = seeded_db
    c = _client(db, monkeypatch)
    r = c.post('/display/config', data={'display_show_flags': 'details'})
    assert r.status_code == 302
    assert db.getSetting('display_show_flags') == 'details'
    # invalid value is ignored
    c.post('/display/config', data={'display_show_flags': 'bogus'})
    assert db.getSetting('display_show_flags') == 'details'
