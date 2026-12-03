#!/usr/bin/env python3
"""
prep_session.py — Pro Tools session prep for Josh's mix template.

Scans a folder of stems, matches each file to a routing folder in the
template (config.yaml), prints a full preview plan, and does NOTHING to
Pro Tools until you type APPLY. Then it imports the stems as new tracks,
sets each track's color, and prints a verification report naming any
mismatch. Folder moves and mix-group assignments are NOT doable via
PTSL (see below) — the report lists the exact manual steps for those.

WHAT IS VERIFIED (from py-ptsl 602.0.1 source, PTSL 2026 protobuf):
  * Import audio as new tracks: Engine.import_audio() -> CId_Import with
    import_type=IType_Audio. Confirmed by py-ptsl's own test
    (tests/test_engine.py::test_import_audio_sends_audio_import_type).
    Called with audio_operations=ConvertAudio: this is Pro Tools'
    actual Import Audio function with Copy + convert to the session's
    sample rate/format — the same Add/Copy/Convert choice as the
    File > Import > Audio dialog. Evidence: the SoundFlow forum
    (a script driving the same PTSL Import command) reports AddAudio
    links the file and plays at the wrong speed when the sample rate
    differs, while ConvertAudio (or Default) fixes the sample rate
    via Pro Tools' "Processing Audio" conversion; the Pro Tools
    Reference Guide likewise says files at a different sample rate
    must be converted or they play back at the wrong speed/pitch.
    AddAudio is NEVER used here (Josh requires Copy, not link).
    TODO: confirm live with probe_capabilities.py --import-test,
    which imports a test file and checks the copy in the session's
    Audio Files folder for the session sample rate.
  * L/R pairs are combined BEFORE import with ffmpeg (see
    combine_stereo_pair): left channel from the L file + right
    channel from the R file -> one true stereo WAV, then imported
    with ConvertAudio like any other stem. Set pair_detection.mode
    to "two-mono" in config.yaml to keep pairs separate instead.
  * Read track list + folder + color: Engine.track_list() returns Track
    objects with .name, .type, .id, .index, .color, .parent_folder_name,
    .parent_folder_id. Verification of folder membership uses
    .parent_folder_name.
  * Set track color: CId_SetTrackColor exists in the PTSL protocol
    ({track_ids, track_names, color_index} -> {success_count}) and
    CId_GetColorPalette (CPTarget_Tracks) lists the palette. py-ptsl's
    Engine does NOT wrap either, so this script defines the op classes
    itself via ptsl.ops.Operation (which infers the command id from the
    class name — the same mechanism py-ptsl's own ops use).
  * Set track output: CId_SetTrackMainOutputAssignments exists
    ({track_ids, track_names, signalpath_ids}), but there is NO PTSL
    command to list existing signal paths, so the bus-path ids cannot
    be resolved from the API alone. This script does NOT call it.
    (CORRECTED Dec 2, 2026: an earlier version of this docstring
    claimed a track's output follows its folder automatically once
    dragged in. Josh reported live that it does NOT — the stem
    folders may be Basic folders, not Routing folders, and their
    type was never verified. Until that is confirmed, the report
    lists the output to set per track, and this command is worth
    revisiting — see README TODO #3.)

WHAT PTSL CANNOT DO (full 138-command enum checked Dec 2, 2026):
  * Move a track into a routing folder. No such command exists.
  * Assign a track to a mix group (Lead Vox / BGVs). Only clip groups
    exist in PTSL, not mix groups.
  * Read back a track's output assignment. Track has no output field;
    GetTrackControlInfo only covers volume/pan/mute/plugin params.
  Workarounds: folder moves + outputs are done by move_via_ui.py +
  hammerspoon_move.lua — Hammerspoon (free, macOS Accessibility) drives
  Pro Tools' own menus: right-click a selected track's nameplate ->
  "Move to..." -> folder, and click the Mix-window output selector ->
  pick the bus by name. No drag, no signal-path id needed. The move
  plan is written automatically after each import
  (prep-move-plan-<stamp>.json next to the report). Run
  move_via_ui.py --diagnose FIRST and paste the dump back before a real
  run — the AX selectors are written from forum evidence, not a live
  dump of the session yet. See README.md.

NOT TESTED LIVE: Pro Tools is not installed on the machine this was
written on. Run probe_capabilities.py first on the Mac with the
template open — it tests the risky calls on a throwaway track.

USAGE
  python3 prep_session.py /path/to/stems [--config config.yaml]
                                        [--aliases aliases.yaml]
                                        [--audio-analysis]
                                        [--no-spectral-analysis]
                                        [--dry-run]
  * Preview first, always. Type APPLY at the prompt to execute.
  * Spectral analysis (numpy, analyze_stems.py) runs automatically on
    unclear stems only — unmatched, tied, or low-confidence names.
    A clear name always wins; audio can only rescue/override at
    >= 0.80 or break a tie at >= 0.70, and every audio-assisted row
    stays flagged for review in the preview. --no-spectral-analysis
    turns it off (name-only). The verdicts are written to
    audio_analysis.json next to the stems AND copied to
    ~/Downloads/pro-tools-session-prep/audio_analysis.json, where
    the SoundFlow v3 prep script reads them.
  * --audio-analysis enables the librosa stub (best-effort, see below)
    for the manual 'audio' option in the preview prompt.
  * --dry-run stops after the preview (no Pro Tools connection).

REQUIREMENTS
  pip install py-ptsl==602.0.1 pyyaml numpy
  ffmpeg for L/R stereo pairs: system ffmpeg (brew install ffmpeg),
  or pip install imageio-ffmpeg — its static binary is bundled in
  the packaged .app, so the app needs no separate ffmpeg install.
  Optional (manual 'audio' prompt only): pip install librosa
  Pro Tools 2022.12+ Studio/Ultimate with scripting enabled, session open.
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG = SCRIPT_DIR / "config.yaml"
DEFAULT_ALIASES = SCRIPT_DIR / "aliases.yaml"

AUDIO_EXTS = {".wav", ".aif", ".aiff", ".mp3"}
AUDIO_ANALYSIS_CONFIDENCE = 0.70  # below this, analysis results are ignored

# Spectral analysis (numpy, via analyze_stems.py) — mirrors the
# SoundFlow v3 script's rules: a clear name always wins; audio only
# rescues an unmatched name or overrides a low-confidence default at
# >= 0.80, and only breaks a keyword tie at >= 0.70 (and only to a
# folder that was already tied).
SPECTRAL_OVERRIDE_MIN = 0.80
SPECTRAL_TIEBREAK_MIN = 0.70
# Where the SoundFlow v3 prep script looks first for audio_analysis.json.
SOUNDFLOW_ANALYSIS_DIR = Path.home() / "Downloads" / "pro-tools-session-prep"
SOUNDFLOW_ANALYSIS_PATH = SOUNDFLOW_ANALYSIS_DIR / "audio_analysis.json"

# ---------------------------------------------------------------------------
# Config loading
# ---------------------------------------------------------------------------

def load_yaml(path: Path) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


class PrepConfig:
    """Holds the folder map, hints, unknowns and special-file rules."""

    def __init__(self, raw: dict):
        self.raw = raw
        self.folders = {
            f["name"]: f
            for f in raw.get("folders", [])
            if f.get("receives_stems")
        }
        self.never_targets = set(raw.get("never_stem_targets", []))
        self.folder_hints = raw.get("folder_hints", [])
        # Folders whose keywords are matched globally, even when a
        # containing-folder hint narrows the candidates — printed FX can
        # arrive inside any subfolder (a printed reverb in TM vocals
        # still belongs in SENT VFX).
        self.global_folders = set(raw.get("global_keyword_folders", []))
        self.special_files = raw.get("special_files", [])
        self.known_unknowns = [
            (re.compile(u["pattern"], re.IGNORECASE), u["note"])
            for u in raw.get("known_unknowns", [])
        ]
        # Low-confidence defaults: patterns that get a folder anyway,
        # but flagged for review before import (see match_file).
        self.low_conf_defaults = [
            (re.compile(d["pattern"], re.IGNORECASE),
             d["folder"], d["note"])
            for d in raw.get("low_confidence_defaults", [])
        ]
        pair_cfg = raw.get("pair_detection", {})
        self.pair_mode = pair_cfg.get("mode", "stereo")
        if self.pair_mode not in ("stereo", "two-mono"):
            raise ValueError(
                f"pair_detection.mode must be 'stereo' or 'two-mono', "
                f"got {self.pair_mode!r}")
        # ffmpeg command for combining L/R pairs (mode "stereo").
        self.ffmpeg_path = pair_cfg.get("ffmpeg_path", "ffmpeg")
        cleanup = raw.get("filename_cleanup", {})
        self.strip_leading = cleanup.get("strip_leading_prefix", "_ ")
        self.strip_trailing = cleanup.get("strip_trailing", "_")

    def folder(self, name: str) -> dict | None:
        return self.folders.get(name)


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
    prefix = cfg.strip_leading.strip("_ ").strip()
    # Strip any leading run of "_" / spaces (covers "_ ", "_", "__ ").
    name = re.sub(r"^[_\s]+", "", name)
    if cfg.strip_trailing:
        name = re.sub(r"[_\s]+$", "", name)
    return name or stem


def tokens(normalized: str) -> list[str]:
    return normalized.split(" ") if normalized else []


# ---------------------------------------------------------------------------
# Matching
# ---------------------------------------------------------------------------

class MatchResult:
    def __init__(self, path: Path, parent_dir: str):
        self.path = path
        self.parent_dir = parent_dir
        self.stem = path.stem
        self.track_name = ""          # filled by caller
        self.norm = normalize(self.stem)
        self.folder: str | None = None
        self.status = "unmatched"     # ok | ambiguous | conflict | flagged
                                      # | special | skipped
        self.reason = ""
        self.score = 0
        self.alternatives: list[str] = []
        self.pair_with: str | None = None
        self.group: str | None = None
        self.color: str | None = None
        # L/R pair bookkeeping (set by detect_pairs).
        self.pair_side: str | None = None   # "l" or "r"
        self.pair_base: str | None = None   # normalized base name
        # Import-time fields. import_path defaults to the stem file;
        # for a stereo-combined pair it is the ffmpeg-combined WAV.
        self.import_path: Path | None = None
        # (L filename, R filename) when this track was combined.
        self.combined_from: tuple[str, str] | None = None
        # True when the folder is a low-confidence default: routed, but
        # the user must confirm or move it in the preview before import.
        self.needs_review: bool = False
        # True only when the folder came from a spectral audio verdict
        # (rescue / override / tie-break). Keeping such a row in the
        # preview saves it to aliases.yaml, like the manual 'audio'
        # flow does — the folder was earned by the audio, not the name.
        self.audio_suggested: bool = False

    def apply_folder(self, cfg: PrepConfig):
        if self.folder:
            f = cfg.folder(self.folder)
            if f:
                self.group = f.get("group")
                self.color = f.get("color")


def keyword_score(norm: str, keywords: list[str]) -> int:
    """Score a normalized name against one folder's keywords.

    Exact token match = 2, multi-word phrase = 3, substring of a token
    = 1 — but only for keywords of 4+ chars. Short keywords ("tom",
    "ac", "sd", "rm", "ep", "oh") are exact-token only, so "tom" never
    fires inside "custom" and "ac" never fires inside "acoustic" (that
    one is covered by its own keyword anyway). Phrases outscore single
    tokens, so "sample vox" beats plain "vox" and "bass drum" beats
    plain "bass".
    """
    toks = set(tokens(norm))
    score = 0
    for kw in keywords:
        kw_norm = normalize(str(kw))
        if not kw_norm:
            continue
        if " " in kw_norm:
            if kw_norm in norm:
                score += 3
        elif len(kw_norm) <= 3:
            if kw_norm in toks:
                score += 2
        else:
            if kw_norm in toks:
                score += 2
            elif any(kw_norm in t for t in toks):
                score += 1
    return score


def parent_hint(norm_parent: str, cfg: PrepConfig) -> list[str] | None:
    """Return the hinted folder family for a containing-folder name."""
    for hint in cfg.folder_hints:
        for kw in hint.get("keywords", []):
            if normalize(str(kw)) in norm_parent:
                return list(hint.get("folders", []))
    return None


def match_file(path: Path, cfg: PrepConfig, aliases: dict,
               use_audio_analysis: bool = False) -> MatchResult:
    """Match one stem file to a folder. Never guesses silently."""
    parent = path.parent.name
    res = MatchResult(path, parent)
    res.track_name = clean_track_name(path.stem, cfg)
    norm = res.norm
    norm_parent = normalize(parent)

    # 1. Learned aliases first — the user has already decided these.
    exact = (aliases.get("exact") or {})
    if norm in exact:
        res.folder = exact[norm]
        res.status = "ok"
        res.reason = "alias (exact filename)"
        res.apply_folder(cfg)
        return res
    for tok, folder in (aliases.get("tokens") or {}).items():
        if normalize(str(tok)) in tokens(norm):
            res.folder = folder
            res.status = "ok"
            res.reason = f"alias (token '{tok}')"
            res.apply_folder(cfg)
            return res

    # 2. Low-confidence defaults — a folder is assigned, but flagged
    # for review in the preview so Josh can move the file before import.
    # (Dec 2: unclear/unnamed vocal stems default to the TOP of BGV BUS.)
    for pattern, folder, note in cfg.low_conf_defaults:
        if pattern.search(norm):
            res.folder = folder
            res.status = "ok"
            res.needs_review = True
            res.reason = note
            res.apply_folder(cfg)
            return res

    # 3. Known unknowns — flagged with their note, never auto-routed.
    for pattern, note in cfg.known_unknowns:
        if pattern.search(norm):
            res.status = "flagged"
            res.reason = note
            return res

    # 4. Special files (demo / rough / reference) -> REF track, manual.
    for rule in cfg.special_files:
        if any(normalize(str(kw)) in tokens(norm)
               for kw in rule.get("keywords", [])):
            res.status = "special"
            res.reason = rule.get("note", "special file")
            return res

    # 5. Keyword rules, narrowed by the containing-folder hint — except
    # global folders (printed FX), whose keywords are always considered:
    # a printed reverb can arrive inside TM vocals and still belongs
    # in SENT VFX.
    family = parent_hint(norm_parent, cfg)
    candidates = cfg.folders
    if family:
        candidates = {n: f for n, f in cfg.folders.items()
                      if n in family or n in cfg.global_folders}

    scored = sorted(
        ((keyword_score(norm, f.get("keywords", [])), name)
         for name, f in candidates.items()),
        reverse=True,
    )
    best_score, best_name = scored[0] if scored else (0, None)
    second_score = scored[1][0] if len(scored) > 1 else 0

    if best_score == 0:
        res.status = "unmatched"
        res.reason = (
            f"no keyword matched"
            + (f" within '{parent}' family" if family else "")
        )
        return res
    if best_score == second_score:
        tied = [n for s, n in scored if s == best_score]
        res.status = "ambiguous"
        res.reason = f"keywords tie between {', '.join(tied)}"
        res.alternatives = tied
        return res

    # Conflict check: the filename's best match (globally) is outside
    # both the hinted family AND the global folders — either strictly
    # better, or tied at the top with such a folder. A human must decide.
    if family:
        global_scored = sorted(
            ((keyword_score(norm, f.get("keywords", [])), name)
             for name, f in cfg.folders.items()),
            reverse=True,
        )
        g_score = global_scored[0][0]
        g_winners = [n for s, n in global_scored if s == g_score]
        outside = [n for n in g_winners
                   if n not in family and n not in cfg.global_folders]
        if outside and g_score >= best_score:
            res.status = "conflict"
            res.reason = (
                f"folder '{parent}' suggests {best_name}, but filename "
                f"also matches {', '.join(outside)} — needs a human call"
            )
            res.alternatives = [best_name] + outside
            return res

    res.folder = best_name
    res.score = best_score
    res.status = "ok"
    if best_name in cfg.global_folders:
        res.reason = f"keywords ({best_score} pts, global)"
    else:
        res.reason = (
            f"keywords ({best_score} pts)"
            + (f" within '{parent}' family" if family else "")
        )
    res.apply_folder(cfg)
    return res


def detect_pairs(results: list[MatchResult]) -> None:
    """Detect L/R pairs (e.g. 'ac g L' / 'ac g R') sharing a base name
    in the same folder. How a pair is treated depends on
    pair_detection.mode in config.yaml: 'stereo' (decided Dec 2) means
    the pair is combined into one true stereo WAV with ffmpeg before
    import (see combine_stereo_pair); 'two-mono' keeps them as two
    mono tracks. Either way PTSL imports both files — it cannot
    combine two mono files into one stereo track on import."""
    by_base: dict[tuple[str, str], list[MatchResult]] = {}
    for r in results:
        toks = tokens(r.norm)
        if toks and toks[-1] in ("l", "r"):
            base = " ".join(toks[:-1])
            by_base.setdefault((r.parent_dir, base), []).append(r)
    for (parent_dir, base), group in by_base.items():
        sides = {tokens(r.norm)[-1]: r for r in group}
        if "l" in sides and "r" in sides:
            sides["l"].pair_with = sides["r"].path.name
            sides["r"].pair_with = sides["l"].path.name
            sides["l"].pair_side = "l"
            sides["r"].pair_side = "r"
            sides["l"].pair_base = base
            sides["r"].pair_base = base


# ---------------------------------------------------------------------------
# Stereo combining (ffmpeg)
# ---------------------------------------------------------------------------

def resolve_ffmpeg(ffmpeg_cmd: str = "ffmpeg") -> tuple[str | None, str]:
    """Find an ffmpeg binary to use for L/R pair combining.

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


def combine_stereo_pair(l_path: Path, r_path: Path, out_path: Path,
                        ffmpeg_cmd: str = "ffmpeg") -> Path:
    """Combine an L/R pair into one true stereo WAV.

    Each input is a stereo WAV carrying audio on only one side (L file:
    left channel only; R file: right channel only). Takes the left
    channel from the L file and the right channel from the R file.
    Output is 24-bit PCM at the L file's sample rate; if the two files
    have different sample rates ffmpeg resamples the R file to match
    (verified Dec 2). Pro Tools' ConvertAudio SRCs to the session rate
    on import anyway.

    Raises RuntimeError with ffmpeg's error output if combining fails —
    never silently imports the two files as separate tracks instead.
    """
    cmd = [
        ffmpeg_cmd, "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(l_path), "-i", str(r_path),
        "-filter_complex",
        "[0:a]pan=mono|c0=c0[lo];[1:a]pan=mono|c0=c1[ro];"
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


# ---------------------------------------------------------------------------
# Audio analysis stub (BEST-EFFORT, experimental, disabled by default)
# ---------------------------------------------------------------------------

def classify_by_audio(path: Path, threshold: float = AUDIO_ANALYSIS_CONFIDENCE):
    """Guess a folder from the audio itself (e.g. 'boom' == kick).

    BEST-EFFORT ONLY. Spectral heuristics, thresholds are guesses, not
    measured against Josh's stems. Returns (folder, confidence, detail)
    or None. Only called with --audio-analysis and only if librosa is
    installed; anything below `threshold` is ignored by the caller.
    """
    try:
        import librosa
        import numpy as np
    except ImportError:
        print("  [audio analysis] librosa not installed — skipping "
              "(pip install librosa)")
        return None
    try:
        y, sr = librosa.load(str(path), sr=22050, mono=True, duration=30)
    except Exception as exc:  # unreadable / unsupported file
        print(f"  [audio analysis] could not read {path.name}: {exc}")
        return None
    if len(y) == 0:
        return None
    centroid = float(librosa.feature.spectral_centroid(y=y, sr=sr).mean())
    zcr = float(librosa.feature.zero_crossing_rate(y).mean())
    spec = np.abs(librosa.stft(y))
    freqs = librosa.fft_frequencies(sr=sr)
    low_energy = float(spec[freqs < 150].sum())
    total_energy = float(spec.sum()) or 1.0
    low_ratio = low_energy / total_energy
    rms = librosa.feature.rms(y=y)[0]
    quiet_frac = float((rms < 0.3 * (rms.max() or 1.0)).mean())
    detail = (f"centroid={centroid:.0f}Hz low_ratio={low_ratio:.2f} "
              f"zcr={zcr:.3f} quiet_frac={quiet_frac:.2f}")
    if centroid < 350 and low_ratio > 0.55 and quiet_frac > 0.4:
        return ("KICKS", 0.72, detail)       # isolated low thumps
    if centroid < 300 and low_ratio > 0.40:
        return ("BASS BUS", 0.70, detail)    # sustained low end
    if 800 <= centroid <= 3000 and zcr > 0.08:
        return ("SNARES", 0.70, detail)      # noisy mid burst
    if centroid > 5000 and zcr > 0.12:
        return ("CYMBALS", 0.72, detail)     # bright, noisy
    return None


# ---------------------------------------------------------------------------
# Spectral analysis (numpy, analyze_stems.py) — automatic, weak names only
# ---------------------------------------------------------------------------

def _load_analyzer():
    """Import analyze_stems (numpy). Returns the module, or None.

    Graceful by design: if numpy is missing (or analyze_stems.py
    wasn't bundled into the .app), prints one clear line and the app
    just runs name-only — never crashes the preview.
    """
    if str(SCRIPT_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPT_DIR))
    try:
        import analyze_stems
        return analyze_stems
    except ImportError as exc:
        if getattr(exc, "name", None) == "numpy":
            print("  [audio analysis] numpy not installed — audio "
                  "analysis skipped (pip install numpy to enable)")
        elif getattr(exc, "name", None) == "analyze_stems":
            print("  [audio analysis] analyze_stems.py not found — "
                  "audio analysis skipped")
        else:
            print(f"  [audio analysis] unavailable ({exc}) — skipped")
        return None


def _write_analysis_json(payload: dict, path: Path) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)


def _apply_spectral_verdict(r: MatchResult, verdict: dict,
                            cfg: PrepConfig) -> None:
    """Apply one analyzer verdict to a weak MatchResult, SoundFlow-v3
    rules. Only ever called on files the name classifier left
    unmatched, tied (ambiguous / conflict), or low-confidence —
    clear name wins are never passed in. Every applied verdict stays
    needs_review, so APPLY still waits for an explicit confirm."""
    folder = verdict.get("folder")
    family = verdict.get("family")
    conf = verdict.get("confidence", 0.0)
    note = verdict.get("note", "")

    if r.status == "unmatched":
        if folder and conf >= SPECTRAL_OVERRIDE_MIN:
            r.folder = folder
            r.status = "ok"
            r.needs_review = True
            r.audio_suggested = True
            r.reason = (f"audio analysis suggests {folder} "
                        f"(confidence {conf:.2f}; {note}) — confirm or "
                        f"move before import")
            r.apply_folder(cfg)
        elif folder:
            r.reason += (f" (audio suggested {folder}, {conf:.2f} — "
                         f"below the {SPECTRAL_OVERRIDE_MIN:.2f} bar, "
                         f"left alone)")
        elif family == "vocal" and conf >= SPECTRAL_TIEBREAK_MIN:
            r.reason += (f" (audio: vocal family, {conf:.2f} — not "
                         f"specific enough to file)")
        return

    if r.status in ("ambiguous", "conflict"):
        if folder and conf >= SPECTRAL_TIEBREAK_MIN \
                and folder in r.alternatives:
            r.folder = folder
            r.status = "ok"
            r.needs_review = True
            r.audio_suggested = True
            r.reason = (f"audio analysis breaks the tie: {folder} "
                        f"(confidence {conf:.2f}; {note}) — confirm or "
                        f"move before import")
            r.apply_folder(cfg)
        elif folder:
            r.reason += (f" (audio suggested {folder}, {conf:.2f} — "
                         f"not one of the tied folders, left alone)")
        elif family == "vocal" and conf >= SPECTRAL_TIEBREAK_MIN:
            r.reason += f" (audio: vocal family, {conf:.2f})"
        return

    # Low-confidence default (status ok + needs_review): audio may
    # override it at >= 0.80, or confirm it (same folder / vocal
    # family). The row stays flagged for review either way.
    if r.needs_review:
        if folder and conf >= SPECTRAL_OVERRIDE_MIN \
                and folder != r.folder:
            old = r.folder
            r.folder = folder
            r.audio_suggested = True
            r.reason = (f"audio analysis overrides the low-confidence "
                        f"default ({old} -> {folder}, confidence "
                        f"{conf:.2f}; {note}) — confirm or move before "
                        f"import")
            r.apply_folder(cfg)
        elif folder and folder == r.folder \
                and conf >= SPECTRAL_TIEBREAK_MIN:
            r.reason += f" (audio agrees: {folder}, {conf:.2f})"
        elif family == "vocal" and conf >= SPECTRAL_TIEBREAK_MIN:
            r.reason += (f" (audio confirms vocal family, "
                         f"{conf:.2f})")
        elif folder:
            r.reason += (f" (audio suggested {folder}, {conf:.2f} — "
                         f"below the {SPECTRAL_OVERRIDE_MIN:.2f} bar, "
                         f"default kept)")


def apply_spectral_analysis(results: list[MatchResult], cfg: PrepConfig,
                            stems_dir: Path,
                            enabled: bool = True) -> dict | None:
    """Run the numpy spectral analyzer on the weak files only — the
    ones the name classifier left unmatched, tied (ambiguous /
    conflict), or low-confidence — and apply its verdicts the same
    way the SoundFlow v3 script does. Clear name wins are never
    analysed: a clear name always wins.

    Returns the JSON payload dict that was written, or None when
    nothing was analysed / numpy is missing. Writes
    audio_analysis.json next to the stems folder AND a copy to
    ~/Downloads/pro-tools-session-prep/audio_analysis.json (the first
    path SoundFlow v3 checks), and prints both paths.
    """
    if not enabled:
        return None
    weak = [r for r in results
            if r.status in ("unmatched", "ambiguous", "conflict")
            or r.needs_review]
    if not weak:
        print("  [audio analysis] no unclear stems — nothing to analyse.")
        return None
    analyzer = _load_analyzer()
    if analyzer is None:
        return None
    print(f"  [audio analysis] analysing {len(weak)} unclear stem(s) "
          f"with spectral analysis (numpy)…")
    tracks: dict[str, dict] = {}
    for r in weak:
        try:
            verdict = analyzer.analyse_file(r.path)
        except Exception as exc:  # one bad file must not kill the preview
            print(f"  [audio analysis] {r.path.name}: skipped ({exc})")
            continue
        if verdict is None:
            continue  # unreadable / unsupported format (e.g. mp3)
        # Same key the analyzer's own JSON uses: the normalised track
        # name SoundFlow looks up.
        key = analyzer.normalize(verdict["track_name"])
        tracks[key] = verdict
        _apply_spectral_verdict(r, verdict, cfg)
    if not tracks:
        print("  [audio analysis] no stems could be analysed.")
        return None
    payload = {
        "generated_at": datetime.datetime.now(
            datetime.timezone.utc).isoformat(),
        "source_dir": str(stems_dir),
        "method": "spectral-numpy-v1",
        "tracks": tracks,
    }
    out = Path(stems_dir) / "audio_analysis.json"
    _write_analysis_json(payload, out)
    try:
        SOUNDFLOW_ANALYSIS_DIR.mkdir(parents=True, exist_ok=True)
        _write_analysis_json(payload, SOUNDFLOW_ANALYSIS_PATH)
        print(f"  [audio analysis] wrote {out}")
        print(f"  [audio analysis] copied to {SOUNDFLOW_ANALYSIS_PATH} "
              f"(for SoundFlow v3)")
    except OSError as exc:
        print(f"  [audio analysis] wrote {out} (could not copy to "
              f"{SOUNDFLOW_ANALYSIS_PATH}: {exc})")
    return payload


# ---------------------------------------------------------------------------
# Preview + interactive resolution
# ---------------------------------------------------------------------------

def scan_stems(stems_dir: Path) -> list[Path]:
    files = sorted(
        p for p in stems_dir.rglob("*")
        if p.is_file() and p.suffix.lower() in AUDIO_EXTS
    )
    return files


def print_plan(results: list[MatchResult], cfg: PrepConfig) -> None:
    print("\n--- PREVIEW PLAN (nothing has been imported) ---")
    print(f"{'FILE':38} {'-> FOLDER':14} {'COLOR':10} {'GROUP':22} STATUS")
    for r in results:
        folder = r.folder or "-"
        color = r.color or "-"
        group = r.group or "-"
        status = r.status.upper()
        if r.needs_review:
            status = "OK-LOWCONF"
        line = (f"{r.path.name[:38]:38} {folder[:14]:14} {color[:10]:10} "
                f"{group[:22]:22} {status}: {r.reason}")
        print(line)
        if r.pair_with:
            if cfg.pair_mode == "stereo":
                base_display = re.sub(r"\s+[LRlr]$", "", r.track_name)
                print(f"{'':38}  L/R pair with {r.pair_with} — combine "
                      f"into 1 stereo track '{base_display}' via ffmpeg "
                      f"before import")
            else:
                print(f"{'':38}  L/R pair with {r.pair_with} — stays "
                      f"2 mono tracks")
    n_ok = sum(1 for r in results
               if r.status == "ok" and not r.needs_review)
    n_review = sum(1 for r in results if r.needs_review)
    n_flag = len(results) - n_ok - n_review
    print(f"\n{len(results)} files: {n_ok} matched, "
          f"{n_review} low-confidence default(s) to review, "
          f"{n_flag} need attention "
          f"(flagged / ambiguous / unmatched / special / conflict).")


def resolve_flagged(results: list[MatchResult], cfg: PrepConfig,
                    aliases: dict, aliases_path: Path,
                    use_audio_analysis: bool) -> bool:
    """Let the user assign each flagged file. Returns False if the user
    aborts (Ctrl-C / 'quit'). Assignments are saved to aliases.yaml
    immediately after each one, so they survive an abort."""

    def save_aliases() -> None:
        with open(aliases_path, "w", encoding="utf-8") as f:
            yaml.safe_dump(aliases, f, sort_keys=True, allow_unicode=True)

    stem_folders = sorted(cfg.folders.keys())
    for r in results:
        if r.status in ("skipped", "special"):
            # "special" files (demo/rough/reference) are informational:
            # they go on the existing REF track by hand, not via import.
            continue
        if r.status == "ok" and not r.needs_review:
            continue
        print(f"\n{r.path.name}  [{r.status}] {r.reason}")
        if r.needs_review:
            print(f"  Low-confidence default is '{r.folder}'. Press Enter "
                  f"to keep it, or type a different folder.")
        if r.alternatives:
            print(f"  candidates: {', '.join(r.alternatives)}")
        while True:
            try:
                ans = input(
                    "  Assign to folder (name/prefix), 'audio' to analyse, "
                    "'skip', or 'quit': "
                ).strip()
            except (EOFError, KeyboardInterrupt):
                print("\nAborted by user.")
                return False
            low = ans.lower()
            if low in ("quit", "q"):
                return False
            if low in ("skip", "s"):
                r.status = "skipped"
                r.reason = "skipped by user"
                break
            if low == "" and r.needs_review:
                # Keep the low-confidence default.
                r.needs_review = False
                r.reason += " (kept by user in preview)"
                if r.audio_suggested:
                    # The folder came from the audio, not the name —
                    # remember it like the manual 'audio' flow does.
                    aliases.setdefault("exact", {})[r.norm] = r.folder
                    save_aliases()
                    print("  (saved to aliases.yaml)")
                break
            if low == "":
                r.status = "skipped"
                r.reason = "skipped by user"
                break
            if low == "audio":
                found = classify_by_audio(r.path)
                if found and found[1] >= AUDIO_ANALYSIS_CONFIDENCE:
                    folder, conf, detail = found
                    print(f"  audio analysis: {folder} "
                          f"(confidence {conf:.2f}; {detail})")
                    take = input("  Accept this? [y/N]: ").strip().lower()
                    if take == "y":
                        r.folder = folder
                        r.status = "ok"
                        r.reason = f"audio analysis ({conf:.2f})"
                        r.apply_folder(cfg)
                        aliases.setdefault("exact", {})[r.norm] = folder
                        save_aliases()
                        print("  (saved to aliases.yaml)")
                        break
                    continue
                print("  audio analysis: no confident match — assign "
                      "manually or skip.")
                continue
            matches = [f for f in stem_folders
                       if f.lower().startswith(low)]
            if len(matches) == 1:
                r.folder = matches[0]
                r.status = "ok"
                r.needs_review = False
                r.reason = "assigned by user in preview"
                r.apply_folder(cfg)
                aliases.setdefault("exact", {})[r.norm] = matches[0]
                save_aliases()
                print(f"  -> {matches[0]} (saved to aliases.yaml)")
                break
            if len(matches) > 1:
                print(f"  prefix matches several: {', '.join(matches)} — "
                      f"type more of the name.")
                continue
            print(f"  no stem folder matches '{ans}'. Stem folders: "
                  f"{', '.join(stem_folders)}")
    return True


# ---------------------------------------------------------------------------
# Pro Tools execution (only runs after APPLY)
# ---------------------------------------------------------------------------

# These commands exist in the PTSL protocol but py-ptsl's Engine does
# not wrap them, so they are defined here. Operation infers the command
# id and request/response types from the class name.
def _ptsl_ops():
    from ptsl.ops import Operation

    class CId_GetColorPalette(Operation):
        pass

    class _TrackIdOrNameOp(Operation):
        """Base for ops whose request has a track_ids/track_names pair.

        The client serialises with always_print_fields_with_no_presence,
        so whichever half we did NOT pass still arrives in the JSON as an
        empty list — and Pro Tools 2026 rejects the request with
        "Only one of 'track_ids' and 'track_names' must be defined".
        Drop the empty half before sending.
        """

        def json_messup(self, in_json):
            import json
            d = json.loads(in_json)
            if not d.get("track_ids"):
                d.pop("track_ids", None)
            if not d.get("track_names"):
                d.pop("track_names", None)
            return json.dumps(d)

    class CId_SetTrackColor(_TrackIdOrNameOp):
        pass

    # The probe tests this live (probe_capabilities.py --output-test):
    # if a bus NAME works as a signalpath_id, wire output-setting into
    # _execute_import by bus name. (There is still no PTSL command to
    # list signal paths, so ids cannot be resolved from the API.)
    class CId_SetTrackMainOutputAssignments(_TrackIdOrNameOp):
        pass

    return CId_GetColorPalette, CId_SetTrackColor, \
        CId_SetTrackMainOutputAssignments


# Reference RGB values for the color names used in config.yaml.
# Pro Tools' palette has no light tints, so pink uses a hot-pink
# reference — it still lands on a distinct pink-ish swatch rather
# than colliding with red or magenta.
_COLOR_RGB: dict[str, tuple[int, int, int]] = {
    "red": (255, 0, 0),
    "dark red": (139, 0, 0),
    "orange": (255, 165, 0),
    "yellow": (255, 255, 0),
    "green": (0, 128, 0),
    "teal": (0, 128, 128),
    "purple": (128, 0, 128),
    "magenta": (255, 0, 255),
    "pink": (255, 105, 180),
    "gold": (255, 215, 0),
}


def _palette_entry_rgb(entry: str) -> tuple[int, int, int] | None:
    """Parse one GetColorPalette entry to (R, G, B).

    Pro Tools returns entries as '#AARRGGBB' (alpha first) — verified
    live Dec 2, 2026: the 69-entry palette decodes to a sensible hue
    wheel that way, and the default new-track color '#ff13355f'
    decodes to dark slate blue (19, 53, 95), which is what new tracks
    actually look like. A plain '#RRGGBB' entry is handled too.
    """
    h = entry.strip().lstrip("#")
    try:
        if len(h) == 8:  # AARRGGBB
            return (int(h[2:4], 16), int(h[4:6], 16), int(h[6:8], 16))
        if len(h) == 6:  # RRGGBB
            return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))
    except ValueError:
        return None
    return None


def match_color_to_palette(color: str,
                           palette: list[str]) -> int | None:
    """Nearest palette index for a config color name, by RGB distance.

    Returns None only when the palette has no parseable entries at
    all, or the name is unknown and matches no entry by name either.
    """
    rgbs = [(i, _palette_entry_rgb(e)) for i, e in enumerate(palette)]
    rgbs = [(i, rgb) for i, rgb in rgbs if rgb is not None]
    if not rgbs:
        return None
    ref = _COLOR_RGB.get(color.lower())
    if ref is not None:
        ranked = sorted(
            rgbs,
            key=lambda ir: sum((a - b) ** 2 for a, b in zip(ir[1], ref)))
        return ranked[0][0]
    # Unknown name: fall back to the old exact/substring name match.
    for i, entry in enumerate(palette):
        if entry.lower() == color.lower():
            return i
    for i, entry in enumerate(palette):
        if color.lower() in entry.lower():
            return i
    return None


def resolve_palette(engine, cfg: PrepConfig
                    ) -> tuple[dict[str, int], list[str]]:
    """Map config color names -> Pro Tools palette indices, at runtime.

    GetColorPalette returns hex strings, NOT names, so the old
    exact/substring name matching never matched anything and every
    track was left uncolored (found live Dec 2, 2026: all 9 colors
    warned "no palette entry"). Matching is now nearest-RGB against
    the hex entries, with distinct indices per color (on a collision
    the later color takes its next-nearest unused index).
    Returns (mapping, palette) — the palette is returned too so the
    verification step can compare the session color against the hex
    that was actually set, not the color name.
    """
    import ptsl.PTSL_pb2 as pt

    CId_GetColorPalette, _, _ = _ptsl_ops()
    op = CId_GetColorPalette(color_palette_target=pt.CPTarget_Tracks)
    engine.client.run(op)
    palette = list(op.response.color_list)
    print("\nPro Tools track palette "
          f"({len(palette)} entries): {palette}")
    mapping: dict[str, int] = {}
    used: set[int] = set()
    wanted = sorted({f["color"] for f in cfg.folders.values()})
    for color in wanted:
        idx = match_color_to_palette(color, palette)
        if idx is not None and idx in used:
            # Collision: take the next-nearest unused index.
            ref = _COLOR_RGB.get(color.lower())
            if ref is not None:
                ranked = sorted(
                    ((i, rgb) for i, rgb in
                     ((j, _palette_entry_rgb(e))
                      for j, e in enumerate(palette)) if rgb is not None),
                    key=lambda ir: sum((a - b) ** 2
                                       for a, b in zip(ir[1], ref)))
                idx = next((i for i, _ in ranked if i not in used), None)
            else:
                idx = None
        if idx is None:
            print(f"  WARNING: no palette entry for color '{color}' — "
                  f"tracks for that color will be left uncolored.")
        else:
            mapping[color] = idx
            used.add(idx)
            print(f"  color '{color}' -> palette index {idx} "
                  f"('{palette[idx]}')")
    return mapping, palette


def execute(results: list[MatchResult], cfg: PrepConfig,
            report_path: Path) -> None:
    """Combine L/R pairs (ffmpeg, no Pro Tools needed), then import,
    color, verify. Folder moves / group assignment are manual steps —
    listed in the report, not attempted via PTSL."""
    to_import = [r for r in results
                 if r.status == "ok" and r.folder]
    if not to_import:
        print("Nothing to import — all files skipped or flagged.")
        return

    # --- L/R pairs: combine into one stereo WAV before import. ---
    # Units are (representative MatchResult, file to import). In stereo
    # mode each pair contributes ONE unit (the combined file, named for
    # the L file); the R side is marked "combined" and not imported
    # separately. Combined files live in a temp dir for the run only —
    # Pro Tools copies them into the session folder on import, so the
    # temp files are deleted afterwards.
    units: list[tuple[MatchResult, Path]] = []
    report: list[str] = []
    tmpdir: tempfile.TemporaryDirectory | None = None
    try:
        if cfg.pair_mode == "stereo":
            pairs = [r for r in to_import if r.pair_with]
            # Resolve once: system ffmpeg, else the binary bundled
            # with imageio-ffmpeg (shipped inside the packaged .app).
            ffmpeg_cmd, ffmpeg_source = resolve_ffmpeg(cfg.ffmpeg_path)
            if pairs and ffmpeg_cmd is None:
                raise RuntimeError(
                    "ffmpeg not found, but this run has L/R pairs to "
                    "combine. Install it first: brew install ffmpeg "
                    "(or set pair_detection.mode: two-mono in "
                    "config.yaml to import pairs as separate mono "
                    "tracks). Nothing was imported.")
            if pairs:
                print(f"  Using ffmpeg ({ffmpeg_source}): {ffmpeg_cmd}")
            if pairs:
                tmpdir = tempfile.TemporaryDirectory(
                    prefix="pt-prep-combined-")
            seen: set[int] = set()
            used_names: set[str] = set()
            for r in to_import:
                if r.pair_with:
                    if id(r) in seen:
                        continue
                    partner = next(
                        x for x in to_import
                        if x.path.name == r.pair_with)
                    seen.add(id(r))
                    seen.add(id(partner))
                    l_side = r if r.pair_side == "l" else partner
                    r_side = partner if r.pair_side == "l" else r
                    base_display = re.sub(r"\s+[LRlr]$", "",
                                          l_side.track_name)
                    out_name = re.sub(r"[^A-Za-z0-9 _.\-]+", "_",
                                      base_display).strip().rstrip(".") \
                        + ".wav"
                    while out_name.lower() in used_names:
                        out_name = out_name[:-4] + "_2.wav"
                    used_names.add(out_name.lower())
                    out_path = Path(tmpdir.name) / out_name
                    print(f"Combining stereo pair: {l_side.path.name} + "
                          f"{r_side.path.name} -> {out_name} ...")
                    combine_stereo_pair(l_side.path, r_side.path,
                                        out_path, ffmpeg_cmd)
                    l_side.import_path = out_path
                    l_side.combined_from = (l_side.path.name,
                                            r_side.path.name)
                    l_side.track_name = base_display
                    r_side.status = "combined"
                    r_side.combined_from = (l_side.path.name,
                                            r_side.path.name)
                    units.append((l_side, out_path))
                else:
                    units.append((r, r.path))
        else:
            units = [(r, r.path) for r in to_import]
        for r, p in units:
            r.import_path = p

        _execute_import(units, cfg, report_path, report, results)
    finally:
        if tmpdir is not None:
            tmpdir.cleanup()


def _execute_import(units: list[tuple[MatchResult, Path]],
                    cfg: PrepConfig, report_path: Path,
                    report: list[str],
                    results: list[MatchResult]) -> None:
    """The Pro Tools half: import (ConvertAudio), color, verify."""
    import ptsl
    import ptsl.PTSL_pb2 as pt

    report.append("PRO TOOLS SESSION-PREP REPORT")
    report.append(f"Run: {datetime.datetime.now().isoformat(timespec='seconds')}")
    report.append("")

    with ptsl.open_engine(company_name="GoodePrep",
                          application_name="prep_session.py") as engine:
        session = engine.session_name()
        ptsl_version = engine.ptsl_version()
        print(f"\nConnected: session '{session}', PTSL version "
              f"{ptsl_version}")
        report.append(f"Session: {session} (PTSL {ptsl_version})")

        before = engine.track_list()
        before_ids = {t.id for t in before}
        before_names = {t.name for t in before}
        missing = [name for name in cfg.folders
                   if name not in before_names]
        if missing:
            print("ABORT: these folders from config.yaml are not in the "
                  f"open session: {', '.join(missing)}")
            print("Open the mix template first, then re-run.")
            return
        print(f"Template check OK: all {len(cfg.folders)} stem folders "
              f"present.")

        # --- Import (Pro Tools' own Import Audio, Copy + convert) ---
        # ConvertAudio = copy into the session's Audio Files folder AND
        # convert to the session's sample rate/format — the same choice
        # as "Convert" in File > Import > Audio. Evidence: the
        # SoundFlow forum (same PTSL Import command) reports AddAudio
        # links the file and plays at the wrong speed when the sample
        # rate differs, while ConvertAudio/Default fixes the sample
        # rate via Pro Tools' "Processing Audio" conversion; the PT
        # Reference Guide says files at a different sample rate must
        # be converted or they play back at the wrong speed/pitch.
        # AddAudio (link) is NEVER used here — Josh requires Copy.
        # TODO (verify live): run probe_capabilities.py --import-test
        # with a 44.1k file into a 48k session and confirm the copy in
        # the session's Audio Files folder is at the session rate.
        # If Pro Tools shows a dialog (e.g. sample rate mismatch),
        # py-ptsl sets no gRPC deadline and the call can hang — run
        # with `timeout 300 python3 prep_session.py ...` or watch for
        # dialogs. See README.md.
        files = [str(p) for _, p in units]
        print(f"\nImporting {len(files)} file(s) as new tracks "
              f"(ConvertAudio = copy + convert to session rate, "
              f"session start)...")
        engine.import_audio(
            files,
            audio_operations=pt.ConvertAudio,
            audio_destination=pt.MD_NewTrack,
            audio_location=pt.ML_SessionStart,
        )

        after = engine.track_list()
        new_tracks = [t for t in after if t.id not in before_ids]
        print(f"Import done: {len(new_tracks)} new track(s) in session.")
        report.append(f"Imported {len(files)} file(s); "
                      f"{len(new_tracks)} new track(s) appeared.")

        # Map new tracks back to files by cleaned name (Pro Tools may
        # append ".1" etc. on duplicate names).
        def base_name(track_name: str) -> str:
            return normalize(re.sub(r"\.\d+$", "", track_name))

        by_name = {base_name(t.name): t for t in new_tracks}
        planned = {}
        for r, _ in units:
            key = normalize(r.track_name)
            track = by_name.get(key)
            if track is None:
                # Fall back: first unmatched new track whose name starts
                # with the expected name.
                for t in new_tracks:
                    if t.id not in planned and \
                            base_name(t.name).startswith(key):
                        track = t
                        break
            if track is not None:
                planned[track.id] = r

        unmatched_imports = [t for t in new_tracks
                             if t.id not in planned]
        for t in unmatched_imports:
            print(f"  WARNING: new track '{t.name}' could not be matched "
                  f"to an imported file.")
            report.append(f"UNMATCHED IMPORT: new track '{t.name}' "
                          f"(id {t.id}) — check manually.")

        # --- Colors ---
        _, CId_SetTrackColor, _ = _ptsl_ops()
        palette, palette_hex = resolve_palette(engine, cfg)
        # Prefer each stem folder's OWN track color, read live from
        # the session: the template's folders carry their canonical
        # colors, which beat the config color names — those names were
        # eyeballed from screenshots and don't match the actual
        # swatches (Dec 2 probe: drum folders are palette idx 30,
        # dark red, not the bright red idx 7 the name "red" maps to;
        # KEYS BUS is idx 1, not a purple). Fall back to the
        # name mapping when a folder track is missing or its color
        # isn't in the palette.
        folder_colors: dict[str, int] = {}
        for t in after:
            if t.name in cfg.folders and t.color:
                for i, entry in enumerate(palette_hex):
                    if entry.lower() == t.color.strip().lower():
                        folder_colors[t.name] = i
                        break
        for name in sorted(folder_colors):
            print(f"  folder '{name}' track color -> palette index "
                  f"{folder_colors[name]} "
                  f"('{palette_hex[folder_colors[name]]}')")
        color_results: dict[str, str] = {}
        color_index_used: dict[str, int] = {}
        for track_id, r in planned.items():
            idx = folder_colors.get(r.folder or "")
            source = "folder track"
            if idx is None:
                idx = palette.get(r.color or "")
                source = f"name '{r.color}'"
            if idx is None:
                color_results[track_id] = (
                    f"NOT COLORED (no palette index for '{r.color}')")
                continue
            # NOTE (Dec 2 probe calibration): SetTrackColor's
            # color_index is 1-based — sending 7 read back as
            # palette[6], sending 8 read back as palette[7]; 0 is
            # rejected ("color_index should be either -1, -2 or be
            # in the range [1;69]"). So send idx+1.
            op = CId_SetTrackColor(track_ids=[track_id],
                                   color_index=idx + 1)
            engine.client.run(op)
            done = getattr(op.response, "success_count", 0)
            color_results[track_id] = (
                "color set" if done else "COLOR SET FAILED (success_count 0)")
            if done:
                color_index_used[track_id] = idx
                print(f"  color '{r.track_name}' -> palette index {idx} "
                      f"(sent {idx + 1}; {source})")

        # --- Verification (read back from Pro Tools) ---
        print("\n--- VERIFICATION (read back from session) ---")
        report.append("")
        report.append("VERIFICATION")
        final = engine.track_list()
        final_by_id = {t.id: t for t in final}
        for track_id, r in planned.items():
            t = final_by_id.get(track_id)
            if t is None:
                print(f"  {r.track_name}: MISSING after import!")
                report.append(f"FAIL: {r.track_name} — track vanished "
                              f"after import.")
                continue
            # Color check: Track.color is a hex string (same '#AARRGGBB'
            # format as the palette), so compare it against the hex of
            # the palette index that was actually set for this track
            # (folder-track color preferred, name mapping as fallback).
            expected = r.color or ""
            used_idx = color_index_used.get(track_id)
            expected_hex = (palette_hex[used_idx]
                            if used_idx is not None else "")
            actual = (t.color or "").strip()
            if used_idx is None:
                color_verdict = (
                    "color NOT COLORED "
                    f"({color_results.get(track_id, 'no palette index')})")
            elif not actual:
                color_verdict = "color NOT VERIFIABLE (Pro Tools returned no color string)"
            elif actual.lower() == expected_hex.lower():
                color_verdict = f"color OK ({actual})"
            else:
                color_verdict = (f"color MISMATCH: expected '{expected}' "
                                 f"({expected_hex}), "
                                 f"session shows '{actual}'")
            # The output a stem in this folder should feed (the
            # folder's `output` in config.yaml). Routing does NOT
            # follow folder membership automatically (confirmed live
            # Dec 2, 2026), so the report names the bus to set.
            _folder_cfg = cfg.folder(r.folder) or {}
            bus = _folder_cfg.get("output", "?")
            folder_verdict = (
                "folder: PENDING — PTSL cannot move tracks into folders; "
                f"run move_via_ui.py --plan <prep-move-plan-*.json> "
                f"(Hammerspoon: right-click 'Move to...' -> '{r.folder}'), "
                f"or drag '{t.name}' into '{r.folder}' by hand, then set "
                f"its output to '{bus}'")
            print(f"  {t.name}: {color_verdict}; {folder_verdict}")
            report.append(f"{t.name} -> {r.folder}: {color_verdict}. "
                          f"{folder_verdict}.")
            if r.group:
                report.append(
                    f"  GROUP (manual): add '{t.name}' to mix group "
                    f"'{r.group}' — PTSL has no mix-group command.")
            if r.combined_from:
                if cfg.pair_mode == "stereo":
                    report.append(
                        f"  PAIR: '{t.name}' combined with ffmpeg from "
                        f"'{r.combined_from[0]}' (left) + "
                        f"'{r.combined_from[1]}' (right) into one stereo "
                        f"track.")
                else:
                    report.append(
                        f"  PAIR: '{t.name}' pairs with '{r.pair_with}' "
                        f"(kept as 2 mono tracks per config).")

        # Manual steps summary.
        report.append("")
        report.append("MANUAL STEPS REMAINING (PTSL cannot do these):")
        for track_id, r in planned.items():
            t = final_by_id.get(track_id)
            if t is None:
                continue
            _folder_cfg = cfg.folder(r.folder) or {}
            _bus = _folder_cfg.get("output", "?")
            steps = [f"drag '{t.name}' into folder '{r.folder}'",
                     f"set output to '{_bus}'"]
            if r.group:
                steps.append(f"add '{t.name}' to group '{r.group}'")
            report.append(f"  - {t.name}: {'; '.join(steps)}")
        specials = [r for r in results if r.status == "special"]
        for r in specials:
            report.append(f"  - {r.path.name}: {r.reason}")
        skipped = [r for r in results if r.status == "skipped"]
        for r in skipped:
            report.append(f"  - {r.path.name}: skipped by user, not imported.")

        # Move plan for the Hammerspoon driver (move_via_ui.py): the
        # folder moves + outputs PTSL cannot do. Written next to the
        # report so the driver can pick it up with --plan.
        import json as _json
        plan_entries = []
        for track_id, r in planned.items():
            t = final_by_id.get(track_id)
            if t is None or not r.folder:
                continue
            _folder_cfg = cfg.folder(r.folder) or {}
            plan_entries.append({
                "track": t.name,
                "folder": r.folder,
                "bus": _folder_cfg.get("output", ""),
                "format": "Stereo",
            })
        plan_path = report_path.with_name(
            report_path.name.replace("prep-report-", "prep-move-plan-")
            .replace(".txt", ".json"))
        with open(plan_path, "w", encoding="utf-8") as _f:
            _json.dump({"tracks": plan_entries}, _f, indent=2)
        print(f"\nMove plan written to {plan_path}")
        print("  Run it with: python3 move_via_ui.py --plan "
              f"{plan_path.name}   (needs Hammerspoon — see README)")
        report.append("")
        report.append(f"MOVE PLAN (Hammerspoon): {plan_path.name}")
        report.append("  Run: python3 move_via_ui.py --plan "
                      f"{plan_path.name}")

    with open(report_path, "w", encoding="utf-8") as f:
        f.write("\n".join(report) + "\n")
    print(f"\nReport written to {report_path}")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Import stems into Josh's Pro Tools mix template "
                    "(preview first; nothing happens until you type APPLY).")
    ap.add_argument("stems_dir", type=Path,
                    help="Folder containing stem files (scanned recursively)")
    ap.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    ap.add_argument("--aliases", type=Path, default=DEFAULT_ALIASES)
    ap.add_argument("--audio-analysis", action="store_true",
                    help="Enable the experimental librosa audio classifier "
                         "for unmatched names (best-effort; needs librosa)")
    ap.add_argument("--no-spectral-analysis", action="store_true",
                    help="Skip the automatic spectral (numpy) analysis "
                         "of unclear stems — name-only matching")
    ap.add_argument("--dry-run", action="store_true",
                    help="Stop after the preview (no Pro Tools connection)")
    args = ap.parse_args(argv)

    if not args.stems_dir.is_dir():
        print(f"Error: not a folder: {args.stems_dir}")
        return 2
    cfg = PrepConfig(load_yaml(args.config))
    aliases = load_yaml(args.aliases)
    if not isinstance(aliases.get("exact"), dict):
        aliases["exact"] = {}
    if not isinstance(aliases.get("tokens"), dict):
        aliases["tokens"] = {}

    files = scan_stems(args.stems_dir)
    if not files:
        print(f"No audio files found under {args.stems_dir}")
        return 0
    print(f"Found {len(files)} audio file(s) under {args.stems_dir}")

    results = [match_file(p, cfg, aliases,
                          use_audio_analysis=args.audio_analysis)
               for p in files]
    detect_pairs(results)
    # Spectral analysis, weak names only (unmatched / tied /
    # low-confidence) — a clear name always wins. Writes
    # audio_analysis.json for the SoundFlow v3 script.
    apply_spectral_analysis(results, cfg, args.stems_dir,
                            enabled=not args.no_spectral_analysis)
    print_plan(results, cfg)

    # Early warning (not fatal yet — the preview is still useful): stereo
    # pairs need ffmpeg at execution time; execute() aborts before any
    # import if it is still missing.
    if cfg.pair_mode == "stereo" and any(r.pair_with for r in results) \
            and not ffmpeg_available(cfg.ffmpeg_path):
        print("\nWARNING: this run has L/R pairs to combine into stereo, "
              "but ffmpeg was not found. Install it before APPLY "
              "(brew install ffmpeg), or set pair_detection.mode: "
              "two-mono in config.yaml. The run will abort at the "
              "import step if ffmpeg is still missing.")

    if not resolve_flagged(results, cfg, aliases, args.aliases,
                           args.audio_analysis):
        return 1
    print_plan([r for r in results if r.status != "skipped"], cfg)

    if args.dry_run:
        print("\n--dry-run: stopping after preview.")
        return 0

    try:
        confirm = input("\nType APPLY to import the matched files into "
                        "the open Pro Tools session (anything else aborts): ")
    except (EOFError, KeyboardInterrupt):
        print("\nAborted.")
        return 1
    if confirm.strip() != "APPLY":
        print("Aborted — nothing was imported.")
        return 1

    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    report_path = SCRIPT_DIR / f"prep-report-{stamp}.txt"
    try:
        execute(results, cfg, report_path)
    except ImportError as exc:
        print(f"\nError: {exc}")
        print("Install requirements first: pip install py-ptsl==602.0.1 pyyaml")
        return 2
    except Exception as exc:
        # Deliberately broad: a failed PTSL call must not look like success.
        print(f"\nERROR during Pro Tools step: {exc!r}")
        print("Check Pro Tools is open with the template session, "
              "scripting is enabled, and no dialog is blocking it.")
        print("Nothing further was attempted after the failure — "
              "re-run the script to retry; already-imported tracks "
              "will appear as duplicates, so check the session first.")
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
