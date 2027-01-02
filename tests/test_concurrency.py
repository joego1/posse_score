"""Phase 6: SQLite concurrency hardening tests."""
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest


def test_connect_sets_wal_pragmas(db):
    assert db.conn.execute('PRAGMA journal_mode').fetchone()[0].lower() == 'wal'
    assert db.conn.execute('PRAGMA busy_timeout').fetchone()[0] == 5000
    assert db.conn.execute('PRAGMA synchronous').fetchone()[0] == 1  # NORMAL
    assert db.conn.execute('PRAGMA temp_store').fetchone()[0] == 2   # MEMORY
    assert db.conn.execute('PRAGMA foreign_keys').fetchone()[0] == 1


def test_retry_on_locked_retries_and_rolls_back(monkeypatch):
    import posse_scoring_db
    monkeypatch.setattr(posse_scoring_db.time, 'sleep', lambda *_: None)

    class FakeConn:
        def __init__(self):
            self.rollbacks = 0

        def rollback(self):
            self.rollbacks += 1

    class Dummy:
        def __init__(self):
            self.conn = FakeConn()
            self.calls = 0

        @posse_scoring_db.retryOnLocked
        def write(self):
            self.calls += 1
            if self.calls < 3:
                raise sqlite3.OperationalError('database is locked')
            return 'ok'

    d = Dummy()
    assert d.write() == 'ok'
    assert d.calls == 3
    assert d.conn.rollbacks == 2


def test_retry_on_locked_gives_up_after_attempts(monkeypatch):
    import posse_scoring_db
    monkeypatch.setattr(posse_scoring_db.time, 'sleep', lambda *_: None)

    class Dummy:
        conn = None

        @posse_scoring_db.retryOnLocked
        def always_locked(self):
            raise sqlite3.OperationalError('database is locked')

    with pytest.raises(sqlite3.OperationalError):
        Dummy().always_locked()


def test_retry_on_locked_does_not_swallow_other_errors(monkeypatch):
    import posse_scoring_db
    monkeypatch.setattr(posse_scoring_db.time, 'sleep', lambda *_: None)

    class Dummy:
        conn = None

        @posse_scoring_db.retryOnLocked
        def broken(self):
            raise sqlite3.OperationalError('no such table: nope')

    with pytest.raises(sqlite3.OperationalError):
        Dummy().broken()


def test_concurrent_writer_connections_no_failures(db):
    match_id = db.create_match('Conc Match', '2026-01-01', 'Range', 1)
    db.add_stage(match_id, 1, 'Stage 1', 24)
    stage_id = db.get_match_stages(match_id)[0]['stage_id']
    pairs = []
    for i in range(4):
        sid = db.add_shooter('W%d' % i, 'Writer %d' % i, str(i), 'Wrangler')
        db.add_shooter_to_match(match_id, sid, posse_number=1, shooting_order=i + 1)
        pairs.append((i, sid))

    import posse_scoring_db
    errors = []
    barrier = threading.Barrier(len(pairs))

    def worker(idx, shooter_id):
        conn_db = posse_scoring_db.PosseScoringDB(db.db_path)
        try:
            barrier.wait()
            for n in range(15):
                conn_db.score_stage(match_id, shooter_id, stage_id,
                                    10.0 + idx + n / 10.0, source='cli')
        except Exception as exc:
            errors.append(repr(exc))
        finally:
            conn_db.close()

    with ThreadPoolExecutor(max_workers=len(pairs)) as pool:
        list(pool.map(lambda p: worker(*p), pairs))

    assert errors == []
    for idx, shooter_id in pairs:
        score = db.get_shooter_stage_score(match_id, shooter_id, stage_id)
        assert score['raw_time'] == pytest.approx(10.0 + idx + 14 / 10.0)
    logs = db.get_match_audit_logs(match_id)
    assert len(logs) == 4 * 15
