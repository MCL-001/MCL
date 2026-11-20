# -*- coding: utf-8 -*-
"""检查 GitHub 上的新版本（正式版与预览版都看）。

只用标准库 urllib，方便打包与测试；网络失败一律返回 None，不影响启动。
"""
import json
import re
import urllib.request

REPO = "MCL-001/MCL"
API_RELEASES = "https://api.github.com/repos/%s/releases" % REPO
UA = "MCL-UpdateChecker/1.0 (MineCraftLauncher)"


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


def check_update(current, timeout=12, include_pre=True):
    """有更新时返回信息字典，无更新或网络失败返回 None。"""
    try:
        rel = latest_release(fetch_releases(timeout=timeout), include_pre=include_pre)
    except Exception:  # noqa: BLE001
        return None
    if not rel:
        return None
    tag = str(rel.get("tag_name") or "")
    if not tag:
        return None
    if parse_version(tag) <= parse_version(current):
        return None
    return {
        "tag": tag,
        "name": str(rel.get("name") or tag),
        "body": str(rel.get("body") or "").strip(),
        "prerelease": bool(rel.get("prerelease")),
        "html_url": str(rel.get("html_url") or ""),
        "download_url": download_url_of(rel),
        "published_at": str(rel.get("published_at") or ""),
    }
