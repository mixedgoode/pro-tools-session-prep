#!/usr/bin/env python3
"""
prep_session.py — Pro Tools session prep for Josh's mix template.

Does exactly four things, and nothing else:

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
import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG = SCRIPT_DIR / "config.yaml"

AUDIO_EXTS = {".wav", ".aif", ".aiff", ".mp3"}

# Channel-analysis thresholds (see module docstring).
SILENT_PEAK = 0.003        # ~-50 dBFS: below this a channel is silent
DUAL_MONO_RATIO = 0.02     # RMS(L-R)/RMS(signal) below this -> identical
DUAL_MONO_PEAK_RATIO = 0.05  # peak|L-R|/peak below this -> identical

# ---------------------------------------------------------------------------
# Config loading
# ---------------------------------------------------------------------------

def load_yaml(path: Path) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


class PrepConfig:
    """Holds pair mode + filename cleanup. Nothing else is configured:
    the app no longer classifies, routes, or colors anything."""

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


def decide_single(item: ImportItem, probe: dict) -> None:
    """Set action/status for one non-pair file from its probe."""
    item.channels = probe["channels"]
    item.sample_rate = probe["sample_rate"]
    item.ch_peak = probe["ch_peak"]
    item.ch_rms = probe["ch_rms"]
    item.diff_ratio = probe["diff_ratio"]
    item.diff_peak_ratio = probe["diff_peak_ratio"]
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
        decide_single(r, probe)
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
        if r.reason and r.status == "problem":
            print(f"    ! {r.reason}")
        elif r.reason:
            print(f"      {r.reason}")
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


def _execute_import(units: list[tuple[ImportItem, Path]],
                    cfg: PrepConfig, results: list[ImportItem],
                    report_path: Path | None) -> None:
    """Import the prepared files into the open Pro Tools session.

    Units are (item, file) pairs — a file may be the original stem,
    a combined pair WAV, or a mono extract. Uses Import Audio with
    Copy + ConvertAudio ONLY — the script never uses AddAudio/link:
    Josh's rule is stems live in the session folder, converted to
    the session sample rate by Pro Tools itself.

    SRC verification: after import, the sample rate of each copy in
    the session's Audio Files folder is read back and compared with
    the session rate from Pro Tools. A copy that did not convert
    shows as MISMATCH in the report — it is reported, never fixed
    silently.
    """
    # NOTE: the import name is `ptsl`, not `pro_tools_session_lib`
    # (the pip package is called py-ptsl, the module it installs is
    # ptsl), and the engine is opened with the open_engine() context
    # manager — py-ptsl 602.0.1 has no PTSLEngine class and no
    # engine.connect(). The probe script (probe_capabilities.py)
    # uses this exact pattern and it works against Pro Tools.
    try:
        from ptsl import open_engine
        import ptsl.PTSL_pb2 as pt
    except ImportError:
        print("ERROR: py-ptsl is not installed. Install with:")
        print("  ~/venv/bin/python -m pip install py-ptsl==602.0.1")
        sys.exit(1)

    files = [str(f) for _, f in units]
    print(f"Connecting to Pro Tools and importing {len(files)} file(s) "
          f"with Copy + ConvertAudio...")
    session_name = ""
    session_sr: int | None = None
    session_dir: Path | None = None
    imported_track_names: list[str] = []
    try:
        # open_engine connects and registers with Pro Tools right
        # away (Client.__init__ is eager), so the whole `with`
        # sits inside this try — a failure here means Pro Tools
        # is not reachable, not a bad import call.
        with open_engine(company_name="GoodePrep",
                         application_name="prep_session.py") as engine:
            session_name = engine.session_name()
            print(f"Session: {session_name}")
            try:
                session_sr = int(engine.session_sample_rate())
                print(f"Session sample rate: {session_sr} Hz")
            except Exception:
                print("Could not read session sample rate from Pro "
                      "Tools — SRC verification will be skipped.")
            try:
                session_dir = Path(engine.session_path()).parent
            except Exception:
                pass
            try:
                engine.import_audio(
                    files,
                    audio_operations=pt.ConvertAudio,
                    audio_destination=pt.MD_NewTrack,
                    audio_location=pt.ML_SessionStart,
                )
            except Exception as exc:
                print(f"ERROR importing audio: {exc}")
                print("If Pro Tools showed a dialog (e.g. sample rate "
                      "mismatch), the import may not have completed. "
                      "Check the session before re-running.")
                sys.exit(1)
            imported = [r for r, _ in units]
            # Map the new tracks back by name, so the report can list
            # what was actually imported.
            try:
                for t in engine.track_list():
                    if normalize(t.name) in {normalize(r.track_name)
                                             for r in imported}:
                        imported_track_names.append(t.name)
            except Exception:
                pass
    except Exception as exc:
        print(f"ERROR: could not connect to Pro Tools: {exc}")
        print("Is Pro Tools open with a session and scripting "
              "enabled? (Setup > Preferences > Collaboration, or "
              "Preferences > Operation > Scripting in 2026.x)")
        print("The first time this app connects, Pro Tools asks you "
              "to authorize it — allow 'GoodePrep / prep_session.py'.")
        sys.exit(1)
    # SRC verification against the Audio Files copies.
    audio_dir = (session_dir / "Audio Files") if session_dir else None
    lines: list[str] = []
    for r, f in units:
        verdict = "not verified"
        copy_sr: int | None = None
        if audio_dir and audio_dir.is_dir():
            needle = normalize(r.track_name)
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
        src_line = (f"  - {r.track_name}: {r.action}"
                    + (f" (combined from {r.combined_from[0]} + "
                       f"{r.combined_from[1]})" if r.combined_from
                       else "")
                    + f" — {verdict}")
        lines.append(src_line)
    print("\nImported:")
    print("\n".join(lines))
    if imported_track_names:
        print(f"\n{len(imported_track_names)} new track(s) found in "
              f"the session by name.")
    print("\nNext steps: run the SoundFlow script "
          "'Prep_Selected_Tracks__Classify_Move_Route_Color.js' on "
          "the imported tracks to file, route and color them; demo "
          "/ rough tracks are moved onto the REF track by that "
          "script. Mix groups stay manual.")
    if report_path is not None:
        try:
            report = {
                "generated_at": datetime.datetime.now().isoformat(),
                "session": session_name,
                "session_sample_rate": session_sr,
                "imported": [
                    {"file": r.rel_path or r.path.name,
                     "track": r.track_name,
                     "action": r.action,
                     "combined_from": r.combined_from}
                    for r, _ in units],
                "src_verification": lines,
            }
            with open(report_path, "w", encoding="utf-8") as fh:
                json.dump(report, fh, indent=2)
            print(f"\nReport saved to {report_path}")
        except Exception as exc:
            print(f"Could not write report: {exc}")


def execute(items: list[ImportItem], cfg: PrepConfig,
            ffmpeg_cmd: str | None) -> None:
    """Combine L/R pairs and extract mono channels with ffmpeg, then
    import everything into Pro Tools. Runs only after the preview
    was confirmed (APPLY)."""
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
        for r in to_import:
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
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        report_path = SCRIPT_DIR / f"prep-report-{stamp}.txt"
        _execute_import(units, cfg, to_import, report_path)
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Import stems into the open Pro Tools session "
                    "(preview first, APPLY to execute).")
    parser.add_argument("stems_dir", help="Folder of stem files "
                                          "(audio files anywhere inside, "
                                          "including subfolders)")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG),
                        help="config.yaml path")
    parser.add_argument("--dry-run", action="store_true",
                        help="Preview only; never connect to Pro Tools")
    args = parser.parse_args(argv)
    cfg = PrepConfig(load_yaml(Path(args.config)))
    stems_dir = Path(args.stems_dir)
    try:
        items = scan_stems(stems_dir, cfg)
    except FileNotFoundError as exc:
        print(f"ERROR: {exc}")
        return 1
    ffmpeg_cmd, ffmpeg_src = resolve_ffmpeg(cfg.ffmpeg_path)
    print(f"ffmpeg: {ffmpeg_src}"
          + (f" ({ffmpeg_cmd})" if ffmpeg_cmd else ""))
    print(f"Stems folder: {stems_dir}")
    analyze_items(items, cfg, ffmpeg_cmd)
    print("\n== PREVIEW (nothing is imported yet) ==")
    print_plan(items, cfg)
    if args.dry_run:
        # Dry run stops after the preview — it must never prompt for
        # problem resolution (that input() would block forever when
        # stdin is not a terminal).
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
    execute(items, cfg, ffmpeg_cmd)
    return 0


if __name__ == "__main__":
    sys.exit(main())
