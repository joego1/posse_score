#!/usr/bin/env python3
"""Concurrent-writer load test for Posse Score.

Starts N writer threads (default 12), each posting 50 scores via /api/score
against a fresh temporary database, and reports latency percentiles, failures,
and WAL/DB size. Run from the repo root:

    .venv/bin/python scripts/load_test.py [--writers 12] [--writes 50]

The web server's own concurrency handling (thread-local connections, WAL,
busy_timeout, retry-on-locked) is exercised end to end.
"""
import argparse
import os
import shutil
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY_DIR = os.path.join(REPO_ROOT, 'app', 'src', 'main', 'python')
if PY_DIR not in sys.path:
    sys.path.insert(0, PY_DIR)


def percentile(values, pct):
    if not values:
        return 0.0
    ordered = sorted(values)
    k = (len(ordered) - 1) * (pct / 100.0)
    lo = int(k)
    hi = min(lo + 1, len(ordered) - 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (k - lo)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--writers', type=int, default=12)
    parser.add_argument('--writes', type=int, default=50)
    parser.add_argument('--stages', type=int, default=4)
    args = parser.parse_args()

    tmp = tempfile.mkdtemp(prefix='posse_load_')
    old_cwd = os.getcwd()
    os.chdir(tmp)
    try:
        from posse_scoring_db import PosseScoringDB
        db = PosseScoringDB(os.path.join(tmp, 'posse_scoring.db'))
        db.init_database()
        db.ensure_schema_updates()
        match_id = db.create_match('Load Test', '2026-01-01', 'Range', args.stages)
        for n in range(1, args.stages + 1):
            db.add_stage(match_id, n, 'Stage %d' % n, 24)
        aliases = []
        for i in range(args.writers):
            alias = 'W%02d' % i
            sid = db.add_shooter(alias, 'Writer %d' % i, str(100 + i), 'Wrangler')
            db.add_shooter_to_match(match_id, sid, posse_number=(i % args.stages) + 1,
                                    shooting_order=i + 1)
            aliases.append(alias)
        db.setSetting('auto_backup_enabled', 'off')
        db.setNavState(match_id=match_id, stage=1, posse=1)
        db.close()

        import web_server
        web_server.app.config['TESTING'] = True
        barrier = threading.Barrier(args.writers)
        results = [None] * args.writers

        def writer(idx):
            alias = aliases[idx]
            latencies = []
            errors = []
            client = web_server.app.test_client()
            barrier.wait()
            for i in range(args.writes):
                stage = (i % args.stages) + 1
                payload = {
                    'shooter_alias': alias,
                    'stage': stage,
                    'raw_time': 10.0 + ((i * 7 + idx) % 30) + i / 100.0,
                    'misses': i % 2,
                    'penalties': 0,
                    'bonus': 0,
                    'scorer': 'loadtest',
                    'force_overwrite': True,
                }
                started = time.perf_counter()
                try:
                    resp = client.post('/api/score', json=payload)
                    elapsed = (time.perf_counter() - started) * 1000.0
                    latencies.append(elapsed)
                    if resp.status_code != 200:
                        errors.append('HTTP %s: %s' % (resp.status_code,
                                                       resp.get_data(as_text=True)[:120]))
                except Exception as exc:
                    elapsed = (time.perf_counter() - started) * 1000.0
                    latencies.append(elapsed)
                    errors.append(repr(exc))
            results[idx] = (latencies, errors)

        wall_start = time.perf_counter()
        with ThreadPoolExecutor(max_workers=args.writers) as pool:
            list(pool.map(writer, range(args.writers)))
        wall = time.perf_counter() - wall_start

        all_lat = []
        all_err = []
        for lat, err in results:
            all_lat.extend(lat)
            all_err.extend(err)

        db = PosseScoringDB(os.path.join(tmp, 'posse_scoring.db'))
        scores = db.conn.execute('SELECT COUNT(*) FROM stage_scores').fetchone()[0]
        db.close()
        db_path = os.path.join(tmp, 'posse_scoring.db')
        db_size = os.path.getsize(db_path) / (1024 * 1024)
        wal_path = db_path + '-wal'
        wal_size = os.path.getsize(wal_path) / (1024 * 1024) if os.path.exists(wal_path) else 0.0

        print('Posse Score concurrency load test')
        print('=' * 60)
        print('Writers: %d   Writes/thread: %d   Total requests: %d' % (
            args.writers, args.writes, args.writers * args.writes))
        print('Stages: %d   Concurrent writes: %d' % (args.stages, len(all_lat)))
        print('Wall time: %.2f s' % wall)
        print('Failures: %d' % len(all_err))
        for err in all_err[:5]:
            print('  ERROR:', err)
        print('Latency ms: p50=%.1f  p95=%.1f  p99=%.1f  max=%.1f  mean=%.1f' % (
            percentile(all_lat, 50), percentile(all_lat, 95),
            percentile(all_lat, 99), max(all_lat) if all_lat else 0.0,
            sum(all_lat) / len(all_lat) if all_lat else 0.0))
        print('stage_scores rows: %d' % scores)
        print('DB size: %.2f MB   WAL size: %.2f MB' % (db_size, wal_size))
        return 0 if not all_err else 1
    finally:
        os.chdir(old_cwd)
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == '__main__':
    sys.exit(main())
