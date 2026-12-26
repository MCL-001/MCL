# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置（Windows / macOS / Linux 条件化）。

Windows 专属的联机内核与 VC 运行库、.ico 图标只在 Windows 构建时打入；
macOS / Linux 构建跳过这些条目，避免 Analysis 因缺文件报错。

upx=False：本机没有安装 UPX，upx=True 实际上一直被静默跳过；显式关掉，
避免以后装了 UPX 反而把运行时再压一层、拖慢每次启动的解包。
"""
import sys

IS_WIN = sys.platform == "win32"

binaries = []
if IS_WIN:
    binaries = [
        ('mcl_launcher/assets/terracotta/terracotta.exe', 'assets/terracotta'),
        ('mcl_launcher/assets/terracotta/VCRUNTIME140.DLL', 'assets/terracotta'),
        # 内置 UnRAR：玩家没装 WinRAR / 7-Zip 也能解 .rar 整合包（RAR4 + RAR5）
        ('mcl_launcher/assets/unrar/UnRAR.exe', 'assets/unrar'),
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
    hiddenimports=[
        # PyInstaller 内置 PIL hook 偶尔漏打包 Tkinter 绑定模块，
        # 缺了它冻结后的 exe 里 `from PIL import Image, ImageTk` 会失败，
        # 表现为主页头像空白、版本/模组图标全部不显示。显式声明强制打入。
        "PIL.Image",
        "PIL.ImageTk",
        "PIL.ImageDraw",
        "PIL.ImageColor",
    ],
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
    upx=False,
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
