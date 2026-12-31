"""Phase 5: public read-only display routes + templates.

/display is the LIVE FEED: it parrots every score event this device knows about
(inbound slave events, tagged with the source device + master receive time, and
this device's own local entries), newest first. No aggregation, no leaderboard.
"""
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


def _event(match_id, device_id='devA', device_name='Tablet-A', alias='DUSTY',
           stage=1, posse=1, raw=30.0, misses=0, pen=0, bonus=0, seq=1,
           is_sdq=False, is_dnf=False, kind='score'):
    """Build a slave event exactly as the collector receives it."""
    return {
        'event_id': '%s:%s' % (device_id, seq),
        'device_id': device_id,
        'device_name': device_name,
        'type': kind,
        'shooter_alias': alias,
        'stage_number': stage,
        'match_id': match_id,
        'posse': posse,
        'raw_time': raw,
        'misses': misses,
        'penalties': pen,
        'bonus': bonus,
        'is_sdq': is_sdq,
        'is_dnf': is_dnf,
        'ts': '2026-12-30T10:00:00',
    }


def test_display_empty_state(db, monkeypatch):
    c = _client(db, monkeypatch)
    r = c.get('/display')
    assert r.status_code == 200
    assert b'Waiting for the first score' in r.data


def test_display_parrots_event_with_device_and_time(seeded_db, monkeypatch):
    db, ctx = seeded_db
    db.setNavState(match_id=ctx['match_id'])
    ev = _event(ctx['match_id'], raw=30.0, seq=1)
    db.recordIncomingEvent(ev)
    db.touchDevice(ev, '127.0.0.1')
    c = _client(db, monkeypatch)
    r = c.get('/display')
    assert r.status_code == 200
    assert b'DUSTY' in r.data          # shooter
    assert b'Tablet-A' in r.data       # device annotation
    assert b'30.00' in r.data          # raw time parroted verbatim


def test_display_shows_raw_numbers(seeded_db, monkeypatch):
    db, ctx = seeded_db
    db.setNavState(match_id=ctx['match_id'])
    db.recordIncomingEvent(
        _event(ctx['match_id'], raw=41.5, misses=7, pen=8, bonus=9))
    c = _client(db, monkeypatch)
    r = c.get('/display')
    assert b'41.50' in r.data
    assert b'>7<' in r.data            # misses
    assert b'>8<' in r.data            # penalties
    assert b'>9<' in r.data            # bonus


def test_display_annotates_each_device(seeded_db, monkeypatch):
    db, ctx = seeded_db
    db.setNavState(match_id=ctx['match_id'])
    db.recordIncomingEvent(_event(ctx['match_id'], 'devA', 'Tablet-A', seq=1))
    db.recordIncomingEvent(_event(ctx['match_id'], 'devB', 'Tablet-B',
                                  alias='SLIM', seq=1))
    c = _client(db, monkeypatch)
    r = c.get('/display')
    assert b'Tablet-A' in r.data
    assert b'Tablet-B' in r.data
    assert b'DUSTY' in r.data
    assert b'SLIM' in r.data


def test_display_hides_raw_device_number(seeded_db, monkeypatch):
    """An unnamed slave that sends a raw dev-xxxx id shows its posse-derived
    name on the public display, never the device number."""
    db, ctx = seeded_db
    db.setNavState(match_id=ctx['match_id'])
    db.recordIncomingEvent(
        _event(ctx['match_id'], device_id='dev-abc123', device_name='dev-abc123',
               posse=1, seq=1))
    c = _client(db, monkeypatch)
    r = c.get('/display')
    assert b'dev-abc123' not in r.data
    assert b'>p1<' in r.data


def test_display_sdq_flag(seeded_db, monkeypatch):
    db, ctx = seeded_db
    db.setNavState(match_id=ctx['match_id'])
    db.recordIncomingEvent(_event(ctx['match_id'], is_sdq=True))
    c = _client(db, monkeypatch)
    r = c.get('/display')
    assert b'SDQ' in r.data


def test_display_mdq_flag_not_sdq(seeded_db, monkeypatch):
    """A local MDQ writes a 999/is_sdq sentinel row; /display must show MDQ."""
    db, ctx = seeded_db
    db.setNavState(match_id=ctx['match_id'])
    db.set_shooter_mdq(ctx['match_id'], ctx['shooter_a_id'], 1, reason='test')
    c = _client(db, monkeypatch)
    r = c.get('/display')
    assert b'MDQ' in r.data
    assert b'SDQ' not in r.data


def test_display_posse_comes_from_roster(seeded_db, monkeypatch):
    """Posse number is the authoritative roster posse, not the payload's."""
    db, ctx = seeded_db
    db.setNavState(match_id=ctx['match_id'])
    db.recordIncomingEvent(
        _event(ctx['match_id'], stage=3, posse=9))  # payload lies: posse 9
    c = _client(db, monkeypatch)
    r = c.get('/display')
    assert b'>1<' in r.data            # roster posse (1), not 9
    assert b'>9<' not in r.data


def test_display_falls_back_to_latest_match_without_nav(seeded_db, monkeypatch):
    """Regression: on a master whose nav_match_id was never set, /display MUST
    still render the inbound feed instead of an empty board."""
    db, ctx = seeded_db
    # NOTE: deliberately do NOT set nav state here.
    db.recordIncomingEvent(_event(ctx['match_id'], raw=30.0, seq=1))
    c = _client(db, monkeypatch)
    r = c.get('/display')
    assert r.status_code == 200
    assert b'DUSTY' in r.data
    assert b'30.00' in r.data
    # per-shooter breakdown still resolves the same way
    db.score_stage(ctx['match_id'], ctx['shooter_a_id'], ctx['stage_id'],
                   30.0, 0, 0, 0)
    r2 = c.get('/display/shooter/DUSTY')
    assert r2.status_code == 200
    assert b'DUSTY' in r2.data
    assert b'Stage 1' in r2.data


def test_display_shooter_breakdown(seeded_db, monkeypatch):
    db, ctx = seeded_db
    db.setNavState(match_id=ctx['match_id'])
    db.score_stage(ctx['match_id'], ctx['shooter_a_id'], ctx['stage_id'],
                   30.0, 0, 0, 0)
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
