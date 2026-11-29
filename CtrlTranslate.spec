# -*- mode: python ; coding: utf-8 -*-
# onedir distribution: dist/CtrlTranslate/CtrlTranslate.exe
import re as _re
from pathlib import Path

from PyInstaller.building.build_main import Analysis
from PyInstaller.building.api import COLLECT, EXE, PYZ
from PyInstaller.utils.hooks import collect_submodules
from PyInstaller.utils.win32 import versioninfo as _vi

hiddenimports = ['comtypes.stream'] + collect_submodules('edge_tts')

# Read the same version used by the release workflow without importing app code.
with open('app/__init__.py', encoding='utf-8') as _f:
    _m = _re.search(r"__version__\s*=\s*['\"]([^'\"]+)['\"]", _f.read())
assert _m, "app/__init__.py 中未找到 __version__"
APP_VERSION = _m.group(1)

# FixedFileInfo 要求 4 段整型版本（Windows 惯例不足补 .0，如 1.6.1 → 1.6.1.0）
_v = [int(x) for x in (APP_VERSION.split('.') + ['0'] * 4)[:4]]

version_info = _vi.VSVersionInfo(
    ffi=_vi.FixedFileInfo(
        filevers=tuple(_v), prodvers=tuple(_v),
        mask=0x3f, flags=0x0, OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0),
    ),
    kids=[
        _vi.StringFileInfo([
            _vi.StringTable('040904B0', [
                _vi.StringStruct('CompanyName', 'techdou'),
                _vi.StringStruct('FileDescription', 'CtrlTranslate - 划词与截图翻译'),
                _vi.StringStruct('FileVersion', '.'.join(str(x) for x in _v)),
                _vi.StringStruct('InternalName', 'CtrlTranslate'),
                _vi.StringStruct('LegalCopyright', 'Copyright (c) 2026 techdou (MIT License)'),
                _vi.StringStruct('OriginalFilename', 'CtrlTranslate.exe'),
                _vi.StringStruct('ProductName', 'CtrlTranslate'),
                _vi.StringStruct('ProductVersion', APP_VERSION),
            ])
        ]),
        _vi.VarFileInfo([_vi.VarStruct('Translation', [1033, 1200])]),
    ],
)


a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=[],
    datas=[('assets/icon.png', 'assets'), ('assets/lucide-LICENSE.txt', 'assets')],
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['PyQt5', 'tkinter', 'PySide6.QtWebEngineCore', 'PySide6.QtWebEngineWidgets'],
    noarchive=False,
    optimize=0,
)
# Qt links to the Windows ICU exports. PyInstaller may find a different ICU
# build on PATH (for example in Anaconda), which makes QtCore fail to import.
a.binaries = [
    item for item in a.binaries
    if Path(item[0]).name.lower() not in {'icu.dll', 'icuuc.dll', 'icuin.dll'}
    and not _re.fullmatch(r'icudt\d+\.dll', Path(item[0]).name.lower())
]
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='CtrlTranslate',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon='assets/icon.ico',
    version=version_info,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='CtrlTranslate',
)
