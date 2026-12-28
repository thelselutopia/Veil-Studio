#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")"
if command -v veil-studio >/dev/null; then
    exec veil-studio --port "${VIEWER_PORT:-0}" "$@"
fi
exec python3 -m veil_studio.cli --port "${VIEWER_PORT:-0}" "$@"
