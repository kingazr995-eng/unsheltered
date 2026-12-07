#!/bin/sh
set -eu
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
PY312="$(uv python find 3.12)"
echo "user_python=$PY312"
file "$PY312"
"$PY312" -c 'import sys,json,ssl; print(sys.version.split()[0])'
echo "app_sidecar=$(file "$ROOT/desktop/dist/unsheltered-sidecar/unsheltered-sidecar" 2>/dev/null || echo missing)"
echo "parser_wrapper=$ROOT/desktop/runtime/parse-envs/pymupdf/.venv/bin/python"
test ! -L "$ROOT/desktop/runtime/parse-envs/pymupdf/.venv/bin/python" && echo "parser_wrapper_regular=yes"
"$ROOT/desktop/runtime/parse-envs/pymupdf/.venv/bin/python" -c 'import pymupdf,sys;print("parser",sys.version.split()[0],pymupdf.__version__)'
