# -*- coding: utf-8 -*-
"""MCL 启动器 - 版本清单与分类"""
import json
import logging
import re
import time
from typing import List

from . import paths
from . import net

log = logging.getLogger("mcl.manifest")

MANIFEST_URLS = [
    "https://piston-meta.mojang.com/mc/game/version_manifest_v2.json",
    "https://bmclapi2.bangbang93.com/mc/game/version_manifest_v2.json",
]
MANIFEST_MAX_AGE = 3600  # 缓存 1 小时

# 愚人节版本(已知清单)
APRIL_FOOLS = {
    "15w14a", "1.RV-Pre1", "3D Shareware v1.34", "20w14infinite",
    "22w13oneblockatatime", "23w13a_or_b", "24w14potato",
    "2.0", "Minecraft 4D", "25w14craftmine", "26w14a",
}
_APRIL_HINT = re.compile(r"(potato|shareware|craftmine|oneblock|or_b|infinite|RV-Pre)", re.I)

# 愚人节版本一句话简介（按截图内的官方说明填）
APRIL_BLURB = {
    "26w14a": "为什么需要物品栏？让方块们跟着你走吧！",
    "25w14craftmine": "你可以合成任何东西——包括合成你的世界！",
    "24w14potato": "愚人马铃薯一直都被大家忽视和低估，于是我们超级加强了它！",
    "23w13a_or_b": "研究表明：玩家喜欢作出选择——越多越好！",
    "22w13oneblockatatime": "一次一个方块更新！迎接全新的挖掘、合成与骑乘玩法吧！",
    "20w14infinite": "我们加入了 20 亿个新的维度，让无限的想象变成现实！",
    "3D Shareware v1.34": "我们从地下家的废墟里找到了这个开发于 1994 年的杰作！",
    "1.RV-Pre1": "是时候将现代科技带入 Minecraft 了！",
    "15w14a": "作为一款全年龄向的游戏，我们需要和平，需要爱与拥抱。",
}


def _fresh_enough(force: bool) -> bool:
    p = paths.manifest_cache_path()
    if force or not p.exists():
        return False
    try:
        return time.time() - p.stat().st_mtime < MANIFEST_MAX_AGE
    except OSError:
        return False


def fetch_manifest(force: bool = False) -> dict:
    """获取官方版本清单(带缓存与镜像回退)。"""
    cache = paths.manifest_cache_path()
    if _fresh_enough(force):
        try:
            with open(cache, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:  # noqa: BLE001
            log.warning("缓存清单读取失败: %s", e)

    last = None
    for url in MANIFEST_URLS:
        try:
            data = net.get_json(url, timeout=30)
            cache.parent.mkdir(parents=True, exist_ok=True)
            with open(cache, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
            return data
        except Exception as e:  # noqa: BLE001
            last = e
            log.warning("清单下载失败 %s -> %s", url, e)
    # 网络失败时尝试旧缓存
    if cache.exists():
        with open(cache, "r", encoding="utf-8") as f:
            return json.load(f)
    raise last


def is_april_fools(entry: dict) -> bool:
    vid = entry.get("id", "")
    if vid in APRIL_FOOLS:
        return True
    return bool(_APRIL_HINT.search(vid))


def classify(entry: dict) -> str:
    """返回分栏：release / snapshot / old / april"""
    if is_april_fools(entry):
        return "april"
    t = entry.get("type", "")
    if t == "release":
        return "release"
    if t == "snapshot":
        return "snapshot"
    if t in ("old_alpha", "old_beta"):
        return "old"
    return "snapshot"


TAB_NAMES = {
    "release": "正式版",
    "snapshot": "预览版",
    "old": "远古版",
    "april": "愚人节版",
}


def list_versions(manifest: dict) -> List[dict]:
    return manifest.get("versions", [])


def versions_by_tab(manifest: dict, tab: str) -> List[dict]:
    out = [v for v in list_versions(manifest) if classify(v) == tab]
    out.sort(key=lambda v: v.get("releaseTime", ""), reverse=True)
    return out


def latest_release(manifest: dict) -> dict:
    latest = manifest.get("latest", {})
    rid = latest.get("release")
    for v in list_versions(manifest):
        if v.get("id") == rid:
            return v
    return {}


def latest_snapshot(manifest: dict) -> dict:
    latest = manifest.get("latest", {})
    sid = latest.get("snapshot")
    for v in list_versions(manifest):
        if v.get("id") == sid:
            return v
    return {}


def version_url(entry: dict) -> str:
    return entry.get("url", "")


def version_family(vid: str) -> str:
    """从版本 id 提取家族名，如 1.21.8 -> 1.21；26.3 -> 26；b1.7.3 -> b1.7"""
    m = re.match(r"^(\d+\.\d+)", vid)
    if m:
        return m.group(1)
    m = re.match(r"^(b\d+\.\d+|c0\.\d+[a-z]?)", vid, re.I)
    if m:
        return m.group(1)
    return vid.split("-")[0]


def distinct_families(manifest: dict, tab: str, limit: int = 40) -> List[str]:
    fams = []
    seen = set()
    for v in versions_by_tab(manifest, tab):
        f = version_family(v.get("id", ""))
        if f not in seen:
            seen.add(f)
            fams.append(f)
        if len(fams) >= limit:
            break
    return fams


def distinct_java_versions(manifest: dict, limit: int = 400) -> List[int]:
    """从清单中统计各版本要求的 Java 主版本号。"""
    out = set()
    # 最近 400 个版本足够覆盖当前要求
    for v in list_versions(manifest)[:limit]:
        vid = v.get("id", "")
        try:
            vj = net.get_json(v["url"], timeout=20)
            jv = vj.get("javaVersion", {})
            major = jv.get("majorVersion")
            if major:
                out.add(int(major))
        except Exception:  # noqa: BLE001
            continue
    if not out:
        out = {8, 17, 21, 25}
    return sorted(out)
