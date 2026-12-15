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


class DownloadCancelled(Exception):
    """用户主动中止下载（点了「停止下载」）。"""


def _drop_partials(tmp: Path) -> None:
    """删掉未完成的临时文件：.part 以及分段下载残留的 .shardN。"""
    tmp = Path(tmp)
    for p in [tmp, *tmp.parent.glob(tmp.name + ".shard*")]:
        try:
            p.unlink()
        except OSError:
            pass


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


def _request_retry(url: str, timeout: float = 20, headers=None):
    """502/503/504 网关错误、连接抖动、超时都重试 3 次（指数退避），避免一次瞬时 502 把详情页整页打挂。"""
    last = None
    for attempt in range(3):
        try:
            return _request(url, timeout, headers)
        except urllib.error.HTTPError as e:
            last = e
            if e.code in (502, 503, 504) and attempt < 2:
                time.sleep(0.8 * (attempt + 1))
                continue
            raise
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            last = e
            if attempt < 2:
                time.sleep(0.8 * (attempt + 1))
                continue
            raise
    raise last


def get_bytes(url: str, timeout: float = 30, headers=None) -> bytes:
    with _request_retry(url, timeout, headers) as r:
        return r.read()


def get_json(url: str, timeout: float = 30, headers=None):
    data = get_bytes(url, timeout, headers)
    return json.loads(data.decode("utf-8"))


def post_json(url: str, payload, timeout: float = 30, headers=None):
    """POST 一个 JSON 体并解析返回。502/503/504 与 429 退避重试，其余错误直接抛。"""
    h = {"User-Agent": UA, "Content-Type": "application/json", "Accept": "application/json"}
    if headers:
        h.update(headers)
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    last = None
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, data=body, headers=h, method="POST")
            with urllib.request.urlopen(req, timeout=timeout, context=_ctx) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            last = e
            if e.code in (429, 502, 503, 504) and attempt < 2:
                time.sleep(0.8 * (attempt + 1))
                continue
            raise
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            last = e
            if attempt < 2:
                time.sleep(0.8 * (attempt + 1))
                continue
            raise
    raise last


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


def download(url: str, dest: Path, sha1: str = None, progress=None, resume: bool = True,
             retries: int = 3, cancel=None) -> Path:
    """流式下载到 dest，可选 sha1 校验与进度回调 progress(done_bytes, total_bytes)。
    网络瞬时错误(如 WinError 10054)自动重试 retries 次，断点续传保留。
    cancel 为返回 True 的回调时，会在下一个数据块处停下、删掉半截文件并抛出 DownloadCancelled。"""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    last = None
    for attempt in range(retries):
        try:
            return _download_once(url, dest, tmp, sha1, progress, resume, cancel)
        except DownloadCancelled:
            _drop_partials(tmp)
            raise
        except Exception as e:  # noqa: BLE001
            last = e
            log.warning("下载失败(第 %d/%d 次) %s: %s", attempt + 1, retries, url, e)
            if attempt < retries - 1:
                time.sleep(1 + attempt)  # 退避 1s/2s/3s
    raise last


def download_sharded(url: str, dest: Path, sha1: str = None, progress=None,
                     workers: int = 6, timeout: int = 120, cancel=None) -> Path:
    """大文件分段并发下载（服务端支持 Range 时）。单连接被限速时能快几倍；
    任何异常/校验不符都回退到普通单线程 download，保证不会比原来更差。"""
    import threading

    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if cancel is not None and cancel():
        raise DownloadCancelled()
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Range": "bytes=0-0"})
        with urllib.request.urlopen(req, timeout=20, context=_ctx) as r:
            crange = r.headers.get("Content-Range") or ""
            accept = (r.headers.get("Accept-Ranges") or "").lower()
        total = int(crange.rsplit("/", 1)[-1]) if "/" in crange else 0
        if not total or "bytes" not in accept:
            return download(url, dest, sha1=sha1, progress=progress, cancel=cancel)
    except Exception:  # noqa: BLE001
        return download(url, dest, sha1=sha1, progress=progress, cancel=cancel)

    shards = max(2, min(8, int(workers)))
    step = total // shards
    parts = [dest.parent / f"{dest.name}.shard{i}" for i in range(shards)]
    have = [0] * shards
    lock = threading.Lock()
    stop = threading.Event()
    cancelled = threading.Event()

    def worker(i):
        start = i * step
        end = total - 1 if i == shards - 1 else (i + 1) * step - 1
        part = parts[i]
        got = part.stat().st_size if part.exists() else 0
        if got > end - start + 1:
            part.unlink()
            got = 0
        with lock:
            have[i] = got
        fails = 0
        while got < end - start + 1 and not stop.is_set():
            if cancel is not None and cancel():
                cancelled.set()
                stop.set()
                return
            a = start + got
            b = min(end, a + (1 << 20) - 1)
            req = urllib.request.Request(
                url, headers={"User-Agent": UA, "Range": f"bytes={a}-{b}"})
            try:
                with urllib.request.urlopen(req, timeout=timeout, context=_ctx) as r:
                    if getattr(r, "status", 206) != 206:
                        raise RuntimeError(f"服务端未按 Range 返回（HTTP {r.status}）")
                    crange_back = r.headers.get("Content-Range") or ""
                    if not crange_back.startswith(f"bytes {a}-"):
                        raise RuntimeError(f"Content-Range 不匹配：{crange_back}")
                    chunk = r.read()
                    if len(chunk) != b - a + 1:
                        raise RuntimeError(
                            f"分段长度不符（期望 {b - a + 1}，收到 {len(chunk)}）")
            except Exception as e:  # noqa: BLE001
                fails += 1
                log.warning("分段下载失败 %s #%d: %s", url, i, e)
                if fails >= 8:
                    stop.set()
                    return
                time.sleep(1.5)
                continue
            if not chunk:
                fails += 1
                if fails >= 8:
                    stop.set()
                    return
                time.sleep(1.5)
                continue
            fails = 0
            with open(part, "ab") as f:
                f.write(chunk)
            got += len(chunk)
            with lock:
                have[i] = got
                if progress:
                    progress(min(total, sum(have)), total)

    threads = [threading.Thread(target=worker, args=(i,), daemon=True) for i in range(shards)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=1800)

    if cancelled.is_set():
        for p in parts:
            try:
                p.unlink()
            except OSError:
                pass
        raise DownloadCancelled()
    ok = not stop.is_set() and all(
        parts[i].exists() and parts[i].stat().st_size == (
            (total - 1 if i == shards - 1 else (i + 1) * step - 1) - i * step + 1)
        for i in range(shards))
    if not ok:
        for p in parts:
            try:
                p.unlink()
            except OSError:
                pass
        return download(url, dest, sha1=sha1, progress=progress, cancel=cancel)

    with open(dest, "wb") as out:
        for p in parts:
            with open(p, "rb") as f:
                while True:
                    block = f.read(1 << 20)
                    if not block:
                        break
                    out.write(block)
            try:
                p.unlink()
            except OSError:
                pass
    if sha1 and sha1_of(dest).lower() != sha1.lower():
        try:
            dest.unlink()
        except OSError:
            pass
        raise RuntimeError("下载文件 SHA-1 校验失败")
    return dest


def _download_once(url: str, dest: Path, tmp: Path, sha1: str = None, progress=None,
                   resume: bool = True, cancel=None) -> Path:
    if cancel is not None and cancel():
        raise DownloadCancelled()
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
            if cancel is not None and cancel():
                try:
                    resp.close()
                except Exception:  # noqa: BLE001
                    pass
                raise DownloadCancelled()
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
    import tarfile

    dest = Path(dest)
    name = str(zip_path).lower()
    if name.endswith(".tar.gz") or name.endswith(".tgz"):
        with tarfile.open(zip_path, "r:gz") as tf:
            for m in tf.getmembers():
                if not m.isfile():
                    continue
                parts = m.name.split("/")
                if strip_top:
                    parts = parts[1:] if len(parts) > 1 else []
                if not parts:
                    continue
                if any(part in excludes for part in parts):
                    continue
                out = dest.joinpath(*parts)
                out.parent.mkdir(parents=True, exist_ok=True)
                src = tf.extractfile(m)
                if src is None:
                    continue
                with src, open(out, "wb") as dst:
                    dst.write(src.read())
        return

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
