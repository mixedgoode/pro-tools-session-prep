# Pro Tools Stem Importer — Josh's mix template

Free, local, no-subscription stem importer for Pro Tools 2026.11.1 on Mac.
Scans a folder of stems, shows a preview of exactly what will be imported
and how, and only touches Pro Tools after you type `APPLY`. Then it imports
the stems as new tracks (Copy, session sample rate) and prints a
verification report naming any mismatch.

**Status: refactored Dec 3, 2026. NOT tested live** — Pro Tools is not
installed on the machine this was written on. Run `probe_capabilities.py`
first with the template open (see below).

## What the app does — and what it does NOT do

The app does exactly four things:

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
| `config.yaml` | The only configuration: filename cleanup + L/R pair mode (`stereo` / `two-mono`). No folder map anymore. |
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

1. Click "Choose stems folder…" and pick the folder of stems.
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
3. Click "APPLY — import into Pro Tools" and confirm. Nothing imports
   before APPLY. After the import, run the SoundFlow script on the
   imported tracks to file, route, and color them.

## CLI

```sh
python3 prep_session.py /path/to/stems [--config config.yaml] [--dry-run]
```

Same preview as the GUI, printed to the terminal. Problem files are
resolved interactively (`[s]kip / [a]s-is / [q]uit`), then type `APPLY`
to import. `--dry-run` stops after the preview.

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

The SoundFlow script `Prep_Selected_Tracks__Classify_Move_Route_Color.js`
(in the session-prep-automation goal files) runs on the imported tracks:

- Clear name matches move into their folder, get routed to the folder's
  bus, and colored.
- Low-confidence vocal guesses (REC takes, `Hk`, bus bounces) are staged
  immediately **above** the BGV BUS folder track — not inside it — for
  Josh to file by hand.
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
A mismatch is reported, never fixed silently.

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
