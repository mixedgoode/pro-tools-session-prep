#!/usr/bin/env python3
"""move_via_ui.py — finish the session prep that PTSL cannot do: move
imported stems into their routing folders and set their outputs, by driving
Pro Tools' own menus through Hammerspoon (macOS Accessibility).

Technique (from SoundFlow's public script — NO mouse drag):
  * select the tracks for one folder via PTSL SelectTracksByName
  * Hammerspoon right-clicks a selected track's nameplate in the Edit
    window -> "Move to..." -> folder name
  * outputs: Hammerspoon clicks the Mix-window output selector and picks
    the bus BY NAME (e.g. "DRUMS BUS (Stereo)") — no signal-path id needed
  * moves are verified via PTSL track_list (parent_folder_name); outputs
    cannot be read back via PTSL, so the driver prints them for a visual
    check in the Mix window

USAGE
  python3 move_via_ui.py --plan prep-move-plan-<stamp>.json
  python3 move_via_ui.py --plan <plan> --only-folders
  python3 move_via_ui.py --plan <plan> --only-outputs
  python3 move_via_ui.py --diagnose        # dump what Accessibility sees
  python3 move_via_ui.py --plan <plan> --dry-run   # print groups, do nothing

The plan file is written automatically by prep_session.py after a
successful import (next to its report, as prep-move-plan-<stamp>.json):
  {"tracks": [{"track": "KICK", "folder": "KICKS",
               "bus": "DRUMS BUS", "format": "Stereo"}, ...]}

REQUIREMENTS (on the Mac)
  * Hammerspoon installed (brew install --cask hammerspoon), RUNNING, with
    Accessibility permission (System Settings > Privacy & Security >
    Accessibility > Hammerspoon). The `hs` CLI must be on PATH.
  * hammerspoon_move.lua in the same folder as this script (or --lua PATH).
  * Pro Tools open on the template session with the Edit window visible.
  * py-ptsl in the venv (same as prep_session.py).

Run --diagnose FIRST and paste the output back to Muse before running a
real move: the AX selectors in hammerspoon_move.lua are written from
forum evidence, not from a live dump of your session, and the diagnose
output is what tunes them.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_LUA = SCRIPT_DIR / "hammerspoon_move.lua"


def hs_call(lua_path: Path, snippet: str) -> tuple[int, str, str]:
    """Run Lua code in the running Hammerspoon instance via `hs -c`."""
    code = f'dofile("{lua_path}")\n{snippet}'
    proc = subprocess.run(["hs", "-c", code], capture_output=True,
                          text=True, timeout=180)
    return proc.returncode, proc.stdout.strip(), proc.stderr.strip()


def hs_json_call(lua_path: Path, fn: str, payload: dict) -> str:
    """Call goode.<fn>Json with a payload file; return its printed result."""
    with tempfile.NamedTemporaryFile("w", suffix=".json",
                                     delete=False) as f:
        json.dump(payload, f)
        arg_path = f.name
    try:
        rc, out, err = hs_call(
            lua_path, f'print(goode.{fn}Json("{arg_path}"))')
    finally:
        Path(arg_path).unlink(missing_ok=True)
    if rc != 0:
        return f"ERROR: `hs -c` failed (rc {rc}): {err or out}"
    return out or "(no output from Hammerspoon)"


def check_hammerspoon(lua_path: Path) -> str | None:
    """Return an error string, or None when Hammerspoon looks usable."""
    if shutil.which("hs") is None:
        return ("`hs` not found on PATH. Install Hammerspoon "
                "(`brew install --cask hammerspoon`), launch it once, and "
                "make sure the `hs` CLI is installed (Hammerspoon menu > "
                "Preferences > CLI).")
    if not lua_path.is_file():
        return f"hammerspoon_move.lua not found at {lua_path}"
    rc, out, err = hs_call(lua_path, 'print("hs-ok")')
    if rc != 0 or "hs-ok" not in out:
        return ("Hammerspoon is not responding to `hs -c`. Launch "
                "Hammerspoon (it must be RUNNING, not just installed) and "
                "allow it in System Settings > Privacy & Security > "
                f"Accessibility. Detail: {err or out}")
    return None


def load_plan(path: Path) -> list[dict]:
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    tracks = data.get("tracks", data if isinstance(data, list) else [])
    return [t for t in tracks if t.get("folder")]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--plan", type=Path,
                    help="move plan JSON (written by prep_session.py)")
    ap.add_argument("--lua", type=Path, default=DEFAULT_LUA,
                    help="path to hammerspoon_move.lua")
    ap.add_argument("--only-folders", action="store_true")
    ap.add_argument("--only-outputs", action="store_true")
    ap.add_argument("--diagnose", action="store_true",
                    help="dump the Pro Tools AX tree; do nothing else")
    ap.add_argument("--probe-click", action="store_true",
                    help="right-click the first audio track and list the "
                    "app's direct children (fast menu probe); do nothing "
                    "else")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    err = check_hammerspoon(args.lua)
    if err:
        print(f"SETUP NEEDED: {err}")
        return 1

    if args.diagnose:
        rc, out, err = hs_call(args.lua, "print(goode.diagnose())")
        print(out or err)
        print("\n--- paste the dump above back to Muse ---")
        return 0

    if args.probe_click:
        rc, out, err = hs_call(args.lua, "print(goode.diagClick())")
        print(out or err)
        print("\n--- paste the probe above back to Muse ---")
        return 0

    if args.plan is None:
        ap.error("--plan is required (unless --diagnose)")
    plan = load_plan(args.plan)
    if not plan:
        print(f"No movable tracks in {args.plan} (all skipped/special?).")
        return 0

    by_folder: dict[str, list[dict]] = {}
    by_bus: dict[str, list[dict]] = {}
    for t in plan:
        by_folder.setdefault(t["folder"], []).append(t)
        if t.get("bus"):
            by_bus.setdefault(t["bus"], []).append(t)

    print(f"Plan: {len(plan)} track(s) in {len(by_folder)} folder(s), "
          f"{len(by_bus)} output bus(es).")
    if args.dry_run:
        for folder, ts in sorted(by_folder.items()):
            print(f"  {folder}: {', '.join(t['track'] for t in ts)}")
        return 0

    import ptsl

    with ptsl.open_engine(company_name="GoodePrep",
                          application_name="move_via_ui.py") as engine:
        print(f"Connected: session '{engine.session_name()}'")

        # --- Folder moves (one folder at a time) ---
        if not args.only_outputs:
            for folder in sorted(by_folder):
                tracks = [t["track"] for t in by_folder[folder]]
                print(f"\n[{folder}] selecting {len(tracks)} track(s) ...")
                try:
                    engine.select_tracks_by_name(tracks)
                except Exception as exc:
                    print(f"  PTSL select failed: {exc!r} — skipping.")
                    continue
                res = hs_json_call(args.lua, "moveTracksToFolder",
                                   {"tracks": tracks, "folder": folder})
                print(f"  Hammerspoon: {res}")
                # Verify via PTSL: parent_folder_name must now be the folder.
                after = {t.name: t for t in engine.track_list()}
                for name in tracks:
                    t = after.get(name)
                    if t is None:
                        print(f"  {name}: MISSING after move!")
                    elif t.parent_folder_name == folder:
                        print(f"  {name}: in '{folder}' OK")
                    else:
                        print(f"  {name}: STILL at "
                              f"'{t.parent_folder_name or 'top level'}' "
                              f"— move did not take; retry by hand or "
                              f"paste the diagnose dump.")

        # --- Outputs (one bus at a time) ---
        if not args.only_folders:
            for bus in sorted(by_bus):
                tracks = [t["track"] for t in by_bus[bus]]
                fmt = by_bus[bus][0].get("format") or "Stereo"
                print(f"\n[{bus}] selecting {len(tracks)} track(s) ...")
                try:
                    engine.select_tracks_by_name(tracks)
                except Exception as exc:
                    print(f"  PTSL select failed: {exc!r} — skipping.")
                    continue
                res = hs_json_call(args.lua, "setOutput",
                                   {"tracks": tracks, "bus": bus,
                                    "format": fmt})
                print(f"  Hammerspoon: {res}")
                print(f"  (PTSL cannot read a track's output — please "
                      f"glance at the Mix window to confirm '{bus}'.)")

    print("\nDone. If a move failed, run --diagnose and paste the dump.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
