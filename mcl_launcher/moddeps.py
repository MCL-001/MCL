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
    """扫描 mods 目录，返回 (已装 id 集合, {候选 id: [(要求它的模组, 版本范围)]})。

    靠 _relations()/ _jar_mod_versions() 收集，和冲突自检用同一套解析，因此：
      · jar-in-jar 里打包进来的子模组（Create 6 的 flywheel / ponder、aeronautics 的 simulated）
        算"已装"，不会再被当成缺前置重复下载一份到 mods 里；
      · 只收 type=required 且 mandatory 不为 false 的依赖，
        type=incompatible / optional / discouraged 的条目一律不进补齐清单
        （以前会把"声明不兼容"的模组当成前置去下载，等于自己往 mods 里塞冲突项）。
    """
    installed, required = set(), {}
    d = Path(mods_dir)
    if not d.is_dir():
        return installed, required
    for jar in sorted(d.glob("*.jar")):
        if jar.name.startswith(".mcl_dl_"):
            continue
        try:
            with zipfile.ZipFile(jar) as zf:
                installed |= set(_jar_mod_versions(zf).keys())
                rels = _relations(zf)
        except Exception as e:  # noqa: BLE001
            log.debug("跳过无法读取的模组 %s: %s", jar.name, e)
            continue
        for owner, kind, target, rng in rels:
            if kind != "requires" or not target or target == owner:
                continue
            if target in _SKIP_TARGETS or owner in _SKIP_TARGETS:
                continue
            required.setdefault(target, []).append((owner, rng))
    return installed, required


_SCAN_FILE = "moddeps_scan.json"


def _dir_fingerprint(d: Path) -> str:
    """mods 目录指纹（文件名+大小+修改时间），没变就不用重新解压每个 jar。"""
    try:
        items = []
        for jar in sorted(d.glob("*.jar")):
            st = jar.stat()
            items.append(f"{jar.name}:{st.st_size}:{int(st.st_mtime)}")
        return hashlib.sha1("|".join(items).encode("utf-8")).hexdigest() if items else ""
    except OSError:
        return ""


def scan_cached(mods_dir) -> tuple:
    """scan() 的带缓存版本：mods 目录没动过就直接复用上次结果。

    一次启动只做几十次 stat，不再把每个 jar 都打开解一遍，
    这样「没有要补的前置」时整段检查几乎瞬间结束。
    """
    d = Path(mods_dir)
    fp = _dir_fingerprint(d)
    if not fp:
        return set(), {}
    p = paths.mcl_dir() / "cache" / _SCAN_FILE
    try:
        with open(p, "r", encoding="utf-8") as f:
            c = json.load(f)
        if isinstance(c, dict) and c.get("fp") == fp:
            installed = set(c.get("installed") or [])
            required = {}
            for k, v in (c.get("required") or {}).items():
                required[k] = [tuple(x) for x in (v or [])]
            return installed, required
    except Exception:  # noqa: BLE001
        pass
    installed, required = scan(d)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            json.dump({"fp": fp, "installed": sorted(installed),
                       "required": {k: [list(x) for x in v] for k, v in required.items()}},
                      f, ensure_ascii=False)
    except Exception:  # noqa: BLE001
        pass
    return installed, required


# ------------------------------------------------------------------ 下载补齐
def _verify_mod_id(jar: Path, modid: str) -> bool:
    """下到的 jar 里真的带这个 modId 吗（下划线/短横线写法不一致也算，比如 mezz_config 与 mezzconfig）。"""
    try:
        with zipfile.ZipFile(jar) as zf:
            ids, _ = _jar_ids(zf)
    except Exception:  # noqa: BLE001
        return False
    if modid in ids:
        return True
    want = _norm(modid)
    return bool(want) and any(_norm(i) == want for i in ids)


def _dep_queries(modid: str) -> list:
    """前置 modId 的多种搜索写法：Modrinth 搜索对下划线很敏感，mezz_config 直接搜是 0 结果，
    写成 mezz-config / mezzconfig 才找得到 MezzConfig。这里把变体一次列全。"""
    mid = str(modid or "").strip()
    if not mid:
        return []
    flat = re.sub(r"[-_\s]+", "", mid)
    alts = [mid, mid.replace("_", "-"), mid.replace("-", "_"),
            flat, re.sub(r"[-_]+", " ", mid)]
    if flat:
        alts.append(flat[:1].upper() + flat[1:])
    out, seen = [], set()
    for a in alts:
        a = a.strip()
        k = a.lower()          # 去重只看字面，不能按 _norm 归一（否则下划线和短横线会被当成同一个词）
        if a and k not in seen:
            seen.add(k)
            out.append(a)
    return out


def _try_install(modid: str, mods_dir: Path, game_versions, loader: str, ranges=()) -> Path:
    """按 modId 在 Modrinth 找项目并下载，校验通过才落到 mods 目录。

    ranges 是要求它的模组声明的版本范围：下到的 jar 里版本号必须落在范围内才算补对，
    否则继续换候选（以前不看范围，会给「要 4.5.3+」的前置塞个 4.5.2 进去）。
    """
    hits, seen_pid = [], set()
    for q in _dep_queries(modid):
        try:
            got = content.modrinth_search(q, "mod", game_versions=game_versions,
                                          loaders=[loader] if loader else None, limit=12)
        except Exception as e:  # noqa: BLE001
            log.warning("搜索前置 %s（%s）失败: %s", modid, q, e)
            got = []
        for h in got:
            pid = h.get("project_id")
            if pid and pid not in seen_pid:
                seen_pid.add(pid)
                hits.append(h)
        if hits:
            break          # 有候选就先用，别再花请求
    if not hits:
        # 有些前置库不标 MC 版本/加载器，带过滤搜不到，去掉过滤再搜一轮
        for q in _dep_queries(modid)[:2]:
            try:
                got = content.modrinth_search(q, "mod", limit=12)
            except Exception:  # noqa: BLE001
                got = []
            for h in got:
                pid = h.get("project_id")
                if pid and pid not in seen_pid:
                    seen_pid.add(pid)
                    hits.append(h)
            if hits:
                break
    # 短名/标题完全对上的排最前，其余按下载量排，避免"某某附属"抢先
    low = _norm(modid)

    def _rank(h):
        slug = _norm(h.get("slug", ""))
        title = _norm(h.get("title", ""))
        return (0 if low and low in (slug, title) else 1,
                -int(h.get("downloads") or 0 or 0))

    hits.sort(key=_rank)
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
            if not _verify_mod_id(tmp, modid):
                log.info("前置 %s: 候选 %s 里没有该 id，继续找", modid, name)
                tmp.unlink()
                continue
            if ranges:
                got = ""
                try:
                    with zipfile.ZipFile(tmp) as zf:
                        got = str((_jar_mod_versions(zf) or {}).get(modid) or vinfo.get("version_number") or "")
                except Exception:  # noqa: BLE001
                    got = str(vinfo.get("version_number") or "")
                bad = [r for r in ranges if r and not ver_in_range(got, r)]
                if bad:
                    log.info("前置 %s: 候选 %s 版本 %s 不满足 %s，换下一个", modid, name, got, bad[0])
                    tmp.unlink()
                    continue
            dest = mods_dir / name
            if dest.exists():
                dest.unlink()
            tmp.replace(dest)
            log.info("已补前置 %s -> %s", modid, dest.name)
            return dest
        except Exception as e:  # noqa: BLE001
            log.warning("下载前置 %s 失败(%s): %s", modid, name, e)
            try:
                tmp.unlink()
            except OSError:
                pass
    return None


# ------------------------------------------------------------------ 补不上的前置别反复试
_SKIP_FILE = "moddeps_skip.json"
# 第 1 次失败 1 天后再试，第 2 次 3 天，之后 7 天；命中缓存的这次直接跳过
_SKIP_DELAYS = (1, 3, 7)


def _skip_path():
    return paths.mcl_dir() / "cache" / _SKIP_FILE


def _load_skip() -> dict:
    try:
        with open(_skip_path(), "r", encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _save_skip(d: dict):
    try:
        p = _skip_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
    except Exception:  # noqa: BLE001
        pass


def _dep_key(modid: str, mc_version: str, loader: str) -> str:
    return "|".join((str(mc_version or "*").lower(), str(loader or "*").lower(), modid.lower()))


def missing(mods_dir, mc_version: str = "", loader: str = "", ignore_skip: bool = False) -> list:
    """算一遍"真正缺、且值得去补"的前置：[(modid, [要求它的模组])]，供界面预览用。
    ignore_skip=True 时不看失败退避记录，把「该补但补不上」的也列出来给用户看。"""
    if not loader:
        return []              # 认不出加载器就不判断前置，免得瞎报
    installed, required = scan_cached(mods_dir)
    skip, now = _load_skip(), time.time()
    out = []
    for modid in sorted(required):
        if modid in installed:
            continue
        if not ignore_skip:
            rec = skip.get(_dep_key(modid, mc_version, loader)) or {}
            if rec:
                n = max(1, int(rec.get("n") or 0) or 1)
                delay = _SKIP_DELAYS[min(n, len(_SKIP_DELAYS)) - 1] * 86400
                if now - float(rec.get("ts") or 0) < delay:
                    continue
        out.append((modid, [o for o, _r in (required.get(modid) or [])]))
    return out


def ensure(mods_dir, mc_version: str, loader: str, progress=None):
    """启动前调用：把缺失的模组前置下载到 mods_dir。

    返回 (补上的 modId 列表, 仍缺的 [(modid, [要求它的模组])])，
    仍缺的那部分要告诉用户，否则进游戏只会看到红屏。"""
    d = Path(mods_dir)
    if not d.is_dir() or not loader:
        return [], []
    installed, required = scan_cached(d)
    if not required:
        return [], []
    game_versions = [mc_version] if mc_version else None
    skip, now = _load_skip(), time.time()
    todo = []
    for modid in sorted(required):
        if modid in installed:
            continue
        rec = skip.get(_dep_key(modid, mc_version, loader)) or {}
        n = max(1, int(rec.get("n") or 0) or 1)
        delay = _SKIP_DELAYS[min(n, len(_SKIP_DELAYS)) - 1] * 86400
        if rec and now - float(rec.get("ts") or 0) < delay:
            log.debug("前置 %s 上次没补上（第 %s 次），这次先跳过", modid, rec.get("n"))
            continue
        todo.append(modid)
    if not todo:
        return [], [(m, [o for o, _r in (required.get(m) or [])])
                    for m in sorted(required) if m not in installed]
    done, changed = [], False
    for i, modid in enumerate(todo):
        if progress:
            progress(f"正在补前置 ({i + 1}/{len(todo)})：{modid}")
        key = _dep_key(modid, mc_version, loader)
        ranges = [r for _o, r in (required.get(modid) or []) if r]
        got = None
        try:
            got = _try_install(modid, d, game_versions, loader, ranges=ranges)
        except Exception as e:  # noqa: BLE001
            log.warning("补前置 %s 异常: %s", modid, e)
        if got:
            done.append(modid)
            if skip.pop(key, None) is not None:
                changed = True
        else:
            rec = skip.get(key) or {}
            skip[key] = {"n": int(rec.get("n") or 0) + 1, "ts": now}
            changed = True
            log.info("前置 %s 这次没补上，记下推迟重试", modid)
    if changed:
        _save_skip(skip)
    if done:
        log.info("本次自动补齐前置: %s", ", ".join(done))
    # 补完之后还缺哪些（含本轮退避跳过的），交给界面提示用户
    still = [(m, [o for o, _r in (required.get(m) or [])])
             for m in sorted(required) if m not in installed and m not in done]
    return done, still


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
        # 用 modId 精确搜出来的第一条：只有 slug/标题真的对得上才认。
        # 搜索相关度偶尔很离谱（搜 interiors 第一条给 Aesthetic Stairs），
        # 不校验相似度就会把别人的项目当成本模组，误报「有新版本」。
        if mid and _norm(q) == _norm(mid) and hits:
            h0 = hits[0]
            if h0.get("project_id") and _sim(target, _norm(h0.get("slug") or h0.get("title"))) >= _HIT_MIN:
                return h0
        # 带版本过滤一条都没搜到：摘掉过滤再确认一次「项目是否存在」
        # （存在但没有本版本的文件 = 没有更新，可以省掉 CurseForge 那一长串慢请求）
        if not hits and mid and _norm(q) == _norm(mid) and mc_version:
            try:
                hits = content.modrinth_search(str(q), "mod", limit=10)
            except Exception:  # noqa: BLE001
                hits = []
            hit = _pick_hit(hits, target)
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
_PROJ_CACHE_VER = 2      # 老版本缓存里有认错项目的条目（interiors→Aesthetic Stairs），换版号直接丢弃重建


def load_project_cache() -> dict:
    """上次查到的 modId → (project_id, source)，命中就不再发搜索请求。"""
    try:
        p = paths.cache_dir() / _PROJ_CACHE_FILE
        data = json.loads(p.read_text("utf-8"))
        if isinstance(data, dict) and data.get("_v") == _PROJ_CACHE_VER:
            m = data.get("map")
            if isinstance(m, dict):
                return {k: tuple(v) for k, v in m.items()
                        if isinstance(v, (list, tuple)) and len(v) == 2}
    except Exception:  # noqa: BLE001
        pass
    return {}


def save_project_cache(cache) -> None:
    try:
        p = paths.cache_dir() / _PROJ_CACHE_FILE
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        body = {"_v": _PROJ_CACHE_VER,
                "map": {k: list(v) for k, v in dict(cache).items()}}
        tmp.write_text(json.dumps(body, ensure_ascii=False), "utf-8")
        tmp.replace(p)
    except Exception as e:  # noqa: BLE001
        log.debug("保存模组项目缓存失败: %s", e)


_VERIFIED = {}      # {(modId, pid): bool} 本次运行内记住校验结果，别重复问


def _cached_pid_ok(meta: dict, pid: str, source: str, filename: str = "") -> bool:
    """校验缓存里的项目 id 确实属于这个模组（防止缓存里认错的 id 一直生效）。"""
    mid = str((meta or {}).get("id") or "")
    key = (mid, pid)
    if key in _VERIFIED:
        return _VERIFIED[key]
    ok = True
    if source != "curseforge" and pid:
        try:
            d = content.modrinth_project_detail(pid)
            target = _norm(mid) or _norm(_name_query(filename))
            ok = max(_sim(target, _norm(d.get("slug"))),
                     _sim(target, _norm(d.get("title")))) >= _HIT_MIN
        except Exception:  # noqa: BLE001
            ok = True     # 网络抖动时不要误删正常缓存
    _VERIFIED[key] = ok
    return ok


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


_SHA_CACHE_FILE = "jar_sha1.json"


def _sha_cache() -> dict:
    try:
        p = paths.cache_dir() / _SHA_CACHE_FILE
        if p.exists():
            return json.loads(p.read_text("utf-8")) or {}
    except Exception:  # noqa: BLE001
        pass
    return {}


def _sha_cache_save(d: dict) -> None:
    try:
        p = paths.cache_dir() / _SHA_CACHE_FILE
        p.parent.mkdir(parents=True, exist_ok=True)
        if len(d) > 800:                       # 只留最近的一批，别让缓存无限长
            d = dict(list(d.items())[-800:])
        p.write_text(json.dumps(d), "utf-8")
    except Exception:  # noqa: BLE001
        pass


def jar_sha1(jar, cache=None) -> str:
    """jar 的 sha1，按「路径 + 大小 + 修改时间」缓存。

    几十 MB 的整合包 jar 每次都重算要多花几百毫秒，改过的文件因为 mtime/大小变化会自动重算。
    """
    jar = Path(jar)
    d = cache if cache is not None else _sha_cache()
    key = str(jar)
    try:
        st = jar.stat()
    except OSError:
        return ""
    sig = [int(st.st_size), int(st.st_mtime)]
    old = d.get(key)
    if isinstance(old, list) and len(old) == 3 and old[0] == sig[0] and old[1] == sig[1]:
        return str(old[2])
    try:
        h = net.sha1_of(jar).lower()
    except OSError:
        return ""
    d[key] = [sig[0], sig[1], h]
    return h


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
                 api_key: str = "", trust_cache: bool = True) -> dict:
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
    if mid and mid in cache and trust_cache:
        c_pid, c_src = cache[mid]
        if _cached_pid_ok(meta, c_pid, c_src, jar.name):
            pid, source = c_pid, c_src
        else:
            cache.pop(mid, None)              # 缓存里认错了项目，丢掉重新找
    if not pid:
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


def _short_ver_of(ver_obj: dict, mc_version: str = "") -> tuple:
    """从版本对象里取「用于比较的版本号」和「用于显示的文件名/URL/哈希」。"""
    fn = ""
    files = ver_obj.get("files") or []
    for f in files:
        if f.get("primary"):
            fn = f.get("filename") or ""
            break
    if not fn and files:
        fn = files[0].get("filename") or ""
    show = str(ver_obj.get("version_number") or "")
    short = _ver_from_name(fn, mc_version) or show
    return short, show, fn


def check_updates_batch(jars, loader: str = "", mc_version: str = "", project_cache=None,
                        api_key: str = "", progress=None) -> dict:
    """一次查完目录里所有模组的更新（PCL2 同款做法）。

    ① 本地算每个 jar 的 sha1（纯本地 IO，几十个文件也就几百毫秒）；
    ② POST /v2/version_files 一批哈希问「这是哪个版本」—— 100 个一批，1 个请求搞定；
    ③ POST /v2/version_files/update 同一批哈希问「在当前加载器/MC 版本下最新是哪个」；
    ④ 只有 Modrinth 不认识的 jar（CurseForge 独占或改名文件）才回退到老的逐个查询。

    返回 {jar 文件名: info}，info 结构与 check_update 一致。
    """
    jars = [Path(j) for j in jars]
    if not jars:
        return {}
    lkey = _loader_key(loader)
    cache = project_cache if project_cache is not None else {}

    hashes, metas = {}, {}
    sha_cache = _sha_cache()
    for jar in jars:
        h = jar_sha1(jar, sha_cache)
        if not h:
            continue
        hashes[h] = jar
        metas[h] = read_meta(str(jar))
    _sha_cache_save(sha_cache)
    if progress:
        try:
            progress(f"已算出 {len(hashes)} 个文件的指纹")
        except Exception:  # noqa: BLE001
            pass

    cur_map, new_map = {}, {}
    if hashes:
        from concurrent.futures import ThreadPoolExecutor
        # 「这是哪个版本」和「最新是哪个版本」互不依赖，两条请求并行发，省掉一半等待
        with ThreadPoolExecutor(max_workers=2) as ex:
            f_cur = ex.submit(content.modrinth_versions_by_hashes, list(hashes))
            f_new = ex.submit(content.modrinth_latest_by_hashes, list(hashes),
                              [lkey] if lkey else None, [mc_version] if mc_version else None)
            try:
                cur_map = f_cur.result() or {}
            except Exception:  # noqa: BLE001
                cur_map = {}
            try:
                new_map = f_new.result() or {}
            except Exception:  # noqa: BLE001
                new_map = {}

    found, fallback = {}, []
    for h, jar in hashes.items():
        cur_v = cur_map.get(h)
        if not cur_v:
            fallback.append(jar)                      # Modrinth 没这个文件，交给老逻辑（含 CF）
            continue
        new_v = new_map.get(h)
        if not new_v:
            continue                                  # 没有适配当前加载器/MC 的新版本
        if str(new_v.get("id") or "") == str(cur_v.get("id") or ""):
            continue                                  # 已是最新
        cver, _, _ = _short_ver_of(cur_v, mc_version)
        nver, nshow, nfn = _short_ver_of(new_v, mc_version)
        if cver and nver and not is_newer(nver, cver):
            continue
        meta = metas.get(h) or {}
        fn = nfn
        url, sha1, size = "", None, None
        for f in new_v.get("files") or []:
            if f.get("filename") == fn or (f.get("primary") and not fn):
                url = f.get("url") or url
                sha1 = (f.get("hashes") or {}).get("sha1")
                size = f.get("size")
                fn = f.get("filename") or fn
                break
        if not url and (new_v.get("files") or []):
            f0 = new_v["files"][0]
            url = f0.get("url") or ""
            sha1 = sha1 or (f0.get("hashes") or {}).get("sha1")
            size = size or f0.get("size")
            fn = fn or f0.get("filename") or ""
        pid = str(new_v.get("project_id") or "")
        title = meta.get("name") or meta.get("id") or jar.stem
        found[jar.name] = {
            "source": "modrinth", "project_id": pid, "title": title, "slug": "",
            "current": cver or str(cur_v.get("version_number") or ""),
            "latest": nshow or nver, "url": url, "filename": fn,
            "sha1": sha1, "size": size, "name": meta.get("name") or "",
        }
        if pid and meta.get("id"):
            cache[meta["id"]] = (pid, "modrinth")
        if progress:
            try:
                progress(f"{jar.name} 有新版本 {nshow or nver}")
            except Exception:  # noqa: BLE001
                pass

    # 回退：Modrinth 认不出的文件（CurseForge 独占 / 自己改过名 / 手改过 jar）
    if fallback:
        from concurrent.futures import ThreadPoolExecutor
        by_jar = {str(j): h for h, j in hashes.items()}
        noid = _load_noid()
        now = time.time()
        todo, skipped = [], 0
        for j in fallback:
            h = by_jar.get(str(j), "")
            ts = noid.get(h)
            if ts and now - float(ts) < _NOID_TTL:
                skipped += 1                    # 上次就查不到来源，一天内不再白跑一遍
                continue
            todo.append(j)
        if skipped and progress:
            try:
                progress(f"{skipped} 个模组来源未知（缓存记住），本轮跳过")
            except Exception:  # noqa: BLE001
                pass
        if todo:
            # ① 先用 jar 自带的 CurseForge 主页地址认出项目：mods.toml 里就写着
            #    https://www.curseforge.com/minecraft/mc-mods/<slug>，一次轻请求，可并发
            def seed_cf(j):
                meta = metas.get(by_jar.get(str(j), ""), {}) or {}
                mid = meta.get("id") or ""
                slug = _cf_slug_from_homepage(meta.get("homepage") or "")
                if not mid or not slug:
                    return None
                try:
                    d = content.cfwidget_project(slug)
                except Exception:  # noqa: BLE001
                    return None
                pid = str(d.get("project_id") or "")
                if not pid:
                    return None
                cache[mid] = (pid, "curseforge")
                return pid

            with ThreadPoolExecutor(max_workers=max(2, min(12, len(todo)))) as ex:
                list(ex.map(seed_cf, todo))

            # ② 剩下还不知道项目的，用 CurseForge 指纹批量问（200 个一批，比逐个搜快且准）
            matched = {}
            unknown = [j for j in todo
                       if not cache.get((metas.get(by_jar.get(str(j), ""), {}) or {}).get("id", ""))]
            if unknown:
                fp_cache = _load_json_file(_FP_CACHE_FILE)
                fps = {}
                for j in unknown:
                    fp = cf_fingerprint(j, fp_cache)
                    if fp:
                        fps[fp] = j
                _save_json_file(_FP_CACHE_FILE, fp_cache)
                if fps:
                    for m in content.curse_fingerprints(api_key, list(fps)):
                        pid = str(m.get("id") or "")
                        f = m.get("file") or {}
                        key = int(f.get("fileFingerprint") or m.get("fileFingerprint") or 0)
                        jar = fps.get(key)
                        if jar is not None and pid:
                            matched[str(jar)] = (pid, str(m.get("name") or ""))

            # ③ 项目已定：CF 的直接比文件列表（1 个请求），仍未知的才退回名字搜索
            left, cf_jobs = [], []
            for j in todo:
                key = str(j)
                meta = metas.get(by_jar.get(key, ""), {}) or {}
                if key in matched:
                    pid, pname = matched[key]
                    if meta.get("id"):
                        cache[meta["id"]] = (pid, "curseforge")
                    cf_jobs.append((j, meta, pid, pname))
                elif cache.get(meta.get("id", "")):
                    c_pid, c_src = cache[meta["id"]]
                    cf_jobs.append((j, meta, c_pid, meta.get("name") or ""))
                else:
                    left.append(j)

            def cf_one(job):
                j, meta, pid, pname = job
                return j, _cf_update_info(j, meta, pid, pname, api_key, mc_version, loader)

            if cf_jobs:
                with ThreadPoolExecutor(max_workers=max(2, min(12, len(cf_jobs)))) as ex:
                    for jar, info in ex.map(cf_one, cf_jobs):
                        h = by_jar.get(str(jar), "")
                        if info:
                            found[jar.name] = info
                            if h:
                                noid.pop(h, None)
            if left:
                with ThreadPoolExecutor(max_workers=max(2, min(12, len(left)))) as ex:
                    futs = {ex.submit(check_update, str(j), loader, mc_version, cache, api_key): j
                            for j in left}
                    for fut in futs:
                        jar = futs[fut]
                        try:
                            info = fut.result()
                        except Exception:  # noqa: BLE001
                            info = None
                        h = by_jar.get(str(jar), "")
                        if info:
                            found[jar.name] = info
                            if h:
                                noid.pop(h, None)
                        elif h and not cache.get((metas.get(h) or {}).get("id", "")):
                            noid[h] = now        # 连项目都没找到，记下来别总重试
            for j in todo:
                h = by_jar.get(str(j), "")
                if not h or str(j) in matched:
                    continue
                mid = (metas.get(h) or {}).get("id", "")
                if not cache.get(mid) and h not in noid:
                    noid[h] = now                # 指纹认不出、名字也搜不到，记下来别天天重试
        _save_noid(noid)
    return found


def _cf_slug_from_homepage(homepage: str) -> str:
    """从 mods.toml 的 homepage 里抠出 CurseForge 项目 slug。"""
    s = str(homepage or "")
    m = re.search(r"curseforge\.com/minecraft/mc-mods/([A-Za-z0-9\-_]+)", s, re.I)
    return m.group(1).lower() if m else ""


def _cf_update_info(jar, meta, pid, pname, api_key, mc_version, loader):
    """CF 指纹认出项目后，挑最新兼容文件并和本地版本比一次。"""
    try:
        f = _cf_pick(api_key, {"project_id": pid}, mc_version, loader)
    except Exception:  # noqa: BLE001
        return None
    if not f:
        return None
    fname = f.get("filename") or f.get("fileName") or ""
    newver = (_ver_from_name(fname, mc_version) or f.get("version_number")
              or f.get("displayName") or "")
    cur = meta.get("version") or ""
    if not re.search(r"\d", str(cur or "")):
        cur = _ver_from_name(jar.name, mc_version)
    if not fname or not newver or not cur or not is_newer(newver, cur):
        return None
    url = content._cf_cdn(f.get("downloadUrl") or f.get("fileUrl") or "")
    if not url:
        try:
            url = content.cfw_file_url(f.get("id"), fname)
        except Exception:  # noqa: BLE001
            url = ""
    return {
        "source": "curseforge", "project_id": pid,
        "title": pname or meta.get("name") or jar.stem, "slug": "",
        "current": cur, "latest": newver, "url": url, "filename": fname,
        "sha1": None, "size": f.get("fileLength"), "file_id": f.get("id"),
        "file_name": fname,
    }


_NOID_FILE = "mod_noid.json"
_NOID_TTL = 86400.0     # 找不到来源的模组，一天内不再重复联网查


# ------------------------------------------------ CurseForge 文件指纹（MurmurHash2）
_FP_CACHE_FILE = "jar_fp.json"


def _murmur2(data: bytes, seed: int = 1) -> int:
    """MurmurHash2（32 位），CurseForge 指纹算法。"""
    m = 0x5BD1E995
    mask = 0xFFFFFFFF
    h = (seed ^ len(data)) & mask
    n = len(data) & ~3
    for i in range(0, n, 4):
        k = int.from_bytes(data[i:i + 4], "little")
        k = (k * m) & mask
        k ^= k >> 24
        k = (k * m) & mask
        h = (h * m) & mask
        h ^= k
    rest = data[n:]
    if len(rest) == 3:
        h ^= rest[2] << 16
    if len(rest) >= 2:
        h ^= rest[1] << 8
    if len(rest) >= 1:
        h ^= rest[0]
        h = (h * m) & mask
    h ^= h >> 13
    h = (h * m) & mask
    h ^= h >> 15
    return h & mask


_FP_SKIP = frozenset((0x09, 0x0A, 0x0D, 0x20))   # 换行/制表/空格不参与哈希（与 PCL2 一致）


def cf_fingerprint(jar, cache=None) -> int:
    """jar 的 CurseForge 指纹（含 filter 与缓存，按路径+大小+mtime 记住结果）。"""
    jar = Path(jar)
    key = str(jar)
    tgt = _load_json_file(_FP_CACHE_FILE)
    d = cache if cache is not None else tgt
    try:
        st = jar.stat()
    except OSError:
        return 0
    sig = [int(st.st_size), int(st.st_mtime)]
    old = d.get(key)
    if isinstance(old, list) and len(old) == 3 and old[0] == sig[0] and old[1] == sig[1]:
        return int(old[2])
    try:
        with open(jar, "rb") as f:
            data = bytes(b for b in f.read() if b not in _FP_SKIP)
    except OSError:
        return 0
    fp = _murmur2(data)
    d[key] = [sig[0], sig[1], fp]
    if cache is None:
        _save_json_file(_FP_CACHE_FILE, d)
    return fp


def _load_json_file(name: str) -> dict:
    try:
        p = paths.cache_dir() / name
        if p.exists():
            d = json.loads(p.read_text("utf-8"))
            if isinstance(d, dict):
                return d
    except Exception:  # noqa: BLE001
        pass
    return {}


def _save_json_file(name: str, d: dict) -> None:
    try:
        p = paths.cache_dir() / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(dict(list(d.items())[-800:])), "utf-8")
    except Exception:  # noqa: BLE001
        pass


def _load_noid() -> dict:
    try:
        p = paths.cache_dir() / _NOID_FILE
        if p.exists():
            d = json.loads(p.read_text("utf-8"))
            if isinstance(d, dict):
                return {str(k): v for k, v in d.items()}
    except Exception:  # noqa: BLE001
        pass
    return {}


def _save_noid(d: dict) -> None:
    try:
        p = paths.cache_dir() / _NOID_FILE
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(dict(list(d.items())[-600:])), "utf-8")
    except Exception:  # noqa: BLE001
        pass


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


# ------------------------------------------------------------ 模组冲突自检
# 游戏里"Error loading mods"绝大多数是四类：两两声明不兼容、前置版本太低、
# 同一功能的两个分支同时装（sodium/embeddium、radium/lithium）、前置缺失。
# 这些信息 mod 自己就写在 mods.toml / fabric.mod.json 里，直接读出来比对即可。
_SKIP_TARGETS = IGNORED | {
    "minecraft", "java", "neoforge", "forge", "fabric", "fabricloader", "fabric_loader",
    "fabric-loader", "fabric_api", "fabric-api", "quilt_loader", "quilt-loader",
    "mixin", "mixinextras", "javafml", "lowcodefml",
}

_SEC_HEAD = re.compile(r"^\[\[([^\]]+)\]\][^\n]*$", re.M)
_KV_D = re.compile(r'^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*"([^"]*)"', re.M)
_KV_S = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*'([^']*)'", re.M)
# 不带引号的裸值：mandatory=false / ordering=AFTER / side=CLIENT 这类
_KV_B = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*([^\s\"'#,\[\]]+)", re.M)


def _kv(body: str) -> dict:
    d = {}
    for m in _KV_B.finditer(body):
        d[m.group(1)] = m.group(2)
    for m in _KV_D.finditer(body):
        d[m.group(1)] = m.group(2)
    for m in _KV_S.finditer(body):
        d.setdefault(m.group(1), m.group(2))
    return d


def _ver_tuple(v):
    s = str(v or "").strip()
    m = re.match(r"^[vV]?(\d+(?:\.\d+)*)", s)
    if not m:
        return None
    return tuple(int(x) for x in m.group(1).split("."))


def _cmp_ver(a, b) -> int:
    n = max(len(a), len(b))
    a = a + (0,) * (n - len(a))
    b = b + (0,) * (n - len(b))
    return (a > b) - (a < b)


def _one_token(ver, tok: str) -> bool:
    """单个比较式，例如 >=1.2 / <2.0 / ^1.2 / 1.2.x"""
    tok = tok.strip().rstrip(",")
    if not tok or tok in ("*", "any", "x"):
        return True
    for op in (">=", "<=", "==", ">", "<", "="):
        if tok.startswith(op):
            bound = _ver_tuple(tok[len(op):])
            if bound is None or ver is None:
                return True
            c = _cmp_ver(ver, bound)
            if op == ">=" and c < 0:
                return False
            if op == "<=" and c > 0:
                return False
            if op == ">" and c <= 0:
                return False
            if op == "<" and c >= 0:
                return False
            if op in ("=", "==") and c != 0:
                return False
            return True
    if tok[0] in "^~":
        bound = _ver_tuple(tok[1:])
        if bound is None or ver is None:
            return True
        return _cmp_ver(ver, bound) >= 0
    if tok.endswith(".x") or tok.endswith(".*") or tok.endswith("X"):
        head = tok[:-2].rstrip(".")
        hv = _ver_tuple(head)
        if hv is None or ver is None:
            return True
        return ver[:len(hv)] == hv
    bound = _ver_tuple(tok)
    if bound is None or ver is None:
        return True
    return _cmp_ver(ver, bound) == 0


def ver_in_range(ver, rng: str) -> bool:
    """Maven / Fabric 两种版本范围判断。解析不出来就放行（宁可漏报，不能误报）。"""
    text = str(rng or "").strip()
    if not text or text in ("*", "any"):
        return True
    v = _ver_tuple(ver)
    if v is None:
        return True
    if text[0] in "[(":
        close = "]" if "]" in text else ")"
        inner = text[1:text.rindex(close)] if close in text else text[1:]
        lo_inc = text[0] == "["
        hi_inc = text.endswith("]")
        parts = [p.strip() for p in inner.split(",")]
        try:
            if parts and parts[0]:
                lo = _ver_tuple(parts[0])
                if lo is not None:
                    c = _cmp_ver(v, lo)
                    if c < 0 or (c == 0 and not lo_inc):
                        return False
            if len(parts) > 1 and parts[1]:
                hi = _ver_tuple(parts[1])
                if hi is not None:
                    c = _cmp_ver(v, hi)
                    if c > 0 or (c == 0 and not hi_inc):
                        return False
        except Exception:  # noqa: BLE001
            return True
        return True
    for tok in re.split(r"[\s,]+", text):
        if tok and not _one_token(v, tok):
            return False
    return True


def _nested_jars(zf: zipfile.ZipFile):
    """jar-in-jar 里打包进来的子模组：Fabric 放 META-INF/jars/（新版）或 jars/，NeoForge/Forge 放
    META-INF/jarjar/。Create 6 的 flywheel/ponder、Fabric API 的各模块都是这么带进来的，
    不递归就会误报「缺少前置」。"""
    try:
        names = zf.namelist()
    except Exception:  # noqa: BLE001
        return
    for n in names:
        if not n.endswith(".jar"):
            continue
        if not (n.startswith("jars/") or n.startswith("META-INF/jars/")
                or n.startswith("META-INF/jarjar/") or n.startswith("META-INF/libraries/")):
            continue
        try:
            with zipfile.ZipFile(zf.open(n)) as inner:
                yield inner
        except Exception:  # noqa: BLE001
            continue


def _relations(zf: zipfile.ZipFile) -> list:
    """读一个 jar 里的模组关系：[(owner_id, 'breaks'|'requires', target_id, range)]"""
    try:
        names = zf.namelist()
    except Exception:  # noqa: BLE001
        return []
    out = []
    for inner in _nested_jars(zf):
        try:
            out.extend(_relations(inner))
        except Exception:  # noqa: BLE001
            continue
    if "fabric.mod.json" in names:
        try:
            data = json.loads(zf.read("fabric.mod.json").decode("utf-8", "ignore"))
        except Exception:  # noqa: BLE001
            data = None
        if isinstance(data, dict):
            mid = str(data.get("id") or "")
            for target, rng in (data.get("depends") or {}).items():
                if isinstance(target, str):
                    out.append((mid, "requires", target, str(rng or "")))
            for target, rng in (data.get("breaks") or {}).items():
                if isinstance(target, str):
                    out.append((mid, "breaks", target, str(rng or "")))
    for tname in ("META-INF/neoforge.mods.toml", "META-INF/mods.toml"):
        if tname not in names:
            continue
        try:
            txt = zf.read(tname).decode("utf-8", "ignore")
        except Exception:  # noqa: BLE001
            break
        heads = list(_SEC_HEAD.finditer(txt))
        owner = ""
        for i, m in enumerate(heads):
            head = m.group(1).strip()
            body = txt[m.end(): heads[i + 1].start() if i + 1 < len(heads) else len(txt)]
            kv = _kv(body)
            if head == "mods":
                owner = owner or kv.get("modId", "")
                continue
            if not head.startswith("dependencies."):
                continue
            # [[dependencies."create"]] 这种带引号的写法要去掉引号
            dep_owner = head.split(".", 1)[1].strip().strip('"\'') or owner
            target = kv.get("modId", "")
            if not target:
                continue
            kind = str(kv.get("type") or "required").lower()
            rng = str(kv.get("versionRange") or "")
            mandatory = str(kv.get("mandatory") or "true").lower()
            if kind in ("incompatible", "breaks"):
                out.append((dep_owner, "breaks", target, rng))
            elif kind == "required" and mandatory != "false":
                out.append((dep_owner, "requires", target, rng))
        break
    return out


def _jar_mod_versions(zf: zipfile.ZipFile) -> dict:
    """modid -> 版本号（同一 jar 里可能有分包模组）"""
    res = {}
    try:
        names = zf.namelist()
    except Exception:  # noqa: BLE001
        return res
    if "fabric.mod.json" in names:
        try:
            data = json.loads(zf.read("fabric.mod.json").decode("utf-8", "ignore"))
        except Exception:  # noqa: BLE001
            data = None
        if isinstance(data, dict) and data.get("id"):
            res[str(data["id"])] = str(data.get("version") or "")
            # provides：fabric-api 这类「一个 jar 顶多个 modId」的声明，不认就会误报缺前置
            for p in data.get("provides") or []:
                pid = p.get("id") if isinstance(p, dict) else p
                if pid:
                    res.setdefault(str(pid), str(data.get("version") or ""))
    for inner in _nested_jars(zf):
        try:
            res.update(_jar_mod_versions(inner))
        except Exception:  # noqa: BLE001
            continue
    for tname in ("META-INF/neoforge.mods.toml", "META-INF/mods.toml"):
        if tname not in names:
            continue
        try:
            txt = zf.read(tname).decode("utf-8", "ignore")
        except Exception:  # noqa: BLE001
            break
        heads = list(_SEC_HEAD.finditer(txt))
        for i, m in enumerate(heads):
            if m.group(1).strip() != "mods":
                continue
            body = txt[m.end(): heads[i + 1].start() if i + 1 < len(heads) else len(txt)]
            kv = _kv(body)
            if kv.get("modId"):
                res.setdefault(kv["modId"], kv.get("version", ""))
        break
    return res


def check_conflicts(mods_dir) -> list:
    """扫 mods 目录，返回冲突清单。

    每条：{"kind": "breaks"|"version"|"missing", "mod": a, "target": b, "msg": 说明,
           "file": a 所在 jar, "other_file": b 所在 jar}
    只报模组自己声明的硬冲突/版本不符，解析不出来的一律放过。
    """
    d = Path(mods_dir)
    if not d.is_dir():
        return []
    mods, rels = {}, []
    for jar in sorted(d.glob("*.jar")):
        if jar.name.startswith(".mcl_dl_"):
            continue
        try:
            with zipfile.ZipFile(jar) as zf:
                vers = _jar_mod_versions(zf)
                rels.extend([(o, k, t, r, jar.name) for (o, k, t, r) in _relations(zf)])
        except Exception as e:  # noqa: BLE001
            log.debug("冲突自检跳过 %s: %s", jar.name, e)
            continue
        for mid, ver in vers.items():
            mods.setdefault(mid, {"version": ver, "file": jar.name})

    out, seen = [], set()

    def add(kind, a, b, msg, fa, fb):
        key = (kind, a, b) if kind != "version" else (kind, a, b, msg)
        if key in seen:
            return
        seen.add(key)
        out.append({"kind": kind, "mod": a, "target": b, "msg": msg,
                    "file": fa, "other_file": fb})

    for owner, kind, target, rng, fname in rels:
        if target in _SKIP_TARGETS or owner in _SKIP_TARGETS:
            continue
        if kind == "breaks":
            hit = mods.get(target)
            if hit and ver_in_range(hit["version"], rng):
                add("breaks", owner, target,
                    f"{owner} 与 {target}（当前 {hit['version'] or '未知版本'}）不能共存",
                    fname, hit["file"])
        elif kind == "requires":
            hit = mods.get(target)
            if not hit:
                if target not in mods:
                    add("missing", owner, target,
                        f"{owner} 缺少前置 {target}", fname, "")
            elif not ver_in_range(hit["version"], rng):
                add("version", owner, target,
                    f"{owner} 要求 {target} {rng}，当前是 {hit['version'] or '未知版本'}",
                    fname, hit["file"])
    return out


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
