# -*- coding: utf-8 -*-
"""检查新版本（MCL 自己发布的分发方式：优先读 update.json，GitHub Release 兜底）。

为什么优先 update.json：GitHub API 在国内经常连不上、仓库也未必有 Release，
所以把「最新版本」写成一个随安装包发布的 json 文件，放在 exe 旁边或 MCL 目录里：

    G:\\MCL启动器\\update.json
    {
      "version": "1.1.0",           # 版本号，可写 1.1.0 或 v1.1.0
      "build": 170,                 # 构建号（MCL_BUILD），比它大才算新版本
      "prerelease": false,          # true 则在弹窗里标「预览版」
      "name": "MCL 1.1.0 正式版",
      "body": "更新说明（支持多行）",
      "url": "https://.../MCL.exe", # 下载地址，也可以是本地路径
      "published": "2026-11-28"
    }

两种情况都能触发：构建号变大（最常见的「我又发了个新包」），
或者构建号相同但版本号变大。全部网络失败只返回 None，绝不影响启动。
"""
import json
import os
import re
import urllib.request

REPO = "MCL-001/MCL"
API_RELEASES = "https://api.github.com/repos/%s/releases" % REPO
UA = "MCL-UpdateChecker/1.1 (MineCraftLauncher)"

MANIFEST_NAMES = ("update.json", "update/update.json", "MCL/update.json")


def parse_version(text):
    """把 v1.0.00.00 / 1.1.0-preview1 归一成 4 段数字元组用于比较。"""
    s = str(text or "").strip().lstrip("vV")
    nums = re.findall(r"\d+", s)
    if not nums:
        return (0, 0, 0, 0)
    nums = [int(x) for x in nums[:4]]
    while len(nums) < 4:
        nums.append(0)
    return tuple(nums)


def build_number(value):
    """构建号统一成整数；取不到就当 0。"""
    try:
        return int(re.sub(r"[^0-9]", "", str(value)) or 0)
    except Exception:  # noqa: BLE001
        return 0


def _http_json(url, timeout=12):
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Accept": "application/vnd.github+json",
    })
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_releases(timeout=12):
    """取最近一批 Release（含 draft/prerelease 字段）。失败抛异常，由调用方兜住。"""
    data = _http_json(API_RELEASES, timeout=timeout)
    if isinstance(data, dict):
        data = [data]
    return data or []


def latest_release(releases, include_pre=True):
    """按发布时间取最新一条；include_pre=False 时只考虑正式版。"""
    usable = []
    for r in releases:
        if not isinstance(r, dict) or r.get("draft"):
            continue
        if not include_pre and r.get("prerelease"):
            continue
        usable.append(r)
    if not usable:
        return None
    usable.sort(key=lambda r: str(r.get("published_at") or r.get("created_at") or ""), reverse=True)
    return usable[0]


def download_url_of(release):
    """优先给 Windows 的 exe/zip 直链，否则回落 Release 页面。"""
    for a in (release.get("assets") or []):
        name = str(a.get("name") or "").lower()
        if name.endswith((".exe", ".zip")) and a.get("browser_download_url"):
            return a["browser_download_url"]
    return release.get("html_url") or ""


def build_of_release(release):
    """从 Release 名字/说明里抠构建号，例如「MCL 1.0.01.00-Beta_version2（构建 233）」→ 233。"""
    if not isinstance(release, dict):
        return 0
    for field in ("name", "body", "tag_name"):
        m = re.search(r"构建\s*[#＃]?\s*(\d+)", str(release.get(field) or ""))
        if m:
            return int(m.group(1))
    return 0


# ---------------------------------------------------------------- 本地 update.json
def manifest_candidates(base_dir, mcl_dir=None):
    """列出可能存放 update.json 的路径（exe 所在目录优先，其次 MCL 目录）。"""
    out = []
    for base in (base_dir, mcl_dir):
        if not base:
            continue
        for name in MANIFEST_NAMES:
            p = os.path.join(str(base), *name.split("/"))
            if p not in out:
                out.append(p)
    return out


def read_manifest(paths):
    """读取第一个能解析的 update.json，返回 (路径, 字典)。"""
    for p in paths or []:
        try:
            if not p or not os.path.isfile(p):
                continue
            with open(p, "r", encoding="utf-8-sig") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return p, data
        except Exception:  # noqa: BLE001
            continue
    return None, None


def info_from_manifest(manifest, current, current_build=None):
    """update.json 比当前版本新就返回信息字典，否则 None。"""
    if not isinstance(manifest, dict):
        return None
    ver = str(manifest.get("version") or manifest.get("tag") or "").strip()
    if not ver:
        return None
    cur_b = build_number(current_build)
    new_b = build_number(manifest.get("build"))
    newer = False
    if new_b and cur_b:
        newer = new_b > cur_b or (new_b == cur_b and parse_version(ver) > parse_version(current))
    elif new_b and not cur_b:
        newer = True
    else:
        newer = parse_version(ver) > parse_version(current)
    if not newer:
        return None
    return {
        "tag": ver,
        "version": ver,
        "build": new_b,
        "name": str(manifest.get("name") or ver),
        "body": str(manifest.get("body") or manifest.get("notes") or "").strip(),
        "prerelease": bool(manifest.get("prerelease")),
        "published_at": str(manifest.get("published") or manifest.get("published_at") or ""),
        "html_url": str(manifest.get("page") or ""),
        "download_url": str(manifest.get("url") or manifest.get("download_url") or ""),
        "source": "local",
    }


def check_update(current, timeout=12, include_pre=True, current_build=None, local_paths=None,
                 manifest_url=""):
    """先看本地 update.json / 自定义清单 URL，再回落到 GitHub Release。

    有更新返回信息字典，否则 None。任何网络问题都不抛出，避免影响启动。
    """
    p, m = read_manifest(local_paths)
    info = info_from_manifest(m, current, current_build)
    if info:
        info["manifest_path"] = p or ""
        return info
    if manifest_url:
        try:
            req = urllib.request.Request(manifest_url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                m2 = json.loads(resp.read().decode("utf-8-sig"))
            info = info_from_manifest(m2, current, current_build)
            if info:
                info["manifest_path"] = manifest_url
                return info
        except Exception:  # noqa: BLE001
            pass
    try:
        rel = latest_release(fetch_releases(timeout=timeout), include_pre=include_pre)
    except Exception:  # noqa: BLE001
        return None
    if not rel:
        return None
    tag = str(rel.get("tag_name") or "")
    if not tag:
        return None
    # tag 里通常只有版本号，构建号藏在 Release 名字里；两个通道都用「构建号优先」判断
    rel_build = build_of_release(rel)
    cur_b = build_number(current_build)
    newer = False
    if rel_build and cur_b:
        newer = rel_build > cur_b or (rel_build == cur_b and parse_version(tag) > parse_version(current))
    else:
        newer = parse_version(tag) > parse_version(current)
    if not newer:
        return None
    return {
        "tag": tag,
        "version": tag,
        "build": rel_build,
        "name": str(rel.get("name") or tag),
        "body": str(rel.get("body") or "").strip(),
        "prerelease": bool(rel.get("prerelease")),
        "html_url": str(rel.get("html_url") or ""),
        "download_url": download_url_of(rel),
        "published_at": str(rel.get("published_at") or ""),
        "source": "github",
    }


def update_key(info):
    """用于「忽略此版本」记录：优先构建号，其次版本号。"""
    if not isinstance(info, dict):
        return ""
    if info.get("build"):
        return "b%s" % info["build"]
    return "v%s" % (info.get("version") or info.get("tag") or "")
