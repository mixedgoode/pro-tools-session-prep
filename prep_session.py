#!/usr/bin/env python3
"""
prep_session.py — Pro Tools session prep for Josh's mix template.

Core job (unchanged since Dec 3, 2026):

  1. IMPORT stems into the open Pro Tools session with Pro Tools'
     own Import Audio — Copy (never Add/link), converted to the
     session sample rate (see "Sample-rate conversion" below).
  2. COMBINE L/R pairs into one true stereo track before import.
     Each side file is a stereo file carrying only one channel of
     information, so the script first detects WHICH channel carries
     signal on each side and merges those two channels. If a side
     has different content on both channels, the pair is flagged
     and never guessed.
  3. CONVERT dual-mono stereo files to true mono tracks. A stereo
     file whose left and right channels are identical (or
     near-identical) is imported as one mono channel instead of a
     stereo track with the same audio on both sides. A stereo file
     with signal on only one channel is likewise reduced to mono.
  4. SAMPLE-RATE CONVERSION to the session rate (see below).

Plus, added Dec 3, 2026 (all optional, none change the core job):

  5. ZIP INPUT — a .zip of stems is extracted (stdlib zipfile) and
     scanned like a folder, so WeTransfer/Dropbox/Drive deliveries
     skip the manual unzip step.
  6. LEVEL WARNINGS in the preview — clipped / very quiet / silent
     stems are flagged from the probe's peak measurements (warnings
     only, never blocking, thresholds in config.yaml).
  7. ALREADY-IN-SESSION check (opt-in) — compares preview track
     names with the open session's tracks and warns about
     duplicates before import. Never auto-skips anything.
  8. UNDO LAST IMPORT — reads the latest import report and deletes
     exactly the tracks it lists, only in the matching session.
  9. REMEMBERED SETTINGS — last stems folder, template name/group,
     and session location persist in ~/.goode_prep_settings.json.
 10. NEW SESSION FROM TEMPLATE — create a fresh session from a
     named Pro Tools template (default "JG Mix Template") and
     import the stems into it, on one engine connection. The app
     never assumes anything about the template's contents — it only
     needs the template's NAME, so any user can point it at their
     own template and Josh can restructure his without breaking
     the app.
 11. PROGRESS CALLBACK on execute() — import runs in chunks of 5
     files per import_audio call, reporting progress per file
     (prepare) and per chunk (import), with partial-success
     reporting if a chunk fails.
 12. TEMPLATE DROPDOWN — the app reads the Pro Tools session
     templates in ~/Documents/Pro Tools/Session Templates and
     offers them as a dropdown, so the template name/group never
     has to be typed from memory. Manual entry still works for
     templates the scan cannot see (factory templates live in
     the Pro Tools app bundle, not in that folder).
 13. SELECT AFTER IMPORT — after a successful import, exactly
     the new tracks are left selected in Pro Tools
     (select_tracks_by_name with SM_Replace, the default), so
     one Stream Deck press runs the SoundFlow script on the
     fresh import. Best-effort: if the select step fails, the
     import still counts as succeeded and the summary warns
     instead of failing.
 14. AUTO-LAUNCH PRO TOOLS (new-session flow only) — if Pro
     Tools is closed when a new session is requested, the app
     opens it (macOS `open -a "Pro Tools"`) and waits up to
     protools.launch_timeout_seconds (180s default, config.yaml)
     for the scripting endpoint to answer, then runs the whole
     session setup itself. Plain import into an open session
     still fails fast when Pro Tools is closed — there is no
     session to open there.

It does NOT classify, route, color, or move tracks — the SoundFlow
script owns folder filing, routing, and coloring now. It does NOT
do any audio analysis for classification (no spectral analysis, no
librosa): names are just names, and every file is imported as a
track named after the file. The preview shows only import
decisions — file, track name, action, sample rate, problems — and
NOTHING is imported until you type APPLY.

Sample-rate conversion — how it actually works
----------------------------------------------
The app does NOT resample anything itself. The import call is
``engine.import_audio(files, audio_operations=ConvertAudio)`` —
Pro Tools' own Import Audio function with Copy + convert to the
session's sample rate/format, the same choice as "Convert" in
File > Import > Audio. Evidence (from py-ptsl 602.0.1 source and
the SoundFlow forum): AddAudio links the file and plays it at the
wrong speed when the sample rate differs, while ConvertAudio (or
Default) converts via Pro Tools' "Processing Audio" step; the Pro
Tools Reference Guide likewise says files at a different sample
rate must be converted or they play back at the wrong speed/pitch.
AddAudio is NEVER used here (Josh requires Copy, not link).

How Josh can confirm it live: after a run, the verification report
lists every imported file with the sample rate of its copy in the
session's Audio Files folder, checked against the session rate
(read live from Pro Tools). Or run the probe first:
``probe_capabilities.py --import-test <a 44.1k file>`` into a 48k
session — it imports one file with ConvertAudio and reads the
copy's sample rate back. If Pro Tools shows a dialog (e.g. sample
rate mismatch), py-ptsl sets no gRPC deadline and the call can
hang — run with ``timeout 300 python3 prep_session.py ...``.

Channel detection — how it works (thresholds)
---------------------------------------------
Each file is decoded once with ffmpeg (no numpy, no librosa) and
measured per channel:
  * A channel is SILENT when its peak is below -50 dBFS (0.003).
    Real one-sided files have digital silence (exactly 0) on the
    empty side; -50 dBFS leaves ample room for dither/noise floor.
  * Two channels are IDENTICAL when RMS(L-R) / RMS(signal) < 0.02
    (-34 dB) AND peak|L-R| / peak < 0.05. Exact digital duplicates
    measure 0.00; mp3-encoded duplicates measure small but non-zero,
    hence the tolerance — it is tight enough that genuinely
    different content (a real stereo image) measures far above it.
  * A pair side with different content on both channels is flagged
    as a problem and never combined — the preview asks whether to
    skip the pair or import both files as-is.

USAGE
  python3 prep_session.py /path/to/stems [--config config.yaml]
                                        [--dry-run]
  python3 prep_session.py /path/to/stems.zip   # zips are extracted + scanned
  python3 prep_session.py --last               # reuse the remembered folder
  python3 prep_session.py /path/to/stems --check-session
  python3 prep_session.py /path/to/stems --new-session "Song Name" \
      [--template "JG Mix Template"] [--template-group ""] \
      [--session-location ~/Sessions]
  python3 prep_session.py --undo-last          # delete the last import's tracks
  python3 prep_session.py --list-templates     # list the session templates found
  * Preview first, always. Type APPLY at the prompt to execute.
  * --dry-run stops after the preview (no Pro Tools connection).

REQUIREMENTS
  pip install py-ptsl==602.0.1 pyyaml
  ffmpeg for channel analysis + L/R combining: system ffmpeg
  (brew install ffmpeg), or pip install imageio-ffmpeg — its static
  binary is bundled in the packaged .app, so the app needs no
  separate ffmpeg install. Without any ffmpeg the preview still
  lists the files, but channel checks are skipped and everything
  imports as-is (with a clear warning).
  Pro Tools 2022.12+ Studio/Ultimate with scripting enabled, session open.
"""

from __future__ import annotations

import argparse
import datetime
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeoutError
from contextlib import contextmanager
import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

import yaml

SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG = SCRIPT_DIR / "config.yaml"

AUDIO_EXTS = {".wav", ".aif", ".aiff", ".mp3"}

# Channel-analysis thresholds (see module docstring).
SILENT_PEAK = 0.003        # ~-50 dBFS: below this a channel is silent
DUAL_MONO_RATIO = 0.02     # RMS(L-R)/RMS(signal) below this -> identical
DUAL_MONO_PEAK_RATIO = 0.05  # peak|L-R|/peak below this -> identical

# Zip input guards (feature 5): refuse clearly above these caps
# instead of unpacking an unbounded archive into /tmp.
ZIP_MAX_BYTES = 2 * 1024 ** 3   # 2 GB total uncompressed
ZIP_MAX_FILES = 500             # entries (audio or not)

# Import chunking (feature 11): files per import_audio call, so the
# progress bar moves and one bad chunk does not kill the whole run.
IMPORT_CHUNK_SIZE = 5

# Remembered settings (feature 9): kept in the user's home dir, NOT
# inside the git checkout, so `git pull` never touches it.
SETTINGS_FILE = Path.home() / ".goode_prep_settings.json"
DEFAULT_SETTINGS = {
    "last_stems_folder": "",
    "last_session_location": "",
    "template_name": "JG Mix Template",
    "template_group": "",
}

# ---------------------------------------------------------------------------
# Config loading
# ---------------------------------------------------------------------------

def load_yaml(path: Path) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


class PrepConfig:
    """Holds pair mode + filename cleanup + level-warning thresholds.
    Nothing else is configured: the app no longer classifies, routes,
    or colors anything."""

    def __init__(self, raw: dict):
        self.raw = raw
        pair_cfg = raw.get("pair_detection", {})
        self.pair_mode = pair_cfg.get("mode", "stereo")
        if self.pair_mode not in ("stereo", "two-mono"):
            raise ValueError(
                f"pair_detection.mode must be 'stereo' or 'two-mono', "
                f"got {self.pair_mode!r}")
        # ffmpeg command for channel analysis + combining (mode "stereo").
        self.ffmpeg_path = pair_cfg.get("ffmpeg_path", "ffmpeg")
        cleanup = raw.get("filename_cleanup", {})
        self.strip_leading = cleanup.get("strip_leading_prefix", "_ ")
        self.strip_trailing = cleanup.get("strip_trailing", "_")
        # Level-warning thresholds (feature 6): peak amplitudes
        # (linear 0..1) at which a stem is flagged in the preview.
        # Warnings only — they never block an import or change a
        # decision. Defaults match the values documented in the
        # module docstring; tune them in config.yaml.
        level_cfg = raw.get("level_warnings", {})
        self.level_clipped = float(level_cfg.get("clipped_peak", 0.999))
        self.level_quiet = float(level_cfg.get("quiet_peak", 0.01))
        self.level_silent = float(level_cfg.get("silent_peak", 0.0001))
        # Auto-launch (feature 14): when creating a new session
        # and Pro Tools is not reachable, the app launches it and
        # waits up to this many seconds for the scripting endpoint
        # to answer. Cold launch with plugins can be slow — 180s
        # default. Only the new-session flow launches Pro Tools;
        # plain import still fails fast when it is closed.
        protools_cfg = raw.get("protools", {})
        try:
            timeout = int(protools_cfg.get("launch_timeout_seconds",
                                           180))
        except (TypeError, ValueError) as exc:
            raise ValueError(
                "protools.launch_timeout_seconds must be a number "
                "of seconds, got "
                f"{protools_cfg.get('launch_timeout_seconds')!r}") \
                from exc
        if timeout < 1:
            raise ValueError(
                "protools.launch_timeout_seconds must be at least "
                f"1, got {timeout}")
        self.protools_launch_timeout = timeout


# ---------------------------------------------------------------------------
# Remembered settings (feature 9)
# ---------------------------------------------------------------------------

def load_settings(path: Path | None = None) -> dict:
    """Read the remembered-settings JSON (home dir, not the repo).
    Missing / corrupt file -> defaults; a corrupt file is never
    fatal, it just means nothing is remembered yet."""
    target = path or SETTINGS_FILE
    settings = dict(DEFAULT_SETTINGS)
    try:
        with open(target, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
        if isinstance(raw, dict):
            for key in DEFAULT_SETTINGS:
                if key in raw and isinstance(raw[key], str):
                    settings[key] = raw[key]
    except (OSError, ValueError):
        pass
    return settings


def save_settings(settings: dict,
                  path: Path | None = None) -> Path | None:
    """Write settings atomically (temp file + rename) so a crash
    mid-write cannot corrupt the file. Returns the path written,
    or None on failure (never raises — a lost preference is not
    worth crashing an import over)."""
    target = path or SETTINGS_FILE
    try:
        tmp = target.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(settings, fh, indent=2)
            fh.write("\n")
        os.replace(tmp, target)
        return target
    except OSError as exc:
        print(f"WARNING: could not save settings to {target}: {exc}")
        return None


def update_settings(path: Path | None = None, **kwargs) -> dict:
    """Load settings, update the given keys, save, return the result."""
    settings = load_settings(path)
    for key, value in kwargs.items():
        if key in DEFAULT_SETTINGS:
            settings[key] = value
    save_settings(settings, path)
    return settings


# ---------------------------------------------------------------------------
# Session templates (feature 12)
# ---------------------------------------------------------------------------

# Pro Tools user templates are .ptxt files in ~/Documents/
# Pro Tools/Session Templates. The template_group PTSL wants is the
# folder the template sits in under that root ("" for a top-level
# template). Factory templates ship inside the Pro Tools app
# bundle, so the scan never sees them — manual entry still works
# for those.
DEFAULT_TEMPLATES_DIR = (Path.home() / "Documents" / "Pro Tools"
                         / "Session Templates")
TEMPLATES_DIR_ENV = "PREP_TEMPLATES_DIR"


def default_templates_dir() -> Path:
    """Templates dir: PREP_TEMPLATES_DIR wins when set (also how
    the feature is tested headless with a fake folder), else the
    Pro Tools default."""
    override = os.environ.get(TEMPLATES_DIR_ENV)
    return Path(override).expanduser() if override \
        else DEFAULT_TEMPLATES_DIR


def scan_session_templates(templates_dir: Path | None = None
                           ) -> list[tuple[str, str]]:
    """(group, name) for every .ptxt template under the templates
    dir, sorted. group is the parent folder's path relative to the
    templates root ("" for top-level templates); name is the file
    stem — the name Pro Tools shows in Dashboard > Session
    Templates. Hidden files/folders are skipped, *.ptxt matches
    case-insensitively. A missing dir returns [] — never raises,
    so the GUI just falls back to manual entry."""
    root = Path(templates_dir) if templates_dir is not None \
        else default_templates_dir()
    if not root.is_dir():
        return []
    found: dict[tuple[str, str], None] = {}
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(root)
        if any(part.startswith(".") for part in rel.parts):
            continue
        if path.suffix.lower() != ".ptxt":
            continue
        group = str(rel.parent) if str(rel.parent) != "." else ""
        found[(group, path.stem)] = None
    return sorted(found, key=lambda pair: (pair[0].lower(),
                                           pair[1].lower()))


def template_label(group: str, name: str) -> str:
    """Display label for a template in the dropdown: the name
    alone for a top-level template, "Name  (Group)" otherwise."""
    return f"{name}  ({group})" if group else name


# ---------------------------------------------------------------------------
# Filename handling
# ---------------------------------------------------------------------------

def normalize(text: str) -> str:
    """Lowercase, separators -> single spaces. For matching, not display."""
    text = text.lower()
    text = re.sub(r"[._\-/\\]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def clean_track_name(stem: str, cfg: PrepConfig) -> str:
    """Turn a raw filename stem into a tidy Pro Tools track name.

    Strips the "_ " prefix every stem arrives with, plus a trailing "_"
    (e.g. "taco miel demo_" -> "taco miel demo"). Keeps the rest as-is.
    """
    name = stem.strip()
    # Strip any leading run of "_" / spaces (covers "_ ", "_", "__ ").
    name = re.sub(r"^[_\s]+", "", name)
    if cfg.strip_trailing:
        name = re.sub(r"[_\s]+$", "", name)
    return name or stem


def tokens(normalized: str) -> list[str]:
    return normalized.split(" ") if normalized else []


def safe_filename(name: str) -> str:
    """A filesystem-safe .wav name for a generated file (mono extract
    or combined pair), derived from the track name."""
    out = re.sub(r"[^A-Za-z0-9 _.\-]+", "_", name).strip().rstrip(".")
    return (out or "stem") + ".wav"


# ---------------------------------------------------------------------------
# Import items — one per stem file. No classification: every file is
# imported as a track named after the file; the preview only decides
# HOW (stereo / mono / combined pair) and flags problems.
# ---------------------------------------------------------------------------

class ImportItem:
    def __init__(self, path: Path):
        self.path = path
        self.parent_dir = path.parent.name
        # Path relative to the scanned stems folder ("" until scan
        # sets it) — shown in the preview so files from subfolders
        # are distinguishable.
        self.rel_path: str = ""
        self.stem = path.stem
        self.track_name = ""          # filled by caller
        self.norm = normalize(self.stem)
        # Audio probe results (filled by analyze_items).
        self.channels: int | None = None
        self.sample_rate: int | None = None
        self.ch_peak: list[float] = []   # per-channel peak (0..1)
        self.ch_rms: list[float] = []    # per-channel RMS
        self.diff_ratio: float | None = None   # stereo: RMS(L-R)/RMS(sig)
        self.diff_peak_ratio: float | None = None
        # L/R pair bookkeeping (set by detect_pairs).
        self.pair_with: str | None = None
        self.pair_side: str | None = None   # "l" or "r"
        self.pair_base: str | None = None   # normalized base name
        # Which channel of THIS file carries the pair side's signal
        # (0 or 1; None when the pair is flagged). Set by decide_pairs.
        self.side_channel: int | None = None
        # Which channel to extract when this file becomes mono
        # (None when it stays stereo).
        self.mono_channel: int | None = None
        # Import-time fields. import_path defaults to the stem file;
        # for a combined pair or a mono extract it is the generated WAV.
        self.import_path: Path | None = None
        # (L filename, R filename) when this track was combined.
        self.combined_from: tuple[str, str] | None = None
        # What the preview shows for this file, e.g. "import stereo",
        # "mono (L/R identical, diff -48 dB)", "L/R pair -> 1 stereo".
        self.action: str = ""
        # 'ok' | 'problem' | 'skipped' | 'combined' (R side of a pair).
        self.status: str = "ok"
        self.reason: str = ""
        # Non-empty when the user must decide (skip / import as-is).
        self.problem: str | None = None
        # Level warning (feature 6): "clipped" / "very quiet" /
        # "silent" note from the probe's peak, or None. Warning only.
        self.level_warning: str | None = None
        # Already-in-session check (feature 7): True when a track
        # with this (normalized) name already exists in the open
        # session. Warning only — never auto-skips.
        self.in_session: bool = False
        # Actual track name in Pro Tools after import (may differ
        # from track_name if Pro Tools renamed on collision) — set
        # by _import_into_engine, used by the report + undo.
        self.imported_track_name: str | None = None


def detect_pairs(items: list[ImportItem]) -> None:
    """Detect L/R pairs (e.g. 'ac g L' / 'ac g R') sharing a base name
    in the same folder. How a pair is treated depends on
    pair_detection.mode in config.yaml: 'stereo' (decided Dec 2) means
    the pair is combined into one true stereo WAV with ffmpeg before
    import (see combine_stereo_pair); 'two-mono' keeps them as two
    tracks. Either way PTSL imports the files — it cannot combine
    two files into one stereo track on import."""
    by_base: dict[tuple[str, str], list[ImportItem]] = {}
    for r in items:
        toks = tokens(r.norm)
        if toks and toks[-1] in ("l", "r"):
            base = " ".join(toks[:-1])
            # Same folder means the same parent PATH, not just the
            # same folder name — two subfolders can share a name.
            by_base.setdefault((str(r.path.parent), base), []).append(r)
    for (parent_path, base), group in by_base.items():
        sides = {tokens(r.norm)[-1]: r for r in group}
        if "l" in sides and "r" in sides:
            # pair_with is the partner's full path — basenames alone
            # are not unique once subfolders are scanned.
            sides["l"].pair_with = str(sides["r"].path)
            sides["r"].pair_with = str(sides["l"].path)
            sides["l"].pair_side = "l"
            sides["r"].pair_side = "r"
            sides["l"].pair_base = base
            sides["r"].pair_base = base


# ---------------------------------------------------------------------------
# ffmpeg: finding it, probing audio, combining pairs, extracting mono
# ---------------------------------------------------------------------------

def resolve_ffmpeg(ffmpeg_cmd: str = "ffmpeg") -> tuple[str | None, str]:
    """Find an ffmpeg binary.

    Order:
    1. An explicit ffmpeg_path set in config.yaml — respected as-is
       (only used if the binary actually exists).
    2. System ffmpeg on PATH (e.g. `brew install ffmpeg`).
    3. The static binary bundled with the `imageio-ffmpeg` pip
       package — installed with the app, so the packaged .app works
       with no separate ffmpeg install.
    Returns (path, source) where source is "custom", "system",
    "imageio-ffmpeg", or "missing" (path None). No network, no
    download — imageio-ffmpeg ships the binary inside its wheel.
    (Do NOT hardcode a static-binary download URL: the commonly
    cited evermeet.cx one returns 410 Gone.)
    """
    if ffmpeg_cmd != "ffmpeg":
        found = shutil.which(ffmpeg_cmd)
        return (found, "custom") if found else (None, "missing")
    found = shutil.which("ffmpeg")
    if found:
        return (found, "system")
    try:
        import imageio_ffmpeg
        bundled = imageio_ffmpeg.get_ffmpeg_exe()
        if bundled and os.path.isfile(bundled) \
                and os.access(bundled, os.X_OK):
            return (bundled, "imageio-ffmpeg")
    except Exception:
        pass
    return (None, "missing")


def ffmpeg_available(ffmpeg_cmd: str = "ffmpeg") -> bool:
    return resolve_ffmpeg(ffmpeg_cmd)[0] is not None


_LAYOUT_CHANNELS = {
    "mono": 1, "stereo": 2, "2.1": 3, "3.0": 3, "3.1": 4,
    "4.0": 4, "4.1": 5, "5.0": 5, "5.1": 6, "6.0": 6,
    "6.1": 7, "7.0": 7, "7.1": 8, "7.1.2": 10,
}


def _probe_stream_info(path: Path, ffmpeg_cmd: str
                       ) -> tuple[int | None, int | None]:
    """(channels, sample_rate) from `ffmpeg -i` stderr. Returns
    (None, None) when ffmpeg cannot read the file at all."""
    proc = subprocess.run(
        [ffmpeg_cmd, "-hide_banner", "-i", str(path)],
        capture_output=True, text=True, timeout=60)
    err = proc.stderr or ""
    sr_m = re.search(r"(\d+)\s*Hz", err)
    sr = int(sr_m.group(1)) if sr_m else None
    ch: int | None = None
    ch_m = re.search(r"(\d+)\s*channels", err)
    if ch_m:
        ch = int(ch_m.group(1))
    else:
        layout_m = re.search(
            r"\d+\s*Hz,\s*([A-Za-z0-9.]+)\s*,", err)
        if layout_m:
            ch = _LAYOUT_CHANNELS.get(layout_m.group(1).lower())
    return ch, sr


def _db_to_linear(db: float) -> float:
    """dBFS value from ffmpeg astats -> linear amplitude (0..1)."""
    if db == float("-inf"):
        return 0.0
    return 10 ** (db / 20.0)


def _parse_astats(stderr: str) -> list[dict]:
    """Parse ffmpeg astats summaries from stderr into one dict per
    astats instance (in filter order): {"channels": {n: {"peak":
    float, "rms": float}}, "overall": {"peak": float, "rms": float}}
    with linear (0..1) values. Returns [] when nothing parsed."""
    instances: dict[int, dict] = {}
    cur: dict | None = None
    for line in stderr.splitlines():
        m = re.match(r"\[Parsed_astats_(\d+) @ [^\]]+\] (.*)$", line)
        if not m:
            continue
        idx = int(m.group(1))
        rest = m.group(2).strip()
        inst = instances.setdefault(idx, {"channels": {}, "overall": {}})
        if rest.startswith("Channel:"):
            try:
                n = int(rest.split(":", 1)[1].strip())
            except ValueError:
                cur = None
                continue
            cur = inst["channels"].setdefault(n, {})
            continue
        if rest == "Overall":
            cur = inst["overall"]
            continue
        m2 = re.match(r"(Peak level dB|RMS level dB):\s*"
                      r"(-inf|[-+0-9.eE]+)$", rest)
        if not m2 or cur is None:
            continue
        try:
            value = _db_to_linear(float(m2.group(2)))
        except ValueError:
            continue
        cur["peak" if m2.group(1).startswith("Peak") else "rms"] = value
    return [instances[i] for i in sorted(instances)]


def probe_audio(path: Path, ffmpeg_cmd: str) -> dict | None:
    """Measure a file's channels: per-channel peak/RMS and, for
    stereo, how different the two channels are.

    Uses ffmpeg's astats filter (C code) instead of decoding to
    floats and looping over every sample in Python — the old loop
    took ~6s per 3-minute file, so a folder of stems froze the GUI
    for minutes while the preview ran. astats measures the same
    quantities (peak and RMS per channel, plus the L-R difference
    and the (L+R)/2 signal for the dual-mono check) in a single
    ffmpeg run. Returns None when the file cannot be read."""
    channels, sr = _probe_stream_info(path, ffmpeg_cmd)
    if channels is None or sr is None:
        return None
    if channels == 2:
        filt = ("[0:a]astats=metadata=0:reset=0[st];"
                "[0:a]pan=mono|c0=c0-c1[diff];"
                "[diff]astats=metadata=0:reset=0[df];"
                "[0:a]pan=mono|c0=0.5*c0+0.5*c1[sig];"
                "[sig]astats=metadata=0:reset=0[sg]")
        maps = ["[st]", "[df]", "[sg]"]
    else:
        filt = "[0:a]astats=metadata=0:reset=0[st]"
        maps = ["[st]"]
    cmd = [ffmpeg_cmd, "-v", "info", "-i", str(path),
           "-filter_complex", filt]
    for m in maps:
        cmd += ["-map", m]
    cmd += ["-f", "null", "-"]
    try:
        proc = subprocess.run(cmd, stdout=subprocess.DEVNULL,
                              stderr=subprocess.PIPE, text=True,
                              errors="replace", timeout=120)
    except (FileNotFoundError, OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    stats = _parse_astats(proc.stderr or "")
    if not stats:
        return None
    main = stats[0]
    if len(main["channels"]) != channels:
        return None
    ch_peak = [round(main["channels"][i + 1].get("peak", 0.0), 4)
               for i in range(channels)]
    ch_rms = [round(main["channels"][i + 1].get("rms", 0.0), 4)
              for i in range(channels)]
    result: dict = {
        "channels": channels,
        "sample_rate": sr,
        "ch_peak": ch_peak,
        "ch_rms": ch_rms,
        "diff_ratio": None,
        "diff_peak_ratio": None,
    }
    if channels == 2 and len(stats) >= 3:
        diff_rms = stats[1]["overall"].get("rms", 0.0)
        diff_peak = stats[1]["overall"].get("peak", 0.0)
        sig_rms = stats[2]["overall"].get("rms", 0.0)
        max_peak = max(ch_peak) or 1.0
        result["diff_ratio"] = (diff_rms / sig_rms) if sig_rms > 0 else 0.0
        result["diff_peak_ratio"] = diff_peak / max_peak
    return result


def _db(ratio: float) -> str:
    if ratio <= 0:
        return "-inf dB"
    return f"{20 * math.log10(ratio):.0f} dB"


def decide_single(item: ImportItem, probe: dict,
                  cfg: PrepConfig | None = None) -> None:
    """Set action/status for one non-pair file from its probe."""
    item.channels = probe["channels"]
    item.sample_rate = probe["sample_rate"]
    item.ch_peak = probe["ch_peak"]
    item.ch_rms = probe["ch_rms"]
    item.diff_ratio = probe["diff_ratio"]
    item.diff_peak_ratio = probe["diff_peak_ratio"]
    # Level warning (feature 6): from the loudest channel's peak.
    # For a one-sided stereo file the silent channel does not drag
    # the warning down — max() is the channel that matters. Set
    # before any problem branch below so the warning survives even
    # when the file is also flagged for something else.
    if cfg is not None:
        item.level_warning = level_warning_for(probe["ch_peak"], cfg)
    ch = probe["channels"]
    if ch == 1:
        item.action = "import mono"
        item.reason = "mono file"
        return
    if ch > 2:
        item.status = "problem"
        item.problem = (f"{ch}-channel file — not handled "
                        f"(import as-is or skip)")
        item.action = "import as-is?"
        item.reason = item.problem
        return
    # Stereo: which channels carry signal?
    active = [p >= SILENT_PEAK for p in probe["ch_peak"]]
    if not any(active):
        item.status = "problem"
        item.problem = ("appears silent — both channels below "
                        "-50 dBFS (import as-is or skip)")
        item.action = "import as-is?"
        item.reason = item.problem
        return
    if sum(active) == 1:
        side = 0 if active[0] else 1
        item.mono_channel = side
        item.action = f"mono ({'L' if side == 0 else 'R'} only)"
        item.reason = (f"stereo file, signal only on "
                       f"{'left' if side == 0 else 'right'} channel")
        return
    # Both channels active: identical (dual-mono) or a real stereo image?
    if (probe["diff_ratio"] is not None
            and probe["diff_ratio"] < DUAL_MONO_RATIO
            and (probe["diff_peak_ratio"] or 0) < DUAL_MONO_PEAK_RATIO):
        item.mono_channel = 0
        item.action = (f"mono (L/R identical, diff "
                       f"{_db(probe['diff_ratio'])})")
        item.reason = (f"stereo file, L/R identical "
                       f"(diff {_db(probe['diff_ratio'])}) — one mono "
                       f"track instead of duplicated L/R")
        return
    item.action = "import stereo"
    item.reason = "stereo file, L/R differ"


def decide_pairs(items: list[ImportItem], pair_mode: str) -> None:
    """For each detected pair, pick which channel of each side file
    carries that side's signal. A side with different content on
    both channels flags the whole pair — never guessed.

    Only applies in stereo mode. In two-mono mode each side is its
    own track, so a stereo side with different L/R content is a
    normal stereo track, not a problem — the single-file decision
    (decide_single) already stands."""
    if pair_mode == "two-mono":
        return
    seen: set[int] = set()
    for r in items:
        if not r.pair_with or id(r) in seen:
            continue
        partner = next((x for x in items if str(x.path) == r.pair_with),
                       None)
        if partner is None:
            continue
        seen.add(id(r))
        seen.add(id(partner))
        l_side = r if r.pair_side == "l" else partner
        r_side = partner if r.pair_side == "l" else r
        for side, name in ((l_side, "L"), (r_side, "R")):
            if side.status == "problem":
                continue  # e.g. silent side — pair decision below
            if side.channels == 1:
                side.side_channel = 0
            elif side.channels == 2:
                active = [p >= SILENT_PEAK for p in side.ch_peak]
                if sum(active) == 1:
                    side.side_channel = 0 if active[0] else 1
                elif (side.diff_ratio is not None
                        and side.diff_ratio < DUAL_MONO_RATIO
                        and (side.diff_peak_ratio or 0)
                        < DUAL_MONO_PEAK_RATIO):
                    side.side_channel = 0  # dual-mono side: either
                else:
                    side.problem = (
                        f"{name} file has different content on both "
                        f"channels — cannot tell which is the {name} "
                        f"side (skip pair or import both files as-is)")
            else:
                side.problem = (f"{name} file has "
                                f"{side.channels} channels — not handled")
        problems = [s for s in (l_side, r_side) if s.problem]
        if problems:
            for s in (l_side, r_side):
                s.status = "problem"
                s.problem = problems[0].problem
                s.action = "import as-is?"
                s.reason = problems[0].problem
            continue
        base = re.sub(r"\s+[LRlr]$", "", l_side.track_name)
        for s in (l_side, r_side):
            s.action = f"L/R pair -> 1 stereo '{base}'"
            s.reason = (f"pair with {Path(s.pair_with).name} — "
                        f"{'left' if s.side_channel == 0 else 'right'} "
                        f"channel of each file -> one stereo track")


def analyze_items(items: list[ImportItem], cfg: PrepConfig,
                  ffmpeg_cmd: str | None) -> None:
    """Probe every file and decide its import action. Needs ffmpeg;
    without it the preview still lists the files, but channel checks
    are skipped and everything imports as-is (with a warning)."""
    if ffmpeg_cmd is None:
        print("WARNING: ffmpeg was not found — channel checks skipped, "
              "everything imports as-is. Install it for L/R combining "
              "and dual-mono detection (brew install ffmpeg).")
        for r in items:
            r.channels = None
            r.action = "import as-is (ffmpeg missing)"
            r.reason = "ffmpeg missing — channels not checked"
        detect_pairs(items)
        flag_duplicate_names(items)
        return
    # Probe in parallel: each probe is an ffmpeg subprocess (the
    # Python thread just waits on it), so 8 at a time cuts a 39-stem
    # folder from ~25s to ~5s. executor.map keeps the results in
    # input order, so the decisions below are unchanged.
    with ThreadPoolExecutor(max_workers=8) as ex:
        probes = list(ex.map(
            lambda r: probe_audio(r.path, ffmpeg_cmd), items))
    for r, probe in zip(items, probes):
        if probe is None:
            r.status = "problem"
            r.problem = "could not read audio (import as-is or skip)"
            r.action = "import as-is?"
            r.reason = r.problem
            continue
        decide_single(r, probe, cfg)
    detect_pairs(items)
    decide_pairs(items, cfg.pair_mode)
    # In two-mono mode each side keeps its single-file action, with
    # a note that it is part of a pair kept separate per config.
    if cfg.pair_mode == "two-mono":
        for r in items:
            if r.pair_with and r.status == "ok":
                r.reason += (f" (pair with {Path(r.pair_with).name}, "
                             f"kept separate per config two-mono)")
    flag_duplicate_names(items)


# ---------------------------------------------------------------------------
# ffmpeg work: combine a pair, extract one mono channel
# ---------------------------------------------------------------------------

def combine_stereo_pair(l_path: Path, r_path: Path, out_path: Path,
                        l_ch: int, r_ch: int,
                        ffmpeg_cmd: str = "ffmpeg") -> Path:
    """Combine an L/R pair into one true stereo WAV.

    Takes channel `l_ch` from the L file and channel `r_ch` from the
    R file (each side file was measured first — see decide_pairs:
    the channel carrying that side's signal). Output is 24-bit PCM
    at the L file's sample rate; if the two files have different
    sample rates ffmpeg resamples the R file to match. Pro Tools'
    ConvertAudio SRCs to the session rate on import anyway.

    Raises RuntimeError with ffmpeg's error output if combining fails —
    never silently imports the two files as separate tracks instead.
    """
    cmd = [
        ffmpeg_cmd, "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(l_path), "-i", str(r_path),
        "-filter_complex",
        f"[0:a]pan=mono|c0=c{l_ch}[lo];[1:a]pan=mono|c0=c{r_ch}[ro];"
        "[lo][ro]amerge=inputs=2[out]",
        "-map", "[out]", "-c:a", "pcm_s24le", str(out_path),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              timeout=600)
    except FileNotFoundError as exc:
        raise RuntimeError(
            f"ffmpeg not found ({ffmpeg_cmd!r}). Install it first: "
            f"brew install ffmpeg (or pip install imageio-ffmpeg)") \
            from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(
            f"ffmpeg timed out combining {l_path.name} + {r_path.name}"
        ) from exc
    if proc.returncode != 0 or not out_path.exists():
        tail = (proc.stderr or "").strip().splitlines()[-5:]
        raise RuntimeError(
            f"ffmpeg failed combining {l_path.name} + {r_path.name} "
            f"(exit {proc.returncode}): {'; '.join(tail)}")
    import wave
    with wave.open(str(out_path), "rb") as w:
        if w.getnchannels() != 2:
            raise RuntimeError(
                f"combined file {out_path.name} is not stereo "
                f"({w.getnchannels()} channel(s)) — not importing it")
    return out_path


def extract_mono_channel(in_path: Path, out_path: Path, channel: int,
                         ffmpeg_cmd: str = "ffmpeg") -> Path:
    """Extract one channel of a stereo file to a mono WAV (24-bit
    PCM, native sample rate — ConvertAudio SRCs on import)."""
    cmd = [
        ffmpeg_cmd, "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(in_path),
        "-af", f"pan=mono|c0=c{channel}",
        "-c:a", "pcm_s24le", str(out_path),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              timeout=600)
    except FileNotFoundError as exc:
        raise RuntimeError(
            f"ffmpeg not found ({ffmpeg_cmd!r}). Install it first: "
            f"brew install ffmpeg (or pip install imageio-ffmpeg)") \
            from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(
            f"ffmpeg timed out extracting a mono channel from "
            f"{in_path.name}") from exc
    if proc.returncode != 0 or not out_path.exists():
        tail = (proc.stderr or "").strip().splitlines()[-5:]
        raise RuntimeError(
            f"ffmpeg failed extracting mono from {in_path.name} "
            f"(exit {proc.returncode}): {'; '.join(tail)}")
    import wave
    with wave.open(str(out_path), "rb") as w:
        if w.getnchannels() != 1:
            raise RuntimeError(
                f"mono extract {out_path.name} is not mono "
                f"({w.getnchannels()} channel(s)) — not importing it")
    return out_path


# ---------------------------------------------------------------------------
# Scanning, preview, problem resolution
# ---------------------------------------------------------------------------

def extract_zip_to_temp(zip_path: Path) -> Path:
    """Extract a stems .zip to a fresh temp dir and return it.

    Guards: total uncompressed size and entry count are capped
    (ZIP_MAX_BYTES / ZIP_MAX_FILES) — checked from the zip index
    before anything is written, and refused clearly above the cap.
    __MACOSX/ entries and hidden files/folders are skipped (they
    are macOS metadata, not stems). The caller owns the returned
    dir and must delete it when done (the GUI keeps it until the
    import finishes; the CLI deletes it in a finally block)."""
    try:
        zf = zipfile.ZipFile(zip_path)
    except zipfile.BadZipFile as exc:
        raise ValueError(f"not a readable zip file: {zip_path}") from exc
    with zf:
        infos = zf.infolist()
        if len(infos) > ZIP_MAX_FILES:
            raise ValueError(
                f"zip has {len(infos)} entries (cap {ZIP_MAX_FILES}) — "
                f"refusing to extract; unzip it by hand and pick the "
                f"folder instead")
        total = sum(i.file_size for i in infos)
        if total > ZIP_MAX_BYTES:
            raise ValueError(
                f"zip unpacks to {total / 1024 ** 3:.1f} GB (cap "
                f"{ZIP_MAX_BYTES / 1024 ** 3:.0f} GB) — refusing to "
                f"extract; unzip it by hand and pick the folder "
                f"instead")
        dest = Path(tempfile.mkdtemp(prefix="prep_zip_"))
        for info in infos:
            name = info.filename
            if info.is_dir():
                continue
            parts = [p for p in Path(name).parts
                     if p not in (".", "..")]
            if not parts:
                continue
            if parts[0] == "__MACOSX__" or any(
                    p.startswith(".") for p in parts):
                continue
            target = dest.joinpath(*parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out)
    return dest


def resolve_stems_source(source: Path) -> tuple[Path, Path | None]:
    """Accept a stems folder OR a .zip of stems.

    Returns (stems_dir, temp_dir): for a folder, temp_dir is None;
    for a .zip, stems_dir is the extraction dir and temp_dir is the
    dir to delete when the run is done. Raises FileNotFoundError /
    ValueError with a clear message when the source is unusable."""
    if source.suffix.lower() == ".zip":
        if not source.is_file():
            raise FileNotFoundError(f"zip file not found: {source}")
        tmp = extract_zip_to_temp(source)
        return tmp, tmp
    if not source.is_dir():
        raise FileNotFoundError(f"stems folder not found: {source}")
    return source, None


def level_warning_for(peaks: list[float], cfg: PrepConfig) -> str | None:
    """Level warning for one file from its per-channel peaks
    (feature 6). Warnings only — never blocks an import or changes
    a decision. Thresholds come from config.yaml."""
    if not peaks:
        return None
    peak = max(peaks)
    if peak >= cfg.level_clipped:
        return (f"CLIPPED — peak {peak:.3f} at/near 0 dBFS, check for "
                f"distortion")
    if peak < cfg.level_silent:
        return (f"silent — peak {peak:.4f}, no audible signal")
    if peak < cfg.level_quiet:
        return (f"very quiet — peak {peak:.3f}, well below normal "
                f"level")
    return None


def display_notes(item: ImportItem) -> str:
    """Notes column for one preview row: the reason, plus the level
    warning and the already-in-session flag when set."""
    notes = item.reason
    if item.level_warning:
        notes = f"{notes} | {item.level_warning}" if notes \
            else item.level_warning
    if item.in_session:
        notes = (f"{notes} | ALREADY IN SESSION — check before "
                 f"re-importing" if notes
                 else "ALREADY IN SESSION — check before re-importing")
    return notes


def scan_stems(stems_dir: Path, cfg: PrepConfig) -> list[ImportItem]:
    """All audio files in the stems dir, including subfolders.

    Recurses the whole tree: deliveries keep stems in subfolders
    (TM drums / TM vocals / ...) with only the demo mix at the top
    level, so top-level-only scanning missed everything but the
    demo. Hidden files and folders (any path part starting with
    '.') are skipped. Files are sorted by relative path so the
    preview order is stable.

    Name collisions (same cleaned track name in different folders)
    are flagged later, in flag_duplicate_names, after the audio
    decisions — so the flag is never overwritten by them."""
    if not stems_dir.is_dir():
        raise FileNotFoundError(f"stems folder not found: {stems_dir}")
    stems = sorted(
        (p for p in stems_dir.rglob("*")
         if p.is_file() and p.suffix.lower() in AUDIO_EXTS
         and not any(part.startswith(".") for part in
                     p.relative_to(stems_dir).parts)),
        key=lambda p: str(p.relative_to(stems_dir)).lower())
    if not stems:
        raise FileNotFoundError(
            f"No audio files found in {stems_dir} (including subfolders)")
    items: list[ImportItem] = []
    for p in stems:
        item = ImportItem(p)
        item.rel_path = str(p.relative_to(stems_dir))
        item.track_name = clean_track_name(p.stem, cfg)
        items.append(item)
    return items


def flag_duplicate_names(items: list[ImportItem]) -> None:
    """Flag files whose cleaned track names collide (same name in
    different folders). They would produce two same-named Pro Tools
    tracks, so both are problems for Josh to resolve (skip one /
    import as-is) instead of silently importing a name collision.
    Runs last, after the audio decisions, so nothing overwrites
    the flag."""
    by_track: dict[str, list[ImportItem]] = {}
    for r in items:
        by_track.setdefault(r.track_name.lower(), []).append(r)
    for group in by_track.values():
        if len(group) < 2:
            continue
        for r in group:
            others = ", ".join(sorted(
                x.rel_path or x.path.name for x in group if x is not r))
            r.status = "problem"
            r.problem = (f"same track name as {others} — rename one "
                         f"so both can be imported")
            r.action = "import as-is?"
            r.reason = r.problem


def print_plan(items: list[ImportItem], cfg: PrepConfig) -> None:
    """The preview: only import decisions — file, track name, action,
    sample rate, problems. Nothing is imported until APPLY."""
    ok = [r for r in items if r.status == "ok"]
    skipped = [r for r in items if r.status == "skipped"]
    problems = [r for r in items if r.status == "problem"]
    combined = [r for r in items if r.status == "combined"]
    print(f"Pair mode: {cfg.pair_mode} "
          f"(config.yaml pair_detection.mode)")
    for r in items:
        sr = f"{r.sample_rate // 1000}k" if r.sample_rate else "-"
        ch = (f"{r.channels}ch" if r.channels is not None else "?ch")
        print(f"  {(r.rel_path or r.path.name):<42} "
              f"{r.track_name[:26]:<26} {ch:<4} {sr:<4} "
              f"{r.action:<36}")
        notes = display_notes(r)
        if notes and r.status == "problem":
            print(f"    ! {notes}")
        elif notes:
            print(f"      {notes}")
    print(f"\n{len(ok)} to import, {len(combined)} combined into pairs, "
          f"{len(skipped)} skipped, {len(problems)} problem(s)")
    if problems:
        print("Problems must be resolved (skip / import as-is) "
              "before applying.")


def resolve_problems(items: list[ImportItem]) -> bool:
    """Interactive resolution for flagged files. Returns False only
    when the user types 'quit'.

    Resolving a pair side as-is breaks the pair (both sides lose
    their pair link) — execute() must never combine a pair the user
    said to import unchanged. Skipping one side likewise leaves the
    other side to be imported on its own."""
    problems = [r for r in items if r.status == "problem"]
    if not problems:
        return True
    print(f"\n{len(problems)} problem file(s):")
    for r in problems:
        print(f"  {r.rel_path or r.path.name}: {r.problem}")
        while True:
            try:
                choice = input("    [s]kip / [a]s-is (import file "
                               "unchanged) / [q]uit: ").strip().lower()
            except EOFError:
                # stdin is not a terminal (e.g. piped) — do not hang;
                # treat as quit.
                print("\nNo input available — aborting.")
                return False
            if choice in ("s", "skip"):
                r.status = "skipped"
                r.action = "skipped"
                r.problem = None
                r.reason = "skipped by user"
                break
            if choice in ("a", "as-is", "as is"):
                r.status = "ok"
                r.action = "import as-is"
                r.reason = f"user chose import as-is ({r.problem})"
                r.problem = None
                r.mono_channel = None
                if r.pair_with:
                    partner = next(
                        (x for x in items
                         if str(x.path) == r.pair_with), None)
                    for s in (r, partner):
                        if s is not None:
                            s.pair_with = None
                            s.pair_side = None
                            s.pair_base = None
                            s.side_channel = None
                break
            if choice in ("q", "quit"):
                return False
            print("    Type s, a, or q.")
    return True


# ---------------------------------------------------------------------------
# Pro Tools execution (py-ptsl)
# ---------------------------------------------------------------------------

def _audio_file_sample_rate(path: Path) -> int | None:
    """Sample rate of a WAV/AIFF file, stdlib only (probe also uses
    this). Used to verify the copy in the session's Audio Files
    folder actually converted to the session rate."""
    try:
        import aifc
        import wave
        if path.suffix.lower() in (".aif", ".aiff"):
            with aifc.open(str(path), "rb") as w:
                return w.getframerate()
        with wave.open(str(path), "rb") as w:
            return w.getframerate()
    except Exception:
        return None


def _import_ptsl():
    """Import the py-ptsl names the Pro Tools calls need.

    The import name is `ptsl`, not `pro_tools_session_lib` (the pip
    package is called py-ptsl, the module it installs is ptsl), and
    the engine is opened with the open_engine() context manager —
    py-ptsl 602.0.1 has no PTSLEngine class and no engine.connect().
    Returns (open_engine, pt). Raises RuntimeError (never exits)
    when py-ptsl is missing — the callers decide how to report it
    (CLI exits, GUI shows a dialog, the session check degrades
    gracefully), and a bare exit inside a GUI worker thread would
    kill the thread silently with the window stuck on "Checking…"."""
    try:
        from ptsl import open_engine
        import ptsl.PTSL_pb2 as pt
        return open_engine, pt
    except ImportError as exc:
        raise RuntimeError(
            "py-ptsl is not installed. Install with:\n"
            "  ~/venv/bin/python -m pip install py-ptsl==602.0.1"
        ) from exc


class _TrackIdOrNameOp:
    """Mixin for PTSL ops whose request has a track_ids/track_names
    pair (same pattern as probe_capabilities.py).

    The client serialises with always_print_fields_with_no_presence,
    so whichever half was NOT passed still arrives in the JSON as an
    empty list — and Pro Tools 2026 rejects the request with "Only
    one of 'track_ids' and 'track_names' must be defined". Drop the
    empty half before sending."""
    def json_messup(self, in_json):
        d = json.loads(in_json)
        if not d.get("track_ids"):
            d.pop("track_ids", None)
        if not d.get("track_names"):
            d.pop("track_names", None)
        return json.dumps(d)


def _cmd_err(exc: Exception) -> str:
    """Readable detail from a PTSL error (CommandError's repr is
    empty — the real message lives in str(exc))."""
    text = str(exc).strip()
    return text if text else repr(exc)


def get_open_session_tracks() -> tuple[str | None, list[str] | None,
                                       str | None]:
    """(session_name, track_names, error) for the open session
    (feature 7). error is None on success; on any failure it is a
    plain-language message and the other two are None. Never raises
    — the preview must keep working with no Pro Tools open."""
    try:
        open_engine, _pt = _import_ptsl()
    except RuntimeError as exc:
        return None, None, str(exc)
    try:
        with open_engine(company_name="GoodePrep",
                         application_name="prep_session.py") as engine:
            return engine.session_name(), \
                [t.name for t in engine.track_list()], None
    except Exception as exc:
        return None, None, (
            f"could not reach Pro Tools: {_cmd_err(exc)} — is a "
            f"session open with scripting enabled? "
            f"(Setup > Preferences > Collaboration, or Preferences > "
            f"Operation > Scripting in 2026.x)")


def mark_already_in_session(items: list[ImportItem],
                            track_names: list[str]) -> int:
    """Flag preview items whose (normalized) track name already
    exists in the open session (feature 7). Returns the count
    flagged. Warning only — statuses are untouched, nothing is
    ever auto-skipped."""
    existing = {normalize(t) for t in track_names}
    count = 0
    for r in items:
        if normalize(r.track_name) in existing:
            r.in_session = True
            count += 1
    return count


def sanitize_session_name(name: str) -> str:
    """Make a string safe as a Pro Tools session name: Pro Tools
    rejects / \\ : * ? " < > | in file/session names."""
    cleaned = re.sub(r"[/\\:*?\"<>|]", "-", name).strip().strip(".")
    return cleaned or "Untitled Session"


def find_latest_report(script_dir: Path | None = None
                       ) -> tuple[Path, dict] | None:
    """Newest parseable import report (prep-report-*.txt next to the
    script — JSON content, .txt extension kept from the original
    report writer). Returns (path, report dict) or None when there
    is no report at all. Unparseable files are skipped, not fatal."""
    base = script_dir or SCRIPT_DIR
    candidates = sorted(base.glob("prep-report-*.txt"),
                        key=lambda p: p.stat().st_mtime, reverse=True)
    for path in candidates:
        try:
            with open(path, "r", encoding="utf-8") as fh:
                report = json.load(fh)
            if isinstance(report, dict) and report.get("imported"):
                return path, report
        except (OSError, ValueError):
            continue
    return None


def undo_import_from_report(report: dict) -> dict:
    """Delete exactly the tracks listed in an import report
    (feature 8). Only exact name matches, only in the currently
    open session — refuses with a clear error when the open
    session's name does not match the report's session.

    Returns {"session", "deleted": [...], "missing": [...],
    "still_present": [...], "error": str | None}. Never deletes
    anything not listed in the report."""
    try:
        open_engine, _pt = _import_ptsl()
    except RuntimeError as exc:
        return {"session": report.get("session", ""), "deleted": [],
                "missing": [], "still_present": [],
                "error": str(exc)}
    from ptsl.ops import Operation

    class CId_DeleteTracks(_TrackIdOrNameOp, Operation):
        pass

    tracks = [entry.get("track") for entry in report.get("imported", [])
              if entry.get("track")]
    if not tracks:
        return {"session": report.get("session", ""),
                "deleted": [], "missing": [],
                "still_present": [],
                "error": "the report lists no imported tracks"}
    report_session = report.get("session", "")
    try:
        with open_engine(company_name="GoodePrep",
                         application_name="prep_session.py") as engine:
            open_name = engine.session_name()
            if normalize(open_name) != normalize(report_session):
                return {"session": open_name, "deleted": [],
                        "missing": [], "still_present": [],
                        "error": (
                            f"the open session is '{open_name}' but "
                            f"the report is for '{report_session}' — "
                            f"open the right session first, then undo")}
            deleted: list[str] = []
            missing: list[str] = []
            for name in tracks:
                present = [t for t in engine.track_list()
                           if t.name == name]
                if not present:
                    missing.append(name)
                    continue
                try:
                    dop = CId_DeleteTracks(track_names=[name])
                    engine.client.run(dop)
                    deleted.append(name)
                except Exception as exc:
                    missing.append(f"{name} (delete failed: "
                                   f"{_cmd_err(exc)})")
            still = [t.name for t in engine.track_list()
                     if t.name in set(deleted)]
            return {"session": open_name, "deleted": deleted,
                    "missing": missing, "still_present": still,
                    "error": None}
    except Exception as exc:
        return {"session": report_session, "deleted": [],
                "missing": [], "still_present": [],
                "error": f"could not reach Pro Tools: {_cmd_err(exc)}"}


def _import_into_engine(engine, units, cfg, report_path, progress=None,
                        created_from=None):
    """Import prepared units into the session open on `engine`.

    `engine` is an already-open py-ptsl engine — the caller owns the
    connection (_execute_import for the open session,
    _execute_import_new_session after creating one from a template).
    Uses Import Audio with Copy + ConvertAudio ONLY — never
    AddAudio/link: stems live in the session folder, converted to
    the session sample rate by Pro Tools itself.

    Import runs in chunks of IMPORT_CHUNK_SIZE files per
    import_audio call, on this one connection: if a chunk fails,
    the rest still run and the summary reports exactly which files
    imported and which did not.

    SRC verification: after import, the sample rate of each copy in
    the session's Audio Files folder is read back and compared with
    the session rate from Pro Tools. A copy that did not convert
    shows as MISMATCH in the report — it is reported, never fixed
    silently.

    `progress` is an optional callback (phase, done, total, message)
    — phase is "import" here; the prepare phase is reported by
    execute(). `created_from` (new-session flow) is recorded in the
    report when given. Returns (imported_units, failed_units,
    selected_track_names) where failed_units is a list of (item,
    error) pairs and selected_track_names is the list of new track
    names left selected in Pro Tools (empty if the select step
    failed or nothing imported).
    """
    import ptsl.PTSL_pb2 as pt
    session_name = engine.session_name()
    print(f"Session: {session_name}")
    session_sr: int | None = None
    try:
        session_sr = int(engine.session_sample_rate())
        print(f"Session sample rate: {session_sr} Hz")
    except Exception:
        print("Could not read session sample rate from Pro Tools — "
              "SRC verification will be skipped.")
    session_dir: Path | None = None
    try:
        session_dir = Path(engine.session_path()).parent
    except Exception:
        pass
    # Track ids before import, so the report lists exactly the
    # tracks this run created — not same-named tracks that were
    # already there (the "already in session" case).
    before_ids: set = set()
    try:
        before_ids = {t.id for t in engine.track_list()}
    except Exception:
        pass
    imported_units: list[tuple[ImportItem, Path]] = []
    failed_units: list[tuple[ImportItem, str]] = []
    total = len(units)
    done = 0
    for start in range(0, total, IMPORT_CHUNK_SIZE):
        chunk = units[start:start + IMPORT_CHUNK_SIZE]
        try:
            engine.import_audio(
                [str(f) for _, f in chunk],
                audio_operations=pt.ConvertAudio,
                audio_destination=pt.MD_NewTrack,
                audio_location=pt.ML_SessionStart,
            )
            imported_units.extend(chunk)
        except Exception as exc:
            msg = _cmd_err(exc)
            print(f"ERROR importing chunk "
                  f"{start // IMPORT_CHUNK_SIZE + 1} "
                  f"({', '.join(r.track_name for r, _ in chunk)}): "
                  f"{msg}")
            print("If Pro Tools showed a dialog (e.g. sample rate "
                  "mismatch), the import may not have completed. "
                  "Check the session before re-running.")
            failed_units.extend((r, msg) for r, _ in chunk)
        done += len(chunk)
        if progress is not None:
            progress("import", done, total,
                     f"Imported {done}/{total} file(s)")
    # Map the new tracks back by id, so the report (and undo) name
    # the tracks this run actually created, with Pro Tools' actual
    # names (it renames on collision, e.g. "KICK" -> "KICK 01").
    # select_names holds those same tracks' actual names — only set
    # when track_list worked, so the select step below never
    # selects by a guessed name.
    imported_track_names: list[str] = []
    select_names: list[str] = []
    try:
        after = engine.track_list()
        new_tracks = [t for t in after if t.id not in before_ids]
        select_names = [t.name for t in new_tracks]
        exact = {normalize(t.name): t for t in new_tracks}
        for r, _ in imported_units:
            want = normalize(r.track_name)
            match = exact.get(want)
            if match is None:
                cands = [t for t in new_tracks
                         if normalize(t.name).startswith(want + " ")]
                match = cands[0] if len(cands) == 1 else None
            r.imported_track_name = \
                match.name if match is not None else r.track_name
            imported_track_names.append(r.imported_track_name)
    except Exception:
        for r, _ in imported_units:
            r.imported_track_name = r.track_name
            imported_track_names.append(r.track_name)
    # SRC verification against the Audio Files copies.
    audio_dir = (session_dir / "Audio Files") if session_dir else None
    lines: list[str] = []
    for r, f in imported_units:
        verdict = "not verified"
        copy_sr: int | None = None
        if audio_dir and audio_dir.is_dir():
            needle = normalize(r.imported_track_name or r.track_name)
            candidates = [
                p for p in audio_dir.iterdir()
                if p.is_file()
                and p.suffix.lower() in (".wav", ".aif", ".aiff")
                and needle in normalize(p.stem)]
            for cand in candidates:
                copy_sr = _audio_file_sample_rate(cand)
                if copy_sr is not None:
                    break
        if session_sr is not None and copy_sr is not None:
            verdict = ("SRC OK ("
                       f"{copy_sr // 1000}k -> {session_sr // 1000}k)"
                       if copy_sr == session_sr else
                       f"MISMATCH: copy is {copy_sr} Hz, session is "
                       f"{session_sr} Hz — check the file")
        elif copy_sr is not None:
            verdict = f"copy is {copy_sr} Hz (session rate unknown)"
        src_line = (f"  - {r.imported_track_name or r.track_name}: "
                    f"{r.action}"
                    + (f" (combined from {r.combined_from[0]} + "
                       f"{r.combined_from[1]})" if r.combined_from
                       else "")
                    + f" — {verdict}")
        lines.append(src_line)
    for r, msg in failed_units:
        lines.append(f"  - {r.track_name}: FAILED — {msg}")
    print("\nImported:")
    print("\n".join(lines))
    if imported_track_names:
        print(f"\n{len(imported_track_names)} new track(s) found in "
              f"the session by name.")
    if failed_units:
        print(f"\n{len(failed_units)} file(s) did NOT import "
              f"(see FAILED lines above) — the rest imported fine.")
    # Select exactly the new tracks in Pro Tools, so one Stream Deck
    # press runs the SoundFlow script on the fresh import.
    # select_tracks_by_name defaults to SM_Replace, which REPLACES
    # the current selection (verified from the py-ptsl 602.0.1
    # wheel: SelectionMode SM_Replace / SM_Add / SM_Subtract) —
    # afterwards exactly these tracks are selected and nothing
    # else, so no deselect-first step is needed. Best-effort: a
    # failure here never fails the import (the import already
    # succeeded) and is reported as a warning.
    selected_track_names: list[str] = []
    selection_warning: str | None = None
    if select_names:
        try:
            engine.select_tracks_by_name(select_names,
                                         mode=pt.SM_Replace)
            selected_track_names = list(select_names)
        except Exception as exc:
            selection_warning = _cmd_err(exc)
    if selected_track_names:
        print(f"\n{len(selected_track_names)} new track(s) selected "
              f"in Pro Tools — ready for the SoundFlow script.")
    elif imported_track_names:
        print("\nWARNING: could not select the new tracks in Pro "
              "Tools"
              + (f" ({selection_warning})" if selection_warning
                 else " (the new tracks could not be identified)")
              + " — the import still succeeded; select them by "
                "hand before running the SoundFlow script.")
    if selected_track_names:
        print("\nNext steps: the new tracks are selected in Pro "
              "Tools — run the SoundFlow script "
              "'Prep_Selected_Tracks__Classify_Move_Route_Color.js' "
              "on the selection to file, route and color them; demo "
              "/ rough tracks are moved onto the REF track by that "
              "script. Mix groups stay manual.")
    else:
        print("\nNext steps: run the SoundFlow script "
              "'Prep_Selected_Tracks__Classify_Move_Route_Color.js' "
              "on the imported tracks to file, route and color "
              "them; demo / rough tracks are moved onto the REF "
              "track by that script. Mix groups stay manual.")
    if report_path is not None:
        try:
            report = {
                "generated_at": datetime.datetime.now().isoformat(),
                "session": session_name,
                "session_sample_rate": session_sr,
                "imported": [
                    {"file": r.rel_path or r.path.name,
                     "track": r.imported_track_name or r.track_name,
                     "action": r.action,
                     "combined_from": r.combined_from}
                    for r, _ in imported_units],
                "failed": [
                    {"track": r.track_name, "error": msg}
                    for r, msg in failed_units],
                "selected_tracks": selected_track_names,
                "src_verification": lines,
            }
            if selection_warning is not None:
                report["selection_warning"] = selection_warning
            if created_from is not None:
                report["created_from_template"] = created_from
            with open(report_path, "w", encoding="utf-8") as fh:
                json.dump(report, fh, indent=2)
            print(f"\nReport saved to {report_path}")
        except Exception as exc:
            print(f"Could not write report: {exc}")
    return imported_units, failed_units, selected_track_names


# ---------------------------------------------------------------------------
# Pro Tools auto-launch (feature 14 — new-session flow only)
# ---------------------------------------------------------------------------

def launch_pro_tools() -> None:
    """Launch Pro Tools with macOS `open` (non-blocking — `open`
    returns once the app has been asked to launch).

    Tries `open -a "Pro Tools"` first, then
    `open /Applications/Pro Tools.app`. Raises RuntimeError when
    the launch command itself fails (e.g. Pro Tools is not
    installed, or this is not a Mac) so the caller can tell Josh
    to open Pro Tools by hand and retry. Launching an already
    running Pro Tools is a harmless no-op (`open` just brings it
    forward), so this is also safe to call when it is already
    open."""
    attempts = (["open", "-a", "Pro Tools"],
                ["open", "/Applications/Pro Tools.app"])
    last_err = ""
    for cmd in attempts:
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True,
                                  timeout=30)
        except FileNotFoundError as exc:
            last_err = f"{cmd[0]} not found ({exc})"
            continue
        except OSError as exc:
            last_err = str(exc)
            continue
        if proc.returncode == 0:
            return
        last_err = (proc.stderr or "").strip() \
            or f"exited with status {proc.returncode}"
    raise RuntimeError(
        "could not launch Pro Tools (tried `open -a \"Pro Tools\"` "
        "and `open /Applications/Pro Tools.app`): "
        f"{last_err} — open Pro Tools by hand and try again")


def _attempt_open_engine(open_engine, attempt_timeout: float = 10.0):
    """One attempt to open an engine and prove it with
    ptsl_version(). Returns (ctx, engine) with ctx entered — the
    caller owns the context and must exit it when done.

    The attempt runs in a worker thread with a hard timeout:
    py-ptsl sets no gRPC deadline, so an attempt that blocks (e.g.
    Pro Tools showing its first-run authorization dialog for a
    new registration) would otherwise hang forever and the
    overall wait timeout would be meaningless. On timeout the
    worker thread is abandoned (shutdown(wait=False)) — it may
    hold a half-open channel, but the wait loop just tries again.

    On a failed (non-hanging) attempt the Client closes itself —
    verified in py-ptsl 602.0.1 client.py: __init__ calls
    self.close() on grpc.RpcError before re-raising — so no
    connection leaks from the loop. On a ptsl_version() failure
    after a successful open, the context is exited here.
    Raises TimeoutError when the attempt hangs past
    attempt_timeout, or the attempt's own exception."""
    def _open():
        ctx = open_engine(company_name="GoodePrep",
                          application_name="prep_session.py")
        try:
            engine = ctx.__enter__()
        except Exception:
            raise
        try:
            engine.ptsl_version()
        except Exception:
            try:
                ctx.__exit__(None, None, None)
            except Exception:
                pass
            raise
        return ctx, engine

    ex = ThreadPoolExecutor(max_workers=1)
    try:
        fut = ex.submit(_open)
        return fut.result(timeout=attempt_timeout)
    except FuturesTimeoutError as exc:
        raise TimeoutError(
            f"opening the Pro Tools connection timed out after "
            f"{attempt_timeout:.0f}s") from exc
    finally:
        ex.shutdown(wait=False)


def _poll_for_engine(open_engine, timeout_seconds: float,
                     progress=None):
    """Poll until the PTSL endpoint answers. Returns (ctx, engine)
    with ctx entered — the caller owns the context.

    Each attempt is capped at 10s (see _attempt_open_engine), and
    attempts are ~2s apart, so the overall wait never runs far
    past timeout_seconds. progress("waiting", elapsed, timeout,
    message) is reported per attempt so the GUI status shows the
    wait, and the CLI prints a line every 30s. Raises RuntimeError
    with a clear timeout message when the deadline passes."""
    deadline = time.monotonic() + timeout_seconds
    start = time.monotonic()
    last_heartbeat = 0
    print("Opening Pro Tools…")
    if progress is not None:
        progress("waiting", 0, int(timeout_seconds),
                 "Opening Pro Tools…")
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise RuntimeError(
                f"Pro Tools did not become ready within "
                f"{int(timeout_seconds)} seconds — open it by hand "
                f"and try again. If it is open, check scripting is "
                f"enabled (Setup > Preferences > Collaboration, or "
                f"Preferences > Operation > Scripting in 2026.x) "
                f"and allow the authorization dialog for "
                f"'GoodePrep / prep_session.py' if one is showing.")
        try:
            ctx, engine = _attempt_open_engine(
                open_engine,
                attempt_timeout=min(10.0, max(remaining, 1.0)))
            elapsed = int(time.monotonic() - start)
            print(f"Pro Tools is ready (took {elapsed}s).")
            if progress is not None:
                progress("waiting", elapsed, int(timeout_seconds),
                         f"Pro Tools is ready ({elapsed}s)")
            return ctx, engine
        except Exception:
            pass
        elapsed = int(time.monotonic() - start)
        if progress is not None:
            progress("waiting", elapsed, int(timeout_seconds),
                     f"Opening Pro Tools… ({elapsed}s)")
        if elapsed - last_heartbeat >= 30:
            print(f"Still waiting for Pro Tools… ({elapsed}s)")
            last_heartbeat = elapsed
        time.sleep(min(2.0, max(0.0, deadline - time.monotonic())))


@contextmanager
def _open_engine_for_new_session(cfg: PrepConfig, progress=None):
    """Yield a ready engine for the new-session flow, launching
    Pro Tools first when it is not reachable.

    Fast path: Pro Tools already running — the first attempt
    succeeds and no launch happens. Otherwise Pro Tools is
    launched (macOS `open`, harmless if it is already running)
    and the endpoint is polled until it answers or
    cfg.protools_launch_timeout expires. The wait reports through
    progress("waiting", …) so the GUI status shows it — and the
    wait always runs wherever execute() runs (the GUI's APPLY
    background worker thread, never the main thread).

    Raises RuntimeError with a complete message when the launch
    command fails, py-ptsl is missing, or the wait times out —
    the caller prints it and exits. SystemExit raised inside the
    `with` block (e.g. template not found) propagates untouched.
    """
    open_engine, _pt = _import_ptsl()
    ctx = engine = None
    try:
        ctx, engine = _attempt_open_engine(open_engine)
    except Exception:
        print("Pro Tools is not responding — launching it…")
        launch_pro_tools()
        ctx, engine = _poll_for_engine(
            open_engine, cfg.protools_launch_timeout, progress)
    try:
        yield engine
    finally:
        if ctx is not None:
            try:
                ctx.__exit__(None, None, None)
            except Exception:
                pass


def _execute_import(units: list[tuple[ImportItem, Path]],
                    cfg: PrepConfig, results: list[ImportItem],
                    report_path: Path | None,
                    progress=None) -> tuple[list, list]:
    """Import the prepared files into the open Pro Tools session.

    Opens one engine connection and imports into whatever session
    is open. Returns (imported_units, failed_units,
    selected_track_names) — see _import_into_engine. A connection
    failure still exits (nothing could be imported at all)."""
    try:
        open_engine, _pt = _import_ptsl()
    except RuntimeError as exc:
        print(f"ERROR: {exc}")
        sys.exit(1)
    print(f"Connecting to Pro Tools and importing {len(units)} "
          f"file(s) with Copy + ConvertAudio...")
    try:
        # open_engine connects and registers with Pro Tools right
        # away (Client.__init__ is eager), so the whole `with`
        # sits inside this try — a failure here means Pro Tools
        # is not reachable, not a bad import call.
        with open_engine(company_name="GoodePrep",
                         application_name="prep_session.py") as engine:
            return _import_into_engine(engine, units, cfg, report_path,
                                       progress)
    except Exception as exc:
        print(f"ERROR: could not connect to Pro Tools: {exc}")
        print("Is Pro Tools open with a session and scripting "
              "enabled? (Setup > Preferences > Collaboration, or "
              "Preferences > Operation > Scripting in 2026.x)")
        print("The first time this app connects, Pro Tools asks you "
              "to authorize it — allow 'GoodePrep / prep_session.py'.")
        sys.exit(1)


def _execute_import_new_session(
        units: list[tuple[ImportItem, Path]],
        cfg: PrepConfig, results: list[ImportItem],
        report_path: Path | None, new_session: dict,
        progress=None) -> tuple[list, list]:
    """Create a fresh session from a Pro Tools template, then import
    the prepared files into it — all on ONE engine connection.

    new_session: {template_group, template_name, session_name,
    location}. The app only needs the template's NAME (and the
    group folder it sits in, blank for a top-level template) —
    nothing about the template's contents is assumed, read, or
    hardcoded, so any user can point the app at their own template
    and Josh can restructure his without breaking the app. The
    template defines the new session's sample rate / format / I/O
    — the builder's defaults are left alone and the resulting rate
    is verified afterwards by the SRC check in _import_into_engine.

    Pro Tools is launched first when it is not reachable
    (feature 14 — _open_engine_for_new_session): the app opens
    it and waits for the scripting endpoint, then runs the whole
    setup itself. The plain-import flow (_execute_import) does
    NOT do this — it still fails fast when Pro Tools is closed.

    Returns (imported_units, failed_units, selected_track_names).
    Exits (nothing imported) when the template is not found or the
    new session does not become the open session."""
    template_name = new_session["template_name"]
    template_group = new_session.get("template_group", "")
    session_name = sanitize_session_name(new_session["session_name"])
    location = Path(new_session["location"])
    try:
        location.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        print(f"ERROR: could not create session location "
              f"{location}: {exc}")
        sys.exit(1)
    try:
        with _open_engine_for_new_session(cfg, progress) as engine:
            print(f"Creating session '{session_name}' from template "
                  f"'{template_name}'"
                  + (f" (group '{template_group}')" if template_group
                     else " (top-level template)")
                  + f" in {location} ...")
            try:
                engine.create_session_from_template(
                    template_group, template_name, session_name,
                    str(location)).create()
            except Exception as exc:
                print(f"ERROR: could not create a session from "
                      f"template '{template_name}': {_cmd_err(exc)}")
                print("Check the template in Pro Tools: Dashboard > "
                      "Session Templates — pick it from the app's "
                      "template dropdown (the group comes from the "
                      "folder it sits in under Session Templates). "
                      "Nothing was imported.")
                sys.exit(1)
            # The new session should now be the open session — prove
            # it before importing anything into it.
            try:
                actual = engine.session_name()
            except Exception as exc:
                print("ERROR: the session was created but Pro Tools "
                      "did not report an open session: "
                      f"{_cmd_err(exc)}")
                sys.exit(1)
            if normalize(actual) != normalize(session_name):
                print(f"ERROR: created '{session_name}' but the open "
                      f"session is '{actual}' — refusing to import "
                      f"into the wrong session.")
                sys.exit(1)
            return _import_into_engine(
                engine, units, cfg, report_path, progress,
                created_from={"template_name": template_name,
                              "template_group": template_group,
                              "session_name": session_name,
                              "location": str(location)})
    except RuntimeError as exc:
        # Launch failure / wait timeout / py-ptsl missing — the
        # message is already complete.
        print(f"ERROR: {exc}")
        sys.exit(1)
    except Exception as exc:
        print(f"ERROR: could not connect to Pro Tools: {exc}")
        print("Is Pro Tools open with scripting enabled? (Setup > "
              "Preferences > Collaboration, or Preferences > "
              "Operation > Scripting in 2026.x)")
        print("The first time this app connects, Pro Tools asks you "
              "to authorize it — allow 'GoodePrep / prep_session.py'.")
        sys.exit(1)


def execute(items: list[ImportItem], cfg: PrepConfig,
            ffmpeg_cmd: str | None, progress=None,
            new_session: dict | None = None) -> dict:
    """Combine L/R pairs and extract mono channels with ffmpeg, then
    import everything into Pro Tools. Runs only after the preview
    was confirmed (APPLY).

    progress: optional callback (phase, done, total, message) —
    "prepare" while ffmpeg builds combined/mono files, "import"
    while chunks import (see _import_into_engine). The CLI passes
    None and prints as before.

    new_session: optional dict {template_group, template_name,
    session_name, location} — when given, a fresh session is
    created from the template first and the stems import into it.

    Returns {"imported": [ImportItem], "failed": [(ImportItem,
    str)], "selected": [str], "report_path": Path | None} —
    "selected" is the list of new track names left selected in
    Pro Tools (empty if the select step failed)."""
    units: list[tuple[ImportItem, Path]] = []
    to_import = [r for r in items if r.status == "ok"]
    needs_ffmpeg = any(
        (r.pair_with and cfg.pair_mode == "stereo"
         and r.pair_side == "l" and r.status == "ok")
        or r.mono_channel is not None
        for r in to_import)
    if needs_ffmpeg and ffmpeg_cmd is None:
        print("ERROR: L/R combining / mono extraction needs ffmpeg, "
              "and none was found. Install it first "
              "(brew install ffmpeg) or skip the affected files.")
        sys.exit(1)
    work_dir = Path(tempfile.mkdtemp(prefix="prep_import_"))
    used_names: set[str] = set()
    try:
        for idx, r in enumerate(to_import):
            try:
                partner = (next((x for x in items
                                 if str(x.path) == r.pair_with), None)
                           if r.pair_with else None)
                pair_ok = (r.pair_with and cfg.pair_mode == "stereo"
                           and partner is not None
                           and partner.status == "ok")
                if pair_ok:
                    if r.pair_side != "l":
                        r.status = "combined"
                        continue
                    base = re.sub(r"\s+[LRlr]$", "", r.track_name)
                    out_name = safe_filename(base)
                    if out_name in used_names:
                        out_name = safe_filename(base + "_2")
                    used_names.add(out_name)
                    out_path = work_dir / out_name
                    try:
                        combine_stereo_pair(
                            r.path, partner.path, out_path,
                            r.side_channel if r.side_channel is not None
                            else 0,
                            partner.side_channel
                            if partner.side_channel is not None else 1,
                            ffmpeg_cmd or "ffmpeg")
                    except RuntimeError as exc:
                        print(f"ERROR: {exc}")
                        sys.exit(1)
                    r.import_path = out_path
                    r.combined_from = (r.path.name, partner.path.name)
                    r.action = (f"L/R pair -> 1 stereo '{base}' "
                                f"({r.path.name} ch "
                                f"{'L' if r.side_channel == 0 else 'R'} + "
                                f"{partner.path.name} ch "
                                f"{'L' if partner.side_channel == 0 else 'R'})")
                    units.append((r, out_path))
                elif r.mono_channel is not None:
                    out_name = safe_filename(r.track_name)
                    if out_name in used_names:
                        out_name = safe_filename(r.track_name + "_2")
                    used_names.add(out_name)
                    out_path = work_dir / out_name
                    try:
                        extract_mono_channel(r.path, out_path,
                                             r.mono_channel,
                                             ffmpeg_cmd or "ffmpeg")
                    except RuntimeError as exc:
                        print(f"ERROR: {exc}")
                        sys.exit(1)
                    r.import_path = out_path
                    units.append((r, out_path))
                else:
                    r.import_path = r.path
                    units.append((r, r.path))
            finally:
                if progress is not None:
                    progress("prepare", idx + 1, len(to_import),
                             f"Preparing {r.track_name}…")
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        report_path = SCRIPT_DIR / f"prep-report-{stamp}.txt"
        if new_session is not None:
            imported, failed, selected = _execute_import_new_session(
                units, cfg, to_import, report_path, new_session,
                progress)
        else:
            imported, failed, selected = _execute_import(
                units, cfg, to_import, report_path, progress)
        return {"imported": imported, "failed": failed,
                "selected": selected, "report_path": report_path}
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _run_undo_last() -> int:
    """CLI --undo-last: show the latest report, confirm, delete its
    tracks. Returns a process exit code."""
    found = find_latest_report()
    if found is None:
        print("No import report found — nothing to undo.")
        return 1
    path, report = found
    tracks = [e.get("track") for e in report.get("imported", [])
              if e.get("track")]
    print(f"Latest import report: {path}")
    print(f"  Session: {report.get('session', '?')}")
    print(f"  Imported: {report.get('generated_at', '?')}")
    print(f"  Tracks ({len(tracks)}):")
    for name in tracks:
        print(f"    - {name}")
    confirm = input("\nDelete exactly these tracks from the currently "
                    "open session? Type UNDO to confirm, anything else "
                    "to cancel: ")
    if confirm.strip() != "UNDO":
        print("Cancelled — nothing deleted.")
        return 0
    result = undo_import_from_report(report)
    if result["error"]:
        print(f"ERROR: {result['error']}")
        return 1
    if result["deleted"]:
        print(f"Deleted {len(result['deleted'])} track(s) from "
              f"'{result['session']}':")
        for name in result["deleted"]:
            print(f"  - {name}")
    if result["missing"]:
        print(f"{len(result['missing'])} track(s) were already gone "
              f"or could not be deleted:")
        for name in result["missing"]:
            print(f"  - {name}")
    if result["still_present"]:
        print("WARNING — these tracks are still in the session, "
              "delete them by hand:")
        for name in result["still_present"]:
            print(f"  - {name}")
    return 0


def _run_list_templates() -> int:
    """CLI --list-templates: print the discovered templates
    (group + name, one per line) and exit. Exit 0 even when none
    are found — an empty list is information, not an error."""
    templates_dir = default_templates_dir()
    templates = scan_session_templates(templates_dir)
    if not templates:
        print(f"No session templates found in {templates_dir}")
        print("User templates are .ptxt files in ~/Documents/Pro "
              "Tools/Session Templates — factory templates ship "
              "inside the Pro Tools app bundle and are not listed "
              "here. You can still type a template name and group "
              "by hand with --template / --template-group.")
        return 0
    print(f"Session templates in {templates_dir}:")
    for group, name in templates:
        if group:
            print(f"  {group} / {name}")
        else:
            print(f"  {name}  (top-level)")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Import stems into the open Pro Tools session "
                    "(preview first, APPLY to execute).")
    parser.add_argument("stems_dir", nargs="?",
                        help="Folder of stem files (audio files "
                             "anywhere inside, including subfolders) "
                             "or a .zip of stems (extracted + scanned)")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG),
                        help="config.yaml path")
    parser.add_argument("--dry-run", action="store_true",
                        help="Preview only; never connect to Pro Tools")
    parser.add_argument("--last", action="store_true",
                        help="Use the remembered stems folder "
                             "(~/.goode_prep_settings.json)")
    parser.add_argument("--check-session", action="store_true",
                        help="Compare preview track names with the open "
                             "session and warn about duplicates "
                             "(needs Pro Tools open)")
    parser.add_argument("--new-session", default=None, metavar="NAME",
                        help="Create a fresh session with this name "
                             "from a template and import into it")
    parser.add_argument("--template", default=None,
                        help="Template name for --new-session "
                             "(default: remembered, else "
                             "'JG Mix Template')")
    parser.add_argument("--template-group", default=None,
                        help="Template group for --new-session "
                             "(default: remembered, else blank = "
                             "top-level template)")
    parser.add_argument("--session-location", default=None,
                        help="Where to create the new session "
                             "(default: remembered location, else "
                             "current directory)")
    parser.add_argument("--undo-last", action="store_true",
                        help="Delete the tracks from the latest import "
                             "report (asks first, session must match)")
    parser.add_argument("--list-templates", action="store_true",
                        help="List the Pro Tools session templates "
                             "found in ~/Documents/Pro Tools/Session "
                             "Templates (or $PREP_TEMPLATES_DIR) "
                             "and exit")
    args = parser.parse_args(argv)
    if args.undo_last:
        return _run_undo_last()
    if args.list_templates:
        return _run_list_templates()
    settings = load_settings()
    if args.stems_dir is None:
        if args.last:
            remembered = settings.get("last_stems_folder", "")
            if not remembered:
                print("ERROR: no stems folder remembered yet — pass "
                      "a folder (or a .zip) explicitly.")
                return 1
            args.stems_dir = remembered
        else:
            parser.error("stems_dir is required (or --last / "
                         "--undo-last)")
    cfg = PrepConfig(load_yaml(Path(args.config)))
    source = Path(args.stems_dir)
    zip_tmpdir: Path | None = None
    try:
        try:
            stems_dir, zip_tmpdir = resolve_stems_source(source)
        except (FileNotFoundError, ValueError) as exc:
            print(f"ERROR: {exc}")
            return 1
        try:
            items = scan_stems(stems_dir, cfg)
        except FileNotFoundError as exc:
            print(f"ERROR: {exc}")
            return 1
        # Remember the folder that was just used (source path as
        # given — a .zip or a folder).
        update_settings(last_stems_folder=str(source))
        ffmpeg_cmd, ffmpeg_src = resolve_ffmpeg(cfg.ffmpeg_path)
        print(f"ffmpeg: {ffmpeg_src}"
              + (f" ({ffmpeg_cmd})" if ffmpeg_cmd else ""))
        print(f"Stems folder: {stems_dir}")
        analyze_items(items, cfg, ffmpeg_cmd)
        if args.check_session:
            _name, tracks, err = get_open_session_tracks()
            if err is not None:
                print(f"\nSession check unavailable: {err}")
            else:
                flagged = mark_already_in_session(items, tracks or [])
                print(f"\nSession check ({_name}): {flagged} track(s) "
                      f"already in the session (marked in the preview).")
        print("\n== PREVIEW (nothing is imported yet) ==")
        print_plan(items, cfg)
        if args.dry_run:
            # Dry run stops after the preview — it must never prompt
            # for problem resolution (that input() would block
            # forever when stdin is not a terminal).
            print("\n(dry run — nothing imported)")
            return 0
        if any(r.status == "problem" for r in items):
            if not resolve_problems(items):
                print("Aborted.")
                return 1
            print("\n== UPDATED PREVIEW ==")
            print_plan(items, cfg)
        confirm = input("\nType APPLY to import these files into Pro "
                        "Tools, or anything else to cancel: ")
        if confirm.strip() != "APPLY":
            print("Cancelled — nothing imported.")
            return 0
        new_session = None
        if args.new_session:
            new_session = {
                "template_group": (args.template_group
                                   if args.template_group is not None
                                   else settings.get("template_group",
                                                     "")),
                "template_name": (args.template
                                  if args.template is not None
                                  else settings.get("template_name",
                                                    "JG Mix Template")),
                "session_name": args.new_session,
                "location": (args.session_location
                             if args.session_location is not None
                             else settings.get("last_session_location",
                                               "") or str(Path.cwd())),
            }
            update_settings(
                template_name=new_session["template_name"],
                template_group=new_session["template_group"],
                last_session_location=new_session["location"])
        result = execute(items, cfg, ffmpeg_cmd,
                         new_session=new_session)
        if result["failed"]:
            print(f"\nPartial import: {len(result['imported'])} "
                  f"imported, {len(result['failed'])} failed.")
            return 1
        return 0
    finally:
        if zip_tmpdir is not None:
            shutil.rmtree(zip_tmpdir, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
