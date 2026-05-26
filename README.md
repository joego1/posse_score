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

## Notes

- The database (`posse_scoring.db`) is stored in the app's private storage
  and persists across app restarts.
- The web server binds to `0.0.0.0` so other devices on the same WiFi
  can also connect (just like the Termux version).
- Bluetooth printing via `bt_print_server` is not available in the APK
  (it gracefully falls back).
- The app targets Android 7.0+ (API 24).
