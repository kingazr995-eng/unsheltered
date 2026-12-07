#!/bin/sh
set -eu
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT/desktop"
rm -rf runtime/pgsql runtime/.dylibs runtime/sidecar runtime/parse-envs runtime/python312 runtime/control
cp -R "$ROOT/.venv/lib/python3.9/site-packages/pgserver/pginstall" runtime/pgsql
cp -R "$ROOT/.venv/lib/python3.9/site-packages/pgserver/.dylibs" runtime/.dylibs
mkdir -p runtime/sidecar
rm -rf runtime/sidecar/unsheltered-sidecar
cp -R dist/unsheltered-sidecar runtime/sidecar/unsheltered-sidecar
mkdir -p runtime/parse-envs
cp -R "$ROOT/.parse-envs/pymupdf" runtime/parse-envs/pymupdf
PY312="$(uv python find 3.12)"
cp -R "$(dirname "$(dirname "$PY312")")" runtime/python312
cp -R "$ROOT/env/control" runtime/control
# relocatable parser interpreter: bundled CPython 3.12 + parse venv site-packages
rm -f runtime/parse-envs/pymupdf/.venv/bin/python
cat > runtime/parse-envs/pymupdf/.venv/bin/python <<'WRAP'
#!/bin/sh
SELF="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$SELF/../../../.." && pwd)"
SITE="$(cd "$SELF/.." && pwd)/lib/python3.12/site-packages"
export PYTHONPATH="$SITE"
exec "$ROOT/python312/bin/python3.12" "$@"
WRAP
chmod +x runtime/parse-envs/pymupdf/.venv/bin/python
