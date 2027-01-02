# Changelog

All notable changes to Posse Score are documented in this file.
Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).
Version numbers follow the application release. `versionName` in
`app/build.gradle` matches the release version (e.g. release 1.0.9 -> APK
versionName "1.0.9"), and `versionCode` increases by 1 per APK. Archived APK
files include both: `posse_score-<versionName>-v<versionCode>.apk`.

## [1.0.10] - 2026-01-02 (APK 1.0.10 / versionCode 12)

### Added
- Plain-language Scorekeeper Quick Guide (`docs/SCORING_QUICK_GUIDE.md`) and
  printable one-page `docs/SCORER_CARD.txt`
- Gmail App Password email setup guide (`docs/EMAIL_SETUP.md`) covering
  2-Step Verification, App Passwords, why the normal Gmail password fails,
  test commands, error fixes, and the Gmail-only SMTP limitation

### Changed
- Web Email Results page now explains the Gmail App Password requirement with
  setup steps and clearer field labels
- SMTP authentication failures now show a specific hint to use a 16-character
  Google App Password instead of the normal Gmail password (web + CLI)
- README, USER_GUIDE, TROUBLESHOOTING, and CLI_REFERENCE link the new guides
  and explain email setup

## [1.0.9] - 2026-01-02 (APK 1.0.9 / versionCode 11)

### Added
- Comprehensive documentation: user guide, CLI reference, printing guide,
  live-sync manual, architecture guide, troubleshooting/FAQ, failure modes,
  concurrency, scoring spec, validation, and release process
- Full audit logging for score inserts and updates, source attribution
  (web/CLI/collector/sync + IP + device), CLI `audit`, web `/audit`
- Backup and restore: WAL-safe CLI commands (`backup`, `list_backups`,
  `restore`), automatic rotating backups (server start, score threshold,
  interval, stage changes), WAL-safe pre-merge backup
- Scoring algorithm specification (`scoring_rules.py`, `docs/SCORING.md`) and
  golden-match validation (`tests/fixtures/golden_*`, `docs/VALIDATION.md`)
- Centralized SQLite WAL/busy_timeout PRAGMAs, retry-on-locked, load-test
  script and `docs/CONCURRENCY.md`
- Failure-modes and recovery documentation (`docs/FAILURE_MODES.md`)
- Auth lite: optional 4-digit match PIN set on the master (`set_pin`,
  `show_pin`, `clear_pin`), copied to slaves via seed, prompted once per
  entry device with a persistent unlock cookie (365 days), `X-Match-Pin`
  header on slave sync/collect calls, `/unlock` + `/logout` routes, per-IP
  attempt rate limit, `docs/SECURITY.md`
- Offline reconciliation hardening: shared CLI/web seed sanitization
  (`sanitizeSeedConnection`), first-class file export/import (`export_db`,
  `import_db`, **Save Scored DB to Downloads**, **Import Slave DB file**),
  documented one-slave-at-a-time merge, and `tests/test_auth_lite.py`

## [1.0.8] - 2026-12-31 (APK 1.9)

### Added
- Source code published in this repository under the MIT License
- Windows and Linux onefile builds via GitHub Actions
- Live sync: slave outbox drainer, master collector, audit rules, collector dashboard
- Public read-only `/display` live feed and per-shooter breakdown
- Sync diagnostics page and `sync_diag` command

### Changed
- Sync page simplified into one role-driven dashboard
- Python sources and templates are now the tracked source of truth in this repo

## [1.0.7] - 2026-12-30 (APK 1.8)

### Added
- Walk-on roster sync, match-scoped shooter delete, device names
- Collector log and audit fixes

## [1.0.6] - 2026-12-30 (APK 1.7)

### Changed
- Seed metadata sanitized; slave identity and sync settings preserved across seed loads

## [1.0.5] - 2026-12-30 (APK 1.6)

### Changed
- `/display` is a live feed rather than a leaderboard
- Match resolution falls back from nav state to latest match

## [1.0.4] - 2026-12-30 (APK 1.5)

### Added
- Master launcher (`run_master.py`), slave seed copy, end-to-end sync tests
- Live-sync Phase 4/5: collector dashboard, comms status, public scoreboard

### Fixed
- Slave `/api/score` enqueues to outbox; idle drain clears stale errors
- `/sync/status` 500 when `master_url` has no scheme
- Missing sync_send template

## [1.0.0] - 2026-05-26

### Added
- Initial release: Android standalone app (Chaquopy + Flask + WebView)
- CLI scoring and match administration with SQLite storage
- CSV import/export, shadow shooter registry, printing (thermal/CUPS/WiFi/Bluetooth)
