#!/bin/sh
set -eu
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT/desktop"
rm -rf runtime/pgsql runtime/.dylibs runtime/sidecar
cp -R "$ROOT/.venv/lib/python3.9/site-packages/pgserver/pginstall" runtime/pgsql
cp -R "$ROOT/.venv/lib/python3.9/site-packages/pgserver/.dylibs" runtime/.dylibs
mkdir -p runtime/sidecar
cp -R dist/unsheltered-sidecar runtime/sidecar/unsheltered-sidecar
