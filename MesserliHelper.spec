# -*- mode: python ; coding: utf-8 -*-

import os
import sys
from pathlib import Path


project_root = Path(SPECPATH).resolve()
sys.path.insert(0, str(project_root))

from app.metadata import APP_EXECUTABLE_NAME
import PySide6
from PyInstaller.utils.hooks import collect_submodules
from PyInstaller.utils.hooks.tcl_tk import tcltk_info

onefile = os.environ.get("PYINSTALLER_ONEFILE", "0") == "1"
app_name = APP_EXECUTABLE_NAME
version_file = project_root / "packaging" / "windows" / "version_info.txt"
icon_file = project_root / "packaging" / "windows" / "app.ico"
splash_image_file = project_root / "packaging" / "windows" / "app-preview.png"
pyside_dir = Path(PySide6.__file__).resolve().parent
qt_runtime_binaries = [
    (str(pyside_dir / name), ".")
    for name in (
        "CONCRT140.dll",
        "MSVCP140.dll",
        "MSVCP140_1.dll",
        "MSVCP140_2.dll",
        "MSVCP140_CODECVT_IDS.dll",
        "VCRUNTIME140.dll",
        "VCRUNTIME140_1.dll",
    )
    if (pyside_dir / name).exists()
]

exe_options = {
    "name": app_name,
    "debug": False,
    "bootloader_ignore_signals": False,
    "strip": False,
    "upx": True,
    "upx_exclude": [],
    "runtime_tmpdir": None,
    "console": False,
    "disable_windowed_traceback": False,
    "argv_emulation": False,
    "target_arch": None,
    "codesign_identity": None,
    "entitlements_file": None,
}

if version_file.exists():
    exe_options["version"] = str(version_file)

if icon_file.exists():
    exe_options["icon"] = str(icon_file)

a = Analysis(
    [str(project_root / "app" / "main.py")],
    pathex=[str(project_root)],
    binaries=qt_runtime_binaries,
    datas=[
        (str(project_root / "examples" / "project_templates.json"), "examples"),
        (str(project_root / "packaging" / "windows" / "app.ico"), "packaging/windows"),
        *[
            (str(path), "app/ui/assets")
            for path in (project_root / "app" / "ui" / "assets").glob("*")
            if path.is_file()
        ],
    ],
    hiddenimports=[
        "keyring.backends.Windows",
        "keyring.backends.fail",
        *collect_submodules("win32ctypes"),
        # Wird in app/main.py dynamisch geladen und deshalb sonst nicht erkannt.
        # Ohne dieses Modul bleibt der Ladebildschirm (App-Symbol) stehen.
        "pyi_splash",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
# The bundled development Python can expose Windows SDK API-set forwarders.
# Shipping those beside the executable shadows the operating system's own API
# sets and prevents current Qt DLLs from loading. They are system components,
# not application dependencies.
a.binaries = [
    entry
    for entry in a.binaries
    if not Path(entry[0]).name.lower().startswith("api-ms-win-")
    and Path(entry[0]).name.lower() != "ucrtbase.dll"
    and not Path(entry[0]).name.lower().startswith("icu")
]
pyz = PYZ(a.pure)

splash = None
if splash_image_file.exists() and tcltk_info.available:
    splash = Splash(
        str(splash_image_file),
        binaries=a.binaries,
        datas=a.datas,
        text_pos=None,
        text_size=12,
        minify_script=True,
        always_on_top=True,
    )

if onefile:
    exe = EXE(
        pyz,
        a.scripts,
        a.binaries,
        a.datas,
        *([splash, splash.binaries] if splash is not None else []),
        [],
        **exe_options,
    )
else:
    exe = EXE(
        pyz,
        a.scripts,
        *([splash] if splash is not None else []),
        [],
        exclude_binaries=True,
        **exe_options,
    )
    coll = COLLECT(
        exe,
        a.binaries,
        a.datas,
        *([splash.binaries] if splash is not None else []),
        strip=False,
        upx=True,
        upx_exclude=[],
        name=app_name,
    )
