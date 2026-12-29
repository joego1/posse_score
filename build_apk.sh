#!/usr/bin/env bash
# Build the Posse Score standalone APK and place it in this directory
# as posse_score_standalone.apk
set -euo pipefail

# Always run from the directory this script lives in
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

OUTPUT_NAME="posse_score_standalone.apk"
BUILT_APK="app/build/outputs/apk/debug/app-universal-debug.apk"

echo "Building debug APK with Gradle..."
./gradlew assembleDebug

if [ ! -f "$BUILT_APK" ]; then
    echo "ERROR: expected APK not found at $BUILT_APK" >&2
    exit 1
fi

cp -f "$BUILT_APK" "$SCRIPT_DIR/$OUTPUT_NAME"
echo "Done: $SCRIPT_DIR/$OUTPUT_NAME"
