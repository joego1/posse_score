# Security Model — Auth Lite (Optional Match PIN)

Posse Score is designed for a trusted match WiFi/LAN. There are no user
accounts, no roles, and no TLS. The only access control is an optional
4-digit **match PIN** ("auth lite") that gates the match web UI and sync
endpoints once it is set.

## Setting and clearing the PIN (master)

Set the PIN on the master database **while designing the match**, before
exporting the seed:

- CLI: `set_pin 4271` (exactly 4 digits) / `show_pin` / `clear_pin`
- The PIN is stored as `match_pin` in `database_metadata`.
- Default: no PIN -> the web UI is fully open, exactly as before.

The PIN travels to slave tablets **as part of the seed** (`seed` / Export
Seed Database / Load Seed from Master). `match_pin` is preserved by seed
sanitization; master identity/live-sync settings are stripped as before.

## What the PIN does

On any device serving the match database through the web UI (master web and
slave tablets):

- When `match_pin` is set, the first request from a browser/device redirects
  to `/unlock` (HTML) or returns `401 {"error": "PIN required"}` (API/JSON).
- A correct PIN sets a **persistent session cookie** (`session['match_unlocked']`
  bound to the current PIN, 365-day lifetime). Scorekeepers are prompted once
  per device/browser and stay unlocked until logout, cookie clear, or a PIN
  change.
- Wrong PINs are rejected; rate limit is 5 attempts per 60 seconds per IP.
- Changing or clearing `match_pin` on the master re-locks seeded devices after
  the updated seed is loaded. Clearing the PIN turns the gate off everywhere.
- `/logout` (or the **Lock** button) clears the unlock session.

### Exempt routes (always open)

- static assets
- `/unlock`, `/logout`
- `/api/ping`
- `/display` and `/display/shooter/<alias>` (public scoreboard/health)
- `/qrcode_page`

### Sync and slave-to-master calls

- `tablet_sync` sends `X-Match-Pin` on `/collect/*` requests when the device
  knows the PIN (from the seed's `match_pin`, or a `master_pin` entered on the
  Sync page). The master accepts a matching header as equivalent to an
  unlocked session.
- The web and CLI sync paths (`send_scores`/`/sync/send_now` -> `/sync/upload`,
  `pull_scores` -> `/sync/get_db`, `fetch_seed` -> `/sync/download_seed`) also
  send `X-Match-Pin` when known. If the master is PIN-protected and a fresh
  slave does not know the PIN yet, enter it as **Master PIN** on the slave
  Sync page (or pass it as the optional third argument to `fetch_seed` /
  `send_scores` / `pull_scores`) and retry.
- The local CLI on the master is exempt (match director working directly on
  the master database).

## What the PIN does NOT protect

- **Plaintext LAN traffic.** HTTP is unencrypted; anyone on the same network
  who can observe traffic can read the PIN header/cookie and all match data.
  Use an isolated/dedicated match WiFi. Do not expose the server to the
  public internet.
- **Server-side data at rest.** The PIN is stored in the SQLite database in
  plaintext; anyone with filesystem access to the DB can read it.
- **Transport or file integrity.** Snapshots and seed files are not signed;
  control who can write to `sync_uploads/` and the DB file.
- **Fine-grained permissions.** There are no roles (viewer/scorer/admin) and
  no CSRF token overhaul. Anyone who unlocks a device can use all scoring
  features on it.
- **Public display.** `/display` stays open by design; revisit this if the
  match requires a private scoreboard.

## Forgot the PIN?

On the master: `show_pin` (or inspect `database_metadata`), or clear it with
`clear_pin` and re-export the seed to slaves. See `docs/TROUBLESHOOTING.md`.

## Offline-first workflow and the PIN

Auth lite lives in the match database, so it works with no network: the seed
carries the PIN to each slave; the slave gates its local web UI locally and
unlocks once. Scores are still reconciled via batch upload/merge or file
copy (`export_db` -> `import_db`/`merge_db`) independent of live sync.
