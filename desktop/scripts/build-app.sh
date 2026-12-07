#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
# Refuse a production build that inherits D0 trust.
if [ "${UNSHELTERED_BUILD_ENV:-D0_PROTOTYPE}" = "PRODUCTION" ] && \
   [ "${UNSHELTERED_D0_PG_AUTH:-scram-sha-256}" = "trust" ]; then
  echo "refusing PRODUCTION build with PostgreSQL trust authentication" >&2
  exit 1
fi
[ -d node_modules ] || npm install --no-audit --no-fund
sh scripts/build-sidecar.sh
sh scripts/prepare-runtime.sh
ELECTRON_MIRROR="${ELECTRON_MIRROR:-https://npmmirror.com/mirrors/electron/}" npx electron-builder --mac --arm64 --dir
