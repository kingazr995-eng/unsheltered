#!/bin/sh
set -eu
# D0 only: removes prototype build/runtime caches, never project data.
rm -rf "$(dirname "$0")/../dist" "$(dirname "$0")/../sidecar/build" "$(dirname "$0")/../sidecar/dist"
echo "D0 clean complete"
