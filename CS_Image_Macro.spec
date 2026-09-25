# -*- mode: python ; coding: utf-8 -*-
#
# CS Image Macro - PyInstaller build spec.
#
# Produces a single, self-contained Windows .exe that bundles the Python
# interpreter, PySide6, OpenCV, NumPy and pure-python-adb, plus this app's
# own assets and .ui file. End users do NOT need Python, pip, or any of
# these libraries installed to run the resulting exe.
#
# Build (on Windows, inside the project root, with requirements +
# requirements-dev.txt installed):
#
#     pyinstaller CS_Image_Macro.spec
#
# Output: dist/CS_Image_Macro.exe
#
# NOTE: ADB itself (adb.exe / AdbWinApi.dll / AdbWinUsbApi.dll) is NOT
# bundled here - it is not part of this source tree (see tools/adb/README.txt)
# and the app already knows how to auto-detect ADB from a running emulator
# or PATH. If you want a fully offline copy that also ships ADB, drop the
# three files into tools/adb/ next to the built exe (dist/tools/adb/) -
# see README.md for details.

from PyInstaller.utils.hooks import collect_all, collect_submodules

datas = [
    ("assets", "assets"),
    ("image_macro/ui", "image_macro/ui"),
]
binaries = []
hiddenimports = ["cv2", "numpy"] + collect_submodules("ppadb")

# Pull in PySide6's Qt plugins (platforms/imageformats/etc.) so the exe
# doesn't need a system Qt install.
for pkg in ("PySide6",):
    pkg_datas, pkg_binaries, pkg_hidden = collect_all(pkg)
    datas += pkg_datas
    binaries += pkg_binaries
    hiddenimports += pkg_hidden

block_cipher = None

a = Analysis(
    ["main.py"],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    cipher=block_cipher,
)
pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="CS_Image_Macro",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,          # GUI app: no console window
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon="assets/cs_image_macro.ico",
)
