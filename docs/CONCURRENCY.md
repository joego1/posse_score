# Concurrency and Scaling

Posse Score stores all match data in a single local SQLite database. This
document explains how concurrent scoring is handled, what limits were tested,
and practical guidance for large matches.

## How writes are handled

SQLite allows many concurrent readers but only one writer at a time. Posse
Score is tuned for that model:

- **WAL mode** (`PRAGMA journal_mode=WAL`) is enabled on every connection in
  `PosseScoringDB.connect()` (used by the web server's thread-local
  connections, the CLI, the collector, and the merge/import paths). Readers do
  not block the writer and the writer does not block readers.
- **Busy timeout** (`PRAGMA busy_timeout=5000`) makes a connection wait up to
  5 seconds for a write lock instead of failing immediately.
- **synchronous=NORMAL** trades an fsync per transaction for crash safety
  consistent with WAL (a power loss can lose the last transaction, not corrupt
  the database).
- **Retry on lock**: write methods (`score_stage`, `recordIncomingEvent`,
  `logScoreEntry`, `markDelivered`, `markFailed`) are decorated with
  `retryOnLocked`: on `database is locked`/`busy` they roll back and retry
  with backoff (50 ms, 150 ms, 400 ms) before giving up.
- **Thread-local connections**: the web server opens one `PosseScoringDB`
  connection per request thread (`web_server.get_db()`); connections are
  re-opened when the DB file is replaced (seed load / restore).
- **Single writer path for scores**: every score write (web form, `/api/score`,
  CLI, collector ingest, merge) goes through `PosseScoringDB.score_stage`.

## Measured load (2027-01-02, h1 x86_64 Linux, Python 3 venv)

Command: `.venv/bin/python scripts/load_test.py --writers 12 --writes 50`
(12 concurrent writer threads, each posting 50 `/api/score` requests to a
4-stage match = 600 concurrent writes):

```
Writers: 12   Writes/thread: 50   Total requests: 600
Stages: 4   Concurrent writes: 600
Wall time: 2.71 s
Failures: 0
Latency ms: p50=46.3  p95=92.8  p99=206.2  max=281.4  mean=50.6
stage_scores rows: 48
DB size: 0.35 MB   WAL size: 12.58 MB
```

No requests failed and p95 latency stayed under 100 ms. The WAL grows during
the burst (12.58 MB for 600 writes including audit rows) and is checkpointed
back into the main DB as connections close/idle.

At real matches the write rate per posse is a few scores per minute (rather
than 220 writes/second in this synthetic burst), so 8–12 posses scoring
simultaneously stays far below the tested load. Reads (results, display,
collector dashboards) are not blocked by writes under WAL.

Note: this measurement is from the x86_64 development machine (h1). A
Raspberry Pi will be slower per write (SD-card/CPU), but the per-posse write
rate is tiny; WAL + busy_timeout + retry keep occasional lock contention from
surfacing as errors. If you test on a Pi, record the results here.

## Practical guidance for large matches

- Run the master collector on a laptop/Raspberry Pi with a wired or strong
  WiFi connection; use one tablet per posse scoring locally and let the slave
  outbox drainer batch results to the master.
- Keep the database on local storage (not a network share — SQLite locking is
  unreliable over NFS/SMB).
- Automatic backups (see docs/FAILURE_MODES.md) run on server start, during
  scoring, and on stage changes; a backup uses SQLite's online backup API and
  does not block scoring for long.
- Larger matches: prefer spatial separation of posses (more tablets) over
  loading a single database with all write traffic; the live-sync collector
  is designed for this (each slave persists its own DB and pushes events).
- PostgreSQL as an alternative backend is not implemented; if a match ever
  outgrows SQLite, the single-writer bottleneck is isolated in
  `PosseScoringDB` and the collector ingest path, which is where a different
  backend would plug in.

## Failure behavior

`database is locked` after all retries surfaces as an error to the caller
(e.g., `/api/score` returns 500/error). Under normal match conditions this has
not been observed; if it happens, the tablet's offline outbox keeps the score
and retries on the next drain cycle.
