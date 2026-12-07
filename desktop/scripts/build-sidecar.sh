#!/bin/sh
set -eu
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT/desktop"
../.venv/bin/pyinstaller --noconfirm --clean --onedir --name unsheltered-sidecar \
  --paths ../src \
  --add-data ../migrations:migrations \
  --add-data ../src/unsheltered/static:unsheltered/static \
  sidecar_main.py
