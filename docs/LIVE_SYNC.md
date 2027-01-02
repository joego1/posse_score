# Multi-Device Operation: Offline Batch (Primary) and Live Sync (Optional)

Posse Score is designed around independent devices. The master and each slave
tablet hold their own full SQLite copy of the match and can operate for the
whole match with no network between them. After the match, each slave's
database is reconciled into the master one device at a time. Real-time live
sync is an optional luxury for matches where WiFi is reliable; it is not
required for any part of scoring.

## Mode A — Independent devices + batch reconciliation (default / primary)

Typical match with no reliable WiFi:

1. **Design on master** (laptop/Pi, Linux or Windows CLI or master web):
   create/import the match, roster, stages, posses, categories. Optionally set
   a 4-digit match PIN (auth lite; see `docs/SECURITY.md`).
2. **Export seed**: `seed [file]` (CLI) or **Export Seed Database** on the
   master Sync page. The seed is the match database with scores stripped,
   roster/stages/settings intact (master identity/live-sync settings stripped
   so each slave gets its own `device_id`).
3. **Propagate seed to slaves**, by WiFi (**Load Seed from Master** /
   `fetch_seed <master_ip>`) or by copying the seed file (USB/SD) and loading
   it.
4. **Score independently**: each posse scores its own device with no master
   connection. All scoring, conflicts, SDQ/DNF/MDQ, audit and printing are
   local. `live_sync_mode` can stay `off`.
5. **Collect slave databases one by one** when convenient (end of day, lunch
   break, or when WiFi is available):
   - Slave uploads its DB: web Sync page upload form or CLI
     `send_scores <master_ip>` -> master stores it in `sync_uploads/`.
   - Or master pulls: `pull_scores <slave_ip>` (`/sync/get_db`), or the DB
     file is copied into `sync_uploads/` on the master.
6. **Merge on master, one slave at a time**:
   - CLI: `list_merge_db`, then `merge_db <index-or-file>` (repeat per slave).
   - Web: `/sync/review` shows per-DB reports; `/sync/apply` applies decisions.
   - New scores are added; walk-ons are reported and can be accepted; if the
     master already has a different score for the same shooter/stage, the
     merge shows master vs slave values and asks keep-master (default) or
     use-slave per conflict.
   - A WAL-safe pre-merge backup (`posse_scoring.db.<ts>.bak`) is written
     first, and every merged score is recorded in the audit trail.
7. **Verify and report**: `results`, `audit`, `/audit`, exports/printing.

Fully disconnected collection (no WiFi at all): on the slave use **Save Scored
DB to Downloads** (or CLI `export_db [file]`) and carry the file by USB/SD;
on the master use **Import Slave DB file** on the Sync page (or CLI
`import_db <file>`) to place it in `sync_uploads/`, then reconcile with
`merge_db`/Review & Merge. The web Review & Merge page processes all files in
`sync_uploads/`; to reconcile strictly one slave at a time, import one file,
review/apply, then import the next (CLI `merge_db <file>` accepts a single
file per call).

## Mode B — Real-time live sync (optional; only when WiFi is good)

Live sync adds continuous event push on top of the same local databases:

- **slave**: scores locally and also queues each score event in `sync_outbox`;
  the background drainer (`tablet_sync.drain_once`, ~10 s) POSTs batches to the
  master. If the master is unreachable, scoring is unaffected; events queue
  with attempts/last error and an emergency JSONL/DB snapshot is written to
  `Downloads/`.
- **master**: collector. Ingests `/collect/events` idempotently (by
  `event_id`), runs `audit_rules` before applying, logs before/after in
  `score_entry_log`, flags conflicts in `audit_flags`, serves `/collector` and
  `/display`.

Setup order: master designs match and starts server
(`run_master.py --port 5000 --match "..."` or `posse_score_master_linux`); each
slave sets role slave + `master http://<laptop-ip>:5000` and loads the seed;
scoring then drains continuously.

What the master provides in live mode:
- `POST /collect/events` — idempotent batch ingest.
- `/collect/ping`, `/collect/heartbeat`, `/collect/status` — liveness/comms.
- `/collector` — dashboard: devices/comms, before/after entry log, open flags
  with Resolve controls (`/collector/resolve`).
- `/display` — public read-only auto-refreshing live feed; search by alias;
  `?show_flags=off` or `display_show_flags=off` hides review badges;
  `/display/shooter/<ALIAS>` stage breakdown.
- `/sync` — role/seed/status controls; `/diag` and `sync_diag`; `/sync/backup`
  emergency snapshot download.

Audit rules (`audit_rules.py`, never change scores automatically):
`duplicate_score`, `unknown_shooter`, `unknown_stage`, `implausible_time`,
`zero_time`, `long_time` (>99 s), `recent_edit`, penalty/miss sanity checks.

## Mixing the modes

You can run live sync during the day when WiFi works and fall back to batch
reconciliation later: the slave's local DB always has every score. A slave can
also send its DB via `send_scores` even if live mode was on, and an
independent (mode off) slave can have live sync turned on later without
resending history (only events queued after enabling are in the outbox; the DB
upload handles the rest).

## Diagnostics and recovery

- `diag` / **Run Diagnostics** (`python -m sync_diag`): local DB, outbox
  backlog, master URL, DNS, TCP, ping, clock skew (>120 s flagged); on master,
  slaves seen and open flags.
- WiFi drop: keep scoring locally; in live mode use Retry/Send now or wait for
  drain; in batch mode merge at the end.
- See `docs/FAILURE_MODES.md` for full recovery procedures and
  `docs/CONCURRENCY.md` for multi-posse load behavior.

## Security note

There is no TLS or user accounts (HTTP on the match WiFi — use an isolated
network). An optional **4-digit match PIN** ("auth lite") can be set on the
master database during match design (`set_pin 4271`): it travels to slaves in
the seed, each entry device prompts scorekeepers once and keeps a persistent
unlock session, and slaves present `X-Match-Pin` on sync/collect calls.
Default is no PIN (open). The master CLI and the public `/display` stay open.
See `docs/SECURITY.md` for the full model and what it does not protect.
