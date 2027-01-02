"""Phase 4: score audit trail (inserts + updates, attribution, CLI/web views)."""
import sys
import importlib
import sqlite3

import pytest


def _setup(db):
    match_id = db.create_match('Audit Match', '2026-01-01', 'Range', 2)
    db.add_stage(match_id, 1, 'Stage 1', 24)
    db.add_stage(match_id, 2, 'Stage 2', 24)
    sid = db.add_shooter('DUSTY', 'Dusty Rhodes', '1', 'Wrangler')
    db.add_shooter_to_match(match_id, sid, posse_number=1, shooting_order=1)
    stages = db.get_match_stages(match_id)
    return match_id, stages[0]['stage_id'], sid


def test_score_insert_logs_audit_row(db):
    match_id, stage_id, shooter_id = _setup(db)
    db.score_stage(match_id, shooter_id, stage_id, 20.5, misses=1, penalties=0,
                   bonus=0, changed_by='Alice', source='web',
                   source_ip='10.0.0.5', device_id='dev-abc')

    logs = db.get_match_audit_logs(match_id)
    assert len(logs) == 1
    log = logs[0]
    assert log['action'] == 'score_add'
    assert log['alias'] == 'DUSTY'
    assert log['stage_number'] == 1
    assert log['changed_by'] == 'Alice'
    assert log['source'] == 'web'
    assert log['source_ip'] == '10.0.0.5'
    assert log['device_id'] == 'dev-abc'
    assert log['previous_values'] is None
    import json
    new = json.loads(log['new_values'])
    assert new['raw_time'] == 20.5
    assert new['misses'] == 1
    assert new['stage_total'] == 25.5


def test_score_update_logs_previous_and_new(db):
    match_id, stage_id, shooter_id = _setup(db)
    db.score_stage(match_id, shooter_id, stage_id, 20.0, changed_by='Alice',
                   source='web', source_ip='10.0.0.5')
    db.score_stage(match_id, shooter_id, stage_id, 22.0, misses=1,
                   changed_by='Bob', source='cli', source_ip=None)

    logs = db.get_match_audit_logs(match_id)
    assert len(logs) == 2
    update = logs[1]
    assert update['action'] == 'score_update'
    assert update['changed_by'] == 'Bob'
    assert update['source'] == 'cli'
    import json
    prev = json.loads(update['previous_values'])
    new = json.loads(update['new_values'])
    assert prev['raw_time'] == 20.0
    assert new['raw_time'] == 22.0
    assert prev['stage_total'] == 20.0
    assert new['stage_total'] == 27.0


def test_audit_logs_limit_and_score_filter(db):
    match_id, stage_id, shooter_id = _setup(db)
    db.score_stage(match_id, shooter_id, stage_id, 20.0, source='cli')
    db.score_stage(match_id, shooter_id, stage_id, 21.0, source='cli')
    db.score_stage(match_id, shooter_id, stage_id, 22.0, source='cli')

    assert len(db.get_match_audit_logs(match_id)) == 3
    assert len(db.get_match_audit_logs(match_id, limit=2)) == 2
    score_id = db.get_shooter_stage_score(match_id, shooter_id, stage_id)['score_id']
    filtered = db.get_match_audit_logs(match_id, score_id=score_id)
    assert len(filtered) == 3


def test_old_schema_migrates_additively(tmp_path):
    """A DB created before the attribution columns gets them added, keeping rows."""
    import posse_scoring_db
    path = str(tmp_path / 'old.db')
    raw = sqlite3.connect(path)
    raw.execute("CREATE TABLE stage_scores (score_id INTEGER PRIMARY KEY)")
    raw.execute("""CREATE TABLE score_audit_log (
        log_id INTEGER PRIMARY KEY AUTOINCREMENT,
        score_id INTEGER NOT NULL,
        previous_values TEXT,
        new_values TEXT,
        changed_by TEXT,
        changed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )""")
    raw.execute(
        "INSERT INTO score_audit_log (score_id, previous_values, new_values, changed_by) "
        "VALUES (1, '{}', '{}', 'legacy')")
    raw.commit()
    raw.close()

    d = posse_scoring_db.PosseScoringDB(path)
    cols = {r['name'] for r in d.conn.execute("PRAGMA table_info(score_audit_log)")}
    assert {'action', 'source', 'source_ip', 'device_id'}.issubset(cols)
    row = d.conn.execute("SELECT changed_by, action FROM score_audit_log").fetchone()
    assert row['changed_by'] == 'legacy'
    assert row['action'] is None  # legacy rows preserved unchanged
    d.close()


def test_cli_audit_prints_entries(db, monkeypatch, capsys):
    import posse_scoring_cmd
    import tablet_sync
    monkeypatch.setattr(tablet_sync, 'start_worker', lambda *a, **k: None)
    match_id, stage_id, shooter_id = _setup(db)
    db.score_stage(match_id, shooter_id, stage_id, 20.0, changed_by='Alice',
                   source='web', source_ip='10.0.0.5')
    db.score_stage(match_id, shooter_id, stage_id, 22.0, changed_by='Bob',
                   source='web', source_ip='10.0.0.6')

    sh = posse_scoring_cmd.PosseScoringShell(db=db)
    sh.do_audit(str(match_id))
    out = capsys.readouterr().out
    assert 'Score audit log' in out
    assert 'DUSTY' in out
    assert 'score_add' in out
    assert 'score_update' in out
    assert '10.0.0.5' in out
    assert 'Raw: 20.0->22.0' in out


def _client(db, monkeypatch):
    sys.modules.pop('web_server', None)
    import web_server
    importlib.reload(web_server)
    monkeypatch.setattr(web_server, 'get_db', lambda: db)
    web_server.app.config['TESTING'] = True
    return web_server.app.test_client()


def test_web_audit_route_shows_entries(seeded_db, monkeypatch):
    db, ctx = seeded_db
    db.setNavState(match_id=ctx['match_id'])
    db.score_stage(ctx['match_id'], ctx['shooter_a_id'], ctx['stage_id'], 25.0,
                   changed_by='Alice', source='web', source_ip='10.0.0.9')
    c = _client(db, monkeypatch)
    r = c.get('/audit')
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    assert 'Score Audit Log' in html
    assert 'DUSTY' in html
    assert 'score_add' in html
    assert '10.0.0.9' in html


def test_web_api_score_records_source_ip_and_device(seeded_db, monkeypatch):
    db, ctx = seeded_db
    db.setNavState(match_id=ctx['match_id'])
    c = _client(db, monkeypatch)
    r = c.post('/api/score', json={
        'shooter_alias': 'DUSTY',
        'stage': 1,
        'raw_time': 31.5,
        'misses': 0,
        'penalties': 0,
        'bonus': 0,
        'scorer': 'Tablet-7',
    }, headers={'X-Device-Id': 'dev-tablet7'})
    assert r.status_code == 200
    logs = db.get_match_audit_logs(ctx['match_id'])
    assert len(logs) == 1
    log = logs[0]
    assert log['action'] == 'score_add'
    assert log['source'] == 'web'
    assert log['source_ip'] == '127.0.0.1'
    assert log['device_id'] == 'dev-tablet7'
    assert log['changed_by'] == 'Tablet-7'
