# Failure Modes and Recovery

What happens when things go wrong during a match, what state the data is in,
and how to recover. Commands are the CLI commands (also available from the
Android app's terminal / web pages where noted).

## Host computer loses power or crashes mid-match

**What happens:** SQLite uses a write-ahead log (WAL). Each committed score
transaction is durable before the app acknowledges it (synchronous=NORMAL in
WAL; a power loss can lose at most the last transaction that was still being
written, not corrupt the database). The `-wal` and `-shm` files next to
`posse_scoring.db` are part of the database; do not delete them while the
server is stopped — SQLite replays them on next open. `startup.py` deliberately
leaves WAL/SHM/journal files in place for this reason.

**Recovery:**
1. Start Posse Score normally (`start_web` / reopen the APK / `run_master.py`).
   SQLite replays the WAL automatically.
2. Check your data: `audit`, `results`, or the `/audit` and `/results` pages.
3. If the database is damaged or was reset, restore the most recent backup:
   `list_backups`, then `restore <index|file> --yes` (see Backup and restore
   below). Backups live in `backups/` next to the database.
4. On Android, startup validates the DB; if it cannot be opened, startup
   removes the unreadable file and starts a fresh database. That is why
   automatic backups are on by default — after a reset, restore from
   `backups/`.

## Tablet / device loses WiFi while submitting a score

**What happens:**
- Scoring is local on the tablet. The score is written to the tablet's own
  database first; in slave (live sync) mode it is also queued in `sync_outbox`
  (`tablet_sync.py`). Nothing is lost if the master is unreachable.
- The background drainer (`drain_once`, every ~10 s) posts queued events in
  batches. On failure it marks attempts, records `last_error`, and writes an
  emergency JSONL tail + DB snapshot to `Downloads/posse_backup_*.{jsonl,db}`
  (throttled) so the outbox can be recovered even from a damaged tablet.
- When connectivity returns the queued events are sent automatically and the
  master deduplicates by `event_id`.

**Recovery:**
1. Keep scoring offline — the tablet continues to work.
2. Use the Sync page's **Retry/Send now** button (or `POST /sync/send_now`)
   after WiFi returns.
3. Run **Run Diagnostics** on the Sync page (or `diag` / `python -m sync_diag`)
   — it checks local DB, outbox backlog, master URL, DNS, TCP, ping, clock
   skew (flags > 120 s), and on the master lists slaves seen + open audit
   flags.
4. If the tablet's app data is lost, reload the match from the master:
   **Load Seed from Master** on the Sync page (or `fetch_seed <master_ip>`
   from the CLI) — seed copies have scores stripped and preserve the roster and
   device setup.
5. Merge offline/collected scores on the master with `merge_db` (see below)
   or the collector ingest path.

## Two devices submit a score for the same shooter and stage

**What happens:**
- On web `/api/score`: if a score already exists and `force_overwrite` is not
  set, the server returns HTTP 409 with the existing values and a `conflict:
  true` payload. The scorer resolves it in the UI (or retries with
  `force_overwrite`).
- On the web scoring form `/score`: submitting over an existing score opens
  the conflict page (`/score_conflict`) showing existing vs new values; the
  scorer must explicitly overwrite or cancel.
- On the master collector: an event that differs from the stored score for the
  same shooter/stage is flagged by `audit_rules.py` (`duplicate_score`,
  `recent_edit`, etc.) in `audit_flags`. Collection is idempotent by event id,
  and every applied event is logged before/after in `score_entry_log` for the
  `/collector` dashboard.
- Both devices' scores are also preserved in their own audit trails
  (`score_audit_log` / `audit_logs/*.csv`).

**Recovery:**
1. Open `/collector` on the master; review open flags and the before/after
   entry log.
2. Correct the score on the correct device (or via the CLI on the master),
   then resolve/dismiss the flag with the **Resolve** control on `/collector`
   (`POST /collector/resolve`), recording the resolution.
3. Use `audit`/`/audit` to see who changed the value and when.

## CSV merge (`merge_csv_into_match`) or slave DB merge (`merge_db`) conflicts

**What happens:**
- Merging a results CSV into an existing match (`merge_posse <file>` / web
  import/merge) reports conflicts and does **not** overwrite existing master
  scores; new scores are added.
- Merging slave databases (`merge_db <db1> [...]` or
  `list_merge_db` then `merge_db 1 2`) adds new scores and, for a
  shooter/stage already scored on the master with different values, prompts
  per conflict: **Keep [M]aster** (default) or use **[S]lave**. Walk-on
  shooters from the slave are reported and can be accepted.
- The pre-merge backup is now taken with SQLite's online backup API
  (`backupDb`), so WAL-resident scores are included in
  `posse_scoring.db.<timestamp>.bak`.

**Recovery:**
1. Review each conflict line (master vs slave raw time/misses/penalties/total)
   and choose master or slave. The choice is applied immediately.
2. The pre-merge `.bak` file in the working directory can be restored with
   `restore <file> --yes` if the wrong choice was made (or copy it to
   `backups/` so `list_backups` shows it).
3. Re-run `results` / `/audit` to verify the final values.

## Database corruption or accidental deletion

**What happens:**
- SQLite journaling/WAL protects against crash corruption, but disk failure,
  a bad SD card, or manually deleting `posse_scoring.db` loses the file.
- `startup.py` (Android) validates the DB on launch: it opens it, sets WAL and
  runs a test query. If that fails, it removes `posse_scoring.db` and its
  `-wal`/`-shm`/`-journal` sidecars and initializes a new empty DB. It does
  **not** delete `backups/`.
- The web server has no automatic restore; restore is a CLI operation.

**Recovery:**
1. With the web server stopped, run `list_backups` and
   `restore <index|file> --yes`. The restore verifies
   `PRAGMA integrity_check` on the backup first, makes a safety copy of the
   current database (`posse_scoring.db.pre_restore_<ts>.bak`), replaces the
   live DB, and removes stale `-wal`/`-shm` files.
2. Start the server again; all connections open the restored DB.
3. If no backup exists on the device, use the emergency snapshot in
   `Downloads/posse_backup_*.db` (or a seed + slave DBs) to rebuild.

## Backup and restore quick reference

- Automatic backups: on web server start (`server_start`), every 20 score
  writes or 5 minutes (`auto_backup_interval`, `auto_backup_score_threshold`),
  and on every stage change (`auto_backup_on_stage`, default on) — named
  `backups/posse_scoring_<reason>_<timestamp>.db`, rotating the newest 10
  (`auto_backup_keep`). Disable with setting `auto_backup_enabled=off`.
- Manual: `backup [dest_path]` (or `backup` for the rotating `backups/` path),
  `list_backups`, `restore <index|file> [--yes]`.
- `merge_db` writes its own pre-merge `.bak` next to the database.
- Web: `/sync/backup` downloads a consistent snapshot (`posse_backup_<tag>_<ts>.db`)
  for an off-device copy.
- Backups are snapshots of the whole database; keep a copy off the device
  when practical (USB stick, another laptop).

## Clock skew and device identity

- Diagnostics compare the local clock with the master's `/collect/ping`
  timestamp; a skew over 120 s is flagged. If clocks are wrong, fix time sync
  on the tablet/master; audit timestamps still record local time and may look
  out of order.
- Device identity (`device_id`) is generated once per device and stored in
  the DB; changing the database (seed load, restore) keeps or resets it as
  documented in the sync UI. Duplicate device ids make the collector mix up
  devices — reset/rename via the Sync page if a clone was made.

## Lost or cleared tablet app data

- The Android database lives in the app's private storage. Reinstall/clear
  data wipes it; the master and `backups/` are unaffected.
- Reload the match onto the tablet with **Load Seed from Master** on the Sync
  page (`fetch_seed <master_ip>` in CLI). Scores already sent to the master
  are not re-sent; if the tablet had unsent scores, recover them from the
  emergency JSONL/snapshot in `Downloads/` if present.
- See also `docs/CONCURRENCY.md` (multi-posse write behavior) and
  `docs/VALIDATION.md` (scoring rule verification).
