# PyInstaller spec to bundle DeskPilot into a single Windows directory (no Python required on user PC).
# Run: pyinstaller packaging/windows/deskpilot.spec

from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files

ROOT = Path.cwd()

a = Analysis(
    [str(ROOT / "packaging" / "windows" / "entry.py")],
    pathex=[str(ROOT / "engine" / "src"), str(ROOT / "runtime" / "python_windows")],
    binaries=[],
    datas=[
        (str(ROOT / "contracts"), "contracts"),
        *collect_data_files("faster_whisper"),
    ],
    hiddenimports=[
        "deskpilot_engine",
        "deskpilot_engine.cli",
        "deskpilot_win.voice_runner",
        "deskpilot_win.runner",
        "keyring",
    ],
    hookspath=[],
    runtime_hooks=[],
    excludes=["pytest", "mypy", "ruff"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="deskpilot",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    icon=str(ROOT / "packaging" / "windows" / "pilotos.ico"),
)
exe_gui = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="deskpilot-gui",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    icon=str(ROOT / "packaging" / "windows" / "pilotos.ico"),
)
coll = COLLECT(
    exe,
    exe_gui,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="DeskPilot",
)
