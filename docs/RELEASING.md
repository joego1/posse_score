# Releasing Posse Score

## Versioning

One version number is used everywhere for a release:

- App release (CHANGELOG heading, git tag `vX.Y.Z`, e.g. `v1.0.9`)
- `versionName` in `app/build.gradle` (e.g. `"1.0.9"`)
- `versionCode` in `app/build.gradle` increases by 1 for every APK release
  (1.0.8/v1.9 was versionCode 10; 1.0.9 is versionCode 11).

Archived APK filenames carry both numbers so tablets can be upgraded or
rolled back unambiguously:

- `posse_score-1.0.9-v11.apk` (universal debug APK)
- `posse_score-1.0.8-v1.9.apk` (previous release, kept for rollback)
- `SHA256SUMS` alongside each archived APK

Store archived builds outside the repo under
`~/programs/releases/posse_score-<release>/` and attach the APK + checksum to
the matching GitHub Release.

## Release checklist

1. Ensure the working tree is clean and tests pass:
   ```bash
   .venv/bin/pytest -q
   ```
2. Update `CHANGELOG.md`: move `Unreleased` entries into a dated version
   section (or add a new `## [X.Y.Z] - YYYY-MM-DD (APK X.Y.Z / versionCode N)`).
3. Bump `versionCode` and `versionName` in `app/build.gradle` (same version
   string as the CHANGELOG heading; `versionCode` +1).
4. Build the APK with versioned filename and smoke-test it:
   ```bash
   ./build_apk.sh ~/programs/releases/posse_score-1.0.9
   ```
   This produces `posse_score-<versionName>-v<versionCode>.apk` plus a
   `.sha256` file and refuses to overwrite an existing archive unless
   `FORCE=1`.
5. Commit:
   ```bash
   git add CHANGELOG.md app/build.gradle build_apk.sh
   git commit -m "chore(release): bump APK to versionCode N / versionName X.Y.Z"
   ```
6. Tag and push. Tags matching `v*` trigger the Linux and Windows onefile
   build workflows in `.github/workflows/`:
   ```bash
   git tag -a v1.0.9 -m "Posse Score 1.0.9"
   git push origin main --tags
   ```
   The Android APK is built on `main` (see the Android workflow/tag) and
   Linux/Windows binaries are attached to the GitHub release.
7. Verify the Actions runs completed and release assets
   (`posse_score_master_linux`, `posse_score_linux`, Windows EXE) were
   uploaded, and that the CI smoke test passed. Attach the versioned APK +
   `.sha256` to the GitHub Release.
8. Publish release notes summarizing user-visible changes from `CHANGELOG.md`.

## Rollback

Keep each release's versioned APK beside the new one. To go back on a tablet:
back up the device DB first (`backup` or `/sync/backup`), then
`adb install -r -d posse_score-1.0.8-v1.9.apk` (`-d` permits a versionCode
downgrade). All APKs must be signed with the same key; a changed debug key
requires uninstall/reinstall (wipes app data).

## Support process

- Users report bugs and request features via GitHub Issues
  (templates under `.github/ISSUE_TEMPLATE/`).
- Users update by downloading the latest release asset or rebuilding the
  source; there is no auto-update mechanism.
