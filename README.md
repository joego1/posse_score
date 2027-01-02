# Posse Score

Posse Score is a scoring and match administration tool for Cowboy Action
Shooting. It separates CLI administration from browser-based firing-line
scoring and stores everything in a local SQLite database — no cloud, no
subscription.

It ships in several forms:

- **Android APK** — standalone tablet app (Chaquopy runs Python/Flask inside a
  WebView; users tap the icon and score).
- **Linux / Windows onefile CLI** — terminal interface for the match director's
  laptop or Raspberry Pi.
- **Linux master collector** — onefile Flask server for live sync across
  multiple tablets.
- **From source** — run the CLI or web server directly with Python 3.11.

See `docs/USER_GUIDE.md` for the full operator workflow, `docs/LIVE_SYNC.md`
for multi-tablet sync, and `docs/CLI_REFERENCE.md` for every command.

## How It Works

The Python application embeds a Flask web server and a `cmd.Cmd` CLI shell
sharing one SQLite database. On Android, Chaquopy starts the server in-process
and a fullscreen WebView displays the scoring interface, so the user sees a
normal app — no terminal or server knowledge needed. On a laptop/Pi, the same
code runs as a CLI or as the master collector server (`run_master.py`).

## Building the APK

### Prerequisites

1. **Android Studio** (Hedgehog 2023.1+ or newer)
2. **Java 17** (bundled with Android Studio)
3. **Python 3.11** on your build machine (Chaquopy needs it to compile)

### Steps

1. Open Android Studio
2. **File → Open** → select this `posse_score_standalone` directory
3. Wait for Gradle sync to finish (first time downloads ~500MB of dependencies)
4. **Build → Build Bundle(s) / APK(s) → Build APK(s)**
5. The APK will be at: `app/build/outputs/apk/debug/app-debug.apk`

### Install on Tablet

Transfer the APK to the tablet (email, USB, Google Drive) and tap to install.
You may need to enable "Install from unknown sources" in Android Settings.

## Project Structure

```
posse_score_standalone/
├── app/
│   ├── build.gradle              # App config, Chaquopy plugin, pip packages
│   └── src/main/
│       ├── AndroidManifest.xml   # App permissions and activity
│       ├── java/.../             # Java code (MainActivity + App startup)
│       ├── python/               # Python application source (tracked here)
│       │   ├── startup.py        # Android startup glue
│       │   ├── web_server.py     # Flask web server
│       │   ├── posse_scoring_db.py
│       │   ├── posse_scoring_schema.sql
│       │   └── templates/        # HTML templates
│       └── res/                  # Android resources (layout, icons, etc.)
├── build.gradle                  # Top-level Gradle config
├── settings.gradle
└── gradle/                       # Gradle wrapper
```

## Updating Python Code

The Python sources and templates under `app/src/main/python/` are tracked in
this repository and are the single source of truth. Edit them directly, then
rebuild the APK (`./gradlew assembleDebug` or `./build_apk.sh`).

## Development and Tests

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/pytest
```

See `CONTRIBUTING.md` for contribution guidelines and `docs/` for technical
documentation (scoring rules, security, failure modes, concurrency, releases).

## Multi-Device Matches (multiple tablets, one match)

Posse Score is built for independent devices: the master and each slave tablet
hold their own full copy of the match and can score the entire match with no
network between them. After the match, slave databases are reconciled into the
master one device at a time (batch merge). Real-time **live sync** is an
optional luxury when WiFi is good, not a requirement.

### Mode A — offline batch reconciliation (default)

1. Design the match on the master (CLI or master web); optionally set a
   4-digit match PIN (auth lite).
2. `seed` / **Export Seed Database**: scores stripped, roster/stages/settings
   kept.
3. Copy/load the seed onto each slave (`Load Seed from Master`, `fetch_seed`,
   or USB/SD file).
4. Each posse scores independently; no master connection is needed.
5. Collect each slave DB when convenient: **Send scores** (`send_scores`) or
   web Upload on the slave, `pull_scores <slave_ip>` from the master, or copy
   the `.db` into `sync_uploads/`.
6. Merge on the master one at a time: `list_merge_db` + `merge_db <n>` (CLI)
   or `/sync/review` + `/sync/apply` (web). New scores are added; walk-ons can
   be accepted; same-shooter/stage differences show master vs slave values and
   default to keep-master; a WAL-safe pre-merge backup is written first.

### Mode B — live sync (optional, good WiFi)

A tablet is one of three roles (set on the Sync page):

- **off** — plain single-tablet scoring. Nothing is queued, no threads start.
  This is the default.
- **slave** — scores locally and pushes each event to the master's outbox
  drainer. If the master is unreachable, events stay queued (and are backed up
  to disk) until it returns; local scoring is never blocked.
- **master** — the collector. Ingests events from all slaves, flags conflicts
  (e.g. the same shooter+stage scored by two devices), and serves the display.

You can mix modes: score independently all day and merge at the end, or use
live sync when WiFi works and fall back to DB upload/merge later — the local DB
always has every score.

See `docs/LIVE_SYNC.md` for the full multi-device manual.

### Running the master on a laptop

```bash
python app/src/main/python/run_master.py --port 5000 --match "Fall Classic"
```

Then open these on the WiFi:

- `http://<laptop-ip>:5000/collector` — master audit dashboard
- `http://<laptop-ip>:5000/display`   — public read-only scoreboard
- `http://<laptop-ip>:5000/sync`      — role + seed controls

### Public display

`/display` is a big-print, auto-refreshing (10 s) scoreboard anyone on the
WiFi can open — no login. A search box filters by alias. `?show_flags=off`
(or the master setting `display_show_flags=off`) hides the "under review"
badges. Per-shooter stage breakdown lives at `/display/shooter/<ALIAS>`.

### Loading the match onto slaves

Before scoring, each slave pulls the match database from the master using
**Load Seed from Master** on the Sync page (enter the master's IP). The same
IP also powers live sync, so you only type it once.

### Diagnostics

The Sync page has a **Run Diagnostics** button (and `python -m sync_diag`)
that checks DB access, outbox backlog, master reachability, and clock skew.

## Backup and Restore

See `docs/FAILURE_MODES.md` for failure scenarios and recovery procedures.
Posse Score takes WAL-safe online backups automatically when the web server
starts and (throttled) during scoring, rotating the most recent 10 in a
`backups/` directory next to the database file. Manual commands:

```text
backup [path]              create a backup now (backups/posse_scoring_manual_*.db)
list_backups               list available backups (newest first)
restore <index|file> [--yes]  restore a backup (makes a safety copy first)
```

Settings: `auto_backup_enabled` (default on), `auto_backup_interval` (minutes,
default 5), `auto_backup_keep` (default 10), `auto_backup_on_stage` (default
on — backing up whenever the scorer moves to a new stage). The pre-merge
backup taken by `merge_db` uses the same online backup API (WAL-safe).

## Notes

- The database (`posse_scoring.db`) is stored in the app's private storage
  and persists across app restarts.
- The web server binds to `0.0.0.0` so other devices on the same WiFi
  can also connect (just like the Termux version).
- Bluetooth printing via `bt_print_server` is not available in the APK
  (it gracefully falls back).
- The app targets Android 7.0+ (API 24).

## License

Posse Score is released under the MIT License (see `LICENSE`). You may use,
copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the
software, provided the copyright notice and license text are included. The MIT
License is permissive: it does **not** require you to publish changes or
contribute them back. Contributions are welcome and appreciated — see
`CONTRIBUTING.md`.

## Documentation

- `CHANGELOG.md` — release history
- `CONTRIBUTING.md` — how to report issues, propose changes, and run tests
- `docs/USER_GUIDE.md` — end-to-end match director and scorer workflow
- `docs/SCORING_QUICK_GUIDE.md` — plain-language guide for scorekeepers
  (and printable `docs/SCORER_CARD.txt`)
- `docs/CLI_REFERENCE.md` — every CLI command, alias, and argument
- `docs/PRINTING.md` — thermal/USB/Bluetooth/CUPS/WiFi printing
- `docs/EMAIL_SETUP.md` — Gmail App Password setup for emailing results
- `docs/LIVE_SYNC.md` — multi-tablet roles, seed loading, collector, display
- `docs/ARCHITECTURE.md` — module map, data model, sync flow, packaging
- `docs/TROUBLESHOOTING.md` — common problems and FAQ
- `docs/SCORING.md` — scoring and ranking rules
- `docs/FAILURE_MODES.md` — failure scenarios, recovery, backup/restore
- `docs/CONCURRENCY.md` — multi-posse load behavior
- `docs/VALIDATION.md` — validation against known results
- `docs/RELEASING.md` — how releases are built and published
- `docs/SECURITY.md` — auth lite (optional 4-digit match PIN) and trust model
