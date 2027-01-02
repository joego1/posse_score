# Posse Score User Guide

Posse Score is a scoring and match administration tool for Cowboy Action
Shooting. It runs in two parts: a command-line administration interface and a
web interface for scoring at the firing line (inside the Android app or in a
browser on a laptop/Pi). All data lives in a local SQLite database.

## 1. Ways to run Posse Score

| Form | What it is |
|---|---|
| Android APK | Standalone tablet app (Chaquopy runs the Python server inside a WebView). Best for posses scoring at the line. |
| Linux onefile CLI | `posse_score_linux` — terminal CLI for a match director's laptop/Pi. |
| Linux onefile master | `posse_score_master_linux` — runs the Flask web/collector server for live sync. |
| Windows onefile EXE | Same CLI for Windows laptops. |
| From source | `python app/src/main/python/posse_scoring_cmd.py` (CLI), `python app/src/main/python/run_master.py` (master web server). |

Build/install instructions are in `README.md`.

## 2. Match setup (match director)

### Create a match

CLI:

```text
create_match "Fall Classic" 2026-10-17 6
```
(name, date, number of stages; or `cm ...`). `list` / `ls` shows matches;
`select_match <id|name>` (`sm`) makes one active. Each stage has a shot count
(default 24, used for SDQ/DNF scoring); adjust with
`edit_stage <n> shots=10 name="Bank Robbery"`.

Web: **Create Match** on the home page; then **Manage Match** to edit roster,
posse and stage settings, or open the qrcode page to connect devices.

### Add shooters and posses

Web **Manage Match** → Add Shooter / Quick Add Multiple Shooters (one alias
per line), and the roster list for moving posses, setting shooting order,
deleting. CLI equivalents:

```text
add_shooter DUSTY                 (or as DUSTY; Tab completes from registry)
roster / r                         show posse roster
move_shooter DUSTY 2               ms
change_posse DUSTY 2               cp
set_order 1 2 3                    so (position order)
participants                       all shooters in the match
```

The **shadow registry** is a persistent roster of known shooters kept across
matches. `shadow_list` shows numbered entries; `shadow_add` saves the current
match's shooters; `shadow_load <file.csv>` imports a roster CSV (columns
alias, name/full_name, email, sass_number, category); `shadow_add_shooters`
adds registry shooters to the current posse by index, range (`7-10`) or alias
(`shadow_add_shooters 1 3 7-10 SLIM`). New shooter aliases autocomplete from
the registry.

### Import an existing match CSV

`import <file.csv> [match_name]` (or **Import CSV** on the web) reads the
Posse Score export format: a header row containing `Shooter` plus columns
`S1-R`, `S1-M`, `S1-P`, `S1-B` per stage (and optional `Category`, `Sass #`,
`Name`). Stage shot count is the default 24 unless you edit stages afterwards.
SDQ/DNF in this format are encoded as raw time 150.00/999.00.

CSV export: `export [file]` (`ex`), `export_posse [#]` (`ep`),
`export_text_results [file]`, `export_email_list`; web buttons on the results
pages.

## 3. Scoring at the line

> Scorekeepers who only enter scores: give them **`docs/SCORING_QUICK_GUIDE.md`**
> (plain-language step-by-step) or the printable **`docs/SCORER_CARD.txt`**.

### Web / tablet scoring

1. Open the app (or `http://<device-ip>:5000` from another device on the same
   WiFi). Select match, posse, stage and shooter.
2. Enter the raw time; misses, penalties and bonus are optional positive
   integers. Auto-decimal (default on) turns `2532` into `25.32`; Auto-advance
   moves to the next unscored shooter after saving.
3. **Score** saves. If the shooter already has a score for that stage the
   conflict page shows existing vs new; overwrite requires confirmation.
4. Special entries: **SDQ** (stage disqualification = shots*5 + 30 s), **DNF**
   (did not finish, same fixed total), **MDQ** (match disqualification = 999 s,
   clears all other scores for that shooter and puts them last), with a reason
   and your name recorded in the audit trail.
5. Move to the next stage with the stage tabs / **Next Stage**; when all
   shooters in a posse/stage are scored the stage-complete screen appears. A
   short summary/conflict resolution (Keep/Replace) is available on the web
   scoring page.
6. The **Sync** page shows role, master URL, pending outbox, retry/send-now and
   diagnostics. In the default independent mode, scores stay on the device and
   are merged into the master later, one slave at a time (see
   `docs/LIVE_SYNC.md`); live-sync mode is optional for reliable-WiFi matches.

### CLI scoring

```text
score <alias> <raw> [misses] [penalties] [bonus]      (or select shooter then score <raw> ...)
```
Typing a bare number with a shooter selected enters a score (auto-decimal /
auto-advance toggles: `ad on|off`, `aa on|off`). `score` with an existing score
prompts for overwrite and who changed it. `SDQ`, `DNF`, `MDQ` prompt for the
reason and name. `stage <n>` / `next_stage` move between stages; `posse <n>`
changes posse; `shooter <alias|#>` and `next` select shooters.

The shortcuts: type `r` to see the roster, `n` to select
the next unscored shooter, Enter to show unscored shooters.

## 4. Results and reporting

CLI: `results` (or `res`), with `results audit` (shows DQs and score changes)
and `results category`; `summary` (`sum`); `audit` (`au`) shows the score
create/update audit trail (`--limit N`, `--score ID`).

Web: **Results** (overall + stage results), **Full Results** (all stages,
clean shooters, recent audit changes), **Category** standings, **Stage
Results**, **Audit Log** (`/audit`), **Display** (`/display`).

Scoring and ranking rules (formula, SDQ/DNF/MDQ, ordering, tiebreaks,
categories, clean match) are specified in `docs/SCORING.md` and validated in
`docs/VALIDATION.md`.

Printing: see `docs/PRINTING.md` (USB thermal, Bluetooth, CUPS, WiFi; web
print pages create a print file you can download/share).

Email results: see **`docs/EMAIL_SETUP.md`**. You need a Gmail **App
Password** (16-character key), not your normal Gmail password: enable 2-Step
Verification at <https://myaccount.google.com/security>, create the App
Password at <https://myaccount.google.com/apppasswords>, then
`set_email myname@gmail.com <16-char-app-password>` (or enter it on the web
Email Results page). Test with `send_results test <email>` or
`send_results dry`; web **Send Results** page sends to all recipients. The
password is saved in DB settings and is plaintext — use a dedicated App
Password and revoke it when done.

## 5. Audit trail

Every score create and update is recorded with timestamp, shooter, stage,
action (`score_add` / `score_update`), who changed it, source (web/cli/
collector/sync), source IP and device id, plus old -> new values. View with
`audit` or `/audit`; CSV session logs are also written to `audit_logs/` and
downloadable via the web Export Session button.

## 6. Backup and restore

Automatic rotating backups run on web server start, every 20 score writes or
5 minutes, and whenever you move to a different stage (settings
`auto_backup_enabled`, `auto_backup_interval`, `auto_backup_score_threshold`,
`auto_backup_on_stage`, `auto_backup_keep`). They go to `backups/` next to the
database. Manual commands: `backup [dest_path]`, `list_backups`,
`restore <index|file> [--yes]`. See `docs/FAILURE_MODES.md` for recovery
scenarios.

## 7. End-of-match checklist

1. Confirm all posses have advanced through all stages and no scores are
   pending (`sync` status on tablets; `/collector` on the master).
2. Review open audit flags on `/collector` and the audit trail (`audit`).
3. Check DQs: `results audit` (MDQ/SDQ/DNF lists).
4. Print/export final results (`export`, `export_text_results`, print pages,
   `send_results`).
5. Take a manual backup (`backup`) and keep a copy off the device (e.g. the
   `/sync/backup` download or `Downloads/`).
6. Review `/audit` for unexpected edits; resolve or note them.

## 8. Other operations

- **Match PIN (auth lite, optional)**: on the master, `set_pin 4271` (or
  `show_pin`/`clear_pin`) before exporting the seed. Slave tablets inherit the
  PIN through the seed; each entry device prompts for it once and keeps a
  persistent unlock cookie (Lock button / `/logout` re-locks). The master CLI
  and public `/display` stay open. See `docs/SECURITY.md`.
- **Multi-device operation**: independent scoring + batch reconciliation is
  the default; real-time live sync is optional for good WiFi. See
  `docs/LIVE_SYNC.md`.
- **Printing**: see `docs/PRINTING.md`.
- **Failure recovery / troubleshooting**: `docs/FAILURE_MODES.md` and
  `docs/TROUBLESHOOTING.md`.
- **Concurrency and large matches**: `docs/CONCURRENCY.md`.
- **Command reference**: `docs/CLI_REFERENCE.md`, or type `help` / `help <cmd>`
  in the CLI / web Command page.
