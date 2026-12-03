"""py2app build for the Pro Tools session-prep GUI.

Run on the Mac (it cannot be built on another platform):
    ./build_app.sh
which runs:  python setup.py py2app

Output: dist/ProToolsSessionPrep.app — double-click to run.

Bundled: prep_gui.py + prep_session.py (imported by the GUI) with
py-ptsl and PyYAML from the venv. config.yaml / aliases.yaml are
included as data files; on first launch inside the .app the GUI copies
them to ~/Library/Application Support/ProToolsSessionPrep so they stay
writable (see prep_gui.resolve_data_dir).

ffmpeg IS bundled now: the `imageio-ffmpeg` package ships a static
ffmpeg binary inside its wheel, and py2app copies the whole package
(including the binary) into the .app. prep_session.resolve_ffmpeg()
prefers a system ffmpeg on PATH when one exists and falls back to
that bundled binary otherwise — no separate ffmpeg install needed.
"""

from setuptools import setup

APP = ["prep_gui.py"]
DATA_FILES = [("", ["config.yaml", "aliases.yaml"])]
OPTIONS = {
    # py-ptsl is imported lazily inside functions, so list it explicitly
    # — static analysis alone might miss it. imageio_ffmpeg is also
    # imported lazily (inside resolve_ffmpeg) and ships the ffmpeg
    # binary as package data, so it must be listed as a package for
    # py2app to copy the whole thing (binary included) into the .app.
    # numpy is the same story for the spectral analyzer (analyze_stems
    # imports it at module level), and analyze_stems itself is listed
    # explicitly so the .app always bundles it even though
    # prep_session.py imports it at top level.
    "packages": ["yaml", "ptsl", "imageio_ffmpeg", "numpy"],
    "includes": ["ptsl.PTSL_pb2", "analyze_stems"],
    "plist": {
        # NB: py2app names the bundle from CFBundleName, so keep this
        # free of spaces — the workflow's .dmg step and the README
        # both expect dist/ProToolsSessionPrep.app. (With spaces here
        # the first CI build failed: the .app was built as
        # "Pro Tools Session Prep.app" and hdiutil couldn't find it.)
        "CFBundleName": "ProToolsSessionPrep",
        "CFBundleShortVersionString": "1.0.0",
        "CFBundleIdentifier": "com.mixedgoode.protoolssessionprep",
        "NSHighResolutionCapable": True,
    },
}

setup(
    name="ProToolsSessionPrep",
    app=APP,
    data_files=DATA_FILES,
    options={"py2app": OPTIONS},
    setup_requires=["py2app"],
)
