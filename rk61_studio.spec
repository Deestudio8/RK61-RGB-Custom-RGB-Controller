# -*- mode: python ; coding: utf-8 -*-
import sys

hidden_imports = ['hid', 'soundcard', 'mss'] if sys.platform.startswith('win') else []

a = Analysis(
    ['rk61_app.py'],
    pathex=[],
    binaries=[],
    datas=[('rk61_screen_helper.py', '.'), ('rk61_hid.py', '.')],
    hiddenimports=hidden_imports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='RK61-RGB-Studio',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
