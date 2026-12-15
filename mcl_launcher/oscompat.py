# -*- coding: utf-8 -*-
"""MCL 跨平台兼容层。

把 Windows 专属判断（系统名、架构、Java 可执行名、打开目录、物理内存、
隐藏子进程窗口）收拢到这里，其余模块只调这里的助手函数，不再直接写死
windows / x86_64 / java.exe / ctypes.windll。
"""
import ctypes
import os
import platform
import subprocess
import sys
from pathlib import Path

IS_WINDOWS = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"
IS_LINUX = sys.platform.startswith("linux")


def os_name() -> str:
    """Minecraft 规则与原生库用的系统名：windows / osx / linux。"""
    if IS_WINDOWS:
        return "windows"
    if IS_MAC:
        return "osx"
    return "linux"


def arch() -> str:
    """归一化架构：x86_64 / aarch64 / x86，其余原样返回。"""
    m = platform.machine().lower()
    if m in ("amd64", "x86_64", "x64"):
        return "x86_64"
    if m in ("arm64", "aarch64", "armv8l", "armv8b"):
        return "aarch64"
    if m in ("i386", "i686", "x86", "i86pc"):
        return "x86"
    return m


OS_NAME = os_name()
ARCH = arch()


def java_exe(name: str = "java") -> str:
    """Java 可执行文件名：Windows 带 .exe，类 Unix 不带。"""
    return name + (".exe" if IS_WINDOWS else "")


def hidden_kwargs() -> dict:
    """子进程参数：Windows 下隐藏控制台窗口；其它平台返回空 dict。"""
    kw: dict = {}
    if IS_WINDOWS:
        kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        try:
            si = subprocess.STARTUPINFO()
            si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            si.wShowWindow = 0  # SW_HIDE
            kw["startupinfo"] = si
        except Exception:  # noqa: BLE001
            pass
    return kw


def open_path(p) -> bool:
    """用系统默认程序打开文件 / 文件夹 / URL。"""
    p = str(p)
    try:
        if IS_WINDOWS:
            os.startfile(p)  # type: ignore[attr-defined]
        elif IS_MAC:
            subprocess.Popen(["open", p], **hidden_kwargs())
        else:
            subprocess.Popen(["xdg-open", p], **hidden_kwargs())
        return True
    except Exception:  # noqa: BLE001
        return False


def reveal(path) -> bool:
    """在文件管理器中选中文件；做不到时退回打开所在目录。"""
    p = Path(path)
    try:
        if p.is_file():
            if IS_WINDOWS:
                subprocess.Popen(["explorer", "/select,", str(p)], **hidden_kwargs())
                return True
            if IS_MAC:
                subprocess.Popen(["open", "-R", str(p)], **hidden_kwargs())
                return True
            open_path(p.parent)
            return True
        if p.is_dir():
            return open_path(p)
    except Exception:  # noqa: BLE001
        pass
    return False


def physical_memory_mb() -> int:
    """整机物理内存（MB）；读不到时回退 8192。"""
    try:
        if IS_WINDOWS:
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
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):  # type: ignore[attr-defined]
                return int(m.ullTotalPhys // (1024 * 1024))
        elif IS_LINUX:
            pages = os.sysconf("SC_PHYS_PAGES")
            page = os.sysconf("SC_PAGE_SIZE")
            return int(pages * page // (1024 * 1024))
        elif IS_MAC:
            r = subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True,
                               text=True, **hidden_kwargs())
            return int(r.stdout.strip()) // (1024 * 1024)
    except Exception:  # noqa: BLE001
        pass
    return 8192


def adoptium_os() -> str:
    """Adoptium API 用的系统标识：windows / mac / linux。"""
    if IS_WINDOWS:
        return "windows"
    if IS_MAC:
        return "mac"
    return "linux"


def adoptium_arch() -> str:
    """Adoptium API 用的架构标识：x64 / aarch64。"""
    return "aarch64" if ARCH == "aarch64" else "x64"
