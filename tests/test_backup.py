"""Phase 5: backup & restore (WAL-safe snapshots, CLI, auto-backup rotation)."""
import os
import sqlite3
import time

import pytest

import backup


def _setup(db):
    match_id = db.create_match('Backup Match', '2026-01-01', 'Range', 1)
    db.add_stage(match_id, 1, 'Stage 1', 24)
    sid = db.add_shooter('DUSTY', 'Dusty Rhodes', '1', 'Wrangler')
    db.add_shooter_to_match(match_id, sid, posse_number=1, shooting_order=1)
    stage_id = db.get_match_stages(match_id)[0]['stage_id']
    return match_id, stage_id, sid


def _count(path, table):
    conn = sqlite3.connect(path)
    try:
        return conn.execute('SELECT COUNT(*) FROM %s' % table).fetchone()[0]
    finally:
        conn.close()


def test_backup_includes_wal_resident_writes(tmp_path, db):
    db.conn.execute('PRAGMA journal_mode=WAL')
    db.conn.execute('PRAGMA wal_autocheckpoint=0')
    match_id, stage_id, shooter_id = _setup(db)
    db.score_stage(match_id, shooter_id, stage_id, 21.5, source='cli')
    assert os.path.exists(db.db_path + '-wal')

    dest = str(tmp_path / 'wal_backup.db')
    backup.backupDb(db.db_path, dest)
    assert _count(dest, 'stage_scores') == 1
    conn = sqlite3.connect(dest)
    try:
        raw = conn.execute('SELECT raw_time FROM stage_scores').fetchone()[0]
    finally:
        conn.close()
    assert raw == 21.5


def test_restore_round_trip_and_safety_copy(tmp_path, db):
    match_id, stage_id, shooter_id = _setup(db)
    db.score_stage(match_id, shooter_id, stage_id, 20.0, source='cli')
    snap = str(tmp_path / 'snap.db')
    backup.backupDb(db.db_path, snap)

    # Change the live DB after the snapshot
    db.score_stage(match_id, shooter_id, stage_id, 99.0, source='cli')
    assert _count(db.db_path, 'stage_scores') == 1
    assert db.get_shooter_stage_score(match_id, shooter_id, stage_id)['raw_time'] == 99.0

    db.close()
    safety = backup.restoreDb(snap, db.db_path, safetyCopy=True)

    assert safety is not None and os.path.exists(safety)
    restored = sqlite3.connect(db.db_path)
    try:
        raw = restored.execute('SELECT raw_time FROM stage_scores').fetchone()[0]
    finally:
        restored.close()
    assert raw == 20.0
    assert not os.path.exists(db.db_path + '-wal')


def test_restore_refuses_corrupt_backup(tmp_path, db):
    match_id, stage_id, shooter_id = _setup(db)
    bad = tmp_path / 'corrupt.db'
    bad.write_bytes(b'this is not a sqlite database')
    with pytest.raises(ValueError):
        backup.restoreDb(str(bad), db.db_path)
    # live DB untouched
    assert _count(db.db_path, 'matches') == 1


def test_restore_refuses_missing_backup(tmp_path, db):
    with pytest.raises(FileNotFoundError):
        backup.restoreDb(str(tmp_path / 'nope.db'), db.db_path)


def test_auto_backup_rotates_and_names_unique(tmp_path, db):
    _setup(db)
    monkeypatch_stamp = '20270102_120000'
    orig = backup._timestamp
    backup._timestamp = lambda: monkeypatch_stamp
    try:
        bdir = backup.backupDirFor(db.db_path)
        paths = [backup.autoBackup(db, reason='test', keep=10) for _ in range(5)]
        assert len(set(paths)) == 5
        assert len(backup.listBackups(bdir)) == 5
        backup.autoBackup(db, reason='test', keep=3)
        assert len(backup.listBackups(bdir)) == 3
    finally:
        backup._timestamp = orig


def test_rotate_keeps_newest(tmp_path, db):
    _setup(db)
    bdir = tmp_path / 'backups'
    bdir.mkdir()
    files = []
    for i in range(5):
        p = bdir / ('posse_scoring_t_%d.db' % i)
        backup.backupDb(db.db_path, str(p))
        # Ensure deterministic mtimes: i=4 is newest
        os.utime(str(p), (1000 + i, 1000 + i))
        files.append(str(p))
    removed = backup.rotateBackups(str(bdir), keep=2)
    remaining = backup.listBackups(str(bdir))
    assert len(remaining) == 2
    assert remaining[0].endswith('_4.db')
    assert remaining[1].endswith('_3.db')
    assert len(removed) == 3


def test_maybe_auto_backup_respects_threshold_and_disable(tmp_path, db):
    _setup(db)
    backup.resetAutoBackupState()
    db.setSetting('auto_backup_score_threshold', '2')
    db.setSetting('auto_backup_interval', '60')
    # first call starts the timer, second hits threshold (2)
    assert backup.maybeAutoBackup(db, reason='auto') is None
    created = backup.maybeAutoBackup(db, reason='auto')
    assert created is not None and os.path.exists(created)

    backup.resetAutoBackupState()
    db.setSetting('auto_backup_enabled', 'off')
    bdir = backup.backupDirFor(db.db_path)
    before = len(backup.listBackups(bdir))
    assert backup.maybeAutoBackup(db, reason='auto') is None
    assert len(backup.listBackups(bdir)) == before


def test_cli_backup_list_restore(db, monkeypatch, capsys):
    import posse_scoring_cmd
    import tablet_sync
    monkeypatch.setattr(tablet_sync, 'start_worker', lambda *a, **k: None)
    match_id, stage_id, shooter_id = _setup(db)
    db.score_stage(match_id, shooter_id, stage_id, 25.0, source='cli')

    sh = posse_scoring_cmd.PosseScoringShell(db=db)
    sh.do_backup('')
    out = capsys.readouterr().out
    assert 'Backup created:' in out

    # mutate after backup
    db.score_stage(match_id, shooter_id, stage_id, 40.0, source='cli')

    sh.do_list_backups('')
    out = capsys.readouterr().out
    assert 'posse_scoring_manual_' in out

    sh.do_restore('1 --yes')
    out = capsys.readouterr().out
    assert 'Restored' in out
    assert 'Previous database saved to:' in out

    score = db.get_shooter_stage_score(match_id, shooter_id, stage_id)
    assert score['raw_time'] == 25.0


def test_stage_change_backup_and_setting_off(db):
    _setup(db)
    path = backup.backupOnStageChange(db)
    assert path is not None and os.path.exists(path)
    assert 'posse_scoring_stage_change_' in os.path.basename(path)

    db.setSetting('auto_backup_on_stage', 'off')
    bdir = backup.backupDirFor(db.db_path)
    before = len(backup.listBackups(bdir))
    assert backup.backupOnStageChange(db) is None
    assert len(backup.listBackups(bdir)) == before

    db.setSetting('auto_backup_enabled', 'off')
    db.setSetting('auto_backup_on_stage', 'on')
    assert backup.backupOnStageChange(db) is None


def test_cli_stage_change_triggers_backup(db, monkeypatch, capsys):
    import posse_scoring_cmd
    import tablet_sync
    monkeypatch.setattr(tablet_sync, 'start_worker', lambda *a, **k: None)
    match_id, stage_id, shooter_id = _setup(db)
    sh = posse_scoring_cmd.PosseScoringShell(db=db)
    sh.current_match_id = match_id
    sh.current_stage = 1

    bdir = backup.backupDirFor(db.db_path)
    sh.do_stage('1')  # same stage: no backup
    assert len(backup.listBackups(bdir)) == 0
    sh.do_stage('2')
    files = backup.listBackups(bdir)
    assert len(files) == 1
    assert 'stage_change' in os.path.basename(files[0])


def test_web_next_stage_triggers_backup(seeded_db, monkeypatch):
    import sys
    import importlib
    db, ctx = seeded_db
    db.setNavState(match_id=ctx['match_id'], stage=1)
    sys.modules.pop('web_server', None)
    import web_server
    importlib.reload(web_server)
    monkeypatch.setattr(web_server, 'get_db', lambda: db)
    web_server.app.config['TESTING'] = True
    c = web_server.app.test_client()
    r = c.get('/next_stage')
    assert r.status_code == 302
    files = backup.listBackups(backup.backupDirFor(db.db_path))
    assert any('stage_change' in os.path.basename(p) for p in files)
