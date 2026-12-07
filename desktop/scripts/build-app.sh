#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
[ -d node_modules ] || npm install --no-audit --no-fund
sh scripts/build-sidecar.sh
sh scripts/prepare-runtime.sh
ELECTRON_MIRROR="${ELECTRON_MIRROR:-https://npmmirror.com/mirrors/electron/}" npx electron-builder --mac --arm64 --dir
