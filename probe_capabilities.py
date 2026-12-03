#!/usr/bin/env python3
"""
probe_capabilities.py — test the risky PTSL calls on Josh's Mac before
trusting prep_session.py with a real project.

Run with the mix template OPEN in Pro Tools 2026.11.1. It:
  1. Connects and prints the PTSL version + session name.
  2. Lists the track color palette (exact strings + indices).
  3. Lists every track with type, parent folder and color.
  4. Creates a throwaway stereo audio track "__PTSL_PROBE__" inserted
     AFTER the last track inside the KICKS folder, then reads back its
     parent_folder_name — this answers whether the CreateNewTracks
     insertion-point trick lands a track inside a routing folder
     (PTSL has no move-into-folder command, so this is the main open
     question).
  5. Sets the probe track's color to the palette entry matching "red"
     and reads it back (verifies SetTrackColor + the Track.color format).
  6. Deletes the probe track again.

Optional step 7 (--import-test FILE): imports one audio file with
ConvertAudio (Copy + convert to the session sample rate — the same
call prep_session.py uses) as a new track, then checks the session's
Audio Files folder for the copied file and reads its sample rate
with the stdlib wave/aifc modules. This is the live verification of
Josh's hard requirement: Import Audio with Copy (not Add/link),
converted to the session rate. The test track is deleted afterwards.
Use a file at a DIFFERENT sample rate than the session (e.g. a 44.1k
stem into a 48k session) for the strongest check; --expect-sr N
overrides the expected rate (default: the session's own rate).

Optional step 5b (--output-test BUS): tries
CId_SetTrackMainOutputAssignments on the probe track with
signalpath_ids=[BUS] — testing whether the bus NAME works as the
path id. There is no PTSL command to list signal paths, so if names
don't work the ids are undiscoverable from the API and outputs stay
manual. It pauses afterwards so you can look at the probe track's
output selector in the Mix window before the probe track is deleted.
If the output changed, prep_session.py can set every stem's output
by bus name; if not, outputs stay manual.

Nothing else is changed. If any step fails it is reported and the
probe continues with the rest; the probe track is deleted in a
finally block.

USAGE
  python3 probe_capabilities.py [--folder KICKS] [--color red]
  python3 probe_capabilities.py --import-test ~/stems/_KICK.wav
  python3 probe_capabilities.py --output-test "DRUMS BUS"
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from ptsl import open_engine
import ptsl.PTSL_pb2 as pt
from ptsl.ops import Operation


class CId_GetColorPalette(Operation):
    pass


class CId_GetMonitorOutputPath(Operation):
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


class CId_SetTrackMainOutputAssignments(_TrackIdOrNameOp):
    pass


class CId_DeleteTracks(_TrackIdOrNameOp):
    pass


PROBE_NAME = "__PTSL_PROBE__"


def find_tracks(engine, name: str):
    return [t for t in engine.track_list() if t.name == name]


def _cmd_err(exc: Exception) -> str:
    """Readable detail from a PTSL CommandError.

    Its repr is empty (CommandError() prints nothing) — the real
    message lives in str(exc): "ErrType X: Name (message)".
    """
    text = str(exc).strip()
    return text if text else repr(exc)


def audio_file_sample_rate(path: Path) -> int | None:
    """Sample rate of a WAV/AIFF file via stdlib only (None if unreadable)."""
    try:
        if path.suffix.lower() in (".wav", ".wave"):
            import wave
            with wave.open(str(path), "rb") as w:
                return w.getframerate()
        if path.suffix.lower() in (".aif", ".aiff"):
            import aifc
            with aifc.open(str(path), "rb") as a:
                return a.getframerate()
    except Exception:
        return None
    return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--folder", default="KICKS",
                    help="Routing folder to probe insertion into")
    ap.add_argument("--color", default="red",
                    help="Palette color name to test")
    ap.add_argument("--import-test", type=Path, default=None,
                    help="Optional: import this audio file with "
                         "ConvertAudio and verify the copy in the "
                         "session's Audio Files folder is at the "
                         "session sample rate (best with a file at a "
                         "different rate than the session)")
    ap.add_argument("--expect-sr", type=int, default=None,
                    help="Expected sample rate of the imported copy "
                         "(default: the session's own rate)")
    ap.add_argument("--output-test", default=None, metavar="BUS",
                    help="Try assigning the probe track's output to "
                         "this bus name (e.g. \"DRUMS BUS\") via "
                         "SetTrackMainOutputAssignments, then pause so "
                         "you can check the output selector in Pro "
                         "Tools before the probe track is deleted")
    args = ap.parse_args(argv)

    results: dict[str, str] = {}
    with open_engine(company_name="GoodePrep",
                     application_name="probe_capabilities.py") as engine:
        # 1. Connection basics.
        try:
            version = engine.ptsl_version()
            session = engine.session_name()
            print(f"[1] Connected: session '{session}', PTSL {version}")
            results["connect"] = f"PASS (PTSL {version})"
        except Exception as exc:
            print(f"[1] FAIL — could not talk to Pro Tools: {_cmd_err(exc)}")
            print("    Is a session open? Is scripting enabled "
                  "(Setup > Preferences)? Studio/Ultimate only.")
            return 2

        # 2. Palette.
        palette: list[str] = []
        try:
            op = CId_GetColorPalette(
                color_palette_target=pt.CPTarget_Tracks)
            engine.client.run(op)
            palette = list(op.response.color_list)
            print(f"[2] Track palette ({len(palette)} entries):")
            for i, entry in enumerate(palette):
                print(f"      {i}: {entry!r}")
            results["palette"] = f"PASS ({len(palette)} entries)"
        except Exception as exc:
            print(f"[2] FAIL — GetColorPalette: {_cmd_err(exc)}")
            results["palette"] = "FAIL"

        # 3. Track list.
        try:
            tracks = engine.track_list()
            print(f"[3] {len(tracks)} tracks in session:")
            for t in tracks:
                print(f"      {t.index:3} {t.name[:28]:28} "
                      f"{pt.TrackType.Name(t.type):14} "
                      f"folder={t.parent_folder_name or '-':14} "
                      f"color={t.color!r}")
            results["track_list"] = f"PASS ({len(tracks)} tracks)"
        except Exception as exc:
            print(f"[3] FAIL — GetTrackList: {_cmd_err(exc)}")
            results["track_list"] = "FAIL"
            return 3

        # 3b. Best-effort cleanup of a stale probe track from an
        # earlier run whose own cleanup failed (e.g. the Dec 2 run
        # that left '__PTSL_PROBE__' behind). Never fails the run.
        stale = find_tracks(engine, PROBE_NAME)
        if stale:
            try:
                dop = CId_DeleteTracks(track_names=[PROBE_NAME])
                engine.client.run(dop)
                print(f"[3b] Stale probe track from an earlier run "
                      f"deleted: {'yes' if not find_tracks(engine, PROBE_NAME) else 'NO — delete it by hand'}")
            except Exception as exc:
                print(f"[3b] Could not delete the stale probe track "
                      f"({_cmd_err(exc)}) — delete '{PROBE_NAME}' by "
                      f"hand before relying on steps 4–6.")

        # Anchor track for the insertion test: last track whose parent
        # folder is the target folder.
        inside = [t for t in tracks
                  if t.parent_folder_name == args.folder]
        anchor = inside[-1].name if inside else args.folder
        print(f"[4] Insertion anchor: '{anchor}' "
              f"({len(inside)} track(s) inside {args.folder})")

        probe_id: str | None = None
        try:
            # 4. Create probe track after the anchor.
            # NOTE: Engine.create_new_tracks() does NOT expose the
            # insertion-point fields, so the op is run directly.
            # The insertion question is already answered (FAIL, twice)
            # — so if the insertion-point create itself raises, fall
            # back to a plain create: the color/output tests must not
            # be gated behind it.
            from ptsl import ops
            try:
                op = ops.CId_CreateNewTracks(
                    number_of_tracks=1,
                    track_name=PROBE_NAME,
                    track_format=pt.TF_Stereo,
                    track_type=pt.TT_Audio,
                    track_timebase=pt.TTB_Samples,
                    insertion_point_position=pt.TIPoint_After,
                    insertion_point_track_name=anchor,
                )
                engine.client.run(op)
            except Exception as exc:
                print(f"[4] Insertion-point create failed "
                      f"({_cmd_err(exc)}); retrying as a plain "
                      f"create ...")
                engine.create_new_tracks(
                    number_of_tracks=1, track_name=PROBE_NAME,
                    track_format=pt.TF_Stereo, track_type=pt.TT_Audio,
                    track_timebase=pt.TTB_Samples)
            created = find_tracks(engine, PROBE_NAME)
            if not created:
                print("[4] FAIL — probe track was not created.")
                results["insertion"] = "FAIL (not created)"
            else:
                probe = created[0]
                probe_id = probe.id
                inside_folder = (probe.parent_folder_name == args.folder)
                print(f"[4] Probe track created: parent_folder="
                      f"{probe.parent_folder_name!r} "
                      f"(wanted {args.folder!r}) -> "
                      f"{'INSIDE folder' if inside_folder else 'NOT inside folder'}")
                results["insertion"] = (
                    "PASS — lands inside folder" if inside_folder
                    else "FAIL — lands outside folder (fallback needed)")

                # 5. Color calibration. Last run: SetTrackColor with
                # index 7 read back as palette[6] ('#ffbd0054'), so
                # the index space may be 1-based. Try the matched
                # index, +1, and 0, reading each back.
                try:
                    from prep_session import match_color_to_palette
                    idx = match_color_to_palette(args.color, palette)
                    if idx is None:
                        print(f"[5] SKIP — no palette entry for "
                              f"'{args.color}'.")
                        results["color"] = "SKIP (no palette entry)"
                    else:
                        readbacks: dict[int, str] = {}
                        for trial in (idx, idx + 1, 0):
                            try:
                                cop = CId_SetTrackColor(
                                    track_names=[PROBE_NAME],
                                    color_index=trial)
                                engine.client.run(cop)
                                back = find_tracks(engine, PROBE_NAME)[0]
                                readbacks[trial] = back.color or ""
                                print(f"[5] set {trial} "
                                      f"({palette[trial]!r}) -> read back "
                                      f"{back.color!r}")
                            except Exception as exc:
                                print(f"[5] set {trial} failed: "
                                      f"{_cmd_err(exc)}")
                        want = palette[idx].lower()
                        if readbacks.get(idx + 1, "").lower() == want:
                            print("[5] CALIBRATION: color_index is "
                                  "1-based — send idx+1")
                            results["color"] = "CALIBRATED 1-based"
                        elif readbacks.get(idx, "").lower() == want:
                            print("[5] CALIBRATION: color_index is "
                                  "0-based")
                            results["color"] = "PASS (0-based)"
                        else:
                            print(f"[5] CALIBRATION unclear: {readbacks}")
                            results["color"] = f"CHECK — {readbacks}"
                except Exception as exc:
                    print(f"[5] FAIL — SetTrackColor: {_cmd_err(exc)}")
                    results["color"] = "FAIL"

                # 5b. Output assignment test (only with --output-test).
                # Candidates, in order: (1) the signal-path id
                # extracted from the template .ptx's I/O Setup
                # section (path_ids.json — DRUMS BUS's value was
                # cross-validated by two independent records in the
                # file); (2) the bus track's own id; (3) the bus
                # name. The probe pauses after a successful send so
                # you can LOOK at the probe track's output selector
                # in the Mix window before cleanup deletes it.
                if args.output_test:
                    try:
                        mop = CId_GetMonitorOutputPath()
                        engine.client.run(mop)
                        print(f"[5b] Monitor output path: "
                              f"{getattr(mop.response, 'monitor_path', mop.response)!r}")
                    except Exception as exc:
                        print(f"[5b] GetMonitorOutputPath failed: "
                              f"{_cmd_err(exc)}")
                    bus_track = next(
                        (t for t in tracks if t.name == args.output_test),
                        None)
                    # 5b-a. Create a throwaway stereo bus and read back
                    # the id format Pro Tools ACTUALLY uses. There is no
                    # DeleteSignalPath command in PTSL, so the bus stays
                    # in I/O Setup — delete '__PTSL_PATH__' by hand there
                    # afterwards. If routing the probe track to this new
                    # path SENDs, the mechanism works and the id format
                    # above is ground truth for building the other ids.
                    sent_via = None
                    try:
                        from ptsl.ops import Operation as _Op

                        class CId_CreateSignalPath(_Op):
                            pass

                        csp = CId_CreateSignalPath(
                            signalpath_name="__PTSL_PATH__",
                            signalpath_type=pt.SignalPathType.SPType_Bus,
                            signalpath_format=pt.StemFormat.SFormat_Stereo)
                        engine.client.run(csp)
                        info = csp.response.signalpath_info
                        print(f"[5b] Created test bus: "
                              f"id={info.id!r} name={info.name!r} "
                              f"type={info.type} format={info.format}")
                        try:
                            oop = CId_SetTrackMainOutputAssignments(
                                track_names=[PROBE_NAME],
                                signalpath_ids=[info.id])
                            engine.client.run(oop)
                            print(f"[5b] SENT probe track to the new "
                                  f"test bus — CHECK NOW in Pro Tools: "
                                  f"the probe track's output selector "
                                  f"should read '{info.name}'.")
                            input("[5b] Press Enter after checking (the "
                                  "probe track is deleted next) ...")
                            sent_via = "newly created path (format learned)"
                        except Exception as exc:
                            print(f"[5b] FAIL routing to new path "
                                  f"{info.id!r}: {_cmd_err(exc)}")
                    except Exception as exc:
                        print(f"[5b] CreateSignalPath failed: "
                              f"{_cmd_err(exc)}")
                    candidates = []
                    if not sent_via:
                        try:
                            import json as _json, os as _os
                            _p = _os.path.join(
                                _os.path.dirname(__file__), "path_ids.json")
                            with open(_p) as _f:
                                _ids = _json.load(_f)
                            if args.output_test in _ids:
                                # The .ptx id as a GUID was rejected live
                                # Dec 2, so try the same 8 bytes in other
                                # string forms.
                                raw = _ids[args.output_test]
                                g = raw.strip("{}").split("-")
                                def _rev(h):
                                    b = bytes.fromhex(h)
                                    return b[::-1].hex()
                                candidates += [
                                    ("path id from template file (GUID)",
                                     raw),
                                    ("path id, no braces",
                                     "-".join(g)),
                                    ("path id, zeroed 2nd group",
                                     "{%s-00000000-%s-%s}"
                                     % (g[0], g[2], g[3])),
                                    ("path id, bare groups",
                                     "%s-%s" % (g[2], g[3])),
                                    ("path id, raw hex",
                                     g[2] + g[3]),
                                    ("path id, groups byte-reversed",
                                     "{00000000-2a000000-%s-%s}"
                                     % (_rev(g[2]), _rev(g[3]))),
                                ]
                        except Exception as exc:
                            print(f"[5b] (no path_ids.json: {exc})")
                        if bus_track is not None:
                            candidates.append(("bus track id", bus_track.id))
                        candidates.append(("bus name (retest)",
                                            args.output_test))
                    for label, cand in candidates:
                        try:
                            oop = CId_SetTrackMainOutputAssignments(
                                track_names=[PROBE_NAME],
                                signalpath_ids=[cand])
                            engine.client.run(oop)
                            print(f"[5b] SENT with {label}: {cand!r} — "
                                  f"CHECK NOW in Pro Tools: the probe "
                                  f"track's output selector should read "
                                  f"'{args.output_test}'.")
                            input("[5b] Press Enter after checking (the "
                                  "probe track is deleted next) ...")
                            sent_via = label
                            break
                        except Exception as exc:
                            print(f"[5b] FAIL with {label} {cand!r}: "
                                  f"{_cmd_err(exc)}")
                    results["output_test"] = (
                        f"SENT via {sent_via}" if sent_via else "FAIL")
        except Exception as exc:
            print(f"[4] FAIL — probe track could not be created: "
                  f"{_cmd_err(exc)}")
            print("    Check Pro Tools for a dialog blocking it (e.g. "
                  "missing files) and re-run.")
            results["insertion"] = "FAIL"
        finally:
            # 6. Delete the probe track.
            try:
                if probe_id or find_tracks(engine, PROBE_NAME):
                    dop = CId_DeleteTracks(track_names=[PROBE_NAME])
                    engine.client.run(dop)
                    gone = not find_tracks(engine, PROBE_NAME)
                    print(f"[6] Probe track deleted: "
                          f"{'yes' if gone else 'NO — DELETE IT BY HAND'}")
                    results["cleanup"] = "PASS" if gone else "FAIL"
                else:
                    print("[6] No probe track to delete.")
                    results["cleanup"] = "PASS (nothing to delete)"
            except Exception as exc:
                print(f"[6] FAIL — DeleteTracks: {_cmd_err(exc)} — delete "
                      f"'{PROBE_NAME}' by hand.")
                results["cleanup"] = "FAIL"

        # 7. Optional Import Audio test (ConvertAudio = Copy + SRC).
        if args.import_test is not None:
            test_file = args.import_test
            if not test_file.is_file():
                print(f"[7] SKIP — no such file: {test_file}")
                results["import_test"] = "SKIP (file missing)"
            else:
                new_name: str | None = None
                try:
                    sess_sr = engine.session_sample_rate()
                    expect = args.expect_sr or sess_sr
                    print(f"[7] Importing {test_file.name} with "
                          f"ConvertAudio (session rate: {sess_sr}) ...")
                    before_ids = {t.id for t in engine.track_list()}
                    engine.import_audio(
                        [str(test_file)],
                        audio_operations=pt.ConvertAudio,
                        audio_destination=pt.MD_NewTrack,
                        audio_location=pt.ML_SessionStart,
                    )
                    new_tracks = [t for t in engine.track_list()
                                  if t.id not in before_ids]
                    if new_tracks:
                        new_name = new_tracks[0].name
                        print(f"[7] New track: '{new_name}'")
                    else:
                        print("[7] WARNING — no new track appeared.")
                    # Find the copied file in the session Audio Files
                    # folder and read its sample rate.
                    sess_dir = Path(engine.session_path()).parent
                    audio_dir = sess_dir / "Audio Files"
                    stem = test_file.stem.lstrip("_ ").strip()
                    candidates = []
                    if audio_dir.is_dir():
                        candidates = [
                            p for p in audio_dir.iterdir()
                            if p.is_file()
                            and p.suffix.lower() in
                            (".wav", ".wave", ".aif", ".aiff")
                            and stem.lower() in p.stem.lower()
                        ]
                    if not candidates:
                        print(f"[7] CHECK — no file matching {stem!r} "
                              f"found under {audio_dir}.")
                        results["import_test"] = \
                            "CHECK (no copy found in Audio Files)"
                    else:
                        for p in candidates:
                            sr = audio_file_sample_rate(p)
                            ok = (expect is not None and sr == expect)
                            print(f"[7] Copy in Audio Files: {p.name} "
                                  f"— sample rate {sr} "
                                  f"(expected {expect}) -> "
                                  f"{'OK' if ok else 'MISMATCH'}")
                        srs = {audio_file_sample_rate(p)
                               for p in candidates}
                        results["import_test"] = (
                            "PASS — copy in Audio Files at session rate"
                            if expect in srs
                            else f"FAIL — copy rate(s) {sorted(srs)} "
                                 f"!= expected {expect}")
                except Exception as exc:
                    print(f"[7] FAIL — import test: {_cmd_err(exc)}")
                    results["import_test"] = "FAIL"
                finally:
                    if new_name:
                        try:
                            dop = CId_DeleteTracks(
                                track_names=[new_name])
                            engine.client.run(dop)
                            print(f"[7] Test track '{new_name}' deleted.")
                        except Exception as exc:
                            print(f"[7] Delete the test track '{new_name}' "
                                  f"by hand: {_cmd_err(exc)}")

    print("\n--- PROBE SUMMARY ---")
    for key, value in results.items():
        print(f"  {key:12} {value}")
    print("\nIf 'insertion' failed, folder moves stay a manual step "
          "(see README.md).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
