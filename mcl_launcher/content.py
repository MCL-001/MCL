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


LOADER_ICONS = {'fabric': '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', 'forge': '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', 'neoforge': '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', 'quilt': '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', 'liteloader': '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'}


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
