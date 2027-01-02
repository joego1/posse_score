# CLI Command Reference

Run the CLI from a terminal (`python app/src/main/python/posse_scoring_cmd.py`
or the built onefile binary). Inside the app, the same shell is available on
the web **Command** page. Type `help` for this categorized list, or
`help <command>` for a command's full help text.

Commands are entered in the interactive shell; direct one-shot arguments are
also supported by `main()` (see `--help` on the binary).

## Match management

| Command | Description |
|---|---|
| `create_match <name> [date] [stages]` (`cm`) | Create a match |
| `select_match <id\|name>` (`sm`) | Select the active match |
| `clone_match <src> <new> [date]` (`clm`) | Clone a match without scores |
| `delete_match <id\|name>` | Delete a match (confirmation prompt) |
| `list` (`ls`) | List matches |
| `import <file.csv> [name]` (`imp`) | Import a CSV (Posse Score export format) |
| `export [file]` (`ex`) | Export results to CSV |
| `export_posse [#]` (`ep`) | Export one posse |
| `export_text_results [file]` | Export formatted text results |
| `export_email_list` | Export email recipient list |
| `merge_posse <file>` | Merge a results CSV into the current match |
| `seed [file]` | Export a seed DB (scores stripped) for slave tablets |
| `merge_db <db1> [db2 ...]` | Merge slave DBs into the master (prompts per conflict: keep master or use slave) |
| `list_merge_db` | List slave DBs in `sync_uploads/` |
| `export_db [file]` | Offline/USB export of the scored DB (default: Downloads) |
| `import_db <file>` | Copy a slave DB file into `sync_uploads/` (no WiFi) |

## Match PIN (auth lite)

| Command | Description |
|---|---|
| `set_pin <4 digits>` | Set the optional 4-digit match PIN (propagates via seed) |
| `clear_pin` | Clear the PIN (web UI open again; reseed slaves) |
| `show_pin` | Show whether a PIN is set |

See `docs/SECURITY.md`.

## Network sync (WiFi)

| Command | Description |
|---|---|
| `fetch_seed <ip> [port] [pin]` | Download seed from master (slave tablet) |
| `send_scores <ip> [port] [pin]` | Upload scores to master (slave) |
| `pull_scores <ip> [port] [pin]` | Download and merge from a slave (master) |

## Live sync (multi-tablet)

| Command | Description |
|---|---|
| `mode [off\|slave\|master]` | Show or set live-sync mode/role |
| `master <url>` | Set master collector URL (blank clears) |
| `name <label>` | Set friendly device name |
| `ping` | One-shot reachability check to master |
| `diag` | Layered comms diagnostic report |

See `docs/LIVE_SYNC.md`.

## Shooter management

| Command | Description |
|---|---|
| `add_shooter <alias>` (`as`) | Add shooter to current posse (Tab autocompletes from registry) |
| `shooter <alias\|#>` (`s`) | Select a shooter |
| `next [score]` (`n`) | Select next unscored shooter (optionally scoring them) |
| `roster` (`r`) | Show current posse roster |
| `edit_shooter <alias>` (`es`) | Edit shooter details |
| `delete_shooter <alias>` (`ds`) | Delete from current match |
| `remove_shooter <alias>` (`rs`) | Remove from current match |
| `move_shooter <alias> <posse>` (`ms`) | Move shooter to another posse |
| `change_posse <alias> <posse>` (`cp`) | Change posse |
| `shooter_swap <n1> <n2>` | Swap two roster positions |
| `shooter_insert <n1> <n2>` | Move shooter at roster position n1 to n2 |
| `set_order <n1> <n2>...` (`so`) | Set shooting order |
| `reorder [stage]` (`ro`) | Reorder by entry order |
| `participants` | List all match participants |
| `posse_leaders <posse_num>` | Set posse leader and assistant |

## Stage and posse

| Command | Description |
|---|---|
| `stage <number>` (`st`) | Switch current stage (backs up if `auto_backup_on_stage`) |
| `next_stage` (`ns`) | Advance to next stage (warns about unscored shooters) |
| `add_stage <#> [name]` (`ast`) | Add a stage (24 shots default) |
| `edit_stage <#> [name=...] [shots=N]` (`est`) | Edit stage name / shot count (recomputes SDQ/DNF totals) |
| `delete_stage <number>` | Delete stage and its scores |
| `posse <number>` (`p`) | Switch current posse |

## Scoring

| Command | Description |
|---|---|
| `score <alias> <raw> [m] [p] [b]` (`sc`) | Enter a score; or select shooter then `score <raw> ...` |
| `SDQ` | Stage disqualification (stage total = shots*5 + 30 s) |
| `DNF` | Did not finish (same fixed stage total) |
| `MDQ` | Match disqualification (999 s, clears other scores) |
| `auto_decimal [on\|off]` (`ad`) | Toggle auto-decimal entry (2532 -> 25.32) |
| `auto_advance [on\|off]` (`aa`) | Toggle auto-advance to next unscored shooter |

## Results and email

| Command | Description |
|---|---|
| `results [audit\|category]` (`res`) | Show results (audit shows DQs and score changes) |
| `summary` (`sum`) | Match summary |
| `audit [match] [--limit N] [--score ID]` (`au`) | Score create/update audit trail with who/source/IP/old->new |
| `send_results` | Email results to all participants (needs Gmail App Password; see `docs/EMAIL_SETUP.md`) |
| `send_results dry` | Preview email without sending |
| `send_results test <email>` | Send to one test address |
| `set_email <user> <app_password>` | Save Gmail address + 16-char **App Password** (not regular Gmail password) |

## Shadow registry

| Command | Description |
|---|---|
| `shadow_list` | List saved shooters (numbered, newest/alpha order) |
| `shadow_add` | Add all shooters from current match to registry |
| `shadow_add_shooters <tokens>` | Bulk-add registry shooters to current posse: indices `1 3 5`, ranges `7-10`, or aliases `SLIM` |
| `shadow_load <file.csv>` | Load shooters from CSV into registry (alias required; name, email, sass_number, category) |
| `shadow_delete <alias>` | Delete shooter from registry |
| `shadow_clear` | Clear registry (keeps current match shooters if match selected) |

## Printing (`[mode]` = `summary` \| `full` \| `category`)

| Command | Description |
|---|---|
| `set_thermal_printer [device]` | Configure USB thermal receipt printer (auto-detect /dev/usb/lp*) |
| `thermal_print [mode]` | Print ESC/POS to USB thermal printer |
| `usb_print [mode]` / `set_usb_printer` | Aliases for thermal printer commands |
| `set_bt_printer <dev> [baud]` | Set Bluetooth/serial printer device (default 9600) |
| `bt_setup` | Interactive Bluetooth printer setup |
| `bt_print [mode]` | Print to Bluetooth thermal printer |
| `test_bt_printer` | Print a test page |
| `set_cups_printer [name]` | Configure CUPS printer (USB/WiFi/network) |
| `cups_print [mode]` | Print formatted results via CUPS/lpr |
| `set_wifi_printer <name_or_ip>` | Configure WiFi/network printer via lpr |
| `test_wifi_printer` | Send a test page to WiFi printer |
| `print_results` / `print_results bt\|wifi\|file` | Print via chosen method |
| `print_and_open [mode]` | Print to file and open the share menu |

See `docs/PRINTING.md` for setup details.

## Backup and restore

| Command | Description |
|---|---|
| `backup [dest_path]` (`bk`) | Create a WAL-safe online backup (default `backups/posse_scoring_manual_<ts>.db`) |
| `list_backups` (`lb`) | List backups in `backups/` (newest first) |
| `restore <index\|file> [--yes]` (`rst`) | Restore a backup (integrity-checked; safety copy first) |

## Web server

| Command | Description |
|---|---|
| `start_web [port]` | Start the web scoring interface (default 5000, binds 0.0.0.0) |
| `start_sync [port]` | Start web server in sync-only mode (scoring UI disabled) |
| `stop_web` | Stop the web server |
| `web_status` | Show web server status/URLs |
| `web_verbose [on\|off]` | Toggle HTTP request logging |

## Other

| Command | Description |
|---|---|
| `init` | Initialize the database |
| `help [cmd]` | Show help / detail for one command |
| `quit` (`EOF`) | Exit |

## Database settings (via Python/DB; no CLI setter yet)

Stored in `database_metadata` (`db.setSetting(key, value)`). Common keys:

- `live_sync_mode` (`off|slave|master`), `master_url`, `device_role`,
  `device_name`, `assigned_posse`, `live_sync_interval`
- `auto_backup_enabled` (default on), `auto_backup_interval` (minutes,
  default 5), `auto_backup_score_threshold` (default 20),
  `auto_backup_keep` (default 10), `auto_backup_on_stage` (default on)
- `display_show_flags` (`off` hides under-review badges on `/display`)
- `email_user`, `email_password` (set via `set_email`)

## Short alias map

`as` add_shooter, `sm` select_match, `cm` create_match, `ast` add_stage,
`est` edit_stage, `clm` clone_match, `es` edit_shooter, `ds` delete_shooter,
`rs` remove_shooter, `ms` move_shooter, `cp` change_posse, `so` set_order,
`ro` reorder, `sc` score, `ad` auto_decimal, `aa` auto_advance, `st` stage,
`ns` next_stage, `p` posse, `r` roster, `s` shooter, `n` next, `res` results,
`sum` summary, `au` audit, `bk` backup, `lb` list_backups, `rst` restore,
`ls` list, `imp` import, `ex` export, `ep` export_posse.
