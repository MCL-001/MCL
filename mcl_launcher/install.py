# -*- coding: utf-8 -*-
"""MCL 启动器 - 游戏版本安装与启动命令构建"""
import hashlib
import json
import logging
import os
import re
import shutil
import struct
import subprocess
import urllib.parse
import zipfile
from pathlib import Path

from . import net, oscompat, paths

log = logging.getLogger("mcl.install")

OS_NAME = oscompat.OS_NAME
ARCH = oscompat.ARCH
BMCL = "https://bmclapi2.bangbang93.com"


# ---------------------------------------------------------------- 版本 JSON
def local_version_path(vid: str) -> Path:
    return paths.versions_dir() / vid / f"{vid}.json"


def load_local_json(vid: str) -> dict:
    """读 versions/<vid>/<vid>.json，不存在返回 None"""
    if not vid:
        return None
    p = paths.versions_dir() / vid / f"{vid}.json"
    if not p.exists():
        return None
    try:
        with open(p, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:  # noqa: BLE001
        return None


def _gaid(lib: dict) -> str:
    """去重键：groupId:artifactId:classifier。
    必须带 classifier——同一个 g:a 同时有主 jar（无 classifier）和原生库 jar
    （natives-windows 等），若按 g:a 合并，主 jar 会被原生库顶掉，
    启动时就会报 FindException: Module org.lwjgl not found。"""
    n = lib.get("name") or ""
    parts = n.split(":")
    base = ":".join(parts[:2]) if len(parts) >= 2 else n
    cls = parts[3] if len(parts) > 3 else ""
    return f"{base}:{cls}" if cls else base


def _classifier_os_ok(cls: str) -> bool:
    """classifier（如 natives-windows-64 / natives-macos-arm64）是否匹配本机系统。"""
    low = cls.lower()
    if "windows" in low:
        return oscompat.IS_WINDOWS
    if "osx" in low or "macos" in low or low.endswith("-mac"):
        return oscompat.IS_MAC
    if "linux" in low:
        return oscompat.IS_LINUX
    return True


def _classifier_arch_ok(name: str) -> bool:
    """按 classifier 筛掉不匹配的原生库：本机架构只留对应 natives，跨系统 / 跨架构的不进 classpath。"""
    parts = name.split(":")
    cls = parts[3] if len(parts) > 3 else ""
    if not cls:
        return True
    if not _classifier_os_ok(cls):
        return False
    if "arm64" in cls or "aarch64" in cls:
        return ARCH == "aarch64"
    if cls.endswith("-x86"):
        return ARCH == "x86"
    return True


def resolve_inherited(vj: dict, _depth: int = 0) -> dict:
    """按 inheritsFrom 链把父版本合并进来（PCL2 的做法：启动时组合，不依赖安装时的合并）。
    父在前、子在后；libraries 按 groupId:artifactId 去重（子覆盖父）；
    arguments.game / arguments.jvm 父在前子在后。"""
    if not vj or _depth > 6:
        return vj
    # 幂等：已合并过的 json 直接返回，否则父版参数会被重复拼一次
    # （Forge 会因此报 MultipleArgumentsForOptionException: gameDir）
    if vj.get("_mclMerged"):
        return vj
    parent_id = vj.get("inheritsFrom")
    if not parent_id:
        return vj
    if str(parent_id) == str(vj.get("id") or ""):
        # 指针指回自己（老版本注册 bug 留下的坏 json）：合并没有意义，直接当叶子处理
        log.warning("版本 json 的 inheritsFrom 指向自己：%s", parent_id)
        return vj
    parent = load_local_json(parent_id)
    if not parent:
        return vj
    parent = resolve_inherited(parent, _depth + 1)
    out = dict(parent)
    out.update({k: v for k, v in vj.items() if v is not None})
    libs_p = list(parent.get("libraries") or [])
    libs_c = list(vj.get("libraries") or [])
    if libs_p or libs_c:
        c_keys = {_gaid(l) for l in libs_c}
        out["libraries"] = [l for l in libs_p if _gaid(l) not in c_keys] + libs_c
    pa = parent.get("arguments") or {}
    ca = vj.get("arguments") or {}
    if pa or ca:
        out["arguments"] = {
            "game": list(pa.get("game") or []) + list(ca.get("game") or []),
            "jvm": list(pa.get("jvm") or []) + list(ca.get("jvm") or []),
        }
    if not out.get("minecraftArguments") and parent.get("minecraftArguments"):
        out["minecraftArguments"] = parent["minecraftArguments"]
    out["id"] = vj.get("id") or parent.get("id")
    out["_mclMerged"] = True
    return out


def get_version_json(entry: dict) -> dict:
    """下载/读取版本 JSON(从清单 url)。本地版本(如已改名/整合包)直接返回内置 json。
    只要带 inheritsFrom 就合并父版本，保证启动/下载拿到的都是完整信息。"""
    if entry.get("json"):
        return resolve_inherited(entry["json"])
    vid = entry.get("id", "")
    url = entry.get("url", "")
    dest = local_version_path(vid)
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        data = net.get_json(url, timeout=30)
        with open(dest, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        return resolve_inherited(data)
    except Exception:
        if dest.exists():
            with open(dest, "r", encoding="utf-8") as f:
                return resolve_inherited(json.load(f))
        raise


def version_jar_path(vid: str) -> Path:
    return paths.versions_dir() / vid / f"{vid}.jar"


def java_major(vj: dict) -> int:
    return int((vj.get("javaVersion") or {}).get("majorVersion", 8) or 8)


def version_type_str(vj: dict) -> str:
    t = vj.get("type", "release")
    return {"release": "release", "snapshot": "snapshot",
            "old_alpha": "old_alpha", "old_beta": "old_beta"}.get(t, t)


def guess_java(vid: str) -> int:
    """按版本号估算所需 Java 主版本(列表展示用，启动时以真实 javaVersion 为准)。"""
    v = (vid or "").lower()
    if v.startswith("26") or v.startswith("27") or v.startswith("28") or v.startswith("29"):
        return 25
    if (v.startswith("1.20.5") or v.startswith("1.20.6") or v.startswith("1.20.7")
            or v.startswith("1.20.8") or v.startswith("1.20.9") or v.startswith("1.21")
            or v.startswith("24w") or v.startswith("25w") or v.startswith("26w")):
        return 21
    if v.startswith("1.17") or v.startswith("1.18") or v.startswith("1.19") or v.startswith("1.20") or v.startswith("23w"):
        return 17
    return 8


# ---------------------------------------------------------------- 规则判断
def _match_os(rule: dict) -> bool:
    os_rule = rule.get("os")
    if not os_rule:
        return True
    name = os_rule.get("name")
    if name and name != OS_NAME:
        return False
    arch = os_rule.get("arch")
    if arch:
        if arch == "x86":
            return False
        if arch != ARCH:
            return False
    ver = os_rule.get("version")
    if ver and os_rule.get("name") == "osx":
        import platform
        try:
            if not re.search(ver, platform.mac_ver()[0]):
                return False
        except Exception:  # noqa: BLE001
            return False
    return True


def _match_features(rule: dict) -> bool:
    feats = rule.get("features")
    if not feats:
        return True
    # 这些特性(演示用户等)在我们环境中均为 false
    return not any(v for v in feats.values())


def rule_allows(rules) -> bool:
    if not rules:
        return True
    allow = False
    for r in rules:
        matched = _match_os(r) and _match_features(r)
        if r.get("action") == "allow":
            if matched:
                allow = True
        else:  # deny
            if matched:
                return False
    return allow


# ---------------------------------------------------------------- 库文件
def lib_path(lib: dict) -> str:
    art = (lib.get("downloads") or {}).get("artifact") or {}
    if art.get("path"):
        return art["path"]
    # 从 name 推导 group/artifact/version
    name = lib.get("name", "")
    parts = name.split(":")
    if len(parts) >= 3:
        group = parts[0].replace(".", "/")
        artifact, ver = parts[1], parts[2]
        ext = "jar"
        cls = parts[3] if len(parts) > 3 else ""
        fname = f"{artifact}-{ver}" + (f"-{cls}" if cls else "") + f".{ext}"
        return f"{group}/{artifact}/{ver}/{fname}"
    return name.replace(".", "/") + ".jar"


def lib_artifact(lib: dict) -> dict:
    return (lib.get("downloads") or {}).get("artifact") or {}


def forge_universal_of(rel: str):
    """net.minecraftforge:forge 的 maven 仓库里没有「无 classifier」的主 jar，本体只发
    -universal。老版 Forge（1.7.10 / 1.12.2…）的 json 与安装器把它写成
    net/minecraftforge/forge/<ver>/forge-<ver>.jar，按这个名字去下必然 404/403。
    这里认出这种路径，返回版本号，交给 forge_universal_urls 换成真实地址。"""
    rel = str(rel or "").replace("\\", "/")
    m = re.match(r"^net/minecraftforge/forge/([^/]+)/forge-\1\.jar$", rel)
    return m.group(1) if m else None


def forge_universal_urls(rel: str):
    """老版 Forge 本体 jar 的可用地址：官方 maven 优先，其次 files 域名，最后 BMCLAPI。"""
    full = forge_universal_of(rel)
    if not full:
        return []
    tail = f"net/minecraftforge/forge/{full}/forge-{full}-universal.jar"
    return [
        "https://maven.minecraftforge.net/" + tail,
        "https://files.minecraftforge.net/maven/" + tail,
        BMCL + "/maven/" + tail,
    ]


def lib_download_info(lib: dict):
    art = lib_artifact(lib)
    p = lib_path(lib)
    uni = forge_universal_urls(p)
    if uni:
        return uni[0], art.get("sha1"), p
    if art.get("url"):
        return art.get("url"), art.get("sha1"), p
    if str(lib.get("name", "")).startswith("io.github.vyskoyenebo:neofabric-loader:"):
        # NeoFabric 的 loader jar 只发在 GitHub release，没有 maven，不能按 group 拼路径
        return ("https://github.com/VyskoyeNebo/NeoFabric/releases/download/v1.2.0/"
                "neofabric-loader-1.2.0.jar"), art.get("sha1"), p
    dl = lib.get("downloads") or {}
    # 像 1.12.2 的 net.java.jinput:jinput-platform:2.0.5 只有 classifiers（原生库），
    # 根本没有主 jar；不去拼地址硬下，交给 ensure_natives 处理，否则一定 404
    if not art and (dl.get("classifiers") or lib.get("natives")):
        return None, None, None
    name = lib.get("name", "")
    parts = name.split(":")
    base = lib.get("url") or ""
    if not base and len(parts) >= 3:
        g = parts[0]
        if g.startswith("io.github.vyskoyenebo"):
            # NeoFabric 的 loader 只发在 GitHub release，没有公共 maven 仓库
            return ("https://github.com/VyskoyeNebo/NeoFabric/releases/download/v1.2.0/"
                    "neofabric-loader-1.2.0.jar"), art.get("sha1"), p
        if g.startswith("net.fabricmc"):
            base = "https://maven.fabricmc.net"
        elif g.startswith("org.quiltmc"):
            base = "https://maven.quiltmc.org/repository/release"
        elif g.startswith(("com.mojang", "net.minecraft", "org.lwjgl", "it.unimi",
                           "com.google", "org.apache", "commons-", "io.netty")):
            base = "https://libraries.minecraft.net"
        else:
            base = "https://libraries.minecraft.net"
    if not base:
        return None, art.get("sha1"), None
    # 注意：老式 json 的 url 只是仓库根，必须拼完整 group/artifact/version 路径
    # （此前只拼文件名，fabric 的 sponge-mixin 因此 404）
    return base.rstrip("/") + "/" + p, art.get("sha1"), p


def _lib_verified_cache() -> dict:
    p = paths.libraries_dir() / ".mcl_verified.json"
    try:
        with open(p, "r", encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _lib_verified_save(d: dict) -> None:
    try:
        p = paths.libraries_dir() / ".mcl_verified.json"
        tmp = p.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f)
        os.replace(tmp, p)
    except Exception:  # noqa: BLE001
        pass


def _jar_ok(path) -> bool:
    try:
        with zipfile.ZipFile(path) as z:
            return z.testzip() is None
    except Exception:  # noqa: BLE001
        return False


def ensure_library(lib: dict, progress=None, total_expected=None, done_offset=None) -> Path:
    url, sha1, rel = lib_download_info(lib)
    if not rel:
        return None
    dest = paths.libraries_dir() / rel
    size = (lib_artifact(lib) or {}).get("size")
    ck = rel.replace("\\", "/")
    cache = _lib_verified_cache()
    if dest.exists():
        try:
            st = dest.stat()
        except OSError:
            st = None
        if st is not None and st.st_size > 0:
            rec = cache.get(ck)
            # 1) 上次校验过、大小与时间都没变：直接放行（自检仍保持几十毫秒）
            if rec and rec[0] == st.st_size and rec[1] == int(st.st_mtime):
                return dest
            # 2) 有 sha1 才算数：大小对得上但内容坏（fastutil 就是这种）能靠这步抓出来
            if sha1:
                if net.sha1_of(dest).lower() == sha1.lower():
                    cache[ck] = [st.st_size, int(st.st_mtime)]
                    _lib_verified_save(cache)
                    return dest
            # 3) 没 sha1：大小一致时再验一次 jar 结构
            elif (not size or st.st_size == size) and _jar_ok(dest):
                cache[ck] = [st.st_size, int(st.st_mtime)]
                _lib_verified_save(cache)
                return dest
        try:
            dest.unlink()
        except OSError:
            pass
    if not url:
        return None
    # 主站失败时回退 BMCLAPI 镜像(按路径拼)
    rel_u = rel.replace("\\", "/")
    urls = [url]
    for u in forge_universal_urls(rel_u):
        if u not in urls:
            urls.append(u)
    urls.append(BMCL + "/libraries/" + rel_u)
    last = None
    for u in urls:
        try:
            r = net.download(u, dest, sha1=sha1, progress=progress)
            if not sha1 and not _jar_ok(dest):
                raise RuntimeError("下载的库文件损坏")
            try:
                st = dest.stat()
                cache[ck] = [st.st_size, int(st.st_mtime)]
                _lib_verified_save(cache)
            except OSError:
                pass
            return r
        except Exception as e:  # noqa: BLE001
            last = e
            log.warning("库下载失败 %s -> %s", u, e)
    if forge_universal_of(rel_u):
        raise RuntimeError(
            "Forge 本体 jar 下载失败：%s\n"
            "已依次尝试 maven.minecraftforge.net / files.minecraftforge.net / BMCLAPI，"
            "最后一次错误：%s\n请检查网络后重试。" % (rel_u, last))
    raise last


def ensure_client_jar(vj: dict, progress=None) -> Path:
    vid = vj.get("id", "")
    # 加载器版本的 json 没有自己的客户端 jar，要用它所继承的原版版本去下
    base = vj.get("jar") or vj.get("inheritsFrom") or ""
    if base == vid:
        base = ""
    target_vid = base or vid
    dest = version_jar_path(target_vid)
    dl = (vj.get("downloads") or {}).get("client") or {}
    url = dl.get("url")
    sha1 = dl.get("sha1")
    if dest.exists():
        # 快速路径：比大小即可（客户端 jar 23MB，每次都算 sha1 纯属浪费）
        size = dl.get("size")
        try:
            st = dest.stat()
        except OSError:
            st = None
        if st is not None and st.st_size > 0:
            if size and st.st_size == size:
                return dest
            if not size and not sha1:
                return dest
        if sha1 and net.sha1_of(dest).lower() == sha1.lower():
            return dest
    urls = [url] if url else []
    q = lambda s: urllib.parse.quote(str(s), safe="")  # noqa: E731 版本名可能带空格/中文
    if base:
        urls.append(BMCL + f"/version/{q(base)}/client")
    urls.append(BMCL + f"/version/{q(target_vid)}/client")
    last = None
    for u in urls:
        try:
            return net.download(u, dest, sha1=sha1, progress=progress)
        except Exception as e:  # noqa: BLE001
            last = e
            log.warning("客户端下载失败 %s -> %s", u, e)
    raise last


# ---------------------------------------------------------------- 资源文件
def ensure_assets(vj: dict, progress=None) -> str:
    """下载资源索引与缺失资源。返回索引 id。资源并发下载以加速。"""
    from concurrent.futures import ThreadPoolExecutor

    ai = vj.get("assetIndex") or {}
    index_id = ai.get("id", "legacy")
    index_path = paths.assets_dir() / "indexes" / f"{index_id}.json"
    if not index_path.exists():
        net.download(ai.get("url"), index_path, sha1=ai.get("sha1"))
    with open(index_path, "r", encoding="utf-8") as f:
        index = json.load(f)
    objects = index.get("objects", {})
    if index_id in ("legacy", "pre-1.6"):
        # 老版本：按路径平铺到 assets/<index_id>/<path>
        dest_root = paths.assets_dir() / index_id
        missing = []
        for path, info in objects.items():
            dest = dest_root / path
            if not dest.exists() or (info.get("hash") and net.sha1_of(dest).lower() != info["hash"].lower()):
                missing.append((path, info, dest))
        total = len(missing)
        for i, (path, info, dest) in enumerate(missing):
            if progress:
                progress(f"资源 {i + 1}/{total}: {path}", i, total)
            dest.parent.mkdir(parents=True, exist_ok=True)
            net.download(_object_url(info.get("hash"), info.get("url")), dest, sha1=info.get("hash"))
        return index_id
    # 新版本：hash 存储
    dest_root = paths.assets_dir() / "objects"
    # 一次 scandir 收集两级目录里的文件名与大小：避免对 3600 个文件逐个 open 试读，
    # 启动自检从数秒降到几十毫秒；只保留约 1/200 的抽样试读来发现坏块。
    scan = {}
    try:
        if dest_root.exists():
            with os.scandir(dest_root) as subs:
                for sub in subs:
                    if not sub.is_dir():
                        continue
                    try:
                        with os.scandir(sub.path) as fs:
                            for f in fs:
                                if f.is_file():
                                    try:
                                        scan[f.name] = f.stat().st_size
                                    except OSError:
                                        pass
                    except OSError:
                        continue
    except OSError:
        scan = {}
    missing = []
    verified = 0
    for path, info in objects.items():
        h = info.get("hash")
        if not h:
            continue
        dest = dest_root / h[:2] / h
        got = scan.get(h)
        want = info.get("size")
        if got is None or got == 0 or (want and got != want):
            missing.append((path, info, dest))
            continue
        verified += 1
        if verified % 200 == 1:
            try:
                with open(dest, "rb") as fh:
                    fh.read(512)
            except OSError:
                missing.append((path, info, dest))
    total = len(missing)
    if progress and total:
        progress(f"准备下载 {total} 个游戏资源（并发下载中，网络慢会久一些）", 0, total)

    def _dl_one(item):
        path, info, dest = item
        try:
            if dest.exists() and dest.stat().st_size == 0:
                dest.unlink()
        except OSError:
            try:
                dest.unlink()
            except Exception:  # noqa: BLE001
                pass
        dest.parent.mkdir(parents=True, exist_ok=True)
        # 官方源失败自动切换 BMCLAPI 镜像，提高弱网环境成功率
        urls = [_object_url(info.get("hash"), info.get("url")), _object_url(info.get("hash"), None, mirror=True)]
        last = None
        for u in urls:
            try:
                net.download(u, dest, sha1=info.get("hash"), retries=2)
                return path
            except Exception as e:  # noqa: BLE001
                last = e
                log.warning("资源下载失败，尝试镜像 %s: %s", u, e)
        raise last

    done = 0
    errs = []
    with ThreadPoolExecutor(max_workers=8) as ex:
        futures = [ex.submit(_dl_one, it) for it in missing]
        for fu in futures:
            try:
                fu.result()
                done += 1
                if progress:
                    progress(f"资源 {done}/{total}", done, total)
            except Exception as e:  # noqa: BLE001
                errs.append(str(e))
    if errs:
        raise RuntimeError(f"{len(errs)} 个资源下载失败: {errs[0]}")
    # 下载完再复核一遍：仍有缺就直接中止启动，别让游戏带着缺口进到加载贴图阶段崩溃
    still = []
    for path, info, dest in missing:
        try:
            if not dest.exists() or (info.get("size") and dest.stat().st_size != info["size"]):
                still.append(path)
        except OSError:
            still.append(path)
    if still:
        raise RuntimeError(f"{len(still)} 个游戏资源文件仍缺失（如 {still[0]}），请检查网络或磁盘后重试")
    return index_id


def _object_url(hash_, url=None, mirror=False):
    if url and not mirror:
        return url
    if mirror:
        return f"https://bmclapi2.bangbang93.com/resources/{hash_}"
    return f"https://resources.download.minecraft.net/{hash_[:2]}/{hash_}"


# ---------------------------------------------------------------- Natives
def ensure_natives(vj: dict, progress=None) -> Path:
    vid = vj.get("id", "")
    ndir = paths.natives_dir(vid)
    ndir.mkdir(parents=True, exist_ok=True)
    marker = ndir / ".mcl_done"
    if marker.exists():
        return ndir
    count = 0
    for lib in vj.get("libraries", []):
        natives = lib.get("natives") or {}
        cls = natives.get(OS_NAME)
        if not cls:
            continue
        arch_token = {"x86_64": "64", "aarch64": "arm64", "x86": "32"}.get(ARCH, ARCH)
        cls = cls.replace("${arch}", arch_token)
        classifiers = (lib.get("downloads") or {}).get("classifiers") or {}
        art = classifiers.get(cls)
        if not art:
            continue
        rel = lib_path(lib)
        base, fname = rel.rsplit("/", 1)
        nfname = fname.replace(".jar", f"-{cls}.jar")
        dest = paths.libraries_dir() / f"{base}/{nfname}"
        if not dest.exists():
            net.download(art.get("url"), dest, sha1=art.get("sha1"))
        # 解压 dll 等到 natives 目录
        import zipfile
        with zipfile.ZipFile(dest) as z:
            for m in z.infolist():
                if m.is_dir():
                    continue
                name = m.filename
                if name.startswith("META-INF") or "/" in name:
                    continue
                out = ndir / name
                with z.open(m) as src, open(out, "wb") as dst:
                    dst.write(src.read())
        count += 1
        if progress:
            progress(f"解压原生库 {count}", count, count)
    marker.write_text("ok", encoding="utf-8")
    return ndir


# ---------------------------------------------------------------- 完整安装
def ensure_version(vj: dict, progress=None) -> dict:
    """确保客户端 jar / 库 / 资源 / natives 就绪。progress(msg, done, total)"""
    # 整合包指针版如果找不到底层版本，合并结果会只剩 id/jar，没有 mainClass 和
    # libraries。此时直接报「缺少底层版本」，别等到去镜像站下一个不存在的版本
    # 才抛 HTTP 404，那样玩家根本看不懂哪里错了。
    if not vj or not vj.get("mainClass") or not (vj.get("libraries") or []):
        base = (vj or {}).get("inheritsFrom") or "原版/加载器版本"
        raise RuntimeError(
            f"缺少底层版本「{base}」：这个整合包要靠它才能启动。\n"
            f"请先在「下载 → 加载器」里装好 {base}（或者同版本的 Fabric/Forge），再回来启动。"
        )

    def _libs(p):
        libs = [l for l in vj.get("libraries", []) if rule_allows(l.get("rules"))]
        total = len(libs)
        for i, lib in enumerate(libs):
            if p:
                p(f"下载游戏库 {i + 1}/{total}", i, total)
            ensure_library(lib)

    steps = [
        ("客户端文件", lambda p: ensure_client_jar(vj, lambda d, t: p(f"下载客户端 {d // 1048576}MB/{t // 1048576}MB", d, t))),
        ("游戏库文件", _libs),
        ("原生运行库", lambda p: ensure_natives(vj, lambda m, d, t: p(m, d, t))),
        ("游戏资源", lambda p: ensure_assets(vj, p)),
    ]
    total = len(steps)
    for i, (name, fn) in enumerate(steps):
        try:
            fn(progress)
        except Exception as e:  # noqa: BLE001
            if name != "游戏资源":
                raise
            # 资源是启动必需，下载失败必须中止启动，避免游戏缺文件崩溃
            hint = ""
            if "1392" in str(e) or "损坏" in str(e):
                hint = ("\n这看起来是该磁盘出现了坏块或文件系统损坏，"
                        "请用管理员身份运行「chkdsk G: /f」修复后再试（盘符换成游戏所在盘）。")
            raise RuntimeError(
                f"游戏资源下载失败: {e}{hint}\n已下载的部分会自动续传。"
            ) from e
        if progress:
            progress(f"完成 {name}", i + 1, total)
    # 库文件逐个下载时偶发静默失败（磁盘满、镜像 404），少了任何一个
    # classpath 都会悄悄跳过去，游戏启动后才报 NoClassDefFound 之类看不懂的错。
    # 这里统一复核一遍，缺了就直接说清楚缺哪些。
    miss = missing_library_files(vj)
    if miss:
        raise RuntimeError(
            "有 %d 个库文件没下载完整（例如 %s）。\n"
            "请检查磁盘空间和网络后重试，或在版本设置里点「补全文件」。" % (
                len(miss), "、".join(miss[:3])))
    try:
        for note in ensure_neoforge_parts(vj):
            log.warning("NeoForge 文件检查：%s", note)
    except Exception as e:  # noqa: BLE001
        log.warning("NeoForge 文件检查失败：%s", e)
    return vj


# ---------------------------------------------------------------- 语言
def ensure_language(game_dir, code: str = "zh_cn") -> Path:
    """启动前把 lang 写进 options.txt：首次进游戏直接是简体中文界面，
    玩家自己在游戏里改过的语言会被这次写入覆盖回来（与 PCL2 的“默认中文”行为一致）。
    注意 MC 的语言代码是全小写（zh_cn / zh_tw），写成 zh_CN 不会被识别。"""
    p = Path(game_dir) / "options.txt"
    lines = []
    if p.exists():
        try:
            lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
        except Exception:  # noqa: BLE001
            lines = []
    target = f"lang:{code}"
    for i, ln in enumerate(lines):
        if ln.startswith("lang:"):
            if ln.strip().lower() != target.lower():
                lines[i] = target
            break
    else:
        lines.insert(0, target)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except OSError as e:
        log.warning("写入 options.txt 失败: %s", e)
    return p


# ---------------------------------------------------------------- 启动命令
def build_classpath(vj: dict, client_jar: Path) -> str:
    # 同一 groupId:artifactId 可能在扁平 json 里同时出现旧版与加载器覆盖版
    # （如 1.7.10 的 guava 15.0 / 16.0）。只保留最后出现的覆盖版，避免旧版
    # 先被加载而触发 NoSuchMethodError（FML AT 调 readLines(LineProcessor)）。
    parts = []
    seen = {}
    for lib in vj.get("libraries", []):
        if not rule_allows(lib.get("rules")):
            continue
        if not _classifier_arch_ok(lib.get("name", "")):
            continue
        url, sha1, rel = lib_download_info(lib)
        if not url and not lib_artifact(lib).get("url"):
            continue
        p = paths.libraries_dir() / rel
        if not p.exists():
            # 库没下全时不要悄悄跳过：至少留一条日志，方便对着日志查缺了哪个
            log.warning("classpath 跳过缺失的库：%s", rel)
            continue
        key = _gaid(lib)
        if key in seen:
            parts.remove(seen[key])
        parts.append(str(p))
        seen[key] = str(p)
    parts.append(str(client_jar))
    return os.pathsep.join(parts)


def _replace_tokens(text: str, tok: dict) -> str:
    out = text
    for k, v in tok.items():
        out = out.replace("${" + k + "}", str(v))
    return out


def build_command(vj: dict, account: dict, java_exe: str, memory_mb: int,
                  natives_dir: Path, extra_jvm: str = "", game_dir=None,
                  resolution: str = "", authlib_jar=None, auth_server=None,
                  ms_client_id: str = "", xuid: str = "") -> list:
    vj = resolve_inherited(vj)
    vid = vj.get("id", "")
    game_dir = Path(game_dir or paths.game_dir())
    assets_root = str(paths.assets_dir())
    client_jar = version_jar_path(vid)
    # 独立版本（Forge 等）json 的 "jar" 字段可指向原版版本作为客户端 jar 来源
    if not client_jar.exists() and vj.get("jar"):
        client_jar = version_jar_path(vj["jar"])
    classpath = build_classpath(vj, client_jar)
    idx = (vj.get("assetIndex") or {}).get("id", "legacy")
    uuid = account.get("uuid", "")
    if uuid and not re.match(r"^[0-9a-fA-F-]{36}$", uuid) and len(uuid) == 32:
        from . import config
        uuid = config.resolve_uuid(uuid)
    name = account.get("name", "Steve")
    token = account.get("token", "0")
    user_type = account.get("type", "offline")
    utype_map = {"ms": "msa", "mojang": "mojang", "yggdrasil": "mojang", "offline": "legacy"}
    user_type_out = utype_map.get(user_type, "legacy")
    session = token if token else "0"

    width = height = ""
    if resolution:
        m = re.match(r"(\d+)\s*[xX]\s*(\d+)", resolution)
        if m:
            width, height = m.group(1), m.group(2)

    game_assets = assets_root if idx in ("legacy", "pre-1.6") else f"{assets_root}/virtual/{idx}"
    tok = {
        "auth_player_name": name,
        "auth_session": session,
        "auth_uuid": uuid,
        "auth_access_token": token,
        "version_name": vid,
        "version_type": version_type_str(vj),
        "game_directory": str(game_dir),
        "assets_root": assets_root,
        "game_assets": game_assets,
        "assets_index_name": idx,
        "user_properties": "{}",
        "user_type": user_type_out,
        "natives_directory": str(natives_dir),
        "launcher_name": "MCL",
        "launcher_version": "1.0",
        "classpath": classpath,
        "resolution_width": width or "854",
        "resolution_height": height or "480",
        "clientid": ms_client_id or "0",
        "xuid": xuid or "0",
        "auth_xuid": xuid or "0",
        # Forge 1.17+ / NeoForge 的 BootstrapLauncher 依赖这两个占位符
        "library_directory": str(paths.libraries_dir()),
        "classpath_separator": os.pathsep,
    }

    jvm = ["-Xmx{}M".format(memory_mb), "-Xms{}M".format(memory_mb)]
    if extra_jvm:
        jvm.extend(extra_jvm.split())
    if authlib_jar and auth_server:
        jvm.insert(0, f"-javaagent:{authlib_jar}={auth_server}")

    if "arguments" in vj:
        for entry in vj["arguments"].get("jvm", []):
            if isinstance(entry, dict):
                if not rule_allows(entry.get("rules")):
                    continue
                entry = entry.get("value", [])
            if isinstance(entry, str):
                entry = [entry]
            for piece in entry:
                jvm.append(_replace_tokens(str(piece), tok))
        game_args = []
        for entry in vj["arguments"].get("game", []):
            if isinstance(entry, dict):
                if not rule_allows(entry.get("rules")):
                    continue
                entry = entry.get("value", [])
            if isinstance(entry, str):
                entry = [entry]
            for piece in entry:
                game_args.append(_replace_tokens(str(piece), tok))
    else:
        jvm.append(f"-Djava.library.path={natives_dir}")
        jvm.append("-cp")
        jvm.append(classpath)
        mc_args = vj.get("minecraftArguments", "")
        game_args = [_replace_tokens(p, tok) for p in mc_args.split(" ") if p]

    # 版本 json 自带的额外 JVM 参数（MCL 自己的扩展字段 mclJvm）。
    # 老版本（1.12 及更早）的原版 json 用的是 minecraftArguments，一旦子 json 里
    # 出现 "arguments" 就会把原版游戏参数和 -Djava.library.path 挤掉，
    # 所以老加载器（Ornithe / NilLoader）统一走 mclJvm，而不是 arguments.jvm。
    for piece in (vj.get("mclJvm") or []):
        jvm.append(_replace_tokens(str(piece), tok))

    # 兜底1：确保 -cp 存在（fabric/quilt 等 json 不自带 -cp 模板时 classpath 会丢）
    if "-cp" not in jvm:
        jvm = ["-cp", classpath] + jvm    # Forge 1.17+ / NeoForge：BootstrapLauncher 从 -DlegacyClassPath 或 java.class.path
    # 拿原版类路径（PCL2/HMCL 同样显式传入，避免 -cp 被 -p 抢占后读不到）
    if vj.get("mainClass", "").endswith("BootstrapLauncher") and not any(
            a.startswith("-DlegacyClassPath=") for a in jvm):
        jvm = ["-DlegacyClassPath=" + classpath] + jvm
    # 兜底2：fabric/quilt 的 -DFabricMcEmu 需要填入原版 classpath（原版库 + 原版 jar），
    # 否则 KnotClient 找不到原版客户端类
    for i, a in enumerate(jvm):
        if "FabricMcEmu=" in a:
            vparts = []
            for lib in vj.get("libraries", []):
                if not rule_allows(lib.get("rules")):
                    continue
                _, _, rel = lib_download_info(lib)
                if not rel:
                    continue
                p = paths.libraries_dir() / rel
                if not p.exists():
                    continue
                if ("fabricmc" in p.as_posix()) or ("quiltmc" in p.as_posix()) \
                        or ("neofabric" in p.as_posix()):
                    continue
                vparts.append(str(p))
            vparts.append(str(client_jar))
            jvm[i] = "-DFabricMcEmu=" + os.pathsep.join(vparts)
            break

    cmd = [java_exe] + jvm + [vj.get("mainClass", "net.minecraft.client.main.Main")] + game_args
    return [c for c in cmd if c != ""]


# ---------------------------------------------------------------- 老版 Forge 安装器
def forge_installer_supports_client(java_exe: str, jar: Path, timeout: int = 90) -> bool:
    """探测 Forge installer 是否支持 --installClient。
    1.12.2 早期的安装器（如 14.23.5.2807）只支持 --extract，传 --installClient 会
    直接报 UnrecognizedOptionException。"""
    try:
        p = subprocess.run([java_exe, "-jar", str(jar), "--help"], capture_output=True,
                           text=True, timeout=timeout, creationflags=0x08000000)
    except Exception:  # noqa: BLE001
        return False
    out = (p.stdout or "") + (p.stderr or "")
    return "--installClient" in out


def install_forge_legacy(java_exe: str, jar: Path, mcver: str, forge_ver: str,
                         progress=None, timeout: int = 600) -> str:
    """老版 Forge 安装器手工安装：--extract 出 universal jar，再用安装器里的
    install_profile.json（versionInfo）生成版本 json。
    返回生成的原始版本 id；UI 之后会改名并合并父版本为独立 json。"""
    pdir = paths.cache_dir() / f"forge-extract-{mcver}-{forge_ver}"
    if pdir.exists():
        shutil.rmtree(pdir, ignore_errors=True)
    pdir.mkdir(parents=True, exist_ok=True)
    if progress:
        progress("正在解包 Forge 安装器…")
    args = [java_exe, "-jar", str(jar), "--extract", str(pdir)]
    p = subprocess.run(args, cwd=str(pdir), capture_output=True, text=True,
                       timeout=timeout, creationflags=0x08000000)
    if p.returncode != 0:
        args = [java_exe, "-jar", str(jar), "--extract"]
        p = subprocess.run(args, cwd=str(pdir), capture_output=True, text=True,
                           timeout=timeout, creationflags=0x08000000)
    if p.returncode != 0:
        tail = ((p.stdout or "") + (p.stderr or ""))[-300:]
        raise RuntimeError(f"解包 Forge 安装器失败（退出码 {p.returncode}）：{tail}")
    uni = None
    for f in sorted(pdir.rglob("*.jar")):
        if "installer" in f.name.lower():
            continue
        uni = f
        break
    if uni is None or not zipfile.is_zipfile(uni):
        raise RuntimeError("Forge 安装器里没有解出 universal jar")
    # install_profile.json 内含完整 versionInfo（mainClass / 启动参数 / 库列表）
    with zipfile.ZipFile(jar) as z:
        if "install_profile.json" not in z.namelist():
            raise RuntimeError("Forge 安装器缺少 install_profile.json，无法自动安装")
        profile = json.loads(z.read("install_profile.json").decode("utf-8"))
    vinfo = profile.get("versionInfo") or {}
    if not vinfo.get("libraries"):
        raise RuntimeError("install_profile.json 里没有版本库列表，无法自动安装")
    # universal jar 落到 maven 路径（Forge 安装器装完就是这个文件名）；
    # 路径里的版本必须是完整版 1.12.2-14.23.5.2807，不能只写 14.23.5.2807
    full = f"{mcver}-{forge_ver}"
    for lib in vinfo["libraries"]:
        if (lib.get("name") or "").startswith("net.minecraftforge:forge:"):
            parts = lib["name"].split(":")
            if len(parts) >= 3 and parts[2]:
                full = parts[2]
            break
    rel = f"net/minecraftforge/forge/{full}/forge-{full}.jar"
    dest = paths.libraries_dir() / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(str(uni), str(dest))
    sha1 = hashlib.sha1(dest.read_bytes()).hexdigest()
    size = dest.stat().st_size
    for lib in vinfo["libraries"]:
        if (lib.get("name") or "").startswith("net.minecraftforge:forge:"):
            lib.pop("url", None)
            lib.pop("checksums", None)
            # 本地文件名保持 forge-<ver>.jar（老安装器的写法），但把 url 记成真实可下的
            # universal 地址，将来库被删/清空时还能自愈，不会再退到 libraries.minecraft.net
            ru = forge_universal_urls(rel)
            lib["downloads"] = {"artifact": {"path": rel, "url": (ru[0] if ru else ""),
                                            "sha1": sha1, "size": size}}
    raw_id = vinfo.get("id") or f"{mcver}-forge{forge_ver}"
    vinfo["id"] = raw_id
    vinfo.setdefault("inheritsFrom", mcver)
    if vinfo.get("jar") is None:
        vinfo.pop("jar", None)
    vdir = paths.versions_dir() / raw_id
    vdir.mkdir(parents=True, exist_ok=True)
    (vdir / f"{raw_id}.json").write_text(
        json.dumps(vinfo, ensure_ascii=False, indent=2), encoding="utf-8")
    shutil.rmtree(pdir, ignore_errors=True)
    return raw_id


# ---------------------------------------------------------------- Forge 自报版本
def class_int_constant(jar_path, class_name: str, field_name: str):
    """读 jar 里某个类的 static final int 常量（ConstantValue 属性），读不到返回 None。
    用来判断 Forge 到底把自己当成哪个版本（ForgeVersion.buildVersion）。"""
    try:
        with zipfile.ZipFile(str(jar_path)) as z:
            data = z.read(class_name)
    except Exception:  # noqa: BLE001
        return None
    try:
        pos = 8  # magic + minor + major 之后的常量池
        cp_count = struct.unpack(">H", data[pos:pos + 2])[0]
        pos += 2
        utf8, ints = {}, {}
        i = 1
        while i < cp_count:
            tag = data[pos]
            pos += 1
            if tag == 1:  # Utf8
                ln = struct.unpack(">H", data[pos:pos + 2])[0]
                pos += 2
                utf8[i] = data[pos:pos + ln].decode("utf-8", "replace")
                pos += ln
            elif tag == 3:  # Integer
                ints[i] = struct.unpack(">i", data[pos:pos + 4])[0]
                pos += 4
            elif tag in (7, 8, 16, 19, 20):  # Class/String/MethodType/Module/Package
                pos += 2
            elif tag == 15:  # MethodHandle
                pos += 3
            elif tag in (5, 6):  # Long/Double 占两个槽
                pos += 8
                i += 1
            elif tag in (9, 10, 11, 12, 17, 18):  # 各种 ref / Dynamic
                pos += 4
            else:  # 0 或未知 tag
                return None
            i += 1
        pos += 6  # access_flags / this / super
        nif = struct.unpack(">H", data[pos:pos + 2])[0]
        pos += 2 + 2 * nif
        nfields = struct.unpack(">H", data[pos:pos + 2])[0]
        pos += 2
        for _ in range(nfields):
            pos += 2  # access_flags
            name_idx = struct.unpack(">H", data[pos:pos + 2])[0]
            pos += 4  # name + descriptor
            nattr = struct.unpack(">H", data[pos:pos + 2])[0]
            pos += 2
            is_target = utf8.get(name_idx) == field_name
            value = None
            for _ in range(nattr):
                aname_idx = struct.unpack(">H", data[pos:pos + 2])[0]
                alen = struct.unpack(">I", data[pos + 2:pos + 6])[0]
                pos += 6
                if is_target and utf8.get(aname_idx) == "ConstantValue" and alen == 2:
                    value = ints.get(struct.unpack(">H", data[pos:pos + 2])[0])
                pos += alen
            if is_target:
                return value
    except Exception:  # noqa: BLE001
        return None
    return None


_FORGE_BUILD_CACHE = {}


# ---------------------------------------------------------------- NeoFabric
NEOFABRIC_LOADER_VERSION = "1.2.0"
NEOFABRIC_LOADER_SHA256 = "b6c5d9d1f27fc0da250fc96a5095ac68cedb99bf46d6bd45206e0dcb60171f23"
NEOFABRIC_LOADER_URLS = (
    "https://github.com/VyskoyeNebo/NeoFabric/releases/download/v1.2.0/neofabric-loader-1.2.0.jar",
    "https://gh-proxy.com/https://github.com/VyskoyeNebo/NeoFabric/releases/download/v1.2.0/neofabric-loader-1.2.0.jar",
    "https://ghfast.top/https://github.com/VyskoyeNebo/NeoFabric/releases/download/v1.2.0/neofabric-loader-1.2.0.jar",
)


def _sha256_of(path, chunk=1 << 20) -> str:
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(chunk), b""):
            h.update(block)
    return h.hexdigest()


def neofabric_loader_cache(progress=None) -> Path:
    """取 NeoFabric Loader jar：缓存命中且 SLA 正确直接用，否则 GitHub→镜像 逐个试。"""
    cache = paths.cache_dir()
    cache.mkdir(parents=True, exist_ok=True)
    dst = cache / f"neofabric-loader-{NEOFABRIC_LOADER_VERSION}.jar"
    if dst.exists() and _sha256_of(dst) == NEOFABRIC_LOADER_SHA256:
        return dst
    if dst.exists():
        try:
            dst.unlink()
        except OSError:
            pass
    last = None
    for u in NEOFABRIC_LOADER_URLS:
        try:
            net.download_sharded(u, dst, progress=progress, workers=6)
            if _sha256_of(dst) != NEOFABRIC_LOADER_SHA256:
                raise RuntimeError("SHA-256 校验失败，下载到的不是官方 jar")
            return dst
        except Exception as e:  # noqa: BLE001
            last = e
            log.warning("NeoFabric loader 下载失败 %s -> %s", u, e)
            try:
                dst.unlink()
            except OSError:
                pass
    raise RuntimeError(f"NeoFabric Loader 下载失败（GitHub 与镜像都不通）：{last}")


def install_neofabric(mcver: str, loader_ver: str = NEOFABRIC_LOADER_VERSION,
                      progress=None, set_text=None) -> str:
    """不跑官方安装器：直接按 loader jar 内 fabric-installer.json 生成版本 json。
    （官方安装器也只会做这件事，但它会再从 GitHub 下载一遍 40MB 的 loader，很慢）
    返回原始版本 id（neofabric-loader-<loader>-<mc>），UI 之后改名为标准名。"""
    import time
    import zipfile

    def say(t):
        if set_text:
            set_text(t)

    say("正在下载 NeoFabric Loader…")
    jar = neofabric_loader_cache(progress=progress)
    say("正在读取 NeoFabric 元数据…")
    with zipfile.ZipFile(str(jar)) as z:
        meta = json.loads(z.read("fabric-installer.json").decode("utf-8"))
    main = (meta.get("mainClass") or {}).get("client")
    if not main:
        raise RuntimeError("NeoFabric Loader 缺客户端 mainClass，安装包不完整")

    # 1) loader jar 放本地 libraries，启动时按文件直接过检
    loader_rel = (f"io/github/vyskoyenebo/neofabric-loader/{loader_ver}/"
                  f"neofabric-loader-{loader_ver}.jar")
    loader_dst = paths.libraries_dir() / loader_rel
    loader_dst.parent.mkdir(parents=True, exist_ok=True)
    if not loader_dst.exists() or loader_dst.stat().st_size != jar.stat().st_size:
        shutil.copy2(jar, loader_dst)
    loader_sha1 = net.sha1_of(jar)

    # 2) libraries = loader + intermediary + jar 内 common/client
    libs = [{"name": f"io.github.vyskoyenebo:neofabric-loader:{loader_ver}",
             "url": "https://github.com/VyskoyeNebo/NeoFabric/releases/download/v1.2.0/",
             "sha1": loader_sha1, "size": int(jar.stat().st_size)}]
    libs.append({"name": f"net.fabricmc:intermediary:{mcver}",
                 "url": "https://maven.fabricmc.net/"})
    for sec in ("client", "common"):
        for lib in ((meta.get("libraries") or {}).get(sec) or []):
            item = {k: lib[k] for k in ("name", "url", "md5", "sha1", "sha256", "size")
                    if lib.get(k) is not None}
            if item.get("name"):
                libs.append(item)

    # 3) 版本 json：继承原版；FabricMcEmu 让 KnotClient 找得到原版 classpath
    vid = f"neofabric-loader-{loader_ver}-{mcver}"
    now = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())
    major = 17 if mcver in ("1.20.1", "1.20.2", "1.20.3", "1.20.4") else 21
    vj = {"id": vid, "inheritsFrom": mcver, "type": "release",
          "releaseTime": now, "time": now, "mainClass": main,
          "arguments": {"game": [],
                        "jvm": ["-DFabricMcEmu= net.minecraft.client.main.Main "]},
          "libraries": libs,
          "javaVersion": {"component": "java-runtime-gamma", "majorVersion": major}}
    d = paths.versions_dir() / vid
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{vid}.json").write_text(json.dumps(vj, ensure_ascii=False, indent=2),
                                   encoding="utf-8")

    # 4) 先把依赖库补齐（loader 已在本地，其余走 fabric maven/BMCL）
    say("正在补全 NeoFabric 依赖库…")
    for lib in libs:
        try:
            ensure_library(lib)
        except Exception as e:  # noqa: BLE001
            log.warning("NeoFabric 依赖下载失败 %s: %s", lib.get("name"), e)
    return vid


# ---------------------------------------------------------------- NeoForge / Forge 安装器辅助
# 安装器要用的库全在 maven.neoforged.net，国内经常几十 KB/s 甚至直接卡死；
# MCL 这边等不到结果，只能拿到「json 有了、库没齐」的半成品实例，启动时
# 就会看到 neoforge / minecraft 模块 [MISSING] 加 NoSuchElementException。
# 所以安装器开跑之前，先按 install_profile.json 把这些库从国内镜像拉下来。
NEOFORGE_MIRRORS = (
    "https://mirror.zju.edu.cn/bmclapi/",
    "https://bmclapi2.bangbang93.com/maven/",
)
_MAVEN_PREFIXES = (
    "https://maven.neoforged.net/releases/",
    "https://maven.minecraftforge.net/",
    "https://libraries.minecraft.net/",
)


def installer_profile(jar) -> dict:
    """读安装器 jar 里的 install_profile.json（NeoForge / Forge 通用格式）。"""
    with zipfile.ZipFile(str(jar)) as z:
        return json.loads(z.read("install_profile.json").decode("utf-8"))


def installer_profile_libraries(jar) -> list:
    """install_profile 里列出的全部库：[(name, artifact_dict), ...]"""
    out = []
    for lib in installer_profile(jar).get("libraries") or []:
        art = (lib.get("downloads") or {}).get("artifact") or {}
        if art.get("path"):
            out.append((lib.get("name") or "", art))
    return out


def seed_installer_libraries(jar, progress=None, set_text=None) -> int:
    """预下载安装器依赖（镜像优先），返回真正下载的个数。

    已有且大小对得上的文件直接跳过，所以重复安装/重试不会重复下载。
    """
    items = installer_profile_libraries(jar)
    total = len(items)
    got = 0
    for i, (name, art) in enumerate(items):
        rel = art["path"].replace("\\", "/")
        dest = paths.libraries_dir() / rel
        if progress:
            progress(f"预下载安装器依赖 {i + 1}/{total}", i, total)
        if set_text and i % 4 == 0:
            set_text(f"预下载安装器依赖 {i + 1}/{total}：{name}")
        size = art.get("size")
        if dest.exists() and dest.stat().st_size > 0:
            if not size or dest.stat().st_size == size:
                continue
        url = art.get("url") or ""
        rel_m = url
        for pref in _MAVEN_PREFIXES:
            if rel_m.startswith(pref):
                rel_m = rel_m[len(pref):]
                break
        urls = [m + rel_m for m in NEOFORGE_MIRRORS] if rel_m else []
        if url:
            urls.append(url)
        last = None
        for u in urls:
            try:
                net.download(u, dest, sha1=art.get("sha1"))
                got += 1
                break
            except Exception as e:  # noqa: BLE001
                last = e
        else:
            log.warning("安装器依赖下载失败 %s: %s", rel, last)
    return got


def neoforge_processor_outputs(ver: str) -> list:
    """NeoForge 安装器 processor 阶段才会生成的两个 jar（不在任何 json 的库里）。"""
    base = f"net/neoforged/neoforge/{ver}"
    return [
        (f"neoforge-{ver}-universal.jar", f"{base}/neoforge-{ver}-universal.jar"),
        (f"neoforge-{ver}-client.jar", f"{base}/neoforge-{ver}-client.jar"),
    ]


def maven_coord_to_path(coord: str) -> str:
    """net.neoforged:neoforge:1.0:client -> net/neoforged/neoforge/1.0/neoforge-1.0-client.jar"""
    parts = coord.split(":")
    if len(parts) < 3:
        return ""
    group, art, ver = parts[0].replace(".", "/"), parts[1], parts[2]
    cls = "-" + parts[3] if len(parts) > 3 and parts[3] else ""
    return f"{group}/{art}/{ver}/{art}-{ver}{cls}.jar"


def _neoforge_expected_files(ver: str, jar=None) -> list:
    """按安装器 install_profile 推出这次安装「必须存在」的文件（相对 libraries）。"""
    if jar is None:
        return [rel for _, rel in neoforge_processor_outputs(ver)]
    try:
        prof = installer_profile(jar)
    except Exception:  # noqa: BLE001
        return [rel for _, rel in neoforge_processor_outputs(ver)]
    want = []
    for lib in prof.get("libraries") or []:
        art = (lib.get("downloads") or {}).get("artifact") or {}
        name = lib.get("name") or ""
        if name.startswith(f"net.neoforged:neoforge:{ver}:") and art.get("path"):
            want.append(art["path"].replace("\\", "/"))
    patched = ((prof.get("data") or {}).get("PATCHED") or {})
    coord = patched.get("client") if isinstance(patched, dict) else None
    if isinstance(coord, str) and coord.startswith("[") and coord.endswith("]"):
        p = maven_coord_to_path(coord[1:-1])
        if p:
            want.append(p)
    return want or [rel for _, rel in neoforge_processor_outputs(ver)]


def neoforge_missing_parts(ver: str, fid: str = "", jar=None) -> list:
    """安装收尾自检：NeoForge 该有的东西缺了哪些（返回给人看的中文列表）。"""
    miss = []
    for rel in _neoforge_expected_files(ver, jar):
        p = paths.libraries_dir() / rel
        if not p.exists() or p.stat().st_size == 0:
            miss.append(f"libraries/{rel}")
    if fid:
        jf = paths.versions_dir() / fid / f"{fid}.json"
        if not jf.exists():
            miss.append(f"versions/{fid}/{fid}.json")
    return miss


def missing_library_files(vj: dict) -> list:
    """版本 json 里声明、但磁盘上没有（或 0 字节）的库，返回相对路径列表。"""
    miss = []
    for lib in vj.get("libraries", []):
        if not rule_allows(lib.get("rules")):
            continue
        _, _, rel = lib_download_info(lib)
        if not rel:
            continue
        p = paths.libraries_dir() / rel
        if not p.exists() or p.stat().st_size == 0:
            miss.append(rel)
    return miss


def neoforge_version_of(vj: dict) -> str:
    """从 --fml.neoForgeVersion 参数里取 NeoForge 版本（1.20.5+ 的官方写法）。"""
    args = (vj.get("arguments") or {}).get("game") or []
    flat = []
    for entry in args:
        if isinstance(entry, list):
            flat.extend(str(x) for x in entry)
        elif isinstance(entry, str):
            flat.append(entry)
    for i, a in enumerate(flat):
        if a == "--fml.neoForgeVersion" and i + 1 < len(flat):
            return flat[i + 1]
        if a.startswith("--fml.neoForgeVersion="):
            return a.split("=", 1)[1]
    return ""


def ensure_neoforge_parts(vj: dict) -> list:
    """NeoForge 安装器才产出的 jar（不在版本 json 的库里）。

    universal 是纯 maven 包，缺了能从镜像补；client 是 processor 现场生成的，
    补不了，只能提示重装。
    """
    ver = neoforge_version_of(vj)
    if not ver:
        return []
    notes = []
    for label, rel in neoforge_processor_outputs(ver):
        dest = paths.libraries_dir() / rel
        if dest.exists() and dest.stat().st_size > 0:
            continue
        if label.endswith("-universal.jar"):
            urls = [m + rel for m in NEOFORGE_MIRRORS]
            urls.append("https://maven.neoforged.net/releases/" + rel)
            for u in urls:
                try:
                    net.download(u, dest)
                    notes.append(f"已补上 {label}")
                    break
                except Exception:  # noqa: BLE001
                    continue
            else:
                notes.append(f"缺 {label}")
        else:
            notes.append(f"缺 {label}（安装器 processor 产物，只能重装一次 NeoForge 才有）")
    return notes


# ------------------------------------------------------- 老加载器（Ornithe / NilLoader）
NILLOADER_VERSION = "1.3.5"
# NilLoader 已从 GitHub 迁到 self-hosted 的 git.sleeping.town（国内经常连不上），
# 旧 GitHub 地址留作兜底（老版本 tag 仍在的部分镜像/缓存可能还能命中）
NILLOADER_URLS = (
    "https://git.sleeping.town/Nil/NilLoader/releases/download/{v}/NilLoader-{v}.jar",
    "https://github.com/exaskye/NilLoader/releases/download/{v}/NilLoader-{v}.jar",
    "https://github.com/unascribed/NilLoader/releases/download/{v}/NilLoader-{v}.jar",
)


def install_ornithe(mcver: str, entry: dict, progress=None, set_text=None) -> str:
    """Ornithe（1.0–1.14.4 的 Fabric 分支）没有官方 installer CLI，
    但 meta 的 launcherMeta 给全了依赖库和主类，直接生成版本 json 就等价于装好。"""
    import time

    from . import content as _content

    def say(t):
        if set_text:
            set_text(t)

    entry = entry or {}
    loader = entry.get("loader") or {}
    lv = str(loader.get("version") or "").strip()
    if not lv:
        raise RuntimeError("Ornithe 没有发布这个游戏版本的加载器")
    meta = entry.get("launcherMeta") or {}
    main = (meta.get("mainClass") or {}).get("client")
    if not main:
        raise RuntimeError("Ornithe meta 里没有客户端 mainClass，无法生成版本")

    libs = []
    if loader.get("maven"):
        libs.append({"name": loader["maven"], "url": _content.ORNITHE_MAVEN})
    cal = entry.get("calamus") or {}
    if cal.get("maven"):
        libs.append({"name": cal["maven"], "url": _content.ORNITHE_MAVEN})
    ml = meta.get("libraries") or {}
    for sec in ("client", "common"):
        for lib in (ml.get(sec) or []):
            item = {k: lib[k] for k in ("name", "url", "md5", "sha1", "sha256", "size")
                    if lib.get(k) is not None}
            if item.get("name") and item not in libs:
                libs.append(item)

    vid = f"ornithe-loader-{lv}-{mcver}"
    now = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())
    vj = {"id": vid, "inheritsFrom": mcver, "type": "release",
          "releaseTime": now, "time": now, "mainClass": main,
          # mclJvm 而不是 arguments：老版本原版 json 用 minecraftArguments，
          # 加了 arguments 会把原版游戏参数和 natives 路径挤掉
          "mclJvm": ["-DFabricMcEmu= net.minecraft.client.main.Main "],
          "libraries": libs}
    d = paths.versions_dir() / vid
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{vid}.json").write_text(json.dumps(vj, ensure_ascii=False, indent=2), encoding="utf-8")

    say("正在补全 Ornithe 依赖库…")
    for lib in libs:
        try:
            ensure_library(lib)
        except Exception as e:  # noqa: BLE001
            log.warning("Ornithe 依赖下载失败 %s: %s", lib.get("name"), e)
    return vid


def install_nilloader(mcver: str, ver: str = NILLOADER_VERSION,
                      progress=None, set_text=None) -> str:
    """NilLoader 是 java agent（兼容任何能改 JVM 参数的启动器）：
    jar 放进本启动器的 libraries，再用 mclJvm 加 -javaagent 指过去。"""
    import time

    def say(t):
        if set_text:
            set_text(t)

    ver = str(ver or NILLOADER_VERSION).strip()
    if ver[:1] in ("v", "V"):
        ver = ver[1:]
    rel = f"mcl/nilloader/NilLoader/{ver}/NilLoader-{ver}.jar"
    dst = paths.libraries_dir() / rel
    dst.parent.mkdir(parents=True, exist_ok=True)
    if not dst.exists() or dst.stat().st_size < 2048:
        say("正在下载 NilLoader…")
        last = None
        for tpl in NILLOADER_URLS:
            try:
                net.download(tpl.format(v=ver), dst, progress=progress)
                break
            except Exception as e:  # noqa: BLE001
                last = e
                log.warning("NilLoader 下载失败 %s: %s", tpl.format(v=ver), e)
                try:
                    dst.unlink()
                except OSError:
                    pass
        else:
            raise RuntimeError(
                "NilLoader 官方 jar 现在放在 git.sleeping.town（国内网络经常连不上），自动下载失败：%s\n"
                "手动办法：下载 NilLoader-%s.jar 放到\n%s\n然后再点一次「安装」即可完成。"
                % (last, ver, dst))
    if dst.stat().st_size < 2048:
        raise RuntimeError("NilLoader jar 下载不完整，请稍后重试")

    vid = f"nilloader-{ver}-{mcver}"
    now = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())
    vj = {"id": vid, "inheritsFrom": mcver, "type": "release",
          "releaseTime": now, "time": now,
          "mclJvm": [f"-javaagent:${{library_directory}}/{rel}"]}
    d = paths.versions_dir() / vid
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{vid}.json").write_text(json.dumps(vj, ensure_ascii=False, indent=2), encoding="utf-8")
    return vid


def forge_reported_build(jar_path) -> int:
    """Forge jar 自报的 build 号（ForgeVersion.buildVersion）。
    Forge 有几版构建把版本号编译丢了（例如 1.12.2 的 14.23.5.2856，
    自报 14.23.5.0），会让要求 forge >= 2807 的模组直接拒绝加载。"""
    key = str(jar_path)
    if key not in _FORGE_BUILD_CACHE:
        _FORGE_BUILD_CACHE[key] = class_int_constant(
            jar_path, "net/minecraftforge/common/ForgeVersion.class", "buildVersion")
    return _FORGE_BUILD_CACHE[key]
