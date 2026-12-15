# -*- coding: utf-8 -*-
"""MCL 启动器自检(无界面)"""
import json
import logging
import time

from . import content, install, java, manifest as mf, net, oscompat, paths

log = logging.getLogger("mcl.selftest")


def _report(out, text):
    out.append(text)
    print(text)


def run() -> int:
    out = []
    t0 = time.time()
    try:
        _report(out, "===== MCL 自检开始 =====")
        # 1. 版本清单
        man = mf.fetch_manifest(force=True)
        _report(out, f"[1] 版本清单: latest={man.get('latest')} 总版本数={len(man.get('versions', []))}")
        from collections import Counter
        c = Counter(mf.classify(v) for v in man.get("versions", []))
        _report(out, f"[1] 分栏统计: 正式版={c.get('release', 0)} 预览版={c.get('snapshot', 0)} 远古版={c.get('old', 0)} 愚人节版={c.get('april', 0)}")

        rel = mf.latest_release(man)
        snap = mf.latest_snapshot(man)
        _report(out, f"[2] 最新正式版={rel.get('id')} 最新测试版={snap.get('id')}")

        # 2. 版本 JSON 解析
        vj = install.get_version_json(rel)
        _report(out, f"[3] {rel.get('id')}: java={install.java_major(vj)} main={vj.get('mainClass')} "
                     f"库数量={len(vj.get('libraries', []))} 有新格式arguments={'arguments' in vj}")

        # 3. 愚人节分类
        apr = [v for v in man.get("versions", []) if mf.classify(v) == "april"][:8]
        _report(out, f"[4] 愚人节版本示例: {[v.get('id') for v in apr]}")

        # 4. 内容搜索(Modrinth)
        hits = content.modrinth_search("sodium", "mod", limit=3)
        _report(out, f"[5] Modrinth 搜索 sodium: {len(hits)} 条 -> {[h.get('title') for h in hits]}")
        sh = content.modrinth_search("iris", "shader", limit=2)
        _report(out, f"[5] Modrinth 搜索 iris(光影): {len(sh)} 条 -> {[h.get('title') for h in sh]}")

        # 5. 版本文件选择
        if hits:
            vinfo = content.modrinth_pick_version(hits[0]["project_id"],
                                                  game_versions=["1.21.8"], loaders=["fabric"])
            _report(out, f"[6] sodium 版本文件: {vinfo['filename']} url_ok={net.http_head_ok(vinfo['url'])}")

        # 6. JDK 下载源(清华镜像)
        zips = java.list_jdk_zips(8)
        _report(out, f"[7] 清华镜像 JDK8 文件: {len(zips)} 个, 最新={java.pick_latest_zip(zips)}")

        # 7. 内存自动分配
        _report(out, f"[8] 自动内存: 8GB总内存->{java.auto_memory_mb(8192)}MB  16GB->{java.auto_memory_mb(16384)}MB  "
                     f"本机总内存={java.total_ram_mb()}MB")

        # 8. 离线 UUID
        from . import config as mcfg
        acc = mcfg.make_offline_account("Steve")
        _report(out, f"[9] 离线账号 Steve uuid={acc['uuid']}")

        # 9. 启动命令构建(不实际运行)
        cmd = install.build_command(vj, acc, oscompat.java_exe("java"), 4096, paths.game_dir() / "natives_test",
                                    extra_jvm="", game_dir=str(paths.game_dir()),
                                    resolution="", ms_client_id="c36a9fb6-4f2a-41ff-90bd-ae7cc92031eb")
        _report(out, f"[10] 启动命令: {len(cmd)} 段, 开头={cmd[:4]} 含--username={'--username' in cmd}")

        # 10. authlib-injector 可达性
        try:
            relj = net.get_json("https://api.github.com/repos/yushijinhun/authlib-injector/releases/latest", timeout=15)
            u = relj["assets"][0]["browser_download_url"]
            _report(out, f"[11] authlib-injector: {relj.get('tag_name')} {relj['assets'][0].get('name')} reachable={net.http_head_ok(u)}")
        except Exception as e:  # noqa: BLE001
            _report(out, f"[11] authlib-injector 检查失败: {e}")

        _report(out, f"===== 自检完成 OK，耗时 {time.time() - t0:.1f}s =====")
    except Exception as e:  # noqa: BLE001
        import traceback
        tb = traceback.format_exc()
        _report(out, f"===== 自检失败 =====\n{e}\n{tb}")
        code = 1
    else:
        code = 0

    # 写入自检日志
    try:
        p = paths.mcl_dir() / "logs" / "selftest.log"
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            f.write("\n".join(out))
    except Exception:  # noqa: BLE001
        pass
    return code
