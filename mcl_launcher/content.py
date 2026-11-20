# -*- coding: utf-8 -*-
"""MCL 启动器 - 内容下载：Modrinth(模组/整合包/数据包/资源包/光影) + 整合包安装 + CurseForge"""
import json
import logging
import re
import urllib.parse
import zipfile
from pathlib import Path

from . import net, paths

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
    "iris": "Iris", "": "全部",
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
    data = net.get_json(f"{CFW_API}/minecraft/mc-mods/{slug}", timeout=25)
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
        "versions": [str(v) for v in (data.get("versions") or [])][:6],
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
            hits_all.append({
                "project_id": h.get("project_id"),
                "title": h.get("title", ""),
                "slug": h.get("slug", ""),
                "description": (h.get("description") or "")[:180],
                "author": (h.get("author") or ""),
                "downloads": h.get("downloads", 0),
                "loaders": h.get("display_categories") or h.get("categories") or [],
                "versions": (h.get("versions") or [])[:3],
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
        "version_number": v.get("version_number", ""),
        "game_versions": v.get("game_versions", [])[:3],
    }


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
            "url": f.get("url", ""),
            "filename": f.get("filename", "download"),
            "sha1": (f.get("hashes") or {}).get("sha1"),
            "date": (v.get("date_published") or "")[:10],
        })
    return out


def modrinth_project_dependencies(project_id: str) -> list:
    """收集该项目的必装前置（required dependencies），按加载器分组：
    返回 [{project_id, title, loaders: [Fabric, NeoForge...]}]，按依赖出现顺序去重。"""
    data = net.get_json(f"{MODRINTH_API}/project/{project_id}/version", timeout=30)
    deps = {}
    order = []
    for v in data:
        loaders = [l for l in (v.get("loaders") or []) if l]
        for d in v.get("dependencies") or []:
            if d.get("dependency_type") != "required":
                continue
            pid = d.get("project_id")
            if not pid:
                continue
            if pid == project_id:
                continue  # 上游数据偶发"自己依赖自己"，无意义，跳过
            if pid not in deps:
                deps[pid] = set(loaders)
                order.append(pid)
            else:
                deps[pid].update(loaders)
    if not order:
        return []
    # 批量查依赖项目标题（ids 需 URL 编码）
    try:
        url = f"{MODRINTH_API}/projects?ids={urllib.parse.quote(json.dumps(order))}"
        projects = net.get_json(url, timeout=30)
    except Exception:  # noqa: BLE001
        return [{"project_id": p, "title": "", "loaders": sorted(deps[p])} for p in order]
    title_map = {}
    for p in projects:
        pid = p.get("id") or p.get("project_id", "")
        title_map[str(pid)] = p.get("title", "")
    out = []
    for p in order:
        out.append({"project_id": p, "title": title_map.get(str(p), ""),
                    "loaders": sorted(deps[p])})
    return out


# ---------------------------------------------------------------- 整合包安装
def install_modpack_file(pack_path: Path, name: str = None, progress=None,
                         cache_dir: Path = None) -> dict:
    """安装本地整合包(.mrpack 或 .zip)，返回实例记录 {name, dir, mc}"""
    pack_path = Path(pack_path)
    cache_dir = cache_dir or (paths.mcl_dir() / "cache" / "packs")
    cache_dir.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(pack_path) as z:
        names = z.namelist()
        if "modrinth.index.json" in names:
            index = json.loads(z.read("modrinth.index.json").decode("utf-8"))
            inst_name = name or index.get("name") or pack_path.stem
            inst_dir = paths.game_dir() / "modpacks" / net.sanitize_filename(inst_name)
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
            mc = (index.get("dependencies") or {}).get("minecraft", "")
        else:
            # 普通 zip(如 CurseForge 导出包)：直接解压
            inst_name = name or pack_path.stem
            inst_dir = paths.game_dir() / "modpacks" / net.sanitize_filename(inst_name)
            inst_dir.mkdir(parents=True, exist_ok=True)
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
            mc = ""

    record = {"name": inst_name, "dir": str(inst_dir), "mc": mc}
    return record


# ---------------------------------------------------------------- CurseForge(可选，需 API 密钥)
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
            data = net.get_json(url, timeout=30, headers=hdr)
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
            out.append({
                "project_id": m.get("id"),
                "title": m.get("name", ""),
                "description": (m.get("summary") or "")[:180],
                "author": (m.get("authors") or [{}])[0].get("name", ""),
                "downloads": m.get("downloadCount", 0),
                "loaders": [],
                "versions": [],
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
        return {"filename": f.get("fileName") or "download.jar", "url": _cf_cdn(url)}
    except Exception:
        if not api_key and hit.get("file_id") and hit.get("file_name"):
            url = cfw_file_url(hit["file_id"], hit["file_name"])
            if url:
                return {"filename": hit["file_name"], "url": url}
        raise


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


def curseforge_project_versions(api_key: str, project_id) -> list:
    """获取 CurseForge 项目文件列表（版本行数据；有密钥官方 API，无密钥走镜像）。"""
    base, hdr = _cf_target(api_key)
    data = net.get_json(f"{base}/mods/{project_id}/files?pageSize=100&sortField=1&sortOrder=desc",
                        timeout=30, headers=hdr)
    out = []
    for f in data.get("data") or []:
        gvs = f.get("gameVersions") or []
        loaders = [x for x in gvs if x.lower() in _CURSE_LOADER_MAP]
        url = f.get("downloadUrl") or f.get("fileUrl") or ""
        if not url:
            continue
        out.append({
            "version_number": f.get("displayName") or f.get("fileName", ""),
            "game_versions": gvs,
            "loaders": loaders,
            "url": _cf_cdn(url),
            "filename": f.get("fileName", "download"),
            "sha1": None,
            "date": (f.get("fileDate") or "")[:10],
        })
    return out


def safe_instance_name(s: str) -> str:
    return re.sub(r"[^0-9A-Za-z\u4e00-\u9fa5 _-]", "", s).strip()[:60]


# ================================================================ 模组加载器版本查询（安装用）
import xml.etree.ElementTree as ET  # noqa: E402

FABRIC_META = "https://meta.fabricmc.net/v2"
QUILT_META = "https://meta.quiltmc.org/v3"
FORGE_MAVEN_META = "https://maven.minecraftforge.net/net/minecraftforge/forge/maven-metadata.xml"
NEOFORGE_MAVEN_META = "https://maven.neoforged.net/releases/net/neoforged/neoforge/maven-metadata.xml"
NEOFORGE_MAVEN_MIRROR = "https://bmclapi2.bangbang93.com/maven/net/neoforged/neoforge/maven-metadata.xml"
LITELOADER_VERSIONS_URL = "https://dl.liteloader.com/versions/versions.json"


def _meta_versions(urls, timeout=25):
    """依次尝试多个 maven-metadata.xml 源，返回 <version> 列表（保序）"""
    last = None
    for u in urls:
        try:
            raw = net.get_bytes(u, timeout=timeout)
            root = ET.fromstring(raw)
            vs = [v.text for v in root.iter("version") if v.text]
            if vs:
                return vs
        except Exception as e:  # noqa: BLE001
            last = e
    if last:
        raise last
    return []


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


def forge_versions(mcver):
    """该游戏版本的 Forge 版本（maven-metadata，如 26.3-66.1.0），取最新 60 个稳定版"""
    vs = _meta_versions([FORGE_MAVEN_META])
    prefix = mcver + "-"
    out = [v for v in vs if v.startswith(prefix)]

    def key(v):
        try:
            return [int(p) for p in v.split("-")[-1].split(".")]
        except Exception:  # noqa: BLE001
            return [0]

    out.sort(key=key)
    return out[-60:]


LOADER_ICONS = {
    "fabric": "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",
    "forge": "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",
    "neoforge": "iVBORw0KGgoAAAANSUhEUgAAAEAAAABACAYAAACqaXHeAAAB7ElEQVR4nO3ZPWsUURgF4HOPs5DOYlhZXEgZMY1FBDshP0Ab2zTbhLQS6/yChDQWsk0K7UQQrVIJ24SAW9gkJJBmYWNImMIukMhYpbjvkjsfzrDFuU83e9959zbnfuwCURRFkS7XVKP1N6/y0Pjwy3fX5vt1EeIIcYS4pO6LNrNPFvve+Mlk+h/Tmu1nv6+pNYEQR4gjxLmmMr+5+8GF6l/eXAb7jzqPEMr4ztuNPLTG1F0TCHGEOEJcUrbQZng08ccPPu57GT37vOWN99O/4f6Z339g+u19fR+czxD1EOIIcYQ4V7bw0+sXeZVM99Ib7/lhbyFY/+fi2nu+yDrB+mn2wHte+3YYzwF1EOIIcUnZQpt5m/Gmtd3/DiGOEEeIc/cN/Bg8z0OZfLr9K7jvHr97lofOAXbft6r2t+eG1b2fpc4FhDhCHCEuuW/AZsiuCdbS8ooZv62U+aJ+p0dj10TmLUIcIY4Ql5S9//fScIazq9/mk26l+709Z8z2C9fb+Zb9fYAQR4gjxLmyhTZjK0vV9vWmjU/9u0X8TbAmQhwhLqn7YtG+bs/mafdx8C6RXZ1Xuns0hRBHiCPEJWUL7T5rzwVFbMaL2P/+iuZTFyGOEEeIc201rrpGtJXxIoQ4QhznPYEoiqIowtz8A/nTmviPYbiEAAAAAElFTkSuQmCC",
    "quilt": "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",
    "liteloader": "iVBORw0KGgoAAAANSUhEUgAAAEAAAABACAYAAACqaXHeAAADzUlEQVR4nO2ZXWhURxTHzz177zWb3exGE6OxKQ2iRQK2xrQPaxQJflCl+lR8sRAExbeComAf2qoEKWL7UAgFWwwKiqLErz5UVJIawWjbqFg1JoFIovEzG0022d3s3Xv7dM7sw5DNhiQKM7+n3y7/mTvLzr0zZy6ARqPRaDQaVTEm2nDd+vUryauWVi2VZVpbW/8mj0b7o8IHBsmfPOl9Qe44TgqmGQTFQVAcI5fwB2Vl88gftHc+Jbd8Pmke0ZC663rsNavXbiC/0dL0B0wzCIqDoDhGLuEVNWu+It++c99pcn/eDGk+c9oXBAPs0cER9tkFvhh/iPdfI62rq6sjb25u5tUkk3Q67eQyfukYQXEQFMeYaMNPP1vGj/Lfjp6Ud26I7k+fOsF+/eYd9l9/+Yl98YK57J5YKCCRTEqn+t07t1vIv/v+h33kfzU33SB3HGd0rN+BoDgIimPmEq74MLSW/OslYtte9uayNO8F5rCHYv+xd7Y17eTvCwI/y9o6rsuO6JOOMxKJ1JAfbjjOvmvHN7XkZ8+cPDbWb0JQHATFMbMFymfnLSHfvLzkFHll8VvOvL66X9rWNsUqMD8pNku7t3zB095CV7pq2KaoL2Kj8v1OS1sn+z1RmkBsJOmHcYKgOAiKY2YLuG6K5yiOvOTvb3dllLqWJW1rZdQCljcg8uE89ujbYfab97rZS4tD7F09r6T9R4dE2zkzg+wv+nrFkpMFBMVBUBwzW6BvIN1OfrHDPkC+prr6IHmso03aFn189gkeiBLYXsAHS/DndTFbu3qes5eWzGIvn1ck7b9kZgF7KpVMkPe/fimWhCwgKA6C4pjZAo4LXE7+2x2rJ1+9dRPfDu1epbSfGcND7JHKj0WfRWXsqXSa3Z8nVpPiQnGCZPrk/1MiKeqRa5fOHSbve9rbA+MEQXEQFMfMJZxMJPhR3tXxqIM8VFhcIcung+Ip/TiVz+4+62df+JEomQP5IjMrLDY2w4mkdDyjI0NvyE801H9L7nmeKDCygKA4CIpjTrTh3VuX95B/vq62UZaxQ4XcfywuziYtS1zWyqgjMKMcHozF2e//03RE1n/9of3bJjLtM0FQHATFMaay8+pVG3eQL4p8ybWDh+IeqKoo53zQL26H8w17+aneeO7Kj1M1RgTFQVAcY7ouFA4HPyHfsKn2ArllBfj11qXG3/l0NeyPl5I/7I7zW+PJBkFxEBTHgPeIuUV2Jblt+3jn1PMsfn+qromgOAiKY8B7Oh4fgk2edkFeD08CCIqD73oAGo1Go9FoNBqNBt4F/wNC9Q0Wl4wkBwAAAABJRU5ErkJggg==",
    "optifine": "iVBORw0KGgoAAAANSUhEUgAAAEAAAABACAYAAACqaXHeAAAFJklEQVR4nM2aT2hUVxTG770tJSE6RoVQSlACJYtiim5EIpRiFxWxG8VdkSylC5cSxKWIdOlCXAZxJ7pRpF20dNPSXcWAi1IshOAiUDqODZndlDNwJmfO3D/n3Hffe/PBZObNvfe9+/3Ouee+vMSYFrV2bmUArzbn8GEbF0XTl75Zwa+Gxxs/b9qm52JbNj6mp882TdMg7DQY7777z8wfOtAKCNuE8XNfLI0ZlKoJELaNiE8TCNuW8c6hjum967UOwk5jxFPgNh79WgyEbbK4lVaJjLBNRZzCKA2mCghbh3HJ+sY+Whixc+eAsFrjOcVLA4QrBig0RgPCTktx8ykHthaEbco4jaTGWFUIKRB2miIuNS2FgtCxvw+Erct4aJIlIlp1F6EgbMx8leJF27e23nonXOL8VfT02aYZAlg+tmD+3NoxJbOg5MS12ZTaOfBOEjTKAFAdIFKCyW696ZnPT31SFKBvPKY+lb2z9tUQABpvC4RPGElezKj4d77o+4wvHJ4bvo8AoEIg1r49O7qQ7yK5henFj6/Nha8/M3UoZjz4THD52MLwHYyjefgO1w1khM+o1Pz23z1z4IgT9c+FIzGOsjwDuOpeGq/+eGu2d7oiozEgvLiljIsBSEFAZBeXOtFtr3S0+Q2Oxrj6sfhyYGngxREETIibh4liW6hmLC7MjzKC7gix2pIT8ewM0GQEZkMVcRA0QxA6mN35d3f0OUc2F0CJGsG3MG6aq6TxYgA0IGhmSG90aHGjxvG4qmwpACkQp08cFy8LXPe+iONxKdkcAL3dPdOZmy26NGhGoPFPF4+av7b/qcV4bRnAIWlANBHx3m7fdOZm5AB6JNqpyM93Zk23t+dti4GoYhzMgKlcuZCR/Qv4P6MACgrN0/F4DKbpvQS9j0CjaH7mow8mzNOojV+/L/ouNN55vyXmuJnJE0+28yygxz4QdEuDl2+y3FQs6nw8zRI+zvlOgBMGc6GUpuKQaFaE9PHRgyMQaFyjUER9bdQ8b3OmgDik1A5B+0iNayIeWgI+aA5+hNI8FcnUONoe+iyVL633r5cugrQPHevgRyjNU5FMjaPt+BngSJaV1pBmJ6B9XaxjTqRSQjglz+1b2750Dy6BkKpEii4fn9kSWcAVq/ah71ypi/N6QW+eQmYRDI2Mdm1TwZOl2O4wOee+cbFCBm2SLS12hxirI/t1oR9c2xpDmr7Y39Ho8DtAaEsVQhjD+0igxSYVAuKT5q7PJ0cPfKlKzfiM+cakbpm1BY22ae76JHKpDqnfBaQVPbxEZsRRk/TR1g1nCqjabhGu2prxuedwkgjm7NmQ8lVqgVShHWR8Lv0gHCeJoCbCaBpSnqa9BIa2ikvH0t2Eg7D44f71i4NQEQytX9rGH4ZIHpuBuu/3H4DkFEZJu0/fP/l96H3if2ZiT4ikpjSSACj19Ica9xbB9Surg5sbP1l4+Scw+aRHolK1QGI+lAlgnLfdvvrlIPl/dHU9NM3JgJRwKcA7/KkN3sH4tfMnBw9+eDnh9dr5k2kAHETswWfbAGKpzoVQHG+AYugbgEsjVCib2PKkxiVLBTPCai9AAZXIhFIZkIo4rPdbD3+xqj+Pr19ZHdx9/NvYoO/uPbdN1gitcW40ZBxlJQAg6tw4Vy6IKhmQijoqVARBInOxjKgKIgeA1LgEhNUalEoKQgMg13hM1tSsFAgJgDqMoyz80CyD0iBiAOo0jrKmYXEQPgBNGG8NAAdBATRpfGp04/KZVu8j/gfLAPLPy59SVQAAAABJRU5ErkJggg==",
    "vanilla": "iVBORw0KGgoAAAANSUhEUgAAAEAAAABACAYAAACqaXHeAAAEGklEQVR4nNWbPW4UMRTHbWsz4iso2QPkFBSpIkXpaXIAcoptCc0UlCgX4AA0XIASihTUlKlRWEgC0SIxyJN9kdf44z372R7+UpTd8cf49/d7thPNCNFYL9/vDy3vL6cE/ur5p+rjkS3Bv13eit35A2F/r2mEbB3qtgmmahgh/4ccL2mEnCq4KzJKGCGnAB5KA1c5pxGyJngMlCoOIyQHOHUGXeVaUAfqY9q9OfmcxSBLbGcuYaB8ZZj+U6NB5oY6BR573VVPCxMVVCMkFRwLw53vVGGNkFM/q5c2QqaAY/I4JwJCfaSkTcgIWWI7yzXBbBczwZd6vnvbRsics3qJMqpSF1gwQp6eHQzD3ir7hpyDjEVAqA9M2phRovQFedGNP1BoVrQFDX3lvjYxme3M+vbA4cc1Hld91/3V1058//Jn/D0zC7QJc9GJYb4KOh8Cohx2bNDYbGPH4ztZamhbytXhaMT1043OcgaEKaOu7r7r0I/dlwvea4DLCFAs7EPlKWba7cxZNX+7okpDQ6j7pARCsEb4Zim0Jdnbks+skEkpfzv4ZvwfttOzA/JJT+8aHAcebmGhyREQSg07JDGi1PW1Mb9DqKdIiQyZ2yfFiFhdOzVc6QN9pIKDZoJBYIJOjdSze8gg3wLHoZlgFBhx+eRH8j8/7HI7SrjAixgAGteHayF294RXMWPMWR+PrIGtLEez7nxr/LB69pu9czM1sKngOsAowQ/ffVSbEVDaCDhig2KGcIe6De5Nga5SRGj4X2+FePiiDXh0DegKG/Hzw2oDvjY4ehHsChnx6LAT4kKI5S39UMQBTj4Idedb92ZQpWe7ljQ4Fj7pJEgxAsDH2Ta+lzCECp59DugQqQHgJZUCbUrlNF5e3XgjwjXLYIgdEa3gs0+CO9uPnRGhwTCzr+usEhZBDnAWA5ZXNxsmaI0Rsb0lVoJ/++QEBykKrC0Nr6+bZfBdR0FsscSmQOoCxxIBy/Us2zNtlmFTQwubHmPbQtAkA3YcgKEy85pp0H00HMbXgBrgRf8cDhkU2j5rgoMUV0euNSIkc40omeMxKerAU1LFFNzvPjUagYOUnbP2qm6WpQja2eBT0Sy2ooMwAw/14dtFWkv5Bmjv7dgyCvgUokHCh/7kaIjNqGuGTRhfeQi0VRS8frd+QEJYso2IAfiEbVfbAACPPiTVOyIiRVOJABsc/Zjc4nh/SF0AKSlUG5z8oGS/jggTwveZolIGxMCTH5VdICMiJjCM2wAsePbD0ouIEditjssAKjjb4/J9wq5hp04LcPYXJhbHdw9aUtKjNXyRV2ao22eKCRzgxV+a6hFGUOE5wau9NtefHA2hMwLGhBLg1V+c7D0RETKgJHizV2d7x67RArz5y9O9cbJsAT4ZLdbbZyv9BSAIYDLlvKZIAAAAAElFTkSuQmCC",
    "april": "iVBORw0KGgoAAAANSUhEUgAAAEAAAABACAYAAACqaXHeAAAEgElEQVR4nNVbTWsUQRCdHjRIEFFcYQ8qIQTJIYgIehLxJJ7Egz9Bf5V/QVA8iQcJkpsQUIIECSEsIhMcUSSEEBdXeje1VDrV3VX9NZsHy+5O9/T0e/Wqv9itqo5x2D4edfl8NUvE53pvivdHzWLESwqhZtnqJYRQpYmfvXC/+vvnw8wIobqIeIgIuYRQpYiHks4thMpB3EZWer2EEHUK4ph8s/3VSgZf1/U08dhnd+aAw44XMKncUMdEXEfRBVuEffdJ2oL2TCdyobqIeIoBUZPuL96wll2/u8nipnIT1525dutZshlAKoYvNWpbAbYU2A9b12djKLd1DLfLHRRt5S4n+FJDmRdwfrs6f1phOkKVHNWp3E8hdEgbIIQarN0c9ZcXkjZ+WvBp9ctkDGg2dyYvIq9LkdfuMHMc98dV5mvX/KyJ69fUAZUBcIQt+inX9SUBpDEUJQDAlRoxMIW1CSpJP1cbu4Nh2EqwOUoN10N9GP4+GL8wMKnvGzvjjut3wPtX6952j/XTsv/QEXeR9zqA6whOSmgRzlw8F3SvtD5l9SQCcFJjY22jWrm3QhKHz7lmFgnxKAFCxghTGG5UOWL58jybALGDpcT+VF0YKy5fOplaRQWYYu6QZe3QVMD1td2v9OarH+1+FQOVVACHI4C0KxVy5XnWIzHu9IlnANf0SZXpa5o4nioBP38dkJ87dYBG2+5Vvd55ryMkEdcEXfkekhIqhwC9fr9qm4YUhWt/HW0XGQlZV92aS4hzDUCRB5ipYW5q8EYFOu+Dz/ouoRR2gC1yHFD34jSg6uHUSD24JUmB3lFn4Z0i5INP1N3mZHR8ue6yNvdeMgXado/sOLxLyeN7JQACpv3N75S1pYui2lYQmgoUXOOFDTqSJkGKMGfqc40jNf4SEuHYQdEGKpIUWVzPJoZrEKyrROCQxCkWApu9gbgu58waLAF6Qtty6lMOg87rjks7TwkD0ea2pVIuhEJmCWoWkCJmU1SH2NJ2DyYvdVDIOh5gkpc4qeZEzCTDuYczJuB2wcY4JfD3EEE496pcmyFfesA649/QPUrnRh07X3NhugYcoslLLBuTKv6VYEPbdhytyCnMBYkDYo6/gtcBbdNUyytLwQ/JKV4WAVqiw9gdkCr63ZU203oRK8wQiGaBKgDHdojEFhjXMzdYuQjisUGSUqrEkZgLvlkgxcmvCwo+pBSCOgOwnQukWAlKoUVdePB58gMJszDnuoByRYgA+NBD6pA7T7fon8horL9eHN1+sj2+tr/1cDQ9EGHaOeRIzSdAbAqAWCZx9s/kBplXirEpgN2At8Wm1W1QEO35pXeqCyFSjQHmWaAt4iaU9EE2IUK2wjkGQS5xgDIvcNwA40WKBU4qATDxndVJkHz211DUAChBbGrECiCNuAnlKqTcYHNIqBAxAsSS12A1wE2LECFCBEhBXDwLSMEVQiKAhPjbF1dHj55/448BueATgiNAyogXcwBXCJcAOYl39tfZgSEEJUAJ4p3/eXpwJAQWoCTxmcHHl0ud/vvsPzv3TnEHk2DCAAAAAElFTkSuQmCC",
    "legacy": "iVBORw0KGgoAAAANSUhEUgAAAEAAAABACAYAAACqaXHeAAAFhklEQVR4nM1brU4sTRCd7lxBUISQDSFIBAKB4DH2AZAI9OqVK0ejEUgegAfgARAIBAKBIIRsNgiCwO3N2e8rUltb/d8zc0+yzF9Pd59Tp6u7F2iagXF5ebkcsn0zVMOz2WyD+Gw2670/Ziji+/v7zcfHh6tMb/0yQ0Y84p3O+2f6JP729tYcHh6uPdfuSXd0KYTpgzgnpBHWyjnqrN5f07fViWRICKCPHGGGHOMcXBCfOKLN4v6bPonHEktsv4iDKWh40AVMLSFMTeKhJJYDuObs7CyqXpS9vr5O4mS6inhKx7sQMdYRJnc6iwXeeXh4WBMjNRdQu6ntxzjCxC5ggNoJLAWposnyLkeYGOJA6hTFERO50jKx7pBCGBfxnPGbgi4Spg+SEwlhJpPJcnd3d6Nwqd37IljSzuvra2Nx8vn5ufoQaox1JD5teatdQ/Cfnx9nWV89kjye86FL9Uvi+AB/GgYSQTrCB+4WHg0pIp8Bvr+/156hbE3HyLbpmkhzWK0C6YiUxkJRPDo6ao6Pjzfuc/J0rkWTP9OgPecRlzDIAU0APkeEdm4+bG1trVkfwDXu1xrjIdiYiqQjuLronNZBTkISoiPIygg/PT2tjnTfR16+GxPxLAGkECEbAi8vL7/nOzs7v+f0ritXnJycrI57e3sbdUIwSq7aTJVCPEsAlxAaeOfu7+9/z5+fn1cf7goOuo8jCUyRXiwWv/d4/TnEk3JACPP5fJXY0FEkORrXMkogriVAbezHIpd4kQOINGE0Gq0cAbLc+tKiGnmydIi8HG486nBGLv7kvgjSmiDb29tJ9WB5GgMablrEKV/kzBi2KcDBwYEqiJw1+Lj2QU6JHDHjPGe6tE0B3t/fVTHIESQEEfMR5FMglcPwkMRL7J4lwHw+XxvvrudcDJ8jaBbQ5nKaAuEUkKZrDm167FSA0Wi0Md61MjGACCjLkyElSkqGPOK+vb8PoefZQ+BA2Bw4PT1NKu/aayCysWM4VC4lF1jtprS8iwhA1tfKyGEhARFKFjEhyHyh5Q/rszSEADEi4iPkeqblD36POpViWw2ohz6ufIFraofKmRorQQKJxUUL4evrqxkSlk58mT4WPtJ8iNRoKwTuKL6HcAowiszkuULwezFtSavye6FxLVeEvgRrmwLERtKXRF2gDvNxTAsl17iW78bANgWIdY3mCBJPRlBa17Xml1/KSKfErhiNTIIpCYyTyR1CPAmmbmaIZMnq0EqbgrxvHUDnNEWmkA8NmdTNDIjnkCfhFotFY87Pz5c1E6ALmrMgiG+HiA7mEJRO8jnL1ibvirI2rEJtx5DXZgZJ1ucsm5KtY7J+DUFTtryhYROqy6Ykv1JyJKAUWkaRIu/rfOzSOeQiy5NfCjQ3hBxEAsq2XFH0dV77nSA/xsJSZ0L2ls81N7hEzFkIpawQtd83xMJqhLQO43nuGl4TxieKz/raClG+l+ICQydt2y61aUoK8/j4mJwLfPmlZCGkTZXy2lXnzc3Nf38ggR9YC9ze3q7OY7bHOavF2tthTjS0XuAiEPHpdLps29Y4/0iq1vcEoZVijAClfzsAge7u7kz0Zqht2yU6fnV1ZUp3gTXWBa6MHzPPI+Iu8oDh9vchZcmcsj/o6hshsjphPB4v8TU7bM/vm1BFUiBc4ygJ5uaF2gJI4j6Mx+Olhd1xQUdOVJJHGVxrjqmVFHOAIQHiWtRD7xrXA5CdTqdrkZdi4HnpbrLUAaGIQwSZA2gGaFwCEFkpgg+5s0aJACl2L3JA26EQOQL4iPPoDvpPU5NIIVIEqBFxOSNYntlrAmsI1zoiFVqCSwWcQec8J5imJ7gc4XNArYhrCC6F+xJCE6BL4v/MP09P/heCC9An8X8GFxcXg/732V++e0W5CTfjuQAAAABJRU5ErkJggg==",
    "snapshot": "iVBORw0KGgoAAAANSUhEUgAAAEAAAABACAYAAACqaXHeAAAFIklEQVR4nNVaPWtUQRSdeYQgInGJuo0fWITFwsJKMIW1WIiFtYVYWFn4A1LkB4hYWYiFtYVYW1lEEBULUVksJH6AaxKWRSREceUmXrl7352ZOx/vZT2w2Zd5M7Nzzj33vnlv15hdxuqdxfFufr6dJuLHrq20vh47jRFvUwg7zVZvQwj7P+R4k0LYaSE+d7Cz/T5aG7YqhP0fq3pJIWyTxAcb3013fl8t0r4oty2EnZaIu4SRRCwpgi1NHBa80DvijHJJB5QQwk5LjpcSJlYIG0Pct8gSBCS7h1IgVwibE3Ht4o5efmBe3Do30RcFayoltELYFOJ00RoRQADEx/uXvPOlgq5Dms8lhG3zOi4J0bQDOLgQlhNPWVBMbYD/95+/O9FHckUToC5BIezT5ZPjw90576JDyIliKD2axMv+2o4A2JArRAw2t36ZPbMzNRFQCE1tSV0fEEdU9MTnwWj7hXBNDovLBZJ3QXN18aUdfafEKfmaAC4hOFKuyxBxCY+ff6q1oSM4AS1QGHyXiCMsTQEXeGrkblSkMTwNUusCTQsXaYoZzaToBkmImLs9TB1pDEdqQYTP1hD3poALrtSgNcFXlOAmCV4cfAwlT+eWhKJtPqtnOSDkCG0KDL6smdH3TWd/Keq0ryRubMSzHBBbLCkgku8+bGwTgmNeFF2Wp0VSKphSWwyspghqAY7gBe5Vf2BO9brZc38ajMwRUoNyol7EAd+Gm7U2iOrPX78n2s4u9pIJUyB5mufdzqxpVYADnb3/jg919tTOrw9/1FLjyUo/izCek4gPhlumVQHW/xKkQvgAIkhCSaCEKYA0JxpDfGNUd2p2Cqz/FaJ0saQuCF3SQsS0KVKZzBrA33OEABf4iFPS83NhZ4FTQv0q3qAhAkBr83cNUAi+iQld0jSkY10wgweQ12BtFxE8nwpp/Ns3q+YryecUgiHyoXpR4UGIXA75EuNToCmWFR7Qyq5NAxgj9YX20JVC06cNVPAHSNAIafOZpwyKAe084pwsnN/eGndmxTzVVHlNnodqQBVbwHyg8yBhKorU/93qSLQq1gPNpcxndTjnE7MyBUHTAQmHxA0VPkpOIhISCMbQz6D9u53ZcgJAxGOchPUDSWkiLYkVKnR8DO0/GG6VEyCmymPNOXF8/t8CtdvbmNqgQVViEk3Fp0CnaETjhEvtFXDeii4ylkgbe4jSmyM678Zoc3IjBJclCa5Krr2Ou/YV2F7ivj5VhErTES3Lb3xyd3c4b+x9PRVMqgkxdaKSFiRFFki7bnza3tFRwaQUkdpcolRSo2vT4kLICdxBVLjcXaAEaTwXpVYEY5AacS4iCOfbBcaACokFzgf8jCpECjcsdGvrirj2JkrbTwMkCkJyETSweBDzeBzEgCtGiWcH9HlAk+Bb4os3+zs/kOAdS31PoBWhLQE48eCPpJ4W/MKkaQHwyY/vCRAnjqjwoH/79AThM0uvLbyazF8NYm6HJfJAnJJfYYG1ePDoxsL4ws332Y6IfXbYVAq4Io64d/XY+MrdVRv9U9nSqZErABY3tD8QR3Ka8VWoAziDR1hKjd0CVvbFpdfWRR7aXOMtrQG9689UxGi65Doi1wEhq4dgTSGkCpEjgJa8KyVWlk+Oi1s5VogUAbTEgSCkRvJPZPoRaYHA+tDEPiLX7hKsaRghITQOaIJ4cCPUZ/+nwrWh0oBvYnLAN0AIa1oGd4TkgCYjLjrgEbvWNwmfI0pGPNURpm08vNHb1YX8ASu3iZuDe4LyAAAAAElFTkSuQmCC",
}


TYPE_ICONS = {
    # 原版版本类型 -> 图标 key（不在表里的类型统一用草方块）
    "snapshot": "snapshot",   # 预览版：脉冲命令方块
    "april": "april",         # 愚人节版：金块
    "old_beta": "legacy",     # 远古版 beta：原石
    "old_alpha": "legacy",    # 远古版 alpha：原石
}


def parse_loader_vid(vid):
    """从版本文件夹名解析 (游戏版本号, 加载器key, 加载器版本)；识别不了返回 None"""
    import re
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
    vs = _meta_versions([NEOFORGE_MAVEN_META, NEOFORGE_MAVEN_MIRROR])
    # NeoForge 版本号前段对应 MC：1.21.8 → 21.8；26.3 → 26.3
    prefix = mcver[2:] if mcver.startswith("1.") else mcver
    out = [v for v in vs if v.startswith(prefix)]

    def rank(v):
        m = re.match(r"[\d.]+", v)
        base = [int(p) for p in m.group(0).split(".")] if m else [0]
        prerelease = 1 if ("beta" in v or "alpha" in v or "snapshot" in v) else 0
        return (prerelease, base)

    out.sort(key=rank)
    return out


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
    return uniq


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
    return out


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
