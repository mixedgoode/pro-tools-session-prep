#!/usr/bin/env python3
"""
prep_gui.py — tkinter GUI for Josh's Pro Tools session-prep script.

Same flow as the CLI (prep_session.py), minus the Terminal:
  1. Choose a stems folder.
  2. Preview: file -> destination folder -> color, with flagged and
     low-confidence rows highlighted. Double-click a row's Folder cell
     (or use the dropdown in the panel below the table) to reassign it;
     assignments are saved to aliases.yaml exactly like the CLI does.
  3. APPLY stays disabled until the preview is shown AND every flagged
     row is resolved (assigned, skipped, or a low-confidence default
     explicitly confirmed). The preview/confirm step is never bypassed.
  4. APPLY imports via Pro Tools' own Import Audio (Copy + convert to
     the session sample rate), colors the tracks, and prints the
     verification report into the log pane.

REQUIREMENTS (same as the CLI — see README.md):
  * Run from the project folder (or the built .app): config.yaml and
    aliases.yaml must be findable (see resolve_data_dir()).
  * Pro Tools Studio/Ultimate 2022.12+ with scripting enabled, and the
    mix template session open. The "Check Pro Tools connection" button
    tests this before you commit to a run.
  * ffmpeg on PATH for L/R stereo pairs (brew install ffmpeg).
  * numpy (pip install numpy) for the automatic spectral analysis of
    unclear stems — without it the preview just runs name-only.

NOT TESTED LIVE: Pro Tools is not installed on the machine this was
written on. The GUI has never been run against a live Pro Tools
session — run probe_capabilities.py first, same as the CLI.
"""

from __future__ import annotations

import contextlib
import datetime
import io
import queue
import re
import shutil
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

import yaml

# prep_session.py lives next to this file (dev run) or is bundled by
# py2app (built .app). Import its matching/preview/execute logic rather
# than duplicating any keyword or folder rules.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import prep_session  # noqa: E402

APP_SUPPORT_DIR = (
    Path.home() / "Library" / "Application Support" / "ProToolsSessionPrep"
)
DATA_FILENAMES = ("config.yaml", "aliases.yaml")


# ---------------------------------------------------------------------------
# Data locations
# ---------------------------------------------------------------------------

def resolve_data_dir() -> Path:
    """Where config.yaml / aliases.yaml (and reports) live.

    * Dev/Terminal run: next to this script (config.yaml sits there).
    * Built .app (running from inside Foo.app/Contents/...): copy the
      bundled config/aliases into ~/Library/Application Support/
      ProToolsSessionPrep on first launch and use that (writable)
      location instead of the app bundle.
    """
    here = Path(__file__).resolve().parent
    if ".app/Contents" in str(here):
        APP_SUPPORT_DIR.mkdir(parents=True, exist_ok=True)
        for name in DATA_FILENAMES:
            dst = APP_SUPPORT_DIR / name
            if not dst.exists():
                for cand in (here / name, here.parent / "Resources" / name):
                    if cand.exists():
                        shutil.copy(cand, dst)
                        break
        return APP_SUPPORT_DIR
    return here


def load_aliases(path: Path) -> dict:
    """Same shape the CLI expects: {"exact": {...}, "tokens": {...}}."""
    aliases = prep_session.load_yaml(path)
    if not isinstance(aliases.get("exact"), dict):
        aliases["exact"] = {}
    if not isinstance(aliases.get("tokens"), dict):
        aliases["tokens"] = {}
    return aliases


def save_aliases(aliases: dict, path: Path) -> None:
    with open(path, "w", encoding="utf-8") as f:
        yaml.safe_dump(aliases, f, sort_keys=True, allow_unicode=True)


# ---------------------------------------------------------------------------
# Preview model — pure functions, no tkinter (headless-testable)
# ---------------------------------------------------------------------------

def preview_results(stems_dir: Path, cfg: prep_session.PrepConfig,
                    aliases: dict,
                    use_audio_analysis: bool = False,
                    use_spectral: bool = True) -> list:
    """Scan + match + detect L/R pairs. Same calls the CLI makes.

    With use_spectral (default ON), the numpy spectral analyzer runs
    automatically on the weak files only — unmatched, tied, or
    low-confidence names. A clear name always wins; an audio verdict
    can only rescue/override at >= 0.80 or break a tie at >= 0.70,
    and the row stays flagged needs_review, so APPLY still waits for
    an explicit confirm. The verdicts are also written to
    audio_analysis.json (next to the stems + a copy for SoundFlow v3).
    Without numpy the preview just runs name-only.

    With use_audio_analysis, unmatched/ambiguous files get one
    best-effort audio guess (the CLI's classify_by_audio): a confident
    guess becomes the folder but is flagged needs_review, so APPLY
    still waits for an explicit confirm — exactly like the CLI's
    'Accept this? [y/N]' prompt. Anything below the confidence
    threshold stays flagged.
    """
    files = prep_session.scan_stems(Path(stems_dir))
    results = [prep_session.match_file(p, cfg, aliases,
                                       use_audio_analysis=use_audio_analysis)
               for p in files]
    prep_session.detect_pairs(results)
    prep_session.apply_spectral_analysis(results, cfg, Path(stems_dir),
                                         enabled=use_spectral)
    if use_audio_analysis:
        for r in results:
            if r.status not in ("unmatched", "ambiguous"):
                continue
            found = prep_session.classify_by_audio(r.path)
            if found and found[1] >= prep_session.AUDIO_ANALYSIS_CONFIDENCE:
                folder, conf, _detail = found
                r.folder = folder
                r.status = "ok"
                r.needs_review = True
                r.reason = (f"audio analysis suggests {folder} "
                            f"(confidence {conf:.2f}) — confirm or move "
                            f"before import")
                r.apply_folder(cfg)
    return results


def status_label(r: prep_session.MatchResult) -> str:
    if r.status == "special":
        return "SPECIAL"
    if r.needs_review:
        return "REVIEW"
    return {
        "ok": "OK",
        "ambiguous": "AMBIGUOUS",
        "conflict": "CONFLICT",
        "flagged": "FLAGGED",
        "unmatched": "UNMATCHED",
        "skipped": "SKIPPED",
        "combined": "COMBINED",
    }.get(r.status, r.status.upper())


def pair_note(r: prep_session.MatchResult, cfg: prep_session.PrepConfig) -> str:
    if not r.pair_with:
        return ""
    if cfg.pair_mode == "stereo":
        base_display = re.sub(r"\s+[LRlr]$", "", r.track_name)
        return (f"L/R pair with {r.pair_with} — combine into 1 stereo "
                f"track '{base_display}' via ffmpeg")
    return f"L/R pair with {r.pair_with} — stays 2 mono tracks"


def build_rows(results: list,
               cfg: prep_session.PrepConfig) -> list[dict]:
    """One dict per file for the preview table."""
    rows = []
    for r in results:
        if r.status == "special":
            folder = "REF track (manual)"
        else:
            folder = r.folder or "—"
        notes = r.reason
        note = pair_note(r, cfg)
        if note:
            notes = f"{notes} | {note}" if notes else note
        attention = r.status not in ("ok", "skipped", "special") \
            or r.needs_review
        rows.append({
            "file": r.path.name,
            "track": r.track_name,
            "folder": folder,
            "color": r.color or "—",
            "group": r.group or "—",
            "status": status_label(r),
            "notes": notes,
            "attention": attention,
            "result": r,
        })
    return rows


def format_counts(results: list) -> str:
    n_ok = sum(1 for r in results
               if r.status == "ok" and not r.needs_review)
    n_review = sum(1 for r in results if r.needs_review)
    n_flag = len(results) - n_ok - n_review
    return (f"{len(results)} file(s): {n_ok} matched, "
            f"{n_review} low-confidence default(s) to review, "
            f"{n_flag} need attention "
            f"(flagged / ambiguous / unmatched / special / conflict).")


def assign_folder(row: prep_session.MatchResult, folder: str,
                  cfg: prep_session.PrepConfig, aliases: dict,
                  aliases_path: Path) -> None:
    """Assign a flagged/low-confidence file to a folder (GUI equivalent
    of the CLI's preview prompt). Saved to aliases.yaml immediately,
    exactly like the CLI does."""
    row.folder = folder
    row.status = "ok"
    row.needs_review = False
    row.reason = "assigned by user in preview (GUI)"
    row.apply_folder(cfg)
    aliases.setdefault("exact", {})[row.norm] = folder
    save_aliases(aliases, aliases_path)


def skip_row(row: prep_session.MatchResult) -> None:
    row.status = "skipped"
    row.reason = "skipped by user"


def confirm_low_conf_defaults(results: list, aliases: dict | None = None,
                              aliases_path: Path | None = None
                              ) -> tuple[int, int]:
    """Explicitly keep every low-confidence default. Returns
    (confirmed, saved_to_aliases). (The CLI makes you press Enter per
    file; the GUI offers this one explicit button instead.)

    Rows whose folder came from the spectral audio analysis are saved
    to aliases.yaml when confirmed — the folder was earned by the
    audio, not the name — exactly like the CLI does when you keep an
    audio-suggested default."""
    n = 0
    n_saved = 0
    for r in results:
        if r.needs_review:
            r.needs_review = False
            r.reason += " (kept by user in preview)"
            if r.audio_suggested and aliases is not None \
                    and aliases_path is not None:
                aliases.setdefault("exact", {})[r.norm] = r.folder
                n_saved += 1
            n += 1
    if n_saved:
        save_aliases(aliases, aliases_path)
    return n, n_saved


def rows_resolved(results: list) -> bool:
    """True when nothing still needs a human decision."""
    return all(r.status in ("ok", "skipped", "special")
               and not r.needs_review for r in results)


def any_importable(results: list) -> bool:
    return any(r.status == "ok" and r.folder for r in results)


# ---------------------------------------------------------------------------
# Log plumbing — worker threads write here, the main thread drains it
# ---------------------------------------------------------------------------

class QueueLogWriter(io.TextIOBase):
    def __init__(self, q: queue.Queue):
        self._q = q

    def write(self, s: str) -> int:
        if s:
            self._q.put(s)
        return len(s)

    def flush(self) -> None:
        pass


# ---------------------------------------------------------------------------
# The GUI
# ---------------------------------------------------------------------------

COLUMNS = ("file", "track", "folder", "color", "group", "status", "notes")
COLUMN_HEADINGS = {
    "file": "File",
    "track": "Track name",
    "folder": "Folder",
    "color": "Color",
    "group": "Group",
    "status": "Status",
    "notes": "Notes",
}
COLUMN_WIDTHS = {
    "file": 200, "track": 150, "folder": 110, "color": 70,
    "group": 150, "status": 90, "notes": 320,
}


class PrepApp:
    def __init__(self, root: tk.Tk, data_dir: Path | None = None):
        self.root = root
        self.root.title("Pro Tools Session Prep")
        self.root.geometry("1060x760")
        self.root.minsize(860, 600)

        self.data_dir = data_dir or resolve_data_dir()
        self.config_path = self.data_dir / "config.yaml"
        self.aliases_path = self.data_dir / "aliases.yaml"
        self.cfg = prep_session.PrepConfig(
            prep_session.load_yaml(self.config_path))
        self.aliases = load_aliases(self.aliases_path)

        self.results: list = []
        self.rows: list[dict] = []
        self.preview_loaded = False
        self.ran = False
        self.running = False
        self._connected_name: str | None = None
        self._log_queue: queue.Queue = queue.Queue()
        self._active_combo: ttk.Combobox | None = None

        self._build_widgets()
        self._log("Pro Tools Session Prep — GUI\n")
        self._log(f"Config: {self.config_path}\n")
        self._log("Choose a stems folder to build the preview. Nothing "
                  "is imported until you press APPLY.\n")
        self._log("Pro Tools must be open with the mix template session, "
                  "and scripting must be enabled (Setup > Preferences).\n")
        try:
            import ptsl  # noqa: F401
        except ImportError:
            self._log("WARNING: py-ptsl is not installed in this Python — "
                      "APPLY will fail. See README.md install steps "
                      "(venv + pip install py-ptsl==602.0.1 pyyaml).\n")
        self._poll_log()

    # -- widgets ---------------------------------------------------------

    def _build_widgets(self) -> None:
        top = ttk.Frame(self.root, padding=(10, 10, 10, 0))
        top.pack(fill=tk.X)

        ttk.Label(top, text="Stems folder:").grid(row=0, column=0,
                                                  sticky=tk.W)
        self.stems_var = tk.StringVar()
        self.stems_entry = ttk.Entry(top, textvariable=self.stems_var,
                                     width=64, state="readonly")
        self.stems_entry.grid(row=0, column=1, sticky=tk.EW, padx=5)
        self.choose_btn = ttk.Button(
            top, text="Choose stems folder…",
            command=self._on_choose_folder)
        self.choose_btn.grid(row=0, column=2)
        top.columnconfigure(1, weight=1)

        opts = ttk.Frame(top)
        opts.grid(row=1, column=0, columnspan=3, sticky=tk.W, pady=(6, 0))
        self.audio_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            opts, text="Try audio analysis for unmatched names "
                       "(needs librosa, best-effort)",
            variable=self.audio_var).pack(side=tk.LEFT)
        self.spectral_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(
            opts, text="Spectral analysis for unclear stems "
                       "(numpy, automatic)",
            variable=self.spectral_var).pack(side=tk.LEFT, padx=(12, 0))
        self.check_btn = ttk.Button(
            opts, text="Check Pro Tools connection",
            command=self._on_check_connection)
        self.check_btn.pack(side=tk.LEFT, padx=(12, 0))

        table_frame = ttk.Frame(self.root, padding=(10, 6, 10, 0))
        table_frame.pack(fill=tk.BOTH, expand=True)
        self.tree = ttk.Treeview(table_frame, columns=COLUMNS,
                                 show="headings", selectmode="browse",
                                 height=14)
        for col in COLUMNS:
            self.tree.heading(col, text=COLUMN_HEADINGS[col])
            self.tree.column(col, width=COLUMN_WIDTHS[col],
                             stretch=(col in ("file", "notes")))
        vsb = ttk.Scrollbar(table_frame, orient=tk.VERTICAL,
                            command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        vsb.pack(side=tk.RIGHT, fill=tk.Y)
        self.tree.tag_configure("needs", background="#ffe0b3")
        self.tree.tag_configure("lowconf", background="#fff2b0")
        self.tree.tag_configure("special", foreground="#666666")
        self.tree.bind("<<TreeviewSelect>>", self._on_tree_select)
        self.tree.bind("<Double-1>", self._on_tree_double_click)

        self.counts_var = tk.StringVar(value="No preview yet.")
        ttk.Label(self.root, textvariable=self.counts_var,
                  padding=(10, 2, 10, 0)).pack(fill=tk.X)

        panel = ttk.LabelFrame(self.root, text="Selected file",
                               padding=10)
        panel.pack(fill=tk.X, padx=10, pady=(4, 0))
        self.detail_var = tk.StringVar(
            value="Select a flagged row to reassign it, or double-click "
                  "its Folder cell.")
        ttk.Label(panel, textvariable=self.detail_var,
                  wraplength=980, justify=tk.LEFT).pack(
                      anchor=tk.W, fill=tk.X)
        row2 = ttk.Frame(panel)
        row2.pack(fill=tk.X, pady=(6, 0))
        ttk.Label(row2, text="Assign folder:").pack(side=tk.LEFT)
        self.assign_combo = ttk.Combobox(
            row2, values=sorted(self.cfg.folders.keys()),
            state="readonly", width=24)
        self.assign_combo.pack(side=tk.LEFT, padx=5)
        self.assign_combo.bind("<<ComboboxSelected>>",
                               self._on_panel_assign)
        self.skip_btn = ttk.Button(row2, text="Skip selected file",
                                   command=self._on_skip_selected)
        self.skip_btn.pack(side=tk.LEFT, padx=5)
        self.confirm_btn = ttk.Button(
            row2, text="Confirm all low-confidence defaults",
            command=self._on_confirm_defaults)
        self.confirm_btn.pack(side=tk.LEFT, padx=5)

        actions = ttk.Frame(self.root, padding=(10, 8, 10, 0))
        actions.pack(fill=tk.X)
        self.apply_btn = ttk.Button(
            actions, text="APPLY — import into Pro Tools",
            command=self._on_apply, state=tk.DISABLED)
        self.apply_btn.pack(side=tk.LEFT)
        ttk.Button(actions, text="Quit",
                   command=self.root.destroy).pack(side=tk.RIGHT)

        log_frame = ttk.LabelFrame(self.root, text="Log",
                                   padding=(10, 4, 10, 10))
        log_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=(6, 10))
        self.log_text = tk.Text(log_frame, height=11, wrap=tk.WORD,
                                state=tk.DISABLED)
        log_vsb = ttk.Scrollbar(log_frame, orient=tk.VERTICAL,
                                command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=log_vsb.set)
        self.log_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        log_vsb.pack(side=tk.RIGHT, fill=tk.Y)

        self.status_var = tk.StringVar(value="Ready — choose a stems folder.")
        ttk.Label(self.root, textvariable=self.status_var,
                  padding=(10, 0, 10, 6)).pack(fill=tk.X)

    # -- log ---------------------------------------------------------------

    def _log(self, text: str) -> None:
        self._log_queue.put(text)

    def _poll_log(self) -> None:
        try:
            while True:
                item = self._log_queue.get_nowait()
                if item == "__RUN_DONE__":
                    self._on_run_done()
                    continue
                if item == "__CHECK_DONE__":
                    self._set_running(False)
                    if self._connected_name:
                        self.status_var.set(
                            f"Connected: Pro Tools session "
                            f"'{self._connected_name}'.")
                    else:
                        self.status_var.set("Connected to Pro Tools.")
                    continue
                if item == "__CHECK_FAIL__":
                    self._set_running(False)
                    self.status_var.set("Not connected — see log.")
                    continue
                self.log_text.configure(state=tk.NORMAL)
                self.log_text.insert(tk.END, item)
                self.log_text.see(tk.END)
                self.log_text.configure(state=tk.DISABLED)
        except queue.Empty:
            pass
        self.root.after(100, self._poll_log)

    def _set_running(self, running: bool) -> None:
        self.running = running
        state = tk.DISABLED if running else tk.NORMAL
        self.choose_btn.configure(state=state)
        self.check_btn.configure(state=state)
        self.skip_btn.configure(state=state)
        self.confirm_btn.configure(state=state)
        self.assign_combo.configure(state="readonly" if not running
                                    else tk.DISABLED)
        self._update_apply_state()

    # -- preview -----------------------------------------------------------

    def _on_choose_folder(self) -> None:
        folder = filedialog.askdirectory(
            title="Choose the folder containing the stems")
        if not folder:
            return
        self.stems_var.set(folder)
        self._run_preview(Path(folder))

    def _run_preview(self, stems_dir: Path) -> None:
        self._destroy_active_combo()
        self.preview_loaded = False
        self.ran = False
        for item in self.tree.get_children():
            self.tree.delete(item)
        self.results = []
        self.rows = []
        self._log(f"\nScanning {stems_dir} …\n")
        self.status_var.set("Building preview…")
        self.root.update_idletasks()
        # Capture any stdout from matching (e.g. the librosa stub) so
        # it lands in the log pane instead of a console.
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                self.results = preview_results(
                    stems_dir, self.cfg, self.aliases,
                    use_audio_analysis=self.audio_var.get(),
                    use_spectral=self.spectral_var.get())
        except Exception as exc:  # unreadable folder, bad config, …
            self._log(f"ERROR building preview: {exc!r}\n")
            self.status_var.set("Preview failed — see log.")
            return
        captured = buf.getvalue()
        if captured:
            self._log(captured)
        if not self.results:
            self._log("No audio files found in that folder.\n")
            self.status_var.set("No audio files found.")
            self.counts_var.set("No audio files found.")
            self._update_apply_state()
            return
        if (self.cfg.pair_mode == "stereo"
                and any(r.pair_with for r in self.results)
                and not prep_session.ffmpeg_available(
                    self.cfg.ffmpeg_path)):
            self._log("WARNING: this run has L/R pairs to combine into "
                      "stereo, but ffmpeg was not found. Install it "
                      "before APPLY (brew install ffmpeg), or set "
                      "pair_detection.mode: two-mono in config.yaml. "
                      "The run will abort at the import step if ffmpeg "
                      "is still missing.\n")
        self.rows = build_rows(self.results, self.cfg)
        self._populate_tree()
        self.preview_loaded = True
        self.counts_var.set(format_counts(self.results))
        n_attention = sum(1 for row in self.rows if row["attention"])
        if n_attention:
            self.status_var.set(
                f"Preview ready — {n_attention} file(s) need a decision "
                f"before APPLY. Double-click a Folder cell to reassign.")
        else:
            self.status_var.set("Preview ready — everything matched. "
                                "Press APPLY to import.")
        self._log(f"Preview ready: {format_counts(self.results)}\n")
        self._update_apply_state()

    def _populate_tree(self) -> None:
        for row in self.rows:
            tag = ""
            if row["result"].status == "special":
                tag = "special"
            elif row["result"].needs_review:
                tag = "lowconf"
            elif row["attention"]:
                tag = "needs"
            self.tree.insert("", tk.END, values=(
                row["file"], row["track"], row["folder"], row["color"],
                row["group"], row["status"], row["notes"]), tags=(tag,))

    def _row_for_item(self, item: str) -> dict | None:
        idx = self.tree.index(item)
        return self.rows[idx] if 0 <= idx < len(self.rows) else None

    def _rebuild_row(self, idx: int) -> dict:
        """Recompute one row dict from its (just mutated) MatchResult."""
        row = build_rows([self.results[idx]], self.cfg)[0]
        self.rows[idx] = row
        return row

    def _refresh_row(self, idx: int) -> None:
        row = self.rows[idx]
        item = self.tree.get_children()[idx]
        values = (row["file"], row["track"], row["folder"], row["color"],
                  row["group"], row["status"], row["notes"])
        tag = ""
        if row["result"].status == "special":
            tag = "special"
        elif row["result"].needs_review:
            tag = "lowconf"
        elif row["attention"]:
            tag = "needs"
        self.tree.item(item, values=values, tags=(tag,))

    def _refresh_all_rows(self) -> None:
        self.rows = build_rows(self.results, self.cfg)
        for item in self.tree.get_children():
            self.tree.delete(item)
        self._populate_tree()

    # -- assignment ----------------------------------------------------------

    def _selected_row(self) -> dict | None:
        sel = self.tree.selection()
        return self._row_for_item(sel[0]) if sel else None

    def _on_tree_select(self, _event=None) -> None:
        row = self._selected_row()
        if row is None:
            self.detail_var.set(
                "Select a flagged row to reassign it, or double-click "
                "its Folder cell.")
            self.assign_combo.set("")
            return
        r = row["result"]
        self.detail_var.set(f"{row['file']}  [{row['status']}]  {row['notes']}")
        if r.status == "special":
            self.assign_combo.set("")
        else:
            self.assign_combo.set(row["folder"]
                                  if row["folder"] != "—" else "")

    def _assign_selected(self, folder: str) -> None:
        row = self._selected_row()
        if row is None:
            return
        r = row["result"]
        if r.status == "special":
            return
        idx = self.results.index(r)
        assign_folder(r, folder, self.cfg, self.aliases, self.aliases_path)
        self._rebuild_row(idx)
        self._refresh_row(idx)
        self.counts_var.set(format_counts(self.results))
        self._log(f"Assigned {row['file']} -> {folder} "
                  f"(saved to aliases.yaml)\n")
        self._update_apply_state()

    def _on_panel_assign(self, _event=None) -> None:
        folder = self.assign_combo.get()
        if folder:
            self._assign_selected(folder)

    def _destroy_active_combo(self) -> None:
        if self._active_combo is not None:
            try:
                self._active_combo.destroy()
            except tk.TclError:
                pass
            self._active_combo = None

    def _on_tree_double_click(self, event) -> None:
        item = self.tree.identify_row(event.y)
        if not item:
            return
        # Is the click inside the Folder cell? (Compare against the
        # cell's bbox rather than identify_column: the "#n" numbering
        # differs between Tk builds when show="headings" hides #0.)
        folder_bbox = self.tree.bbox(item, column="folder")
        if not folder_bbox:
            return
        if not (folder_bbox[0] <= event.x
                < folder_bbox[0] + folder_bbox[2]):
            return
        row = self._row_for_item(item)
        if row is None or row["result"].status == "special":
            return
        self.tree.selection_set(item)
        self._destroy_active_combo()
        bbox = self.tree.bbox(item, column="folder")
        if not bbox:
            return
        combo = ttk.Combobox(
            self.tree, values=sorted(self.cfg.folders.keys()),
            state="readonly")
        combo.place(x=bbox[0], y=bbox[1], width=bbox[2], height=bbox[3])
        combo.set(row["folder"] if row["folder"] != "—" else "")
        combo.focus_set()
        self._active_combo = combo
        done = {"flag": False}

        def commit(_e=None):
            if done["flag"]:
                return
            done["flag"] = True
            value = combo.get()
            self._destroy_active_combo()
            if value:
                self._assign_selected(value)

        def cancel(_e=None):
            if done["flag"]:
                return
            done["flag"] = True
            self._destroy_active_combo()

        combo.bind("<<ComboboxSelected>>", commit)
        combo.bind("<FocusOut>", cancel)
        combo.bind("<Escape>", cancel)

    def _on_skip_selected(self) -> None:
        row = self._selected_row()
        if row is None:
            return
        r = row["result"]
        idx = self.results.index(r)
        skip_row(r)
        self._rebuild_row(idx)
        self._refresh_row(idx)
        self.counts_var.set(format_counts(self.results))
        self._log(f"Skipped {row['file']} (not imported)\n")
        self._update_apply_state()

    def _on_confirm_defaults(self) -> None:
        n, n_saved = confirm_low_conf_defaults(
            self.results, self.aliases, self.aliases_path)
        if n == 0:
            self._log("No low-confidence defaults to confirm.\n")
            return
        self._refresh_all_rows()
        self.counts_var.set(format_counts(self.results))
        msg = f"Confirmed {n} low-confidence default(s)."
        if n_saved:
            msg += f" {n_saved} audio-suggested folder(s) saved to aliases.yaml."
        self._log(msg + "\n")
        self._update_apply_state()

    # -- apply state ---------------------------------------------------------

    def _update_apply_state(self) -> None:
        if self.running:
            self.apply_btn.configure(state=tk.DISABLED)
            return
        ok = (self.preview_loaded
              and rows_resolved(self.results)
              and any_importable(self.results)
              and not self.ran)
        self.apply_btn.configure(state=tk.NORMAL if ok else tk.DISABLED)

    # -- Pro Tools connection --------------------------------------------------

    def _on_check_connection(self) -> None:
        self._set_running(True)
        self._log("\nChecking Pro Tools connection…\n")
        self.status_var.set("Checking Pro Tools connection…")

        def work() -> None:
            try:
                import ptsl
            except ImportError as exc:
                self._log("CANNOT CONNECT: py-ptsl is not installed in "
                          "this Python.\n")
                self._log("Fix: activate the venv and run: python -m pip "
                          "install py-ptsl==602.0.1 pyyaml "
                          "(see README.md).\n")
                self._log(f"(detail: {exc!r})\n")
                self._log_queue.put("__CHECK_FAIL__")
                return
            try:
                with ptsl.open_engine(
                        company_name="GoodePrep",
                        application_name="prep_gui.py") as engine:
                    name = engine.session_name()
                self._connected_name = name
                self._log(f"Connected: Pro Tools session '{name}'.\n")
                self._log_queue.put("__CHECK_DONE__")
            except Exception as exc:  # noqa: BLE001 — report plainly
                self._log("CANNOT CONNECT to Pro Tools.\n")
                self._log("Open the mix template session in Pro Tools and "
                          "make sure scripting is enabled (Setup > "
                          "Preferences > Pro Tools Scripting). Then try "
                          "again.\n")
                self._log(f"(detail: {exc!r})\n")
                self._log_queue.put("__CHECK_FAIL__")

        threading.Thread(target=work, daemon=True).start()

    # -- APPLY -----------------------------------------------------------------

    def _on_apply(self) -> None:
        if not self.preview_loaded or not rows_resolved(self.results):
            return
        n = sum(1 for r in self.results
                if r.status == "ok" and r.folder)
        if not messagebox.askyesno(
                "Import into Pro Tools?",
                f"Import {n} file(s) as new tracks into the open Pro "
                f"Tools session, with Copy + convert to the session "
                f"sample rate?\n\n"
                f"Folder moves and group assignments are still manual "
                f"steps — the report will list them."):
            return
        self._set_running(True)
        self.status_var.set("Importing into Pro Tools… (see log)")
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        report_path = self.data_dir / f"prep-report-{stamp}.txt"
        self._log(f"\n--- APPLY: importing {n} file(s) ---\n")

        def work() -> None:
            writer = QueueLogWriter(self._log_queue)
            try:
                with contextlib.redirect_stdout(writer):
                    prep_session.execute(self.results, self.cfg,
                                         report_path)
            except Exception as exc:  # noqa: BLE001 — report plainly
                self._log(f"\nERROR during Pro Tools step: {exc!r}\n")
                self._log("Check Pro Tools is open with the template "
                          "session, scripting is enabled, and no dialog "
                          "is blocking it.\n")
                self._log("Nothing further was attempted after the "
                          "failure — re-run to retry; already-imported "
                          "tracks will appear as duplicates, so check "
                          "the session first.\n")
                self._log_queue.put("__RUN_DONE__")
                return
            if report_path.exists():
                self._log("\n--- VERIFICATION REPORT "
                          f"({report_path.name}) ---\n")
                try:
                    self._log(report_path.read_text(encoding="utf-8"))
                except OSError as exc:
                    self._log(f"(could not read report file: {exc})\n")
            self._log_queue.put("__RUN_DONE__")

        threading.Thread(target=work, daemon=True).start()

    def _on_run_done(self) -> None:
        self.ran = True
        self._refresh_all_rows()
        self.counts_var.set(format_counts(self.results))
        self._set_running(False)
        self.status_var.set("Done — see the log and the report file. "
                            "Pick a new stems folder to run again.")
        self._log("Done.\n")


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(
        description="GUI for Pro Tools session prep (same flow as "
                    "prep_session.py, no Terminal needed after setup).")
    ap.add_argument("--stems-dir", type=Path, default=None,
                    help="Pre-fill the stems folder and build the preview")
    args = ap.parse_args(argv)

    root = tk.Tk()
    app = PrepApp(root)
    if args.stems_dir is not None:
        if args.stems_dir.is_dir():
            app.stems_var.set(str(args.stems_dir))
            app._run_preview(args.stems_dir)
        else:
            app._log(f"Not a folder: {args.stems_dir}\n")
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
