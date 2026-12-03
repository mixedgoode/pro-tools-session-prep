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
#
# Python choice: PY env var wins, else python3.12 on PATH. The CI
# build passes PY=<Homebrew python@3.12> explicitly — see
# .github/workflows/build-macos.yml for why setup-python's Python
# must NOT be used (Dec 2, 2026: its Tcl/Tk never got bundled and
# the shipped .app died on launch with "Can't find a usable init.tcl").

set -euo pipefail
cd "$(dirname "$0")"

PY="${PY:-python3.12}"
if ! command -v "$PY" >/dev/null 2>&1; then
    echo "ERROR: $PY not found."
    echo "Install it first:  brew install python@3.12"
    exit 1
fi

# tkinter ships separately in Homebrew Python — without it the GUI
# cannot even start, and py2app cannot bundle it. Importing tkinter
# alone is NOT enough: the Dec 2 CI build imported it fine yet
# shipped an .app with no init.tcl. So also prove the Tcl library
# (and its init.tcl) actually exists for this Python.
check_tk() {
    local py="$1" label="$2"
    if ! "$py" -c "import tkinter" 2>/dev/null; then
        echo "ERROR: tkinter is not importable in $label ($py)."
        echo "Fix:  brew install python-tk@3.12"
        echo "Then re-run this script."
        exit 1
    fi
    if ! "$py" -c "import tkinter, pathlib, sys; lib = tkinter.Tcl().eval('info library'); p = pathlib.Path(lib) / 'init.tcl'; print(f'Tcl lib ({label}): {lib}'); sys.exit(0 if p.exists() else 1)" 2>/dev/null; then
        echo "ERROR: tkinter imports in $label, but its Tcl library has no init.tcl."
        echo "That Python's Tcl/Tk install is broken for py2app — the built"
        echo ".app would crash on launch with \"Can't find a usable init.tcl\"."
        echo "Fix: use Homebrew Python: brew install python@3.12 python-tk@3.12"
        echo "and re-run with PY=\$(brew --prefix)/opt/python@3.12/bin/python3.12 ./build_app.sh"
        exit 1
    fi
    echo "tkinter OK ($label)."
}

check_tk "$PY" "system python"

if [ ! -d venv ]; then
    echo "Creating venv (./venv)…"
    "$PY" -m venv venv
fi
# shellcheck disable=SC1091
source venv/bin/activate
check_tk python "venv python"
python -m pip install --upgrade pip
python -m pip install py-ptsl==602.0.1 pyyaml py2app imageio-ffmpeg numpy

echo "Building the .app (this takes a minute)…"
python setup.py py2app

# Guard: the finished bundle MUST contain Tcl's init.tcl, or the app
# crashes on launch (Dec 2, 2026). Fail the build here rather than
# shipping another broken .dmg.
APP=$(ls -d dist/*.app | head -n 1)
if ! find "$APP" -name "init.tcl" -print -quit | grep -q .; then
    echo "ERROR: built $APP but no init.tcl was bundled inside it."
    echo "The app would crash on launch with _tkinter.TclError."
    echo "This means the Python used for the build has a Tcl/Tk layout"
    echo "py2app can't bundle — use Homebrew python@3.12 + python-tk@3.12."
    exit 1
fi
echo "Verified: init.tcl is bundled in $APP."

echo ""
echo "Built: dist/ProToolsSessionPrep.app"
echo "Drag it to /Applications or your Desktop and double-click it."
echo "ffmpeg is bundled via imageio-ffmpeg (no separate install needed);"
echo "a system ffmpeg on PATH is still preferred when one exists."
