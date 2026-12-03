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

ffmpeg is NOT bundled — it is an external binary the GUI calls for
L/R stereo pairs. Install it on the Mac with: brew install ffmpeg.
"""

from setuptools import setup

APP = ["prep_gui.py"]
DATA_FILES = [("", ["config.yaml", "aliases.yaml"])]
OPTIONS = {
    # py-ptsl is imported lazily inside functions, so list it explicitly
    # — static analysis alone might miss it.
    "packages": ["yaml", "ptsl"],
    "includes": ["ptsl.PTSL_pb2"],
    "plist": {
        "CFBundleName": "Pro Tools Session Prep",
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
