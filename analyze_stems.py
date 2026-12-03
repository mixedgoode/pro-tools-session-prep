#!/usr/bin/env python3
"""Spectral analysis for Pro Tools stems -> audio_analysis.json for SoundFlow.

Why this exists
---------------
SoundFlow can only see track *names* — it cannot hear the audio. The
Python side can: it reads the actual stem files on disk, measures a
spectral fingerprint, and writes the verdicts to a JSON sidecar that
the SoundFlow prep script (v3) reads and uses *only* for tracks the
name classifier left low-confidence, ambiguous, or unmatched.

What it can and cannot do (honest scope, Dec 3, 2026)
------------------------------------------------------
Reliable: kick vs sustained bass vs snare vs hat/cymbal. Those differ
in frequency fingerprint — sub-150 Hz energy, spectral centroid,
zero-crossing rate, and whether the sound is isolated thumps or
sustained. That is the whole point: a stem named "boom", "10-REC 14"
or "Hk2" still *sounds* like a kick or a vocal.
Not reliable: lead vocal vs backing vocal, guitar vs synth pad,
piano vs synth, horn vs string. Those need pitch / timbre models,
not a centroid. The analyzer therefore also reports a `family`
("vocal", "drums", "bass", "unknown") — SoundFlow uses the family
to *confirm* a low-confidence vocal default, never to invent a
specific vocal subfolder.
Thresholds are heuristics, not measured against Josh's stems yet.
Every verdict carries its features and confidence, and SoundFlow
only acts on confidence >= 0.80 for an override (tie-breaks at
>= 0.70). Below that the track is still left alone.

No librosa needed: features are computed with numpy + stdlib `wave`
only, so this runs in the same venv as the prep app. Only PCM WAV
(16/24/32-bit) and AIFF are read; other formats are skipped with
a note. L/R pair files are analysed individually — the pair logic
stays in prep_session.py.

Usage
-----
  python3 analyze_stems.py <stems_dir> [-o audio_analysis.json]
  python3 analyze_stems.py ~/Desktop/taco\\ miel\\ stems\\ 105bpm

Output JSON shape:
  {"generated_at": "...", "source_dir": "...",
   "method": "spectral-numpy-v1",
   "tracks": {"<normalized track name>": {
       "file": "10-REC 14.wav", "track_name": "10-REC 14",
       "folder": "KICKS" | null, "family": "drums"|"bass"|"vocal"|"unknown",
       "confidence": 0.82,
       "features": {"centroid_hz": ..., "low_ratio": ..., "zcr": ...,
                    "quiet_frac": ..., "flatness": ...},
       "note": "..."}}}
Keys are the same normalised name SoundFlow uses (lowercase,
separators -> spaces, leading "_ " stripped), so the lookup matches.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import struct
import sys
import wave
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

AUDIO_EXTS = {".wav", ".aif", ".aiff"}
MAX_SECONDS = 30.0
FRAME = 2048
HOP = 1024


def normalize(text: str) -> str:
    text = text.lower()
    text = re.sub(r"[._\-/\\]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def clean_track_name(stem: str) -> str:
    name = re.sub(r"^[_\s]+", "", stem.strip())
    return re.sub(r"[_\s]+$", "", name) or stem


def load_mono(path: Path, max_seconds: float = MAX_SECONDS):
    """Load a PCM WAV/AIFF as mono float32 + sample rate. Returns None if unreadable."""
    try:
        if path.suffix.lower() in (".aif", ".aiff"):
            import aifc
            with aifc.open(str(path), "rb") as f:
                nch, sw, sr, nframes = f.getnchannels(), f.getsampwidth(), f.getframerate(), f.getnframes()
                raw = f.readframes(min(nframes, int(sr * max_seconds)))
        else:
            with wave.open(str(path), "rb") as f:
                nch, sw, sr, nframes = f.getnchannels(), f.getsampwidth(), f.getframerate(), f.getnframes()
                raw = f.readframes(min(nframes, int(sr * max_seconds)))
    except Exception as exc:  # unreadable / unsupported
        print(f"  [skip] {path.name}: could not read ({exc})")
        return None
    if sr == 0 or not raw:
        return None
    if sw == 2:
        y = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    elif sw == 3:
        b = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3).astype(np.int32)
        vals = b[:, 0] | (b[:, 1] << 8) | (b[:, 2] << 16)
        vals = np.where(vals >= 1 << 23, vals - (1 << 24), vals)
        y = vals.astype(np.float32) / float(1 << 23)
    elif sw == 4:
        y = np.frombuffer(raw, dtype="<i4").astype(np.float32) / 2147483648.0
    else:
        return None
    if nch > 1:
        y = y.reshape(-1, nch).mean(axis=1)
    if len(y) == 0:
        return None
    # Peak-normalise so level differences don't move the features.
    peak = float(np.max(np.abs(y))) or 1.0
    return y / peak, sr


def features(y: np.ndarray, sr: int) -> dict:
    """Per-frame spectral features, averaged over ACTIVE frames only.

    Frames quieter than 10% of the peak RMS are silence between hits
    and are excluded from the averages. Including them poisons the
    measurement: a zero frame's spectrum is flat, so its centroid is
    the spectrum mean (~11 kHz) and its zero-crossing rate is 0 — a
    sparse kick stem (83% quiet frames) read as centroid 4924 Hz
    and zcr 0.002, i.e. bright noise instead of a kick (found Dec 3
    while wiring this into the prep app). quiet_frac still measures
    the fraction of quiet frames over ALL frames — it's a feature in
    its own right, and the kick rule uses it.
    """
    window = np.hanning(FRAME)
    freqs = np.fft.rfftfreq(FRAME, 1.0 / sr)
    # First pass: per-frame RMS, to find the active frames.
    frames = []
    for start in range(0, max(1, len(y) - FRAME + 1), HOP):
        frame = y[start:start + FRAME]
        if len(frame) < FRAME:
            break
        frames.append(frame)
    if not frames:
        return {}
    rmss_all = np.array([float(np.sqrt(np.mean(f ** 2))) for f in frames])
    peak_rms = float(rmss_all.max()) or 1.0
    quiet_frac = float(np.mean(rmss_all < 0.3 * peak_rms))
    active = [f for f, r in zip(frames, rmss_all) if r >= 0.1 * peak_rms]
    if not active:
        return {}
    centroids, zcrs, flats, rmss = [], [], [], []
    low_e, total_e, high_e = 0.0, 0.0, 0.0
    for frame in active:
        frame = frame * window
        spec = np.abs(np.fft.rfft(frame)) + 1e-12
        mag_sum = float(spec.sum())
        centroids.append(float((freqs * spec).sum() / mag_sum))
        # Zero-crossing rate on the time-domain frame.
        zcrs.append(float(np.mean(np.abs(np.diff(np.sign(frame)))) / 2.0))
        # Spectral flatness: geometric / arithmetic mean (0 = tonal, 1 = noisy).
        flats.append(float(np.exp(np.mean(np.log(spec))) / np.mean(spec)))
        rmss.append(float(np.sqrt(np.mean(frame ** 2))))
        low_e += float(spec[freqs < 150].sum())
        high_e += float(spec[freqs > 5000].sum())
        total_e += mag_sum
    if not centroids:
        return {}
    return {
        "centroid_hz": round(float(np.mean(centroids)), 1),
        "zcr": round(float(np.mean(zcrs)), 4),
        "flatness": round(float(np.mean(flats)), 3),
        "low_ratio": round(low_e / (total_e or 1.0), 3),
        "high_ratio": round(high_e / (total_e or 1.0), 3),
        "quiet_frac": round(quiet_frac, 3),
        "rms_mean": round(float(np.mean(rmss)), 4),
    }


def classify(feat: dict) -> tuple[str | None, str, float, str]:
    """(folder, family, confidence, note) from features. See header for scope."""
    if not feat:
        return None, "unknown", 0.0, "no features — could not analyse"
    c = feat["centroid_hz"]
    low = feat["low_ratio"]
    high = feat["high_ratio"]
    zcr = feat["zcr"]
    quiet = feat["quiet_frac"]
    flat = feat["flatness"]

    # Isolated low thumps: kick. Sustained low end: bass.
    if c < 350 and low > 0.55 and quiet > 0.4:
        return "KICKS", "drums", 0.82, f"isolated low thumps (centroid {c:.0f} Hz, low {low:.2f}, quiet {quiet:.2f})"
    if c < 300 and low > 0.40:
        return "BASS BUS", "bass", 0.78, f"sustained low end (centroid {c:.0f} Hz, low {low:.2f})"
    # Low-mid thump, less sub than a kick, more sustain than a hit: tom.
    if 150 <= c < 450 and 0.25 <= low <= 0.55 and quiet > 0.3:
        return "TOMS", "drums", 0.70, f"low-mid thump (centroid {c:.0f} Hz, low {low:.2f})"
    # Bright + noisy with most energy above 5 kHz: hat / cymbal.
    # The high_ratio check matters: a snare is also bright and noisy,
    # but its energy sits in the midrange (high_ratio ~0.3-0.4), while
    # hats/crashes are mostly >5 kHz (high_ratio ~0.7-0.9).
    if c > 5000 and zcr > 0.12 and high > 0.5:
        return "CYMBALS", "drums", 0.82, f"bright, noisy (centroid {c:.0f} Hz, zcr {zcr:.3f}, high {high:.2f})"
    # Mid, noisy burst: snare family (snare/clap are spectrally close —
    # the note says so; SoundFlow only uses this as a tie-break).
    if 800 <= c <= 6000 and zcr > 0.08:
        return "SNARES", "drums", 0.78, f"noisy mid burst (centroid {c:.0f} Hz, zcr {zcr:.3f}) — snare/clap family"
    # Short bright percussive hits that are not quite cymbals.
    if 3000 < c <= 5000 and zcr > 0.10 and quiet > 0.4:
        return "PERCS", "drums", 0.70, f"short bright hits (centroid {c:.0f} Hz, zcr {zcr:.3f})"
    # Tonal, sustained, midrange, low noise: vocal-like (family only —
    # never a specific vocal folder; lead vs BGV cannot be told apart).
    if flat < 0.15 and 300 <= c <= 2500 and zcr < 0.06 and quiet < 0.3:
        return None, "vocal", 0.75, f"tonal, sustained midrange (centroid {c:.0f} Hz, flatness {flat:.2f}) — vocal family only"
    return None, "unknown", 0.0, f"no confident match (centroid {c:.0f} Hz, low {low:.2f}, high {high:.2f}, zcr {zcr:.3f})"


def analyse_file(path: Path) -> dict | None:
    loaded = load_mono(path)
    if loaded is None:
        return None
    y, sr = loaded
    feat = features(y, sr)
    folder, family, conf, note = classify(feat)
    track_name = clean_track_name(path.stem)
    return {
        "file": path.name,
        "track_name": track_name,
        "folder": folder,
        "family": family,
        "confidence": conf,
        "features": feat,
        "note": note,
    }


def scan_stems(stems_dir: Path) -> list[Path]:
    files = sorted(
        (p for p in stems_dir.rglob("*") if p.is_file() and p.suffix.lower() in AUDIO_EXTS),
        key=lambda p: p.name.lower(),
    )
    # Skip ffmpeg-combined temp files and the demo (handled elsewhere).
    return [p for p in files if "combined" not in p.name.lower()]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("stems_dir", type=Path, help="Folder containing stem files (scanned recursively)")
    ap.add_argument("-o", "--out", type=Path, default=None,
                    help="Output JSON path (default: audio_analysis.json in the stems dir)")
    ap.add_argument("--seconds", type=float, default=MAX_SECONDS,
                    help="Seconds of audio to analyse per file (default 30)")
    args = ap.parse_args(argv)

    if not args.stems_dir.is_dir():
        print(f"Not a directory: {args.stems_dir}")
        return 2
    out = args.out or (args.stems_dir / "audio_analysis.json")
    files = scan_stems(args.stems_dir)
    print(f"Analysing {len(files)} file(s) in {args.stems_dir} ...")

    tracks: dict[str, dict] = {}
    for path in files:
        result = analyse_file(path)
        if result is None:
            continue
        key = normalize(result["track_name"])
        tracks[key] = result
        verdict = result["folder"] or result["family"]
        print(f"  {path.name:38} -> {verdict} ({result['confidence']:.2f})  {result['note']}")

    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source_dir": str(args.stems_dir),
        "method": "spectral-numpy-v1",
        "tracks": tracks,
    }
    with open(out, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
    n_conf = sum(1 for t in tracks.values() if t["confidence"] >= 0.80)
    print(f"\nWrote {out} — {len(tracks)} tracks, {n_conf} with confidence >= 0.80")
    print("SoundFlow v3 reads this file; set AUDIO_ANALYSIS_PATH in the script to this path.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
