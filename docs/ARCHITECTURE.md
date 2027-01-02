# Architecture

Posse Score is a Python application that runs in three packaging forms: as the
Python source itself, as PyInstaller onefile binaries (Windows/Linux CLI and
Linux master collector), and embedded in an Android APK via Chaquopy.

## Module map (`app/src/main/python/`)

| Module | Responsibility |
|---|---|
| `posse_scoring_db.py` | `PosseScoringDB`: SQLite schema/migrations, CRUD for matches/shooters/stages/scores, results queries (views), CSV import/export, shadow registry, live-sync outbox/incoming/audit flags/devices, score entry log, audit log writes, `retryOnLocked` concurrency helper |
| `scoring_rules.py` | Pure, DB-free scoring/ranking functions (stage/match totals, SDQ/DNF/MDQ, clean match, ordering, categories); see `docs/SCORING.md` |
| `audit_rules.py` | Pure collector audit rules `evaluate(ev, ctx)`; no DB/Flask |
| `web_server.py` | Flask app and all web routes (match mgmt, scoring, results, audit, printing, sync, display, collector blueprint registration); `get_db()` thread-local connections; `ThreadSafeDB` proxy; auto-backup hooks; `_live_enqueue`; `WebShellBridge` exposing the CLI shell to the Command page |
| `collector.py` | Flask blueprint: `/collect/events` idempotent ingest, ping/heartbeat/status, `/collector` dashboard, `/collector/resolve` |
| `tablet_sync.py` | Slave outbox drainer: `drain_once`, `start_worker`, `_post_batch` HTTP transport seam, failure backup snapshots, `sync_diag` helpers |
| `sync_diag.py` | Layered connectivity diagnostics (`run_diag`) used by CLI `diag`, `/diag`, Sync page |
| `backup.py` | WAL-safe online backup/restore, rotation, auto-backup throttling and stage-change backups |
| `posse_scoring_cmd.py` | `PosseScoringShell` (cmd.Cmd) interactive CLI, `main()` argparse entry, printing (ESC/POS, CUPS, WiFi, Bluetooth/file), shadow registry commands, sync/backup/audit commands, server start/stop |
| `startup.py` | Android/Chaquopy bootstrap: sets working dir to app private storage, DB path, template/audit dirs, validates/repairs DB, starts Flask server in background |
| `run_master.py` | Laptop/Pi master collector launcher (`--port`, `--match`) |
| `posse_scoring_schema.sql` | Schema: tables (`matches`, `shooters`, `match_shooters`, `stages`, `stage_scores`, `posses`, `custom_categories`, `shadow_shooters`, `sync_outbox`, `sync_devices`, `incoming_events`, `audit_flags`, `score_entry_log`, `database_metadata`) and views (`v_match_results`, `v_stage_results`, `v_posse_roster`) plus triggers maintaining match totals on `stage_scores` insert/update |
| `templates/*.html` | Jinja templates extending `base.html` (kiosk templates `display.html`, `display_shooter.html` are standalone) |

Top-level scripts:
- `scripts/posse_score_windows.py` — Windows onefile entry point (chdir next to exe, UTF-8 console, calls `posse_scoring_cmd.main`).
- `scripts/posse_score_master_linux.py` — Linux master onefile entry point (calls `run_master.main`).
- `scripts/build_master_linux.sh` — local PyInstaller build; `posse_score_linux.spec` and `posse_score_master_linux.spec` are the specs.
- `.github/workflows/linux-build.yml` / `windows-build.yml` — CI builds on push/tag (`v*`), with smoke tests; assets attached to releases.

Android:
- `app/build.gradle` — Chaquopy plugin (Python 3.11, Flask/requests/etc. pip packages), versionCode/versionName, Java 17 pin in `gradle.properties`.
- `app/src/main/java/` — `MainActivity` (WebView + server startup) and `WebShellBridge` glue.
- `app/src/main/python/startup.py` — Python entry inside Chaquopy.
- `build_apk.sh` — builds and copies the universal debug APK out.

## Data model notes

- A match has `stages` (each with `stage_number`, `stage_name`, `num_shots`
  default 24) and `match_shooters` (roster membership, posse, shooting order,
  match totals, MDQ status). `stage_scores` is unique per
  (match_id, shooter_id, stage_id) and stores raw/misses/penalties/bonus,
  `is_sdq`/`is_dnf`, `stage_total`, `notes`, `edit_count`,
  `source_device_id`.
- Triggers `update_match_totals_insert/update` recompute
  `match_total_time/misses/penalties` from stage totals.
- `score_audit_log` (create/update trail with action/source/source_ip/device_id)
  and `score_entry_log` (collector before/after per applied event) are
  separate: the first is the local change history, the second is the
  collector's ingest journal.
- `database_metadata` is a key/value settings table (`live_sync_mode`,
  `master_url`, `device_role`, `device_name`, backup settings, email
  credentials, display flags).

## Scoring pipeline

1. Score input arrives via web `/score`, `/api/score`, CLI `score`, collector
   `/collect/events`, CSV import, or merge.
2. All paths call `PosseScoringDB.score_stage()`, which computes
   `stage_total` with `scoring_rules.stageTotal` / `dqStageTotal`, upserts the
   stage score, writes a `score_audit_log` row, and lets triggers update match
   totals.
3. Results are read via `get_match_results` (overall ordered by total, posse,
   shooting order) and `get_stage_results`; display/report code uses
   `scoring_rules` for ordering, categories, and clean-match.

## Multi-device architecture (offline-first)

Posse Score is **local-first**: each device owns a full SQLite copy of the
match and can score an entire match independently. There are two modes:

1. **Mode A — independent scoring + sequential batch reconciliation
   (default/primary).** Master designs the match -> seed (scores stripped) ->
   devices score offline -> each slave DB is collected into `sync_uploads/`
   (upload `send_scores`/`/sync/upload`, pull `pull_scores`/`/sync/get_db`, or
   file copy) -> `merge_db` / `/sync/review` + `/sync/apply` merges one slave
   at a time, adding new scores, presenting conflicts (keep master default or
   use slave), accepting walk-ons, with a WAL-safe pre-merge backup and audit
   records. No continuous network is needed.
2. **Mode B — real-time live sync (optional overlay, good WiFi only).**
   Slave also enqueues score events to `sync_outbox`; `tablet_sync` drains
   batches to master `/collect/events`; collector audits/flags and serves
   `/collector` + `/display`. Failures never block local scoring.

## Live-sync event flow (optional Mode B)

1. Slave scores → local DB + `sync_outbox` (`_live_enqueue`/`enqueueEvent`).
2. `tablet_sync.start_worker` → `drain_once` batches pending events and
   POSTs to master `/collect/events` via `_post_batch` (the only HTTP seam).
3. Master `collector.ingest` records event idempotently
   (`incoming_events`), audits before applying (`audit_rules.evaluate` ->
   `audit_flags`), applies via `score_stage`, logs before/after in
   `score_entry_log`, and returns accepted event ids.
4. Slave marks delivered; failures increment attempts, store last error, and
   optionally write an emergency JSONL/DB snapshot.

## Batch reconciliation flow (primary Mode A)

1. `seed` / `export_seed` copies the DB, strips scores and master identity/sync
   settings; `match_pin` (auth lite) is preserved.
2. Each device scores locally (mode off or slave).
3. Slave DBs arrive in `sync_uploads/` via `send_scores`, `pull_scores`, web
   `/sync/upload`, or file copy (slave **Save Scored DB to Downloads** /
   `export_db` -> master **Import Slave DB file** / `import_db`).
4. `mergeFromSlaveDb` compares per shooter/stage with master; new scores are
   inserted, conflicts returned with master/slave values; CLI `merge_db` or
   web `/sync/review` + `/sync/apply` resolves them one slave at a time;
   walk-ons can be accepted; pre-merge `.bak` is WAL-safe via `backupDb`.

## Web server threading and concurrency

- Each request thread gets its own `PosseScoringDB` connection through
  `get_db()`; WAL, busy_timeout, synchronous=NORMAL and retry-on-locked make
  concurrent scoring safe (see `docs/CONCURRENCY.md`).
- Replacing the DB file (seed load, backup restore) increments `_db_generation`
  to force reconnects (`invalidate_all_db_connections`).
- Auto-backup hooks: server start, throttled score writes, and stage changes.

## Testing

`pytest` from the repo root using `.venv` (`requirements-dev.txt`); see
`tests/` (scoring rules + golden validation, audit rules/trail, collector,
sync routes/E2E, backup, concurrency, display, regression suites). `conftest.py`
puts `app/src/main/python` on `sys.path`; tests that need the real web app
re-import `web_server` and swap `get_db`.

## Packaging/release

See `docs/RELEASING.md` and `CONTRIBUTING.md`. Android APK via Gradle
(`./gradlew assembleDebug`); Linux/Windows onefile binaries via PyInstaller
specs and GitHub Actions on `v*` tags.
