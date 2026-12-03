#!/usr/bin/env python3
"""
prep_gui.py — minimal GUI for the Pro Tools stem importer.

What it does, and only this:
  1. Pick a stems folder.
  2. Show a preview table: file, track name, action (import stereo /
     import mono / L/R pair -> 1 stereo / dual-mono -> mono), sample
     rate, and notes. Problems (silent files, unreadable files, pair
     sides with different content on both channels) are flagged in
     red and must be resolved (Skip / Import as-is) before APPLY.
  3. APPLY imports the confirmed files into the open Pro Tools
     session (Copy + ConvertAudio, session rate) — nothing imports
     before APPLY.

It does NOT classify, route, color, or move tracks — the SoundFlow
script owns folder filing, routing, and coloring. No audio
classification of any kind (no spectral analysis, no librosa).

Structure (for headless testing): the pure preview pipeline lives in
prep_session.py (scan_stems -> analyze_items -> print_plan), and the
GUI's preview_results() reuses the same functions — the preview you
see in the GUI is exactly the preview the CLI shows. The GUI adds
only the window, the buttons, and problem resolution.

USAGE
  python3 prep_gui.py
  * Choose the stems folder -> preview appears.
  * Resolve any red problem rows (Skip / Import as-is).
  * Click "APPLY — import into Pro Tools" to run the import.
"""

from __future__ import annotations

import sys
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

    # -- UI ---------------------------------------------------------------

    def _build_ui(self) -> None:
        pad = {"padx": 6, "pady": 4}
        main = ttk.Frame(self.root)
        main.pack(fill=tk.BOTH, expand=True, padx=8, pady=8)

        top = ttk.Frame(main)
        top.pack(fill=tk.X, **pad)
        ttk.Button(top, text="Choose stems folder…",
                   command=self._on_choose_folder).pack(side=tk.LEFT)
        self.folder_label = ttk.Label(top, text="No folder selected",
                                      foreground="gray")
        self.folder_label.pack(side=tk.LEFT, padx=8)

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

        bottom = ttk.Frame(main)
        bottom.pack(fill=tk.X, **pad)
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

    # -- preview ------------------------------------------------------------

    def _on_choose_folder(self) -> None:
        folder = filedialog.askdirectory(
            title="Choose stems folder")
        if not folder:
            return
        self.stems_dir = Path(folder)
        self.folder_label.config(text=folder)
        self._refresh_preview()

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

    def _populate_tree(self) -> None:
        for row in self.tree.get_children():
            self.tree.delete(row)
        for r in self.items:
            tag = ("problem" if r.status == "problem"
                   else "skipped" if r.status == "skipped" else "")
            sr = (f"{r.sample_rate // 1000}k" if r.sample_rate
                  else ("-" if self.ffmpeg_src != "missing"
                      else "ffmpeg missing"))
            self.tree.insert("", tk.END, iid=str(r.path), values=(
                r.rel_path or r.path.name, r.track_name, r.action,
                sr, r.reason), tags=(tag,))

    def _refresh_row(self, r: ps.ImportItem) -> None:
        tag = ("problem" if r.status == "problem"
               else "skipped" if r.status == "skipped" else "")
        sr = (f"{r.sample_rate // 1000}k" if r.sample_rate
              else ("-" if self.ffmpeg_src != "missing"
                  else "ffmpeg missing"))
        self.tree.item(str(r.path), values=(
            r.rel_path or r.path.name, r.track_name, r.action, sr,
            r.reason), tags=(tag,))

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
        pairs = sum(1 for r in self.items
                    if r.pair_with and r.pair_side == "l"
                    and r.status == "ok")
        ff = ("ffmpeg: " + self.ffmpeg_src
              if self.ffmpeg_src != "missing"
              else "ffmpeg MISSING — channel checks skipped, "
                   "everything imports as-is")
        self.detail.config(
            text=(f"{len(self.items)} file(s): {ok} to import "
                  f"({pairs} L/R pair(s) combined), {combined} "
                  f"combined into pairs, {skipped} skipped, "
                  f"{problems} problem(s). {ff}. "
                  f"Files convert to the session sample rate on "
                  f"import (Pro Tools ConvertAudio)."))

    def _refresh_apply_state(self) -> None:
        problems = any(r.status == "problem" for r in self.items)
        any_importable = any(r.status == "ok" for r in self.items)
        state = (tk.NORMAL if self.items and not problems
                 and any_importable else tk.DISABLED)
        self.apply_btn.config(state=state)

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

    # -- apply ------------------------------------------------------------------

    def _on_apply(self) -> None:
        if self.cfg is None or self.stems_dir is None:
            return
        if any(r.status == "problem" for r in self.items):
            messagebox.showwarning(
                "Problems remain",
                "Resolve the red problem rows first (Skip or "
                "Import as-is).")
            return
        confirm = messagebox.askokcancel(
            "Import into Pro Tools",
            f"Import {sum(1 for r in self.items if r.status == 'ok')} "
            f"file(s) into the open Pro Tools session?\n\n"
            "Files are imported with Copy + ConvertAudio (session "
            "sample rate). Nothing else changes in the session — "
            "folder filing, routing and coloring are done by the "
            "SoundFlow script afterwards.")
        if not confirm:
            return
        try:
            ffmpeg_cmd, _src = ps.resolve_ffmpeg(
                self.cfg.ffmpeg_path)
            ps.execute(self.items, self.cfg, ffmpeg_cmd)
        except SystemExit as exc:
            if exc.code not in (0, None):
                messagebox.showerror(
                    "Import failed",
                    "The import did not complete — see the terminal "
                    "for details.")
            return
        except Exception:
            messagebox.showerror("Import failed",
                                 traceback.format_exc())
            return
        messagebox.showinfo(
            "Import complete",
            "Done. Run the SoundFlow script "
            "'Prep_Selected_Tracks__Classify_Move_Route_Color.js' "
            "on the imported tracks to file, route and color them.")
        self.items = []
        self._populate_tree()
        self._update_detail()
        self._refresh_apply_state()


def main() -> None:
    root = tk.Tk()
    PrepApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
