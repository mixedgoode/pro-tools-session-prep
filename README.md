# Pro Tools Session Prep — Josh's mix template

Free, local, no-subscription stem importer for Pro Tools 2026.11.1 on Mac.
Scans a folder of stems, matches each file to a routing folder in the mix
template, shows a preview plan, and only touches Pro Tools after you type
`APPLY`. Then it imports the stems as new tracks, sets each track's color,
and prints a verification report naming any mismatch.

**Status: drafted Dec 2, 2026. NOT tested live** — Pro Tools is not
installed on the machine this was written on. Run `probe_capabilities.py`
first with the template open (see below).

## Files

| File | What it is |
|---|---|
| `prep_session.py` | The script. Preview → confirm → import → color → verify. |
| `prep_gui.py` | The same flow in a window (tkinter, no new dependencies). See "GUI" below. |
| `setup.py` + `build_app.sh` | One-time packaging: builds the double-clickable `ProToolsSessionPrep.app` (Mac only). |
| `config.yaml` | The folder map: routing folders, colors, keywords, folder hints, low-confidence defaults, pair mode. Edit this, not the script, to change routing. |
| `aliases.yaml` | Learned corrections. Saved automatically when you assign a flagged file in the preview; checked before the keyword rules on later runs. |
| `probe_capabilities.py` | Live capability probe (throwaway track). Run first. |
| `README.md` | This file. |

## Install (on the Mac)

```sh
python3 --version        # needs 3.11+; macOS ships 3.9, so install a newer one:
brew install python@3.12
python3.12 --version

# Homebrew Python refuses system-wide pip installs (PEP 668), so use a
# virtual environment inside the project folder:
cd ~/pro-tools-session-prep
python3.12 -m venv venv
source venv/bin/activate
python -m pip install py-ptsl==602.0.1 pyyaml numpy
# numpy is needed for the automatic spectral analysis of unclear
# stems (no librosa required). Without it the preview just runs
# name-only and says so.
# For L/R stereo pairs (combine before import) — pick one:
#   brew install ffmpeg
# ...or install the bundled fallback (the packaged .app uses this):
python -m pip install imageio-ffmpeg
# Optional, only for the manual 'audio' option in the preview prompt:
python -m pip install librosa
```
Run the scripts with the venv active (`source venv/bin/activate` first),
or call it directly: `venv/bin/python probe_capabilities.py`.

## GUI (no Terminal for day-to-day runs)

`prep_gui.py` is the same preview → confirm → import → verify flow in
a window. It imports the matching/preview/execute logic from
`prep_session.py` — the rules live in one place (`config.yaml`), not
two. Flagged and low-confidence rows are highlighted in the preview
table; double-click a row's Folder cell (or use the dropdown in the
panel below the table) to reassign it, and the assignment is saved to
`aliases.yaml` exactly like the CLI does. APPLY stays disabled until
the preview is shown and every flagged row is resolved (assigned,
skipped, or a low-confidence default explicitly confirmed) — the
preview/confirm step is never bypassed. A "Check Pro Tools connection"
button tests the Pro Tools link before you commit to a run, and the
log pane shows progress plus the final verification report.

**One-time Terminal setup is still needed** (venv + packages + the
build step below). After that it is double-click the app.

```sh
cd ~/pro-tools-session-prep
./build_app.sh
# → dist/ProToolsSessionPrep.app — drag it to /Applications or the
#   Desktop and double-click it from then on.
```

What `build_app.sh` does: checks `python3.12` and `tkinter` exist
(if tkinter is missing it prints the fix: `brew install
python-tk@3.12`), reuses/creates the `./venv`, installs
`py-ptsl==602.0.1`, `pyyaml`, `py2app` and `imageio-ffmpeg`, then
runs `python setup.py py2app`. ffmpeg IS bundled in the .app via
imageio-ffmpeg (needed only for L/R stereo pairs); a system ffmpeg
on PATH is still preferred when one exists.

You can also run the GUI without building the app:
`venv/bin/python prep_gui.py` (same folder, same venv).

**Caveats — read these:**
- The `.app` build **must run on Josh's Mac**. py2app only builds
  macOS apps; it cannot be built on the Linux machine this was
  written on, and the GUI has **not been run live against Pro Tools
  here** — same status as the CLI. Run `probe_capabilities.py` first.
- The GUI does not change what PTSL can do: folder moves and
  mix-group assignments are still manual steps, listed per-track in
  the verification report (see "What PTSL can and cannot do" below).
- When running from the `.app`, `config.yaml` / `aliases.yaml` live
  in `~/Library/Application Support/ProToolsSessionPrep` (copied there
  from the app on first launch so they stay writable). To change the
  routing rules, edit that copy — or delete it and relaunch to
  re-copy the bundled one. When running from Terminal, the files next
  to the scripts are used instead.

## Getting a ready-to-open package (no install)

The .app can't be built on the Linux machine this was written on
(py2app is macOS-only), so the build runs on GitHub's Mac runners
instead — every push to `main` produces a fresh .dmg. Set it up once:

1. Create a GitHub repo (e.g. `pro-tools-session-prep`) and push
   this whole folder to it — including `.github/workflows/`, which
   is already in the folder.
2. Open the repo on GitHub → **Actions** tab → the latest
   "Build macOS app" run. It takes a few minutes.
3. When it finishes, scroll to **Artifacts** at the bottom of the
   run page and download **ProToolsSessionPrep-macOS** — it contains
   `ProToolsSessionPrep.dmg`.
4. Open the .dmg, drag `ProToolsSessionPrep.app` to Applications,
   double-click it. New versions work the same way: push, wait a
   few minutes, download the new .dmg.

**Gatekeeper, read this:** the app is unsigned, so macOS will block
a plain double-click the first time ("cannot be opened because the
developer cannot be verified"). Right-click (or Control-click) the
app and choose **Open**, then click Open in the dialog — that runs
it, and macOS remembers the choice. (Or in Terminal:
`xattr -d com.apple.quarantine /Applications/ProToolsSessionPrep.app`.)
Proper signing and notarization needs a paid Apple Developer account
and is a later step if this ever goes to friends widely.

The .app still needs Pro Tools open with the template session and
scripting enabled (see below), and folder moves / mix-group
assignments stay manual steps listed in the verification report.

## Enable scripting in Pro Tools

1. Pro Tools **Studio or Ultimate** only (PTSL is not in Artist/Intro).
2. **Setup → Preferences → enable "Pro Tools Scripting"** (the PTSL
   server). If the checkbox is missing, check the Pro Tools version —
   scripting arrived in 2022.9 and Josh is on 2026.11.1, so it should
   be there.
3. Open the mix template session. PTSL does not start at the empty
   dashboard — a session must be open, and it listens on
   `localhost:31416`. Quick check: `lsof -i :31416` while Pro Tools
   is running with a session open.

## First run: probe the risky calls

```sh
python3 probe_capabilities.py
# Optional import test (strongest with a file at a different sample
# rate than the session, e.g. 44.1k into a 48k session):
python3 probe_capabilities.py --import-test ~/stems/_KICK.wav
```

It creates a throwaway track `__PTSL_PROBE__`, tests the three things
this project depends on, and deletes the track again:

1. **Palette** — lists the exact color-palette strings/indices, so
   `config.yaml` color names can be matched to them.
2. **Insertion point** — creates the probe track *after* the last track
   inside KICKS and reads back its `parent_folder_name`. This answers
   whether new tracks land inside a routing folder (PTSL has no
   move-into-folder command — see below).
3. **Color round-trip** — sets the probe track to red and reads
   `track.color` back, which also reveals the format Pro Tools reports
   colors in (name vs hex).
4. **Import test** (`--import-test` only) — imports one file with
   **ConvertAudio (Copy + convert to the session sample rate)** as a
   new track, then checks the session's Audio Files folder for the
   copied file and reads its sample rate. This is the live
   verification of the hard requirement: Pro Tools' actual Import
   Audio, Copy (not Add/link), converted to the session rate. The
   test track is deleted afterwards.

## Usage

```sh
# Preview only (always safe — no Pro Tools connection):
python3 prep_session.py "/path/to/stems" --dry-run

# Full run: preview, resolve flagged files, type APPLY to import:
python3 prep_session.py "/path/to/stems"

# Also try the experimental audio classifier on unmatched names:
python3 prep_session.py "/path/to/stems" --audio-analysis
```

Flow: scan → match → preview plan → you assign any flagged files
(assignments are saved to `aliases.yaml`) → type `APPLY` → import →
color → verification report (also saved as `prep-report-<time>.txt`).

## How matching works

Checked in this order per file (first hit wins):

1. **Aliases** (`aliases.yaml`) — corrections you already made.
2. **Low-confidence defaults** — unclear/unnamed vocal stems
   (numbered REC takes, `Hk`/`Hk2`, `ALL Vox Bus`, `choir bus`,
   `spooky vocal bus`) default to the **top of BGV BUS**, shown as
   `OK-LOWCONF` in the preview. Press Enter to keep the default or
   type a different folder — nothing is imported until you confirm.
3. **Known unknowns** — names with no sensible default. Flagged, never
   guessed. (Currently empty by design — see below.)
4. **Special files** — demo / rough / reference mixes go on the
   existing **REF** track by hand (PTSL cannot drop audio onto an
   existing track). Flagged as `SPECIAL`, never auto-routed.
5. **Keyword rules + containing-folder hints** — stems arrive
   pre-sorted (`TM bass`, `TM drums`, `TM gtrs`, `TM instr`,
   `TM vocals`), so the parent folder narrows the candidates to one
   family and the filename decides inside it. If the filename's best
   match is outside the hinted family, the file is flagged as a
   **conflict**. Scoring: multi-word phrase 3, exact token 2,
   substring 1; short keywords (`tom`, `ac`, `sd`) are exact-token
   only, so `tom` never fires inside `custom`.
   - **Global folders** (`SENT VFX`, `TRANSITIONS`): their keywords
     are matched everywhere, because printed FX can arrive inside any
     subfolder — a printed reverb in `TM vocals` still belongs in
     `SENT VFX`. Printed effects (`reverb.wav`, `B-Delay`) go to
     **SENT VFX** (Dec 2, per Josh).
6. **Spectral analysis** (automatic, numpy only — no librosa) —
   runs on unclear stems only: unmatched names, keyword ties, and
   low-confidence defaults. A clear name always wins; audio can only
   rescue an unmatched name or override a low-confidence default at
   confidence ≥ 0.80, or break a tie at ≥ 0.70 (and only to a folder
   that was already tied). Every audio-assisted row stays flagged
   for review in the preview, and keeping one saves it to
   `aliases.yaml`. Uncheck "Spectral analysis for unclear stems" in
   the GUI (or `--no-spectral-analysis` on the CLI) to turn it off;
   without numpy installed the preview runs name-only and says so.
   The verdicts are written to `audio_analysis.json` next to the
   stems and copied to `~/Downloads/pro-tools-session-prep/
   audio_analysis.json`, where the SoundFlow v3 prep script reads
   them. Thresholds are heuristics tuned on synthetic tones, not yet
   measured against real stems — the snare/cymbal split is the
   weakest rule.
7. **Manual audio analysis** (only with `--audio-analysis`, only if
   librosa is installed) — the older spectral stub, used by the
   `audio` option in the CLI preview prompt. Best-effort, threshold
   0.70, never silent: below threshold the file stays flagged.

**Artist-specific odd names are NOT hardcoded as universal rules**
(Dec 2, per Josh). In the Taco Miel project `dots` was a synth and
`outro lead` a filtered guitar/synthy lead — but those names vary
massively by project. They are documented in `config.yaml` as
one-offs only. The mechanism for them is: containing-folder hint +
preview + learned aliases (assign once, remembered forever).

**L/R pairs** (`ac g L` / `ac g R`, `lo hrm L` / `r`) are detected
and, per `pair_detection.mode` in `config.yaml`, combined into **one
stereo track (decided Dec 2)**. Each file is a stereo WAV carrying
audio on only one side, so before import the script runs ffmpeg:
left channel from the L file + right channel from the R file → one
true stereo WAV (24-bit PCM), then imports that as one stereo track.
Needs an ffmpeg binary: system ffmpeg on PATH (`brew install ffmpeg`)
is preferred, otherwise the script falls back to the static binary
bundled with the `imageio-ffmpeg` package (shipped inside the
packaged .app, so no install needed there). If neither exists the run
aborts with a clear error before importing anything. The combined file
lives in a temp dir for the run only — Pro Tools copies it into the
session folder on import. PTSL cannot combine two mono files into one
stereo track on import, which is why the combining happens with
ffmpeg beforehand. Set `mode: two-mono` to keep pairs as two separate
mono tracks instead.

**Filename cleanup:** the `_ ` prefix on every stem (and a trailing
`_`, e.g. `taco miel demo_`) is stripped for track names.

**Groups (Dec 2, per Josh):** lead vocal stems join `Lead Vox
(LEAD VCA)`; all BGV stems join `BGVs (BGV VCA)`; everything else
joins no group. **Sends are left alone** (Dec 2, per Josh).

## What PTSL can and cannot do (verified from py-ptsl 602.0.1 source)

| Operation | Status |
|---|---|
| Import audio as new tracks | ✅ `Engine.import_audio()` → `CId_Import`, `import_type=IType_Audio` (confirmed by py-ptsl's own test). Called with **`ConvertAudio`, new track, session start** — this is Pro Tools' actual Import Audio with **Copy + convert to the session sample rate/format**, not Add/link. Evidence: the SoundFlow forum (same PTSL Import command) reports `AddAudio` links the file and plays at the wrong speed when the sample rate differs, while `ConvertAudio`/`Default` fixes the sample rate via Pro Tools' "Processing Audio" conversion; the PT Reference Guide says files at a different sample rate must be converted or they play back at the wrong speed/pitch. `AddAudio` is never used here. Verify live with `probe_capabilities.py --import-test`. |
| Read track list, folder, color | ✅ `Engine.track_list()` → `Track.parent_folder_name`, `.parent_folder_id`, `.color`. |
| Set track color | ✅ `CId_SetTrackColor` exists in the protocol (`{track_ids, track_names, color_index}`); `CId_GetColorPalette` lists the palette. Not wrapped by py-ptsl's Engine — this script defines the op classes itself. |
| Set track output | ⚠️ Command exists (`CId_SetTrackMainOutputAssignments`) but there is **no PTSL command to list existing signal paths**, so bus-path ids cannot be resolved from the API. **CORRECTED Dec 2, 2026:** an earlier version of this doc claimed output follows the folder once a track is dragged in. Josh reported live that it does **not** — and the probe has since verified the stem folders ARE RoutingFolders, so drag ≠ auto-route stands on its own. The report now lists the output bus per track. **Update Dec 2, 2026:** bus-path ids can be recovered from the template `.ptx` instead (`path_ids.json`, 22 of 38 buses; DRUMS BUS cross-validated) — the probe tests the extracted id first (see TODO #3). **Or skip ids entirely:** `move_via_ui.py` clicks the Mix-window output selector and picks the bus by name (see TODO #4). |
| Move a track into a routing folder | ✅ via Hammerspoon, not PTSL: `move_via_ui.py` + `hammerspoon_move.lua` — select tracks via PTSL, then Hammerspoon right-clicks a selected track's nameplate in the Edit window → "Move to..." → folder name (the technique from SoundFlow's public script; NO mouse drag). Verified per-track afterwards via `parent_folder_name`. **Run `move_via_ui.py --diagnose` FIRST** and paste the dump — the AX selectors are written from forum evidence, not a live dump of the session yet. |
| Assign a track to a mix group | ❌ **No mix-group command in PTSL** (only clip groups). Manual step, listed per-track in the report. (Hammerspoon could do it via the Mix Groups menu in future — not built yet.) |
| Read back a track's output | ❌ `Track` has no output field; `GetTrackControlInfo` covers only volume/pan/mute/plugin params. (Outputs set by `move_via_ui.py` are verified visually in the Mix window.) |

## TODOs — verify live on the Mac

1. **Probe first** (`probe_capabilities.py`): palette strings, color
   round-trip, insertion-point folder behavior. Record results here.
   (Dec 2, 2026: palette entries are hex `'#AARRGGBB'` — color names
   in config are now matched to the nearest palette hex by RGB
   distance; insertion test FAILED — new tracks land outside folders,
   so folder moves go through `move_via_ui.py` + Hammerspoon, see
   TODO #4.)
2. **Import call**: run `probe_capabilities.py --import-test` with a
   file at a different sample rate than the session and confirm the
   copy in the session's Audio Files folder is at the session rate
   (this verifies ConvertAudio = Copy + SRC live). If Pro Tools shows
   a dialog (e.g. sample-rate mismatch), py-ptsl sets no gRPC
   deadline and the call can hang — run with
   `timeout 300 python3 prep_session.py ...` or watch for dialogs.
3. **Signal-path ids**: Dec 2, 2026 — bus NAME rejected ("Signal
   path with ID 'DRUMS BUS' was not found") and the bus track's own
   id rejected too. The ids ARE recoverable from the template
   `.ptx`: `path_ids.json` (22 of 38 buses so far) holds GUIDs
   extracted from the file's I/O Setup section, cross-validated for
   DRUMS BUS by a second, independent record in the same file
   (`{00000000-2a000000-7d5ee2db-e448dd62}`). **Tested live Dec 2,
   ~9:52pm PT and REJECTED** — "Signal path with ID
   '{00000000-2a000000-7d5ee2db-e448dd62}' was not found". So the
   extracted value is either the wrong 8 bytes, or paths use a
   different GUID prefix/format than tracks. Untested hypotheses: a
   different second GUID group for paths, the raw 8-byte hex with no
   braces/prefix, or a different byte window in the .ptx. **The probe
   now tests this itself** (`--output-test`): it creates a throwaway
   stereo bus via `CId_CreateSignalPath`, prints the real
   `SignalPathInfo.id` Pro Tools returns, tries routing the probe
   track to it, and sweeps the `.ptx` id in 6 string forms (GUID,
   no braces, zeroed 2nd group, bare groups, raw hex, groups
   byte-reversed). There is no DeleteSignalPath command, so the
   throwaway bus must be deleted by hand in I/O Setup afterwards.
   Until one form lands, outputs go through `move_via_ui.py`
   (Hammerspoon clicks the output selector and picks the bus by name)
   or manual Option+Shift-set per bus. If a form works live, wire the
   map into `_execute_import` (set each stem's output to its folder's
   bus by id) and extract the remaining 16 buses (LD VOX BUS, SENT
   EFX, EFX BUS, PIANOS, SYNTHS 1/2, TRANSITIONS, VOX CHOPS, DUBS,
   HARMS, ADLIBS, BGV 1–3, SENT VFX, MIX BUS — no I/O-region record
   found for them yet). NOTE: ids come from the template file, so a
   session built from a *different* template would need its own map.
4. **Folder moves + outputs via Hammerspoon — BUILT Dec 2, 2026**
   (`hammerspoon_move.lua` + `move_via_ui.py`), after Josh asked for
   outside-the-box research: deep research found NO public source
   documents the signalpath_id format and no PTSL command lists
   signal paths, but SoundFlow's public script proves the menu
   technique — right-click a selected track's nameplate →
   "Move to..." → folder, and set outputs by name
   (`FolderName(Stereo)`) through the output selector. Pro Tools
   exposes Edit-window tracks as Accessibility groups (Keyboard
   Maestro forum proof), so Hammerspoon's `hs.axuielement` (free,
   raw AX API — the same layer SoundFlow uses, NOT Hammerspoon
   itself) can do it. Setup: `brew install --cask hammerspoon`,
   launch it, allow Accessibility, load the Lua file from
   `~/.hammerspoon/init.lua`. Workflow: import with the GUI/CLI
   (it writes `prep-move-plan-<stamp>.json` next to the report),
   then `python3 move_via_ui.py --diagnose` FIRST and paste the dump
   (the AX selectors are written from forum evidence — the dump is
   what tunes them), then `python3 move_via_ui.py --plan
   prep-move-plan-<stamp>.json`. Moves verify via PTSL
   `parent_folder_name`; outputs are visual-only (PTSL can't read
   them). Mix-group assignment is still manual.
5. **Track.color format**: RESOLVED Dec 2, 2026 — Pro Tools reports
   colors as hex `'#AARRGGBB'` (same format as the palette). The
   verification step now compares the read-back hex against the hex
   of the palette index that was set, not the color name (comparing
   hex to a name always mismatched). The default new-track color is
   `'#ff13355f'` (dark slate blue). **Color index is 1-based** (probe
   calibration Dec 2: sending 7 read back as palette[6], sending 8
   read back as palette[7]; 0 is rejected — "color_index should be
   either -1, -2 or be in the range [1;69]") — the script now sends
   `idx + 1`.
6. **Keyword map**: add real filename examples from the next project
   if the Taco Miel keywords misfire anywhere.

## Safety notes

- The script never deletes, moves, or renames files on disk, and
  never touches sends, plugins, or automation.
- It refuses to target parallels, verbs, auxes, or buses
  (`never_stem_targets` in `config.yaml`) even if a keyword matches.
- It aborts if any configured stem folder is missing from the open
  session — open the mix template first.
- If a PTSL call fails mid-run, the script stops and says so plainly;
  already-imported tracks will appear as duplicates on a re-run, so
  check the session before retrying.
