# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置（Windows / macOS / Linux 条件化）。

Windows 专属的联机内核与 VC 运行库、.ico 图标只在 Windows 构建时打入；
macOS / Linux 构建跳过这些条目，避免 Analysis 因缺文件报错。
"""
import sys

IS_WIN = sys.platform == "win32"

binaries = []
if IS_WIN:
    binaries = [
        ('mcl_launcher/assets/terracotta/terracotta.exe', 'assets/terracotta'),
        ('mcl_launcher/assets/terracotta/VCRUNTIME140.DLL', 'assets/terracotta'),
    ]

datas = [
    ('MCL.ico', 'bundle'),
    ('MCL_full.ico', 'bundle'),
]

a = Analysis(
    ['mcl_entry.py'],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=[],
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
    name='MCL',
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
    icon=['MCL.ico'] if IS_WIN else None,
)
