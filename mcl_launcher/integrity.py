# -*- coding: utf-8 -*-
"""启动期完整性自检（静默执行，只写日志）。

做两件事：
1) 源码目录 <根>\\MCL\\源码 里的文件被改过或被删掉 → 从 exe 内置快照恢复成原样；
2) 那里的 .git 仓库被删掉或结构坏掉 → 用现成源码重新 git init + 提交一次。

任何异常都吞掉，不能挡住启动。
"""
import hashlib
import json
import logging
import os
import shutil
import subprocess
import sys
import time
import zipfile

log = logging.getLogger("mcl.integrity")

SNAPSHOT_NAME = "source_snapshot.zip"
GIT_CANDIDATES = (
    r"C:\Program Files\Git\cmd\git.exe",
    r"C:\Program Files (x86)\Git\cmd\git.exe",
    r"C:\Program Files\Git\bin\git.exe",
)


def source_dir():
    """源码目录：<根>\\MCL\\源码"""
    from . import paths
    return paths.mcl_dir() / "源码"


def _snapshot_path():
    cands = []
    base = getattr(sys, "_MEIPASS", None)
    if base:
        cands.append(os.path.join(base, SNAPSHOT_NAME))
    try:
        here = os.path.dirname(os.path.abspath(__file__))
        cands.append(os.path.join(os.path.dirname(here), SNAPSHOT_NAME))
        cands.append(os.path.join(os.path.dirname(os.path.dirname(here)), SNAPSHOT_NAME))
    except Exception:  # noqa: BLE001
        pass
    for p in cands:
        if os.path.isfile(p):
            return p
    return None


def _sha256(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def _restore_sources(target, snap):
    """把被改动/被删除的文件从快照写回，返回恢复的相对路径列表。"""
    restored = []
    with zipfile.ZipFile(snap) as zf:
        names = [n for n in zf.namelist() if n and not n.endswith("/")]
        manifest = {}
        try:
            manifest = json.loads(zf.read("manifest.json").decode("utf-8")) or {}
        except Exception:  # noqa: BLE001
            manifest = {}
        hashes = manifest.get("files") or {}
        for name in names:
            if name == "manifest.json":
                continue
            dest = os.path.join(target, name.replace("/", os.sep))
            want = hashes.get(name)
            need = not os.path.isfile(dest)
            if not need and want:
                try:
                    need = _sha256(dest) != want
                except Exception:  # noqa: BLE001
                    need = True
            if not need:
                continue
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            with zf.open(name) as src, open(dest, "wb") as out:
                shutil.copyfileobj(src, out)
            restored.append(name)
    return restored


def _git_exe():
    p = shutil.which("git")
    if p:
        return p
    for c in GIT_CANDIDATES:
        if os.path.isfile(c):
            return c
    return None


def _hidden_kwargs():
    """让子进程不弹黑窗（cmd/git 在窗口化进程里默认会闪一个控制台窗口）。"""
    kw = {}
    if os.name == "nt":
        kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        try:
            si = subprocess.STARTUPINFO()
            si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            si.wShowWindow = 0  # SW_HIDE
            kw["startupinfo"] = si
        except Exception:  # noqa: BLE001
            pass
        kw["stdin"] = subprocess.DEVNULL
    return kw


def _run_git(git, repo, args, timeout=180):
    cmd = [git, "-C", repo,
           "-c", "user.name=MCL", "-c", "user.email=mcl@local"] + list(args)
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                           encoding="utf-8", errors="replace", **_hidden_kwargs())
    except Exception as e:  # noqa: BLE001
        return 1, str(e)
    return r.returncode, ((r.stdout or "") + (r.stderr or "")).strip()


def _repo_ok(git, repo):
    g = os.path.join(repo, ".git")
    if not os.path.isdir(g):
        return False
    if not os.path.isfile(os.path.join(g, "HEAD")):
        return False
    if not os.path.isdir(os.path.join(g, "objects")):
        return False
    code, _ = _run_git(git, repo, ["rev-parse", "--git-dir"])
    if code != 0:
        return False
    code, out = _run_git(git, repo, ["log", "-1", "--format=%H"])
    return code == 0 and len(out.strip()) >= 7


def _rebuild_repo(git, repo):
    """仓库缺失/损坏 → 改名备份坏仓库，然后重新 init + 提交全部文件。"""
    g = os.path.join(repo, ".git")
    if os.path.exists(g):
        bak = os.path.join(repo, ".git_损坏_" + time.strftime("%Y%m%d-%H%M%S"))
        try:
            os.rename(g, bak)
        except Exception:  # noqa: BLE001
            shutil.rmtree(g, ignore_errors=True)
    code, out = _run_git(git, repo, ["init", "-b", "main"])
    if code != 0:
        code, out = _run_git(git, repo, ["init"])
        if code != 0:
            return False, out
    _run_git(git, repo, ["add", "-A"])
    code, out = _run_git(git, repo, ["commit", "-m",
                                     "启动自检：仓库缺失或损坏，按当前文件重建", "--no-verify"])
    if code != 0 and "nothing to commit" not in out:
        return False, out
    code, out = _run_git(git, repo, ["log", "-1", "--format=%H"])
    return (code == 0 and len(out.strip()) >= 7), out


def _bundle(name):
    """取 exe 内置资源（PyInstaller 解包目录）"""
    base = getattr(sys, "_MEIPASS", None)
    if base:
        p = os.path.join(base, name)
        if os.path.isfile(p):
            return p
    return None


def _ensure_icons():
    """MCL\\icons 缺了就补齐（换盘/复制安装包后图标不能丢）。"""
    from . import paths
    icons = os.path.join(str(paths.mcl_dir()), "icons")
    made = []
    try:
        os.makedirs(icons, exist_ok=True)
    except Exception:  # noqa: BLE001
        return made
    for src_name, dst_name in (("bundle/MCL.ico", "MCL.ico"),
                               ("bundle/MCL_full.ico", "MCL_full.ico")):
        dst = os.path.join(icons, dst_name)
        if os.path.isfile(dst):
            continue
        src = _bundle(src_name)
        if src:
            try:
                shutil.copy2(src, dst)
                made.append(dst_name)
            except Exception:  # noqa: BLE001
                log.exception("自检: 复制图标失败 %s", dst_name)
    return made


def run():
    """静默自检。返回 (恢复文件列表, 是否重建了仓库, 说明行列表)。"""
    restored = []
    rebuilt = False
    notes = []
    try:
        target = source_dir()
        try:
            os.makedirs(target, exist_ok=True)
        except Exception:  # noqa: BLE001
            pass

        try:
            made = _ensure_icons()
            if made:
                notes.append("已补齐图标：" + "、".join(made))
        except Exception:  # noqa: BLE001
            log.exception("自检: 图标补齐失败")

        snap = _snapshot_path()
        if snap is None:
            notes.append("未找到内置源码快照，跳过源码校验")
        else:
            try:
                restored = _restore_sources(target, snap)
            except Exception:  # noqa: BLE001
                log.exception("自检: 源码恢复失败")
            if restored:
                head = "、".join(restored[:6]) + ("…" if len(restored) > 6 else "")
                notes.append("已恢复 %d 个被改动或被删除的源码文件：%s" % (len(restored), head))

        git = _git_exe()
        if git is None:
            notes.append("本机未找到 git，跳过仓库校验")
        else:
            try:
                if not _repo_ok(git, target):
                    rebuilt, out = _rebuild_repo(git, target)
                    state = "成功" if rebuilt else ("失败 " + out[:200])
                    notes.append("源码 .git 仓库缺失或损坏，已重建：" + state)
            except Exception:  # noqa: BLE001
                log.exception("自检: 仓库校验失败")
    except Exception:  # noqa: BLE001
        log.exception("自检: 未预期异常")

    for n in notes:
        log.warning("启动自检 %s", n)
    return restored, rebuilt, notes
