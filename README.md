# Posse Score - Android Standalone App

A standalone Android app that wraps the Posse Score web interface into a
native APK using Chaquopy. Users tap the icon and start scoring — no
terminal, no web server knowledge needed.

## How It Works

The app embeds Python (via Chaquopy) and runs the Flask web server
internally. A fullscreen WebView displays the scoring interface.
The user sees a normal app — they never know there's a server underneath.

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
│       ├── python/               # Python code (copied from posse_score)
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

When you update the posse_score Python files, copy them again:

```bash
cp posse_score/web_server.py posse_score_standalone/app/src/main/python/
cp posse_score/posse_scoring_db.py posse_score_standalone/app/src/main/python/
cp posse_score/posse_scoring_schema.sql posse_score_standalone/app/src/main/python/
cp posse_score/templates/*.html posse_score_standalone/app/src/main/python/templates/
```

Then rebuild in Android Studio.

## Live Sync (multiple tablets, one match)

Posse Score can run across several tablets at one match. Each tablet scores
its own posse offline; a single **master** collects every score, runs audit
rules, and serves a public scoreboard.

### Roles

A tablet is one of three roles (set on the Sync page):

- **off** — plain single-tablet scoring. Nothing is queued, no threads start.
  This is the default and behaves exactly like the original app.
- **slave** — scores locally and pushes each event to the master's outbox
  drainer. If the master is unreachable, events stay queued (and are backed up
  to disk) until it returns.
- **master** — the collector. Ingests events from all slaves, flags conflicts
  (e.g. the same shooter+stage scored by two devices), and serves the display.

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

## Notes

- The database (`posse_scoring.db`) is stored in the app's private storage
  and persists across app restarts.
- The web server binds to `0.0.0.0` so other devices on the same WiFi
  can also connect (just like the Termux version).
- Bluetooth printing via `bt_print_server` is not available in the APK
  (it gracefully falls back).
- The app targets Android 7.0+ (API 24).
