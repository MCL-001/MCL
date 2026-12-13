# -*- coding: utf-8 -*-
"""启动前自动补齐模组前置（依赖）

思路：启动前扫一遍 mods 目录里所有 jar 的模组元数据，收集
  - 已装模组 id（含 Fabric 分包 jar 里的模块 id）
  - 每个模组声明的"必装"依赖 id
两者相减得到缺失的前置，再按 modId 去 Modrinth 找项目、下载、校验
（下载下来的 jar 里必须真含有这个 modId 才算数，防止名字像但下错东西）。
"""
import difflib
import hashlib
import json
import logging
import queue
import re
import threading
import time
import zipfile
from pathlib import Path

from . import content, net, paths

log = logging.getLogger(__name__)

# 加载器/游戏本身由版本提供，不该去 Modrinth 找
IGNORED = {
    "minecraft", "java", "fabricloader", "fabric_loader", "fabric-loader",
    "forge", "neoforge", "quilt_loader", "quiltloader", "liteloader", "mixin",
    "optifine", "optifabric",
}

MAX_CANDIDATES = 4  # 每个前置最多试几个搜索结果


# ------------------------------------------------------------------ 元数据读取
def _read_fabric_json(raw: bytes):
    try:
        data = json.loads(raw.decode("utf-8", "ignore"))
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(data, dict):
        return None
    modid = data.get("id") if isinstance(data.get("id"), str) else None
    deps = [k for k in (data.get("depends") or {}) if isinstance(k, str)]
    return modid, deps


_TOML_MODID = re.compile(r'^\s*modId\s*=\s*"([^"]+)"', re.M)
_TOML_MANDATORY = re.compile(r'mandatory\s*=\s*(true|false)')


def _read_toml(raw: bytes):
    try:
        txt = raw.decode("utf-8", "ignore")
    except Exception:  # noqa: BLE001
        return None
    modid = None
    m = _TOML_MODID.search(txt)
    if m:
        modid = m.group(1)
    else:
        m2 = re.search(r'^\s*modId\s*=\s*\'([^\']+)\'', txt, re.M)
        if m2:
            modid = m2.group(1)
    deps = []
    # [[dependencies.xxx]] 块：块内 modId + mandatory
    for block in re.split(r"\[\[dependencies", txt)[1:]:
        body = block.split("[[")[0]
        mid = _TOML_MODID.search(body)
        if not mid:
            mid = re.search(r'^\s*modId\s*=\s*\'([^\']+)\'', body, re.M)
        if not mid:
            continue
        mand = _TOML_MANDATORY.search(body)
        if mand and mand.group(1) == "false":
            continue  # 可选依赖不管
        deps.append(mid.group(1))
    return modid, deps


def _jar_ids(zf: zipfile.ZipFile):
    """一个 jar 里所有模组 id（含 Fabric 的分包模块）与必装依赖。"""
    ids, deps = set(), set()
    try:
        names = zf.namelist()
    except Exception:  # noqa: BLE001
        return ids, deps
    if "fabric.mod.json" in names:
        meta = _read_fabric_json(zf.read("fabric.mod.json"))
        if meta:
            if meta[0]:
                ids.add(meta[0])
            deps.update(meta[1])
        # Fabric API 这类"壳包"：真正的模块在 jars/ 里
        for n in names:
            if n.startswith("jars/") and n.endswith(".jar"):
                try:
                    with zipfile.ZipFile(zf.open(n)) as inner:
                        sub_ids, sub_deps = _jar_ids(inner)
                except Exception:  # noqa: BLE001
                    continue
                ids |= sub_ids
                deps |= sub_deps
    for name in ("META-INF/neoforge.mods.toml", "META-INF/mods.toml"):
        if name in names:
            meta = _read_toml(zf.read(name))
            if meta:
                if meta[0]:
                    ids.add(meta[0])
                deps.update(meta[1])
            break
    return ids, deps


def scan(mods_dir) -> tuple:
    """扫描 mods 目录，返回 (已装 id 集合, {缺失候选 id: [要求它的模组]}) 的基础数据。

    这里只负责收集：installed / required。
    """
    installed, required = set(), {}
    d = Path(mods_dir)
    if not d.is_dir():
        return installed, required
    for jar in sorted(d.glob("*.jar")):
        try:
            with zipfile.ZipFile(jar) as zf:
                ids, deps = _jar_ids(zf)
        except Exception as e:  # noqa: BLE001
            log.debug("跳过无法读取的模组 %s: %s", jar.name, e)
            continue
        installed |= ids
        for dep in deps:
            if not dep or dep in IGNORED:
                continue
            required.setdefault(dep, []).append(jar.name)
    return installed, required


# ------------------------------------------------------------------ 下载补齐
def _verify_mod_id(jar: Path, modid: str) -> bool:
    try:
        with zipfile.ZipFile(jar) as zf:
            ids, _ = _jar_ids(zf)
    except Exception:  # noqa: BLE001
        return False
    return modid in ids


def _try_install(modid: str, mods_dir: Path, game_versions, loader: str) -> Path:
    """按 modId 在 Modrinth 找项目并下载，校验通过才落到 mods 目录。"""
    hits = []
    try:
        hits = content.modrinth_search(modid, "mod", game_versions=game_versions,
                                       loaders=[loader] if loader else None, limit=12)
    except Exception as e:  # noqa: BLE001
        log.warning("搜索前置 %s 失败: %s", modid, e)
    # 名字/短名完全对上的排前面，避免"某某附属"抢先
    hits.sort(key=lambda h: 0 if modid in (str(h.get("slug", "")).lower(),
                                           str(h.get("title", "")).lower().replace(" ", "-")) else 1)
    tried = 0
    for hit in hits:
        if tried >= MAX_CANDIDATES:
            break
        pid = hit.get("project_id")
        if not pid:
            continue
        tried += 1
        try:
            vinfo = content.modrinth_pick_version(pid, game_versions=game_versions,
                                                  loaders=[loader] if loader else None)
        except Exception:  # noqa: BLE001
            continue
        name = net.sanitize_filename(vinfo.get("filename") or f"{modid}.jar")
        tmp = mods_dir / (".mcl_dl_" + name)
        try:
            net.download(vinfo["url"], tmp, sha1=vinfo.get("sha1"))
            if _verify_mod_id(tmp, modid):
                dest = mods_dir / name
                if dest.exists():
                    dest.unlink()
                tmp.replace(dest)
                log.info("已补前置 %s -> %s", modid, dest.name)
                return dest
            log.info("前置 %s: 候选 %s 里没有该 id，继续找", modid, name)
            tmp.unlink()
        except Exception as e:  # noqa: BLE001
            log.warning("下载前置 %s 失败(%s): %s", modid, name, e)
            try:
                tmp.unlink()
            except OSError:
                pass
    return None


def ensure(mods_dir, mc_version: str, loader: str, progress=None) -> list:
    """启动前调用：把缺失的模组前置下载到 mods_dir。返回补上的 modId 列表。"""
    d = Path(mods_dir)
    if not d.is_dir() or not loader:
        return []
    installed, required = scan(d)
    missing = [m for m in required if m not in installed]
    if not missing:
        return []
    game_versions = [mc_version] if mc_version else None
    done = []
    for i, modid in enumerate(missing):
        if progress:
            progress(f"正在补前置 ({i + 1}/{len(missing)})：{modid}")
        try:
            if _try_install(modid, d, game_versions, loader):
                done.append(modid)
        except Exception as e:  # noqa: BLE001
            log.warning("补前置 %s 异常: %s", modid, e)
    if done:
        log.info("本次自动补齐前置: %s", ", ".join(done))
    return done


def read_meta(jar_path) -> dict:
    """读单个 jar 的基础信息，用于"模组信息"：id / 名称 / 版本 / 主页"""
    info = {"id": "", "name": "", "version": "", "homepage": "", "modrinth": ""}
    try:
        with zipfile.ZipFile(jar_path) as zf:
            names = zf.namelist()
            if "fabric.mod.json" in names:
                try:
                    data = json.loads(zf.read("fabric.mod.json").decode("utf-8", "ignore"))
                except Exception:  # noqa: BLE001
                    data = {}
                if isinstance(data, dict):
                    info["id"] = str(data.get("id") or "")
                    info["name"] = str(data.get("name") or "")
                    info["version"] = str(data.get("version") or "")
                    contact = data.get("contact") or {}
                    custom = data.get("custom") or {}
                    cand = {}
                    if isinstance(contact, dict):
                        cand.update(contact)
                    if isinstance(custom, dict):
                        cand.update(custom)
                    for k in ("modrinth", "homepage", "website", "source", "issues"):
                        v = cand.get(k)
                        if isinstance(v, str) and v:
                            if "modrinth.com" in v and not info["modrinth"]:
                                info["modrinth"] = v.rstrip("/").rsplit("/", 1)[-1]
                            if not info["homepage"] and v.startswith("http"):
                                info["homepage"] = v
            else:
                got = False
                for name in ("META-INF/neoforge.mods.toml", "META-INF/mods.toml"):
                    if name not in names:
                        continue
                    txt = zf.read(name).decode("utf-8", "ignore")
                    def grab(k, t=txt):
                        m = re.search(k + r'\s*=\s*[\'"]([^\'"]+)[\'"]', t)
                        return m.group(1) if m else ""
                    info["id"] = info["id"] or grab("modId")
                    info["name"] = grab("displayName")
                    info["version"] = grab("version")
                    info["homepage"] = grab("displayURL")
                    got = True
                    break
                if not got and "mcmod.info" in names:
                    # 1.7~1.12 的老 Forge 用 mcmod.info
                    try:
                        data = json.loads(zf.read("mcmod.info").decode("utf-8", "ignore"))
                    except Exception:  # noqa: BLE001
                        data = []
                    if isinstance(data, dict):
                        data = [data]
                    if isinstance(data, list) and data and isinstance(data[0], dict):
                        first = data[0]
                        info["id"] = str(first.get("modid") or "")
                        info["name"] = str(first.get("name") or "")
                        info["version"] = str(first.get("version") or "")
                        info["homepage"] = str(first.get("url") or first.get("updateJSON") or "")
    except Exception as e:  # noqa: BLE001
        log.debug("读取模组信息失败 %s: %s", jar_path, e)
    return info


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(s or "").lower())


def _sim(a: str, b: str) -> float:
    """两个规范化名字的相似度：完全相等 1.0，互相包含 0.95，否则按字符比值；
    skinlayers3d 与 3dskinlayers 这种「词序被挪动」的按字符集合再比一次。"""
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if a in b or b in a:
        return 0.95
    score = difflib.SequenceMatcher(None, a, b).ratio()
    if score < _HIT_MIN and abs(len(a) - len(b)) <= 2:
        bag = difflib.SequenceMatcher(None, "".join(sorted(a)), "".join(sorted(b))).ratio()
        score = max(score, bag * 0.95)
    return score


_HIT_MIN = 0.86  # 命中阈值：xaeroworldmap 与 xaeros-world-map ≈ 0.96


def _name_query(filename: str) -> str:
    """从文件名里提炼干净的搜索词：去掉 [中文名] 前缀、加载器字样和版本尾巴。
    [Xaero的世界地图] xaeroworldmap-fabric-1.21.8-1.47.0.jar → xaeroworldmap"""
    stem = Path(filename).stem if filename else ""
    stem = re.sub(r"\[[^\]]*\]|\([^)]*\)|\{[^}]*\}", " ", stem)
    stem = re.sub(r"(?i)(?:^|[-_\s])(fabric|forge|neoforge|quilt|liteloader|mc|minecraft)(?=$|[-_\s])",
                  " ", stem)
    stem = re.sub(r"[-_\s]*v?\d+(?:\.\d+)+.*$", "", stem)
    return re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]+", " ", stem).strip()


def _queries(meta: dict, filename: str) -> list:
    """搜索词：先 modId，再显示名，最后从文件名提炼；去重后按顺序试。"""
    out = []
    for q in ((meta or {}).get("id", ""), (meta or {}).get("name", ""), _name_query(filename)):
        q = str(q or "").strip()
        if q and not any(_norm(q) == _norm(x) for x in out):
            out.append(q)
    return out


def _pick_hit(hits, target: str):
    """在搜索结果里挑最像 target 的一个；达不到阈值返回 None（宁缺勿错）。"""
    best, best_score = None, 0.0
    t_key = _norm(target)
    if not t_key:
        return None
    for h in hits or []:
        if not h.get("project_id"):
            continue
        score = max(_sim(t_key, _norm(h.get("slug"))), _sim(t_key, _norm(h.get("title"))))
        if score > best_score:
            best, best_score = h, score
    return best if best is not None and best_score >= _HIT_MIN else None


def find_modrinth_project(meta: dict, loader: str = "", mc_version: str = "", filename: str = ""):
    """按 modId / 名称在 Modrinth 找对应项目，返回搜索结果（dict）或 None。"""
    mid = str((meta or {}).get("id") or "").strip()
    target = _norm(mid) or _norm(_name_query(filename))
    for q in _queries(meta, filename):
        try:
            hits = content.modrinth_search(str(q), "mod",
                                           game_versions=[mc_version] if mc_version else None,
                                           loaders=[loader] if loader else None, limit=10)
        except Exception as e:  # noqa: BLE001
            log.debug("搜索 %s 失败: %s", q, e)
            continue
        hit = _pick_hit(hits, target)
        if hit:
            return hit
        # 用 modId 精确搜出来的第一条基本就是本体，别再为名字多花一次请求
        if mid and _norm(q) == _norm(mid) and hits and hits[0].get("project_id"):
            return hits[0]
        # 带版本过滤一条都没搜到：摘掉过滤再确认一次「项目是否存在」
        # （存在但没有本版本的文件 = 没有更新，可以省掉 CurseForge 那一长串慢请求）
        if not hits and mid and _norm(q) == _norm(mid) and mc_version:
            try:
                hits = content.modrinth_search(str(q), "mod", limit=10)
            except Exception:  # noqa: BLE001
                hits = []
            hit = _pick_hit(hits, target) or (hits[0] if hits and hits[0].get("project_id") else None)
            if hit:
                return hit
    return None


def _cf_slug(modid: str) -> str:
    return re.sub(r"[^a-z0-9-]", "", str(modid or "").lower().replace("_", "-"))


def find_cf_project(meta: dict, mc_version: str = "", api_key: str = "", filename: str = ""):
    """CurseForge 兜底：先按 slug 走 CFWidget 免密钥，再走镜像全文搜索。"""
    mid = (meta or {}).get("id", "")
    slug = _cf_slug(mid)
    if slug:
        try:
            return content.cfwidget_project(slug)
        except Exception:  # noqa: BLE001
            pass
    target = _norm(mid) or _norm(_name_query(filename))
    for q in _queries(meta, filename):
        try:
            hits = content.curse_search(api_key, str(q), "mod", game_version=mc_version, limit=12)
        except Exception:  # noqa: BLE001
            continue
        hit = _pick_hit(hits, target)
        if hit:
            return hit
    return None


def find_project(meta: dict, loader: str = "", mc_version: str = "", filename: str = "",
                 api_key: str = ""):
    """Modrinth 先行：绝大多数模组在 Modrinth 就能定案，CurseForge 一条请求都不用发。
    Modrinth 1 秒内没给结果才真正去问 CurseForge（慢的是社区镜像），谁先给出可信结果用谁。
    原来串行「Modrinth 全查完 → 再查 CurseForge」，最慢一个模组要 12 秒以上。"""
    q = queue.Queue()
    cancel = threading.Event()
    started = []

    def run_modrinth():
        try:
            q.put(("modrinth", find_modrinth_project(meta, loader, mc_version, filename)))
        except Exception as e:  # noqa: BLE001
            log.debug("Modrinth 查询失败: %s", e)
            q.put(("modrinth", None))

    def run_cf():
        if cancel.wait(1.0):   # 等 Modrinth 一秒，命中的话这里直接不发请求
            return
        try:
            q.put(("curseforge", find_cf_project(meta, mc_version, api_key, filename)))
        except Exception as e:  # noqa: BLE001
            log.debug("CurseForge 查询失败: %s", e)
            q.put(("curseforge", None))

    for fn in (run_modrinth, run_cf):
        t = threading.Thread(target=fn, daemon=True)
        t.start()
        started.append(t)

    cf_hit = None
    mr_done = False
    deadline = time.monotonic() + 18
    while time.monotonic() < deadline:
        try:
            src, hit = q.get(timeout=0.2)
        except queue.Empty:
            if not any(t.is_alive() for t in started):
                break
            continue
        if src == "modrinth":
            mr_done = True
            if hit:
                cancel.set()
                return hit                  # Modrinth 命中，最准，直接用
            if cf_hit:
                return cf_hit
            continue
        if hit:
            cf_hit = hit
            if mr_done:
                return hit
            # CF 先到手：再给 Modrinth 3 秒（它筛过版本，更可信）
            try:
                src2, hit2 = q.get(timeout=3.0)
            except queue.Empty:
                return hit
            return hit2 or hit
    return cf_hit


# ------------------------------------------------------- 项目 id 缓存（跨次启动）
_PROJ_CACHE_FILE = "mod_projects.json"


def load_project_cache() -> dict:
    """上次查到的 modId → (project_id, source)，命中就不再发搜索请求。"""
    try:
        p = paths.cache_dir() / _PROJ_CACHE_FILE
        data = json.loads(p.read_text("utf-8"))
        if isinstance(data, dict):
            return {k: tuple(v) for k, v in data.items()
                    if isinstance(v, (list, tuple)) and len(v) == 2}
    except Exception:  # noqa: BLE001
        pass
    return {}


def save_project_cache(cache) -> None:
    try:
        p = paths.cache_dir() / _PROJ_CACHE_FILE
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(dict(cache), ensure_ascii=False), "utf-8")
        tmp.replace(p)
    except Exception as e:  # noqa: BLE001
        log.debug("保存模组项目缓存失败: %s", e)


def _ver_nums(v):
    """版本号转可比较元组：0.136.1+1.21.8 → (0,136,1)"""
    head = str(v or "").split("+")[0]
    nums = re.findall(r"\d+", head)
    return tuple(int(x) for x in nums) if nums else (0,)


def is_newer(latest: str, current: str) -> bool:
    if not re.search(r"\d", str(current or "")):
        return False  # 当前版本号解析不出数字，不做新旧比较，避免误标
    a, b = _ver_nums(latest), _ver_nums(current)
    if a == b:
        return False
    n = max(len(a), len(b))
    a = a + (0,) * (n - len(a))
    b = b + (0,) * (n - len(b))
    return a > b


_LOADER_KEY = {"fabric": "fabric", "forge": "forge", "neoforge": "neoforge",
               "quilt": "quilt", "liteloader": "liteloader", "optifine": "optifine"}


def _loader_key(loader: str) -> str:
    """界面标签（Forge/Fabric…）归一化成 Modrinth/CF 用的小写加载器 key。"""
    k = str(loader or "").lower()
    return _LOADER_KEY.get(k, k)


def _sha1_of(path, chunk=1 << 20):
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(chunk), b""):
            h.update(block)
    return h.hexdigest()


# 形如 1.7.10 / 1.21.8 / 26.3 的 Minecraft 版本号（出现在文件名里不是模组版本）
_MC_VER_RE = re.compile(r"^(?:1\.(?:[7-9]|1\d|2[01])(?:\.\d{1,2})?|2[5-9](?:\.\d+){1,2})$", re.I)


def _ver_from_name(name: str, mc_version: str = "") -> str:
    """从文件名里取模组版本号，跳过 MC 版本号：
    sodium-fabric-0.7.3+mc1.21.8.jar → 0.7.3；carryon-1.12.2-1.12.7.23.jar → 1.12.7.23"""
    stem = Path(str(name)).stem
    stem = re.sub(r"\[[^\]]*\]|\([^)]*\)|\{[^}]*\}", " ", stem)      # 去 [中文名]/（说明）
    stem = re.sub(r"(?i)\+(?:mc)?\d+(?:\.\d+)*$", "", stem)          # 去 +mc1.21.8 / +1.21.6 后缀
    tier1, tier2, tier3 = [], [], []
    for tok in reversed(re.split(r"[-_+\s]+", stem)):
        if not re.search(r"\d", tok):
            continue
        low = tok.lower()
        if re.fullmatch(r"mc\d+(?:\.\d+)*", low):
            continue                                                 # mc1.21.8
        if mc_version and low == str(mc_version).lower():
            continue                                                 # 当前游戏版本
        if _MC_VER_RE.match(low):
            tier3.append(tok)
        elif re.fullmatch(r"\d+(?:\.\d+){0,3}[a-z]?", low):
            tier1.append(tok)                                        # 纯数字版本，最可信
        else:
            tier2.append(tok)                                        # 带字母的混合版本
    # 优先级：纯数字 > 像 MC 版本号的纯数字 > 带字母的混合串（kotlin.2.4.21 / sakura.8）
    for tier in (tier1, tier3, tier2):
        if tier:
            return tier[0]
    return ""


_CF_LOADER_TOKENS = ("forge", "fabric", "neoforge", "quilt", "liteloader", "optifine")


def _cf_pick(api_key: str, hit: dict, mc_version: str, loader: str):
    """在 CF 文件里挑与当前 MC 版本/加载器匹配的最新文件；不匹配则返回 None。
    先只拉最近 20 个文件快速匹配，首页没对上才退到完整列表。"""
    pid = hit["project_id"]
    low_loader = (loader or "").lower()

    def gvs_of(f):
        raw = f.get("game_versions") or f.get("gameVersions") or []
        return [str(x).lower() for x in raw]

    def loader_ok(g):
        if not any(t in g for t in _CF_LOADER_TOKENS):
            return True  # 老版本 CF 文件 gvs 只标 MC 版本，不挑加载器
        return low_loader in g

    def first_match(rows):
        for f in rows:  # 第一遍：版本 + 加载器都匹配
            g = gvs_of(f)
            if mc_version and mc_version.lower() not in g:
                continue
            if loader_ok(g):
                return f
        for f in rows:  # 第二遍：只匹配 MC 版本，放宽加载器
            g = gvs_of(f)
            if mc_version and mc_version.lower() not in g:
                continue
            return f
        return None

    # 让服务端先按 MC 版本过滤，一次请求就够；拿不到再退回不带过滤的最近 20 个
    if mc_version:
        rows = content.curse_recent_files(api_key, pid, 30, game_version=mc_version)
        m = first_match(rows)
        if m:
            return m
    rows = content.curse_recent_files(api_key, pid, 20)
    m = first_match(rows)
    if m:
        return m
    if mc_version:
        return None  # 服务端已确认没有适配该 MC 版本的文件，不必再拉百条
    try:
        files = content.curseforge_project_versions(api_key, pid, limit=100)
    except Exception:  # noqa: BLE001
        return None
    return first_match(files)


def check_update(jar_path, loader: str = "", mc_version: str = "", project_cache=None,
                 api_key: str = "") -> dict:
    """检查单个模组是否有新版本。有则返回 {source, project_id, title, current, latest,
    url, filename, sha1, ...}，否则 None。project_cache: {modId: pid} 复用，少发搜索请求。"""
    jar = Path(jar_path)
    meta = read_meta(str(jar))
    loader = _loader_key(loader)
    cache = project_cache if project_cache is not None else {}
    pid, title, slug = "", "", ""
    current = meta.get("version", "")
    source = "modrinth"
    hit = None
    mid = meta.get("id", "")
    if mid and mid in cache:
        pid, source = cache[mid]
    else:
        hit = find_project(meta, loader, mc_version, jar.name, api_key)
        if not hit:
            return None
        pid = hit.get("project_id", "")
        title = hit.get("title", "")
        slug = hit.get("slug", "")
        source = hit.get("source", "modrinth")
        if mid:
            cache[mid] = (pid, source)
    if not pid:
        return None

    # 当前版本：老 Forge 的 mcmod.info 版本常过期，文件名里的版本号更可靠；
    # 两者都有时，取较新的那个作为已装版本。
    cur_name = _ver_from_name(jar.name, mc_version)
    cur = current if re.search(r"\d", str(current or "")) else cur_name
    if cur_name and is_newer(cur_name, cur):
        cur = cur_name

    # CurseForge 分支：按 MC 版本/加载器挑最新文件，按文件名里的版本号比
    if source == "curseforge":
        f = _cf_pick(api_key, hit or {"project_id": pid}, mc_version, loader)
        if not f:
            return None
        fname = f.get("filename") or ""
        newver = _ver_from_name(fname, mc_version) or f.get("version_number") or ""
        if not fname or not newver or not cur or not is_newer(newver, cur):
            return None
        return {
            "source": "curseforge", "project_id": pid, "title": title, "slug": slug,
            "current": cur, "latest": newver,
            "url": f.get("url", ""), "filename": fname, "sha1": None, "size": f.get("size"),
            "file_id": (hit or {}).get("file_id"), "file_name": (hit or {}).get("file_name"),
        }

    # Modrinth 分支
    try:
        latest = content.modrinth_pick_version(
            pid,
            game_versions=[mc_version] if mc_version else None,
            loaders=[loader] if loader else None,
        )
    except Exception:  # noqa: BLE001
        return None
    # version_number 常带 MC 前缀（mc1.21.8-0.7.3-fabric），比较用文件名解析出的版本
    show_ver = str(latest.get("version_number") or "")
    newver = _ver_from_name(latest.get("filename") or "", mc_version) or show_ver
    if not newver or not cur or not is_newer(newver, cur):
        return None
    if not title:
        try:
            d = content.modrinth_project_detail(pid)
            title, slug = d.get("title", ""), d.get("slug", "")
        except Exception:  # noqa: BLE001
            title, slug = "", ""
    return {
        "source": "modrinth", "project_id": pid, "title": title, "slug": slug,
        "current": cur, "latest": show_ver or newver,
        "url": latest.get("url", ""), "filename": latest.get("filename", ""),
        "sha1": latest.get("sha1"), "size": latest.get("size"),
    }


def detect_loader(vj: dict) -> str:
    """从合并后的版本 json 判断加载器类型（给 Modrinth 用）。"""
    main = str((vj or {}).get("mainClass") or "").lower()
    libs = " ".join(str(l.get("name", "")) for l in ((vj or {}).get("libraries") or [])).lower()
    if "quilt" in main or "org.quiltmc" in libs:
        return "quilt"
    # 注意：NeoForge 也带 net.fabricmc:sponge-mixin，不能只看 fabricmc
    if "knotclient" in main or "fabric-loader" in libs or "net.fabricmc.loader" in libs:
        return "fabric"
    if "bootstraplauncher" in main:
        return "neoforge" if "neoforged" in libs else "forge"
    if "forge" in main or "net.minecraftforge" in libs:
        return "forge"
    return ""


def mc_version_of(vj: dict, vid: str = "") -> str:
    """加载器版本 json 的 inheritsFrom 就是原版版本号。"""
    vj = vj or {}
    base = str(vj.get("inheritsFrom") or "")
    if base:
        return base
    m = re.match(r"^([0-9][0-9.]*)-", str(vid or vj.get("id") or ""))
    if m:
        return m.group(1)
    i = str(vj.get("id") or "")
    return i if re.match(r"^[0-9][0-9.]*$", i) else ""
