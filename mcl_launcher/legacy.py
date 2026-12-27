# -*- coding: utf-8 -*-
"""「以前加载器」：给老版本用的那些加载器/加载方式的元信息。

现在的加载器（Forge / NeoForge / Fabric / Quilt …）在加载器安装页有版本列表、
能一键查版本并安装；下面这几个只服务老版本，官方基本没有统一的版本查询接口，
所以这里只负责两件事：
  1. 记住每个加载器支持哪些游戏版本（用来在界面上标「这个版本可用」）；
  2. 记住各自的官网/安装页，方便点开手动装。
"""

# support 里的 mc_min/mc_max 是闭区间；only 是精确匹配的版本号（小写）
LEGACY_LOADERS = [
    {
        "key": "babric",
        "name": "Babric",
        "short": "Babric",
        "kind": "fabric",
        "support": "Beta 1.7.3",
        "only": ["b1.7.3"],
        "url": "https://babric.github.io/",
        "note": "给 Beta 1.7.3 用的 Fabric 分支，装法和 Fabric 一样",
    },
    {
        "key": "ornithe",
        "name": "Ornithe",
        "short": "Ornithe",
        "kind": "fabric",
        "support": "1.0 – 1.14.4",
        "mc_min": "1.0",
        "mc_max": "1.14.4",
        "url": "https://ornithemc.net/",
        "note": "给老版本用的 Fabric 分支，1.0 到 1.14.4 都有对应版本",
    },
    {
        "key": "rift",
        "name": "Rift",
        "short": "Rift",
        "kind": "jar",
        "support": "1.13 – 1.13.2",
        "mc_min": "1.13",
        "mc_max": "1.13.2",
        "url": "https://www.curseforge.com/minecraft/mc-mods/rift",
        "note": "1.13 时代的小型加载器，后来被 Fabric 取代",
    },
    {
        "key": "nilloader",
        "name": "NilLoader",
        "short": "Nil",
        "kind": "jar",
        "support": "1.0 – 1.12.2",
        "mc_min": "1.0",
        "mc_max": "1.12.2",
        "url": "https://github.com/unascribed/NilLoader",
        "note": "轻量加载器，jar 丢进 mods 就能加载其它 NilMod",
    },
    {
        "key": "modloader",
        "name": "Risugami's ModLoader",
        "short": "ModLoader",
        "kind": "jar",
        "support": "1.0 – 1.6.2",
        "mc_min": "1.0",
        "mc_max": "1.6.2",
        "url": "https://www.minecraftforum.net/forums/mapping-and-modding-java-edition/minecraft-mods/1274224-risus-mods",
        "note": "最老的加载器，1.6 以后被 Forge 取代",
    },
]

BY_KEY = {d["key"]: d for d in LEGACY_LOADERS}


def _parse(mc):
    """把版本号转成可比较的元组；Beta/Alpha 这类带前缀的返回 None（只按 only 精确匹配）。"""
    if not mc:
        return None
    s = str(mc).strip().lower()
    if s[:1] in ("b", "a") and s[1:2].isdigit():
        return None
    parts = []
    for p in s.split("."):
        num = ""
        for ch in p:
            if ch.isdigit():
                num += ch
            else:
                break
        if not num:
            break
        parts.append(int(num))
        if len(parts) == 3:
            break
    return tuple(parts) if parts else None


def _cmp(a, b):
    n = max(len(a), len(b))
    a = tuple(a) + (0,) * (n - len(a))
    b = tuple(b) + (0,) * (n - len(b))
    return (a > b) - (a < b)


def matches(loader, mc) -> bool:
    """这个加载器是否支持该游戏版本。"""
    key = loader["key"] if isinstance(loader, dict) else str(loader)
    d = BY_KEY.get(key)
    if not d:
        return False
    s = str(mc or "").strip().lower()
    if not s:
        return False
    if d.get("only"):
        return s in d["only"]
    v = _parse(s)
    lo = _parse(d.get("mc_min"))
    hi = _parse(d.get("mc_max"))
    if v is None or lo is None or hi is None:
        return False
    return _cmp(v, lo) >= 0 and _cmp(v, hi) <= 0


def for_version(mc):
    """该版本可用的老加载器列表（按 LEGACY_LOADERS 顺序）。"""
    return [d for d in LEGACY_LOADERS if matches(d, mc)]


def names_for(mc, limit=3):
    """给版本列表用的短标注，例如「Nil、ModLoader」。"""
    got = [d.get("short") or d["name"] for d in for_version(mc)]
    if not got:
        return ""
    if len(got) > limit:
        return "、".join(got[:limit]) + " 等"
    return "、".join(got)
