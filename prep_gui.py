#!/usr/bin/env python3
"""
prep_gui.py — minimal GUI for the Pro Tools stem importer.

What it does:
  1. Pick a stems folder — or a .zip of stems (extracted and scanned
     in one step). The last folder is remembered and prefilled.
  2. Show a preview table: file, track name, action (import stereo /
     import mono / L/R pair -> 1 stereo / dual-mono -> mono), sample
     rate, and notes. Problems (silent files, unreadable files, pair
     sides with different content on both channels) are flagged in
     red and must be resolved (Skip / Import as-is) before APPLY.
     Level warnings (clipped / very quiet / silent) show in the
     notes column — warnings only. "Check against open session"
     marks tracks that already exist in the open session (warning
     only, never auto-skips). Double-click a row's Track cell to
     rename it, or its Action cell to change its kind (stem / mono
     / stereo / reference); the "Post-import jobs" checkboxes
     (strip silence, batch fades) are OFF by default and the
     preview lists any job that will run.
  3. APPLY imports the confirmed files into the open Pro Tools
     session (Copy + ConvertAudio, session rate) — nothing imports
     before APPLY. Optionally creates a fresh session from a Pro
     Tools template first — pick it from the dropdown (read from
     ~/Documents/Pro Tools/Session Templates; "JG Mix Template"
     by default, editable and remembered, so the app works with
     any template) or type a name by hand. If Pro Tools is closed
     when a new session is requested, the app opens it and waits
     for it to become ready, then runs the whole setup itself.
     The import runs in a background thread with a progress bar;
     the window stays responsive.
  4. "Undo last import" deletes exactly the tracks from the latest
     import report, only in the matching session.

It does NOT classify, route, color, or move tracks — the SoundFlow
script owns folder filing, routing, and coloring. No audio
classification of any kind (no spectral analysis, no librosa).
The app never assumes anything about the template's contents — it
only needs the template's NAME to create a session from it.

Structure (for headless testing): the pure preview pipeline lives in
prep_session.py (scan_stems -> analyze_items -> print_plan), and the
GUI's preview_results() reuses the same functions — the preview you
see in the GUI is exactly the preview the CLI shows. The GUI adds
only the window, the buttons, and problem resolution.

Settings (last stems folder, template name/group, session location)
persist in ~/.goode_prep_settings.json — NOT inside the git
checkout, so `git pull` never touches them.

USAGE
  python3 prep_gui.py
  * Choose the stems folder (or .zip) -> preview appears.
  * Resolve any red problem rows (Skip / Import as-is).
  * Click "APPLY — import into Pro Tools" to run the import.
"""

from __future__ import annotations

import queue
import shutil
import sys
import threading
import traceback
from pathlib import Path

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import prep_session as ps

# Where the app looks for config.yaml.
SCRIPT_DIR = Path(__file__).resolve().parent


def resolve_data_dir() -> Path:
    """Directory holding config.yaml. Prefers the bundled copy next
    to this script (PyInstaller/py2app), else the script's own
    directory."""
    base = getattr(sys, "_MEIPASS", None)
    if base:
        candidate = Path(base) / "config.yaml"
        if candidate.is_file():
            return Path(base)
    return SCRIPT_DIR


def load_config() -> ps.PrepConfig:
    return ps.PrepConfig(ps.load_yaml(resolve_data_dir() / "config.yaml"))


def preview_results(stems_dir: Path, cfg: ps.PrepConfig
                    ) -> list[ps.ImportItem]:
    """Headless-safe preview pipeline: scan + probe + decide actions.
    Returns the items in preview order. Raises FileNotFoundError
    when the folder has no audio files (same as the CLI)."""
    items = ps.scan_stems(stems_dir, cfg)
    ffmpeg_cmd, _src = ps.resolve_ffmpeg(cfg.ffmpeg_path)
    ps.analyze_items(items, cfg, ffmpeg_cmd)
    return items


def resolve_all_problems(items: list[ps.ImportItem]) -> None:
    """Mark every problem item skipped. (The GUI resolves problems
    per-row with Skip / Import as-is buttons; this is the
    'Skip all problems' bulk action.)"""
    for r in items:
        if r.status == "problem":
            r.status = "skipped"
            r.action = "skipped"
            r.problem = None
            r.reason = "skipped by user"


class PrepApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("Pro Tools Stem Importer")
        self.cfg: ps.PrepConfig | None = None
        self.stems_dir: Path | None = None
        self.items: list[ps.ImportItem] = []
        self.ffmpeg_src = "unknown"
        # Remembered settings (feature 9) — home dir, not the repo.
        self.settings = ps.load_settings()
        # Temp dir when the source is a .zip (feature 1): kept alive
        # until the import finishes, then deleted.
        self._zip_tmpdir: Path | None = None
        self._zip_source: Path | None = None
        # Background work (feature 11): the worker thread only puts
        # messages on this queue; widgets are touched from the main
        # thread via _poll_tasks(). Tkinter is not thread-safe.
        self._task_queue: queue.Queue = queue.Queue()
        self._polling = False
        # Background tasks in flight (import / session check / undo).
        # The poll loop keeps running while this is > 0 — it must NOT
        # stop just because the queue is momentarily empty, or a
        # result posted a second later is never picked up and the
        # window sits on "Checking…" forever.
        self._active_tasks = 0
        self._importing = False
        self._session_name_edited = False
        # Track names from the last "Check against open session"
        # (feature 7) — kept so a rename/kind edit can re-run the
        # already-in-session check without reconnecting (feature 15).
        self._session_tracks: list[str] = []
        # Post-import job toggles (feature 16): all OFF by default.
        self.job_vars: dict[str, tk.BooleanVar] = {}
        # Session templates found on disk (feature 12) — filled by
        # _load_templates() during _build_ui.
        self._templates: list[tuple[str, str]] = []
        self._template_by_label: dict[str, tuple[str, str]] = {}
        # (group, name) of the template picked from the dropdown —
        # needed because a plain name can exist in several groups
        # ("JG Mix Template" top-level AND in "My Mixes"), so the
        # name alone does not identify the pick. Cleared on any
        # manual edit of the template field.
        self._selected_template: tuple[str, str] | None = None
        try:
            self.cfg = load_config()
            _cmd, self.ffmpeg_src = ps.resolve_ffmpeg(
                self.cfg.ffmpeg_path)
        except Exception as exc:
            messagebox.showerror("Config error",
                                 f"Could not load config.yaml:\n{exc}")
            root.destroy()
            return
        self._build_ui()
        self._refresh_apply_state()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        # Prefill the remembered folder and preview it (feature 9).
        remembered = self.settings.get("last_stems_folder", "")
        if remembered:
            path = Path(remembered)
            if path.is_dir() or (path.is_file()
                                 and path.suffix.lower() == ".zip"):
                self._set_source(path)
            else:
                self.folder_label.config(
                    text=f"Last folder not found: {remembered}")

    # -- UI ---------------------------------------------------------------

    def _build_ui(self) -> None:
        pad = {"padx": 6, "pady": 4}
        main = ttk.Frame(self.root)
        main.pack(fill=tk.BOTH, expand=True, padx=8, pady=8)

        top = ttk.Frame(main)
        top.pack(fill=tk.X, **pad)
        ttk.Button(top, text="Choose stems folder…",
                   command=self._on_choose_folder).pack(side=tk.LEFT)
        ttk.Button(top, text="Choose .zip…",
                   command=self._on_choose_zip).pack(side=tk.LEFT,
                                                     padx=4)
        ttk.Button(top, text="Check against open session",
                   command=self._on_check_session).pack(side=tk.LEFT,
                                                        padx=4)
        self.folder_label = ttk.Label(top, text="No folder selected",
                                      foreground="gray")
        self.folder_label.pack(side=tk.LEFT, padx=8)

        # New session from template (feature 10). Template-agnostic:
        # the app only needs the template's NAME — nothing about its
        # folders, buses, or tracks is assumed anywhere.
        ns = ttk.LabelFrame(main, text="New session from template "
                                       "(optional)")
        ns.pack(fill=tk.X, **pad)
        self.new_session_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            ns, text="Create a new session from a template, then "
                     "import into it",
            variable=self.new_session_var,
            command=self._on_new_session_toggle).pack(
                anchor=tk.W, padx=6, pady=2)
        grid = ttk.Frame(ns)
        grid.pack(fill=tk.X, padx=6, pady=2)
        ttk.Label(grid, text="Session name:").grid(
            row=0, column=0, sticky=tk.W, padx=4, pady=2)
        self.session_name_entry = ttk.Entry(grid, width=40)
        self.session_name_entry.grid(row=0, column=1, sticky=tk.EW,
                                     padx=4, pady=2)
        self.session_name_entry.bind(
            "<Key>", lambda _e: self._mark_session_name_edited())
        ttk.Label(grid, text="Template:").grid(
            row=1, column=0, sticky=tk.W, padx=4, pady=2)
        # Template dropdown (feature 12): read from the Pro Tools
        # templates folder so the name/group never has to be typed
        # from memory. Editable — typing a custom name still works
        # (factory templates live in the app bundle, not the
        # templates folder, so they are not listed).
        self.template_entry = ttk.Combobox(grid, width=38)
        self.template_entry.grid(row=1, column=1, sticky=tk.EW,
                                 padx=4, pady=2)
        self.template_entry.bind("<<ComboboxSelected>>",
                                 self._on_template_selected)
        self.template_entry.bind(
            "<KeyRelease>", lambda _e: self._clear_template_selection())
        self.template_refresh_btn = ttk.Button(
            grid, text="Refresh", command=self._on_refresh_templates)
        self.template_refresh_btn.grid(row=1, column=2, padx=4, pady=2)
        self._load_templates()
        self.template_entry.insert(
            0, self.settings.get("template_name", "JG Mix Template"))
        # No Template group field (removed Dec 3, 2026 — Josh:
        # useless now the template is picked directly). The group
        # is derived internally — see _current_template(): a
        # dropdown pick carries its scanned group, a typed name
        # is looked up in the scanned list, and the remembered
        # group in the settings file is only a silent fallback
        # (never shown). The API call still needs the group, so
        # it is passed along — just never typed.
        ttk.Label(grid, text="Save in:").grid(
            row=2, column=0, sticky=tk.W, padx=4, pady=2)
        self.location_entry = ttk.Entry(grid, width=40)
        self.location_entry.grid(row=2, column=1, sticky=tk.EW,
                                 padx=4, pady=2)
        self.location_entry.insert(
            0, self.settings.get("last_session_location", ""))
        self.location_btn = ttk.Button(
            grid, text="Choose…", command=self._on_choose_location)
        self.location_btn.grid(row=2, column=2, padx=4, pady=2)
        grid.columnconfigure(1, weight=1)
        self._new_session_widgets = [
            self.session_name_entry, self.template_entry,
            self.location_entry, self.location_btn,
            self.template_refresh_btn]
        self._on_new_session_toggle()

        # Post-import jobs (feature 16): opt-in toggles, ALL OFF by
        # default. Strip silence runs on the prepared copies before
        # import; batch fades runs on the new tracks after import.
        # Duplicate playlists / inputs-to-no-input / insert-a-plugin
        # are NOT here — py-ptsl has no op for any of them (see
        # README.md "Post-import jobs").
        jobs_frame = ttk.LabelFrame(
            main, text="Post-import jobs (opt-in — all off by default)")
        jobs_frame.pack(fill=tk.X, **pad)
        for key, label in (
                ("strip_silence",
                 "Strip silence (ffmpeg, on the prepared copies "
                 "before import — never the originals)"),
                ("batch_fades",
                 "Batch fades (PTSL, on the new tracks after import)")):
            var = tk.BooleanVar(value=False)
            self.job_vars[key] = var
            ttk.Checkbutton(jobs_frame, text=label, variable=var,
                            command=self._update_detail).pack(
                                anchor=tk.W, padx=6, pady=1)

        columns = ("file", "track", "action", "rate", "notes")
        self.tree = ttk.Treeview(main, columns=columns,
                                 show="headings", height=18)
        self.tree.heading("file", text="File")
        self.tree.heading("track", text="Track")
        self.tree.heading("action", text="Action")
        self.tree.heading("rate", text="Rate")
        self.tree.heading("notes", text="Notes")
        self.tree.column("file", width=260)
        self.tree.column("track", width=160)
        self.tree.column("action", width=220)
        self.tree.column("rate", width=60)
        self.tree.column("notes", width=320)
        self.tree.pack(fill=tk.BOTH, expand=True, **pad)
        self.tree.tag_configure("problem", foreground="red")
        self.tree.tag_configure("skipped", foreground="gray")
        self.tree.tag_configure("insession", foreground="#cc7a00")
        # Per-file overrides (feature 15): double-click the Track
        # column to rename, the Action column to change the kind.
        self.tree.bind("<Double-1>", self._on_tree_double_click)

        edit_bar = ttk.Frame(main)
        edit_bar.pack(fill=tk.X, **pad)
        ttk.Label(edit_bar,
                  text="Selected row:").pack(side=tk.LEFT)
        ttk.Button(edit_bar, text="Rename…",
                   command=self._on_rename_selected).pack(
                       side=tk.LEFT, padx=4)
        ttk.Button(edit_bar, text="Set kind…",
                   command=self._on_kind_selected).pack(
                       side=tk.LEFT, padx=4)
        ttk.Label(edit_bar,
                  text="Kinds: stem (auto) / mono / stereo / "
                       "reference. Reference appends ' ref' to the "
                       "name when it has no ref token, so the "
                       "SoundFlow REF move catches it.",
                  foreground="gray").pack(side=tk.LEFT, padx=8)

        problem_bar = ttk.Frame(main)
        problem_bar.pack(fill=tk.X, **pad)
        ttk.Label(problem_bar,
                  text="Problem rows (red) must be resolved first:").pack(
                      side=tk.LEFT)
        ttk.Button(problem_bar, text="Skip selected",
                   command=lambda: self._resolve_selected("skipped")
                   ).pack(side=tk.LEFT, padx=4)
        ttk.Button(problem_bar, text="Import selected as-is",
                   command=lambda: self._resolve_selected("ok")).pack(
                       side=tk.LEFT, padx=4)
        ttk.Button(problem_bar, text="Skip all problems",
                   command=self._on_skip_all_problems).pack(
                       side=tk.LEFT, padx=4)

        self.detail = ttk.Label(main, text="", wraplength=900,
                                justify=tk.LEFT, foreground="gray")
        self.detail.pack(fill=tk.X, **pad)

        progress_frame = ttk.Frame(main)
        progress_frame.pack(fill=tk.X, **pad)
        self.progress = ttk.Progressbar(progress_frame, orient=tk.HORIZONTAL,
                                        mode="determinate", maximum=100,
                                        value=0)
        self.progress.pack(fill=tk.X, side=tk.LEFT, expand=True)
        self.progress_label = ttk.Label(progress_frame, text="",
                                        foreground="gray")
        self.progress_label.pack(side=tk.LEFT, padx=8)

        bottom = ttk.Frame(main)
        bottom.pack(fill=tk.X, **pad)
        self.undo_btn = ttk.Button(
            bottom, text="Undo last import…",
            command=self._on_undo_last)
        self.undo_btn.pack(side=tk.LEFT)
        self.apply_btn = ttk.Button(
            bottom, text="APPLY — import into Pro Tools",
            command=self._on_apply, state=tk.DISABLED)
        self.apply_btn.pack(side=tk.RIGHT)
        ttk.Label(bottom,
                  text="Preview first — nothing imports until APPLY. "
                       "Folder filing, routing and coloring are done "
                       "by the SoundFlow script after import.",
                  foreground="gray", wraplength=520,
                  justify=tk.LEFT).pack(side=tk.LEFT)

    def _on_new_session_toggle(self) -> None:
        state = tk.NORMAL if self.new_session_var.get() \
            else tk.DISABLED
        for widget in self._new_session_widgets:
            widget.config(state=state)

    def _set_entry_text(self, entry: ttk.Entry, text: str) -> None:
        """Set an entry's text even when it is disabled (insert/delete
        on a disabled Entry are silently ignored by Tk, so prefill
        would vanish without this). Uses instate — the ttk state
        option reads back as an index object, so a plain
        == 'disabled' check never matches."""
        was_disabled = entry.instate(["disabled"])
        if was_disabled:
            entry.config(state=tk.NORMAL)
        entry.delete(0, tk.END)
        entry.insert(0, text)
        if was_disabled:
            entry.config(state=tk.DISABLED)

    def _mark_session_name_edited(self) -> None:
        self._session_name_edited = True

    # -- session templates (feature 12) -------------------------------------

    def _load_templates(self) -> None:
        """Scan the Pro Tools templates folder and fill the
        template dropdown. A missing/empty folder leaves the
        dropdown empty — manual entry still works exactly as
        before."""
        self._templates = ps.scan_session_templates()
        self._template_by_label = {
            ps.template_label(group, name): (group, name)
            for group, name in self._templates}
        self._template_by_name: dict[str, list[tuple[str, str]]] = {}
        for group, name in self._templates:
            self._template_by_name.setdefault(name, []).append(
                (group, name))
        self.template_entry["values"] = sorted(
            self._template_by_label)

    def _on_refresh_templates(self) -> None:
        """Re-scan the templates folder (in case one was added
        while the app is open). Keeps the current template pick."""
        self._load_templates()
        self.progress_label.config(
            text=f"Templates refreshed — {len(self._templates)} "
                 f"found")

    def _set_combobox_text(self, combo: ttk.Combobox,
                           text: str) -> None:
        """Set a Combobox's text even when it is disabled (uses
        instate — the ttk state option reads back as a tuple, so a
        plain == 'disabled' check does not work)."""
        was_disabled = combo.instate(["disabled"])
        if was_disabled:
            combo.config(state=tk.NORMAL)
        combo.delete(0, tk.END)
        combo.insert(0, text)
        if was_disabled:
            combo.config(state=tk.DISABLED)

    def _clear_template_selection(self) -> None:
        """Manual typing invalidates the stored dropdown pick."""
        self._selected_template = None

    def _on_template_selected(self, _event=None) -> None:
        """A dropdown pick remembers the template (see
        _selected_template) and silently remembers its group in
        the settings file — there is no group field anymore, so
        the pick is the only place the group is seen (in the
        dropdown label itself). Free-typed text (not a listed
        label) is left alone."""
        label = self.template_entry.get().strip()
        found = self._template_by_label.get(label)
        if found is None:
            return
        group, name = found
        self._selected_template = (group, name)
        self._set_combobox_text(self.template_entry, name)
        ps.update_settings(template_name=name, template_group=group)
        self.settings.update({"template_name": name,
                              "template_group": group})

    def _current_template(self) -> tuple[str, str]:
        """(template name, template group) for the API call. The
        group is derived, never typed: the stored dropdown pick
        wins when the field still shows it (a plain name can
        exist in several groups, so the name alone does not
        identify the pick); a label with a group suffix
        ("Name  (Group)") resolves through the scanned list; a
        typed name is looked up in the scanned list — if several
        groups share the name, the remembered group wins when it
        is one of them, else the first match; a typed name that
        matches the remembered template but is not in the scan
        (templates folder unavailable) falls back to the
        remembered group; anything else is the typed name with
        group "" (top-level), so a template the scan cannot see
        still works."""
        text = self.template_entry.get().strip()
        selected = self._selected_template
        if selected is not None and text == selected[1]:
            return selected[1], selected[0]
        if "  (" in text:
            found = self._template_by_label.get(text)
            if found is not None:
                return found[1], found[0]
        matches = getattr(self, "_template_by_name", {}).get(text,
                                                             [])
        if matches:
            remembered = self.settings.get("template_group", "")
            for group, name in matches:
                if group == remembered:
                    return name, group
            return matches[0][1], matches[0][0]
        if text and text == self.settings.get("template_name", ""):
            return text, self.settings.get("template_group", "")
        return text, ""

    # -- source selection (folder / zip, feature 1) ------------------------

    def _set_source(self, source: Path) -> None:
        """Accept a stems folder or a .zip; resolve it, remember it,
        prefill the session name, and refresh the preview."""
        try:
            stems_dir, tmpdir = ps.resolve_stems_source(source)
        except (FileNotFoundError, ValueError) as exc:
            messagebox.showerror("No stems", str(exc))
            return
        self._cleanup_zip_tmpdir()
        self._zip_tmpdir = tmpdir
        self._zip_source = source if tmpdir is not None else None
        self.stems_dir = stems_dir
        self.folder_label.config(
            text=(f"{source} (zip — extracted)"
                  if tmpdir is not None else str(source)))
        ps.update_settings(last_stems_folder=str(source))
        self.settings["last_stems_folder"] = str(source)
        # Prefill the new-session name from the folder (or zip) name
        # — unless Josh already typed his own.
        if not self._session_name_edited:
            base = (source.stem if tmpdir is not None
                    else source.name)
            self._set_entry_text(
                self.session_name_entry,
                ps.sanitize_session_name(base))
        self._refresh_preview()

    def _cleanup_zip_tmpdir(self) -> None:
        if self._zip_tmpdir is not None:
            shutil.rmtree(self._zip_tmpdir, ignore_errors=True)
            self._zip_tmpdir = None
            self._zip_source = None

    def _picker_start_dir(self) -> str:
        """Starting directory for the stems pickers: ~/Downloads
        when it exists (stems usually land there as zips from
        WeTransfer/Dropbox/Drive), else the home directory. This
        is only the dialog's starting directory — the remembered
        last folder still prefills the path and auto-previews."""
        downloads = Path.home() / "Downloads"
        return str(downloads) if downloads.is_dir() \
            else str(Path.home())

    def _on_choose_folder(self) -> None:
        folder = filedialog.askdirectory(
            title="Choose stems folder",
            initialdir=self._picker_start_dir())
        if not folder:
            return
        self._set_source(Path(folder))

    def _on_choose_zip(self) -> None:
        path = filedialog.askopenfilename(
            title="Choose stems .zip",
            filetypes=[("Zip files", "*.zip"), ("All files", "*.*")],
            initialdir=self._picker_start_dir())
        if not path:
            return
        self._set_source(Path(path))

    def _on_choose_location(self) -> None:
        folder = filedialog.askdirectory(
            title="Where should the new session be saved?")
        if not folder:
            return
        self._set_entry_text(self.location_entry, folder)

    # -- preview ------------------------------------------------------------

    def _refresh_preview(self) -> None:
        if self.stems_dir is None or self.cfg is None:
            return
        try:
            self.items = preview_results(self.stems_dir, self.cfg)
        except FileNotFoundError as exc:
            messagebox.showerror("No stems", str(exc))
            return
        except Exception:
            messagebox.showerror("Preview failed",
                                 traceback.format_exc())
            return
        self._populate_tree()
        self._update_detail()
        self._refresh_apply_state()

    def _row_tag(self, r: ps.ImportItem) -> str:
        if r.status == "problem":
            return "problem"
        if r.status == "skipped":
            return "skipped"
        if r.in_session:
            return "insession"
        return ""

    def _populate_tree(self) -> None:
        for row in self.tree.get_children():
            self.tree.delete(row)
        for r in self.items:
            sr = (f"{r.sample_rate // 1000}k" if r.sample_rate
                  else ("-" if self.ffmpeg_src != "missing"
                      else "ffmpeg missing"))
            self.tree.insert("", tk.END, iid=str(r.path), values=(
                r.rel_path or r.path.name, r.track_name, r.action,
                sr, ps.display_notes(r)), tags=(self._row_tag(r),))

    def _refresh_row(self, r: ps.ImportItem) -> None:
        sr = (f"{r.sample_rate // 1000}k" if r.sample_rate
              else ("-" if self.ffmpeg_src != "missing"
                  else "ffmpeg missing"))
        self.tree.item(str(r.path), values=(
            r.rel_path or r.path.name, r.track_name, r.action, sr,
            ps.display_notes(r)), tags=(self._row_tag(r),))

    def _update_detail(self) -> None:
        if not self.items:
            self.detail.config(text="")
            return
        ok = sum(1 for r in self.items if r.status == "ok")
        combined = sum(1 for r in self.items
                       if r.status == "combined")
        skipped = sum(1 for r in self.items
                      if r.status == "skipped")
        problems = sum(1 for r in self.items
                       if r.status == "problem")
        in_session = sum(1 for r in self.items if r.in_session)
        pairs = sum(1 for r in self.items
                    if r.pair_with and r.pair_side == "l"
                    and r.status == "ok")
        ff = ("ffmpeg: " + self.ffmpeg_src
              if self.ffmpeg_src != "missing"
              else "ffmpeg MISSING — channel checks skipped, "
                   "everything imports as-is")
        text = (f"{len(self.items)} file(s): {ok} to import "
                f"({pairs} L/R pair(s) combined), {combined} "
                f"combined into pairs, {skipped} skipped, "
                f"{problems} problem(s). {ff}. "
                f"Files convert to the session sample rate on "
                f"import (Pro Tools ConvertAudio).")
        overrides = sum(1 for r in self.items
                        if r.kind_override
                        or r.track_name != r.original_track_name)
        if overrides:
            text += (f" {overrides} row(s) edited "
                     f"(rename / kind override).")
        jobs_on = ps.jobs_summary(self._current_jobs())
        text += f" Post-import jobs: {jobs_on}."
        if in_session:
            text += (f" {in_session} track(s) already in the open "
                     f"session (orange) — check before re-importing.")
        self.detail.config(text=text)

    def _refresh_apply_state(self) -> None:
        problems = any(r.status == "problem" for r in self.items)
        any_importable = any(r.status == "ok" for r in self.items)
        state = (tk.NORMAL if self.items and not problems
                 and any_importable and not self._importing
                 else tk.DISABLED)
        self.apply_btn.config(state=state)
        self.undo_btn.config(
            state=tk.DISABLED if self._importing else tk.NORMAL)

    # -- problem resolution ---------------------------------------------------

    def _resolve_selected(self, new_status: str) -> None:
        selected = self.tree.selection()
        if not selected:
            messagebox.showinfo("Nothing selected",
                                "Select a problem row first.")
            return
        by_name = {str(r.path): r for r in self.items}
        changed = False
        for iid in selected:
            r = by_name.get(iid)
            if r is None or r.status != "problem":
                continue
            if new_status == "skipped":
                r.status = "skipped"
                r.action = "skipped"
                r.problem = None
                r.reason = "skipped by user"
            else:  # import as-is
                r.status = "ok"
                r.action = "import as-is"
                r.reason = (f"user chose import as-is "
                            f"({r.problem})")
                r.problem = None
                r.mono_channel = None
                if r.pair_with:
                    partner = next(
                        (x for x in self.items
                         if str(x.path) == r.pair_with), None)
                    for s in (r, partner):
                        if s is not None:
                            s.pair_with = None
                            s.pair_side = None
                            s.pair_base = None
                            s.side_channel = None
            self._refresh_row(r)
            changed = True
        if changed:
            self._update_detail()
            self._refresh_apply_state()

    def _on_skip_all_problems(self) -> None:
        resolve_all_problems(self.items)
        self._populate_tree()
        self._update_detail()
        self._refresh_apply_state()

    # -- per-file overrides: rename + kind (feature 15) ----------------------

    def _selected_item(self) -> ps.ImportItem | None:
        selected = self.tree.selection()
        if not selected:
            return None
        by_path = {str(r.path): r for r in self.items}
        return by_path.get(selected[0])

    def _after_edit(self) -> None:
        """After any rename/kind edit: re-run the name checks
        (duplicate flag + already-in-session, from the last check's
        track list) and refresh the preview + APPLY state. Edited
        names must pass the same checks as probed ones, before
        APPLY — never after."""
        ps.recheck_names(
            self.items,
            self._session_tracks if self._session_tracks else None)
        self._populate_tree()
        self._update_detail()
        self._refresh_apply_state()

    def _on_tree_double_click(self, event) -> None:
        row = self.tree.identify_row(event.y)
        if not row:
            return
        self.tree.selection_set(row)
        column = self.tree.identify_column(event.x)
        if column == "#2":  # Track column
            self._on_rename_selected()
        elif column == "#3":  # Action column
            self._on_kind_selected()

    def _on_rename_selected(self) -> None:
        item = self._selected_item()
        if item is None:
            messagebox.showinfo("Nothing selected",
                                "Select a preview row first.")
            return
        from tkinter import simpledialog
        new_name = simpledialog.askstring(
            "Rename track",
            f"New track name for {item.rel_path or item.path.name}:",
            initialvalue=item.track_name, parent=self.root)
        if new_name is None:
            return
        new_name = new_name.strip()
        if not new_name or new_name == item.track_name:
            return
        ps.apply_item_override(item, self.items, new_name=new_name)
        self._after_edit()

    def _on_kind_selected(self) -> None:
        item = self._selected_item()
        if item is None:
            messagebox.showinfo("Nothing selected",
                                "Select a preview row first.")
            return
        # Small chooser dialog (a Combobox, not free text — the
        # kind must be one of the four valid values).
        dialog = tk.Toplevel(self.root)
        dialog.title("Set kind")
        dialog.transient(self.root)
        dialog.grab_set()
        ttk.Label(dialog,
                  text=f"Kind for '{item.track_name}':").pack(
                      padx=12, pady=8)
        combo = ttk.Combobox(
            dialog, values=list(ps.VALID_KINDS), state="readonly",
            width=14)
        combo.set(item.kind_override or "stem")
        combo.pack(padx=12, pady=4)
        ttk.Label(dialog,
                  text="stem = probe's decision (auto)\n"
                       "mono = force one mono track\n"
                       "stereo = force stereo, as-is\n"
                       "reference = reference mix (name gets a "
                       "' ref' marker if it has none)",
                  justify=tk.LEFT, foreground="gray").pack(
                      padx=12, pady=4)
        result: dict[str, str | None] = {"kind": None}

        def _ok() -> None:
            result["kind"] = combo.get()
            dialog.destroy()

        ttk.Button(dialog, text="OK", command=_ok).pack(
            side=tk.LEFT, padx=12, pady=8)
        ttk.Button(dialog, text="Cancel",
                   command=dialog.destroy).pack(
                       side=tk.RIGHT, padx=12, pady=8)
        self.root.wait_window(dialog)
        if result["kind"] is None:
            return
        ps.apply_item_override(item, self.items,
                               kind=result["kind"], cfg=self.cfg)
        self._after_edit()

    def _current_jobs(self) -> dict[str, bool]:
        """Post-import job toggles as a jobs dict (feature 16)."""
        return {key: bool(var.get())
                for key, var in self.job_vars.items()}

    # -- already-in-session check (feature 7) ---------------------------------

    def _on_check_session(self) -> None:
        if not self.items:
            messagebox.showinfo("Nothing to check",
                                "Choose a stems folder first so there "
                                "is a preview to compare.")
            return
        self.progress_label.config(text="Checking open session…")
        self._start_task()
        threading.Thread(target=self._check_session_worker,
                         daemon=True).start()

    def _check_session_worker(self) -> None:
        try:
            session_name, tracks, err = ps.get_open_session_tracks()
            if err is not None:
                self._task_queue.put(("session_check_error", err))
                return
            flagged = ps.mark_already_in_session(self.items,
                                                 tracks or [])
            # Keep the track list so later rename/kind edits can
            # re-run the check without reconnecting (feature 15).
            self._task_queue.put(("session_check_done", session_name,
                                  flagged, list(tracks or [])))
        except BaseException:
            # BaseException (not just Exception): a worker thread
            # dying silently would leave the window stuck on
            # "Checking…" forever — always report back.
            self._task_queue.put(("session_check_error",
                                  traceback.format_exc()))

    # -- undo last import (feature 8) ------------------------------------------

    def _on_undo_last(self) -> None:
        found = ps.find_latest_report()
        if found is None:
            messagebox.showinfo("Nothing to undo",
                                "No import report found — nothing has "
                                "been imported yet.")
            return
        _path, report = found
        tracks = [e.get("track") for e in report.get("imported", [])
                  if e.get("track")]
        shown = tracks[:30]
        listing = "\n".join(f"  - {t}" for t in shown)
        if len(tracks) > 30:
            listing += f"\n  …and {len(tracks) - 30} more"
        confirm = messagebox.askokcancel(
            "Undo last import",
            f"Delete exactly these {len(tracks)} track(s) from the "
            f"currently open session?\n\n"
            f"Report session: {report.get('session', '?')}\n"
            f"Imported: {report.get('generated_at', '?')}\n\n"
            f"{listing}\n\n"
            "Only these tracks are deleted, and only if the open "
            "session matches the report's session.")
        if not confirm:
            return
        self.progress_label.config(text="Undoing last import…")
        self._start_task()
        threading.Thread(target=self._undo_worker, args=(report,),
                         daemon=True).start()

    def _undo_worker(self, report: dict) -> None:
        try:
            result = ps.undo_import_from_report(report)
            self._task_queue.put(("undo_done", result))
        except BaseException:
            self._task_queue.put(("undo_error", traceback.format_exc()))

    # -- background-task plumbing (feature 11) ---------------------------------

    def _start_task(self) -> None:
        """A background thread is starting: count it and make sure
        the poll loop is running to pick up its result."""
        self._active_tasks += 1
        if not self._polling:
            self._polling = True
            self.root.after(100, self._poll_tasks)

    def _poll_tasks(self) -> None:
        try:
            while True:
                msg = self._task_queue.get_nowait()
                self._handle_task_message(msg)
        except queue.Empty:
            pass
        if self._active_tasks > 0 or not self._task_queue.empty():
            self.root.after(100, self._poll_tasks)
        else:
            self._polling = False

    def _handle_task_message(self, msg: tuple) -> None:
        kind = msg[0]
        # Terminal messages end one background task; progress
        # messages do not.
        if kind in ("import_done", "import_error",
                    "session_check_done", "session_check_error",
                    "undo_done", "undo_error"):
            self._active_tasks = max(0, self._active_tasks - 1)
        if kind == "progress":
            _kind, phase, done, total, text = msg
            self.progress.config(maximum=max(total, 1), value=done)
            self.progress_label.config(text=f"{phase}: {text}")
        elif kind == "import_done":
            _kind, result = msg
            self._importing = False
            self._finish_import(result)
        elif kind == "import_error":
            _kind, text = msg
            self._importing = False
            self.progress.config(value=0)
            self.progress_label.config(text="")
            self._refresh_apply_state()
            messagebox.showerror("Import failed", text)
        elif kind == "session_check_done":
            _kind, session_name, flagged, tracks = msg
            self._session_tracks = tracks
            self.progress_label.config(text="")
            self._populate_tree()
            self._update_detail()
            if flagged:
                messagebox.showinfo(
                    "Session check",
                    f"{flagged} track(s) in the preview already "
                    f"exist in '{session_name}' (orange). They are "
                    f"warnings only — APPLY will still import them "
                    f"unless you skip them.")
            else:
                messagebox.showinfo(
                    "Session check",
                    f"No preview track already exists in "
                    f"'{session_name}'.")
        elif kind == "session_check_error":
            _kind, err = msg
            self.progress_label.config(text="")
            messagebox.showwarning("Session check unavailable", err)
        elif kind == "undo_done":
            _kind, result = msg
            self.progress_label.config(text="")
            self._show_undo_result(result)
        elif kind == "undo_error":
            _kind, text = msg
            self.progress_label.config(text="")
            messagebox.showerror("Undo failed", text)

    def _show_undo_result(self, result: dict) -> None:
        if result["error"]:
            messagebox.showerror("Undo refused", result["error"])
            return
        parts = []
        if result["deleted"]:
            parts.append(f"Deleted {len(result['deleted'])} track(s) "
                         f"from '{result['session']}':\n"
                         + "\n".join(f"  - {t}"
                                     for t in result["deleted"]))
        if result["missing"]:
            parts.append(f"{len(result['missing'])} already gone or "
                         f"could not be deleted:\n"
                         + "\n".join(f"  - {t}"
                                     for t in result["missing"]))
        if result["still_present"]:
            parts.append("WARNING — still in the session, delete by "
                         "hand:\n"
                         + "\n".join(f"  - {t}" for t in
                                     result["still_present"]))
        messagebox.showinfo("Undo complete",
                            "\n\n".join(parts) or "Nothing to delete.")

    # -- apply (feature 11: background thread + progress) ------------------------

    def _on_apply(self) -> None:
        if self.cfg is None or self.stems_dir is None:
            return
        if any(r.status == "problem" for r in self.items):
            messagebox.showwarning(
                "Problems remain",
                "Resolve the red problem rows first (Skip or "
                "Import as-is).")
            return
        count = sum(1 for r in self.items if r.status == "ok")
        new_session = None
        if self.new_session_var.get():
            session_name = ps.sanitize_session_name(
                self.session_name_entry.get().strip())
            if not session_name:
                messagebox.showwarning(
                    "Session name needed",
                    "Type a name for the new session first.")
                return
            location = self.location_entry.get().strip()
            if not location:
                messagebox.showwarning(
                    "Save location needed",
                    "Choose where the new session should be saved.")
                return
            template_name, template_group = \
                self._current_template()
            new_session = {
                "template_group": template_group,
                "template_name":
                    template_name or "JG Mix Template",
                "session_name": session_name,
                "location": location,
            }
            ps.update_settings(
                template_name=new_session["template_name"],
                template_group=new_session["template_group"],
                last_session_location=location)
            self.settings.update({
                "template_name": new_session["template_name"],
                "template_group": new_session["template_group"],
                "last_session_location": location})
            detail = (f"Create a new session '{session_name}' from "
                      f"template '{new_session['template_name']}'"
                      + (f" (group "
                         f"'{new_session['template_group']}')"
                         if new_session["template_group"] else "")
                      + f" in {location}, then import {count} "
                      f"file(s) into it? If Pro Tools is closed, "
                      f"the app opens it first (a cold launch can "
                      f"take a couple of minutes).")
        else:
            detail = (f"Import {count} file(s) into the open Pro "
                      f"Tools session?")
        jobs_on = ps.jobs_summary(self._current_jobs())
        if jobs_on != "none":
            detail += (f"\n\nPost-import jobs: {jobs_on}."
                       + (" Strip silence runs on the prepared "
                          "copies before import (never the "
                          "originals)." if self.job_vars[
                              "strip_silence"].get() else "")
                       + (" Batch fades runs on the new tracks "
                          "after import." if self.job_vars[
                              "batch_fades"].get() else ""))
        confirm = messagebox.askokcancel(
            "Import into Pro Tools",
            detail + "\n\nFiles are imported with Copy + "
            "ConvertAudio (session sample rate). Nothing else "
            "changes in the session — folder filing, routing and "
            "coloring are done by the SoundFlow script afterwards. "
            "The imported tracks will be left selected in Pro "
            "Tools, ready for the script.")
        if not confirm:
            return
        self._importing = True
        self._refresh_apply_state()
        self.progress.config(maximum=100, value=0)
        self.progress_label.config(text="Starting import…")
        items = list(self.items)
        cfg = self.cfg
        jobs = self._current_jobs()
        self._start_task()
        threading.Thread(
            target=self._import_worker,
            args=(items, cfg, new_session, jobs), daemon=True).start()

    def _import_worker(self, items, cfg, new_session, jobs=None) -> None:
        """Runs in a background thread: never touches widgets, only
        puts messages on the queue (progress callback -> queue)."""
        try:
            ffmpeg_cmd, _src = ps.resolve_ffmpeg(cfg.ffmpeg_path)

            def progress(phase, done, total, message):
                self._task_queue.put(("progress", phase, done, total,
                                      message))

            result = ps.execute(items, cfg, ffmpeg_cmd,
                                progress=progress,
                                new_session=new_session, jobs=jobs)
            self._task_queue.put(("import_done", result))
        except SystemExit as exc:
            # ps.execute exits (non-zero) on hard failures — surface
            # the message instead of a bare exit code. The details
            # are already printed to the terminal by prep_session.
            if exc.code in (0, None):
                self._task_queue.put(("import_done",
                                      {"imported": [], "failed": [],
                                       "report_path": None}))
            else:
                self._task_queue.put((
                    "import_error",
                    "The import did not complete — see the terminal "
                    "for details."))
        except Exception:
            self._task_queue.put(("import_error",
                                  traceback.format_exc()))

    def _finish_import(self, result: dict) -> None:
        imported = result.get("imported", [])
        failed = result.get("failed", [])
        selected = result.get("selected", [])
        self.progress.config(value=0)
        self.progress_label.config(text="")
        # The stems are copied into the session now — the extracted
        # zip (if any) is no longer needed.
        self._cleanup_zip_tmpdir()
        self._refresh_apply_state()
        select_note = (
            f" The {len(selected)} new track(s) are selected in Pro "
            f"Tools — one Stream Deck press runs the SoundFlow "
            f"script on them."
            if selected else
            " The new tracks could not be selected automatically — "
            "select them by hand before running the SoundFlow "
            "script (see the terminal for why).")
        if failed:
            messagebox.showwarning(
                "Import partially failed",
                f"{len(imported)} file(s) imported, {len(failed)} "
                f"failed:\n"
                + "\n".join(f"  - {r.track_name}: {msg}"
                            for r, msg in failed)
                + "\n\nThe imported files are in the session; check "
                  "the failed ones and re-run if needed."
                + select_note)
        else:
            messagebox.showinfo(
                "Import complete",
                f"Done — {len(imported)} file(s) imported. Run the "
                "SoundFlow script "
                "'Prep_Selected_Tracks__Classify_Move_Route_Color.js' "
                "on the imported tracks to file, route and color "
                "them."
                + select_note)
        self.items = []
        self._populate_tree()
        self._update_detail()
        self._refresh_apply_state()

    # -- close -------------------------------------------------------------------

    def _on_close(self) -> None:
        self._cleanup_zip_tmpdir()
        self.root.destroy()


def main() -> None:
    root = tk.Tk()
    PrepApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
