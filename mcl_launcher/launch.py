# -*- coding: utf-8 -*-
"""MCL 启动器 - 游戏进程启动与日志"""
import logging
import os
import subprocess
import sys

from . import paths

log = logging.getLogger("mcl.launch")


class LaunchError(Exception):
    pass


def run_game(cmd: list, cwd: str, on_line=None):
    """启动游戏进程，实时回调输出行，返回退出码。"""
    env = dict(os.environ)
    creation = 0
    if sys.platform == "win32":
        creation = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.Popen(
            cmd, cwd=cwd, env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace",
            bufsize=1, creationflags=creation,
        )
    except FileNotFoundError:
        raise LaunchError(f"无法启动 java：{cmd[0]} 不存在")
    except Exception as e:  # noqa: BLE001
        raise LaunchError(f"启动失败: {e}")

    with open(paths.log_path(), "a", encoding="utf-8") as lf:
        lf.write(f"\n===== MCL 启动 {cmd[0]} =====")
        for line in iter(proc.stdout.readline, ""):
            line = line.rstrip("\n")
            if on_line:
                on_line(line)
            lf.write("\n" + line)
        lf.flush()
    proc.stdout.close()
    proc.wait()
    return proc.returncode
