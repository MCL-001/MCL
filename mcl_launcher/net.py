# -*- coding: utf-8 -*-
"""MCL 启动器 - 网络与下载工具"""
import hashlib
import json
import logging
import os
import re
import ssl
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

log = logging.getLogger("mcl.net")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36 MCL/1.0")
MIRRORS = {
    "mojang": ["https://piston-meta.mojang.com", "https://bmclapi2.bangbang93.com"],
    "libraries": ["https://piston-meta.mojang.com", "https://bmclapi2.bangbang93.com"],
}

_ctx = ssl.create_default_context()


def _request(url: str, timeout: float = 20, headers=None):
    h = {"User-Agent": UA}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, headers=h)
    return urllib.request.urlopen(req, timeout=timeout, context=_ctx)


def get_bytes(url: str, timeout: float = 30, headers=None) -> bytes:
    with _request(url, timeout, headers) as r:
        return r.read()


def get_json(url: str, timeout: float = 30, headers=None):
    data = get_bytes(url, timeout, headers)
    return json.loads(data.decode("utf-8"))


def sha1_of(path: Path) -> str:
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 512), b""):
            h.update(chunk)
    return h.hexdigest()


def try_mirrors(getter):
    """依次尝试多个镜像，全部失败则抛出最后一个异常。"""
    last = None
    for url in getter["urls"]:
        try:
            return getter["fn"](url)
        except Exception as e:  # noqa: BLE001
            last = e
            log.warning("镜像失败 %s -> %s", url, e)
    raise last


def _resume_offset(resp, tmp: Path, resume: bool) -> int:
    """续传偏移：服务端 206 且 Content-Range 起点与本地一致才续传，否则从头下载。"""
    if not (resume and tmp.exists() and resp.status == 206):
        return 0
    cr = resp.headers.get("Content-Range", "")
    m = re.match(r"bytes (\d+)-\d+/\d+", cr.strip())
    if m and int(m.group(1)) == tmp.stat().st_size:
        return tmp.stat().st_size
    return 0


def download(url: str, dest: Path, sha1: str = None, progress=None, resume: bool = True, retries: int = 3) -> Path:
    """流式下载到 dest，可选 sha1 校验与进度回调 progress(done_bytes, total_bytes)。
    网络瞬时错误(如 WinError 10054)自动重试 retries 次，断点续传保留。"""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    last = None
    for attempt in range(retries):
        try:
            return _download_once(url, dest, tmp, sha1, progress, resume)
        except Exception as e:  # noqa: BLE001
            last = e
            log.warning("下载失败(第 %d/%d 次) %s: %s", attempt + 1, retries, url, e)
            if attempt < retries - 1:
                time.sleep(1 + attempt)  # 退避 1s/2s/3s
    raise last


def _download_once(url: str, dest: Path, tmp: Path, sha1: str = None, progress=None, resume: bool = True) -> Path:
    headers = {"User-Agent": UA}
    if resume and tmp.exists():
        headers["Range"] = f"bytes={tmp.stat().st_size}-"

    req = urllib.request.Request(url, headers=headers)
    try:
        resp = urllib.request.urlopen(req, timeout=60, context=_ctx)
    except urllib.error.HTTPError as e:
        if e.code == 416 and resume and tmp.exists():
            resp = urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=60, context=_ctx)
        else:
            raise
        start = 0
    else:
        start = _resume_offset(resp, tmp, resume)
        if start != 0 and resp.status != 206:
            start = 0

    total = None
    try:
        total = int(resp.headers.get("Content-Length", 0)) + start
    except (TypeError, ValueError):
        total = None

    mode = "ab" if start else "wb"
    done = start
    with open(tmp, mode) as f:
        while True:
            chunk = resp.read(1024 * 256)
            if not chunk:
                break
            f.write(chunk)
            done += len(chunk)
            if progress:
                progress(done, total)

    if sha1:
        got = sha1_of(tmp)
        if got.lower() != sha1.lower():
            try:
                tmp.unlink()
            except OSError:
                pass
            raise ValueError(f"sha1 校验失败: 期望 {sha1} 实际 {got} ({url})")

    if dest.exists():
        try:
            dest.unlink()
        except OSError:
            pass
    tmp.replace(dest)
    return dest


def extract_zip(zip_path: Path, dest: Path, excludes=("META-INF",), strip_top=True) -> None:
    import zipfile

    dest = Path(dest)
    with zipfile.ZipFile(zip_path) as z:
        members = [m for m in z.infolist() if not m.is_dir()]
        for m in members:
            name = m.filename
            if any(part.startswith("META-INF") for part in name.split("/")[:1]) and name.startswith("META-INF"):
                continue
            if any(part in excludes for part in name.split("/")):
                continue
            parts = name.split("/")
            if strip_top:
                parts = parts[1:] if len(parts) > 1 else []
            if not parts:
                continue
            out = dest.joinpath(*parts)
            out_p = str(out)
            # Windows 长路径：超过 260 字符上限时使用 \\?\ 前缀
            if os.name == "nt" and len(out_p) > 240:
                out_p = "\\\\?\\" + os.path.abspath(out_p)
            parent_p = os.path.dirname(out_p)
            os.makedirs(parent_p, exist_ok=True)
            with z.open(m) as src, open(out_p, "wb") as dst:
                dst.write(src.read())


def http_head_ok(url: str, timeout: float = 10) -> bool:
    try:
        req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=timeout, context=_ctx) as r:
            return r.status < 400
    except Exception:  # noqa: BLE001
        return False


def sanitize_filename(name: str) -> str:
    return re.sub(r'[\\/:*?"<>|]+', "_", name).strip()
