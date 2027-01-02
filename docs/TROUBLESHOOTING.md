# Troubleshooting / FAQ

Quick fixes for common problems. Deeper recovery procedures are in
`docs/FAILURE_MODES.md`.

## Installation / updating

- **Android install fails with `INSTALL_FAILED_UPDATE_INCOMPATIBLE`**: a debug
  APK signed with a different debug key is installed. Uninstall the old app
  (back up first with `backup` / `/sync/backup`) then install the new APK.
- **`./gradlew` fails with Java version error**: use JDK 17; `gradle.properties`
  pins `org.gradle.java.home`, and the Android SDK path is in
  `local.properties` (`AGENTS.md`).
- **Python tests import errors**: install dev deps
  (`python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt`)
  and run `.venv/bin/pytest` from the repo root.

## Scoring / results

- **A score is not what I entered**: open `/audit` or run `audit`; every create
  and edit is logged with who/when/source/IP and old->new values. Check
  `results audit` for SDQ/DNF/MDQ entries.
- **SDQ/DNF total looks wrong**: it is `num_shots * 5 + 30` for that stage.
  Check the stage's shot count: `edit_stage <n> shots=<actual>` (updates
  existing DQ totals). Default is 24 shots -> 150 s.
- **Bonus sign**: `bonus` is a time bonus in seconds subtracted from the
  total: `raw + 5*misses + 10*penalties - bonus` (see `docs/SCORING.md`).
- **Tie ordering**: ties break by posse number then shooting order (roster
  order). Check the roster order in Manage Match (`set_order`, `reorder`).
- **Shooter missing from results**: ensure they are in the match roster
  (`participants`, Manage Match) and have at least one stage score.
- **MDQ shooter**: total shows 999 and they sort last; their other scores are
  cleared by design.

## Web / sync

- **Another device cannot reach the web server**: server must bind 0.0.0.0
  (`start_web` default), devices on same WiFi, firewall allows port 5000; check
  the URL/IP shown by `web_status` or the QR page.
- **Tablet shows pending scores / outbox not draining**: run **Run Diagnostics**
  on Sync page (or `diag`); verify `master <url>`, role=slave, ping reachable,
  clock skew under 120 s. Use Retry/Send now (`/sync/send_now`). Check master
  is running (`run_master.py` / `/collect/ping`). See `docs/LIVE_SYNC.md`.
- **Collector flagged a score**: open `/collector`; review before/after entry
  log, correct the score if needed, then Resolve with a note.
- **`/display` shows stale or empty**: display resolves the current/latest
  match; refresh or check the master has ingested scores.
- **Seed load on tablet fails**: ensure master URL/port reachable, then Load
  Seed from Master again (or `fetch_seed <ip>`). Seed strips scores and keeps
  roster.
- **Web UI asks for a PIN**: the master has a match PIN set (`show_pin`). Enter
  it once on each device; the unlock cookie persists 365 days. If the slave
  cannot fetch a PIN-protected seed, enter the master PIN in the **Master PIN**
  field on the slave Sync page (or `fetch_seed <ip> <port> <pin>`). Forgot it?
  On the master run `show_pin`, or `clear_pin` and re-export/reseed slaves
  (see `docs/SECURITY.md`).
- **No WiFi at all / USB transfer**: slave **Save Scored DB to Downloads**
  (`export_db [file]`), copy the .db to the master, **Import Slave DB file**
  (`import_db <file>`), then Review & Merge or `merge_db`.

## Database / backup

- **DB locked / timeout errors**: under normal match loads not expected; WAL +
  5 s busy_timeout + retries handle bursts (see `docs/CONCURRENCY.md`). Avoid
  running the DB from a network share (NFS/SMB). Check for another long-running
  tool holding a write lock.
- **Database corrupt or reset on Android startup**: `startup.py` validates the
  DB and resets an unreadable file. Restore from `backups/` with
  `restore <index|file> --yes`; see `docs/FAILURE_MODES.md`.
- **Where are backups?** `backups/` next to the database (auto: server start,
  every 20 scores/5 min, stage change; keep 10). Manual: `backup`,
  `list_backups`, `restore`. `/sync/backup` downloads a snapshot.
- **`restore` refused a file**: integrity_check failed (not a valid SQLite DB)
  or file missing; pick a good backup from `list_backups` / `.bak` files.

## Printing

See `docs/PRINTING.md` troubleshooting: device paths (`/dev/usb/lp*`,
`/dev/rfcomm*`, `lpstat -p`), baud rate for thermal printers, CUPS queue test,
and using the web print file/share flow on Android.

## Email results

See **`docs/EMAIL_SETUP.md`** for complete Gmail App Password setup with
step-by-step instructions and error fixes.

- You **cannot** send with your normal Gmail password. Google requires a
  16-character **App Password** (a special "key"): turn on 2-Step Verification
  at <https://myaccount.google.com/security>, then create one at
  <https://myaccount.google.com/apppasswords>.
- Enter it in the web Email Results page (Email Address + App Password → Save)
  or CLI `set_email <gmail-address> <16-char-app-password>`.
- The App Password is stored in the DB settings (`email_password`, plaintext)
  and as an env var for the session; revoke it on Google's App Passwords page
  after the match if desired.
- Test first: `send_results test <email>` or `send_results dry`.
- Common errors: `535 5.7.8 Username and Password not accepted` = used the
  normal password or mistyped the App Password; timeout = network blocks
  port 587; `No participants have email addresses` = add emails on the roster
  or shadow registry. Sender must be Gmail (SMTP is hard-wired to
  `smtp.gmail.com:587`).

## Getting help / reporting bugs

Open an issue at https://github.com/joego1/posse_score/issues using the issue
templates (include version, platform, sync mode, match size, steps, and
relevant `audit_logs/` CSV without shooter personal information). See
`CONTRIBUTING.md`.
