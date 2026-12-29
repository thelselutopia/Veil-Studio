#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")"
# Editable installation keeps the viewer, assets and scripts beside the package.
python="${PYTHON:-python3}"
install_package() {
    "$@" --editable '.[images]' || {
        echo "Image extras unavailable. Retrying with PNG-only support." >&2
        "$@" --editable .
    }
}
if command -v uv >/dev/null; then
    install_package uv tool install --force --python "$python"
    bin="$(uv tool dir --bin)/veil-studio"
elif command -v pipx >/dev/null; then
    install_package pipx install --force --python "$python"
    bin="$(pipx environment --value PIPX_BIN_DIR)/veil-studio"
else
    install_package "$python" -m pip install --user
    bin="$("$python" -m site --user-base)/bin/veil-studio"
fi
if [[ "$(uname -s)" == Linux ]]; then
    share="${XDG_DATA_HOME:-$HOME/.local/share}"
    icons="$share/icons/hicolor/scalable/apps"
    mkdir -p "$icons" "$share/applications"
    cp packaging/veil-studio.svg "$icons/veil-studio.svg"
    desktop="$share/applications/veil-studio.desktop"
    cp packaging/veil-studio.desktop "$desktop"
    "$python" - "$desktop" "$bin" <<'PY'
import sys
from pathlib import Path
path = Path(sys.argv[1])
path.write_text(path.read_text().replace("Exec=veil-studio", f'Exec="{sys.argv[2]}"'))
PY
fi
echo "Installed $bin"
