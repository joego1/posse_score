# Contributing to Posse Score

Thanks for your interest. Bug reports, scoring-rule questions, documentation
fixes, and code contributions are all welcome.

## Reporting bugs and requesting features

Open an issue at https://github.com/joego1/posse_score/issues using the
provided templates. Please include:

- Posse Score version (shown in the app / release name) and platform
  (Android APK, Linux binary, Windows EXE, or running from source)
- Whether you are using single-tablet mode or live sync (slave/master)
- Steps to reproduce, expected result, actual result
- For scoring disputes: the relevant CSV export from `audit_logs/`

Do not post personal information about shooters (emails, phone numbers) in
issues.

## Development setup

Requires Python 3.11 (Chaquopy) and, for Android builds, JDK 17 and the
Android SDK (see `AGENTS.md`).

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/pytest
```

Build the APK:

```bash
./gradlew assembleDebug        # or ./build_apk.sh
```

Build the Linux/Windows onefile binaries:

```bash
./scripts/build_master_linux.sh
.venv/bin/pyinstaller --noconfirm --clean posse_score_linux.spec
```

## Code style

- Python sources live under `app/src/main/python/` and are tracked directly
  in this repository — no copy step from another directory.
- camelCase function names, PascalCase class names, 4-space indentation.
- No type hints in application Python code (match the existing style).
- Keep SQLite access behind `PosseScoringDB` helpers; keep pure rule logic
  (see `audit_rules.py`, later `scoring_rules.py`) free of DB and Flask.
- Add or update tests under `tests/` for behavior changes. Run
  `.venv/bin/pytest` before submitting.
- Desktop-only text notes should be plain ASCII `.txt`; repository docs are
  Markdown.

## Submitting changes

1. Fork the repository and create a branch.
2. Make focused commits with a clear message (existing history uses
   `feat:`, `fix:`, `chore:` prefixes).
3. Update `CHANGELOG.md` under `Unreleased` for user-visible changes.
4. Open a pull request describing the change and how it was tested.

## License

By contributing, you agree that your contributions are licensed under the
MIT License (see `LICENSE`). See `docs/RELEASING.md` for how releases are
cut.
