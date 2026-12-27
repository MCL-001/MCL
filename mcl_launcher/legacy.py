# -*- coding: utf-8 -*-
"""「以前加载器」：给老版本用的那些加载器/加载方式的元信息。

现在的加载器（Forge / NeoForge / Fabric / Quilt …）在加载器安装页有版本列表、
能一键查版本并安装；下面这几个只服务老版本，这里负责四件事：
  1. 记住每个加载器支持哪些游戏版本（用来在界面上标「这个版本可用」）；
  2. 记住图标 key（对应 content.LOADER_ICONS）；
  3. 标明能不能一键装：install="auto" 的走启动器自动安装（Ornithe 有 meta、
     NilLoader 是 java agent），install="manual" 的给出官方手动步骤；
  4. 记住官网，方便点开手动装。
"""

# support 里的 mc_min/mc_max 是闭区间；only 是精确匹配的版本号（小写）
# install: "auto" = 启动器能一键装；"manual" = 只有官方手动装法，点「安装」给出步骤
LEGACY_LOADERS = [
    {
        "key": "babric",
        "name": "Babric",
        "short": "Babric",
        "kind": "fabric",
        "support": "Beta 1.7.3",
        "only": ["b1.7.3"],
        "install": "manual",
        "url": "https://babric.github.io/",
        "note": "给 Beta 1.7.3 用的 Fabric 分支，编译/加载器都是自己的 fork",
        "steps": "Babric 官方只放出工具链（loader、barn、Merger 的 fork），没有版本查询接口，"
                 "也没有能离线写版本 json 的安装器，所以这里没法一键装。\n\n"
                 "手动装法：\n"
                 "1. 打开 babric.github.io，按文档生成 b1.7.3 的 babric 环境"
                 "（它自己的 fabric-loader fork + intermediary）；\n"
                 "2. 把 Modrinth 上标 babric 的模组放进 mods。",
    },
    {
        "key": "ornithe",
        "name": "Ornithe",
        "short": "Ornithe",
        "kind": "fabric",
        "support": "1.0 – 1.14.4",
        "mc_min": "1.0",
        "mc_max": "1.14.4",
        "install": "auto",
        "url": "https://ornithemc.net/",
        "note": "给老版本用的 Fabric 分支，1.0 到 1.14.4 都有对应版本，可一键装",
    },
    {
        "key": "rift",
        "name": "Rift",
        "short": "Rift",
        "kind": "jar",
        "support": "1.13 – 1.13.2",
        "mc_min": "1.13",
        "mc_max": "1.13.2",
        "install": "manual",
        "url": "https://github.com/DimensionalDevelopment/Rift/releases",
        "note": "1.13 时代的小型加载器，只有 jar，后来被 Fabric 取代",
        "steps": "Rift 只发布 jar（GitHub Releases 上的 Rift-<版本>.jar），"
                 "官方装法就是把这个 jar 放进实例的 mods 文件夹。\n\n"
                 "手动装法：\n"
                 "1. 在下载页这个加载器的下拉里选一个版本（取不到列表时选「手动安装步骤」），"
                 "点左下角「下载游戏」，原版会装好，这里会打开对应版本的下载页；\n"
                 "2. 下载 Rift-<版本>.jar，放进 .minecraft/mods。",
    },
    {
        "key": "nilloader",
        "name": "NilLoader",
        "short": "Nil",
        "kind": "jar",
        "support": "1.0 – 1.12.2",
        "mc_min": "1.0",
        "mc_max": "1.12.2",
        "install": "auto",
        "url": "https://github.com/unascribed/NilLoader",
        "note": "轻量加载器（java agent），可一键装；官方 jar 在 git.sleeping.town，国内连不上时可手动放",
        "note2": "jar 路径：libraries/mcl/nilloader/NilLoader/<版本>/NilLoader-<版本>.jar",
    },
    {
        "key": "modloader",
        "name": "Risugami's ModLoader",
        "short": "ModLoader",
        "kind": "jar",
        "support": "1.0 – 1.6.2",
        "mc_min": "1.0",
        "mc_max": "1.6.2",
        "install": "manual",
        "url": "https://www.minecraftforum.net/forums/mapping-and-modding-java-edition/minecraft-mods/1274224-risus-mods",
        "note": "最老的加载器，1.6 以后被 Forge 取代",
        "steps": "ModLoader 早于「独立版本 json」这套机制：官方只给 zip，"
                 "要把里面的补丁类文件覆盖进 minecraft.jar，没有可自动化的接口。\n\n"
                 "手动装法：\n"
                 "1. 在官网按游戏版本下载 ModLoader.zip；\n"
                 "2. 解压后把里面的 .class 覆盖进该版本的 minecraft.jar；\n"
                 "3. 再把支持 ModLoader 的模组解压进 jar 或放进 mods。",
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
