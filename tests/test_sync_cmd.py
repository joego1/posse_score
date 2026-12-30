"""Phase 4.5.3: live-sync commands in the command-mode shell."""
import posse_scoring_cmd
import tablet_sync


def _shell(db, monkeypatch):
    # Keep the shell from spawning a real drain thread during tests.
    monkeypatch.setattr(tablet_sync, 'start_worker', lambda *a, **k: None)
    return posse_scoring_cmd.PosseScoringShell(db=db)


def test_mode_defaults(db, monkeypatch, capsys):
    sh = _shell(db, monkeypatch)
    sh.do_mode('')
    out = capsys.readouterr().out
    assert 'live_sync_mode=off' in out
    assert 'role=standalone' in out


def test_mode_slave_sets_mode_and_role(db, monkeypatch, capsys):
    sh = _shell(db, monkeypatch)
    sh.do_mode('slave')
    assert db.getSetting('live_sync_mode') == 'slave'
    assert db.getDeviceRole() == 'slave'


def test_mode_master_sets_role(db, monkeypatch, capsys):
    sh = _shell(db, monkeypatch)
    sh.do_mode('master')
    assert db.getDeviceRole() == 'master'
    assert (db.getSetting('live_sync_mode') or 'off') == 'off'


def test_mode_off_returns_to_standalone(db, monkeypatch, capsys):
    sh = _shell(db, monkeypatch)
    sh.do_mode('slave')
    sh.do_mode('off')
    assert db.getSetting('live_sync_mode') == 'off'
    assert db.getDeviceRole() == 'standalone'


def test_master_and_name(db, monkeypatch, capsys):
    sh = _shell(db, monkeypatch)
    sh.do_master('http://192.168.0.200:5000')
    assert db.getMasterUrl() == 'http://192.168.0.200:5000'
    sh.do_name('Tablet Posse 3')
    assert db.getDeviceName() == 'Tablet Posse 3'
    sh.do_master('')  # blank clears
    assert not db.getMasterUrl()


def test_ping_unreachable_without_master(db, monkeypatch, capsys):
    sh = _shell(db, monkeypatch)
    sh.do_ping('')
    out = capsys.readouterr().out
    assert 'UNREACHABLE' in out


def test_diag_prints_report(db, monkeypatch, capsys):
    sh = _shell(db, monkeypatch)
    sh.do_diag('')
    out = capsys.readouterr().out
    assert 'sync diagnostics' in out
    assert 'checks passed' in out
