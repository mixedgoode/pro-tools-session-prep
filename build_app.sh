#!/bin/bash
# build_app.sh — one-time build of the double-clickable
# ProToolsSessionPrep.app from prep_gui.py (RUN ON THE MAC).
#
# After this, Josh never needs the Terminal for day-to-day runs:
# double-click dist/ProToolsSessionPrep.app (drag it to /Applications
# or the Desktop first if you like).
#
# This script CANNOT run on Linux — py2app only builds macOS apps.
# It reuses the venv the CLI install already created
# (~/pro-tools-session-prep/venv); if none exists it creates one.

set -euo pipefail
cd "$(dirname "$0")"

PY=python3.12
if ! command -v "$PY" >/dev/null 2>&1; then
    echo "ERROR: $PY not found."
    echo "Install it first:  brew install python@3.12"
    exit 1
fi

# tkinter ships separately in Homebrew Python — without it the GUI
# cannot even start, and py2app cannot bundle it.
if ! "$PY" -c "import tkinter" 2>/dev/null; then
    echo "ERROR: tkinter is not importable in $PY."
    echo "Fix:  brew install python-tk@3.12"
    echo "Then re-run this script."
    exit 1
fi
echo "tkinter OK."

if [ ! -d venv ]; then
    echo "Creating venv (./venv)…"
    "$PY" -m venv venv
fi
# shellcheck disable=SC1091
source venv/bin/activate
python -m pip install --upgrade pip
python -m pip install py-ptsl==602.0.1 pyyaml py2app imageio-ffmpeg

echo "Building the .app (this takes a minute)…"
python setup.py py2app

echo ""
echo "Built: dist/ProToolsSessionPrep.app"
echo "Drag it to /Applications or your Desktop and double-click it."
echo "ffmpeg is bundled via imageio-ffmpeg (no separate install needed);"
echo "a system ffmpeg on PATH is still preferred when one exists."
