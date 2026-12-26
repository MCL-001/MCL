# -*- coding: utf-8 -*-
"""MCL 启动器 - 路径管理"""
import json
import os
import sys
from pathlib import Path

_APP_ROOT = None
_GAME_DIR = None


def set_game_dir(p) -> None:
    """玩家在设置里自定义游戏目录(.minecraft)后调用；p 为空则回到默认。"""
    global _GAME_DIR
    _GAME_DIR = Path(p).resolve() if p else None


def app_root() -> Path:
    """应用根目录：打包后为 exe 所在目录；源码运行时可用 MCL_ROOT 环境变量覆盖。"""
    global _APP_ROOT
    if _APP_ROOT is None:
        env = os.environ.get("MCL_ROOT")
        if env:
            _APP_ROOT = Path(env).resolve()
        elif getattr(sys, "frozen", False):
            _APP_ROOT = Path(sys.executable).resolve().parent
        else:
            # mcl_launcher/paths.py -> mcl_launcher -> 源码 -> 项目根
            _APP_ROOT = Path(__file__).resolve().parent.parent.parent
    return _APP_ROOT


def game_dir() -> Path:
    """游戏目录（默认 MCL 旁的 .minecraft；玩家可在设置里换成其他位置）。"""
    if _GAME_DIR is not None:
        return _GAME_DIR
    return app_root() / ".minecraft"


def root_dir() -> Path:
    """加载器安装根目录 = .minecraft（Fabric/Quilt/Forge/NeoForge 安装器会把
    versions/libraries 写进这个目录）"""
    return game_dir()


def mcl_dir() -> Path:
    return app_root() / "MCL"


def jdk_dir() -> Path:
    return mcl_dir() / "JDK"


def jdk_home(ver: int) -> Path:
    return jdk_dir() / f"JDK{ver}"


def versions_dir() -> Path:
    return game_dir() / "versions"


def libraries_dir() -> Path:
    return game_dir() / "libraries"


def assets_dir() -> Path:
    return game_dir() / "assets"


def natives_dir(vid: str) -> Path:
    """原生库解压目录：放在 MCL 目录下（不污染 .minecraft）。"""
    safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in vid)
    return mcl_dir() / "natives" / safe


def version_game_dir(vid: str) -> Path:
    """版本隔离目录：.minecraft\\versions\\<版本id>（存档等游戏数据放这里）"""
    safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in vid)
    return versions_dir() / safe


def ensure_version_subdirs(vid: str) -> Path:
    """只准备版本隔离目录本身，不预建空的 mods/saves/resourcepacks 等子文件夹。

    这些目录（mods / saves / resourcepacks / datapacks / shaderpacks / config / logs …）
    游戏或安装器真正用到时会自己创建，提前建一堆空目录只会在打开文件夹时碍眼；
    需要打开时（界面的「打开文件夹」、导出界面）会按需 mkdir。
    """
    d = version_game_dir(vid)
    d.mkdir(parents=True, exist_ok=True)
    return d


def config_path() -> Path:
    return mcl_dir() / "config.json"


def authlib_path() -> Path:
    return mcl_dir() / "authlib-injector.jar"


def manifest_cache_path() -> Path:
    return mcl_dir() / "cache" / "version_manifest.json"


def cache_dir() -> Path:
    """下载缓存目录（安装器等临时文件）"""
    return mcl_dir() / "cache"


def log_path() -> Path:
    return mcl_dir() / "logs" / "mcl.log"


def launcher_profiles_path() -> Path:
    """Mojang / Forge 安装器认的启动器档案文件（游戏目录根）。"""
    return game_dir() / "launcher_profiles.json"


def ensure_launcher_profile() -> Path:
    """确保 launcher_profiles.json 存在（MCL 自己不用，但安装器要）。

    Forge / NeoForge 官方安装器带 --installClient 时，会先检查目标目录里有没有
    这份档案；缺了就直接退出码 1，打印
    「There is no minecraft launcher profile in "...", you need to run the launcher first!」
    MCL 不依赖它，所以以前从没生成过 —— 玩家删过这个文件、或在干净目录里装加载器时
    就会撞上这个莫名其妙的报错。这里补一个最小合法文件；已经有的一律不动。
    """
    p = launcher_profiles_path()
    if not p.exists():
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps({
                "profiles": {},
                "settings": {
                    "enableSnapshots": False,
                    "enableAdvanced": False,
                    "keepLauncherOpen": False,
                    "showGameLog": False,
                    "showMenu": False,
                    "soundOn": False,
                },
                "version": 3,
            }, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            pass
    return p


def ensure_dirs() -> None:
    """创建启动器运行必需的基础目录，并在 .minecraft 里预建 versions / libraries / assets
    这几个原版标准目录。mods / saves / resourcepacks / datapacks / shaderpacks 一律不预建：
    游戏本体、加载器安装器、MCL 的模组安装都会在真正需要时自己建，空目录只会挡视线。"""
    game = game_dir()
    for p in [
        game,
        game / "versions",
        game / "libraries",
        game / "assets",
        mcl_dir(),
        jdk_dir(),
        mcl_dir() / "cache",
        mcl_dir() / "logs",
    ]:
        p.mkdir(parents=True, exist_ok=True)
    # Forge/NeoForge 官方安装器要求游戏目录里有 launcher_profiles.json，否则拒绝安装
    ensure_launcher_profile()
    prune_empty_content_dirs()


# 这些内容目录对启动器自身没有作用，旧版会在每次启动时预先建出来；
# 现在只清掉「完全空」的，里面有任何文件都原样不动。
_PRUNE_SUBS = ("mods", "saves", "resourcepacks", "datapacks", "shaderpacks",
               "config", "logs", "natives", "screenshots", "crash-reports",
               "server-resource-packs")


def prune_empty_content_dirs() -> None:
    """清掉历史遗留的空内容目录（.minecraft 根目录和各版本隔离目录里的）。

    只删完全空的目录，有任何文件就跳过；失败（被占用、无权限）也静默跳过。
    """
    roots = [game_dir()]
    try:
        vdir = versions_dir()
        if vdir.is_dir():
            roots.extend(p for p in vdir.iterdir() if p.is_dir())
    except OSError:
        pass
    for root in roots:
        for name in _PRUNE_SUBS:
            d = root / name
            try:
                if d.is_dir() and not any(d.iterdir()):
                    d.rmdir()
            except OSError:
                pass
