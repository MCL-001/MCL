# -*- coding: utf-8 -*-
"""生成发布用的 update.json（比自己手写可靠：构建号直接读 ui.py，不会写错）。

用法：
    python make_update_json.py                      # 生成到 G:\\MCL启动器\\update.json
    python make_update_json.py --out D:\\发布包      # 生成到指定目录
    python make_update_json.py --body "本次更新：……"  # 自定义更新说明

启动器启动时会读 exe 旁边的 update.json；里面的 build 比本地 MCL_BUILD 大，
就会弹「发现新版本」。所以每次发新包，重新跑一次这个脚本即可。
"""
import argparse
import datetime
import json
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
UI_PY = os.path.join(HERE, "mcl_launcher", "ui.py")
PAGE = "https://github.com/MCL-001/MCL/releases"


def read_version_and_build():
    with open(UI_PY, "r", encoding="utf-8") as f:
        src = f.read()
    ver = re.search(r'^MCL_VERSION\s*=\s*"([^"]+)"', src, re.M)
    build = re.search(r'^MCL_BUILD\s*=\s*"([^"]+)"', src, re.M)
    if not ver or not build:
        raise SystemExit("没在 ui.py 里找到 MCL_VERSION / MCL_BUILD")
    return ver.group(1), build.group(1)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=r"G:\MCL启动器")
    ap.add_argument("--body", default="")
    ap.add_argument("--url", default="")
    ap.add_argument("--prerelease", action="store_true")
    args = ap.parse_args()

    version, build = read_version_and_build()
    # latest 发布一律不出现 Beta 标记：版本串里若残留 Beta/预览后缀，一律剥掉
    version = re.sub(r"[-_ ]?beta.*$", "", version, flags=re.I).strip("-_. ")
    body = args.body.strip()
    if not body:
        path = os.path.join(HERE, "CHANGELOG.txt")
        if os.path.isfile(path):
            with open(path, "r", encoding="utf-8") as f:
                body = f.read().strip()
    data = {
        "version": version,
        "build": int(re.sub(r"\D", "", build) or 0),
        "prerelease": bool(args.prerelease),
        "name": "%s（构建 %s）" % (version, build),
        "body": body,
        "url": args.url or PAGE,
        "page": PAGE,
        "published": datetime.date.today().isoformat(),
    }
    dest = os.path.join(args.out, "update.json")
    os.makedirs(args.out, exist_ok=True)
    with open(dest, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    print("已写入", dest)
    print(json.dumps(data, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()