# -*- coding: utf-8 -*-
"""MCL 启动器入口"""
import argparse
import logging
import os
import sys


def _splash_msg(text: str) -> None:
    """更新单文件打包时的启动画面文字（源码运行 / 没有 splash 时静默跳过）。"""
    try:
        import pyi_splash  # type: ignore
        if pyi_splash.is_alive():
            pyi_splash.update_text(text)
    except Exception:  # noqa: BLE001
        pass


def _splash_close() -> None:
    try:
        import pyi_splash  # type: ignore
        pyi_splash.close()
    except Exception:  # noqa: BLE001
        pass


def _setup_logging():
    from . import paths
    logging.basicConfig(
        filename=str(paths.log_path()),
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        encoding="utf-8",
    )


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="MCL", description="MineCraftLauncher")
    parser.add_argument("--selftest", action="store_true", help="运行自检并退出")
    parser.add_argument("--smoke", action="store_true", help="无头界面冒烟测试并退出")
    parser.add_argument("--iconcheck", action="store_true", help="验证图标解码链路并退出")
    parser.add_argument("--updatecheck", action="store_true", help="查询 GitHub 新版本并打印结果")
    parser.add_argument("--integritycheck", action="store_true", help="运行完整性自检并打印结果")
    parser.add_argument("--root", default=None, help="覆盖应用根目录(测试用)")
    args = parser.parse_args(argv)

    if args.root:
        os.environ["MCL_ROOT"] = os.path.abspath(args.root)

    from . import paths
    paths.ensure_dirs()
    _setup_logging()
    log = logging.getLogger("mcl.main")
    log.info("MCL 启动 args=%s", argv)

    if args.selftest:
        from . import selftest
        return selftest.run()
    if args.smoke:
        return _smoke()
    if args.iconcheck:
        return _iconcheck()
    if args.updatecheck:
        return _updatecheck()
    if args.integritycheck:
        return _integritycheck()
    return run_gui()


def _updatecheck() -> int:
    """打印 GitHub 上比当前版本新的 Release（含预览版），用于诊断更新提示。"""
    from . import update
    from .ui import MCL_VERSION

    print("当前版本:", MCL_VERSION)
    try:
        rels = update.fetch_releases()
    except Exception as e:  # noqa: BLE001
        print("获取 Release 列表失败:", e)
        return 1
    for r in rels:
        print("  tag=%s prerelease=%s draft=%s name=%s"
              % (r.get("tag_name"), r.get("prerelease"), r.get("draft"), r.get("name")))
    info = update.check_update(MCL_VERSION)
    if info:
        print("发现新版本:", info.get("tag"), "预览版" if info.get("prerelease") else "正式版")
        print("下载地址:", info.get("download_url"))
    else:
        print("没有比当前版本更新的 Release")
    return 0


def _iconcheck() -> int:
    """验证打包后的 exe 内能真实解码 Modrinth 图标(WEBP/PNG)"""
    import traceback
    try:
        import tkinter as tk

        from . import content, net, paths, ui

        root = tk.Tk()
        root.withdraw()
        hits = content.modrinth_search("sodium", "mod", limit=3)
        ok = 0
        lines = []
        for h in hits:
            u = h.get("icon_url", "")
            if not u:
                lines.append(f"SKIP {h.get('title')} 无图标")
                ok += 1
                continue
            try:
                raw = net.get_bytes(u, timeout=20,
                                    headers={"User-Agent": "MCL/1.0 (MineCraftLauncher)"})
                img = ui.MCLApp._decode_icon(raw)
                if img is not None:
                    ok += 1
                    lines.append(f"OK {h.get('title')} {img.width()}x{img.height()}")
                else:
                    lines.append(f"FAIL {h.get('title')}")
            except Exception as e:  # noqa: BLE001
                lines.append(f"ERR {h.get('title')}: {e}")
        try:
            root.destroy()
        except Exception:  # noqa: BLE001
            pass
        msg = "\n".join(lines) + f"\nICONCHECK {'OK' if ok == len(hits) else 'FAIL'} ({ok}/{len(hits)})"
        print(msg)
        with open(paths.mcl_dir() / "logs" / "iconcheck.log", "w", encoding="utf-8") as f:
            f.write(msg + "\n")
        return 0 if ok == len(hits) else 1
    except Exception:  # noqa: BLE001
        msg = "ICONCHECK CRASH\n" + traceback.format_exc()
        print(msg)
        try:
            with open(paths.mcl_dir() / "logs" / "iconcheck.log", "w", encoding="utf-8") as f:
                f.write(msg + "\n")
        except Exception:  # noqa: BLE001
            pass
        return 1


def _smoke() -> int:
    import time
    import traceback

    import tkinter as tk

    from . import config, paths, ui

    cfg = config.Config(paths.config_path())
    cfg.set("firstRunDone", True)
    errors = []

    def cb(exc, val, tb):
        errors.append(val)
        traceback.print_exception(exc, val, tb)

    try:
        root = tk.Tk()
        root.withdraw()
        root.report_callback_exception = cb
        app = ui.start_with_splash(root, cfg)
        deadline = time.time() + 8
        while time.time() < deadline:
            root.update()
            time.sleep(0.05)
        try:
            page = app.splash
            items = len(page._head_canvas.find_all())
            photo = bool(getattr(page, "_head_photo", None))
            extra = f" head_items={items} head_photo={photo}"
        except Exception as e:  # noqa: BLE001
            extra = f" head_probe_failed={e!r}"
        root.destroy()
        ok = "OK" if not errors else "ERR:" + repr(errors)
        with open(paths.mcl_dir() / "logs" / "smoke.log", "w", encoding="utf-8") as f:
            f.write(f"SMOKE {ok}{extra}\n")
        return 0 if not errors else 1
    except Exception as e:  # noqa: BLE001
        with open(paths.mcl_dir() / "logs" / "smoke.log", "w", encoding="utf-8") as f:
            f.write("SMOKE CRASH\n" + traceback.format_exc())
        return 2


def _integritycheck() -> int:
    """--integritycheck：手动跑一遍启动自检并打印结果"""
    from . import integrity
    restored, rebuilt, notes = integrity.run()
    print("恢复文件:", restored if restored else "无")
    print("重建仓库:", rebuilt)
    for n in notes:
        print("  " + n)
    print("INTEGRITYCHECK OK")
    return 0


def _acquire_single_instance():
    """单实例互斥锁：Windows 走 msvcrt，POSIX（Linux/macOS）走 fcntl。重复启动时返回 False。"""
    global _LOCK_FILE
    from . import paths
    try:
        p = paths.cache_dir() / "mcl.lock"
        p.parent.mkdir(parents=True, exist_ok=True)
        f = open(str(p), "w")
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.lockf(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            f.close()
            return False
        _LOCK_FILE = f
        return True
    except Exception:  # noqa: BLE001
        return True  # 锁不可用时宽容放行


_LOCK_FILE = None  # noqa: F841


def _apply_app_icon(root):
    """窗口/任务栏图标：优先 exe 旁边的 MCL.ico，再退回 MCL\icons\MCL.ico。

    .ico 只在 Windows 的 tkinter 上受支持；macOS / Linux 跳过，避免启动报错。
    """
    try:
        from . import oscompat
        if not oscompat.IS_WINDOWS:
            return
        import sys
        from pathlib import Path

        from . import paths as _paths
        cands = []
        if getattr(sys, "frozen", False):
            cands.append(Path(sys.executable).with_name("MCL.ico"))
        _mei = getattr(sys, "_MEIPASS", None)
        if _mei:
            cands.append(Path(_mei) / "bundle" / "MCL.ico")
        cands.append(_paths.mcl_dir() / "icons" / "MCL.ico")
        cands.append(Path(__file__).resolve().parent.parent / "MCL.ico")
        for p in cands:
            if p.is_file():
                root.iconbitmap(default=str(p))
                return
    except Exception:  # noqa: BLE001
        pass


def run_gui() -> int:
    import tkinter as tk

    from . import config, paths, ui

    _splash_msg("正在检查启动器状态…")
    if not _acquire_single_instance():
        _splash_close()
        tk.messagebox.showwarning(
            "MCL 已在运行",
            "检测到 MCL 已经在运行。\n请切换到已打开的窗口；若窗口无响应，请先关闭它再重新启动。",
        )
        return 0

    _splash_msg("正在读取配置…")
    cfg = config.Config(paths.config_path())
    _gd = cfg.get("gameDir")
    if _gd:
        try:
            paths.set_game_dir(_gd)
        except Exception:  # noqa: BLE001
            pass
    paths.ensure_dirs()
    root = tk.Tk()
    root.withdraw()

    # 启动进度窗：覆盖「Python 起来 → 主界面出现」这段白屏
    boot = ui.BootSplash(root)
    boot.set(25, "正在准备目录…")

    # 静默自检：源码被改/被删自动恢复，.git 缺失或损坏自动重建，图标缺失自动补齐（失败也不挡启动）
    boot.set(40, "正在自检…")
    try:
        from . import integrity
        integrity.run()
    except Exception:  # noqa: BLE001
        logging.getLogger("mcl.main").exception("启动自检异常，已忽略")
    boot.set(55, "正在加载图标…")
    _apply_app_icon(root)

    def _exc_cb(exc, val, tb):
        import traceback
        import logging
        logging.getLogger("mcl.ui").error(
            "UI 回调异常:\n%s", "".join(traceback.format_exception(exc, val, tb))
        )

    root.report_callback_exception = _exc_cb

    # 进入后先确认界面语言（首次运行弹框选择 14 种语言之一，之后自动读取配置）
    boot.set(62, "正在加载语言…")
    ui.ask_language(root, cfg)

    if not cfg.get("firstRunDone"):
        from . import java

        # 四个 JDK 都已安装 → 不再询问，直接标记完成并进入启动界面
        if all(java.is_installed(v) for v in java.SUPPORTED_JDK):
            cfg.set("firstRunDone", True)
            cfg.save()
            boot.set(85, "正在构建界面…")
            try:
                ui.start_with_splash(root, cfg)
            finally:
                boot.set(100, "就绪")
                boot.close()
                _splash_close()
            root.mainloop()
            return 0

        boot.close()
        do = tk.messagebox.askyesno(
            "MCL · 首次使用",
            "是否下载JDK？\n\n将下载所有 JAVA 版本所需要的 JDK\n（JDK8 / JDK17 / JDK21 / JDK25）到：\nMCL\\JDK\\JDK8~25\n\n选择「是」开始下载安装；选择「否」将直接退出。",
        )
        if not do:
            root.destroy()
            return 0

        from . import java, ui as uimod

        vers = list(java.SUPPORTED_JDK)
        pd = uimod.ProgressDialog(root, "下载全部 JDK", "准备下载 JDK 8/17/21/25…", can_cancel=False)

        def work():
            for i, ver in enumerate(vers):
                if java.is_installed(ver):
                    continue
                pd.set_text(f"({i + 1}/{len(vers)}) 正在下载 JDK{ver} …")
                java.download_jdk(ver, lambda m, d, t: (pd.set_text(m), pd.set(d, t)))
            return True

        q = uimod.run_async(work)

        def on_ok(_):
            cfg.set("firstRunDone", True)
            cfg.save()
            pd.close()
            uimod.start_with_splash(root, cfg)
            _splash_close()

        def on_err(e):
            pd.close()
            tk.messagebox.showerror("JDK 下载失败", str(e), parent=root)
            root.destroy()
            return

        uimod.poll_queue(root, q, on_ok, on_err)
        root.mainloop()
        return 0

    boot.set(85, "正在构建界面…")
    try:
        ui.start_with_splash(root, cfg)
    finally:
        boot.set(100, "就绪")
        boot.close()
        _splash_close()
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
