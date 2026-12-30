# AGENTS.md — posse_score_standalone

## Python sources are self-contained here (do NOT look for ../posse_score)

The Python sources and templates under `app/src/main/python/` ARE the source of
truth for this project and ARE tracked in git. The old `copyPythonSources` Gradle
task — which copied them from a canonical `../posse_score/` directory at build
time — has been REMOVED. That canonical directory no longer exists on this
machine, so this project now builds fully self-contained from this directory.

### Edit these directly (no copying step):
- `app/src/main/python/web_server.py`
- `app/src/main/python/posse_scoring_db.py`
- `app/src/main/python/posse_scoring_cmd.py`
- `app/src/main/python/posse_scoring_schema.sql`
- `app/src/main/python/send_match_results.py`
- `app/src/main/python/templates/*.html`
- Android Java code: `app/src/main/java/`

### Build commands:
- Build APK: `./gradlew assembleDebug`   (or `./build_apk.sh`)
- Clean + build: `./gradlew clean assembleDebug`
- Per-ABI APKs: `app/build/outputs/apk/debug/app-<abi>-debug.apk`
- Universal APK (what `build_apk.sh` copies out): `app/build/outputs/apk/debug/app-universal-debug.apk`

### Toolchain (h1)
- Android SDK: `/home/joe/Android/Sdk` (wired via `sdk.dir` in `local.properties`)
- JDK is pinned to 17 in `gradle.properties` via `org.gradle.java.home`. The
  system default (`/usr/bin/java`) is Java 25, which Gradle 8.9 rejects — the
  pin means `./gradlew` works with no `JAVA_HOME` export.

## Architecture
- Android app using Chaquopy to run Python/Flask inside a WebView
- `MainActivity.java` loads the Flask web server and displays it in a WebView
- `WebShellBridge` in `web_server.py` runs `PosseScoringShell` (cmd.Cmd) in a background thread for the web CLI
- Wake locks and wifi locks keep the server alive

## Code Style
- Python: camelCase functions, PascalCase classes, 4-space indent, no type hints

## Live sync architecture
- `tablet_sync.py` — slave outbox drainer (`drain_once`, `start_worker`),
  `_post_batch` is the single HTTP transport seam (monkeypatch it in tests).
  `start_worker` is a no-op unless `live_sync_mode == 'slave'`.
- `collector.py` — Flask blueprint: `POST /collect/events` (idempotent batch
  ingest, audits *before* applying), `/collect/ping|heartbeat|status`,
  `/collector` dashboard, `/collector/resolve`.
- `audit_rules.py` — pure functions `evaluate(event, ctx)`; no DB, no Flask.
  Rules: `duplicate_score`, `unknown_shooter`, `unknown_stage`,
  `implausible_time`, `recent_edit`.
- `sync_diag.py` — layered connectivity diagnostics (`run_diag`).
- `run_master.py` — laptop launcher for the master collector.
- Display routes live in `web_server.py`: `/display`, `/display/shooter/<alias>`,
  `POST /display/config`. Templates `display.html` / `display_shooter.html`
  are standalone (no base.html) for kiosk use.
- Settings keys: `live_sync_mode` (off|slave|master), `master_url`,
  `device_id`, `device_role`, `display_show_flags`.

### Tests
- `pytest` from the repo root (uses `.venv`). `tests/conftest.py` puts
  `app/src/main/python` on `sys.path`.
- `test_collector_ingest.py` stubs `sys.modules['web_server']`; tests that need
  the real app must `sys.modules.pop('web_server')` + reimport (see
  `test_display.py::_client`).
- `test_e2e_sync.py` wires a slave to a master in-process by monkeypatching
  `tablet_sync._post_batch` to POST into the master's Flask test client.
