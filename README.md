# Pro Tools Stem Importer — Josh's mix template

Free, local, no-subscription stem importer for Pro Tools 2026.11.1 on Mac.
Scans a folder of stems, shows a preview of exactly what will be imported
and how, and only touches Pro Tools after you type `APPLY`. Then it imports
the stems as new tracks (Copy, session sample rate) and prints a
verification report naming any mismatch.

**Status: APPLY tested live Dec 3, 2026 (~2:00pm PT)** — the import path
works against Pro Tools 2026.11.1. The features added Dec 3 (below)
are verified headless only — Pro Tools is not installed on the
machine this was written on, so Josh live-tests them after pulling.
Run `probe_capabilities.py` first with the template open (see below).

## What the app does — and what it does NOT do

The app's core job is four things:

1. **Import stems** into the open Pro Tools session with Pro Tools' own
   Import Audio — Copy (never Add/link), converted to the session sample
   rate. See "Sample-rate conversion" below.
2. **Combine L/R pairs into one true stereo track** before import —
   including the case where the L and R files are each stereo files
   containing only one channel of information (audio on the left channel
   of "gtr L.wav", silence on its right, and vice versa for R). The
   script measures which channel carries signal on each side and merges
   those two channels. A side with different content on both channels is
   flagged, never guessed.
3. **Convert dual-mono stereo files to true mono tracks.** A stereo file
   whose left and right channels are identical (or near-identical) is
   imported as one mono channel instead of a stereo track with duplicate
   L/R. A stereo file with signal on only one channel is likewise reduced
   to mono.
4. **Sample-rate conversion** to the session rate (Pro Tools does it on
   import — see below).

Plus the extra features added Dec 3, 2026 (all optional, none change the
core job):

5. **Zip input** — pick a `.zip` of stems and it is extracted (stdlib
   `zipfile`) and scanned like a folder. `__MACOSX/` and hidden entries
   are skipped; archives over 2 GB or 500 entries are refused clearly.
6. **Level warnings in the preview** — clipped (peak ≥ 0.999), very
   quiet (peak < 0.01), and silent (peak < 0.0001) stems are flagged
   from the probe's peak measurements. Warnings only — they never block
   an import or change a decision. Thresholds are tunable in
   `config.yaml` (`level_warnings`).
7. **"Already in the session" check** (opt-in) — compares preview track
   names with the open session's tracks and warns about duplicates
   before import. Never auto-skips anything. The preview still works
   with no Pro Tools open.
8. **Undo last import** — reads the latest import report and deletes
   exactly the tracks it lists, only in the matching session.
9. **Remembered settings** — last stems folder, template name/group,
   and session location persist in `~/.goode_prep_settings.json`
   (home dir, NOT the git checkout, so pulls never touch it). The GUI
   prefills them on launch; the CLI keeps requiring an explicit path
   (or `--last`).
10. **New session from template** — create a fresh session from a
    named Pro Tools template (default "JG Mix Template", editable and
    remembered) and import the stems into it, on one engine
    connection. You name the new session. The app never assumes
    anything about the template's contents — see "Sharing the app".
11. **Progress bar on import** — APPLY runs in a background thread;
    the import goes in chunks of 5 files per `import_audio` call, the
    bar moves per file (prepare) and per chunk (import), and if a
    chunk fails the rest still run and the summary reports exactly
    which files imported and which did not.
12. **Template dropdown** — the app reads the Pro Tools session
    templates in `~/Documents/Pro Tools/Session Templates` and
    offers them as a dropdown, so the template name and group
    never have to be typed from memory. Picking one selects the
    template (its group shows in the dropdown label and is
    derived internally — there is no group field to fill);
    typing a custom name still works (factory templates live in
    the Pro Tools app bundle, not in that folder, so they are
    not listed). "Refresh" re-scans the folder. The CLI has
    `--list-templates` for the same list.
13. **Select after import** — after a successful import, exactly
    the new tracks are left selected in Pro Tools (via
    `select_tracks_by_name` with `SM_Replace`, the default), so
    one Stream Deck press runs the SoundFlow script on the fresh
    import. Best-effort: if the select step fails, the import
    still counts as succeeded and the summary warns instead of
    failing.
14. **Folder picker opens in Downloads** — the "Select stems
    folder" picker starts in `~/Downloads` (where stems usually
    land), falling back to the home directory if Downloads does
    not exist. The remembered last folder still prefills the
    path field and auto-previews as before.
15. **Auto-launch Pro Tools (new-session flow only)** — if Pro
    Tools is closed when a new session is requested, the app
    opens it (macOS `open -a "Pro Tools"`) and waits up to
    `protools.launch_timeout_seconds` (180s default, in
    `config.yaml`) for the scripting endpoint to answer, then
    runs the whole session setup itself — create from template,
    import, verify, select. The wait shows in the progress bar
    ("Opening Pro Tools…") and the CLI prints it. If Pro Tools
    cannot be launched, or never becomes ready in time, the run
    stops with a clear message and nothing is imported. Plain
    import into an open session never launches Pro Tools — it
    still fails fast with "could not connect" when Pro Tools is
    closed.

It does NOT classify, route, color, or move tracks — the SoundFlow script
(`Prep_Selected_Tracks__Classify_Move_Route_Color.js`) owns folder filing,
routing, and coloring after import. It does NOT do any audio analysis for
classification: the spectral analyzer was removed Dec 3, 2026 after it
mis-filed every low-confidence track as CYMBALS, and the old manual
librosa classifier went with it. Names are just names — every file is
imported as a track named after the file.

## Files

| File | What it is |
|---|---|
| `prep_session.py` | The script. Preview → confirm → import → verify. |
| `prep_gui.py` | The same flow in a window (tkinter, no new dependencies). See "GUI" below. |
| `setup.py` + `build_app.sh` | One-time packaging: builds the double-clickable `ProToolsSessionPrep.app` (Mac only). |
| `config.yaml` | The only configuration: filename cleanup + L/R pair mode (`stereo` / `two-mono`) + level-warning thresholds + the Pro Tools auto-launch timeout. No folder map anymore. |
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
python -m pip install py-ptsl==602.0.1 pyyaml
# No numpy needed anymore (spectral analysis was removed Dec 3, 2026).
# ffmpeg: the packaged .app bundles a static ffmpeg via imageio-ffmpeg
# (installed by build_app.sh) — no separate ffmpeg install needed.
# For the Terminal version, `brew install ffmpeg` works too; a system
# ffmpeg on PATH is preferred when one exists.
```

## GUI

```sh
~/venv/bin/python ~/Downloads/pro-tools-session-prep/prep_gui.py
```

1. Click "Choose stems folder…" and pick the folder of stems — or
   "Choose .zip…" and pick a zip of stems (extracted and scanned in
   one step). The last folder is remembered and prefilled on launch.
2. Preview table: file, track name, action, sample rate, notes.
   - `import stereo` — normal stereo file, L/R differ.
   - `import mono` — mono file.
   - `mono (L only)` / `mono (R only)` — stereo file with signal on
     one channel only; imported as one mono channel.
   - `mono (L/R identical, diff -48 dB)` — dual-mono stereo file;
     imported as one mono channel.
   - `L/R pair -> 1 stereo 'ac g'` — L and R files combined into one
     stereo track before import (the note says which channel of each
     file was used).
   - Red rows are problems: silent files, unreadable files, or pair
     sides with different content on both channels. Resolve them with
     "Skip selected" / "Import selected as-is" / "Skip all problems"
     before APPLY — the APPLY button stays disabled until they are.
   - Notes also carry level warnings (`CLIPPED`, `very quiet`,
     `silent`) and `ALREADY IN SESSION` marks (orange) from the
     "Check against open session" button — warnings only.
3. Optional: tick "Create a new session from a template, then import
   into it" and fill in the session name (prefilled from the folder
   name, editable), pick the template from the dropdown (or type a
   name by hand), and where to save it. "Refresh" re-scans the
   templates folder if you added one while the app is open. See
   "New session from template" below.
4. Click "APPLY — import into Pro Tools" and confirm. Nothing imports
   before APPLY. The import runs in the background with a progress
   bar; the window stays responsive. After the import, run the
   SoundFlow script on the imported tracks to file, route, and
   color them.
5. "Undo last import…" deletes exactly the tracks from the latest
   import report (only in the matching session).

## CLI

```sh
python3 prep_session.py /path/to/stems [--config config.yaml] [--dry-run]
python3 prep_session.py /path/to/stems.zip   # zips are extracted + scanned
python3 prep_session.py --last               # reuse the remembered folder
python3 prep_session.py /path/to/stems --check-session
python3 prep_session.py /path/to/stems --new-session "Song Name" \
    [--template "JG Mix Template"] [--template-group ""] \
    [--session-location ~/Sessions]
python3 prep_session.py --undo-last          # delete the last import's tracks
python3 prep_session.py --list-templates     # list the session templates found
```

Same preview as the GUI, printed to the terminal. Problem files are
resolved interactively (`[s]kip / [a]s-is / [q]uit`), then type `APPLY`
to import. `--dry-run` stops after the preview. The CLI never defaults
to the remembered folder — `--last` is the explicit opt-in.

## How L/R combining and dual-mono detection work

Each file is decoded once with ffmpeg (no numpy, no librosa) and measured
per channel:

- A channel is **silent** when its peak is below -50 dBFS (0.003). Real
  one-sided files have digital silence (exactly 0) on the empty side;
  -50 dBFS leaves ample room for dither/noise floor.
- Two channels are **identical** when RMS(L-R) / RMS(signal) < 0.02
  (-34 dB) AND peak|L-R| / peak < 0.05. Exact digital duplicates measure
  0.00; mp3-encoded duplicates measure small but non-zero, hence the
  tolerance — it is tight enough that genuinely different content (a real
  stereo image) measures far above it.
- A pair side with different content on both channels is **flagged** as a
  problem and never combined — the preview asks whether to skip the pair
  or import both files as-is.

Combined pairs are merged with ffmpeg (`pan` to pull the active channel
from each side, `amerge` into stereo, 24-bit PCM at the L file's sample
rate) and the result is verified to be 2 channels before import. Mono
extracts are verified to be 1 channel. If ffmpeg fails, the run stops —
it never silently imports the two files as separate tracks instead.

## Sample-rate conversion — how it actually works

The app does NOT resample anything itself. The import call is
`engine.import_audio(files, audio_operations=ConvertAudio)` — Pro Tools'
own Import Audio with Copy + convert to the session's sample rate/format,
the same choice as "Convert" in File > Import > Audio. Evidence (from
py-ptsl 602.0.1 source and the SoundFlow forum): AddAudio links the file
and plays it at the wrong speed when the sample rate differs, while
ConvertAudio (or Default) converts via Pro Tools' "Processing Audio" step;
the Pro Tools Reference Guide likewise says files at a different sample
rate must be converted or they play back at the wrong speed/pitch.
AddAudio is NEVER used here (Josh requires Copy, not link).

How Josh can confirm it live: after a run, the verification report lists
every imported file with the sample rate of its copy in the session's
Audio Files folder, checked against the session rate (read live from Pro
Tools). Or run the probe first:
`probe_capabilities.py --import-test <a 44.1k file>` into a 48k session —
it imports one file with ConvertAudio and reads the copy's sample rate
back. If Pro Tools shows a dialog (e.g. sample rate mismatch), py-ptsl
sets no gRPC deadline and the call can hang — run with
`timeout 300 python3 prep_session.py ...`.

## After import — the SoundFlow script

After a successful import the new tracks are left selected in Pro
Tools (see feature 13 above) — one Stream Deck press runs the
SoundFlow script on them.

The SoundFlow script `Prep_Selected_Tracks__Classify_Move_Route_Color.js`
(in the session-prep-automation goal files) runs on the imported tracks:

- Clear name matches move into their folder, get routed to the folder's
  bus, and colored.
- Low-confidence vocal guesses (REC takes, `Hk`, bus bounces) are moved
  into the BGV BUS folder (staging above the folder was removed Dec 3,
  2026 after it failed 9/9 live).
- All other low-confidence guesses (ties, unmatched names) stay at the
  top of the session untouched: no move, no route, no color.
- Demo / rough / reference tracks have their audio moved onto the REF
  track (the empty demo track is left for a by-hand delete).
- Mix-group assignment stays manual (Lead Vox / BGVs) — neither PTSL
  nor SoundFlow has a command for it.

## Verification report

After import, the script prints (and saves to `prep-report-<stamp>.txt`
next to the script) one line per imported track: the action taken, and
the SRC verdict for its copy in the session's Audio Files folder —
`SRC OK (44k -> 48k)`, `MISMATCH` (copy rate ≠ session rate — check the
file), or `not verified` (copy not found / session rate unreadable).
A mismatch is reported, never fixed silently. Files that did not
import (a failed chunk) get a `FAILED` line instead, and the report's
`failed` list names them — the summary says how many imported and how
many did not. The report also records the tracks' actual names in Pro
Tools (it renames on collision, e.g. "KICK" -> "KICK 01"), which is
what "Undo last import" deletes. The report's `selected_tracks` list
names the tracks left selected after the import (and
`selection_warning` records it if the select step failed).

## New session from template

Tick the box in the GUI (or pass `--new-session "Song Name"` on the
CLI) and the app creates a fresh session from a Pro Tools template
before importing — one engine connection for the whole run:

- **Session name** — you type it (prefilled from the stems folder
  name). Illegal characters (`/ \ : * ? " < > |`) are replaced with `-`.
- **Template** — pick it from the dropdown (default "JG Mix Template",
  editable, remembered) or type a name by hand. The dropdown reads
  the `.ptxt` files in `~/Documents/Pro Tools/Session Templates` —
  that is the only place it looks, so factory templates shipped
  with Pro Tools (which live inside the app bundle) are not listed
  and have to be typed by hand. `PREP_TEMPLATES_DIR` overrides the
  folder (used for testing). The CLI lists the same templates with
  `--list-templates`.
- **Template group** — the folder the template sits in under Session
  Templates in Pro Tools (Dashboard > Session Templates). Blank means
  a top-level template. There is no group field in the GUI (removed
  Dec 3, 2026): the group is derived from the dropdown pick — each
  entry shows its group in the label ("Name  (Group)") — or looked
  up from the scanned list for a typed name, with the remembered
  group kept silently in the settings file as a fallback. The API
  call still needs the group, so it is passed along — just never
  typed. If Pro Tools cannot find the template, the run stops before
  importing anything and tells you to check the template (pick it
  from the dropdown, or check Dashboard > Session Templates).
- **Save in** — where the new `.ptx` goes (remembered).

The template defines the new session's sample rate, format, and I/O —
the app does not set them (it only passes the template's name and
group to Pro Tools). The SRC check after import reports the actual
session rate, so a template at a different rate than the stems still
shows up as `SRC OK (44k -> 48k)` per track. The first time the app
connects, Pro Tools asks you to authorize it — allow
'GoodePrep / prep_session.py'.

**Pro Tools closed?** The new-session flow opens it for you: if the
app cannot reach Pro Tools when a new session is requested, it
launches Pro Tools (`open -a "Pro Tools"`) and waits up to
`protools.launch_timeout_seconds` (180s default, `config.yaml`) for
the scripting endpoint to answer, then creates the session and
imports — the whole setup, no manual steps. A cold launch with
plugins can take a couple of minutes; the progress bar shows
"Opening Pro Tools…" while it waits. If Pro Tools cannot be
launched (not installed) or never becomes ready in time, the run
stops with a clear message and nothing is imported. Plain import
into an open session does not launch Pro Tools — it still fails
fast with "could not connect" when Pro Tools is closed.

One thing the app cannot do: if a session is already open with
unsaved changes, Pro Tools may prompt about saving it when the new
session is created — the app cannot dismiss dialogs, so answer that
prompt by hand (or save/close the old session first) and the run
continues.

## Undo last import

"Undo last import…" (GUI) or `prep_session.py --undo-last` (CLI)
reads the newest `prep-report-*.txt` next to the script, shows its
session, timestamp, and track list, and asks for confirmation
(`UNDO` on the CLI). It then deletes exactly those tracks — only
exact name matches, only in the currently open session. If the open
session's name does not match the report's session, it refuses and
tells you to open the right session first. It reports which tracks
were deleted, which were already gone, and which are still present
(delete those by hand). It never deletes anything not listed in that
report.

## Sharing the app (template-agnostic by design)

The Python app never assumes anything about the template's contents:
no folder names, bus names, colors, or track names are hardcoded or
read from the template anywhere in `prep_session.py` / `prep_gui.py`.
It only needs the template's NAME to create a session from it, so:

- Josh can rename or restructure his template freely — he just
  updates the remembered template name (the Template field in the
  GUI, or `--template` on the CLI) if he renames it.
- Anyone else can use the app with their own template: pick it in
  the GUI's Template dropdown (the group is derived from the pick),
  type its name, or pass `--template "Their Template"
  --template-group "Group"` on the CLI. No code changes, no config
  file edits.
- The SoundFlow script is the only part that knows Josh's template
  layout (folders, buses, colors) — that stays separate, in the
  SoundFlow scripts, not in this app.

## Remembered settings

`~/.goode_prep_settings.json` (home directory, NOT the git checkout):

```json
{
  "last_stems_folder": "/path/to/last/stems",
  "last_session_location": "/path/to/sessions",
  "template_name": "JG Mix Template",
  "template_group": ""
}
```

The GUI prefills the template name (and the last stems folder,
auto-previewing it if it still exists) on launch; the group is
derived from the template pick and kept silently in the file, never
shown as a field. The CLI only uses them with `--last` or
`--new-session` — it never silently defaults to the remembered
folder.

## Build the .app (Mac only)

```sh
./build_app.sh
# → dist/ProToolsSessionPrep.app — drag to /Applications, double-click.
```

Requires Homebrew python@3.12 + python-tk@3.12 (setup-python's Python
must NOT be used — Dec 2, 2026: its Tcl/Tk never got bundled and the
shipped .app died on launch with "Can't find a usable init.tcl").
The build fails loudly if init.tcl is not bundled. GitHub Actions
builds the same .app on push to main (see
`.github/workflows/build-macos.yml`); the .dmg is downloaded from the
Actions tab.

## Probe first (live, one-time)

```sh
python3 probe_capabilities.py            # connect, palette, track list
python3 probe_capabilities.py --import-test path/to/a44kfile.wav
# --import-test imports one file with ConvertAudio and reads the copy's
# sample rate back — the live proof that SRC works in your session.
```

`probe_capabilities.py` is the only script that talks to Pro Tools
without importing anything (except `--import-test`, which imports one
file). It creates a throwaway track, checks what PTSL can do, and
deletes the track again.

## Safety rules (Josh's, Dec 2–3, 2026)

- Preview-first, always. Nothing imports until APPLY.
- Never guess: a file the script cannot place (silent, unreadable,
  ambiguous pair side) is flagged and left to Josh — never auto-filed.
- Copy, never Add/link. Stems must live in the session folder.
- The SoundFlow script owns folder filing, routing, and coloring.
  This app owns only import, L/R combining, dual-mono → mono, and SRC.
- Mix groups stay manual.
