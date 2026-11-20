# -*- coding: utf-8 -*-
"""MCL 启动器 - Java/JDK 管理"""
import ctypes
import logging
import re
from pathlib import Path

from . import net, paths

log = logging.getLogger("mcl.java")

# 支持的 JDK 主版本(按游戏所需)
SUPPORTED_JDK = [8, 17, 21, 25]

TUNA_ADOPTIUM = "https://mirrors.tuna.tsinghua.edu.cn/Adoptium/{ver}/jdk/x64/windows/"
ADOPTIUM_API = "https://api.adoptium.net/v3/binary/latest/{ver}/ga/windows/x64/jdk/hotspot/normal/eclipse"


def is_installed(ver: int) -> bool:
    return find_java(ver) is not None


def find_java(ver: int):
    """在 MCL/JDK/JDK<ver> 下找 java.exe。"""
    root = paths.jdk_home(ver)
    if not root.exists():
        return None
    try:
        for p in root.rglob("java.exe"):
            return str(p)
    except OSError:
        pass
    return None


def list_jdk_zips(ver: int, timeout: float = 25):
    """从清华 TUNA Adoptium 镜像列出该版本的 Windows x64 JDK zip。"""
    url = TUNA_ADOPTIUM.format(ver=ver)
    html = net.get_bytes(url, timeout=timeout).decode("utf-8", "ignore")
    pat = re.compile(r'href="(OpenJDK\d+U-jdk_x64_windows_hotspot_[^"]+\.zip)"', re.I)
    zips = pat.findall(html)
    if not zips:
        pat2 = re.compile(r'href="([^"]+jdk_x64_windows_hotspot[^"]+\.zip)"', re.I)
        zips = pat2.findall(html)
    return zips


def pick_latest_zip(zips):
    def key(z):
        m = re.search(r"(\d+u\d+[a-z]?\d*)", z, re.I)
        if not m:
            return (0, 0, 0, 0)
        s = m.group(1).lower()
        parts = re.findall(r"\d+|[a-z]+", s)
        nums = [int(x) for x in parts if x.isdigit()]
        return tuple(nums)
    if not zips:
        return None
    return max(zips, key=key)


def validate_zip(path: Path) -> bool:
    """校验 zip 完整性（逐文件 CRC 检查）。"""
    import zipfile

    try:
        if not zipfile.is_zipfile(path):
            return False
        with zipfile.ZipFile(path) as z:
            return z.testzip() is None
    except Exception:  # noqa: BLE001
        return False


def download_jdk(ver: int, progress=None) -> Path:
    """下载并解压指定 JDK 到 MCL/JDK/JDK<ver>。返回 java.exe 路径。"""
    existing = find_java(ver)
    if existing:
        return Path(existing)

    dest_home = paths.jdk_home(ver)
    dest_home.mkdir(parents=True, exist_ok=True)
    zip_path = paths.jdk_dir() / f"_tmp_jdk{ver}.zip"
    part_path = zip_path.with_suffix(zip_path.suffix + ".part")

    zips = list_jdk_zips(ver)
    if zips:
        name = pick_latest_zip(zips)
        url = TUNA_ADOPTIUM.format(ver=ver) + name
    else:
        url = ADOPTIUM_API.format(ver=ver)

    def cb(done, total):
        if progress:
            progress(f"正在下载 JDK{ver}", done, total)

    # 损坏/残留的临时文件先清掉，再下载并校验；最多重试一次
    for attempt in range(2):
        for stale in (zip_path, part_path):
            try:
                stale.unlink()
            except OSError:
                pass
        log.info("下载 JDK%s: %s", ver, url)
        try:
            net.download(url, zip_path, progress=cb, resume=False)
        except Exception as e:  # noqa: BLE001
            log.exception("JDK%s 下载失败", ver)
            raise RuntimeError(f"JDK{ver} 下载失败: {e}") from e
        if validate_zip(zip_path):
            break
        log.warning("JDK%s zip 校验失败，尝试重新下载", ver)
        if attempt == 1:
            raise RuntimeError(f"JDK{ver} 压缩包两次下载均校验失败")

    try:
        if progress:
            progress(f"正在解压 JDK{ver}…（文件较多，请稍候）", None, None)
        net.extract_zip(zip_path, dest_home, strip_top=True)
    except Exception as e:  # noqa: BLE001
        log.exception("JDK%s 解压失败", ver)
        raise RuntimeError(f"JDK{ver} 解压失败: {e}") from e
    try:
        zip_path.unlink()
    except OSError:
        pass

    exe = find_java(ver)
    if not exe:
        raise RuntimeError(f"JDK{ver} 解压后未找到 java.exe")
    return Path(exe)


def total_ram_mb() -> int:
    try:
        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]
        m = MEMORYSTATUSEX()
        m.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
            return int(m.ullTotalPhys // (1024 * 1024))
    except Exception:  # noqa: BLE001
        pass
    return 8192


def auto_memory_mb(total_mb: int = None) -> int:
    """自动分配内存：总内存-4GB 余量，取 2~12GB。"""
    total = total_mb or total_ram_mb()
    mem = max(2048, min(total - 4096, 12288))
    return (mem // 256) * 256
