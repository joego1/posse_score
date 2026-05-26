# AGENTS.md — posse_score_standalone

## CRITICAL: Do NOT edit Python source files here directly!

The Gradle build copies Python files from the **canonical source** at `../posse_score/` into `app/src/main/python/` every build via the `copyPythonSources` task in `app/build.gradle`.

**Any edits to these files in `app/src/main/python/` will be overwritten on the next build.**

### Files copied from `../posse_score/`:
- `web_server.py`
- `posse_scoring_db.py`
- `posse_scoring_cmd.py`
- `posse_scoring_schema.sql`
- `templates/*.html`

### Where to edit:
- **Shared Python/templates**: Edit in `~/programs/sassAi/posse_score/` (the canonical source)
- **Android Java code**: Edit in `app/src/main/java/` (local to this project)
- **command.html**: Exists in BOTH `posse_score/templates/` AND `app/src/main/python/templates/`. The build copies from `posse_score/`, so edit there.

### Build commands:
- Build APK: `./gradlew assembleDebug`
- Clean + build: `./gradlew clean assembleDebug`
- APK location: `app/build/outputs/apk/debug/app-debug.apk`

## Architecture
- Android app using Chaquopy to run Python/Flask inside a WebView
- `MainActivity.java` loads the Flask web server and displays it in a WebView
- `WebShellBridge` in `web_server.py` runs `PosseScoringShell` (cmd.Cmd) in a background thread for the web CLI
- Wake locks and wifi locks keep the server alive

## Code Style
- Follow conventions from `~/programs/sassAi/AGENTS.md`
- Python: camelCase functions, PascalCase classes, 4-space indent, no type hints
