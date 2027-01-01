#!/usr/bin/env bash
# Build the standalone Linux onefile master collector binary.
# Output: dist/posse_score_master_linux
set -euo pipefail
cd "$(dirname "$0")/.."
if [ ! -x .venv/bin/pyinstaller ]; then
  python3 -m venv .venv
  .venv/bin/pip install -q flask requests pyserial segno pyinstaller
fi
.venv/bin/pyinstaller --noconfirm --clean posse_score_master_linux.spec
echo "Built: $(pwd)/dist/posse_score_master_linux"
