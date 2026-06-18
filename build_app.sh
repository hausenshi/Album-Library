#!/usr/bin/env bash
#
# Build "Album Library.app" with PyInstaller on macOS.
#
# Usage:   ./build_app.sh
# Env:     PYTHON=/path/to/python3   (override the interpreter to use)
#
# The result is written to ./dist/Album Library.app
#
set -euo pipefail
cd "$(dirname "$0")"

PYTHON="${PYTHON:-python3}"
APP_NAME="Album Library"

echo "==> Using interpreter: $("$PYTHON" --version 2>&1) ($PYTHON)"
echo "==> Installing dependencies"
"$PYTHON" -m pip install --upgrade -r requirements.txt

# Optional extras: bundle a starter database if one exists, and use the icon.
EXTRA=()
if [ -f albums.csv ]; then
    echo "==> Bundling existing albums.csv as the starter database"
    EXTRA+=(--add-data "albums.csv:.")
fi
if [ -f library.icns ]; then
    EXTRA+=(--icon library.icns)
fi

echo "==> Building $APP_NAME.app"
"$PYTHON" -m PyInstaller --noconfirm --clean --windowed \
    --name "$APP_NAME" \
    "${EXTRA[@]}" \
    --collect-submodules PIL \
    album_search.py

echo
echo "==> Done. App is at: dist/$APP_NAME.app"
echo "    Drag it to /Applications, or run it in place."