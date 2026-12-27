# -*- coding: utf-8 -*-
"""MCL 启动器 - 内容下载：Modrinth(模组/整合包/数据包/资源包/光影) + 整合包安装 + CurseForge"""
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.parse
import zipfile
from pathlib import Path

from . import net, oscompat, paths

log = logging.getLogger("mcl.content")

MODRINTH_API = "https://api.modrinth.com/v2"

# Modrinth 只有英文索引，常见中文词自动映射英文同义词，否则中文搜不到
SEARCH_SYNONYMS = {
    "x光": "xray", "x光透视": "xray", "透视": "xray",
    "x-ray": "xray", "x ray": "xray", "矿透": "xray", "穿墙": "xray", "x光包": "xray",
    "小地图": "minimap", "光影": "shader", "皮肤": "skin",
    "汉化": "chinese", "中文": "chinese", "背包": "backpack",
    "鞘翅": "elytra", "物品栏": "inventory", "成就": "advancement",
    "伤害显示": "damage", "血条": "health", "药水": "potion",
    "地形生成": "worldgen", "矿石": "ore", "传送": "teleport",
    "飞行": "elytra", "家具": "furniture", "武器": "weapon",
}


def synonym_query(q: str) -> str:
    """中文/别名 → 英文检索词（大小写不敏感），没命中就原样返回。
    CurseForge 与 Modrinth 都走这里，否则「X光」只会被字面搜索，两个平台都搜不到东西。"""
    s = (q or "").strip()
    if not s:
        return ""
    return SEARCH_SYNONYMS.get(s) or SEARCH_SYNONYMS.get(s.lower()) or s

# 各分栏对应的 Modrinth 项目类型
TYPE_MAP = {
    "mod": "mod",
    "modpack": "modpack",
    "datapack": "datapack",
    "resourcepack": "resourcepack",
    "shader": "shader",
}
# 模组分栏的加载器选项(类型过滤)
LOADER_OPTIONS = {
    "mod": ["", "forge", "liteloader", "fabric", "neoforge"],
    "modpack": ["", "forge", "fabric", "neoforge"],
    "datapack": [""],
    "resourcepack": ["", "fabric", "optifine"],
    "shader": ["", "optifine", "iris"],
}
LOADER_LABELS = {
    "fabric": "Fabric", "forge": "Forge", "neoforge": "NeoForge",
    "quilt": "Quilt", "optifine": "OptiFine", "liteloader": "LiteLoader",
    "neofabric": "NeoFabric", "iris": "Iris", "": "全部",
}

# 内容分类（PCL 风格中文类型下拉）。前段为加载器，后段为 Modrinth 分类
CATEGORY_OPTIONS = {
    "mod": ["世界元素", "科技", "游戏机制", "运输", "仓储", "魔法", "冒险", "幻想", "装饰",
            "生物", "实用", "装备与工具", "性能优化", "服务器", "支持库", "Mod相关", "创造模式", "信息显示"],
    "modpack": ["多人", "性能优化", "硬核", "战斗", "任务", "科技", "魔法", "冒险", "探索",
                "小游戏", "科幻", "空岛", "原版改良", "FTB", "基于地图", "轻量整合", "大型整合"],
    "datapack": ["战斗", "实用", "改良", "鬼畜", "含实体", "含声音", "含模型", "兼容Mod"],
    "resourcepack": ["原版风", "幻想风", "写实风", "半写实风", "卡通风", "现代风", "中世纪", "蒸汽朋克",
                     "主题化", "简洁", "装饰", "战斗", "实用", "改良", "鬼畜",
                     "含实体", "含声音", "含字体", "含模型", "含语言", "含UI",
                     "16x", "32x", "48x", "64x", "128x", "256x", "512x或更高"],
    "shader": ["原版风", "幻想风", "写实风", "半写实风", "卡通风",
               "彩色光照", "路径追踪", "PBR", "反射",
               "极低", "低", "中", "高", "原版可用", "Iris", "OptiFine"],
}
# 中文分类 → Modrinth categories 标签（搜不到的映射会在搜索时忽略该分类，避免空结果）
CATEGORY_MAP = {
    "世界元素": "worldgen", "科技": "technology", "游戏机制": "game-mechanics",
    "运输": "transportation", "仓储": "storage", "魔法": "magic", "冒险": "adventure",
    "幻想": "fantasy", "装饰": "decoration", "生物": "mobs", "实用": "utility",
    "装备与工具": "equipment", "性能优化": "optimization", "服务器": "server",
    "支持库": "library", "创造模式": "creation", "信息显示": "social",
    "多人": "multiplayer", "硬核": "hardcore", "战斗": "combat", "任务": "quests",
    "探索": "exploration", "小游戏": "minigame", "科幻": "sci-fi", "空岛": "skyblock",
    "原版改良": "vanilla-plus", "FTB": "ftb", "基于地图": "map-based",
    "轻量整合": "light", "大型整合": "heavy",
    "改良": "optimization", "鬼畜": "cursed",
    "含实体": "entities", "含声音": "sounds", "含字体": "font", "含模型": "models",
    "含语言": "language", "含UI": "hud", "含兼容Mod": "compatibility",
    "原版风": "vanilla", "幻想风": "fantasy", "写实风": "realistic", "半写实风": "semi-realistic",
    "卡通风": "cartoony", "现代风": "modern", "中世纪": "medieval", "蒸汽朋克": "steampunk",
    "主题化": "themed", "简洁": "simple",
    "彩色光照": "colored-lighting", "路径追踪": "path-tracing", "PBR": "pbr", "反射": "reflective",
    "极低": "potato", "低": "low", "中": "medium", "高": "high",
    "原版可用": "vanilla", "Iris": "iris", "OptiFine": "optifine",
    "16x": "16x", "32x": "32x", "48x": "48x", "64x": "64x", "128x": "128x",
    "256x": "256x", "512x或更高": "512x",
}

# CurseForge 分类 classId（实测：12=资源包、6552=光影包）
CURSE_CLASS = {"mod": 6, "modpack": 4471, "resourcepack": 12, "datapack": 6945, "shader": 6552}
CURSE_API = "https://api.curseforge.com/v1"
# 免密钥通道：PCL2 同款国内镜像（代理 CurseForge 官方 API，无需密钥，且顺带加速 CDN）
CURSE_MIRROR = "https://mod.mcimirror.top/curseforge/v1"
_CF_CDN_HOSTS = ("edge.forgecdn.net", "mediafilez.forgecdn.net", "media.forgecdn.net")
# 免密钥 CurseForge 通道：CFWidget（项目信息）+ CurseForge 文件 CDN 直链（下载）
CFW_API = "https://api.cfwidget.com"
CFW_CDN = "https://mediafilez.forgecdn.net/files"


def _cf_target(api_key: str):
    """有密钥走官方 API，无密钥走 PCL 同款镜像（base_url, headers）。"""
    if api_key:
        return CURSE_API, {"x-api-key": api_key}
    return CURSE_MIRROR, {}


def _cf_cdn(url: str) -> str:
    """下载地址统一走镜像 CDN（国内更快，且不需要密钥）。"""
    if not url:
        return url
    for host in _CF_CDN_HOSTS:
        if host in url:
            return url.replace("https://" + host, "https://mod.mcimirror.top").replace("http://" + host, "https://mod.mcimirror.top")
    return url


def cfw_file_url(file_id, file_name) -> str:
    """按 CurseForge 文件 ID 拼 CDN 直链（免密钥可下载）。"""
    s = str(file_id)
    if len(s) <= 3:
        return ""
    return f"{CFW_CDN}/{s[:-3]}/{s[-3:]}/{urllib.parse.quote(file_name)}"


def cfwidget_project(slug: str) -> dict:
    """CFWidget 免密钥：按 CurseForge 项目 slug 取详情与最新文件（无全文搜索）。"""
    slug = (slug or "").strip().lower()
    if not slug or " " in slug:
        raise ContentError("请输入 CurseForge 项目名（英文短横线形式，如 sodium）")
    data = net.get_json(f"{CFW_API}/minecraft/mc-mods/{slug}", timeout=8)
    dl = data.get("download") or {}
    fname = dl.get("name") or dl.get("display") or "download.jar"
    fid = dl.get("id")
    members = data.get("members") or []
    author = ""
    if isinstance(members, list) and members and isinstance(members[0], dict):
        author = members[0].get("username", "")
    categories = []
    for c in (data.get("categories") or []):
        categories.append(c.get("name", "") if isinstance(c, dict) else str(c))
    vers = []
    for fi in (data.get("files") or [])[:100]:
        if not isinstance(fi, dict) or not fi.get("id"):
            continue
        vers.append({
            "version_number": (fi.get("display") or "v%d" % fi.get("id")),
            "game_versions": list(fi.get("versions") or []),
            "loaders": list(fi.get("loaders") or []) if isinstance(fi.get("loaders"), list) else [],
            "url": cfw_file_url(fi.get("id"), fi.get("name") or fi.get("display") or "download.jar"),
            "filename": fi.get("name") or fi.get("display") or "download.jar",
            "sha1": None,
            "size": fi.get("size"),
            "date": (fi.get("uploaded_at") or "")[:10],
            "file_id": fi.get("id"),
        })
    return {
        "project_id": str(data.get("id", slug)),
        "slug": slug,
        "title": data.get("title") or data.get("name") or slug,
        "description": (data.get("summary") or "")[:180],
        "author": author,
        "downloads": (data.get("downloads") or {}).get("total", 0),
        "loaders": [],
        "versions": [str(v) for v in (data.get("versions") or [])],
        "game_versions": [str(v) for v in (data.get("versions") or [])],
        "project_type": "mod",
        "date": (data.get("created_at") or "")[:10],
        "source": "curseforge",
        "cfw": 1,
        "file_id": fid,
        "file_name": fname,
        "cfw_versions": vers,
    }


class ContentError(Exception):
    pass


# ---------------------------------------------------------------- Modrinth
def modrinth_search(query: str, ptype: str, game_versions=None, loaders=None,
                    categories=None, limit: int = 256, offset: int = 0) -> list:
    """分页拉取 Modrinth 搜索结果，最多返回 limit 条（单批不超过 100）。"""
    facets = [[f"project_type:{TYPE_MAP.get(ptype, ptype)}"]]
    if loaders:
        facets.append([f"categories:{l}" for l in loaders])
    if categories:
        facets.append([f"categories:{c}" for c in categories])
    if game_versions:
        facets.append([f"versions:{v}" for v in game_versions])
    query = synonym_query(query)
    base = {
        "query": query or "",
        "facets": json.dumps(facets),
        "index": "relevance",
    }
    hits_all = []
    batch = 100
    pos = offset
    while pos < offset + limit:
        params = dict(base, limit=str(batch), offset=str(pos))
        url = f"{MODRINTH_API}/search?{urllib.parse.urlencode(params)}"
        data = net.get_json(url, timeout=30)
        rows = data.get("hits", [])
        for h in rows:
            cats = [str(c).lower() for c in (h.get("categories") or [])]
            # 搜索结果只给分类，不给真正的 loaders：这里只挑出是加载器的那些，
            # 「library / optimization」这种分类不能当加载器显示（不然会冒出 Fabric/library）
            ldrs = [c for c in cats if c in LOADER_LABELS]
            hits_all.append({
                "project_id": h.get("project_id"),
                "title": h.get("title", ""),
                "slug": h.get("slug", ""),
                "description": (h.get("description") or "")[:180],
                "author": (h.get("author") or ""),
                "downloads": h.get("downloads", 0),
                "loaders": ldrs,
                "categories": cats,
                "versions": [str(v) for v in (h.get("versions") or [])],
                "icon_url": h.get("icon_url", ""),
                "project_type": h.get("project_type", ptype),
                "date": h.get("date_created", "")[:10],
                "source": "modrinth",
            })
        if len(rows) < batch:
            break
        pos += batch
    return hits_all[:limit]


def modrinth_pick_version(project_id: str, game_versions=None, loaders=None):
    """获取项目版本，返回 {url, filename, sha1, version_number, game_versions}"""
    params = {}
    if game_versions:
        params["game_versions"] = json.dumps(game_versions)
    if loaders:
        params["loaders"] = json.dumps(loaders)
    qs = urllib.parse.urlencode(params)
    url = f"{MODRINTH_API}/project/{project_id}/version"
    if qs:
        url += "?" + qs
    data = net.get_json(url, timeout=30)
    if not data:
        raise ContentError("该项目没有匹配当前筛选的版本")
    v = data[0]
    files = v.get("files") or []
    if not files:
        raise ContentError("该版本没有可下载文件")
    f = files[0]
    return {
        "url": f.get("url", ""),
        "filename": f.get("filename", "download"),
        "sha1": (f.get("hashes") or {}).get("sha1"),
        "size": f.get("size"),
        "version_number": v.get("version_number", ""),
        "game_versions": v.get("game_versions", [])[:3],
    }


def modrinth_version_file(sha1: str):
    """按文件 sha1 反查 Modrinth 版本：返回 {project_id, version_number, filename}；查不到 None"""
    if not sha1:
        return None
    try:
        data = net.get_json(f"{MODRINTH_API}/version_file/{sha1}?algorithm=sha1", timeout=25)
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(data, dict) or not data.get("project_id"):
        return None
    files = data.get("files") or []
    return {
        "project_id": data.get("project_id", ""),
        "version_number": data.get("version_number", ""),
        "filename": (files[0].get("filename") if files else "") or "",
        "date": (data.get("date_published") or "")[:10],
    }


def _versions_map(data) -> dict:
    """把批量接口的返回归一成 {sha1: 版本对象}。

    正常是 {"<hash>": Version}；个别网关会把 /version_files/update 回成数组，
    这时按 files[].hashes.sha1 反查哈希。
    """
    out = {}
    if isinstance(data, dict):
        for k, v in data.items():
            if isinstance(v, dict):
                out[str(k).lower()] = v
    elif isinstance(data, list):
        for v in data:
            if not isinstance(v, dict):
                continue
            for f in v.get("files") or []:
                h = str(((f.get("hashes") or {}).get("sha1")) or "").lower()
                if h:
                    out[h] = v
                    break
    return out


def modrinth_versions_by_hashes(hashes) -> dict:
    """一次问一批文件的 sha1：POST /version_files，返回 {sha1: 版本对象}。

    这就是 PCL2 查更新的做法 —— 不按名字搜项目，直接拿本地 jar 的哈希问
    「这个文件是哪个版本」，一个请求覆盖上百个文件。
    """
    hs = [str(h).lower() for h in hashes if h]
    out = {}
    for i in range(0, len(hs), 100):
        chunk = hs[i:i + 100]
        try:
            data = net.post_json(f"{MODRINTH_API}/version_files",
                                 {"hashes": chunk, "algorithm": "sha1"}, timeout=25)
        except Exception:  # noqa: BLE001
            continue
        out.update(_versions_map(data))
    return out


def modrinth_latest_by_hashes(hashes, loaders=None, game_versions=None) -> dict:
    """一次问一批文件「在指定加载器/游戏版本下最新是哪个版本」：
    POST /version_files/update，返回 {sha1: 最新版本对象}（没有兼容新版的文件不在结果里）。"""
    hs = [str(h).lower() for h in hashes if h]
    body_loaders = list(loaders or [])
    body_gvs = list(game_versions or [])
    out = {}
    for i in range(0, len(hs), 100):
        chunk = hs[i:i + 100]
        body = {"hashes": chunk, "algorithm": "sha1"}
        if body_loaders:
            body["loaders"] = body_loaders
        if body_gvs:
            body["game_versions"] = body_gvs
        try:
            data = net.post_json(f"{MODRINTH_API}/version_files/update", body, timeout=25)
        except Exception:  # noqa: BLE001
            continue
        out.update(_versions_map(data))
    return out


def modrinth_projects_batch(ids) -> dict:
    """批量取项目名：GET /projects?ids=["a","b"]，返回 {project_id: {title, slug}}。"""
    ids = [i for i in dict.fromkeys(ids) if i]
    out = {}
    for i in range(0, len(ids), 100):
        chunk = ids[i:i + 100]
        try:
            data = net.get_json(f"{MODRINTH_API}/projects?ids="
                                + urllib.parse.quote(json.dumps(chunk)), timeout=25)
        except Exception:  # noqa: BLE001
            continue
        for p in data if isinstance(data, list) else []:
            if isinstance(p, dict) and p.get("id"):
                out[str(p["id"])] = {"title": p.get("title", ""), "slug": p.get("slug", "")}
    return out


def install_dir_for(ptype: str, version: str = None, isolate: bool = True) -> Path:
    """内容安装目录：开启版本隔离且指定版本时，装到 .minecraft\\versions\\<版本>\\<目录>。"""
    sub = {"mod": "mods", "modpack": "modpacks", "datapack": "datapacks",
           "resourcepack": "resourcepacks", "shader": "shaderpacks"}.get(ptype, "mods")
    if isolate and version:
        d = paths.version_game_dir(version) / sub
    else:
        d = paths.game_dir() / sub
    d.mkdir(parents=True, exist_ok=True)
    return d


def download_content(hit: dict, ptype: str, game_versions=None, loaders=None, progress=None,
                     dest_dir=None, version=None, isolate: bool = True) -> Path:
    """下载模组/数据包/资源包/光影到对应目录。"""
    vinfo = modrinth_pick_version(hit["project_id"], game_versions=game_versions, loaders=loaders)
    dest = Path(dest_dir or install_dir_for(ptype, version=version, isolate=isolate)) / net.sanitize_filename(vinfo["filename"])
    if dest.exists():
        return dest
    return net.download(vinfo["url"], dest, sha1=vinfo.get("sha1"), progress=progress)


def modrinth_project_detail(project_id: str) -> dict:
    """获取 Modrinth 项目详情（全文描述、下载量、更新时间等）。"""
    data = net.get_json(f"{MODRINTH_API}/project/{project_id}", timeout=30)
    return {
        "title": data.get("title", ""),
        "slug": data.get("slug", ""),
        "description": data.get("description", ""),
        "downloads": data.get("downloads", 0),
        "date": (data.get("updated") or data.get("date_modified") or "")[:10],
        "project_type": data.get("project_type", ""),
        "loaders": data.get("loaders") or [],
        "game_versions": data.get("game_versions") or [],
        "icon_url": data.get("icon_url") or "",
        "screenshots": [g.get("url") for g in (data.get("gallery") or []) if g.get("url")],
    }


def modrinth_project_versions(project_id: str) -> list:
    """获取 Modrinth 项目全部版本：{version_number, game_versions, loaders, url, filename, sha1, date}"""
    data = net.get_json(f"{MODRINTH_API}/project/{project_id}/version", timeout=30)
    out = []
    for v in data:
        files = v.get("files") or []
        if not files:
            continue
        f = files[0]
        out.append({
            "version_number": v.get("version_number", ""),
            "game_versions": v.get("game_versions", []),
            "loaders": v.get("loaders", []),
            "channel": v.get("version_type", "") or "release",
            "url": f.get("url", ""),
            "filename": f.get("filename", "download"),
            "sha1": (f.get("hashes") or {}).get("sha1"),
            "date": (v.get("date_published") or "")[:10],
        })
    return out


def _gv_sort_key(s):
    """游戏版本排序键：1.20.1 < 1.21，数字段逐段比较。"""
    parts = re.findall(r"\d+", str(s))
    return [int(x) for x in parts] or [0]


def _mr_versions_to_projects(ids) -> dict:
    """version_id → project_id 批量反查：Modrinth 有些依赖条目只记了 version_id，
    不补这一步就会整条前置被丢掉（表现为"有前置却不显示"）。"""
    ids = sorted({str(i) for i in ids if i})
    out = {}
    for i in range(0, len(ids), 100):
        chunk = ids[i:i + 100]
        try:
            url = f"{MODRINTH_API}/versions?ids={urllib.parse.quote(json.dumps(chunk))}"
            rows = net.get_json(url, timeout=30) or []
        except Exception:  # noqa: BLE001
            continue
        for r in rows:
            vid = r.get("id")
            pid = r.get("project_id")
            if vid and pid:
                out[str(vid)] = str(pid)
    return out


def modrinth_project_dependencies(project_id: str) -> list:
    """收集该项目的必装前置（required dependencies），并记住"哪个游戏版本 + 哪个加载器"需要它：
    返回 [{project_id, title, loaders: [...], game_versions: [...], pairs: [[gv, loader], ...]}]。
    详情页每个游戏版本/加载器长条只显示自己那一份前置。"""
    data = net.get_json(f"{MODRINTH_API}/project/{project_id}/version", timeout=30)
    deps = {}
    order = []
    pending = []          # 只有 version_id 的依赖，稍后批量反查它属于哪个项目

    def add(pid, loaders, gvs):
        pid = str(pid)
        if pid not in deps:
            deps[pid] = {"loaders": set(), "gvs": set(), "pairs": set()}
            order.append(pid)
        deps[pid]["loaders"].update(loaders)
        deps[pid]["gvs"].update(gvs)
        for g in gvs:
            for l in loaders:
                deps[pid]["pairs"].add((g, l))

    for v in data:
        loaders = [str(l).lower() for l in (v.get("loaders") or []) if l]
        gvs = [str(g) for g in (v.get("game_versions") or []) if g]
        for d in v.get("dependencies") or []:
            if d.get("dependency_type") != "required":
                continue
            pid = str(d.get("project_id") or "")
            if not pid:
                vid = d.get("version_id")
                if vid:
                    pending.append((str(vid), loaders, gvs))
                continue
            if pid == str(project_id):
                continue  # 上游数据偶发"自己依赖自己"，无意义，跳过
            add(pid, loaders, gvs)
    if pending:
        vmap = _mr_versions_to_projects([x[0] for x in pending])
        for vid, loaders, gvs in pending:
            pid = vmap.get(vid, "")
            if pid and pid != str(project_id):
                add(pid, loaders, gvs)
    if not order:
        return []
    # 批量查依赖项目标题（ids 需 URL 编码）
    try:
        url = f"{MODRINTH_API}/projects?ids={urllib.parse.quote(json.dumps(order))}"
        projects = net.get_json(url, timeout=30)
    except Exception:  # noqa: BLE001
        projects = []
    title_map = {}
    icon_map = {}
    for p in projects:
        pid = p.get("id") or p.get("project_id", "")
        title_map[str(pid)] = p.get("title", "")
        icon_map[str(pid)] = p.get("icon_url", "") or ""
    out = []
    for p in order:
        info = deps[p]
        out.append({
            "project_id": p,
            "title": title_map.get(str(p), ""),
            "icon": icon_map.get(str(p), ""),
            "source": "modrinth",
            "loaders": sorted(info["loaders"]),
            "game_versions": sorted(info["gvs"], key=_gv_sort_key),
            "pairs": sorted([list(x) for x in info["pairs"]]),
        })
    return out


_CF_DEP_CACHE = {}
_CF_DEP_LOCK = threading.Lock()


def curseforge_project_dependencies(api_key: str, project_id, pages: int = 4) -> list:
    """CurseForge 的必装前置（文件 dependencies 里 relationType==3 RequiredDependency）。
    返回结构与 Modrinth 版一致，额外带 source="curseforge"，让「下载」「查看」按来源处理。
    CurseForge 镜像没有批量 /mods?modIds= 路由，所以逐个补标题（并发 + 缓存）。"""
    key = (api_key or "", str(project_id))
    with _CF_DEP_LOCK:
        cached = _CF_DEP_CACHE.get(key)
    if cached is not None:
        return cached
    base, hdr = _cf_target(api_key)
    from concurrent.futures import ThreadPoolExecutor
    urls = [f"{base}/mods/{project_id}/files?pageSize=100&index={i * 100}"
            f"&sortField=1&sortOrder=desc" for i in range(max(1, pages))]

    def fetch(u):
        for _ in range(2):
            try:
                return net.get_json(u, timeout=20, headers=hdr).get("data") or []
            except Exception:  # noqa: BLE001
                pass
        return []

    with ThreadPoolExecutor(max_workers=4) as pool:
        batches = list(pool.map(fetch, urls))

    deps = {}
    order = []
    for rows in batches:
        for f in rows:
            reqs = []
            for d in (f.get("dependencies") or []):
                if d.get("relationType") != 3:      # 3 = 必装依赖
                    continue
                mid = d.get("modId")
                if mid:
                    reqs.append(str(mid))
            if not reqs:
                continue
            gvs_all = [str(x) for x in (f.get("gameVersions") or []) if x]
            loaders = [x for x in gvs_all if x.lower() in _CURSE_LOADER_MAP]
            gvs = [x for x in gvs_all if x.lower() not in _CURSE_LOADER_MAP]
            for mid in reqs:
                if mid == str(project_id):
                    continue
                if mid not in deps:
                    deps[mid] = {"loaders": set(), "gvs": set(), "pairs": set()}
                    order.append(mid)
                deps[mid]["loaders"].update(loaders)
                deps[mid]["gvs"].update(gvs)
                for g in gvs:
                    for l in loaders:
                        deps[mid]["pairs"].add((g, l))

    out = []
    if order:
        def probe(mid):
            for _ in range(2):
                try:
                    return mid, (net.get_json(f"{base}/mods/{mid}", timeout=20,
                                              headers=hdr).get("data") or {})
                except Exception:  # noqa: BLE001
                    pass
            return mid, {}

        metas = {}
        with ThreadPoolExecutor(max_workers=6) as pool:
            for mid, d in pool.map(probe, order):
                metas[mid] = d or {}
        for mid in order:
            info = deps[mid]
            d = metas.get(mid) or {}
            out.append({
                "project_id": mid,
                "title": d.get("name") or f"CurseForge #{mid}",
                "slug": d.get("slug") or "",
                "icon": ((d.get("logo") or {}).get("thumbnailUrl") or ""),
                "source": "curseforge",
                "loaders": sorted(info["loaders"]),
                "game_versions": sorted(info["gvs"], key=_gv_sort_key),
                "pairs": sorted([list(x) for x in info["pairs"]]),
            })
    with _CF_DEP_LOCK:
        _CF_DEP_CACHE[key] = out
    return out


# ---------------------------------------------------------------- 整合包安装
PACK_CORRUPTED_MSG = "此整合包已损坏，请检查下载路径有没有问题"


class PackCorrupted(Exception):
    """整合包读不出来：下载不完整、文件损坏、格式认不出。界面据此弹统一提示。"""

    pack_corrupted = True

    def __init__(self, msg: str = PACK_CORRUPTED_MSG):
        super().__init__(msg or PACK_CORRUPTED_MSG)


def archive_kind(pack_path) -> str:
    """按文件头（不是扩展名）判断压缩格式，认不出返回 unknown。

    改了扩展名的整合包、下载一半的文件也能如实认出来，不被后缀骗。
    """
    try:
        with open(pack_path, "rb") as f:
            head = f.read(8)
    except OSError:
        return "unknown"
    if head[:4] in (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08"):
        return "zip"
    if head[:7] == b"Rar!\x1a\x07\x00":
        return "rar"          # RAR 4.x
    if head[:8] == b"Rar!\x1a\x07\x01\x00":
        return "rar5"         # RAR 5.x 起
    if head[:6] == b"7z\xbc\xaf\x27\x1c":
        return "7z"
    return "unknown"


def _unique_pack_dir(base_name: str) -> Path:
    """整合包实例目录放在 .minecraft\\versions 下（和版本列表同一处），重名自动加 (2)(3)。"""
    vdir = paths.versions_dir()
    vdir.mkdir(parents=True, exist_ok=True)
    name = net.sanitize_filename(base_name) or "整合包"
    cand = vdir / name
    n = 2
    while cand.exists():
        cand = vdir / f"{name} ({n})"
        n += 1
    return cand


def _drop_broken_install(inst_dir) -> None:
    """解压中途发现包坏了：把刚建的半成品实例目录删掉，不留垃圾。"""
    if not inst_dir:
        return
    try:
        shutil.rmtree(str(inst_dir), ignore_errors=True)
    except Exception:  # noqa: BLE001
        pass


def install_modpack_file(pack_path: Path, name: str = None, progress=None,
                         cache_dir: Path = None, _depth: int = 0) -> dict:
    """安装本地整合包(.mrpack / .zip / .rar / .7z)，返回实例记录 {name, dir, mc}

    格式按文件头识别，不靠扩展名：zip 直接读，rar/7z 先解压成临时 zip 再走同一套逻辑。
    认不出或读不动一律抛 PackCorrupted，界面提示「此整合包已损坏，请检查下载路径有没有问题」。
    """
    pack_path = Path(pack_path)
    kind = archive_kind(pack_path)
    if kind != "zip" and _depth == 0:
        tmp_zip = _ar_to_zip(pack_path)
        try:
            return install_modpack_file(tmp_zip, name=name or pack_path.stem,
                                        progress=progress, cache_dir=cache_dir, _depth=1)
        finally:
            shutil.rmtree(tmp_zip.parent, ignore_errors=True)
    cache_dir = cache_dir or (paths.mcl_dir() / "cache" / "packs")
    cache_dir.mkdir(parents=True, exist_ok=True)

    try:
        z = zipfile.ZipFile(pack_path)
    except Exception:  # noqa: BLE001  不是 zip / 下载不完整：中心目录都读不出来
        raise PackCorrupted()
    inst_dir = None
    with z:
        try:
            names = z.namelist()
        except Exception:  # noqa: BLE001
            raise PackCorrupted()
        if "modrinth.index.json" in names:
            try:
                index = json.loads(z.read("modrinth.index.json").decode("utf-8"))
            except Exception:  # noqa: BLE001  索引写坏了 / 解压出来是半截
                raise PackCorrupted()
            inst_name = name or index.get("name") or pack_path.stem
            inst_dir = _unique_pack_dir(inst_name)
            inst_dir.mkdir(parents=True, exist_ok=True)
            files = index.get("files", [])
            total = sum(int(f.get("fileSize") or 0) for f in files)
            done = 0
            for f in files:
                fpath = f.get("path", "")
                url = (f.get("downloads") or [""])[0]
                sha = (f.get("hashes") or {}).get("sha1")
                if not url:
                    continue
                dest = inst_dir / fpath
                if dest.exists():
                    continue
                dest.parent.mkdir(parents=True, exist_ok=True)
                if progress:
                    progress(f"下载整合包内容 {fpath}", done, total)
                try:
                    net.download(url, dest, sha1=sha)
                    done += int(f.get("fileSize") or 0)
                except Exception as e:  # noqa: BLE001
                    log.warning("整合包文件下载失败 %s: %s", fpath, e)
                    if progress:
                        progress(f"跳过失败文件 {fpath}", done, total)
            # overrides 解压
            try:
                for m in z.infolist():
                    if m.is_dir():
                        continue
                    if m.filename.startswith("overrides/"):
                        rel = m.filename[len("overrides/"):]
                        if not rel:
                            continue
                        out = inst_dir / rel
                        out.parent.mkdir(parents=True, exist_ok=True)
                        with z.open(m) as src, open(out, "wb") as dst:
                            dst.write(src.read())
            except Exception:  # noqa: BLE001  CRC 错 / 数据被截断
                _drop_broken_install(inst_dir)
                raise PackCorrupted()
            deps = index.get("dependencies") or {}
            mc = deps.get("minecraft", "")
        else:
            # 普通 zip(如 CurseForge 导出包)：直接解压
            inst_name = name or pack_path.stem
            inst_dir = _unique_pack_dir(inst_name)
            inst_dir.mkdir(parents=True, exist_ok=True)
            try:
                members = [m for m in z.infolist() if not m.is_dir()]
                total = len(members)
                for i, m in enumerate(members):
                    rel = m.filename
                    if rel.startswith(("./", "/")) or rel.startswith("META-INF"):
                        continue
                    out = inst_dir / rel
                    out.parent.mkdir(parents=True, exist_ok=True)
                    with z.open(m) as src, open(out, "wb") as dst:
                        dst.write(src.read())
                    if progress:
                        progress(f"解压 {rel}", i, total)
            except Exception:  # noqa: BLE001  CRC 错 / 数据被截断
                _drop_broken_install(inst_dir)
                raise PackCorrupted()
            mc = ""
            deps = {}

    record = {"name": inst_name, "dir": str(inst_dir), "mc": mc, "deps": deps}
    return record


# ---------------------------------------------------------------- 版本导出（打包成 zip / mrpack / rar）
EXPORT_SECTIONS = [
    ("body", "游戏本体", "版本 json + 客户端 jar"),
    ("vcfg", "游戏本体设置", "内存 / Java / 隔离等版本设置"),
    ("personal", "游戏本体个人信息", "options.txt、账号缓存等（默认关）"),
    ("mods", "模组", "mods 里启用中的 .jar"),
    ("mods_off", "禁用的模组", "mods 里 .jar.disabled"),
    ("modcfg", "模组设置", "config / defaultconfigs"),
    ("maps", "已绘制的地图", "存档里的小地图数据"),
    ("resourcepacks", "资源包", "resourcepacks"),
    ("shaders", "光影包", "shaderpacks（已装光影默认勾选）"),
    ("screenshots", "截图", "screenshots"),
    ("saves", "游戏存档", "saves"),
    ("servers", "多人服务器列表", "servers.dat"),
    ("launcher", "打包本启动器的程序", "把这个 MCL.exe 一起塞进去"),
]
EXPORT_DEFAULT_ON = {"body", "vcfg", "mods", "mods_off", "modcfg", "resourcepacks"}


def _rar_tool():
    import shutil
    w = shutil.which("rar") or shutil.which("Rar")
    if w:
        return w
    if oscompat.IS_WINDOWS:
        for p in (r"C:\Program Files\WinRAR\Rar.exe", r"C:\Program Files (x86)\WinRAR\Rar.exe"):
            if Path(p).is_file():
                return p
    return None


def _bundled_unrar():
    """打包时塞进 exe 的 UnRAR（assets/unrar/UnRAR.exe）。

    这样别人电脑上没装 WinRAR / 7-Zip 也能直接解 .rar 整合包。
    """
    import sys
    name = "UnRAR.exe" if oscompat.IS_WINDOWS else "unrar"
    cands = []
    mei = getattr(sys, "_MEIPASS", None)
    if mei:
        cands.append(Path(mei) / "assets" / "unrar" / name)
    here = Path(__file__).resolve().parent
    cands.append(here / "assets" / "unrar" / name)
    cands.append(here.parent / "assets" / "unrar" / name)
    for c in cands:
        try:
            if c.is_file():
                return str(c)
        except OSError:
            continue
    return None


def _extract_tools():
    """可用的解压程序，按优先级返回 [(路径, 类型)]。类型：unrar / 7z / bsdtar。"""
    import shutil
    out = []

    def add(path, kind):
        if not path:
            return
        try:
            if not Path(str(path)).is_file():
                return
        except OSError:
            return
        for p, _k in out:
            if os.path.normcase(str(p)) == os.path.normcase(str(path)):
                return
        out.append((str(path), kind))

    # 1) 内置 UnRAR：不依赖用户装任何解压软件，RAR4/RAR5 都能读
    add(_bundled_unrar(), "unrar")
    # 2) 系统里现成的 unrar / 7z
    for name in ("unrar", "UnRAR", "7z", "7za"):
        w = shutil.which(name)
        if w:
            add(w, "unrar" if "unrar" in Path(w).name.lower() else "7z")
    if oscompat.IS_WINDOWS:
        for p, kind in ((r"C:\Program Files\WinRAR\UnRAR.exe", "unrar"),
                        (r"C:\Program Files (x86)\WinRAR\UnRAR.exe", "unrar"),
                        (r"C:\Program Files\7-Zip\7z.exe", "7z"),
                        (r"C:\Program Files (x86)\7-Zip\7z.exe", "7z")):
            add(p, kind)
    # 3) 系统自带 bsdtar（Windows 10 1803+ / macOS 都有，能读 RAR4）
    st = shutil.which("bsdtar") or shutil.which("tar")
    if st:
        add(st, "bsdtar")
    elif oscompat.IS_WINDOWS:
        add(os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "tar.exe"), "bsdtar")
    return out


def _extract_tool():
    """兼容旧调用：返回第一个可用的解压程序路径。"""
    tools = _extract_tools()
    return tools[0][0] if tools else None


def _decode_console(data) -> str:
    """把解压工具的字节输出转成能看的文本，不因编码问题抛异常。"""
    if not data:
        return ""
    if isinstance(data, str):
        return data
    for enc in ("utf-8", "gbk", "mbcs" if oscompat.IS_WINDOWS else "latin-1"):
        try:
            return data.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return data.decode("utf-8", "replace")


def _run_extract(tool: str, kind: str, pack_path: Path, dest: Path):
    """用指定工具把一个压缩包解到 dest，返回 (是否成功, 输出文本, 退出码)。"""
    dest.mkdir(parents=True, exist_ok=True)
    base = Path(tool).name.lower()
    if kind == "unrar":
        cmd = [tool, "x", "-y", "-o+", str(pack_path), str(dest) + os.sep]
    elif kind == "7z":
        cmd = [tool, "x", "-y", f"-o{dest}", str(pack_path)]
    elif base.startswith("tar") or base.startswith("bsdtar"):
        cmd = [tool, "-xf", str(pack_path), "-C", str(dest)]
    else:
        cmd = [tool, "x", "-y", str(pack_path), str(dest) + os.sep]
    flags = 0x08000000 if oscompat.IS_WINDOWS else 0
    try:
        # 不用 text=True：UnRAR 在中文系统上是 GBK/OEM 输出，按 utf-8 解码会抛异常
        proc = subprocess.run(cmd, capture_output=True,
                              creationflags=flags, timeout=1800)
    except (OSError, subprocess.SubprocessError) as e:  # noqa: BLE001
        return False, str(e), -1
    out = _decode_console(proc.stderr) + _decode_console(proc.stdout)
    ok = proc.returncode in (0, 1) and any(dest.iterdir())
    return ok, out, proc.returncode


def extract_archive(pack_path, dest) -> None:
    """把一个整合包压缩包（zip/rar/rar5/7z）解到 dest 目录。

    认不出格式、损坏、解压报 CRC 错误一律抛 PackCorrupted，界面统一提示。
    """
    pack_path, dest = Path(pack_path), Path(dest)
    if not pack_path.is_file():
        raise PackCorrupted()
    kind = archive_kind(pack_path)
    if kind == "unknown":
        raise PackCorrupted()
    dest.mkdir(parents=True, exist_ok=True)
    if kind == "zip":
        try:
            with zipfile.ZipFile(pack_path) as z:
                bad = z.testzip()
                if bad:
                    raise PackCorrupted()
                z.extractall(dest)
        except PackCorrupted:
            raise
        except Exception:  # noqa: BLE001  损坏/截断/加密
            raise PackCorrupted()
        return
    last = ""
    tried = False
    for tool, tkind in _extract_tools():
        if kind in ("rar", "rar5") and tkind == "7z" and Path(tool).name.lower().startswith("7za"):
            continue
        tried = True
        ok, out, code = _run_extract(tool, tkind, pack_path, dest)
        if ok:
            return
        last = (out or "")[-400:]
        # 密码保护、CRC 错误、空包：换个工具也一样，直接判定损坏
        if tkind == "unrar" and code in (3, 10, 11):
            break
    if not tried:
        raise RuntimeError("没找到可用的解压组件，无法读取这个压缩包")
    raise PackCorrupted()


def _ar_to_zip(pack_path: Path):
    """把非 zip 的整合包（rar 等）解到临时目录再压成临时 zip，好复用 zip 安装逻辑。"""
    pack_path = Path(pack_path)
    tmp = Path(tempfile.mkdtemp(prefix="mcl_pack_"))
    try:
        extract_archive(pack_path, tmp / "unpacked")
    except Exception:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    out_zip = tmp / "_pack.zip"
    with zipfile.ZipFile(out_zip, "w", zipfile.ZIP_DEFLATED) as z:
        for p in (tmp / "unpacked").rglob("*"):
            if p.is_file():
                z.write(p, p.relative_to(tmp / "unpacked").as_posix())
    return out_zip


def rar_to_zip(pack_path: Path):
    """把 .rar 整合包解到临时目录再压成临时 zip，好复用 zip 安装逻辑。返回临时 zip 路径。"""
    return _ar_to_zip(pack_path)


def _walk_files(root: Path, arc_base: str, out, pattern=None):
    if not root.is_dir():
        return
    for p in root.rglob("*"):
        if not p.is_file():
            continue
        if pattern and not pattern(p.name):
            continue
        rel = arc_base + "/" + p.relative_to(root).as_posix()
        out.append((p, rel))


def collect_export(vid, game_dir, version_dir, opts, launcher_exe=None):
    """按勾选项收集要导出的文件，返回 (files, note)：
    files = [(Path, arcname)]，note 用于界面提示被跳过的部分"""
    files = []
    note = []
    gd, vd = Path(game_dir), Path(version_dir)
    if opts.get("body"):
        for name in (f"{vid}.json", f"{vid}.jar"):
            p = vd / name
            if p.is_file():
                files.append((p, f"versions/{vid}/{name}"))
        libs = gd / "libraries"
        if libs.is_dir():
            _walk_files(libs, "libraries", files)
    if opts.get("personal"):
        for name in ("options.txt", "optionsof.txt", "usercache.json",
                     "launcher_profiles.json", "launcher_accounts.json"):
            p = gd / name
            if p.is_file():
                files.append((p, name))
    mods = gd / "mods"
    pick = opts.get("pick") or {}

    def _sel(lst, allowed):
        if not allowed:
            return lst
        out = []
        for p, a in lst:
            parts = a.split("/")
            top = parts[1] if len(parts) > 1 else Path(a).name
            if Path(a).name in allowed or top in allowed:
                out.append((p, a))
        return out

    if opts.get("mods"):
        lst = []
        _walk_files(mods, "mods", lst, pattern=lambda n: n.endswith(".jar"))
        files.extend(_sel(lst, pick.get("mods")))
    if opts.get("mods_off"):
        _walk_files(mods, "mods", files, pattern=lambda n: n.endswith(".jar.disabled"))
    if opts.get("modcfg"):
        for d in ("config", "defaultconfigs"):
            _walk_files(gd / d, d, files)
    if opts.get("maps"):
        saves = gd / "saves"
        if saves.is_dir():
            for world in saves.iterdir():
                if world.is_dir():
                    _walk_files(world / "data", f"saves/{world.name}/data", files,
                                pattern=lambda n: n.lower().startswith("map_"))
    if opts.get("resourcepacks"):
        lst = []
        _walk_files(gd / "resourcepacks", "resourcepacks", lst)
        files.extend(_sel(lst, pick.get("resourcepacks")))
    if opts.get("shaders"):
        lst = []
        _walk_files(gd / "shaderpacks", "shaderpacks", lst)
        files.extend(_sel(lst, pick.get("shaders")))
    if opts.get("screenshots"):
        _walk_files(gd / "screenshots", "screenshots", files)
    if opts.get("saves"):
        lst = []
        _walk_files(gd / "saves", "saves", lst)
        files.extend(_sel(lst, pick.get("saves")))
    if opts.get("servers"):
        p = gd / "servers.dat"
        if p.is_file():
            files.append((p, "servers.dat"))
    if opts.get("launcher") and launcher_exe and Path(launcher_exe).is_file():
        arc_name = "MCL" + (".exe" if oscompat.IS_WINDOWS else "")
        files.append((Path(launcher_exe), arc_name))
    if not files:
        note.append("没有可导出的文件")
    return files, note


def write_export_pack(files, dest, fmt, meta=None, progress=None):
    """把收集好的文件打包。fmt: zip / mrpack / rar。返回实际写出的路径。"""
    fmt = (fmt or "zip").lower()
    dest = Path(dest)
    tmp_root = Path(tempfile.mkdtemp(prefix="mcl_export_"))
    try:
        stage = tmp_root / "pack"
        inner = stage / "overrides" if fmt == "mrpack" else stage
        inner.mkdir(parents=True, exist_ok=True)
        total = max(1, len(files))
        for i, (src, arc) in enumerate(files):
            out = inner / arc
            out.parent.mkdir(parents=True, exist_ok=True)
            try:
                shutil.copy2(str(src), str(out))
            except Exception as e:  # noqa: BLE001
                log.warning("导出跳过 %s: %s", src, e)
            if progress and i % 10 == 0:
                progress(f"正在打包 {arc}", i + 1, total)
        if meta:
            (inner / "mcl_export.json").write_text(
                json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
        if fmt == "mrpack":
            (stage / "modrinth.index.json").write_text(
                json.dumps(meta or {}, ensure_ascii=False, indent=1), encoding="utf-8")
        if fmt == "rar":
            rar = _rar_tool()
            if not rar:
                raise RuntimeError("导出 .rar 需要装 WinRAR（Rar.exe）；读 .rar 整合包不用装，改选 .zip 也行")
            if dest.exists():
                dest.unlink()
            dest.parent.mkdir(parents=True, exist_ok=True)
            proc = subprocess.run([rar, "a", "-r", "-idq", "-m3", str(dest), "*"],
                                  cwd=str(stage), capture_output=True,
                                  creationflags=0x08000000)
            if proc.returncode not in (0, 1) or not dest.exists():
                raise RuntimeError(f"Rar.exe 打包失败：{_decode_console(proc.stderr or proc.stdout)[:300]}")
        else:
            dest.parent.mkdir(parents=True, exist_ok=True)
            if dest.exists():
                dest.unlink()
            with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
                base = stage if fmt == "zip" else stage
                for p in base.rglob("*"):
                    if p.is_file():
                        z.write(p, p.relative_to(base).as_posix())
        if progress:
            progress("导出完成", total, total)
        return dest
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)


def rar_to_zip(pack_path: Path):
    """兼容旧调用名：把 .rar 整合包转成临时 zip。"""
    return _ar_to_zip(pack_path)


# ---------------------------------------------------------------- CurseForge(可选，需 API 密钥)
# CF 的 modLoader 枚举 → 启动器内部加载器 key
CF_MODLOADER = {1: "forge", 2: "cauldron", 3: "liteloader", 4: "fabric", 5: "quilt", 6: "neoforge"}


def curse_search(api_key: str, query: str, ptype: str, game_version: str = "",
                 limit: int = 25, offset: int = 0) -> list:
    """CurseForge 全文搜索：有密钥走官方 API，无密钥走 PCL 同款镜像（同样能全文搜索）。
    offset 为起始条目偏移，供「翻到页尾再增量加载」用，避免一次拉上千条把界面卡死。"""
    base, hdr = _cf_target(api_key)
    class_id = CURSE_CLASS.get(ptype)
    out = []
    batch = 50
    pos = 0
    query = synonym_query(query)  # 「X光/透视/矿透」等中文词转成 xray，否则 CF 按中文搜必然 0 条
    while pos < limit:
        params = {"gameId": 432, "classId": class_id, "pageSize": min(batch, limit - pos)}
        params["index"] = offset + pos
        if query:
            params["searchFilter"] = query
        # PCL2 同款排法：一律按总下载量降序。
        # 有 query 时避免山寨包（几十下载）压过正版（几千万下载）；
        # 留空（热门列表）时更关键——不带排序时镜像默认按项目名／精选返回一堆只有几百下载的
        # "(UNOFFICIAL TRANSLATION)" 之类条目，Xray Ultimate 这种真正热门的反而进不了首页。
        params["sortField"] = 6
        params["sortOrder"] = "desc"
        if game_version:
            params["gameVersion"] = game_version
        url = f"{base}/mods/search?{urllib.parse.urlencode(params)}"
        try:
            data = net.get_json(url, timeout=8, headers=hdr)
        except Exception:
            # 镜像临时故障时，按项目名兜底（CFWidget 免密钥单项目）
            q = (query or "").strip()
            if not api_key and q and " " not in q:
                try:
                    return [cfwidget_project(q)]
                except Exception:
                    pass
            raise
        rows = data.get("data", [])
        for m in rows:
            # 搜索结果里的 latestFilesIndexes 带着每个文件的 gameVersion / modLoader，
            # 项目支持的游戏版本、可用加载器都从它聚合，卡片上就能显示完整版本而不是"全版本"
            gvs, ldrs = [], []
            for fi in (m.get("latestFilesIndexes") or []):
                g = str(fi.get("gameVersion") or "").strip()
                if g and g not in gvs:
                    gvs.append(g)
                lk = CF_MODLOADER.get(fi.get("modLoader"))
                if lk and lk in LOADER_LABELS and lk not in ldrs:
                    ldrs.append(lk)
            out.append({
                "project_id": m.get("id"),
                "title": m.get("name", ""),
                "description": (m.get("summary") or "")[:180],
                "author": (m.get("authors") or [{}])[0].get("name", ""),
                "downloads": m.get("downloadCount", 0),
                "loaders": ldrs,
                "versions": gvs,
                "project_type": ptype,
                "date": (m.get("dateModified") or "")[:10],
                "source": "curseforge",
                "icon_url": ((m.get("logo") or {}).get("thumbnailUrl") or ""),
            })
        if len(rows) < batch:
            break
        pos += batch
    return out[:limit]


def curse_pick_file(api_key: str, hit: dict) -> dict:
    """取 CurseForge 最新文件的文件名与直链（供下载前弹保存位置用）。"""
    base, hdr = _cf_target(api_key)
    try:
        data = net.get_json(f"{base}/mods/{hit['project_id']}/files?pageSize=1", timeout=30, headers=hdr)
        files = data.get("data") or []
        if not files:
            raise ContentError("该 CurseForge 项目没有文件")
        f = files[0]
        url = f.get("downloadUrl") or f.get("fileUrl") or ""
        if not url:
            raise ContentError("CurseForge 文件无直链，请使用网页下载")
        return {"filename": f.get("fileName") or "download.jar", "url": _cf_cdn(url),
                "size": f.get("fileLength")}
    except Exception:
        if not api_key and hit.get("file_id") and hit.get("file_name"):
            url = cfw_file_url(hit["file_id"], hit["file_name"])
            if url:
                return {"filename": hit["file_name"], "url": url,
                        "size": hit.get("size") or hit.get("file_size")}
        raise


def curse_recent_files(api_key: str, project_id, size: int = 20, game_version: str = "") -> list:
    """只拉最新的 size 个文件（更新检查用，避免一次拉上百个文件拖慢检查）。
    传 game_version 时让服务端先按 MC 版本过滤，通常一次请求就能拿到目标文件。"""
    base, hdr = _cf_target(api_key)
    qs = f"pageSize={size}&sortField=1&sortOrder=desc"
    if game_version:
        qs += "&gameVersion=" + str(game_version)
    try:
        d = net.get_json(f"{base}/mods/{project_id}/files?{qs}", timeout=8, headers=hdr)
        return d.get("data") or []
    except Exception:  # noqa: BLE001
        return []


def curse_fingerprints(api_key: str, fingerprints) -> list:
    """一次问一批文件的 MurmurHash2 指纹：POST /mods/fingerprints 的等价接口
    （CurseForge v1 /fingerprints），返回 exactMatches，每条形如 {id, name, file:{...}}。

    这是 PCL2 查 CurseForge 更新的做法：不按名字搜项目（容易认错模组），
    直接拿文件指纹问「这是哪个项目的哪个文件」，一批 200 个。
    """
    base, hdr = _cf_target(api_key)
    fps = []
    for f in fingerprints:
        try:
            fps.append(int(f))
        except (TypeError, ValueError):
            continue
    out = []
    for i in range(0, len(fps), 200):
        chunk = fps[i:i + 200]
        try:
            data = net.post_json(f"{base}/fingerprints", {"fingerprints": chunk},
                                 timeout=25, headers=hdr)
        except Exception:  # noqa: BLE001
            continue
        body = (data or {}).get("data") if isinstance(data, dict) else None
        rows = (body or {}).get("exactMatches") if isinstance(body, dict) else body
        for m in rows or []:
            if isinstance(m, dict):
                out.append(m)
    return out


def curse_download(api_key: str, hit: dict, ptype: str, progress=None, dest_dir=None,
                   version=None, isolate: bool = True) -> Path:
    base, hdr = _cf_target(api_key)
    try:
        data = net.get_json(f"{base}/mods/{hit['project_id']}/files?pageSize=1",
                            timeout=30, headers=hdr)
        files = data.get("data") or []
        if not files:
            raise ContentError("该 CurseForge 项目没有文件")
        f = files[0]
        url = f.get("downloadUrl") or f.get("fileUrl")
        if not url:
            raise ContentError("CurseForge 文件无直链，请使用网页下载")
        fname = f.get("fileName", "download.jar")
        url = _cf_cdn(url)
    except Exception:
        # 镜像异常时走 CFWidget 直链兜底（仅免密钥模式）
        if not api_key and hit.get("file_id") and not hit.get("file_name") is None:
            url = cfw_file_url(hit["file_id"], hit.get("file_name") or "download.jar")
            fname = hit.get("file_name") or "download.jar"
            if not url:
                raise ContentError("该文件暂无法生成下载直链") from None
        else:
            raise
    dest = Path(dest_dir or install_dir_for(ptype, version=version, isolate=isolate)) / net.sanitize_filename(fname)
    if dest.exists():
        return dest
    return net.download(url, dest, progress=progress)


def curseforge_project_detail(api_key: str, project_id) -> dict:
    """获取 CurseForge 项目详情（有密钥官方 API，无密钥走镜像）。"""
    base, hdr = _cf_target(api_key)
    data = net.get_json(f"{base}/mods/{project_id}", timeout=30, headers=hdr)
    d = data.get("data") or {}
    links = d.get("links") or {}
    return {
        "title": d.get("name", ""),
        "slug": str(d.get("id", project_id)),
        "description": d.get("summary", ""),
        "downloads": d.get("downloadCount", 0),
        "date": (d.get("dateModified") or "")[:10],
        "project_type": d.get("classId"),
        "loaders": [],
        "game_versions": d.get("gameVersions") or [],
        "url": links.get("websiteUrl", ""),
        "icon_url": ((d.get("logo") or {}).get("thumbnailUrl") or ""),
        "screenshots": [((s.get("thumbnailUrl") or s.get("url") or "")) for s in (d.get("screenshots") or [])],
    }


_CURSE_LOADER_MAP = {x.lower(): x for x in ("Fabric", "Forge", "NeoForge", "Quilt", "LiteLoader", "OptiFine")}


# 远古版本候选：详情页除了前几页新文件，再按这些老版本各拉一次，
# 避免镜像只翻前几页时把 1.11.2 ~ 1.8 的文件漏成"没有远古版"。
_CF_OLD_GVS = ["1.7.10", "1.8", "1.8.8", "1.8.9", "1.9", "1.9.4",
               "1.10", "1.10.2", "1.11", "1.11.2"]


def curseforge_project_versions(api_key: str, project_id, limit: int = 2000, page: int = 100) -> list:
    """获取 CurseForge 项目文件列表（版本行数据；有密钥官方 API，无密钥走镜像）。
    前 3 页拿新文件，再按固定老版本清单各筛一次拿远古文件；镜像偶发 570，重试 3 次。"""
    base, hdr = _cf_target(api_key)

    def fetch_file(url):
        for _ in range(3):
            try:
                return net.get_json(url, timeout=20, headers=hdr).get("data") or []
            except Exception:  # noqa: BLE001
                pass
        return []

    modern = [f"{base}/mods/{project_id}/files?pageSize={page}&index={i * page}"
              f"&sortField=1&sortOrder=desc" for i in range(6)]
    old = [f"{base}/mods/{project_id}/files?pageSize={page}&index=0&gameVersion={g}"
           for g in _CF_OLD_GVS]

    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=6) as pool:
        batches = list(pool.map(fetch_file, modern + old))

    out = []
    seen = set()
    for rows in batches:
        for f in rows:
            gvs = f.get("gameVersions") or []
            loaders = [x for x in gvs if x.lower() in _CURSE_LOADER_MAP]
            fid = f.get("id")
            if fid in seen:
                continue
            seen.add(fid)
            fname = f.get("fileName") or "download"
            url = f.get("downloadUrl") or f.get("fileUrl") or ""
            if not url and fid:
                # 作者关了第三方分发时镜像不给 downloadUrl，用 fileId 拼 CDN 直链（PCL2 同款规则）
                url = ("https://mediafilez.forgecdn.net/files/"
                       f"{int(fid) // 1000}/{int(fid) % 1000}/{urllib.parse.quote(fname)}")
            if not url:
                continue
            out.append({
                "version_number": f.get("displayName") or f.get("fileName", ""),
                "game_versions": gvs,
                "loaders": loaders,
                "channel": {1: "release", 2: "beta", 3: "alpha"}.get(f.get("releaseType"), "release"),
                "url": _cf_cdn(url),
                "filename": fname,
                "sha1": None,
                "date": (f.get("fileDate") or "")[:10],
            })
    return out[:limit]


def safe_instance_name(s: str) -> str:
    return re.sub(r"[^0-9A-Za-z\u4e00-\u9fa5 _-]", "", s).strip()[:60]


# ================================================================ 模组加载器版本查询（安装用）
import xml.etree.ElementTree as ET  # noqa: E402

FABRIC_META = "https://meta.fabricmc.net/v2"
QUILT_META = "https://meta.quiltmc.org/v3"
FORGE_MAVEN_META = "https://maven.minecraftforge.net/net/minecraftforge/forge/maven-metadata.xml"
FORGE_MAVEN_MIRROR = "https://bmclapi2.bangbang93.com/maven/net/minecraftforge/forge/maven-metadata.xml"
NEOFORGE_MAVEN_META = "https://maven.neoforged.net/releases/net/neoforged/neoforge/maven-metadata.xml"
NEOFORGE_MAVEN_MIRROR = "https://bmclapi2.bangbang93.com/maven/net/neoforged/neoforge/maven-metadata.xml"
LITELOADER_VERSIONS_URL = "https://dl.liteloader.com/versions/versions.json"


_META_CACHE = {}


def _meta_versions(urls, timeout=10):
    """依次尝试多个 maven-metadata.xml 源，返回 <version> 列表（保序，进程内缓存）"""
    last = None
    for u in urls:
        hit = _META_CACHE.get(u)
        if hit:
            return list(hit)
        try:
            raw = net.get_bytes(u, timeout=timeout)
            root = ET.fromstring(raw)
            vs = [v.text for v in root.iter("version") if v.text]
            if vs:
                _META_CACHE[u] = list(vs)
                return vs
        except Exception as e:  # noqa: BLE001
            last = e
    if last:
        raise last
    return []


def _num_key(v):
    """版本号转数字元组，用于按"新→旧"排序（26.3-66.1.0 → [26,3,66,1,0]）"""
    parts = re.findall(r"\d+", str(v))
    return [int(p) for p in parts] or [0]


def _newest_first(vs):
    """统一排序：新版本在上、旧版本在下；同号稳定版优先于 beta/alpha/pre"""
    def key(v):
        pre = 0 if re.search(r"beta|alpha|snapshot|-pre|-rc", str(v), re.I) else 1
        return (_num_key(v), pre)
    return sorted(vs, key=key, reverse=True)


def _fabric_like_versions(meta_base, mcver):
    """Fabric/Quilt meta 的 loader 版本列表（稳定版优先，最后一条最旧）；404=该版本不支持"""
    import urllib.error
    try:
        data = net.get_json(f"{meta_base}/versions/loader/{urllib.parse.quote(mcver)}", timeout=20)
    except urllib.error.HTTPError as e:
        if e.code in (400, 404):  # Fabric 返回 400、Quilt 返回 404 表示该版本不支持
            return []
        raise
    out = []
    for x in data:
        lv = (x.get("loader") or {}).get("version")
        if lv:
            out.append(lv)
    return out


def _fabric_like_installer(meta_base):
    """Fabric/Quilt 最新稳定 installer：返回 (version, url)"""
    data = net.get_json(f"{meta_base}/versions/installer", timeout=20)
    for x in data:
        if x.get("stable"):
            return x.get("version"), x.get("url")
    x = data[0]
    return x.get("version"), x.get("url")


def fabric_loader_versions(mcver):
    return _fabric_like_versions(FABRIC_META, mcver)


def quilt_loader_versions(mcver):
    return _fabric_like_versions(QUILT_META, mcver)


def fabric_installer_info():
    return _fabric_like_installer(FABRIC_META)


def quilt_installer_info():
    return _fabric_like_installer(QUILT_META)


# ------------------------------------------------------- Ornithe（给老版本用的 Fabric）
# Ornithe 的 meta 和 Fabric v2 结构一致：
#   /v2/versions/loader/<游戏版本> → [{loader:{version,stable,maven},
#                                     calamus:{...}, launcherMeta:{libraries,mainClass}}]
# launcherMeta 里已经给全了依赖库和主类，所以不需要跑官方安装器，直接生成版本 json。
ORNITHE_META = "https://meta.ornithemc.net"
ORNITHE_MAVEN = "https://maven.ornithemc.net/releases/"
_GH_HEADERS = {"User-Agent": "MCL", "Accept": "application/vnd.github+json"}
_GH_CACHE = {}


def ornithe_loader_entries(mcver):
    """Ornithe 为该游戏版本发布过的 loader 条目（meta 原样）；不支持该版本时返回 []"""
    import urllib.error
    mcver = str(mcver or "").strip()
    if not mcver:
        return []
    try:
        data = net.get_json(f"{ORNITHE_META}/v2/versions/loader/{urllib.parse.quote(mcver)}",
                            timeout=20)
    except urllib.error.HTTPError as e:
        if e.code in (400, 404):
            return []
        raise
    return [x for x in (data or []) if (x.get("loader") or {}).get("version")]


def ornithe_loader_versions(mcver):
    return [x["loader"]["version"] for x in ornithe_loader_entries(mcver)]


def ornithe_entry(mcver, loader_ver=None):
    """挑一条 loader 条目：指定版本就精确匹配，否则最新的稳定版（都非稳定就取最新）。"""
    entries = ornithe_loader_entries(mcver)
    if not entries:
        return None
    want = str(loader_ver or "").strip()
    if want:
        for x in entries:
            if x["loader"]["version"] == want:
                return x
    for x in reversed(entries):
        if x["loader"].get("stable"):
            return x
    return entries[-1]


def _gh_get(path, timeout=20):
    # GitHub 未授权接口限 60 次/小时，这里做 10 分钟内存缓存（切换版本时会重复查）
    import time
    key = str(path)
    now = time.time()
    hit = _GH_CACHE.get(key)
    if hit and now - hit[0] < 600:
        return hit[1]
    data = net.get_json("https://api.github.com" + path, timeout=timeout, headers=_GH_HEADERS)
    _GH_CACHE[key] = (now, data)
    return data


def github_tags(repo, limit=40):
    """GitHub 仓库的 tag 列表（新的在前）"""
    data = _gh_get(f"/repos/{repo}/tags?per_page={int(limit)}")
    return [x.get("name") for x in (data or []) if x.get("name")]


def github_release_tags(repo, limit=30):
    """GitHub 仓库的 release tag 列表（新的在前）"""
    data = _gh_get(f"/repos/{repo}/releases?per_page={int(limit)}")
    return [x.get("tag_name") for x in (data or []) if x.get("tag_name")]


def _sort_build_desc(tags):
    """Rift 的版本号形如 v1.0.4-106：按最后的 build 号从新到旧排。"""
    def key(t):
        tail = str(t).rsplit("-", 1)[-1]
        return int(tail) if tail.isdigit() else -1
    return sorted(tags or [], key=key, reverse=True)


def legacy_loader_versions(key, mcver):
    """「以前加载器」能选的版本列表（只有官方给得出清单的才返回，其余返回 []）。"""
    key = str(key or "")
    mcver = str(mcver or "").strip()
    if key == "ornithe":
        try:
            return ornithe_loader_versions(mcver)
        except Exception:  # noqa: BLE001
            return []
    if key == "rift":
        try:
            return _sort_build_desc(github_tags("DimensionalDevelopment/Rift", 60))
        except Exception:  # noqa: BLE001
            return []
    if key == "nilloader":
        # GitHub 上 NilLoader 的 release 列表常常是空的（已迁到 git.sleeping.town），
        # 取不到就直接给已知的最新版，安装时还会再试多个源
        try:
            tags = github_release_tags("unascribed/NilLoader", 30)
        except Exception:  # noqa: BLE001
            tags = []
        return tags or ["1.3.5"]
    return []


# NeoFabric 没有 meta 接口：版本、安装器、Loader 全是安装器里写死的固定值。
# 支持的游戏版本来自 NeoFabricReleaseProvider.MINECRAFT_VERSIONS（18 个正式版）。
NEOFABRIC_LOADER_VERSION = "1.2.0"
NEOFABRIC_INSTALLER_URL = (
    "https://github.com/VyskoyeNebo/NeoFabric-Installer/releases/download/v1.2.0/"
    "neofabric-installer-1.2.0.jar")
NEOFABRIC_GAME_VERSIONS = (
    "1.21.11", "1.21.10", "1.21.9", "1.21.8", "1.21.7", "1.21.6", "1.21.5",
    "1.21.4", "1.21.3", "1.21.2", "1.21.1", "1.21",
    "1.20.6", "1.20.5", "1.20.4", "1.20.3", "1.20.2", "1.20.1")


def neofabric_versions(mcver):
    """NeoFabric 只支持固定的 18 个正式版，Loader 版本固定 1.2.0。"""
    if str(mcver or "").strip() in NEOFABRIC_GAME_VERSIONS:
        return [NEOFABRIC_LOADER_VERSION]
    return []


def neofabric_installer_info():
    return NEOFABRIC_LOADER_VERSION, NEOFABRIC_INSTALLER_URL


def forge_versions(mcver):
    """该游戏版本的 Forge 版本（maven-metadata，如 26.3-66.1.0），取最新一批稳定版"""
    vs = _meta_versions([FORGE_MAVEN_MIRROR, FORGE_MAVEN_META])
    prefix = mcver + "-"
    out = [v for v in vs if v.startswith(prefix)]
    # 注意：1.7.10 的版本名是三段式 mcver-forgever-mcver（如 1.7.10-10.13.4.1614-1.7.10），
    # 不能按 "-" 分段取末段做排序键（会取到 mcver 导致排序失效）。统一用 _num_key 提取全部数字排序。
    out = _newest_first(out)
    return out[:100]


LOADER_ICONS = {
    "fabric": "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",
    "forge": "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",
    "neoforge": "iVBORw0KGgoAAAANSUhEUgAAAEAAAABACAYAAACqaXHeAAACs0lEQVR4nO2bT0hUURTGv/m6xqysZvojSYIujGgTSJsEC1oUtojchNKigiQoS8rZWOEQUQsrKAuiqDYRRKuWbaREWxiz6h8JYQijZk2ki0GSrK3nLO7t8gzB02/3vXfud89bnHfuu3cmBUXv9Vu/sYzJnTmZWqgJ4xDGIYzjdM03t+zzDliTyXjv548c8t4/fe2m9/6Ns6cSjf8LxPMSxiGMQxjHhWp8sH9A6E21NUI/vHhe6M011UJ/HCsKPTM9I3S5XPYmqP30O+JgV7fQpS/fhM5uWOv1J4xDGIcwjtMXPrx7n6jm246fELqnW9bopwvt/owq1nv9Ht+5LfSTq5e974QQhHEI4xDGcaEA3aeb5qaEHhiT8Z+Hx73x1dlf3vmaSlNeP72u0P6xEMYhjEMYxyU1aK2cEHq2/5zQDfVzQq+qSnv9qiZnhZ5Ufq2VMr5YWuH1098GGsI4hHEI47jYAbqPV2VljS82sf7zkf6EcQjjEMZxoQDe7fDWZF1+SOjvxVGhf9zznxNMq76vWX3skdCZ6loZkG8UclLli/09Xn/COIRxCOO4qQn/Wnm+vc9bY3UqfueBw0I/a46reQT83gy/lPmUKoROd96XBqNyw0I/L2EcwjiEcVwoYOJKp/f7Xvf90le5PwCs89asRq8ztJ+eT8cX1LnDyqPyHENDGIcwDmGcVC6XF7+Z2duyx7un9vPBJaEb6uP6+mJTGElH1fzroYLQhHEI4xDGcUkNQn19R98LoTfW1nvjx0dHhH7VsQv/EsI4hHEI47jYAbrPFtW6IMTbwedR8aGzv1DfD0EYhzAOYRynL+i1v147b29siKrBp227EyUYW+OhfDWEcQjjEMZxoYCt27YkmiBpn44lNl/COIRxCOOk9AW9R7jc6O3N///v8EII43CpE1hq/gDdRcUx7nCOjgAAAABJRU5ErkJggg==",
    "quilt": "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",
    "liteloader": "iVBORw0KGgoAAAANSUhEUgAAAEAAAABACAYAAACqaXHeAAADzUlEQVR4nO2ZXWhURxTHzz177zWb3exGE6OxKQ2iRQK2xrQPaxQJflCl+lR8sRAExbeComAf2qoEKWL7UAgFWwwKiqLErz5UVJIawWjbqFg1JoFIovEzG0022d3s3Xv7dM7sw5DNhiQKM7+n3y7/mTvLzr0zZy6ARqPRaDQaVTEm2nDd+vUryauWVi2VZVpbW/8mj0b7o8IHBsmfPOl9Qe44TgqmGQTFQVAcI5fwB2Vl88gftHc+Jbd8Pmke0ZC663rsNavXbiC/0dL0B0wzCIqDoDhGLuEVNWu+It++c99pcn/eDGk+c9oXBAPs0cER9tkFvhh/iPdfI62rq6sjb25u5tUkk3Q67eQyfukYQXEQFMeYaMNPP1vGj/Lfjp6Ud26I7k+fOsF+/eYd9l9/+Yl98YK57J5YKCCRTEqn+t07t1vIv/v+h33kfzU33SB3HGd0rN+BoDgIimPmEq74MLSW/OslYtte9uayNO8F5rCHYv+xd7Y17eTvCwI/y9o6rsuO6JOOMxKJ1JAfbjjOvmvHN7XkZ8+cPDbWb0JQHATFMbMFymfnLSHfvLzkFHll8VvOvL66X9rWNsUqMD8pNku7t3zB095CV7pq2KaoL2Kj8v1OS1sn+z1RmkBsJOmHcYKgOAiKY2YLuG6K5yiOvOTvb3dllLqWJW1rZdQCljcg8uE89ujbYfab97rZS4tD7F09r6T9R4dE2zkzg+wv+nrFkpMFBMVBUBwzW6BvIN1OfrHDPkC+prr6IHmso03aFn189gkeiBLYXsAHS/DndTFbu3qes5eWzGIvn1ck7b9kZgF7KpVMkPe/fimWhCwgKA6C4pjZAo4LXE7+2x2rJ1+9dRPfDu1epbSfGcND7JHKj0WfRWXsqXSa3Z8nVpPiQnGCZPrk/1MiKeqRa5fOHSbve9rbA+MEQXEQFMfMJZxMJPhR3tXxqIM8VFhcIcung+Ip/TiVz+4+62df+JEomQP5IjMrLDY2w4mkdDyjI0NvyE801H9L7nmeKDCygKA4CIpjTrTh3VuX95B/vq62UZaxQ4XcfywuziYtS1zWyqgjMKMcHozF2e//03RE1n/9of3bJjLtM0FQHATFMaay8+pVG3eQL4p8ybWDh+IeqKoo53zQL26H8w17+aneeO7Kj1M1RgTFQVAcY7ouFA4HPyHfsKn2ArllBfj11qXG3/l0NeyPl5I/7I7zW+PJBkFxEBTHgPeIuUV2Jblt+3jn1PMsfn+qromgOAiKY8B7Oh4fgk2edkFeD08CCIqD73oAGo1Go9FoNBqNBt4F/wNC9Q0Wl4wkBwAAAABJRU5ErkJggg==",
    "optifine": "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",
    "vanilla": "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",
    "april": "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",
    "legacy": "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",
    "snapshot": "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",
    # 识别不了的版本（json 缺失/损坏、图标匹配不上）统一回退的红石方块兜底图标
    "unknown": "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",
}


TYPE_ICONS = {
    # 原版版本类型 -> 图标 key（不在表里的类型统一用草方块）
    "snapshot": "snapshot",   # 预览版：脉冲命令方块
    "april": "april",         # 愚人节版：金块
    "old_beta": "legacy",     # 远古版 beta：原石
    "old_alpha": "legacy",    # 远古版 alpha：原石
}

_PRE_RE = re.compile(r"-pre\d*|-rc\d*|snapshot|-snap", re.I)
_APRIL_RE = re.compile(r"april|fool|愚人", re.I)


# 老加载器图标（Babric / Ornithe / Rift / NilLoader 取自各自官方账号头像，
# ModLoader 官方没有 logo，按 Minecraft 木箱风自绘）
LOADER_ICONS["babric"] = "iVBORw0KGgoAAAANSUhEUgAAACAAAAAgCAYAAABzenr0AAACVklEQVR42u2Xz24TMRDGf2N786dtRC5FQogLJ0CcuPEAvfC89AF4hyIOqFcaBILQAAnZXQ8He/8l3qgSLOVQS5ZW9uz425nZbz7LcrlUAFBQBSQ8DzKib5H4DK7Zs4jLBjy8AaFlAVpWABTE4jcryusFGDNsAHyJnd3HTOegJQ5VxDnK6wXfL14j2TimYggABt2uOX56xvjkFM2LdgoMko0RNywA1IPYesl1DFSbOciofGsPALQ124nrcZZM8iE73XuvlQIB4zrhCYh94hwJdlWkRGLkUra22RcTz2iASuABQX2O5ptuwRQbflych3UxYS3fMH38ktGDZ2j+K5hmY/JPl/x8/wZxoybM4jh+/gozmYEvAAN4xE0QOwK0ioAiNgsF2AaQjxJhVSSbYqZz1K0BCcU7OkqmxYxPMNN7EUD0pb6OnusWYNGtWF/0pN+Hvcqpt+nwQyCctu1Orbj+IpIDBdje/zM7wy2POwC3DmCfivdos49Sm1/pIH3v0XuvHjBdPVA1jmRPyZBsGm0FySaIzdK2bhw6rLf1n6C+AJ/SA6tFOLgWDtsIQlroDcXqI3L1NuwjiM0ovn1ovdtEKv98GUhKy8gZXT0gy69fVLIJ26t3XT0Q1VmgzF0eKsMXtHBhDGJcgofy2Ad29MCjF2i+voEeSORWjAPr0vneS8FoCD2gN5dtycLWOx64A/BfUrHUsmuwm0ntPyVItETzdZfjh7iY5OuO0nJI4GY7O+XoyRli7IAAwr3QzR+GfiBSqeLIhD0N5a9fT7rNqJ2C4t9UXqsd/wbqXTBIhf5sbAAAAABJRU5ErkJggg=="
LOADER_ICONS["ornithe"] = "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"
LOADER_ICONS["rift"] = "iVBORw0KGgoAAAANSUhEUgAAACAAAAAgCAYAAABzenr0AAAFYklEQVR42pWXS2yUVRTHf/d+38x0Hl+nM50+py1pSwuEl2jUTTUuCBuREBNNCIRGcWWIgYXBhbrwERJdgAYTFpLGsDAaJT5w5cJ3fADhISyMgiIVWtpibYqd1/cdF71f/abMo73Jyfe4955z7rnn/M85iupDARpwzXcL8DDwILAB6AFSZm4a+BO4AHwDfAaMmzkL8ABhGUMH3tcDbwHXDZMFUoa4k8aAo8BdVXjWHJZ5RoFXgbkAYw8oGat4i/67Zi74Pw+8BsQX8a4rfBD4IcCoGGTsn7pNW5JQqpIFPLPH/z4FrKmnhD+xCbhWSbBPtlFiTzwpj0YTokCsylcRVOQ6cH81Jfz76Qf+CgivxHTBAidbsnIs3SaA6CprDZXMcxxYvdgnfG+PAT/VE66NAr1WSCa6+uX3zj5ptSxRS1fiHOAYmUqbFw94HrjXLLRrxaYATyQacZRFp20zHEsiZq6Of5WAjcCLRqZWZt9q4CwQMt+qWmx6QJ8d4uu2bmJKoxVMuS5D49cYc0sos6bKCDr1PcAlbX7sBSLmXVU7uTJTLyczZLRFASEnQrcd4mAyYzarWpbwDRgB9vlmyQBHgES10yuz0AX2Ok3sd9LkgJjShJViToRN4QgTnsupQg67Nuz5MlYAxy3gMWBXtdPrAB7viDkca+5gVjxG3RK/FAtMeS62UsS1Zns0waVigYulAlbguBUU8Aw4/Qowshg4/LgOxvYBJy2F7gEZaW6XoUhUYgEAatJatkUT8kGmUwrdg7LfSZVFjXUnZPsR8S7AafPhVgqfDaGIfNqSlfFsv2yLxsvm9sSTcqAxXYaG26MJudbZJx9lsrI2FK4Wkj64/QxwczHKOVrLQ5GYvJlqlamulXKls1fWGWYRpUSDPBlvFOlZJbJitRxKtYgFYhtF+u2QnG1fIZNdK+WNVKtsbohJWmuJKiUhs9/Im7GBJv9yOi2bLQ0xdsUbGYpEiVgWeMIL05NcLBawjY8LQqPWxmOElLbwgJDMx/HlUpHnpic42drFM8lmnkok+TGf4/1/Z/giN8eVUsEPVYfg3YeUkrjS0qIt2dIQk8OpFhnt7Jd/ugZkn9NU5hOO0nKwKSMj6XbptUNlJn460SSTXf3yW2evvJLMyFAkKkmtJaJUpfRdfgWLacAOy9F0m0jPKvmurUeG443SZdl3rGvWljwec+T7th6Z7R6Ql5LN0l5h3SKaUcAZ4G4fGoPJQQKotrUhzkimg4xlcbVY5HKpwFW3RN4TOiybNeEwg3aYC4U8u6ducL6YX8DfsuP+j4gKuKSAd4DdJgoqpkllJjeGwpzIZGm37Xk4U/OolxehQSk+n7vNjqkx/vZc7EBYVRi+rPc08GWtkskvdWwU54sFhqfGmPPmIfiW5zLhungCZ/I5dhrhViDQa6AhwFeWKRSGDRRXzQWeSZF/uCVchK2xBHMihJWmJB47psa4XCpioRaq2BoJSQO3gH3aOOGJgGmqDtfsPDI7zal8jqjSJJRi5PYMpws5bBRu/eLXd6uPTfEDwDpTQLqVSrAg+aG4M+ZIoWdQrmf7ZcAOLaUgCRaveVPal9Vnr9erhoLlmKOUjGb75MNMR9n/OuTzPhyU7UddwoRkMFlULcsAOZ5ul2edlCgQG1VPeCmA/8lAgJVFwKBpKmoq4VfFu2ONsrkhtpyidBJYWy3q/Ku4D7hRqyz3zb0+FJZWbdW7c9/sN4GhpfYGawPXUVWRKtheqTE5Z1q8ZXVHjnHMXIBRpfarUtsWVPxQIOPWFV6pkdwIvA1MsDRP9+96xOSYms2pWkZ7ngUeAR4wSvX4+RyYNe35eeBb4BNgdCnt+X80jfdf/mwwXgAAAABJRU5ErkJggg=="
LOADER_ICONS["nilloader"] = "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"
LOADER_ICONS["modloader"] = "iVBORw0KGgoAAAANSUhEUgAAACAAAAAgCAYAAABzenr0AAABYUlEQVR42u2XsUrDUBiFv7TF0UFLCkFLgq0iWMTayUGqQ0FXwaHg6uDgoKsP0MEn6AP0Heykg1vR0hSpZtC2oBJQdKpLcp0KTUBMjU075B9/bnLOPZzz33thzCW5G4WMLEYJWNVNB2bMDZ5Ly6PetBgkEQkYnFxadqgsucEXkzND/fDy5gmAfFb1tP6h8w5AzTCp6qYUGbcJQwIhgdhPrh62vH6nxKf9KVCulDg6OXD0Do+LlCul/1HgtzwL2ya1MMfWuoYQgqvbNnJiFmHbnmZBfw748sDbq0lcSQCQVBW6nZdgTfj82EHRkgCsrC7RrN8HTaCLos0DsJxJcdcwgkvBvmVzcd1irbBNo/1BDuj1vrAs21MSfKegX3q9xV5xx9fu/5SCaDRCPqsy1ftkY3OXs9NzR3/YFITHcXgWTJ4CXs3k14ThhWRiCEhBP0wGh5BDgapuSjXDDBR8Ih6nY69vSgOXQV+TgO4AAAAASUVORK5CYII="

def effective_type(vj, vid=""):
    """按版本号纠正 type。

    MCL 早期下载预发布版本时把 json 的 type 写成了 release，结果列表里
    26.4-pre-2 这类版本还是草方块图标、还显示「正式版」。这里以版本号为准做纠正。
    愚人节版本（3D Shareware v1.34 / 20w14infinite 这类）json 里 type 是 snapshot，
    也要按 manifest 的愚人节清单认出来，不能标成预览版。
    """
    t = str((vj or {}).get("type") or "").strip()
    name = str(vid or (vj or {}).get("id") or "").strip()
    try:
        from . import manifest
        if manifest.is_april_fools({"id": name}):
            return "april"
    except Exception:  # noqa: BLE001
        pass
    if _APRIL_RE.search(name):
        return "april"
    if _PRE_RE.search(name):
        return "snapshot"
    return t or "release"



LOADER_ICONS["neofabric"] = "iVBORw0KGgoAAAANSUhEUgAAASwAAAEsCAMAAABOo35HAAAAeFBMVEUAAADFysW7u7usqqyLjYuJiYmDg4N/f397fXt4eHhvb29nZ2d8Yj1iYmJfX190WjVaWlpTU1NdSSxJSUlXQyZUQihCQkJBNCI+MBwyJxgvJRcjGxBYAQFWAABHAQJIAABCAAA3AAAsAwAwAAApAAAnAAAeAAAUAAD2PJi/AAAAAXRSTlMAQObYZgAACv1JREFUeNrt29t62lYQhmEhkUR1IBvTEmrSJm7j+v7vsIM0D/9iZu2wbGzg/w7XgRFvbG1mKQ1jjDHGGGOMMcYYY4wxxhhjjDHGGGOMMcYYY4wxxhhjjDHGGGOMMcYYY4wxxhhjjDHGGGOMMcYYY4wxxhhjjDHGGGOMMcYYY4wxxhhjjDHGGGOMMcYYY4wxxhhjjDHGGGOMMcYYY4wxxhg78+YSFaqpyFVNRa5qKnLVUdn6vqdKJZVErmoqclVTkauKqusMFk/1SaqhHvHKmKUKuXgjEaf69UudwMX7rgSVZLnmvE1NUZGrmopcVVQ/fh324we5Gq03VLtCKolcSrUrpNICKnKBakipwpSKXEoVJlSmv+xCd71cve3nzwMq6YDr4aFD18Xlhgld91MClbankmazLqyVroFrroFK+jmkVEippJl0QHUNXPMgpRqwtL9sD9psCFRXwDU3KRWw7u8PqP79F1hjoLpwrplkhjAOSwqoHJbUHiQLl8g10wyVw5KUymJ5Ll24NK5ZEKg8liZUHguB6rK4QIUwTvBYmsMygerCuOTIDZWdvrRFrK7zWBfINR/bU6Hgtun+Po/12EkBlXSBXHOkVGFKJVhSGuvxUbB2geqyuECFdPoSzqvasVEojvW4q9NAdVFcnmoooBoDluSxHsfCx8IL5PJUmlKhAOu//4AFK2BdCFeZCikVCrCUC3+DwLpQrrnJ2Oj0BT0AS7kGKoN1kVx9PzcdzPZ0+oLEBFjKJVQ1WOifs+TqhwyWBCoNVBZLejBYJSrp/Lj6fQZLUiqkVDVYRarz4gKV50rN9vZPM4sC1qZAdX5c894GLMz2wtEesBaLDNZms8lSnR/XXPJcBksC1QGWlMDa7Kql+lt681yYFNsMlqRUFkuKYG3G6qneMBeoMlzA0oTJYGl/GKzbjVZL9Ya5QJXnqsf6Q7lGqts9Vh3Vm+dyd1WtZPdQ67GUa6ByWPVUc8lNot2/6KmpNFBpoJLu77NYj4/AUi6h8lj1VBqoNFBpJ6VCSoWUasCSUlhCZbGkW4N1HBVSKqRU6KRUSKlQ32kjURRLpOqx6qmQUiFQnY7LnchjF3dgaQbrUftchVVPhdpI7t7mNFfAgEpKctnZnvm9EqzPn3NYd3eTqHzuIeMlqRCoMlx2tqdUIZaUwrqTJlL5lAq9JBUCVZLLzvYGKoslxbDuhiZT+UD1clyRgypgdcDShMpgad8s1p1mqb5/L1C545CLom1ue3GqoSyVx3pIYn37FmL9/nsc6/tQjmosoJImc02n0pJUR2Ip10gFLEOlpagQqKZzTadCMSptkcfabIClXAOVwQIVSlEhUJ2Oy1M5m1mbxFos0lgbCViaODksUKE0FQJUlOv5H7ETB2U2o1Jci11RLKGqx6qnqueqmUhMp9KCz0xzLcY81kYrYk2gynFVDXCmUyF8ZpLLzvaUCk8zi0UWa7udQJXmKs+7plOVj8NmZ3tKFWBJSaytdDyVW+ntUZbHg89IVc9lZ3sDlcGSoljboWOp3Gq/yxxhPdd0qnouO9sTKoOlOaytdiyVBirNHF0l13Sqei5gabcprD//PMC6vQXWUVRIqRCO7Bm5vpSpylzHYynXSOWx5kWr4vZJiyq51mWsL3muVspytehzAesOWMo1UFksTxU9NR1H1Ul5qnUNVpwLVFmuNgyzPYul8ypgKdetZLA8VfLUdASVlqGqxvJcoEpygQpYUhxLqByW5LA8VfbUVEuFElS1WCmu3EfC0mJJHkuo6rDmhbxMLRWKUB2N9eHD3OROjyUuzPYOsfZPM7/9lsWKypgFk11rY2WvDJ8+PQkrygWqMtfhbA+jPWBJSSxPpaWp7HqbKkP1ZCzPBaoKLjvbU6oAayiCFaVCCSoEqlQJqklYngtURS4721MqgyU5LE9lSlAhUKWKUE3G8lyzSi5gaUrlsMCVp0JuzY4+W5QY6HqqSVgTueqxwFVH5dbbsQzVWJ7qeKzlEljTuMpYW3UCVxUVUiqUoEJFKmCtVmUsCVjTuBaLHNZ2K1iGq5IKKRVKUKEUFVKqOiwpgvX+/ZFc44N0Cmu7qzu0gkVKy33TiIxZsPW9oXIpVQ2WFsE6igtThxjWdqzruoBKynO1QzmqsRzVkKEyCVUtFrQcVj3X4YjGYt1utW4XqPJcIEhRoTSVBirX19WxWPhLBFY1V6vZ2Z5S3QJrDFRprvagFBVKUKEU1denYUkOS3pX5HJYEkZ7DksyWF3nPqLN564vbsFeK5ZxqqdjSRGsd7VcdranVAbLcXVD7sfnqIY65BbsxUK+YIxqEpZ047EquYClCZPDQqDS3I/OUYU6dgHwoPJYq6/PgHVzY7HquGqxkFIh92PTVNBxC/MwpXJYYlOPhRyWZLDquIpYbWdyC6BIcPUzU1/ah/i41AyVw2rqcliSwSpztbtyWO4aFl3IcukmF9IFU0j1EVgBlcdq6nNYErDKXPhGKSx3yY8upLhAFepgwQYqj7VeeazmuICFgFXgasNiWO4OKbqQ5erDQJXiUiqHtV57rOb4gIWAleFqbRYLmJV5rq7P57mUClhK5bCapwUsBKwEVy8luJRKmsjVxbbAertgqCyWUhms5ukBC72LFVIlufZU07i61OYqqDRQRbCEyWE10/JYy2WSq0cxLlBN4Opy2/ZKhSyVBCqL1UzPYyW4ql7FmMjV2eYmpUIfbUrlsJrnyWIluN6/t6eNKVxKk+fSz0m3XDospUKGanIOS/JYEqikCVxgyXD1WoYqgrW2WarpOSzJY0k4/AlcIElz9UEpKslS+TzV9ICFPJakhz6BC1RJrt7kqTRD5WteJmAhjyXNTQ6iyFV+Rae3WSrt1FQIWMhgpbnA8NJcy6DTUyGPdXMDrAwXCF6aa4mAtVqdkAo5LAlYWa4OvRjX0jRSSSelQg5LMljxrY0OVXGV35ezu7Afl7aRSjoxFXJYUgTr3SSu8gtgdhdWYDzWSjs5FXJYkseawFV+o2m+b0/lsTBRfwUqBCxksZ7MVXjnRKmQUlmscPsBVK8SsJDH8lx9Zytgea7k47KhcljN6wUsZLAcVy9luRKz0RwVMlQGq3ndDFZmawNUWa7MKDlNhUDlsZrXD0iFrQ1QpbkKk/cUFQJVbMv0DXO5GU5vKt50dpbLUdmUChmqN8sVGXjZZ5Ms17BQRYWUCoHqbXN5LCmkynLtFyqo0FcbqN4213LpsSRQZbi6sHoq3+tQTd/aSD5id8UqqXzNm6y8tQEs/6J4/jfLT0HPlqq8teGxMlytlqaSzp3Kc+G9OIeV5GqDUlQea7U6MyrksCSDleBqTZ5KM1QeqzmfHJZksOJcbg5q/jcEsEA1dIZUyGFJBqvE1Y8FVMAClXaWVMhhScAqcvVIqSwWqKQzpULAQsDKcvWHKRWwlAqB6mwDFgJWkqs3iZLBUioEqjMOWEiwfFkqj7UygeqsAxb6ECtNhbANYQLVmQekAleKCmEbwtSga+H60h+0/mTDNoSjujouWQyo1h4L2xCG6vK5lh5L2lN5LEypUHOZeayl4dJ1pbJY0W2Iy81hSQ5LWmuGCoHqknNYUg1WdBvi8rNY0k0Jax3bhriOPNbNTQ5rvfZYzfXksKQYllI5rOa6clhSDGs9dp1UyGFJwDJdKxXyWMtliLVaeazmevNYI9dIFWCRapfFGrkGqhCLVGMOS3IvzZKq0SqwSIVKWBQ6KI5FqkQxLFIl81ikymSxKFLBRaojuEh1BBep2DX1P3Y5vezZjx8HAAAAAElFTkSuQmCC"


def parse_loader_vid(vid):
    """从版本文件夹名解析 (游戏版本号, 加载器key, 加载器版本)；识别不了返回 None"""
    import re
    # MCL 标准命名：1.21.8-Forge_58.0.0 / 1.21.8-NeoForge_21.1.0 / 1.21.8-Fabric_0.16.9
    m = re.match(r"^([0-9][0-9.]*)-(Fabric|NeoFabric|Forge|NeoForge|Quilt|OptiFine|LiteLoader)_(.+)$", vid)
    if m:
        _names = {"fabric": "Fabric", "forge": "Forge", "neoforge": "NeoForge",
                  "neofabric": "NeoFabric",
                  "quilt": "Quilt", "optifine": "OptiFine", "liteloader": "LiteLoader"}
        key = next(k for k, n in _names.items() if n == m.group(2))
        return m.group(1), key, m.group(3)
    # NeoFabric 安装器原生目录名：neofabric-loader-1.2.0-1.21.11
    m = re.match(r"^neofabric-loader-([0-9][0-9.]*)-([0-9][0-9.]*)$", vid)
    if m:
        return m.group(2), "neofabric", m.group(1)
    m = re.match(r"^(fabric|quilt)-loader-(.+)-([0-9][0-9.]*)$", vid)
    if m:
        return m.group(3), m.group(1), m.group(2)
    m = re.match(r"^([0-9][0-9.]*)-(forge|neoforge)-(.+)$", vid)
    if m:
        return m.group(1), m.group(2), m.group(3)
    for key in ("optifine", "liteloader"):
        m = re.match(r"^([0-9][0-9.]*)-" + key + r"[_-]?(.*)$", vid, re.IGNORECASE)
        if m:
            return m.group(1), key.lower(), m.group(2) or ""
    return None

_FORGE_PROMOS = None


def forge_recommended(mcver):
    """该 MC 版本的官方推荐（recommended）Forge 稳定版，如 1.20.1 → 47.1.3；失败返回 None"""
    global _FORGE_PROMOS
    if _FORGE_PROMOS is None:
        try:
            raw = net.get_bytes(
                "https://files.minecraftforge.net/maven/net/minecraftforge/forge/promotions_slim.json",
                timeout=20)
            _FORGE_PROMOS = json.loads(raw)
        except Exception:  # noqa: BLE001
            _FORGE_PROMOS = {}
    promos = (_FORGE_PROMOS or {}).get("promos") or {}
    return promos.get(mcver + "-recommended") or promos.get(mcver + "-recommended-" + mcver)


def neoforge_versions(mcver):
    """该游戏版本的 NeoForge 版本（官方源被墙时走 BMCLAPI 镜像）"""
    vs = _meta_versions([NEOFORGE_MAVEN_MIRROR, NEOFORGE_MAVEN_META])  # 镜像优先，国内快
    # NeoForge 版本号前段对应 MC：1.21.1 → 21.1.x；1.21 → 21.0.x；26.3 → 26.3.x
    prefix = mcver[2:] if mcver.startswith("1.") else mcver
    if re.fullmatch(r"\d+", prefix):
        prefix += ".0"
    prefix += "."  # 必须带点，否则 21.1 会误匹配 21.11.x
    out = [v for v in vs if v.startswith(prefix)]

    def rank(v):
        m = re.match(r"[\d.]+", v)
        base = [int(p) for p in m.group(0).split(".")] if m else [0]
        prerelease = 1 if ("beta" in v or "alpha" in v or "snapshot" in v) else 0
        return (prerelease, base)

    out.sort(key=rank)
    return _newest_first(out)


def liteloader_versions(mcver):
    """该游戏版本的 LiteLoader 版本（官方 2017 年停更，最高 1.12.2）"""
    data = net.get_json(LITELOADER_VERSIONS_URL, timeout=20)
    entry = (data.get("versions") or {}).get(mcver)
    if not entry:
        return []
    # versions.json 结构：versions[mcver] = {"repo":…, "snapshots": {"com.mumfrey:liteloader": {md5: {"version":…}}}, "dev":…}
    out = []
    for branch in ("snapshots", "releases"):
        blk = (entry.get(branch) or {}).get("com.mumfrey:liteloader")
        if not blk:
            continue
        for md5, info in blk.items():
            if isinstance(info, dict) and info.get("version"):
                out.append(str(info["version"]))
    seen, uniq = set(), []
    for v in out:
        if v not in seen:
            seen.add(v)
            uniq.append(v)
    return _newest_first(uniq)


def optifine_versions(mcver):
    """OptiFine 版本列表（BMCLAPI 镜像，返回如 HD_U_J6_pre12 / HD_U_C9）"""
    try:
        data = net.get_json(f"https://bmclapi2.bangbang93.com/optifine/{mcver}", timeout=20)
    except Exception:  # noqa: BLE001
        return []
    out = []
    for x in data:
        t = x.get("type", "")
        if not t:
            continue
        p = x.get("patch", "")
        out.append(f"{t}_{p}" if p else t)

    def _of_key(s):
        if "_" in s:
            t, p = s.rsplit("_", 1)
        else:
            t, p = s, ""
        n = 0
        m = re.search(r"\d+", p)
        if m:
            n = int(m.group())
        return (t, n)

    out.sort(key=_of_key)
    return list(reversed(out))


def optifine_installer_url(mcver, ver):
    """OptiFine 安装器 jar（BMCLAPI 镜像）"""
    if "_" in ver:
        t, p = ver.rsplit("_", 1)
    else:
        t, p = ver, ""
    u = f"https://bmclapi2.bangbang93.com/optifine/{mcver}/{t}"
    if p:
        u += f"/{p}"
    return u


def fabric_api_download_url(mcver):
    """Modrinth 上 Fabric API（P7dR8mSH）对应版本的 jar 下载地址；查不到返回 None"""
    import urllib.error
    url = ("https://api.modrinth.com/v2/project/P7dR8mSH/version?game_versions="
           + urllib.parse.quote(json.dumps([mcver]))
           + "&loaders=" + urllib.parse.quote(json.dumps(["fabric"])))
    try:
        data = net.get_json(url, timeout=25)
    except Exception:  # noqa: BLE001
        return None
    if not data:
        return None
    files = (data[0].get("files") or []) if isinstance(data, list) else []
    if not files:
        return None
    return files[0].get("url")


def quilt_api_download_url(mcver):
    """Modrinth 上 QSL / Quilted Fabric API（qvIfYCYJ，Quilt 官方 API 项目）对应版本的
    jar 下载地址（loaders=quilt）；查不到返回 None"""
    url = ("https://api.modrinth.com/v2/project/qvIfYCYJ/version?game_versions="
           + urllib.parse.quote(json.dumps([mcver]))
           + "&loaders=" + urllib.parse.quote(json.dumps(["quilt"])))
    try:
        data = net.get_json(url, timeout=25)
    except Exception:  # noqa: BLE001
        return None
    if not data:
        return None
    files = (data[0].get("files") or []) if isinstance(data, list) else []
    if not files:
        return None
    return files[0].get("url")


def liteloader_installer_url(mcver, ver):
    """LiteLoader 安装器 jar（m2 仓库布局），GUI 安装器双击/命令行运行"""
    data = net.get_json(LITELOADER_VERSIONS_URL, timeout=20)
    entry = (data.get("versions") or {}).get(mcver)
    if not entry:
        raise ValueError(f"LiteLoader 不支持 {mcver}")
    repo_url = (entry.get("repo") or {}).get("url", "")
    base = repo_url.rstrip("/")
    return f"{base}/com/mumfrey/liteloader/{ver}/liteloader-{ver}.jar"


# ================================================================ 中文翻译
# 下载页（模组/资源包/光影）列表名是英文，这里补中文：先查本地常用表，再查磁盘缓存，
# 最后走 MyMemory 免费接口（带限流保护），失败就返回空串，界面继续显示英文原名。
_ZH_CACHE: dict = {}
_ZH_LOCK = threading.Lock()
_ZH_LOADED = {"done": False}

# 常用中文名（key 为小写、符号归一化后的英文标题）
KNOWN_ZH = {
    # 模组 · 基础/前置
    "fabric api": "Fabric API",
    "forge": "Forge",
    "neoforge": "NeoForge",
    "quilt": "Quilt",
    "architectury api": "Architectury API",
    "cloth config": "Cloth Config 配置库",
    "geckolib": "GeckoLib 动画库",
    "curios": "饰品栏",
    "patchouli": "帕秋莉手册",
    "mod menu": "模组菜单",
    "catalogue": "目录",
    "configured": "配置界面",
    # 模组 · 优化/性能
    "sodium": "钠",
    "sodium extra": "钠 · 扩展",
    "lithium": "锂",
    "starlight": "星光",
    "krypton": "氪",
    "indium": "铟",
    "iris": "Iris 光影",
    "iris shaders": "Iris 光影",
    "oculus": "Oculus 光影",
    "embeddium": "Embeddium 渲染",
    "rubidium": "铷",
    "optifine": "高清修复",
    "entity culling": "实体剔除",
    "ferritecore": "铁氧体核心",
    "modernfix": "现代修复",
    "memory leak fix": "内存泄漏修复",
    "clumps": "经验聚合",
    "smooth boot": "平滑启动",
    "spark": "Spark 性能分析",
    "chunky": "区块预生成",
    "distant horizons": "远处的地平线",
    "distanthorizons": "远处的地平线",
    "rees sodium options": "钠选项重排",
    "better fps": "更好的帧率",
    # 模组 · 大型内容
    "create": "机械动力",
    "create steam n rails": "机械动力：蒸汽与铁轨",
    "create crafts additions": "机械动力：工艺与附加",
    "create additions": "机械动力：附加",
    "create aeronautics": "机械动力：航空",
    "create big cannons": "机械动力：大炮",
    "create deco": "机械动力：装饰",
    "create design n decor": "机械动力：设计与装饰",
    "create copycats": "机械动力：仿制",
    "create connected": "机械动力：连通",
    "create diesel generators": "机械动力：柴油发电机",
    "create jetpack": "机械动力：喷气背包",
    "create enchantment industry": "机械动力：附魔工业",
    "create central kitchen": "机械动力：中央厨房",
    "create structures": "机械动力：结构",
    "create garnished": "机械动力：精致食物",
    "create mechanical extruder": "机械动力：机械挤出机",
    "create ultimate factory": "机械动力：终极工厂",
    "create ore excavation": "机械动力：矿物采掘",
    "create confectionery": "机械动力：糖果工坊",
    "create dreams desires": "机械动力：梦想与欲望",
    "create patterns n things": "机械动力：图样与物件",
    "create bits n bobs": "机械动力：零碎零件",
    "create teleporters": "机械动力：传送器",
    "create power loader": "机械动力：动力装载机",
    "create sifting": "机械动力：筛分",
    "applied energistics 2": "应用能源 2",
    "refined storage": "精致存储",
    "mekanism": "通用机械",
    "thermal expansion": "热力膨胀",
    "immersive engineering": "沉浸工程",
    "industrial craft 2": "工业时代 2",
    "ic2": "工业时代 2",
    "gregtech": "格雷科技",
    "botania": "植物魔法",
    "thaumcraft": "神秘时代",
    "ars nouveau": "新生魔艺",
    "blood magic": "血魔法",
    "mahou tsukai": "魔法使",
    "irons spells": "铁之法术",
    "forestry": "林业",
    "railcraft": "铁路",
    "galacticraft": "星系",
    "ad astra": "星际",
    "twilight forest": "暮色森林",
    "biomes o plenty": "超多生物群系",
    "alex s mobs": "Alex 的生物",
    "ice and fire": "冰与火之歌",
    "cobblemon": "方块宝可梦",
    "pixelmon": "精灵宝可梦",
    "epic fight": "史诗战斗",
    "tacz": "TACZ 枪械",
    "timeless and classics zero": "TACZ 枪械",
    "farmers delight": "农夫乐事",
    "quark": "夸克",
    "supplementaries": "增补",
    "waystones": "传送石碑",
    "construction wand": "建筑魔杖",
    "building gadgets": "建筑小工具",
    "worldedit": "WorldEdit 创世神",
    "litematica": "投影",
    "minihud": "迷你 HUD",
    "tweakeroo": "微调",
    "carry on": "搬箱",
    "toms simple storage": "Tom 的简易存储",
    "functional storage": "实用存储",
    "storage drawers": "抽屉",
    "ftb quests": "FTB 任务",
    "ftb chunks": "FTB 区块",
    # 模组 · 界面/工具
    "jei": "JEI 物品管理器",
    "just enough items": "JEI 物品管理器",
    "rei": "REI 物品管理器",
    "roughly enough items": "REI 物品管理器",
    "emi": "EMI 物品管理器",
    "journeymap": "旅行地图",
    "xaero s minimap": "Xaero 的小地图",
    "xaero s world map": "Xaero 的世界地图",
    "appleskin": "苹果皮",
    "jade": "Jade 提示",
    "wthit": "WTHIT 提示",
    "the one probe": "探针",
    "simple voice chat": "简易语音聊天",
    "voice chat": "简易语音聊天",
    # 资源包
    "fresh animations": "清新动画",
    "stay true": "保持真实",
    "faithful": "忠实",
    "purebdcraft": "纯 BD 工艺",
    "john smith legacy": "约翰·史密斯 传承",
    "dokucraft": "道库工艺",
    "soartex fanver": "Soartex 粉丝版",
    "better leaves": "更好的树叶",
    "vanilla tweaks": "原版微调",
    "bare bones": "极简像素",
    "unique dark": "独特暗色",
    # 光影
    "bsl shaders": "BSL 光影",
    "complementary reimagined": "互补重制光影",
    "complementary shaders": "互补光影",
    "sildur s vibrant shaders": "Sildur 鲜艳光影",
    "photon shader": "Photon 光影",
    "photon": "Photon 光影",
    "bliss shader": "Bliss 光影",
    "bliss": "Bliss 光影",
    "makeup ultra fast shaders": "极速光影",
    "chocapic13": "Chocapic13 光影",
    "kappa shader": "Kappa 光影",
    "nostalgia shader": "怀旧光影",
    "rethinking voxels": "重构体素光影",
    "seus ptgi": "SEUS PTGI 光影",
    "sonic ether s unbelievable shaders": "SEUS 光影",
    "super duper vanilla shaders": "超原版光影",
}


def _zh_norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def _zh_cache_path():
    return paths.mcl_dir() / "cache" / "zh_cache.json"


def _zh_load():
    if _ZH_LOADED["done"]:
        return
    _ZH_LOADED["done"] = True
    try:
        with open(_zh_cache_path(), "r", encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict):
            _ZH_CACHE.update({str(k): str(v) for k, v in d.items() if v})
    except Exception:  # noqa: BLE001
        pass


def _zh_save():
    try:
        p = _zh_cache_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".json.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(_ZH_CACHE, f, ensure_ascii=False, indent=1)
        tmp.replace(p)
    except Exception:  # noqa: BLE001
        pass


# 只表示「本体移植版」的后缀，不再加冒号说明（Create Fabric 还是机械动力本体）
_ZH_BODY_SUFFIX = {"fabric", "forge", "neoforge", "quilt", "liteloader", "legacy",
                   "reforged", "port", "unofficial", "edition", "fixed", "mod"}


def _zh_known(title: str):
    n = _zh_norm(title)
    if not n:
        return None
    hit = KNOWN_ZH.get(n)
    if hit:
        return hit
    # 前缀命中：本体名 + 附属名，例如 Create Aeronautics / Create Big Cannons。
    # 以前这里直接返回本体中文名，一堆附属模组全显示成「机械动力」分不出谁是谁，
    # 现在保留附属名，拼成「机械动力：航空」这种写法。
    best = None
    for k, v in KNOWN_ZH.items():
        if len(k) >= 5 and n.startswith(k + " "):
            if best is None or len(k) > len(best[0]):
                best = (k, v)
    if not best:
        return None
    base = best[1]
    rest = n[len(best[0]):].strip()
    if not rest or rest in _ZH_BODY_SUFFIX:
        return base
    sub = KNOWN_ZH.get(rest)
    if not sub:
        with _ZH_LOCK:
            sub = _ZH_CACHE.get(rest)
    if not sub:
        sub = rest.title()  # 没有现成译名就留英文附属名，至少能和本体区分开
    return f"{base}：{sub}"


def _my_translate(text: str, timeout: float = 10) -> str:
    """MyMemory 免费接口，单条翻译；失败抛异常。"""
    q = urllib.parse.quote(text[:2000])
    url = f"https://api.mymemory.translated.net/get?q={q}&langpair=en|zh-CN"
    data = net.get_json(url, timeout=timeout)
    if not isinstance(data, dict) or data.get("responseStatus") != 200:
        raise RuntimeError(str((data or {}).get("responseDetails") or data.get("responseStatus"))
                           if isinstance(data, dict) else "bad response")
    zh = ((data.get("responseData") or {}).get("translatedText") or "").strip()
    zh = zh.replace("&#39;", "'").replace("&quot;", '"').replace("&amp;", "&")
    if not zh or _zh_norm(zh) == _zh_norm(text):
        raise RuntimeError("no translation")
    return zh


def zh_reverse_query(query: str, limit: int = 3) -> list:
    """用户拿中文名搜（比如「我的世界交通铁路」）：用本地「英文→中文」表反查英文原名。
    完全相等 > 以它开头 > 包含它，越短越靠前；没命中返回空列表。"""
    try:
        _zh_load()
    except Exception:  # noqa: BLE001
        return []
    q = re.sub(r"[\s\-_:：、，,。.（）()\[\]【】]+", "", (query or "")).lower()
    if not q:
        return []
    pairs = []
    try:
        with _ZH_LOCK:
            pairs.extend(list(_ZH_CACHE.items()))
    except Exception:  # noqa: BLE001
        pass
    for en_key, zh in KNOWN_ZH.items():
        pairs.append((en_key, zh))
    exact, head, fuzzy = [], [], []
    for en, zh in pairs:
        z = re.sub(r"[\s\-_:：、，,。.（）()\[\]【】]+", "", str(zh or "")).lower()
        if not z or not en:
            continue
        if z == q:
            exact.append(str(en))
        elif z.startswith(q):
            head.append(str(en))
        elif q in z:
            fuzzy.append(str(en))
    out = []
    for bucket in (exact, head, fuzzy):
        for en in sorted(bucket, key=len):
            key = en.strip()
            if key and key not in out:
                out.append(key)
            if len(out) >= limit:
                return out
    return out


def translate_zh(title: str, timeout: float = 10) -> str:
    """单个英文名 → 中文；查不到返回空串（界面继续显示英文）。"""
    t = (title or "").strip()
    if not t:
        return ""
    _zh_load()
    known = _zh_known(t)
    if known:
        return known
    with _ZH_LOCK:
        if t in _ZH_CACHE:
            return _ZH_CACHE[t]
    try:
        zh = _my_translate(t, timeout=timeout)
    except Exception as e:  # noqa: BLE001
        log.debug("翻译失败 %s: %s", t, e)
        return ""
    with _ZH_LOCK:
        _ZH_CACHE[t] = zh
    _zh_save()
    return zh


def translate_zh_many(titles, workers: int = 6):
    """批量翻标题：本地表/缓存命中不发请求，其余 6 线程并发；返回 {英文: 中文}。"""
    _zh_load()
    res, todo = {}, []
    for raw in titles:
        t = (raw or "").strip()
        if not t or t in res:
            continue
        known = _zh_known(t)
        if known:
            res[t] = known
            continue
        with _ZH_LOCK:
            cached = _ZH_CACHE.get(t)
        if cached:
            res[t] = cached
            continue
        todo.append(t)
    if not todo:
        return res
    from concurrent.futures import ThreadPoolExecutor

    def one(t):
        try:
            return t, _my_translate(t, timeout=10)
        except Exception:  # noqa: BLE001
            return t, ""

    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(todo)))) as pool:
        pairs = list(pool.map(one, todo))
    new = {}
    for t, zh in pairs:
        if zh:
            res[t] = zh
            new[t] = zh
    if new:
        with _ZH_LOCK:
            _ZH_CACHE.update(new)
        _zh_save()
    return res
