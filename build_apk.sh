#!/usr/bin/env bash
# Build the Posse Score standalone APK and save it with the release version
# in its filename: posse_score-<versionName>-v<versionCode>.apk
#
# Usage:
#   ./build_apk.sh [output_dir]
#   FORCE=1 ./build_apk.sh [output_dir]
#
# Default output_dir is this repository directory. Set FORCE=1 to overwrite
# an existing archived APK of the same version.
set -euo pipefail

# Always run from the directory this script lives in
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

GRADLE_FILE="app/build.gradle"
VERSION_CODE="$(sed -n 's/.*versionCode[[:space:]]*\([0-9][0-9]*\).*/\1/p' "$GRADLE_FILE" | head -1)"
VERSION_NAME="$(sed -n 's/.*versionName[[:space:]]*"\([^"]*\)".*/\1/p' "$GRADLE_FILE" | head -1)"

if [ -z "$VERSION_CODE" ] || [ -z "$VERSION_NAME" ]; then
    echo "ERROR: could not read versionCode/versionName from $GRADLE_FILE" >&2
    exit 1
fi

OUTPUT_DIR="${1:-$SCRIPT_DIR}"
mkdir -p "$OUTPUT_DIR"
OUTPUT_NAME="posse_score-${VERSION_NAME}-v${VERSION_CODE}.apk"
OUTPUT_PATH="$OUTPUT_DIR/$OUTPUT_NAME"
BUILT_APK="app/build/outputs/apk/debug/app-universal-debug.apk"

if [ -f "$OUTPUT_PATH" ] && [ "${FORCE:-0}" != "1" ]; then
    echo "ERROR: $OUTPUT_PATH already exists. Use FORCE=1 to overwrite." >&2
    exit 1
fi

echo "Building debug APK with Gradle (versionName $VERSION_NAME, versionCode $VERSION_CODE)..."
./gradlew assembleDebug

if [ ! -f "$BUILT_APK" ]; then
    echo "ERROR: expected APK not found at $BUILT_APK" >&2
    exit 1
fi

cp -f "$BUILT_APK" "$OUTPUT_PATH"
( cd "$OUTPUT_DIR" && sha256sum "$OUTPUT_NAME" > "$OUTPUT_NAME.sha256" )
echo "Done: $OUTPUT_PATH"
cat "$OUTPUT_DIR/$OUTPUT_NAME.sha256"
