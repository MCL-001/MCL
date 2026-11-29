# -*- coding: utf-8 -*-
"""MCL 启动器 - 图形界面"""
import json
import logging
import os
import base64
import io
import queue
import re
import shutil
import sys
import threading
import time
import webbrowser
from concurrent.futures import ThreadPoolExecutor
import tkinter as tk
from tkinter import filedialog, font as tkfont, messagebox, scrolledtext, simpledialog, ttk
from urllib.parse import quote as _urllib_quote
from pathlib import Path

from . import auth, config as mclconfig, content, i18n, install, java, launch, manifest as mf, net, paths

ACC_LABEL = {"offline": "离线", "ms": "正版(微软)", "yggdrasil": "LittleSkin/第三方"}
# 版本列表标题里的加载器短名（OptiFine 是模组，加载器页标注为「OptiFine（模组）」，列表里简写）
SHORT_LOADER_LABELS = {"optifine": "OptiFine"}

BG = "#16181d"
PANEL = "#20242c"
PANEL2 = "#262b34"
FG = "#e8eaed"
FG_DIM = "#9aa4b0"
ACCENT = "#3fb950"
ACCENT_DARK = "#2ea043"
WARN = "#e3b341"
ERR = "#f85149"

FONT = "Microsoft YaHei UI"
MCL_VERSION = "1.0.00.00"   # 对外版本号（正式版）
MCL_BUILD = "185"           # 内部构建号，每次打包递增，仅用于部署追踪

VERSION_TABS = [("release", "正式版"), ("snapshot", "预览版"), ("old", "远古版"), ("april", "愚人节版")]
CONTENT_TABS = [("mod", "模组"), ("modpack", "整合包"), ("datapack", "数据包"), ("resourcepack", "资源包"), ("shader", "光影")]
KNOWN_LOADERS = {"fabric", "forge", "neoforge", "liteloader", "quilt"}
TYPE_CN = {"mod": "模组", "modpack": "整合包", "datapack": "数据包",
           "resourcepack": "资源包", "shaderpack": "光影"}
VTYPE_CN = {"release": "正式版", "snapshot": "预览版", "old_beta": "远古版",
            "old_alpha": "远古版", "april": "愚人节版"}


def human_num(n):
    try:
        n = int(n or 0)
    except (TypeError, ValueError):
        return "0"
    if n >= 100000000:
        return f"{n / 100000000:.1f}亿"
    if n >= 10000:
        return f"{n / 10000:.1f}万"
    return str(n)


def gv_sort_key(v):
    """游戏版本号排序键：1.21.8 > 1.20.1 > 1.10.2；数字逐段比较，认不出的排最后"""
    nums = re.findall(r"\d+", str(v))
    return [int(n) for n in nums] or [0]


def gv_span_text(vers, mc_min=None, mc_max=None):
    """把"支持的游戏版本"压成一句话：
    覆盖到最老~最新 → 全版本；一直升到最新 → "最低 ~"；一路降最老 → "~ 最高"；中间一段 → "最低 ~ 最高"。
    """
    _BAD_GV = ("snapshot", "-pre", "-rc", "-alpha", "-beta")
    raw = [str(v).strip() for v in (vers or []) if re.match(r"^\d+\.\d+", str(v).strip())]
    # 快照号（1.21-Snapshot / 26.4-snapshot-10）不参与区间端点，否则会冒出 "1.21-Snapshot ~"
    vs = [v for v in raw if not any(b in v.lower() for b in _BAD_GV)] or raw
    if not vs:
        return "全版本"
    adv = sorted(vs, key=gv_sort_key, reverse=True)
    hi, lo = adv[0], adv[-1]
    if len(adv) == 1:
        return lo
    top = mc_max is not None and gv_sort_key(hi) >= gv_sort_key(mc_max)
    bottom = mc_min is not None and gv_sort_key(lo) <= gv_sort_key(mc_min)
    if top and bottom:
        return "全版本"
    if top:
        return f"{lo} ~"
    if bottom:
        return f"~ {hi}"
    return f"{lo} ~ {hi}"


def human_time(date_str):
    """PCL 风格相对时间：↑5天前 / ↑4小时前 / 刚刚。"""
    import datetime
    s = (date_str or "").strip()
    try:
        if len(s) >= 10:
            dt = datetime.datetime.strptime(s[:10], "%Y-%m-%d")
        else:
            return "未知时间"
    except ValueError:
        return "未知时间"
    now = datetime.datetime.now()
    delta = now - dt
    days = delta.days
    if days <= 0:
        hours = max(0, int(delta.total_seconds() // 3600))
        if hours <= 0:
            return "刚刚"
        return f"{hours}小时前"
    if days < 30:
        return f"{days}天前"
    if days < 365:
        return f"{days // 30}月前"
    return f"{days // 365}年前"


def fmt_mb(mb):
    if mb >= 1024:
        return f"{mb / 1024:.1f} GB"
    return f"{mb} MB"


# ================================================================ 进度对话框
def human_size(n):
    """字节数转可读大小，用于进度条右侧的 已下载/总大小 显示。"""
    try:
        v = float(n)
    except (TypeError, ValueError):
        return "0 B"
    if v < 1024:
        return f"{int(v)} B"
    for unit in ("KB", "MB", "GB"):
        v /= 1024.0
        if v < 1024 or unit == "GB":
            return f"{v:.1f} {unit}"
    return f"{v:.1f} GB"


class ProgressDialog:
    def __init__(self, parent, title="请稍候", message="正在处理…", can_cancel=True,
                 overall=False):
        self.top = tk.Toplevel(parent)
        self.top.title(title)
        self.top.resizable(False, False)
        # 父窗口处于隐藏状态（例如启动页阶段）时不能用 transient，否则本窗口也不显示
        try:
            if parent.winfo_ismapped():
                self.top.transient(parent)
        except tk.TclError:
            pass
        self.top.grab_set()
        self.cancelled = False
        self._cancel_lock = threading.Lock()
        self._indet = False
        frame = ttk.Frame(self.top, padding=16)
        frame.pack(fill="both", expand=True)
        self.msg = tk.StringVar(value=message)
        tk.Label(frame, textvariable=self.msg, wraplength=430, justify="left",
                 font=(FONT, 10), fg=FG, bg=BG).pack(anchor="w")
        self.bar = ttk.Progressbar(frame, length=440, mode="determinate", maximum=100)
        self.bar.pack(pady=(10, 0), fill="x")
        self.pct_var = tk.StringVar(value="")
        tk.Label(frame, textvariable=self.pct_var, font=(FONT, 9), fg=FG_DIM,
                 bg=BG, anchor="e").pack(fill="x")
        self.bar_all = None
        self.overall_var = None
        if overall:
            self.overall_var = tk.StringVar(value="总进度")
            tk.Label(frame, textvariable=self.overall_var, font=(FONT, 9), fg=ACCENT,
                     bg=BG, anchor="w").pack(fill="x", pady=(8, 0))
            self.bar_all = ttk.Progressbar(frame, length=440, mode="determinate", maximum=100)
            self.bar_all.pack(pady=(4, 0), fill="x")
        btn = ttk.Button(frame, text="取消", command=self._cancel)
        if can_cancel:
            btn.pack(pady=(8, 0), anchor="e")
        self._center(parent)
        self._show_front()

    def _show_front(self):
        """强制把进度框提到最前，避免父窗口隐藏时窗口不出现。"""
        try:
            self.top.update_idletasks()
            self.top.deiconify()
            self.top.lift()
            self.top.attributes("-topmost", True)
            self.top.after(400, lambda: self._safe(
                lambda: self.top.attributes("-topmost", False)))
        except tk.TclError:
            pass

    def _center(self, parent):
        self.top.update_idletasks()
        w, h = self.top.winfo_width(), self.top.winfo_height()
        x = parent.winfo_rootx() + (parent.winfo_width() - w) // 2
        y = parent.winfo_rooty() + (parent.winfo_height() - h) // 2
        self.top.geometry(f"+{max(x, 0)}+{max(y, 0)}")

    def _cancel(self):
        with self._cancel_lock:
            self.cancelled = True
        self.top.destroy()

    def is_cancelled(self):
        with self._cancel_lock:
            return self.cancelled

    def set_text(self, text):
        self.top.after(0, lambda: self._safe(lambda: self.msg.set(text)))

    @staticmethod
    def _safe(fn):
        try:
            fn()
        except tk.TclError:
            pass

    def set(self, done, total):
        def _do():
            if total in (None, 0):
                if not self._indet:
                    self.bar.config(mode="indeterminate")
                    self.bar.start(12)
                    self._indet = True
                self.pct_var.set("")
                return
            if self._indet:
                self.bar.stop()
                self._indet = False
            pct = min(100.0, float(done) * 100.0 / float(total))
            self.bar.config(mode="determinate", maximum=100)
            self.bar["value"] = pct
            self.pct_var.set(f"已下载: {human_size(done)} / 共 {human_size(total)}   {pct:.1f}%")
        self.top.after(0, lambda: self._safe(_do))

    def set_overall(self, pct, text=None):
        """批量任务的总进度（例如一次装 4 个 JDK）。"""
        def _do():
            if self.bar_all is None:
                return
            p = min(100.0, max(0.0, float(pct)))
            self.bar_all["value"] = p
            if text is not None:
                self.overall_var.set(f"{text}  {p:.0f}%")
        self.top.after(0, lambda: self._safe(_do))

    def close(self):
        try:
            self.top.destroy()
        except tk.TclError:
            pass


def run_async(fn, on_done=None, on_error=None):
    q = queue.Queue()

    def worker():
        try:
            q.put(("ok", fn()))
        except Exception as e:  # noqa: BLE001
            q.put(("err", e))

    threading.Thread(target=worker, daemon=True).start()
    return q


def poll_queue(widget, q, on_ok, on_err=None):
    def poll():
        try:
            tag, val = q.get_nowait()
        except queue.Empty:
            widget.after(100, poll)
            return
        if tag == "ok":
            on_ok(val)
        else:
            if on_err:
                on_err(val)
            else:
                messagebox.showerror("出错了", str(val), parent=widget)
    widget.after(100, poll)


# ================================================================ 登录对话框
class LoginDialog:
    def __init__(self, parent, cfg, on_login, tab="offline"):
        self.cfg = cfg
        self.on_login = on_login
        self.top = tk.Toplevel(parent)
        self.top.title("账号登录")
        self.top.resizable(False, False)
        self.top.transient(parent)
        self.top.grab_set()
        self.top.configure(bg=BG)
        nb = ttk.Notebook(self.top)
        nb.pack(fill="both", expand=True, padx=10, pady=10)
        self._tab_offline(nb)
        self._tab_ms(nb)
        self._tab_ygg(nb)
        idx = {"offline": 0, "ms": 1, "yggdrasil": 2}.get(tab, 0)
        try:
            nb.select(nb.tabs()[idx])
        except Exception:  # noqa: BLE001
            pass

    def _make_tab(self, nb):
        f = ttk.Frame(nb, padding=12)
        f.pack(fill="both", expand=True)
        return f

    def _tab_offline(self, nb):
        f = self._make_tab(nb)
        nb.add(f, text="离线登录")
        tk.Label(f, text="离线玩家名称：", font=(FONT, 10), fg=FG, bg=PANEL).pack(anchor="w")
        self.offline_name = ttk.Entry(f, width=28, font=(FONT, 10))
        self.offline_name.insert(0, self.cfg.get("account", {}).get("name", "Steve"))
        self.offline_name.pack(anchor="w", pady=(4, 8))
        ttk.Button(f, text="登录离线账号", command=self._do_offline).pack(anchor="w")

    def _tab_ms(self, nb):
        f = self._make_tab(nb)
        nb.add(f, text="正版登录(微软)")
        tk.Label(f, text="使用微软账号(设备码方式)登录，需要拥有 Minecraft。",
                 font=(FONT, 10), fg=FG_DIM, bg=PANEL, wraplength=330, justify="left").pack(anchor="w")
        self.ms_status = tk.StringVar(value="尚未登录")
        tk.Label(f, textvariable=self.ms_status, font=(FONT, 10), fg=WARN, bg=PANEL).pack(anchor="w", pady=(6, 6))
        ttk.Button(f, text="开始微软登录", command=self._do_ms).pack(anchor="w")

    def _tab_ygg(self, nb):
        f = self._make_tab(nb)
        nb.add(f, text="LittleSkin / 第三方登录")
        tk.Label(f, text="服务器地址(默认 LittleSkin)：", font=(FONT, 10), fg=FG, bg=PANEL).pack(anchor="w")
        self.ygg_server = ttk.Entry(f, width=42, font=(FONT, 10))
        self.ygg_server.insert(0, self.cfg.get("authServer", "https://littleskin.cn/api/yggdrasil"))
        self.ygg_server.pack(anchor="w", pady=(4, 6))
        tk.Label(f, text="用户名 / 邮箱：", font=(FONT, 10), fg=FG, bg=PANEL).pack(anchor="w")
        self.ygg_user = ttk.Entry(f, width=42, font=(FONT, 10))
        self.ygg_user.pack(anchor="w", pady=(4, 6))
        tk.Label(f, text="密码：", font=(FONT, 10), fg=FG, bg=PANEL).pack(anchor="w")
        self.ygg_pwd = ttk.Entry(f, width=42, font=(FONT, 10), show="*")
        self.ygg_pwd.pack(anchor="w", pady=(4, 8))
        ttk.Button(f, text="登录第三方账号", command=self._do_ygg).pack(anchor="w")

    def _finish(self, account):
        self.cfg.set("account", account)
        self.cfg.save()
        self.on_login(account)
        try:
            self.top.destroy()
        except tk.TclError:
            pass

    def _do_offline(self):
        try:
            acc = auth.offline_login(self.offline_name.get())
        except auth.AuthError as e:
            messagebox.showerror("无法登录", str(e), parent=self.top)
            return
        self._finish(acc)

    def _do_ygg(self):
        server = self.ygg_server.get().strip()
        user = self.ygg_user.get().strip()
        pwd = self.ygg_pwd.get()
        if not user or not pwd:
            messagebox.showwarning("缺少信息", "请输入用户名和密码", parent=self.top)
            return
        self.cfg.set("authServer", server or self.cfg.get("authServer"))
        self.cfg.save()
        pd = ProgressDialog(self.top, "登录中", f"正在登录 {server or '第三方服务器'}…", can_cancel=False)
        q = run_async(lambda: auth.ygg_authenticate(server, user, pwd),
                      on_done=lambda acc: self._finish(acc),
                      on_error=lambda e: self._login_err(pd, e))
        poll_queue(self.top, q, self._finish, lambda e: self._login_err(pd, e))
        pd.top.protocol("WM_DELETE_WINDOW", lambda: None)

    def _login_err(self, pd, e):
        try:
            pd.close()
        except Exception:  # noqa: BLE001
            pass
        messagebox.showerror("登录失败", str(e), parent=self.top)

    def _do_ms(self):
        client_id = self.cfg.get("msClientId", "c36a9fb6-4f2a-41ff-90bd-ae7cc92031eb")
        pd = ProgressDialog(self.top, "微软登录", "正在获取设备码…", can_cancel=False)
        try:
            dc = auth.ms_device_code(client_id)
        except Exception as e:  # noqa: BLE001
            pd.close()
            messagebox.showerror("无法连接微软", str(e), parent=self.top)
            return
        code = dc.get("user_code", "")
        uri = dc.get("verification_uri", "https://microsoft.com/devicelogin")
        self.ms_status.set(f"请在其他设备打开 {uri}\n输入代码：{code}")
        if code and uri:
            try:
                os.system(f'start "" "https://microsoft.com/devicelogin"')
            except Exception:  # noqa: BLE001
                pass
        pd.close()
        pd = ProgressDialog(self.top, "微软登录", f"请在浏览器中登录并输入代码 {code}\n等待授权中…", can_cancel=True)
        device_code = dc.get("device_code", "")

        def wait():
            tokens = auth.ms_poll_token(client_id, device_code, interval=max(3, int(dc.get("interval", 5))),
                                        timeout=int(dc.get("expires_in", 900)))
            account = auth.ms_complete(tokens.get("access_token", ""))
            account["ms"]["refresh_token"] = tokens.get("refresh_token", "")
            return account

        q = run_async(wait, on_done=lambda acc: self._finish(acc),
                      on_error=lambda e: self._login_err(pd, e))
        poll_queue(self.top, q, self._finish, lambda e: self._login_err(pd, e))


# ================================================================ 启动界面
class SplashScreen:
    """启动界面：顶部标题栏+进入完整界面；左侧草方块+版本+选择版本/启动；右侧登录方式选择器+名字"""

    LOGIN_MODES = [("offline", "离线"), ("ms", "正版(微软)"), ("yggdrasil", "LittleSkin/第三方")]

    def __init__(self, root, app, cfg):
        self.root = root
        self.app = app
        self.cfg = cfg
        self._loader_labels = {}
        self._loader_photos = {}
        i18n.set_lang(cfg.get("language") or i18n.DEFAULT_LANG)
        self.top = tk.Toplevel(root)
        self.top.title(f"MCL {i18n.t('正式版')} {MCL_VERSION} · MineCraftLauncher")
        self.top.resizable(True, True)
        self.top.minsize(860, 480)
        self.top.configure(bg=PANEL)
        self.top.protocol("WM_DELETE_WINDOW", self._quit_all)
        self.vid_var = tk.StringVar(value=i18n.t("加载中…"))
        self.ready_var = tk.StringVar(value=i18n.t("正在加载版本清单…"))
        acc = cfg.get("account", {})
        self.name_var = tk.StringVar(value=acc.get("name", "Steve"))
        self.acc_var = tk.StringVar(value=self._acc_text())
        self.mode_var = tk.StringVar(value=i18n.t(ACC_LABEL.get(acc.get("type", "offline"), "离线")))
        self.name_entry = None
        self._build()
        self._center(1080, 700)
        self.top.lift()
        self._poll_manifest()
        # 挂在 root 上而不是启动页：启动页被销毁（进入主界面）后检查仍会完成并弹提示
        try:
            self.app.root.after(900, self._check_update_async)
        except Exception:  # noqa: BLE001
            self.top.after(900, self._check_update_async)

    # ---------------- 布局（PCL 风格：顶部选项栏含「启动」，中间不放大按钮）
    def _build(self):
        # 顶部标题栏 + 选项栏
        topbar = tk.Frame(self.top, bg=PANEL2, height=52)
        topbar.pack(fill="x")
        topbar.pack_propagate(False)
        tk.Label(topbar, text="MCL", font=("Segoe UI", 20, "bold"), fg=ACCENT, bg=PANEL2).pack(side="left", padx=(16, 6), pady=8)
        tk.Label(topbar, text="MineCraftLauncher", font=(FONT, 11), fg=FG_DIM, bg=PANEL2).pack(side="left", pady=8)
        for text, cmd in (("启动", self.do_launch),
                          ("下载", self._open_download),
                          ("设置", self.open_settings),
                          ("更多", self._about)):
            ttk.Button(topbar, text=text, command=cmd).pack(side="left", padx=(10, 0), pady=8)
        # 主体
        outer = tk.Frame(self.top, bg=PANEL)
        outer.pack(fill="both", expand=True, padx=18, pady=14)
        # 最底一行：版本选择 | 版本设置（靠左）
        bottom = tk.Frame(outer, bg=PANEL)
        bottom.pack(side="bottom", fill="x", pady=(10, 0))
        ttk.Button(bottom, text="版本选择", command=self.pick_version).pack(side="left", padx=(0, 14))
        ttk.Button(bottom, text="版本设置", command=self.open_version_settings).pack(side="left")
        tk.Label(bottom, text="已下载的秒开，未下载自动先下载，日志自动弹出。",
                 font=(FONT, 9), fg=FG_DIM, bg=PANEL).pack(side="right")
        # 大「启动游戏」按钮（靠左），旁边显示当前所选版本
        launch_row = tk.Frame(outer, bg=PANEL)
        launch_row.pack(side="bottom", fill="x", pady=(6, 0))
        ttk.Button(launch_row, text="启动游戏", style="Accent.TButton", width=26,
                   command=self.do_launch).pack(side="left")
        tk.Label(launch_row, textvariable=self.vid_var, font=(FONT, 9), fg=FG_DIM, bg=PANEL).pack(side="left", padx=(14, 0))
        main = tk.Frame(outer, bg=PANEL)
        main.pack(fill="both", expand=True)
        # 左列：账号/登录
        left = tk.Frame(main, bg=PANEL, width=400)
        left.pack(side="left", fill="y", padx=(0, 28))
        left.pack_propagate(False)
        head = tk.Frame(left, bg=PANEL)
        head.pack(anchor="w", pady=(6, 14))
        cv = tk.Canvas(head, width=130, height=96, bg=PANEL, highlightthickness=0)
        cv.pack(side="left")
        self._draw_grass_block(cv, 56, 40, 32, 19)
        acc_col = tk.Frame(head, bg=PANEL)
        acc_col.pack(side="left", padx=(12, 0))
        tk.Label(acc_col, textvariable=self.acc_var, font=(FONT, 13, "bold"),
                 fg=ACCENT, bg=PANEL).pack(anchor="w")
        tk.Label(acc_col, text="当前账号", font=(FONT, 9),
                 fg=FG_DIM, bg=PANEL).pack(anchor="w", pady=(2, 0))
        tk.Label(left, text="登录方式：", font=(FONT, 12, "bold"), fg=FG, bg=PANEL).pack(anchor="w")
        mode_cb = ttk.Combobox(left, textvariable=self.mode_var,
                               values=[lbl for _, lbl in self.LOGIN_MODES],
                               state="readonly", width=24, font=(FONT, 10))
        mode_cb.pack(anchor="w", pady=(4, 10))
        mode_cb.bind("<<ComboboxSelected>>", self._on_mode_change)
        # 随「登录方式」切换而重建的登录区域
        self.login_box = tk.Frame(left, bg=PANEL)
        self.login_box.pack(anchor="w", fill="x")
        self._render_login_box()
        tk.Label(left, text="离线：填名字按回车直接切换；正版：需已拥有 Minecraft；\nLittleSkin：填姓名和密码登录。",
                 font=(FONT, 9), fg=FG_DIM, bg=PANEL, justify="left").pack(anchor="w", pady=(12, 0))
        # 右列：版本号信息（无单独大按钮）
        right = tk.Frame(main, bg=PANEL)
        right.pack(side="left", fill="both", expand=True)
        holder = tk.Frame(right, bg=PANEL)
        holder.pack(expand=True)
        tk.Label(holder, textvariable=self.vid_var, font=("Segoe UI", 30, "bold"),
                 fg=ACCENT, bg=PANEL).pack()
        tk.Label(holder, textvariable=self.ready_var, font=(FONT, 10),
                 fg=FG_DIM, bg=PANEL).pack(pady=(8, 0))
        tk.Label(holder, text="点「启动游戏」即可启动所选版本（已下载的秒开，未下载会自动先下载）",
                 font=(FONT, 9), fg=FG_DIM, bg=PANEL).pack(pady=(10, 0))
        i18n.apply_tree(self.top)
        self._refresh_mode_state()

    def _open_download(self):
        """启动页顶部「下载」：进原版游戏页"""
        self.app.show_page("home")
        self.open_main()

    def _open_mod(self):
        self.app.show_page("loader")
        self.open_main()

    def _about(self):
        messagebox.showinfo("关于 MCL", "MineCraftLauncher（MCL）\n"
                            f"版本: 正式版 {MCL_VERSION} · 构建 {MCL_BUILD}\n\n"
                            "一个轻量的 Minecraft 启动器：\n"
                            "· 版本下载（正式版 / 预览版 / 远古版 / 愚人节版）\n"
                            "· 模组 / 整合包 / 数据包 / 资源包 / 光影下载\n"
                            "· JDK 自动分配、内存自动分配\n"
                            "· 离线 / 正版(微软) / LittleSkin 登录\n\n"
                            "免费发布，欢迎使用！", parent=self.top)

    @staticmethod
    def _draw_grass_block(cv, cx, cy, r, rh):
        # 顶面(草皮)
        cv.create_polygon(cx, cy - 2 * rh, cx + r, cy - rh, cx, cy, cx - r, cy - rh,
                          fill="#58b04e", outline="#2c6e2f", width=2)
        # 左面(泥土)
        cv.create_polygon(cx - r, cy - rh, cx, cy, cx, cy + 2 * rh, cx - r, cy + rh,
                          fill="#7d4f2a", outline="#513116", width=2)
        # 右面(泥土)
        cv.create_polygon(cx, cy, cx + r, cy - rh, cx + r, cy + rh, cx, cy + 2 * rh,
                          fill="#95622f", outline="#513116", width=2)
        # 草皮垂边(两侧面上沿)
        cv.create_polygon(cx - r, cy - rh, cx, cy, cx, cy - rh + 14, cx - r, cy - rh + 14,
                          fill="#3d8f38", outline="")
        cv.create_polygon(cx, cy, cx + r, cy - rh, cx + r, cy - rh + 14, cx, cy - rh + 14,
                          fill="#4aa042", outline="")
        # 顶面草纹点
        for dx, dy in [(-34, -20), (22, -18), (-8, -14), (40, -6), (-40, -2), (12, -4), (-20, -26), (32, -26)]:
            cv.create_rectangle(cx + dx - 3, cy + dy - 3, cx + dx + 3, cy + dy + 3, fill="#3d8f38", outline="")
        cv.create_rectangle(cx - 26, cy - 18, cx - 20, cy - 12, fill="#6fc75f", outline="")
        cv.create_rectangle(cx + 14, cy - 8, cx + 20, cy - 2, fill="#6fc75f", outline="")
        # 侧面泥土纹理点
        dirt = [(-52, 8, "#5c3a1c"), (44, 2, "#5c3a1c"), (-30, 14, "#a5763f"), (26, 22, "#a5763f"),
                (-14, 30, "#5c3a1c"), (-48, 28, "#a5763f"), (8, 38, "#5c3a1c"), (36, 40, "#a5763f"),
                (-20, 46, "#a5763f"), (-42, 48, "#5c3a1c"), (16, 54, "#a5763f"), (-34, 60, "#5c3a1c")]
        for dx, dy, color in dirt:
            cv.create_rectangle(cx + dx - 3, cy + dy - 3, cx + dx + 3, cy + dy + 3, fill=color, outline="")
        # 分界线
        cv.create_line(cx, cy, cx, cy + 2 * rh, fill="#513116", width=2)
        cv.create_line(cx - r, cy - rh, cx, cy, fill="#513116", width=2)
        cv.create_line(cx, cy, cx + r, cy - rh, fill="#513116", width=2)

    # ---------------- 行为
    def _acc_text(self):
        acc = self.cfg.get("account", {})
        label = ACC_LABEL.get(acc.get("type", "offline"), "离线")
        return f"{label} · {acc.get('name', 'Steve')}"

    def _mode_key(self):
        for key, label in self.LOGIN_MODES:
            if label == self.mode_var.get():
                return key
        return "offline"

    def _refresh_mode_state(self):
        key = self._mode_key()
        acc = self.cfg.get("account", {})
        if key == "offline":
            if acc.get("type") == "offline":
                self.name_var.set(acc.get("name", "Steve"))
        elif acc.get("type") == key:
            self.name_var.set(acc.get("name", "Steve"))
        else:
            self.name_var.set("尚未登录")
        self._render_login_box()

    def _on_mode_change(self, _e=None):
        self._refresh_mode_state()
        self.acc_var.set(self._acc_text())

    # ---------------- 登录区域：按登录方式重建
    def _render_login_box(self):
        box = self.login_box
        for w in box.winfo_children():
            w.destroy()
        self.name_entry = None
        self.ygg_server_entry = None
        self.ygg_user_entry = None
        self.ygg_pwd_entry = None
        acc = self.cfg.get("account", {})
        key = self._mode_key()

        if key == "offline":
            tk.Label(box, text="名字：", font=(FONT, 11), fg=FG, bg=PANEL).pack(anchor="w")
            self.name_entry = ttk.Entry(box, textvariable=self.name_var, width=28, font=(FONT, 11))
            self.name_entry.pack(anchor="w", pady=(2, 2))
            self.name_entry.bind("<Return>", self._on_name_enter)
            tk.Label(box, text="输入新名字后按回车，直接切换为该离线账号",
                     font=(FONT, 9), fg=FG_DIM, bg=PANEL).pack(anchor="w", pady=(0, 6))
            ttk.Button(box, text="切换离线账号", command=self._on_name_enter).pack(anchor="w")

        elif key == "ms":
            if acc.get("type") == "ms":
                tk.Label(box, text=f"已登录：{acc.get('name', '')}", font=(FONT, 10),
                         fg=FG, bg=PANEL).pack(anchor="w", pady=(0, 6))
            else:
                tk.Label(box, text="尚未登录微软账号", font=(FONT, 10),
                         fg=WARN, bg=PANEL).pack(anchor="w", pady=(0, 6))
            row = tk.Frame(box, bg=PANEL)
            row.pack(anchor="w")
            ttk.Button(row, text="购买游戏", command=self._open_store).pack(side="left")
            ttk.Button(row, text="登录", command=self._do_ms_login).pack(side="left", padx=(10, 0))

        else:
            tk.Label(box, text="网站：", font=(FONT, 10), fg=FG, bg=PANEL).pack(anchor="w")
            self.ygg_server_entry = ttk.Entry(box, width=28, font=(FONT, 10))
            self.ygg_server_entry.insert(0, self.cfg.get("authServer") or "https://littleskin.cn")
            self.ygg_server_entry.pack(anchor="w", pady=(2, 6))
            tk.Label(box, text="姓名：", font=(FONT, 10), fg=FG, bg=PANEL).pack(anchor="w")
            self.ygg_user_entry = ttk.Entry(box, width=28, font=(FONT, 10))
            self.ygg_user_entry.pack(anchor="w", pady=(2, 6))
            tk.Label(box, text="密码：", font=(FONT, 10), fg=FG, bg=PANEL).pack(anchor="w")
            self.ygg_pwd_entry = ttk.Entry(box, width=28, font=(FONT, 10), show="*")
            self.ygg_pwd_entry.pack(anchor="w", pady=(2, 6))
            ttk.Button(box, text="登录", command=self._do_ygg_login).pack(anchor="w")
            if acc.get("type") == "yggdrasil":
                tk.Label(box, text=f"已登录：{acc.get('name', '')}", font=(FONT, 9),
                         fg=FG_DIM, bg=PANEL).pack(anchor="w", pady=(6, 0))

    def _on_name_enter(self, _e=None):
        """离线：输入名字回车即切换账号。"""
        name = (self.name_var.get() or "").strip()
        if not name or name == "尚未登录":
            messagebox.showwarning("名字不能为空", "请输入离线玩家名称。", parent=self.top)
            if self.name_entry:
                self.name_entry.focus_set()
            return "break"
        self._apply_offline()
        try:
            self.app.set_status(f"已切换到离线账号 {name}")
        except Exception:  # noqa: BLE001
            pass
        try:
            self.top.focus_set()
        except tk.TclError:
            pass
        return "break"

    def _open_store(self):
        webbrowser.open("https://www.minecraft.net/zh-hans/store/minecraft-java-bedrock-edition-pc")

    def _apply_account(self, acc):
        self.cfg.set("account", acc)
        self.cfg.save()
        self.mode_var.set(ACC_LABEL.get(acc.get("type", "offline"), "离线"))
        self.name_var.set(acc.get("name", "Steve"))
        self.acc_var.set(self._acc_text())
        self._refresh_mode_state()
        try:
            self.app.update_account_bar()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.app.set_status(f"已登录：{acc.get('name', '')}")
        except Exception:  # noqa: BLE001
            pass

    def _login_failed(self, pd, e):
        try:
            pd.close()
        except Exception:  # noqa: BLE001
            pass
        messagebox.showerror("登录失败", str(e), parent=self.top)

    def _do_ms_login(self):
        """启动页直接发起微软设备码登录。"""
        client_id = self.cfg.get("msClientId", "c36a9fb6-4f2a-41ff-90bd-ae7cc92031eb")
        try:
            dc = auth.ms_device_code(client_id)
        except Exception as e:  # noqa: BLE001
            messagebox.showerror("无法连接微软", str(e), parent=self.top)
            return
        code = dc.get("user_code", "")
        try:
            webbrowser.open("https://microsoft.com/devicelogin")
        except Exception:  # noqa: BLE001
            pass
        pd = ProgressDialog(self.top, "微软登录",
                            f"浏览器已打开，请输入代码\n{code}\n等待授权中…", can_cancel=True)
        device_code = dc.get("device_code", "")

        def work():
            tokens = auth.ms_poll_token(client_id, device_code,
                                        interval=max(3, int(dc.get("interval", 5))),
                                        timeout=int(dc.get("expires_in", 900)))
            account = auth.ms_complete(tokens.get("access_token", ""))
            account["ms"]["refresh_token"] = tokens.get("refresh_token", "")
            return account

        q = run_async(work)
        poll_queue(self.top, q, self._apply_account, lambda e: self._login_failed(pd, e))
        pd.top.protocol("WM_DELETE_WINDOW", lambda: None)

    def _do_ygg_login(self):
        server = (self.ygg_server_entry.get() if self.ygg_server_entry else "").strip()
        user = (self.ygg_user_entry.get() if self.ygg_user_entry else "").strip()
        pwd = self.ygg_pwd_entry.get() if self.ygg_pwd_entry else ""
        if not user or not pwd:
            messagebox.showwarning("缺少信息", "请填写 LittleSkin 的姓名和密码。", parent=self.top)
            return
        self.cfg.set("authServer", server or "https://littleskin.cn")
        self.cfg.save()
        pd = ProgressDialog(self.top, "登录中", f"正在登录 {server or 'LittleSkin'}…", can_cancel=False)
        q = run_async(lambda: auth.ygg_authenticate(server, user, pwd))
        poll_queue(self.top, q, self._apply_account, lambda e: self._login_failed(pd, e))
        pd.top.protocol("WM_DELETE_WINDOW", lambda: None)

    def _apply_offline(self):
        name = (self.name_var.get() or "Steve").strip() or "Steve"
        acc = {"type": "offline", "name": name, "uuid": mclconfig.offline_uuid(name), "token": "0"}
        self.cfg.set("account", acc)
        self.cfg.save()
        self.acc_var.set(self._acc_text())
        self.app.update_account_bar()

    def _open_login(self):
        key = self._mode_key()
        LoginDialog(self.top, self.cfg, on_login=lambda acc: self._on_login(acc), tab=key)

    def _on_login(self, acc):
        self.mode_var.set(ACC_LABEL.get(acc.get("type", "offline"), "离线"))
        self.name_var.set(acc.get("name", "Steve"))
        self.acc_var.set(self._acc_text())
        self._refresh_mode_state()

    def _downloaded_versions(self):
        """从 .minecraft\\versions\\ 读取已下载的版本文件夹(按清单顺序，新的在前)。"""
        try:
            dirs = [p.name for p in paths.versions_dir().iterdir() if p.is_dir()]
        except OSError:
            dirs = []
        if not dirs:
            return []
        order = {}
        for tab in ("release", "snapshot", "old"):
            for v in mf.versions_by_tab(self.app.manifest, tab):
                order[v.get("id", "")] = order.get(v.get("id", ""), 0) + 1
        ranked = sorted(dirs, key=lambda n: (-order.get(n, 0), n))
        return ranked

    def _update_manifest_paths(self):
        """update.json 的可能位置：exe 旁（用户自己放的分发文件）与 MCL 目录。"""
        from . import update
        base = None
        try:
            import sys
            base = os.path.dirname(os.path.abspath(sys.argv[0] if getattr(sys, "frozen", False) else __file__))
        except Exception:  # noqa: BLE001
            base = None
        try:
            return update.manifest_candidates(base, str(paths.mcl_dir()))
        except Exception:  # noqa: BLE001
            return []

    def _check_update_async(self):
        """启动后异步检查新版本（update.json 优先，GitHub 兜底），有新版本就弹提示框。"""
        if not self.cfg.get("updateCheck", True):
            return
        try:
            host = self.app.root
        except Exception:  # noqa: BLE001
            host = self.top
        local_paths = self._update_manifest_paths()
        ignored = str(self.cfg.get("ignoredUpdate") or "")
        murl = str(self.cfg.get("updateUrl") or "").strip()

        def work():
            from . import update
            return update.check_update(MCL_VERSION, current_build=MCL_BUILD,
                                       local_paths=local_paths, manifest_url=murl)

        q = run_async(work)

        def poll():
            try:
                tag, val = q.get_nowait()
            except queue.Empty:
                try:
                    host.after(250, poll)
                except tk.TclError:
                    return
                return
            if tag == "ok" and val:
                from . import update
                if ignored and update.update_key(val) == ignored:
                    return  # 这个版本玩家已经点过「忽略」
                try:
                    # 引用挂到 app 上，避免被回收导致窗口关闭
                    self.app.update_dialog = UpdateDialog(
                        host, val, current=MCL_VERSION, on_ignore=self._ignore_update)
                except tk.TclError:
                    pass

        try:
            host.after(200, poll)
        except tk.TclError:
            pass

    def _ignore_update(self, info):
        """记住被忽略的版本，下次启动不再为它弹窗。"""
        from . import update
        try:
            self.cfg.set("ignoredUpdate", update.update_key(info))
            self.cfg.save()
        except Exception:  # noqa: BLE001
            pass


    def _remember_version(self, vid):
        """记住玩家最后选择的版本，下次开启动器自动选中它"""
        vid = str(vid or "").strip()
        if not vid or vid in ("加载中…", "暂无已下载版本"):
            return
        try:
            self.cfg.set("lastVersion", vid)
            self.cfg.save()
        except Exception:  # noqa: BLE001
            pass

    def _poll_manifest(self):
        if self.app.manifest_ready:
            dl = self._downloaded_versions()
            if dl:
                cur = self.vid_var.get()
                if cur in ("加载中…", "", "暂无已下载版本") or cur not in dl:
                    last = ""
                    try:
                        last = str(self.cfg.get("lastVersion") or "").strip()
                    except Exception:  # noqa: BLE001
                        last = ""
                    self.vid_var.set(last if last in dl else dl[0])
                self.ready_var.set(f"已检测到 {len(dl)} 个已下载版本")
            else:
                self.vid_var.set("暂无已下载版本")
                self.ready_var.set("去完整界面的版本分栏下载一个吧")
            return
        self.top.after(300, self._poll_manifest)

    def pick_version(self):
        """版本选择窗口（PCL2 风格：左侧文件夹列表，右侧版本分组列表）"""
        dlg = tk.Toplevel(self.top)
        dlg.title("版本选择")
        dlg.geometry("960x690")
        dlg.minsize(820, 560)
        dlg.configure(bg=BG)
        dlg.transient(self.top)
        dlg.update_idletasks()
        try:
            sw, sh = dlg.winfo_screenwidth(), dlg.winfo_screenheight()
            w, h = 960, 690
            dlg.geometry(f"{w}x{h}+{max(0, (sw - w) // 2)}+{max(0, (sh - h) // 3)}")
        except Exception:  # noqa: BLE001
            pass
        dlg.lift()
        dlg.focus_force()
        self._pick_dlg = dlg
        cur = self.vid_var.get()
        self._pick_selected = tk.StringVar(value=cur if cur not in ("加载中…", "暂无已下载版本") else "")

        left = tk.Frame(dlg, bg=PANEL, width=232)
        left.pack(side="left", fill="y", padx=(14, 8), pady=14)
        left.pack_propagate(False)
        tk.Label(left, text="文件夹列表", font=(FONT, 11, "bold"), fg=ACCENT, bg=PANEL).pack(anchor="w", padx=12, pady=(10, 6))
        tk.Label(left, text="当前文件夹", font=(FONT, 9), fg=FG_DIM, bg=PANEL).pack(anchor="w", padx=12)
        tk.Label(left, text=str(paths.game_dir()) + "\\", font=(FONT, 9), fg=FG, bg=PANEL, wraplength=200, justify="left").pack(anchor="w", padx=12)
        tk.Label(left, text="添加或导入", font=(FONT, 9), fg=FG_DIM, bg=PANEL).pack(anchor="w", padx=12, pady=(16, 4))
        ttk.Button(left, text="添加已有文件夹", command=self._import_version_folder).pack(fill="x", padx=12, pady=3)
        ttk.Button(left, text="导入整合包", command=self._import_modpack).pack(fill="x", padx=12, pady=3)
        tk.Label(left, text="提示：选择其他启动器目录下的\n版本文件夹（含 xxx.json）导入。",
                 font=(FONT, 8), fg=FG_DIM, bg=PANEL, justify="left").pack(anchor="w", padx=12, pady=(14, 0))

        right = tk.Frame(dlg, bg=PANEL)
        right.pack(side="left", fill="both", expand=True, padx=(0, 14), pady=14)
        tk.Label(right, text="从已下载的版本中选择（.minecraft\\versions\\）：",
                 font=(FONT, 9), fg=FG_DIM, bg=PANEL).pack(anchor="w", padx=4, pady=(0, 6))

        self._pick_canvas = tk.Canvas(right, bg=PANEL, highlightthickness=0)
        sb = ttk.Scrollbar(right, orient="vertical", command=self._pick_canvas.yview)
        inner = tk.Frame(self._pick_canvas, bg=PANEL)
        inner.bind("<Configure>", lambda e: self._pick_canvas.configure(scrollregion=self._pick_canvas.bbox("all")))
        win = self._pick_canvas.create_window((0, 0), window=inner, anchor="nw")
        self._pick_canvas.configure(yscrollcommand=sb.set)
        # 让内容跟着画布宽度走，否则窄的 inner 会把右侧「收藏/删除/设置」顶出可视区被裁掉
        self._pick_canvas.bind("<Configure>",
                               lambda e: self._pick_canvas.itemconfigure(win, width=e.width))
        self._pick_canvas.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self._pick_inner = inner

        bottom = tk.Frame(dlg, bg=BG)
        bottom.pack(side="bottom", fill="x", padx=14, pady=(0, 12))
        tk.Label(bottom, textvariable=self._pick_selected, font=(FONT, 10), fg=FG, bg=BG).pack(side="left", padx=(6, 14))
        tk.Button(bottom, text="确定", font=(FONT, 10), bg=ACCENT_DARK, fg="#ffffff",
                  activebackground=ACCENT, activeforeground="#ffffff", relief="flat",
                  padx=20, pady=4, command=lambda: self._pick_ok(dlg)).pack(side="right")

        self._render_version_rows()
        dlg.after(60, lambda: self._pick_canvas.yview_moveto(0))

    # ---- 版本选择窗口内部
    def _loader_icon_photo(self, key, size=26):
        photos = getattr(self, "_loader_photos", None)
        if photos is None:
            photos = {}
            self._loader_photos = photos
        if key in photos:
            return photos[key]
        b64 = content.LOADER_ICONS.get(key)
        if not b64:
            return None
        try:
            from PIL import Image, ImageTk
            img = Image.open(io.BytesIO(base64.b64decode(b64))).resize((size, size), Image.LANCZOS)
            ph = ImageTk.PhotoImage(img)
            photos[key] = ph
            return ph
        except Exception:  # noqa: BLE001
            return None

    def _render_version_rows(self):
        for w in self._pick_inner.winfo_children():
            w.destroy()
        dl = self._downloaded_versions()
        favs = []
        rest = []
        for vid in dl:
            vs = load_version_settings(vid)
            (favs if vs.get("favorite") else rest).append(vid)
        groups = [("收藏夹", favs), ("已安装版本", rest)]
        any_ = False
        for label, items in groups:
            if not items:
                continue
            any_ = True
            tk.Label(self._pick_inner, text=label + f" ({len(items)})", font=(FONT, 10, "bold"),
                     fg=ACCENT, bg=PANEL).pack(anchor="w", padx=4, pady=(10, 2))
            for vid in items:
                self._render_pick_row(vid)
        if not any_:
            tk.Label(self._pick_inner, text="还没有下载任何版本。\n可在「下载」页下载版本后，再回来选择。",
                     font=(FONT, 10), fg=FG_DIM, bg=PANEL).pack(anchor="w", padx=4, pady=18)

    def _render_pick_row(self, vid):
        vj = None
        p = paths.versions_dir() / vid / f"{vid}.json"
        try:
            with open(p, "r", encoding="utf-8") as f:
                vj = json.load(f)
        except Exception:  # noqa: BLE001
            pass
        # 整合包版本/指针版本的 json 里没有库，要合并继承链才能看出它其实是 Forge 版本
        if vj and vj.get("inheritsFrom"):
            try:
                vj = install.resolve_inherited(vj)
            except Exception:  # noqa: BLE001
                pass
        loader = ""
        loader_key = ""
        if vj:
            joined = " ".join(str(l.get("name", "")) for l in vj.get("libraries", [])).lower()
            for key, label in (("fabric", "Fabric"), ("neoforge", "NeoForge"), ("forge", "Forge"),
                               ("liteloader", "LiteLoader"), ("quilt", "Quilt")):
                if key in joined:
                    loader = label
                    loader_key = key
                    break
        t = content.effective_type(vj, vid)
        tlabel = {"release": "正式版", "snapshot": "预览版", "old_beta": "远古版(beta)",
                  "old_alpha": "远古版(alpha)", "april": "愚人节版"}.get(t, str(t))
        sub = tlabel + (f", {loader}" if loader else "") if tlabel else (loader or "原版")

        title = vid
        parsed = content.parse_loader_vid(vid)
        if parsed:
            mc2, lkey, lver = parsed
            label = SHORT_LOADER_LABELS.get(lkey) or self._loader_labels.get(lkey, lkey.capitalize())
            title = f"{mc2}-{label}_{lver}" if lver else f"{mc2}-{label}"

        row = tk.Frame(self._pick_inner, bg=PANEL2 if self._pick_selected.get() == vid else PANEL)
        row.pack(fill="x", padx=2, pady=2)
        # 加载器版本用加载器图标；整合包版本名不规范时按继承链里的加载器给图标；
        # 原版才按版本类型给方块图标（草方块/金块/原石/脉冲命令方块）
        icon_key = parsed[1] if parsed else (loader_key or content.TYPE_ICONS.get(t, "vanilla"))
        ph = self._loader_icon_photo(icon_key)
        if ph is not None:
            il = tk.Label(row, image=ph, bg=row.cget("bg"))
            il.pack(side="left", padx=(8, 0), pady=4)
            il.bind("<Button-1>", lambda e, v=vid: self._pick_choose(v))
        # 右侧按钮先 pack（side="right"），先占住自己的宽度；文字区再吃掉剩下的空间。
        # 否则长版本名会把文字区撑到超出窗口，★/删除/设置 被竖向滚动条裁掉。
        btnrow = tk.Frame(row, bg=row.cget("bg"))
        btnrow.pack(side="right", padx=6, pady=2)
        fav = "★" if load_version_settings(vid).get("favorite") else "☆"
        tk.Button(btnrow, text=fav, font=(FONT, 10), width=2, bg=row.cget("bg"), fg=WARN, relief="flat",
                  command=lambda v=vid: self._pick_toggle_fav(v)).pack(side="left", padx=1)
        tk.Button(btnrow, text="删除", font=(FONT, 9), width=4, bg=row.cget("bg"), fg=FG_DIM, relief="flat",
                  command=lambda v=vid: self._pick_delete(v)).pack(side="left", padx=1)
        tk.Button(btnrow, text="设置", font=(FONT, 9), width=4, bg=row.cget("bg"), fg=FG_DIM, relief="flat",
                  command=lambda v=vid: self._pick_settings(v)).pack(side="left", padx=1)
        text = tk.Frame(row, bg=row.cget("bg"))
        text.pack(side="left", fill="both", expand=True, padx=8, pady=4)
        tlab = tk.Label(text, text=title, font=(FONT, 10, "bold"), fg=FG, bg=row.cget("bg"), anchor="w")
        tlab.pack(fill="x")
        tk.Label(text, text=sub, font=(FONT, 8), fg=FG_DIM, bg=row.cget("bg"), anchor="w").pack(fill="x")

        def _fit(e, lab=tlab, full=title):
            """按可用宽度把标题裁成「…」，保证右侧按钮始终完整可见。"""
            try:
                f = tkfont.Font(font=(FONT, 10, "bold"))
                avail = max(40, e.width - 4)
                if f.measure(full) <= avail:
                    lab.configure(text=full)
                    return
                s = full
                while s and f.measure(s + "…") > avail:
                    s = s[:-1]
                lab.configure(text=s + "…")
            except Exception:  # noqa: BLE001
                pass

        text.bind("<Configure>", _fit)
        for w in (row, text, tlab):
            w.bind("<Button-1>", lambda e, v=vid: self._pick_choose(v))
        for c in row.winfo_children():
            try:
                c.bind("<Button-1>", lambda e, v=vid: self._pick_choose(v))
            except Exception:  # noqa: BLE001
                pass

    def _pick_select(self, vid):
        self._pick_selected.set(vid)
        self._render_version_rows()

    def _pick_choose(self, vid):
        """点击版本行任意位置：选中并关闭窗口（等同点确定）。"""
        self._pick_selected.set(vid)
        dlg = getattr(self, "_pick_dlg", None)
        if dlg is not None and dlg.winfo_exists():
            self._pick_ok(dlg)

    def _pick_ok(self, dlg):
        v = self._pick_selected.get()
        if not v:
            messagebox.showinfo("提示", "请先选择一个版本。", parent=dlg)
            return
        self.vid_var.set(v)
        self._remember_version(v)
        dlg.destroy()

    def _pick_toggle_fav(self, vid):
        p = paths.mcl_dir() / "cache" / "version_settings.json"
        try:
            with open(p, "r", encoding="utf-8") as f:
                d = json.load(f)
        except Exception:  # noqa: BLE001
            d = {}
        if not isinstance(d, dict):
            d = {}
        vs = d.get(vid, {})
        vs["favorite"] = not vs.get("favorite")
        d[vid] = vs
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
        self._render_version_rows()

    def _pick_delete(self, vid):
        if not messagebox.askyesno("删除版本", f"确定删除版本 {vid}？\n将移除 versions\\{vid} 整个文件夹，此操作不可恢复。",
                                    parent=self._pick_dlg):
            return
        try:
            shutil.rmtree(str(paths.versions_dir() / vid), ignore_errors=True)
        except Exception as e:  # noqa: BLE001
            messagebox.showerror("错误", f"删除失败：{e}", parent=self._pick_dlg)
            return
        self._render_version_rows()
        self._poll_manifest()

    def _pick_settings(self, vid):
        try:
            VersionSettings(self._pick_dlg, self.app, vid, splash=self)
        except Exception:  # noqa: BLE001
            pass

    def _import_version_folder(self):
        d = filedialog.askdirectory(parent=self._pick_dlg, title="选择要导入的版本文件夹（含 xxx.json 与 xxx.jar）")
        if not d:
            return
        name = os.path.basename(d)
        if not os.path.isfile(os.path.join(d, name + ".json")):
            messagebox.showerror("错误", f"所选文件夹不是有效的版本文件夹（缺少 {name}.json）。", parent=self._pick_dlg)
            return
        dest = paths.versions_dir() / name
        if dest.exists():
            if not messagebox.askyesno("覆盖确认", f"已存在同名版本 {name}，是否覆盖？", parent=self._pick_dlg):
                return
            shutil.rmtree(str(dest), ignore_errors=True)
        try:
            shutil.copytree(d, str(dest))
        except OSError as e:
            messagebox.showerror("错误", f"导入失败：{e}", parent=self._pick_dlg)
            return
        self._render_version_rows()
        self._poll_manifest()
        messagebox.showinfo("完成", f"已导入版本：{name}", parent=self._pick_dlg)

    def _import_modpack(self):
        self.app.install_modpack_file()

    def do_launch(self):
        vid = self.vid_var.get()
        if vid in ("加载中…", "", "暂无已下载版本"):
            messagebox.showinfo("提示", "还没有已下载的版本。\n请点右上角「进入完整界面 →」，在版本分栏下载一个版本。", parent=self.top)
            return
        key = self._mode_key()
        acc = self.cfg.get("account", {})
        if key == "offline":
            if (not acc) or acc.get("type") != "offline" or self.name_var.get().strip() != acc.get("name"):
                self._apply_offline()
        else:
            if acc.get("type") != key:
                messagebox.showinfo("提示", f"请先在登录区域完成「{self.mode_var.get()}」登录（点「登录」）。", parent=self.top)
                return
        self.app.launch_version(vid)

    def _center(self, w, h):
        self.top.geometry(f"{w}x{h}")
        self.top.update_idletasks()
        x = max(0, (self.top.winfo_screenwidth() - w) // 2)
        y = max(0, (self.top.winfo_screenheight() - h) // 2)
        self.top.geometry(f"+{x}+{y}")

    def _quit_all(self):
        """关闭启动页 = 退出整个程序（不再回到完整界面）"""
        try:
            self._remember_version(self.vid_var.get())
        except Exception:  # noqa: BLE001
            pass
        try:
            self.app.root.destroy()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.top.destroy()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.app.root.quit()
        except Exception:  # noqa: BLE001
            pass

    def open_main(self):
        zoomed = False
        try:
            zoomed = self.top.state() == "zoomed"
        except Exception:  # noqa: BLE001
            pass
        try:
            self.top.destroy()
        except Exception:  # noqa: BLE001
            pass
        self.root.deiconify()
        if zoomed:
            try:
                self.root.state("zoomed")
            except Exception:  # noqa: BLE001
                pass
        self.root.lift()
        self.root.focus_force()
        self.app.update_account_bar()
        self.app.update_java_bar()
        self.app.update_memory_label()

    def open_settings(self):
        self.app.show_page("settings")
        self.open_main()

    def open_version_settings(self):
        vid = self.vid_var.get()
        if vid in ("加载中…", "", "暂无已下载版本"):
            messagebox.showinfo("提示", "请先下载并选择一个版本，再打开版本设置。", parent=self.top)
            return
        VersionSettings(self.top, self.app, vid, splash=self)


def _system_lang():
    """猜测系统语言，失败时回落简体中文。"""
    try:
        import locale
        code = locale.getdefaultlocale()[0] or ""
    except Exception:  # noqa: BLE001
        code = ""
    return i18n.normalize(code)


class LanguageDialog:
    """进入后选择界面语言：14 种语言，首次使用弹一次。"""

    def __init__(self, parent, guess=None, force=False):
        self.result = None
        self.guess = i18n.normalize(guess or _system_lang())
        self.force = force
        self.top = tk.Toplevel(parent)
        self.top.title("选择语言  Select language")
        self.top.configure(bg=BG)
        self.top.resizable(False, False)
        # 注意：父窗口此时是 withdraw 状态，不能用 transient，否则对话框不显示
        self.top.protocol("WM_DELETE_WINDOW", self._cancel)
        self._build()
        self._center(720, 640)
        self._show_front()

    def _build(self):
        head = tk.Frame(self.top, bg=PANEL)
        head.pack(fill="x")
        tk.Label(head, text="选择界面语言", font=("Segoe UI", 15, "bold"),
                 fg=ACCENT, bg=PANEL).pack(anchor="w", padx=16, pady=(14, 2))
        tk.Label(head, text="Select interface language · 之后可在「设置 → 界面语言」随时更改",
                 font=(FONT, 9), fg=FG_DIM, bg=PANEL).pack(anchor="w", padx=16, pady=(0, 12))
        body = tk.Frame(self.top, bg=BG)
        body.pack(fill="both", expand=True, padx=14, pady=12)
        grid = tk.Frame(body, bg=BG)
        grid.pack(fill="both", expand=True)
        for i, (code, native, _english) in enumerate(i18n.LANGUAGES):
            r, c = divmod(i, 2)
            grid.columnconfigure(c, weight=1)
            grid.rowconfigure(r, weight=1)
            tk.Button(grid, text=native, font=(FONT, 12), bg=PANEL2, fg=FG,
                      activebackground=ACCENT_DARK, activeforeground="#ffffff",
                      relief="flat", cursor="hand2", pady=10,
                      command=lambda k=code: self._choose(k)
                      ).grid(row=r, column=c, sticky="nsew", padx=4, pady=4)
        tk.Label(body, text="首次使用需选择一次；直接关闭窗口则使用简体中文。",
                 font=(FONT, 9), fg=FG_DIM, bg=BG).pack(anchor="w", pady=(8, 0))
        foot = tk.Frame(self.top, bg=BG)
        foot.pack(fill="x", padx=14, pady=(0, 12))
        ttk.Button(foot, text="取消 / Cancel", command=self._cancel).pack(side="right")

    def _center(self, w, h):
        try:
            sw, sh = self.top.winfo_screenwidth(), self.top.winfo_screenheight()
            x, y = (sw - w) // 2, max(0, (sh - h) // 2 - 30)
            self.top.geometry(f"{w}x{h}+{x}+{y}")
        except tk.TclError:
            pass

    def _show_front(self):
        """强制把对话框显示到最前（父窗口处于隐藏状态时也能显示）。"""
        try:
            self.top.update_idletasks()
            self.top.deiconify()
            self.top.lift()
            self.top.attributes("-topmost", True)
            self.top.after(400, self._drop_topmost)
            self.top.focus_force()
        except tk.TclError:
            pass
        try:
            self.top.grab_set()
        except tk.TclError:
            pass

    def _drop_topmost(self):
        try:
            self.top.attributes("-topmost", False)
        except tk.TclError:
            pass

    def _choose(self, code):
        self.result = i18n.normalize(code)
        try:
            self.top.grab_release()
        except tk.TclError:
            pass
        self.top.destroy()

    def _cancel(self):
        self.result = self.guess
        try:
            self.top.grab_release()
        except tk.TclError:
            pass
        self.top.destroy()

    def show(self):
        try:
            self.top.wait_window()
        except tk.TclError:
            pass
        return self.result or self.guess


class GameUpdateDialog:
    """发现新的 Minecraft 正式版/预览版时的提示窗（对齐 PCL2 的「发现新版本」弹窗）。

    items: manifest 里的版本条目（含 id / type / releaseTime）。
    """

    def __init__(self, parent, items, on_goto=None, on_ignore=None):
        self.items = list(items or [])
        self.on_goto = on_goto
        self.on_ignore = on_ignore
        self.top = tk.Toplevel(parent)
        first = (self.items[0] if self.items else {})
        self.top.title(f"发现新的 Minecraft 版本 {first.get('id', '')}")
        self.top.configure(bg=BG)
        self.top.resizable(False, False)
        self.top.protocol("WM_DELETE_WINDOW", self._later)
        self._build()
        self._center(720, 0)
        self._show_front()

    def _build(self):
        head = tk.Frame(self.top, bg=PANEL)
        head.pack(fill="x")
        tk.Label(head, text="发现新的 Minecraft 版本", font=("Segoe UI", 15, "bold"),
                 fg=ACCENT, bg=PANEL).pack(anchor="w", padx=16, pady=(14, 2))
        tk.Label(head, text="官方版本清单里出现了比上次更新的版本，要现在下载吗？",
                 font=(FONT, 10), fg=FG_DIM, bg=PANEL).pack(anchor="w", padx=16, pady=(0, 12))
        body = tk.Frame(self.top, bg=BG)
        body.pack(fill="both", expand=True, padx=14, pady=(10, 4))
        self._photos = []
        for v in self.items[:3]:
            self._row(body, v)
        foot = tk.Frame(self.top, bg=BG)
        foot.pack(fill="x", padx=14, pady=(6, 14))
        tk.Label(foot, text="下载完成后会自动出现在下面的版本列表里", font=(FONT, 9),
                 fg=FG_DIM, bg=BG).pack(side="left")
        ttk.Button(foot, text="下载这个版本", style="Accent.TButton",
                   command=self._goto_first).pack(side="right")
        ttk.Button(foot, text="稍后再说", command=self._later).pack(side="right", padx=(0, 8))

    def _row(self, parent, v):
        vid = str(v.get("id") or "")
        t = content.effective_type(v, vid)
        kind = {"release": "正式版", "snapshot": "预览版",
                "old_beta": "远古版(beta)", "old_alpha": "远古版(alpha)"}.get(t, t)
        row = tk.Frame(parent, bg=PANEL)
        row.pack(fill="x", pady=3)
        try:
            from PIL import Image, ImageTk
            key = content.TYPE_ICONS.get(t, "vanilla")
            b64 = content.LOADER_ICONS.get(key)
            if b64:
                img = Image.open(io.BytesIO(base64.b64decode(b64))).resize((36, 36), Image.LANCZOS)
                ph = ImageTk.PhotoImage(img)
                self._photos.append(ph)
                tk.Label(row, image=ph, bg=PANEL).pack(side="left", padx=(10, 8), pady=6)
        except Exception:  # noqa: BLE001
            pass
        txt = tk.Frame(row, bg=PANEL)
        txt.pack(side="left", fill="x", expand=True, pady=6)
        tk.Label(txt, text=vid, font=(FONT, 12, "bold"), fg=FG, bg=PANEL,
                 anchor="w").pack(fill="x")
        pub = str(v.get("releaseTime") or "")[:16].replace("T", " ")
        tk.Label(txt, text=f"{kind}    发布时间：{pub}", font=(FONT, 9), fg=FG_DIM,
                 bg=PANEL, anchor="w").pack(fill="x")

    def _goto_first(self):
        """底部「下载这个版本」：跳转到下载页并直接开始下载这一个版本。"""
        vid = str((self.items[0] if self.items else {}).get("id") or "")
        try:
            if self.on_goto:
                self.on_goto(vid)
        except Exception:  # noqa: BLE001
            pass
        self._later()

    def _center(self, w=0, h=0):
        try:
            self.top.update_idletasks()
            w = w or self.top.winfo_reqwidth()
            h = h or self.top.winfo_reqheight()
            sw, sh = self.top.winfo_screenwidth(), self.top.winfo_screenheight()
            w, h = min(w, sw - 80), min(h, sh - 100)
            x, y = (sw - w) // 2, max(0, (sh - h) // 2 - 30)
            self.top.geometry(f"{w}x{h}+{x}+{y}")
        except tk.TclError:
            pass

    def _show_front(self):
        try:
            self.top.update_idletasks()
            self.top.deiconify()
            self.top.lift()
            self.top.attributes("-topmost", True)
            self.top.after(400, self._drop_topmost)
        except tk.TclError:
            pass

    def _drop_topmost(self):
        try:
            self.top.attributes("-topmost", False)
        except tk.TclError:
            pass

    def _later(self):
        try:
            self.top.destroy()
        except tk.TclError:
            pass

    def _ignore(self):
        try:
            if self.on_ignore:
                self.on_ignore(self.items)
        except Exception:  # noqa: BLE001
            pass
        self._later()

    def _goto(self, vid):
        try:
            if self.on_goto:
                self.on_goto(vid)
        except Exception:  # noqa: BLE001
            pass
        self._later()


class UpdateDialog:
    """发现新版本时的提示框：显示版本 / 类型（预览版 or 正式版）/ 说明，两个按钮：稍后再说、立即下载。"""

    def __init__(self, parent, info, current="", on_ignore=None):
        self.info = info
        self.action = "later"
        self.on_ignore = on_ignore
        self.tag = str(info.get("version") or info.get("tag") or info.get("tag_name") or "")
        kind = "预览版" if info.get("prerelease") else "正式版"
        self.top = tk.Toplevel(parent)
        self.top.title(f"发现新版本 {self.tag}")
        self.top.configure(bg=BG)
        self.top.resizable(False, False)
        self.top.protocol("WM_DELETE_WINDOW", self._later)
        self._build(kind, current)
        self._center(780, 560)
        self._show_front()

    def _build(self, kind, current):
        self.top.rowconfigure(1, weight=1)
        self.top.columnconfigure(0, weight=1)
        head = tk.Frame(self.top, bg=PANEL)
        head.grid(row=0, column=0, sticky="ew")
        tk.Label(head, text="发现新版本", font=("Segoe UI", 15, "bold"),
                 fg=ACCENT, bg=PANEL).pack(anchor="w", padx=16, pady=(14, 2))
        build = self.info.get("build") or 0
        tagline = f"{self.tag} · {kind}" + (f"  (构建 {build})" if build else "")
        tk.Label(head, text=tagline, font=(FONT, 12, "bold"),
                 fg=FG, bg=PANEL).pack(anchor="w", padx=16)
        pub = str(self.info.get("published_at") or "")[:10]
        cur = f"当前版本：{current}" + (f"（构建 {MCL_BUILD}）" if MCL_BUILD else "")
        tk.Label(head, text=f"{cur}    发布时间：{pub}",
                 font=(FONT, 9), fg=FG_DIM, bg=PANEL).pack(anchor="w", padx=16, pady=(4, 12))
        # 底部按钮先占位，避免说明文字过长时把按钮挤出窗口
        foot = tk.Frame(self.top, bg=BG)
        foot.grid(row=2, column=0, sticky="ew", padx=14, pady=(6, 14))
        body = tk.Frame(self.top, bg=BG)
        body.grid(row=1, column=0, sticky="nsew", padx=14, pady=(0, 8))
        txt = self.info.get("body") or "（该版本没有填写更新说明）"
        if len(txt) > 1200:
            txt = txt[:1200] + "…"
        box = scrolledtext.ScrolledText(body, height=13, width=72, bg=PANEL, fg=FG,
                                        insertbackground=FG, relief="flat",
                                        font=(FONT, 9), wrap="word")
        box.pack(fill="both", expand=True)
        box.insert("1.0", txt)
        box.configure(state="disabled")
        tk.Label(foot, text="立即下载会打开下载地址（也可以在设置页里手动更新）", font=(FONT, 9),
                 fg=FG_DIM, bg=BG).pack(side="left")
        ttk.Button(foot, text="立即下载", style="Accent.TButton",
                   command=self._download).pack(side="right")
        ttk.Button(foot, text="稍后再说", command=self._later).pack(side="right", padx=(0, 8))

    def _center(self, w=0, h=0):
        try:
            self.top.update_idletasks()
            w = w or self.top.winfo_reqwidth()
            h = h or self.top.winfo_reqheight()
            sw, sh = self.top.winfo_screenwidth(), self.top.winfo_screenheight()
            w, h = min(w, sw - 80), min(h, sh - 100)
            x, y = (sw - w) // 2, max(0, (sh - h) // 2 - 30)
            self.top.geometry(f"{w}x{h}+{x}+{y}")
        except tk.TclError:
            pass

    def _show_front(self):
        try:
            self.top.update_idletasks()
            self.top.deiconify()
            self.top.lift()
            self.top.attributes("-topmost", True)
            self.top.after(400, self._drop_topmost)
        except tk.TclError:
            pass

    def _drop_topmost(self):
        try:
            self.top.attributes("-topmost", False)
        except tk.TclError:
            pass

    def _later(self):
        self.action = "later"
        try:
            self.top.destroy()
        except tk.TclError:
            pass

    def _ignore(self):
        """忽略此版本：下次启动不再为这个构建弹窗。"""
        self.action = "ignore"
        try:
            if self.on_ignore:
                self.on_ignore(self.info)
        except Exception:  # noqa: BLE001
            pass
        try:
            self.top.destroy()
        except tk.TclError:
            pass

    def _download(self):
        self.action = "download"
        url = self.info.get("download_url") or self.info.get("html_url") or ""
        try:
            if url and os.path.exists(url):
                os.startfile(url)  # 本地路径的更新包直接打开
            elif url:
                webbrowser.open(url)
        except Exception:  # noqa: BLE001
            pass
        try:
            self.top.destroy()
        except tk.TclError:
            pass


def ask_language(root, cfg, force=False):
    """读取/选择界面语言并写入配置。已配置过则直接返回（force=True 强制弹框）。"""
    saved = cfg.get("language")
    if saved and not force:
        i18n.set_lang(saved)
        return i18n.current()
    try:
        root.update_idletasks()
    except tk.TclError:
        pass
    dlg = LanguageDialog(root, guess=saved or _system_lang(), force=force)
    code = dlg.show()
    cfg.set("language", code)
    cfg.save()
    i18n.set_lang(code)
    return code


def start_with_splash(root, cfg):
    """创建主窗口(先隐藏) + 启动界面，返回主应用实例(附带 app.splash)"""
    app = MCLApp(root, cfg)
    app.splash = SplashScreen(root, app, cfg)
    return app


# ================================================================ 日志窗口
class LogWindow:
    def __init__(self, parent, title):
        self.top = tk.Toplevel(parent)
        self.top.title(title)
        self.top.geometry("760x460")
        self.txt = scrolledtext.ScrolledText(self.top, bg="#101318", fg="#d6dbe0",
                                             insertbackground="#fff", font=("Consolas", 9))
        self.txt.pack(fill="both", expand=True)
        self.txt.config(state="disabled")
        self.q = queue.Queue()
        self._poll()

    def append(self, line):
        self.q.put(line)

    def close(self):
        try:
            self.top.destroy()
        except tk.TclError:
            pass

    def text(self):
        try:
            return self.txt.get("1.0", "end").rstrip("\n")
        except tk.TclError:
            return ""

    def _poll(self):
        try:
            while True:
                line = self.q.get_nowait()
                self.txt.config(state="normal")
                self.txt.insert("end", line + "\n")
                self.txt.see("end")
                self.txt.config(state="disabled")
        except queue.Empty:
            pass
        self.top.after(100, self._poll)


# ================================================================ 主窗口
class MCLApp:
    def __init__(self, root, cfg):
        self.root = root
        self.cfg = cfg
        self.manifest = {}
        self.manifest_ready = False
        self.selected = {}          # tab -> selected version id
        self.results = {}           # content tab -> hits
        self.result_src = {}        # content tab -> 来源(modrinth/curseforge)
        self.content_canvas = {}
        self.content_inner = {}
        self.page_state = {}
        self.page_label = {}
        self.page_prev = {}
        self.page_cur = {}
        self.page_next = {}
        try:
            self.page_per = max(128, min(4096, int(self.cfg.get("pageSize", 256))))
        except (ValueError, TypeError):
            self.page_per = 256
        self.ui_per = 20  # 每页最多显示 20 条
        self.search_cap = 10000  # 一次搜索最多拉取的条数上限（Modrinth offset 上限）
        self.search_ctx = {}        # content tab -> 当前搜索条件（供翻页增量加载）
        self.content_cache = {}     # (tab,来源,词,版本,类型) -> (时间,进度,结果)：避免切页重复联网
        self.content_loading = {}   # content tab -> 是否正在增量加载
        self.icon_loading = set()
        self.icon_cache = {}        # 图标 URL -> 原始字节（卡片重绘时直接复用，避免重复请求/丢图）
        self._zh_busy = set()       # 正在后台翻译的英文标题（避免重复请求）
        self._auto_searched = set()
        self.trees = {}
        self.filters = {}
        self.dl_btn = {}
        self.launch_btn = {}
        self._loader_rows = {}
        self._loader_photos = {}
        self._loader_labels = {}
        self.instances = cfg.get("instances", [])
        # 老版本装的整合包还没有对应的「版本」，补登记一下，让它们也出现在启动页版本列表；
        # 已登记过的也走一遍，好在底层版本选错（如继承了自报版本号坏掉的 Forge 构建）时就地改回来
        try:
            changed = False
            for inst in self.instances:
                if not inst.get("dir") or not os.path.isdir(inst["dir"]):
                    continue
                if self._register_modpack_version(inst):
                    changed = True
            if changed:
                cfg.set("instances", self.instances)
                cfg.save()
        except Exception:  # noqa: BLE001
            pass

        i18n.set_lang(cfg.get("language") or i18n.DEFAULT_LANG)
        self.root.title(f"MCL {i18n.t('正式版')} {MCL_VERSION} · MineCraftLauncher")
        self.root.geometry("1080x700")
        self.root.minsize(980, 640)
        self.root.configure(bg=BG)
        self._style()
        self._build_top()
        self._build_tabs()
        self._build_statusbar()
        i18n.apply_tree(self.root)
        self.root.bind_all("<MouseWheel>", self._on_wheel_anywhere, add="+")
        self._load_manifest_async()
        self.update_account_bar()
        self.update_java_bar()
        self.update_memory_label()
        self._heartbeat()  # 主循环心跳日志，用于定位卡死时刻
        self._fix_version_types()  # 以前下坏的版本类型（预览版写成 release）就地改正

    # ---------------- 样式
    def _style(self):
        s = ttk.Style()
        try:
            s.theme_use("clam")
        except tk.TclError:
            pass
        s.configure(".", background=BG, foreground=FG, font=(FONT, 10))
        s.configure("TNotebook", background=BG, borderwidth=0)
        s.configure("TNotebook.Tab", background=PANEL2, foreground=FG, padding=(14, 7), font=(FONT, 10))
        s.map("TNotebook.Tab", background=[("selected", ACCENT_DARK)],
              foreground=[("selected", "#ffffff")])
        s.configure("TFrame", background=BG)
        s.configure("TLabel", background=BG, foreground=FG)
        s.configure("TLabelframe", background=BG, foreground=FG, bordercolor=PANEL2)
        s.configure("TLabelframe.Label", background=BG, foreground=ACCENT)
        s.configure("TButton", background=PANEL2, foreground=FG, padding=(12, 6), font=(FONT, 10))
        s.map("TButton", background=[("active", "#2f3641"), ("pressed", "#23262c")])
        s.configure("Accent.TButton", background=ACCENT_DARK, foreground="#ffffff", padding=(12, 6), font=(FONT, 10))
        s.map("Accent.TButton", background=[("active", "#2c9c3f")])
        s.configure("Treeview", background=PANEL, fieldbackground=PANEL, foreground=FG,
                    rowheight=26, font=(FONT, 9))
        s.map("Treeview", background=[("selected", ACCENT_DARK)], foreground=[("selected", "#ffffff")])
        s.configure("Treeview.Heading", background=PANEL2, foreground=FG, font=(FONT, 9, "bold"))
        s.configure("TCombobox", fieldbackground=PANEL, background=PANEL2, foreground=FG,
                    arrowcolor=FG, padding=3)
        s.configure("TEntry", fieldbackground=PANEL, foreground=FG, insertcolor=FG)
        s.configure("TProgressbar", background=ACCENT, troughcolor=PANEL)
        s.configure("Vertical.TScrollbar", background=PANEL2, troughcolor=BG,
                    bordercolor=BG, arrowcolor=FG, relief="flat")
        s.configure("TCheckbutton", background=BG, foreground=FG)
        s.map("TCheckbutton", background=[("active", BG)])
        s.configure("Vertical.TScrollbar", background=PANEL2, troughcolor=PANEL,
                    bordercolor=PANEL, arrowcolor=FG)

    # ---------------- 顶部
    def _build_top(self):
        top = tk.Frame(self.root, bg=PANEL, height=64)
        top.pack(fill="x")
        top.pack_propagate(False)
        tk.Label(top, text="MCL", font=("Segoe UI", 22, "bold"), fg=ACCENT, bg=PANEL).pack(side="left", padx=(16, 4), pady=10)
        tk.Label(top, text="MineCraftLauncher", font=(FONT, 11), fg=FG_DIM, bg=PANEL).pack(side="left", pady=10)
        for text, cmd in (("启动", self.show_splash),
                          ("下载", lambda: self.show_page("home")),
                          ("设置", lambda: self.show_page("settings")),
                          ("更多", self._about)):
            tk.Button(top, text=text, font=(FONT, 10), bg=PANEL, fg=FG,
                      activebackground="#2f3641", activeforeground=FG, relief="flat",
                      command=cmd).pack(side="left", padx=(12, 0), pady=12)
        self.account_btn = tk.Button(top, text="", font=(FONT, 10), bg=PANEL2, fg=FG,
                                     activebackground="#2f3641", activeforeground=FG, relief="flat",
                                     command=self.open_login)
        self.account_btn.pack(side="right", padx=(4, 8), pady=12)
        self.jdk_btn = tk.Button(top, text="", font=(FONT, 9), bg=PANEL2, fg=FG_DIM,
                                 activebackground="#2f3641", activeforeground=FG, relief="flat",
                                 command=lambda: self.show_page("settings"))
        self.jdk_btn.pack(side="right", pady=12)
        self.mem_btn = tk.Button(top, text="", font=(FONT, 9), bg=PANEL2, fg=FG_DIM,
                                 activebackground="#2f3641", activeforeground=FG, relief="flat",
                                 command=lambda: self.show_page("settings"))
        self.mem_btn.pack(side="right", pady=12)

    def _about(self):
        messagebox.showinfo("关于 MCL", "MineCraftLauncher（MCL）\n"
                            f"版本: 正式版 {MCL_VERSION} · 构建 {MCL_BUILD}\n\n"
                            "一个轻量的 Minecraft 启动器：\n"
                            "· 版本下载（正式版 / 预览版 / 远古版 / 愚人节版）\n"
                            "· 模组 / 整合包 / 数据包 / 资源包 / 光影下载\n"
                            "· JDK 自动分配、内存自动分配\n"
                            "· 离线 / 正版(微软) / LittleSkin 登录\n\n"
                            "免费发布，欢迎使用！", parent=self._visible_parent())

    def _build_statusbar(self):
        bar = tk.Frame(self.root, bg=PANEL2, height=26)
        bar.pack(fill="x", side="bottom")
        bar.pack_propagate(False)
        self.status = tk.StringVar(value="就绪")
        tk.Label(bar, textvariable=self.status, font=(FONT, 9), fg=FG_DIM, bg=PANEL2,
                 anchor="w").pack(side="left", padx=12)

    # ---------------- 标签页
    def _build_tabs(self):
        body = tk.Frame(self.root, bg=BG)
        body.pack(fill="both", expand=True, padx=8, pady=(8, 4))
        nav = tk.Frame(body, bg=PANEL, width=190)
        nav.pack(side="left", fill="y")
        nav.pack_propagate(False)
        pagebox = tk.Frame(body, bg=BG)
        pagebox.pack(side="left", fill="both", expand=True)
        self.nav, self.pagebox, self.pages, self.nav_btns = nav, pagebox, {}, {}

        def section(text):
            tk.Label(nav, text=text, font=(FONT, 9, "bold"), fg=ACCENT, bg=PANEL).pack(anchor="w", padx=16, pady=(12, 2))

        def navbtn(key, text):
            b = tk.Button(nav, text=text, font=(FONT, 11), bg=PANEL2, fg=FG,
                          activebackground="#2f3641", activeforeground=FG, relief="flat",
                          anchor="w", padx=14, pady=8, command=lambda: self.show_page(key))
            b.pack(fill="x", padx=8, pady=1)
            self.nav_btns[key] = b

        def add_page(key, frame):
            self.pages[key] = frame
            frame.place(in_=pagebox, x=0, y=0, relwidth=1, relheight=1)

        section("原版游戏")
        navbtn("home", "原版游戏")
        section("社区资源")
        for key, label in CONTENT_TABS:
            navbtn(key, label)

        # 原版游戏页：最新版本卡片 + 版本分类下拉 + 版本列表(分类叠放)
        self.tab_home = tk.Frame(pagebox, bg=BG)
        add_page("home", self.tab_home)
        self._build_home()
        # 加载器安装页
        self.tab_loader = tk.Frame(pagebox, bg=BG)
        add_page("loader", self.tab_loader)
        self._build_loader_tab(self.tab_loader)
        self.tab_version = {}
        self.cat_frame = {}
        self.cat_box = tk.Frame(self.tab_home, bg=BG)
        self.cat_box.pack(fill="both", expand=True, padx=10, pady=(4, 2))
        for key, label in VERSION_TABS:
            f = tk.Frame(self.cat_box, bg=BG)
            f.place(x=0, y=0, relwidth=1, relheight=1)
            self._build_version_tab(f, key, label)
            self.tab_version[key] = f
            self.cat_frame[key] = f
        self.cat_frame["release"].tkraise()
        # 内容页
        self.tab_content = {}
        for key, label in CONTENT_TABS:
            f = tk.Frame(pagebox, bg=BG)
            add_page(key, f)
            self.tab_content[key] = f
            self._build_content_tab(f, key, label)
        # 设置页
        self.tab_settings = tk.Frame(pagebox, bg=BG)
        add_page("settings", self.tab_settings)
        self._build_settings()
        self.show_page("home")

    def show_page(self, key):
        f = self.pages.get(key)
        if f:
            f.tkraise()
        for k, b in self.nav_btns.items():
            b.configure(bg=ACCENT_DARK if k == key else PANEL2,
                        fg="#ffffff" if k == key else FG)
        if key == "loader":
            self._loader_reset_selection()
        if key in dict(CONTENT_TABS) and key not in self._auto_searched:
            self._auto_searched.add(key)
            self.root.after(150, lambda k=key: self.search_content(k))

    def _switch_cat_key(self, key):
        f = self.cat_frame.get(key)
        if f:
            f.tkraise()
        for k, b in self.cat_btns.items():
            b.configure(bg=ACCENT_DARK if k == key else PANEL2,
                        fg="#ffffff" if k == key else FG)
        self.set_status(f"当前版本分类：{dict(VERSION_TABS).get(key, key)}")

    # ---------------- 加载器安装页
    def _build_loader_tab(self, f):
        top = tk.Frame(f, bg=BG)
        top.pack(fill="x", padx=14, pady=(12, 6))
        tk.Label(top, text="游戏版本", font=(FONT, 11), fg=FG, bg=BG).pack(side="left")
        self.ver_var = tk.StringVar(value="")
        # 版本号只读：由左侧「原版游戏」列表里点选带入，玩家不能手改
        self.ver_entry = tk.Entry(top, textvariable=self.ver_var, font=(FONT, 11),
                                  width=14, state="readonly", relief="flat", bd=0,
                                  bg="#2a3038", fg=FG, readonlybackground="#2a3038",
                                  insertbackground=FG, justify="center")
        self.ver_entry.pack(side="left", padx=(8, 6), ipady=4)
        self.ver_entry.bind("<Return>", lambda e: self._loader_query())
        tk.Button(top, text="查可用加载器", font=(FONT, 10), bg=ACCENT_DARK, fg="#ffffff",
                  relief="flat", padx=10, pady=4, command=self._loader_query).pack(side="left")
        tk.Label(top, text="（版本号由左侧版本列表点选，不能手改）", font=(FONT, 9),
                 fg=FG_DIM, bg=BG).pack(side="left", padx=(10, 0))
        # 第二行：版本名字（可改；版本号那一段始终保留）
        nrow = tk.Frame(f, bg=BG)
        nrow.pack(fill="x", padx=14, pady=(0, 6))
        tk.Label(nrow, text="版本名字", font=(FONT, 11), fg=FG, bg=BG).pack(side="left")
        self.name_var = tk.StringVar(value="")
        self._name_edited = False
        self.name_entry = tk.Entry(nrow, textvariable=self.name_var, font=(FONT, 11),
                                   width=34, relief="flat", bd=0, bg="#2a3038", fg=FG,
                                   insertbackground=FG)
        self.name_entry.pack(side="left", padx=(8, 6), ipady=4)
        tk.Label(nrow, text="（可改成你想要的叫法，开头的版本号不变）", font=(FONT, 9),
                 fg=FG_DIM, bg=BG).pack(side="left")
        self.name_entry.bind("<KeyRelease>", lambda e: setattr(self, "_name_edited", True))
        self.name_entry.bind("<FocusOut>", lambda e: self._normalize_name())
        self.name_entry.bind("<Return>", lambda e: (self._normalize_name(), "break"))
        self._loader_status = tk.Label(f, text="在左侧「原版游戏」列表里选一个版本，会自动带到这里",
                                       font=(FONT, 9), fg=FG_DIM, bg=BG, anchor="w")
        self._loader_status.pack(fill="x", padx=16)
        # 底部操作栏必须先 pack（side=bottom），否则会被下面 expand 的列表挤得看不见
        bottom = tk.Frame(f, bg=BG)
        bottom.pack(side="bottom", fill="x", padx=14, pady=(4, 8))
        tk.Button(bottom, text="下载游戏", font=(FONT, 11), bg=ACCENT_DARK, fg="#ffffff", relief="flat",
                  padx=14, pady=6, command=self._loader_download_game).pack(side="left")
        tk.Button(bottom, text="安装加载器", font=(FONT, 11), bg="#2f3641", fg="#ffffff", relief="flat",
                  padx=14, pady=6, command=self._loader_install).pack(side="left", padx=10)
        self._loader_msg = tk.Label(f, text="", font=(FONT, 9), fg=FG_DIM, bg=BG, justify="left",
                                    wraplength=920, anchor="w")
        self._loader_msg.pack(side="bottom", fill="x", padx=16, pady=(0, 8))
        box = tk.Frame(f, bg=BG)
        box.pack(fill="both", expand=True, padx=14, pady=4)
        self._loader_rows = {}
        self._loader_photos = {}
        loader_names = [("fabric", "Fabric"), ("forge", "Forge"), ("neoforge", "NeoForge"),
                        ("quilt", "Quilt"), ("optifine", "OptiFine（模组）"), ("liteloader", "LiteLoader")]
        self._loader_labels = dict(loader_names)
        self._loader_compat = {
            "fabric": {"fabric", "quilt"},
            "quilt": {"fabric", "quilt"},
            "forge": {"forge", "optifine", "liteloader"},
            "neoforge": {"neoforge", "optifine"},
            "optifine": {"optifine", "forge", "neoforge", "liteloader"},
            "liteloader": {"liteloader", "forge", "optifine"},
        }
        for k, name in loader_names:
            row = tk.Frame(box, bg=PANEL2)
            row.pack(fill="x", pady=3)
            ph = self._loader_icon_photo(k)
            if ph is not None:
                tk.Label(row, image=ph, bg=PANEL2).pack(side="left", padx=(8, 0))
            tk.Label(row, text=name, font=(FONT, 11), fg=FG, bg=PANEL2, width=9, anchor="w").pack(side="left", padx=(4, 4))
            state = tk.Label(row, text="未查询", font=(FONT, 10), fg=FG_DIM, bg=PANEL2, width=30, anchor="w")
            state.pack(side="left")
            cb = ttk.Combobox(row, font=(FONT, 10), width=30, state="disabled")
            cb.pack(side="left", padx=8)
            cb.bind("<<ComboboxSelected>>", lambda e, kk=k: self._loader_pick(kk))
            self._loader_rows[k] = {"state": state, "cb": cb, "vers": []}
        self.root.after(150, self._loader_fill_latest)
        self.root.after(600, self._migrate_version_names)

    def _loader_icon_photo(self, key, size=26):
        photos = getattr(self, "_loader_photos", None)
        if photos is None:
            photos = {}
            self._loader_photos = photos
        if key in photos:
            return photos[key]
        b64 = content.LOADER_ICONS.get(key)
        if not b64:
            return None
        try:
            from PIL import Image, ImageTk
            img = Image.open(io.BytesIO(base64.b64decode(b64))).resize((size, size), Image.LANCZOS)
            ph = ImageTk.PhotoImage(img)
            photos[key] = ph
            return ph
        except Exception:  # noqa: BLE001
            return None

    def _migrate_version_names(self):
        """把以前安装器生成的老名字（1.20.1-forge-47.4.28 / fabric-loader-0.20.1-26.3）
        统一成 版本号-加载器_加载器版本。目标名已存在或磁盘读写失败就跳过。"""
        try:
            vdir = paths.versions_dir()
            if not vdir.is_dir():
                return
            changed = []
            for d in list(vdir.iterdir()):
                if not d.is_dir():
                    continue
                p = content.parse_loader_vid(d.name)
                if not p:
                    continue
                if self._is_modpack_version(d.name):
                    continue  # 整合包实例目录不能按加载器版本改名
                mc, key, ver = p
                auto = self._canonical_ver_id(mc, key, ver)
                if d.name == auto:
                    continue
                got = self._rename_version_dir(d.name, mc, key, ver, use_custom=False)
                if got != d.name:
                    changed.append(f"{d.name} -> {got}")
                    logging.getLogger("mcl.ui").info("版本目录改名: %s -> %s", d.name, got)
            if changed:
                self.set_status("已整理版本名: " + "，".join(changed))
        except Exception as e:  # noqa: BLE001
            logging.getLogger("mcl.ui").warning("整理版本名失败: %s", e)

    def _loader_fill_latest(self):
        try:
            m = mf.fetch_manifest()
            lat = mf.latest_release(m)
            if lat and not self.ver_var.get().strip():
                self.ver_var.set(lat.get("id", ""))
                self._name_edited = False
                self._sync_ver_name()
        except Exception:  # noqa: BLE001
            pass

    def _loader_pick(self, k):
        row = self._loader_rows.get(k)
        if not row or not row["vers"]:
            return
        cur = row["cb"].get()
        if cur != "不选择加载器" and not cur.endswith("不兼容"):
            # 不兼容的加载器：版本选项全部变成「与 X 不兼容」；兼容的保持可同时选择
            for k2, r2 in self._loader_rows.items():
                if k2 != k and r2["vers"] and k2 not in self._loader_compat[k]:
                    tag = f"与 {self._loader_labels[k]} 不兼容"
                    r2["cb"].configure(values=[tag], state="disabled")
                    r2["cb"].set(tag)
                    r2["state"].configure(text=tag, fg=ERR)
            # OptiFine 兼容的 Forge：只显示官方推荐稳定版，并自动一起选中
            if k == "optifine":
                self._optifine_forge_link()
        else:
            # 取消选择：恢复被禁用/被过滤的加载器完整版本选项
            for k2, r2 in self._loader_rows.items():
                if not r2["vers"]:
                    continue
                restored = ["不选择加载器"] + r2["vers"]
                cur2 = r2["cb"].get()
                if cur2.endswith("不兼容"):
                    r2["cb"].configure(values=restored, state="readonly")
                    r2["cb"].set("不选择加载器")
                    r2["state"].configure(text=f"{len(r2['vers'])} 个版本", fg=ACCENT)
                elif k2 == "forge" and list(r2["cb"].cget("values")) != restored:
                    r2["cb"].configure(values=restored, state="readonly")
                    if cur2 not in restored:
                        r2["cb"].set("不选择加载器")
        self._sync_ver_name()

    def _loader_picked(self):
        """当前选中的（第一个）加载器 => (key, value)"""
        for k, r in self._loader_rows.items():
            v = r["cb"].get() if r["vers"] else ""
            if v and v != "不选择加载器" and "不兼容" not in v:
                return k, v
        return None, None

    def _auto_ver_name(self):
        """自动版本名：没选加载器 = 原版版本号；选了 = 版本号-加载器_加载器版本号"""
        mcver = self.ver_var.get().strip()
        if not mcver:
            return ""
        k, v = self._loader_picked()
        if not k:
            return mcver
        if k == "forge" and v.startswith(mcver + "-"):
            v = v[len(mcver) + 1:]
        return self._canonical_ver_id(mcver, k, v)

    def _sync_ver_name(self):
        """版本号 / 加载器选择变化时自动刷新版本名字（玩家手动改过就不覆盖）"""
        if getattr(self, "_name_edited", False):
            return
        auto = self._auto_ver_name()
        if auto and getattr(self, "name_var", None) is not None:
            self.name_var.set(auto)

    def _sanitize_name(self, v, mcver):
        for ch in '\\/:*?"<>|':
            v = v.replace(ch, "")
        v = "".join(v.split())
        if mcver and v != mcver and not v.startswith(mcver + "-"):
            if v.startswith(mcver):
                v = mcver + "-" + v[len(mcver):]
            else:
                v = f"{mcver}-{v}"
        return v[:64]

    def _normalize_name(self):
        """失焦/回车时整理玩家填的名字：去非法字符，保证以版本号开头"""
        if getattr(self, "name_var", None) is None:
            return
        mcver = self.ver_var.get().strip()
        v = self.name_var.get().strip()
        if not v:
            self._name_edited = False
            self._sync_ver_name()
            return
        v = self._sanitize_name(v, mcver)
        self.name_var.set(v)
        self._name_edited = True

    def _target_vname(self, mcver, auto):
        """安装时真正用的目录名：玩家改过的名字优先（仍保证版本号前缀）"""
        v = (self.name_var.get().strip() if getattr(self, "name_var", None) is not None else "")
        if not v:
            return auto
        return self._sanitize_name(v, mcver) or auto

    def _optifine_forge_link(self):
        # OptiFine 是模组，兼容的 Forge 只显示官方推荐稳定版；不自动选中，由玩家自己选择
        fr = self._loader_rows.get("forge")
        if not fr or not fr["vers"]:
            return
        try:
            rec = content.forge_recommended(self.ver_var.get().strip())
        except Exception:  # noqa: BLE001
            rec = None
        if not rec:
            return
        mc = self.ver_var.get().strip()
        full = rec if str(rec).startswith(mc + "-") else mc + "-" + rec
        cur = fr["cb"].get()
        vals = ["不选择加载器", full]
        if cur and cur != "不选择加载器" and cur not in vals:
            vals.append(cur)
        fr["cb"].configure(values=vals, state="readonly")

    def _loader_reset_selection(self):
        for k2, r2 in self._loader_rows.items():
            if r2["vers"]:
                r2["cb"].configure(values=["不选择加载器"] + r2["vers"], state="readonly")
                r2["cb"].set("不选择加载器")
                r2["state"].configure(text=f"{len(r2['vers'])} 个版本", fg=ACCENT)

    def _loader_query(self):
        mcver = self.ver_var.get().strip()
        if not mcver:
            messagebox.showinfo("提示", "请先输入游戏版本", parent=self._visible_parent())
            return
        for k, r in self._loader_rows.items():
            r["state"].configure(text="查询中…", fg=FG_DIM)
            r["cb"].configure(state="disabled")
            r["vers"] = []
        self._loader_status.configure(text=f"正在查询 {mcver} 支持的加载器…")
        self._query_results = {}
        jobs = (("fabric", lambda: content.fabric_loader_versions(mcver)),
                ("forge", lambda: content.forge_versions(mcver)),
                ("neoforge", lambda: content.neoforge_versions(mcver)),
                ("quilt", lambda: content.quilt_loader_versions(mcver)),
                ("optifine", lambda: content.optifine_versions(mcver)),
                ("liteloader", lambda: content.liteloader_versions(mcver)))
        self._query_threads = []
        for k, fn in jobs:
            t = threading.Thread(target=lambda kk=k, ff=fn: self._query_results.__setitem__(
                kk, self._safe_loader_call(ff)), daemon=True)
            t.start()
            self._query_threads.append(t)
        self._join_loader_query()

    def _safe_loader_call(self, fn):
        try:
            return ("ok", fn())
        except Exception as e:  # noqa: BLE001
            return ("err", str(e))

    def _join_loader_query(self):
        if any(t.is_alive() for t in self._query_threads):
            self.root.after(150, self._join_loader_query)
            return
        self._loader_query_done()

    def _loader_query_done(self):
        mcver = self.ver_var.get().strip()
        self._loader_status.configure(text=f"{mcver} 加载器查询完成")
        n_ok = 0
        for k, r in self._loader_rows.items():
            st, val = self._query_results.get(k, ("err", "无结果"))
            if st == "ok" and val:
                r["vers"] = val
                r["cb"].configure(values=["不选择加载器"] + val, state="readonly")
                r["cb"].set("不选择加载器")
                r["state"].configure(text=f"{len(val)} 个版本", fg=ACCENT)
                n_ok += 1
            elif st == "ok":
                r["state"].configure(text="此版本没有这个加载器", fg=WARN)
                r["cb"].configure(state="disabled")
            else:
                r["state"].configure(text="查询失败", fg=WARN)
                r["cb"].configure(state="disabled")
        self._loader_msg.configure(
            text=f"支持 {n_ok}/6 个。显示「此版本没有这个加载器」表示该加载器没为这个游戏版本发布过。想装哪个就在下拉里选版本，兼容的可同时选（会一起安装），不兼容的会自动禁用。OptiFine 是模组不是加载器，可与 Forge/NeoForge/LiteLoader 共存。")

    def _loader_download_game(self):
        mcver = self.ver_var.get().strip()
        if not mcver:
            messagebox.showinfo("提示", "请先输入游戏版本", parent=self._visible_parent())
            return
        # 已选中加载器：下载游戏本体 + 一并安装加载器（一步完成，同一进度窗）
        picked = []
        for k, r in self._loader_rows.items():
            v = r["cb"].get() if r["vers"] else ""
            if v and v != "不选择加载器" and not v.endswith("不兼容"):
                picked.append((k, v))
        if picked:
            self._loader_install()
        else:
            self.download_version(mcver)

    def _pick_loader_java(self, mcver):
        from . import java as javamod
        try:
            major = int(mcver.split(".")[0])
        except Exception:  # noqa: BLE001
            major = 0
        if major <= 16:
            order = (8, 17, 21, 25)
        elif major <= 20:
            order = (17, 21, 8, 25)
        else:
            order = (21, 17, 25, 8)
        for v in order:
            p = javamod.find_java(v)
            if p:
                return p
        return None

    def _loader_install(self):
        mcver = self.ver_var.get().strip()
        if not mcver:
            messagebox.showinfo("提示", "请先输入游戏版本", parent=self._visible_parent())
            return
        picked = []
        for k, r in self._loader_rows.items():
            v = r["cb"].get() if r["vers"] else ""
            if v and v != "不选择加载器" and not v.endswith("不兼容"):
                picked.append((k, v))
        if not picked:
            messagebox.showinfo("提示", "请先把某个加载器的版本下拉从「不选择加载器」改成要装的版本", parent=self._visible_parent())
            return
        # 两两兼容检查：不兼容的组合不允许一起装
        for i in range(len(picked)):
            for j in range(i + 1, len(picked)):
                if picked[i][0] not in self._loader_compat[picked[j][0]]:
                    messagebox.showinfo(
                        "提示",
                        f"{self._loader_labels[picked[i][0]]} 与 {self._loader_labels[picked[j][0]]} 不兼容，不能同时安装",
                        parent=self._visible_parent())
                    return
        title = "安装加载器 " + " + ".join(v for _, v in picked)
        pd = ProgressDialog(self._visible_parent(), title, "准备中…")
        q = run_async(lambda: self._loader_install_multi(picked, mcver, pd),
                      on_done=lambda r: self._loader_install_done(pd, r),
                      on_error=lambda e: self._loader_install_err(pd, e))
        poll_queue(self.root, q, lambda r: self._loader_install_done(pd, r),
                   lambda e: self._loader_install_err(pd, e))

    def _loader_install_multi(self, picked, mcver, pd):
        msgs = []
        first = True
        multi = len(picked) > 1
        vdir = paths.versions_dir()
        before = {p.name for p in vdir.iterdir() if p.is_dir()}
        # Forge/NeoForge 的版本虽然自带库，但仍要原版的 client jar 与资源文件，
        # 所以任何加载器都先确保原版就绪（已存在会按 sha1 跳过，不会重复下载）
        base_needed = True
        for sel, ver in picked:
            msgs.append(self._install_one(sel, ver, mcver, pd, first=first,
                                          base_needed=base_needed, multi=multi))
            first = False
        after = {p.name for p in vdir.iterdir() if p.is_dir()}
        vids = [n for n in sorted(after - before) if n != mcver]
        return {"msg": "，".join(msgs) + f"（{mcver}）", "vids": vids}

    def _install_one(self, sel, ver, mcver, pd, first=True, base_needed=True, multi=False):
        import subprocess
        vdir = paths.versions_dir()
        # 记录：原版文件夹在本次安装前是否存在（用于安装后安全清理）
        base_was_absent = not (vdir / mcver).is_dir()
        # 1. 游戏本体（仅 Fabric/Quilt/单装 OptiFine/LiteLoader 需要；有 Forge 时跳过）
        if first and base_needed:
            entry = self._find_entry(mcver)
            if not entry:
                raise RuntimeError(f"版本清单中找不到 {mcver}，请先确认版本号")
            vj = self._version_json_typed(entry)
            if not install.local_version_path(mcver).exists():
                pd.set_text("正在下载游戏本体…")
                install.ensure_version(vj, lambda m, d, t: (pd.set_text(m), pd.set(d, t)))
        # 2. 下载加载器安装器
        cache = paths.cache_dir()
        cache.mkdir(parents=True, exist_ok=True)
        root_dir = str(paths.root_dir())
        java_exe = self._pick_loader_java(mcver)
        if not java_exe:
            raise RuntimeError("未找到可用的 Java，请先安装 JDK（首次使用时勾选下载 JDK）")
        label = content.LOADER_LABELS.get(sel, sel)
        # 记录安装前的版本目录，安装后找出新增的加载器版本做独立化收尾
        before = {p.name for p in vdir.iterdir() if p.is_dir()}
        if sel == "fabric":
            _, url = content.fabric_installer_info()
            jar = cache / "fabric-installer.jar"
            pd.set_text("正在下载 Fabric 安装器…")
            net.download(url, jar)
            pd.set_text("正在安装…")
            # 注意：fabric-installer 的参数解析只剥一个 "-" 前缀，
            # 双横线参数（--dir 等）会被存成 "-dir" 导致全部失效，
            # 必须用单横线；-noprofile 跳过官方启动器 profile 写入（MCL 自管版本）
            cmd = [java_exe, "-jar", str(jar), "client", "-dir", root_dir,
                   "-mcversion", mcver, "-loader", ver, "-noprofile"]
        elif sel == "quilt":
            _, url = content.quilt_installer_info()
            jar = cache / "quilt-installer.jar"
            pd.set_text("正在下载 Quilt 安装器…")
            net.download(url, jar)
            pd.set_text("正在安装…")
            cmd = [java_exe, "-jar", str(jar), "install", "client", mcver,
                   "-loader", ver, "-install-dir", root_dir, "-noprofile"]
        elif sel == "forge":
            url = f"https://maven.minecraftforge.net/net/minecraftforge/forge/{ver}/forge-{ver}-installer.jar"
            jar = cache / f"forge-{ver}-installer.jar"
            pd.set_text("正在下载 Forge 安装器…")
            net.download(url, jar)
            if install.forge_installer_supports_client(java_exe, jar):
                pd.set_text("正在安装…")
                cmd = [java_exe, "-jar", str(jar), "--installClient", root_dir]
            else:
                # 1.12.2 早期的 Forge 安装器没有 --installClient（传了会报
                # UnrecognizedOptionException），改用解包 install_profile 手工安装
                pd.set_text("旧版 Forge 安装器，正在解包…")
                install.install_forge_legacy(java_exe, jar, mcver, ver,
                                             progress=lambda m: pd.set_text(m))
                cmd = None
        elif sel == "neoforge":
            url = f"https://bmclapi2.bangbang93.com/maven/net/neoforged/neoforge/{ver}/neoforge-{ver}-installer.jar"
            jar = cache / f"neoforge-{ver}-installer.jar"
            pd.set_text("正在下载 NeoForge 安装器（国内镜像）…")
            net.download(url, jar)
            pd.set_text("正在安装…")
            cmd = [java_exe, "-jar", str(jar), "--installClient", root_dir]
        elif sel == "optifine":
            url = content.optifine_installer_url(mcver, ver)
            jar = cache / f"optifine-{ver}.jar"
            pd.set_text("正在下载 OptiFine 安装器…")
            net.download(url, jar)
            pd.set_text("正在启动 OptiFine 安装窗口…")
            cmd = [java_exe, "-jar", str(jar)]
        else:  # liteloader：GUI 安装器
            url = content.liteloader_installer_url(mcver, ver)
            jar = cache / f"liteloader-{ver}.jar"
            pd.set_text("正在下载 LiteLoader 安装器…")
            net.download(url, jar)
            pd.set_text("正在启动 LiteLoader 安装窗口…")
            cmd = [java_exe, "-jar", str(jar)]
        proc = None
        if cmd:
            proc = subprocess.run(cmd, timeout=900, capture_output=True, text=True,
                                  creationflags=0x08000000)  # CREATE_NO_WINDOW
        if proc is not None and proc.returncode != 0:
            tail = (proc.stdout or "")[-300:] + (proc.stderr or "")[-300:]
            raise RuntimeError(f"安装失败（退出码 {proc.returncode}）：{tail}")
        # 3. 独立版本收尾（对齐 PCL2：加载器版本自带原版 jar；
        #    Fabric/Quilt 把继承 json 合并为独立 json；本次新建的原版文件夹删除）
        new_fids = []
        if sel in ("fabric", "quilt", "forge", "neoforge"):
            for d in list(vdir.iterdir()):
                if d.is_dir() and d.name not in before:
                    fid = self._rename_version_dir(d.name, mcver, sel, ver, use_custom=not multi)
                    new_fids.append(fid)
                    self._finalize_standalone(fid, mcver, base_was_absent)
        # 4. Fabric 安装完成后自动附带安装 Fabric API；Quilt 附带 QSL/QFAPI
        extra = ""
        if sel == "fabric":
            pd.set_text("正在下载 Fabric API…")
            api_url = content.fabric_api_download_url(mcver)
            if api_url:
                fid = (new_fids[0] if new_fids else None) or self._find_loader_dir(before, "fabric-loader") or f"fabric-loader-{ver}-{mcver}"
                if self.cfg.get("versionIsolation", True):
                    mods_d = paths.version_game_dir(fid) / "mods"
                else:
                    mods_d = paths.game_dir() / "mods"
                mods_d.mkdir(parents=True, exist_ok=True)
                net.download(api_url, mods_d / "fabric-api.jar")
                extra = " + Fabric API"
        elif sel == "quilt":
            pd.set_text("正在下载 Quilt API（QSL/QFAPI）…")
            api_url = content.quilt_api_download_url(mcver)
            if api_url:
                fid = (new_fids[0] if new_fids else None) or self._find_loader_dir(before, "quilt-loader") or f"quilt-loader-{ver}-{mcver}"
                if self.cfg.get("versionIsolation", True):
                    mods_d = paths.version_game_dir(fid) / "mods"
                else:
                    mods_d = paths.game_dir() / "mods"
                mods_d.mkdir(parents=True, exist_ok=True)
                net.download(api_url, mods_d / "quilt-api.jar")
                extra = " + Quilt API"
        # 安装器用完即删：别让 fabric/forge/neoforge 安装器一直堆在 cache 里
        try:
            Path(str(jar)).unlink()
        except Exception:  # noqa: BLE001
            pass
        return f"已安装 {label} {ver}（{mcver}）{extra}".rstrip()

    LOADER_ID_NAMES = {"fabric": "Fabric", "forge": "Forge", "neoforge": "NeoForge",
                       "quilt": "Quilt", "optifine": "OptiFine", "liteloader": "LiteLoader"}

    def _canonical_ver_id(self, mcver, sel, ver):
        """统一命名：版本号-加载器名_加载器版本号，例如 1.21.8-Forge_58.0.0"""
        return f"{mcver}-{self.LOADER_ID_NAMES.get(sel, sel)}_{ver}"

    def _rename_version_dir(self, old, mcver, sel, ver, use_custom=True):
        """安装器生成的版本目录改名成 版本号-加载器_加载器版本，
        并同步 json 文件名/id 与 <同名>.jar。失败时保持原名。"""
        import json
        vdir = paths.versions_dir()
        auto = self._canonical_ver_id(mcver, sel, ver)
        target = self._target_vname(mcver, auto) if use_custom else auto
        if old == target or target == mcver:
            return old
        src, dst = vdir / old, vdir / target
        if not src.is_dir() or dst.exists():
            return old
        try:
            os.rename(str(src), str(dst))
        except OSError:
            return old
        old_json = dst / f"{old}.json"
        if old_json.exists():
            try:
                data = json.loads(old_json.read_text(encoding="utf-8"))
                data["id"] = target
                new_json = dst / f"{target}.json"
                new_json.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
                old_json.unlink()
            except Exception:  # noqa: BLE001
                pass
        old_jar = dst / f"{old}.jar"
        if old_jar.exists():
            try:
                old_jar.replace(dst / f"{target}.jar")
            except OSError:
                pass
        # 上次选中的版本被改名了：跟着改，否则下次启动就找不到这个版本
        try:
            if str(self.cfg.get("lastVersion") or "") == str(old):
                self.cfg.set("lastVersion", target)
                self.cfg.save()
        except Exception:  # noqa: BLE001
            pass
        return target

    def _find_loader_dir(self, before, marker):
        """在新增版本目录中找出含 marker 的加载器版本文件夹名。"""
        vdir = paths.versions_dir()
        for d in vdir.iterdir():
            if d.is_dir() and d.name not in before and marker in d.name:
                return d.name
        return None

    def _finalize_standalone(self, fid, mcver, base_was_absent):
        """对齐 PCL2 的独立版本结构：
        - 加载器版本 json 若继承原版，则合并父版本 libraries/arguments 等为独立 json
        - 把原版客户端 jar 复制为 <fid>.jar 放进加载器版本文件夹（Forge 的 jar 常留在原版文件夹）
        - 若原版文件夹是本次安装新建的，删除它，versions 里只留加载器版本
        """
        import shutil
        vdir = paths.versions_dir()
        fdir = vdir / fid
        if not fdir.is_dir():
            return
        fjson = fdir / f"{fid}.json"
        if not fjson.exists():
            return
        try:
            vj = json.loads(fjson.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return
        base_dir = vdir / mcver
        # 1) 客户端 jar：复制到加载器版本文件夹
        base_jar = base_dir / f"{mcver}.jar"
        if base_jar.exists() and not (fdir / f"{fid}.jar").exists():
            try:
                shutil.copy2(base_jar, fdir / f"{fid}.jar")
            except Exception:  # noqa: BLE001
                pass
        # 2) 继承版本 → 独立 json
        inherits = vj.get("inheritsFrom")
        if inherits:
            bj_path = vdir / inherits / f"{inherits}.json"
            if bj_path.exists():
                try:
                    bj = json.loads(bj_path.read_text(encoding="utf-8"))
                except Exception:  # noqa: BLE001
                    bj = None
                if bj:
                    seen = set()
                    libs = []
                    for lib in list(bj.get("libraries", [])) + list(vj.get("libraries", [])):
                        name = lib.get("name") or lib.get("url") or ""
                        key = name
                        if lib.get("natives"):
                            key = name + ":natives"
                        elif lib.get("classifiers"):
                            key = name + ":" + "+".join(sorted(lib["classifiers"]))
                        if key in seen:
                            continue
                        seen.add(key)
                        libs.append(lib)
                    vj["libraries"] = libs
                    vj.pop("inheritsFrom", None)
                    # 合并 arguments（原版 json 的 jvm/game 参数并入，否则 fabric/quilt 版本缺 -cp 与启动参数）
                    aj = vj.get("arguments")
                    bj_args = bj.get("arguments")
                    if isinstance(aj, dict) and isinstance(bj_args, dict):
                        for sec in ("jvm", "game"):
                            cur = list(aj.get(sec, []))
                            seen = {json.dumps(x, sort_keys=True, ensure_ascii=False) for x in cur}
                            for x in list(bj_args.get(sec, [])):
                                k = json.dumps(x, sort_keys=True, ensure_ascii=False)
                                if k not in seen:
                                    seen.add(k)
                                    cur.append(x)
                            aj[sec] = cur
                    for k in ("assetIndex", "assets", "javaVersion",
                              "downloads", "logging"):
                        if k not in vj and bj.get(k) is not None:
                            vj[k] = bj[k]
                    try:
                        fjson.write_text(json.dumps(vj, ensure_ascii=False, indent=2),
                                         encoding="utf-8")
                    except Exception:  # noqa: BLE001
                        pass
        # 3) 删除本次新建的原版文件夹（只删安装过程新建的，不碰用户已有版本）
        if base_was_absent and base_dir.is_dir():
            try:
                shutil.rmtree(base_dir, ignore_errors=True)
            except Exception:  # noqa: BLE001
                pass

    def _loader_install_done(self, pd, result):
        msg = result.get("msg") if isinstance(result, dict) else str(result)
        vids = result.get("vids") if isinstance(result, dict) else []
        try:
            pd.close()
        except Exception:  # noqa: BLE001
            pass
        self._loader_msg.configure(text=str(msg), fg=ACCENT)
        if vids:
            self._select_version_everywhere(vids[0])
        # 装完就离开「下载模组加载器」页，回到版本列表，别把用户搁在这个页面上
        try:
            self.show_page("home")
            self._populate_version_tabs()
        except Exception:  # noqa: BLE001
            pass
        messagebox.showinfo("安装完成", str(msg), parent=self._visible_parent())

    def _loader_install_err(self, pd, e):
        try:
            pd.close()
        except Exception:  # noqa: BLE001
            pass
        self._loader_msg.configure(text=f"安装失败：{e}", fg=ERR)
        messagebox.showerror("安装失败", str(e), parent=self._visible_parent())

    # ---------------- 首页(原版游戏页)
    def _build_home(self):
        home = self.tab_home
        hrow = tk.Frame(home, bg=BG)
        hrow.pack(fill="x", padx=14, pady=(12, 4))
        tk.Label(hrow, text="最新版本", font=(FONT, 16, "bold"), fg=FG, bg=BG).pack(side="left")
        cards = tk.Frame(home, bg=BG)
        cards.pack(fill="x", padx=14)
        self.home_release = self._card(cards, "最近发布的正式版", "…")
        self.home_snapshot = self._card(cards, "最近发布的测试版(预览版)", "…")
        cat = tk.Frame(home, bg=BG)
        cat.pack(fill="x", padx=14, pady=(10, 2))
        tk.Label(cat, text="版本分类：", font=(FONT, 11, "bold"), fg=FG, bg=BG).pack(side="left")
        self.cat_btns = {}
        for key, label in VERSION_TABS:
            b = tk.Button(cat, text=label, font=(FONT, 10), bg=PANEL2, fg=FG,
                          activebackground="#2f3641", activeforeground=FG, relief="flat",
                          padx=14, pady=4, command=lambda k=key: self._switch_cat_key(k))
            b.pack(side="left", padx=(6, 0))
            self.cat_btns[key] = b
        self.cat_btns["release"].configure(bg=ACCENT_DARK, fg="#ffffff")
        info = tk.Frame(home, bg=BG)
        info.pack(anchor="w", padx=14, pady=(6, 2))
        self.home_info = tk.Label(info, text="正在加载版本清单…", font=(FONT, 10), fg=FG_DIM, bg=BG, justify="left")
        self.home_info.pack(anchor="w")

    def _bind_all_click(self, w, fn):
        """整块区域可点（Tkinter 事件不冒泡，子组件要逐个绑）"""
        try:
            w.configure(cursor="hand2")
            w.bind("<Button-1>", lambda e: fn())
        except Exception:  # noqa: BLE001
            pass
        for c in w.winfo_children():
            self._bind_all_click(c, fn)

    def _card(self, parent, title, text):
        card = tk.Frame(parent, bg=PANEL, width=400, height=150, highlightbackground=PANEL2, highlightthickness=1)
        card.pack(side="left", padx=(0, 10))
        card.pack_propagate(False)
        tk.Label(card, text=title, font=(FONT, 10), fg=FG_DIM, bg=PANEL).pack(anchor="w", padx=12, pady=(10, 0))
        card.ver_label = tk.Label(card, text=text, font=("Segoe UI", 18, "bold"), fg=ACCENT, bg=PANEL)
        card.ver_label.pack(anchor="w", padx=12, pady=(4, 2))
        card.date_label = tk.Label(card, text="", font=(FONT, 9), fg=FG_DIM, bg=PANEL)
        card.date_label.pack(anchor="w", padx=12)
        card.vid = None
        # 不再提供「下载」按钮：点卡片等同于点下面版本列表的版本行 → 跳到加载器下载设置页
        tk.Label(card, text="点卡片进入下载设置 →", font=(FONT, 9), fg=FG_DIM, bg=PANEL).pack(
            anchor="w", padx=12, pady=(8, 0))
        self._bind_all_click(card, lambda: self._open_loader_for(card.vid) if card.vid else None)
        return card

    # ---------------- 版本分栏(正式/预览/远古/愚人节)
    def _build_version_tab(self, parent, key, label):
        top = tk.Frame(parent, bg=BG)
        top.pack(fill="x", padx=10, pady=(10, 4))
        tk.Label(top, text="搜索名称:", font=(FONT, 10), fg=FG, bg=BG).pack(side="left")
        e_name = ttk.Entry(top, width=22, font=(FONT, 10))
        e_name.pack(side="left", padx=(4, 10))
        ttk.Button(top, text="搜索", command=lambda: self.refresh_version_tab(key)).pack(side="left", padx=(0, 6))
        ttk.Button(top, text="重置条件", command=lambda: self.reset_filters(key)).pack(side="left")
        self.filters[(key, "name")] = e_name
        body = tk.Frame(parent, bg=BG)
        body.pack(fill="both", expand=True, padx=10, pady=6)
        cols = ("版本号", "类型", "发布时间", "Java", "状态")
        tree = ttk.Treeview(body, columns=cols, show="headings", height=12)
        for c in cols:
            tree.heading(c, text=c)
            tree.column(c, width=200 if c == "版本号" else 100, anchor="w")
        tree.column("发布时间", width=120)
        sb = ttk.Scrollbar(body, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=sb.set)
        tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        tree.bind("<<TreeviewSelect>>", lambda e: self._on_tree_select(key, tree))
        self.trees[key] = tree
        bottom = tk.Frame(parent, bg=BG)
        bottom.pack(fill="x", padx=10, pady=(0, 10))
        self.dl_btn[key] = ttk.Button(bottom, text="下载", width=8, command=lambda: self.download_selected_version(key))
        self.dl_btn[key].pack(side="left")

    def _on_tree_select(self, key, tree):
        sel = tree.selection()
        if sel:
            vid = tree.item(sel[0], "values")[0]
            self.selected[key] = vid
            # 点击版本行 → 跳转到加载器安装页(下载设置)，自动填版本并查询
            self._open_loader_for(vid)

    def _open_loader_for(self, vid):
        self.ver_var.set(vid)
        self._name_edited = False
        self._sync_ver_name()
        self.show_page("loader")
        self._loader_query()

    # ---------------- 内容分栏(模组/整合包/数据包/资源包/光影)
    def _build_content_tab(self, parent, key, label):
        top = tk.Frame(parent, bg=BG)
        top.pack(fill="x", padx=10, pady=(10, 4))
        tk.Label(top, text="搜索名称:", font=(FONT, 10), fg=FG, bg=BG).pack(side="left")
        e_name = ttk.Entry(top, width=16, font=(FONT, 10))
        e_name.pack(side="left", padx=(4, 8))
        for text, combo in (("版本", "gamever"), ("来源", "source"), ("类型", "ctype")):
            tk.Label(top, text=text + ":", font=(FONT, 10), fg=FG, bg=BG).pack(side="left")
            c = ttk.Combobox(top, width=10, state="readonly", font=(FONT, 10))
            if combo == "source":
                c.configure(values=["全部", "CurseForge", "Modrinth"])
            c.set("全部")
            c.pack(side="left", padx=(4, 8))
            self.filters[(key, combo)] = c
        ttk.Button(top, text="搜索", command=lambda: self.search_content(key)).pack(side="left", padx=(0, 6))
        ttk.Button(top, text="重置条件", command=lambda: self.reset_filters(key)).pack(side="left")
        self.filters[(key, "name")] = e_name
        tk.Label(parent, text="提示：开启版本隔离时，在「版本」选择目标版本后，内容会安装到 .minecraft\\versions\\<版本>\\对应目录；选择「全部」则安装到共享目录。",
                 font=(FONT, 9), fg=FG_DIM, bg=BG).pack(anchor="w", padx=10)
        body = tk.Frame(parent, bg=BG)
        body.pack(fill="both", expand=True, padx=10, pady=6)
        canvas = tk.Canvas(body, bg=BG, highlightthickness=0)
        sb = ttk.Scrollbar(body, orient="vertical", command=canvas.yview)
        inner = tk.Frame(canvas, bg=BG)
        canvas.configure(yscrollcommand=sb.set)
        canvas.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        win_id = canvas.create_window((0, 0), window=inner, anchor="nw")
        inner.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda e: canvas.itemconfigure(win_id, width=e.width))
        self.content_canvas[key] = canvas
        self.content_inner[key] = inner
        self.page_state[key] = {"cur": 1, "per": self.ui_per, "total": 1}
        self._render_content_cards(key)
        # 分页栏（右下角页码）
        pagebar = tk.Frame(parent, bg=BG)
        pagebar.pack(fill="x", padx=10, pady=(0, 2))
        self.page_label[key] = tk.StringVar(value="")
        tk.Label(pagebar, textvariable=self.page_label[key], font=(FONT, 9), fg=FG_DIM, bg=BG).pack(side="left")
        pr = tk.Frame(pagebar, bg=BG)
        pr.pack(side="right")
        self.page_prev[key] = ttk.Button(pr, text="◀ 上一页", width=8,
                                         command=lambda k=key: self._page_go(k, -1))
        self.page_prev[key].pack(side="left", padx=(0, 6))
        self.page_cur[key] = tk.Label(pr, text="1 / 1", font=(FONT, 9), fg=FG, bg=BG)
        self.page_cur[key].pack(side="left", padx=4)
        self.page_next[key] = ttk.Button(pr, text="下一页 ▶", width=8,
                                         command=lambda k=key: self._page_go(k, 1))
        self.page_next[key].pack(side="left", padx=(6, 0))
        bottom = tk.Frame(parent, bg=BG)
        bottom.pack(fill="x", padx=10, pady=(0, 10))
        if key == "modpack":
            ttk.Button(bottom, text="安装已有整合包…", command=self.install_modpack_file).pack(side="left", padx=(0, 8))
            self.instances_frame = tk.LabelFrame(bottom, text="已安装整合包", bg=BG, fg=ACCENT)
            self.instances_frame.pack(fill="x", pady=(8, 0))
            self._build_instances_area()
        else:
            tk.Label(bottom, text="搜索后点卡片右侧「下载」按钮安装到对应目录",
                     font=(FONT, 9), fg=FG_DIM, bg=BG).pack(side="left")

    def _build_instances_area(self):
        for w in self.instances_frame.winfo_children():
            w.destroy()
        if not self.instances:
            tk.Label(self.instances_frame, text="还没有安装整合包。可点击上方「安装已有整合包」选择 .mrpack/.zip 文件，或在搜索结果中下载整合包。",
                     font=(FONT, 9), fg=FG_DIM, bg=BG).pack(anchor="w", padx=8, pady=4)
            return
        itree = ttk.Treeview(self.instances_frame, columns=("名称", "游戏版本", "目录"), show="headings", height=4)
        for c, wd in (("名称", 160), ("游戏版本", 100), ("目录", 420)):
            itree.heading(c, text=c)
            itree.column(c, width=wd, anchor="w")
        for inst in self.instances:
            itree.insert("", "end", values=(inst.get("name", ""), inst.get("mc", ""), inst.get("dir", "")))
        itree.pack(side="left", fill="x", expand=True, padx=8, pady=4)
        btns = tk.Frame(self.instances_frame, bg=BG)
        btns.pack(side="left", padx=8)

        def sel_inst():
            s = itree.selection()
            if not s:
                return None
            iid = itree.item(s[0], "values")
            for inst in self.instances:
                if inst.get("dir") == iid[2]:
                    return inst
            return None

        ttk.Button(btns, text="启动", style="Accent.TButton", command=lambda: self.launch_instance(sel_inst())).pack(pady=2)
        ttk.Button(btns, text="设置", command=lambda: self._open_instance_settings(sel_inst())).pack(pady=2)
        ttk.Button(btns, text="打开文件夹", command=lambda: self._open_instance_dir(sel_inst())).pack(pady=2)
        ttk.Button(btns, text="删除", command=lambda: self.remove_instance(sel_inst())).pack(pady=2)

    def _open_instance_dir(self, inst):
        if not inst or not inst.get("dir"):
            return
        try:
            os.startfile(str(inst["dir"]))
        except Exception as e:  # noqa: BLE001
            messagebox.showerror("错误", f"打不开文件夹：{e}", parent=self._visible_parent())

    def _open_instance_settings(self, inst):
        """整合包实例的版本设置：Mod 管理 / 存档都落在整合包自己的目录。"""
        if not inst:
            return
        vid = str(inst.get("vid") or "")
        if not vid or not (paths.versions_dir() / vid / f"{vid}.json").exists():
            vid = self._register_modpack_version(inst) or ""
            if vid:
                self.cfg.set("instances", self.instances)
                self.cfg.save()
        if not vid:
            messagebox.showwarning("提示", "这个整合包还没对应到游戏版本，请先在启动页选好底层版本。",
                                   parent=self._visible_parent())
            return
        VersionSettings(self._visible_parent(), self, vid, splash=getattr(self, "splash", None))

    # ---------------- 设置
    def _build_settings(self):
        s = self.tab_settings
        canvas = tk.Canvas(s, bg=BG, highlightthickness=0, bd=0)
        sb = ttk.Scrollbar(s, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=sb.set)
        canvas.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self._settings_canvas = canvas
        holder = tk.Frame(canvas, bg=BG)
        frm = tk.Frame(holder, bg=BG)
        self._settings_inner = frm
        win_id = canvas.create_window((0, 0), window=holder, anchor="nw")

        def _sync(_e=None):
            canvas.configure(scrollregion=canvas.bbox("all"))
            canvas.itemconfigure(win_id, width=canvas.winfo_width())

        holder.bind("<Configure>", _sync)
        canvas.bind("<Configure>", _sync)
        canvas.bind("<MouseWheel>", self._settings_wheel)

        frm.pack(fill="both", expand=True, padx=18, pady=14)
        # 界面语言
        lfl = tk.LabelFrame(frm, text="界面语言", bg=BG, fg=ACCENT)
        lfl.pack(fill="x", pady=(0, 12))
        lrow = tk.Frame(lfl, bg=BG)
        lrow.pack(fill="x", pady=2)
        self.lang_var = tk.StringVar(value=i18n.label())
        self.lang_box = ttk.Combobox(lrow, textvariable=self.lang_var, state="readonly",
                                     width=24, font=(FONT, 10),
                                     values=[native for _, native, _ in i18n.LANGUAGES])
        self.lang_box.pack(side="left")
        self.lang_box.bind("<<ComboboxSelected>>", self._lang_changed)
        tk.Label(lrow, text="共 14 种语言，切换后重启 MCL 完整生效",
                 font=(FONT, 9), fg=FG_DIM, bg=BG).pack(side="left", padx=(10, 0))
        # 版本与更新
        lfu = tk.LabelFrame(frm, text="版本与更新", bg=BG, fg=ACCENT)
        lfu.pack(fill="x", pady=(0, 12))
        urow = tk.Frame(lfu, bg=BG)
        urow.pack(fill="x", pady=2)
        tk.Label(urow, text=f"当前版本：正式版 {MCL_VERSION}（构建 {MCL_BUILD}）",
                 font=(FONT, 10), fg=FG, bg=BG).pack(side="left")
        self.update_btn = ttk.Button(urow, text="检查更新", command=self.check_update_now)
        self.update_btn.pack(side="left", padx=(12, 0))
        self.update_check_var = tk.BooleanVar(value=bool(self.cfg.get("updateCheck", True)))
        ttk.Checkbutton(urow, text="启动时检查更新", variable=self.update_check_var,
                        command=self._toggle_update_check).pack(side="left", padx=(12, 0))
        self.game_upd_var = tk.BooleanVar(value=bool(self.cfg.get("gameUpdateCheck", True)))
        ttk.Checkbutton(urow, text="提醒 Minecraft 新版本", variable=self.game_upd_var,
                        command=self._toggle_game_update).pack(side="left", padx=(12, 0))
        tk.Label(lfu, text="Minecraft 官方发布新的正式版或快照时，启动会弹「发现新的 Minecraft 版本」窗口（可忽略）。\n"
                           "启动器自身的更新信息来自 MCL.exe 旁边的 update.json（没有才去查 GitHub Release）。",
                 font=(FONT, 9), fg=FG_DIM, bg=BG, justify="left").pack(anchor="w")
        # JDK
        lf = tk.LabelFrame(frm, text="Java / JDK 管理（存放于 MCL\\JDK\\JDK8~25）", bg=BG, fg=ACCENT)
        lf.pack(fill="x", pady=(0, 12))
        self.jdk_status = {}
        for ver in java.SUPPORTED_JDK:
            row = tk.Frame(lf, bg=BG)
            row.pack(fill="x", pady=2)
            var = tk.StringVar(value="未安装")
            tk.Label(row, text=f"JDK{ver}", font=(FONT, 10, "bold"), fg=FG, bg=BG, width=8).pack(side="left")
            tk.Label(row, textvariable=var, font=(FONT, 9), fg=FG_DIM, bg=BG, width=18).pack(side="left")
            b = ttk.Button(row, text="安装/更新", command=lambda v=ver: self.install_one_jdk(v))
            b.pack(side="left")
            self.jdk_status[ver] = (var, b)
        ttk.Button(lf, text="下载全部所需 JDK（8/17/21/25）", command=self.install_all_jdks).pack(anchor="w", pady=(6, 2))
        # 内存
        lf2 = tk.LabelFrame(frm, text="内存分配", bg=BG, fg=ACCENT)
        lf2.pack(fill="x", pady=(0, 12))
        self.mem_auto_var = tk.BooleanVar(value=bool(self.cfg.get("memoryAuto", True)))
        ttk.Checkbutton(lf2, text="自动分配内存", variable=self.mem_auto_var,
                        command=self._mem_auto_changed).pack(anchor="w", pady=2)
        row = tk.Frame(lf2, bg=BG)
        row.pack(anchor="w", pady=2)
        tk.Label(row, text="手动内存(MB):", font=(FONT, 9), fg=FG, bg=BG).pack(side="left")
        self.mem_spin = ttk.Spinbox(row, from_=256, to=65536, increment=256, width=10, font=(FONT, 10))
        self.mem_spin.set(self.cfg.get("memoryMB", 4096))
        self.mem_spin.pack(side="left", padx=(6, 4))
        self.mem_spin.bind("<Return>", self._spin_save)
        self.mem_spin.bind("<FocusOut>", self._spin_save)
        tk.Label(row, text="可点箭头、输入后回车、或滚轮直接调节；自动分配按总内存计算",
                 font=(FONT, 9), fg=FG_DIM, bg=BG).pack(side="left")
        # 版本隔离
        lf2b = tk.LabelFrame(frm, text="版本隔离", bg=BG, fg=ACCENT)
        lf2b.pack(fill="x", pady=(0, 12))
        self.iso_var = tk.BooleanVar(value=bool(self.cfg.get("versionIsolation", True)))
        ttk.Checkbutton(lf2b, text="开启版本隔离（推荐）：存档放在 .minecraft\\versions\\<版本> 文件夹，每个版本独立",
                        variable=self.iso_var).pack(anchor="w", pady=2)
        # 参数
        lf3 = tk.LabelFrame(frm, text="启动参数", bg=BG, fg=ACCENT)
        lf3.pack(fill="x", pady=(0, 12))
        tk.Label(lf3, text="额外 JVM 参数:", font=(FONT, 9), fg=FG, bg=BG).pack(anchor="w")
        self.jvm_entry = ttk.Entry(lf3, width=90, font=(FONT, 9))
        self.jvm_entry.insert(0, self.cfg.get("jvmArgs", ""))
        self.jvm_entry.pack(anchor="w", pady=2)
        tk.Label(lf3, text="窗口分辨率(可选，如 1280x720):", font=(FONT, 9), fg=FG, bg=BG).pack(anchor="w", pady=(4, 0))
        self.res_entry = ttk.Entry(lf3, width=20, font=(FONT, 9))
        self.res_entry.insert(0, self.cfg.get("resolution", ""))
        self.res_entry.pack(anchor="w", pady=2)
        # 网络与账号设置
        lf4 = tk.LabelFrame(frm, text="账号与网络", bg=BG, fg=ACCENT)
        lf4.pack(fill="x", pady=(0, 12))
        rows = [
            ("微软登录 Client ID", "msClientId", self.cfg.get("msClientId", "c36a9fb6-4f2a-41ff-90bd-ae7cc92031eb")),
            ("第三方登录服务器", "authServer", self.cfg.get("authServer", "https://littleskin.cn/api/yggdrasil")),
            ("更新清单地址（update.json 的直链，留空则用 exe 旁的 update.json）", "updateUrl", self.cfg.get("updateUrl", "")),
        ]
        self.setting_entries = {}
        for label, key, val in rows:
            tk.Label(lf4, text=label + ":", font=(FONT, 9), fg=FG, bg=BG).pack(anchor="w", pady=(2, 0))
            e = ttk.Entry(lf4, width=70, font=(FONT, 9))
            e.insert(0, val)
            e.pack(anchor="w", pady=2)
            self.setting_entries[key] = e
        # CurseForge API 密钥（可选：不填也能用，默认走 PCL 同款免密钥镜像）
        tk.Label(lf4, text="CurseForge API 密钥(可不填，默认走 PCL 同款镜像):", font=(FONT, 9), fg=FG, bg=BG).pack(anchor="w", pady=(2, 0))
        krow = tk.Frame(lf4, bg=BG)
        krow.pack(anchor="w", pady=2)
        ke = ttk.Entry(krow, width=56, font=(FONT, 9))
        ke.insert(0, self.cfg.get("curseforgeKey", ""))
        ke.pack(side="left", padx=(0, 6))
        ttk.Button(krow, text="申请密钥", command=self._open_curse_key_page).pack(side="left")
        self.setting_entries["curseforgeKey"] = ke
        tk.Label(lf4, text="不填也可以：CurseForge 搜索/下载默认走 PCL 2 同款的国内镜像（mod.mcimirror.top），免密钥全文搜索。\n"
                           "如镜像不稳定，可在 https://console.curseforge.com 免费申请密钥填入，自动切换回官方 API。",
                 font=(FONT, 9), fg=FG_DIM, bg=BG, justify="left").pack(anchor="w", pady=(2, 0))

    def _open_curse_key_page(self):
        import webbrowser
        webbrowser.open("https://console.curseforge.com")
        # 游戏目录
        lf4b = tk.LabelFrame(frm, text="游戏目录（下载/运行的位置，默认 MCL 旁的 .minecraft）", bg=BG, fg=ACCENT)
        lf4b.pack(fill="x", pady=(0, 12))
        grow = tk.Frame(lf4b, bg=BG)
        grow.pack(anchor="w", pady=2)
        self.game_dir_var = tk.StringVar(value=str(paths.game_dir()))
        gde = ttk.Entry(grow, textvariable=self.game_dir_var, width=70, font=(FONT, 9))
        gde.pack(side="left", padx=(0, 6))
        ttk.Button(grow, text="浏览…", command=self._browse_game_dir).pack(side="left")
        tk.Label(lf4b, text="选择一个空文件夹或已有 Minecraft 目录后点「保存设置」，重启启动器生效；\n新位置会自动创建 versions / libraries / assets，原位置的版本不会自动迁移。",
                 font=(FONT, 9), fg=FG_DIM, bg=BG, justify="left").pack(anchor="w", pady=(4, 0))
        # 下载结果总页数
        lf4c = tk.LabelFrame(frm, text="下载页总页数", bg=BG, fg=ACCENT)
        lf4c.pack(fill="x", pady=(0, 12))
        prow = tk.Frame(lf4c, bg=BG)
        prow.pack(anchor="w", pady=2)
        tk.Label(prow, text="一共多少页:", font=(FONT, 9), fg=FG, bg=BG).pack(side="left")
        self.page_spin = ttk.Spinbox(prow, from_=128, to=4096, increment=128, width=10, font=(FONT, 10))
        self.page_spin.set(int(self.cfg.get("pageSize", 256)))
        self.page_spin.pack(side="left", padx=(6, 4))
        self.page_spin.bind("<Return>", self._page_spin_save)
        self.page_spin.bind("<FocusOut>", self._page_spin_save)
        tk.Label(prow, text="下载列表总共显示多少页（128~4096 页），每页最多显示 20 条",
                 font=(FONT, 9), fg=FG_DIM, bg=BG).pack(side="left")
        # 工具
        lf5 = tk.LabelFrame(frm, text="工具", bg=BG, fg=ACCENT)
        lf5.pack(fill="x")
        ttk.Button(lf5, text="刷新版本清单", command=self.reload_manifest).pack(side="left", padx=6, pady=6)
        ttk.Button(lf5, text="打开游戏目录(.minecraft)", command=self.open_game_dir).pack(side="left", padx=6, pady=6)
        ttk.Button(lf5, text="打开启动器目录(MCL)", command=self.open_mcl_dir).pack(side="left", padx=6, pady=6)
        ttk.Button(lf5, text="保存设置", command=self.save_settings).pack(side="left", padx=6, pady=6)

    # ================================================================ 数据加载
    def _heartbeat(self):
        import logging
        logging.getLogger("mcl.ui").info("heartbeat ok")
        self.root.after(10000, self._heartbeat)

    def _load_manifest_async(self):
        self.set_status("正在加载版本清单…")
        q = run_async(mf.fetch_manifest, on_done=self._manifest_loaded, on_error=self._manifest_err)
        poll_queue(self.root, q, self._manifest_loaded, self._manifest_err)

    def _manifest_err(self, e):
        self.manifest_ready = False
        import logging
        logging.getLogger("mcl.ui").error("版本清单加载失败: %s", e)
        self.set_status(f"版本清单加载失败: {e}（可点设置→刷新版本清单重试）")

    def _manifest_loaded(self, man):
        self.manifest = man
        self.manifest_ready = True
        self.set_status("版本清单已加载")
        self._populate_version_tabs()
        self._fill_home()
        self._fill_game_version_options()
        self._check_new_game_version()

    def _check_new_game_version(self):
        """对齐 PCL2：清单里出现比上次更新/更晚的正式版或预览版时，弹「发现新版本」提示。"""
        try:
            latest = self.manifest.get("latest") or {}
            rel = mf.latest_release(self.manifest)
            snap = mf.latest_snapshot(self.manifest)
        except Exception:  # noqa: BLE001
            return
        rel_id = str((rel or {}).get("id") or latest.get("release") or "")
        snap_id = str((snap or {}).get("id") or latest.get("snapshot") or "")
        if not (rel_id or snap_id):
            return
        seen_rel = str(self.cfg.get("mcSeenRelease") or "")
        seen_snap = str(self.cfg.get("mcSeenSnapshot") or "")
        ignored = str(self.cfg.get("ignoredMcVersion") or "")
        fresh = []
        # 第一次运行只记录，不打扰
        if rel_id and seen_rel and rel_id != seen_rel and rel_id != ignored:
            fresh.append(rel)
        if snap_id and seen_snap and snap_id != seen_snap and snap_id != ignored:
            fresh.append(snap)
        try:
            self.cfg.set("mcSeenRelease", rel_id or seen_rel)
            self.cfg.set("mcSeenSnapshot", snap_id or seen_snap)
            self.cfg.save()
        except Exception:  # noqa: BLE001
            pass
        if not fresh:
            return
        # 一次只提示一个：取最新发布的那一个（对齐 PCL2，弹窗里只列一条）
        fresh.sort(key=lambda v: str(v.get("releaseTime") or ""), reverse=True)
        fresh = fresh[:1]
        if not self.cfg.get("gameUpdateCheck", True):
            return

        def show():
            try:
                self.game_update_dialog = GameUpdateDialog(
                    self.root, fresh, on_goto=self.goto_version_for_download,
                    on_ignore=self._ignore_mc_versions)
            except tk.TclError:
                pass

        try:
            self.root.after(1600, show)  # 等启动页出来再弹，免得盖住界面初始化
        except tk.TclError:
            pass

    def _ignore_mc_versions(self, items):
        """忽略这些游戏版本：记下 id，下次不再为它弹窗。"""
        try:
            last = (items or [{}])[-1]
            self.cfg.set("ignoredMcVersion", str(last.get("id") or ""))
            self.cfg.save()
        except Exception:  # noqa: BLE001
            pass

    def goto_version_for_download(self, vid):
        """弹窗里点「下载这个版本」：跳到下载页定位到它，然后直接开始下载。"""
        t = content.effective_type({}, vid)
        if t in ("release", "snapshot", "april"):
            key = t
        elif t in ("old_beta", "old_alpha"):
            key = "old"
        else:
            key = "release"
        try:
            self.show_page("home")
            self._switch_cat_key(key)
        except Exception:  # noqa: BLE001
            pass
        try:
            combo = self.filters.get((key, "vtype"))
            if combo is not None:
                combo.set("全部")
            ent = self.filters.get((key, "name"))
            if ent is not None:
                ent.delete(0, "end")
                ent.insert(0, vid)
            self.refresh_version_tab(key)
            tree = self.trees.get(key)
            if tree is not None:
                for iid in tree.get_children():
                    if tree.set(iid, "版本号") == vid:
                        tree.selection_set(iid)
                        tree.see(iid)
                        break
            self.selected[key] = vid
            self.set_status(f"正在下载 {vid}…")
        except Exception as exc:  # noqa: BLE001
            self.set_status(f"定位版本失败：{exc}")
            return
        self.download_version(vid)

    def _populate_version_tabs(self):
        for key, _label in VERSION_TABS:
            self._fill_filter_combos(key)
            self.refresh_version_tab(key)

    def _fill_filter_combos(self, key):
        if not self.manifest_ready:
            return
        fam = self.filters.get((key, "family"))
        if fam:
            fams = ["全部"] + mf.distinct_families(self.manifest, key, limit=30)
            fam.configure(values=fams)
        src = self.filters.get((key, "source"))
        if src:
            src.configure(values=["全部", "Mojang(官方)"])
        vtype = self.filters.get((key, "vtype"))
        if vtype:
            opts = {"release": ["全部", "release"],
                    "snapshot": ["全部", "snapshot"],
                    "old": ["全部", "old_alpha", "old_beta"],
                    "april": ["全部", "愚人节"]}.get(key, ["全部"])
            vtype.configure(values=opts)

    def _fill_home(self):
        rel = mf.latest_release(self.manifest)
        snap = mf.latest_snapshot(self.manifest)
        for card, entry in ((self.home_release, rel), (self.home_snapshot, snap)):
            if entry:
                card.vid = entry.get("id")
                card.ver_label.config(text=entry.get("id"))
                card.date_label.config(text=f"发布于 {entry.get('releaseTime', '')[:10]}")
        total = len(mf.list_versions(self.manifest))
        self.home_info.config(
            text=f"版本清单共 {total} 个版本 · 正式版 {len(mf.versions_by_tab(self.manifest, 'release'))} 个 · "
                 f"预览版 {len(mf.versions_by_tab(self.manifest, 'snapshot'))} 个 · "
                 f"远古版 {len(mf.versions_by_tab(self.manifest, 'old'))} 个 · "
                 f"愚人节版 {len(mf.versions_by_tab(self.manifest, 'april'))} 个\n"
                 f"JDK 状态: {self._jdk_summary()} · 内存: {self._mem_summary()}")

    def _jdk_summary(self):
        installed = [v for v in java.SUPPORTED_JDK if java.is_installed(v)]
        if installed:
            return "已安装 " + "/".join(f"JDK{v}" for v in installed)
        return "未安装 JDK"

    def _mem_summary(self):
        total = java.total_ram_mb()
        auto = java.auto_memory_mb(total)
        return f"总内存 {fmt_mb(total)} · 自动分配 {fmt_mb(auto)}"

    def _fill_game_version_options(self):
        if not self.manifest_ready:
            return
        curated = ["26.3", "26.2", "26.1", "1.21.8", "1.21.4", "1.21.1", "1.20.4", "1.20.1",
                   "1.19.2", "1.18.2", "1.17.1", "1.16.5", "1.15.2", "1.14.4", "1.13.2",
                   "1.12.2", "1.11.2", "1.10.2", "1.9.4", "1.8.9", "1.7.10"]
        for v in mf.list_versions(self.manifest)[:12]:
            if v.get("type") == "release" and v.get("id") not in curated:
                curated.insert(0, v["id"])
        seen, uniq = set(), []
        for v in curated:
            if v not in seen:
                seen.add(v)
                uniq.append(v)
        for key, _ in CONTENT_TABS:
            gv = self.filters.get((key, "gamever"))
            if gv:
                gv.configure(values=["全部"] + uniq)
            ct = self.filters.get((key, "ctype"))
            if ct:
                opts = (["全部"] + [content.LOADER_LABELS.get(o, o) for o in content.LOADER_OPTIONS.get(key, [""]) if o]
                        + content.CATEGORY_OPTIONS.get(key, []))
                ct.configure(values=opts)

    # ================================================================ 版本筛选
    def _filter_values(self, key):
        def val(combo):
            c = self.filters.get((key, combo))
            return c.get() if c else "全部"
        return val

    def refresh_version_tab(self, key):
        if not self.manifest_ready:
            return
        tree = self.trees.get(key)
        if not tree:
            return
        name = (self.filters.get((key, "name")).get() or "").strip().lower()
        family = self._filter_values(key)("family")
        vtype = self._filter_values(key)("vtype")
        rows = mf.versions_by_tab(self.manifest, key)
        shown = 0
        tree.delete(*tree.get_children())
        for v in rows:
            vid = v.get("id", "")
            if name and name not in vid.lower():
                continue
            if family != "全部" and mf.version_family(vid) != family:
                continue
            t = v.get("type", "")
            if vtype != "全部" and vtype == "old_alpha" and t != "old_alpha":
                continue
            if vtype != "全部" and vtype == "old_beta" and t != "old_beta":
                continue
            if vtype == "愚人节" and key != "april":
                continue
            state = "已下载" if install.version_jar_path(vid).exists() else "未下载"
            tree.insert("", "end", values=(vid, VTYPE_CN.get(t, t), v.get("releaseTime", "")[:10], f"约JDK{install.guess_java(vid)}", state))
            shown += 1
            if shown >= 400:
                break
        self.set_status(f"{mf.TAB_NAMES.get(key, '')} 显示 {shown} 个版本（最多显示400个，可缩小条件）")

    def reset_filters(self, key):
        for combo_name in ("family", "source", "vtype", "gamever", "ctype"):
            c = self.filters.get((key, combo_name))
            if c:
                c.set("全部")
        e = self.filters.get((key, "name"))
        if e:
            e.delete(0, "end")
        if key in dict(VERSION_TABS):
            self.refresh_version_tab(key)

    # ================================================================ 内容搜索
    def search_content(self, key):
        """首屏只拉一页（20 条）就出结果，翻到页尾自动增量加载。
        CurseForge 走 PCL 同款镜像，带宽有限，一次要两千条会串行请求几十次、卡几十秒，故改为分批。"""
        if not self.manifest_ready and not self.manifest:
            messagebox.showinfo("提示", "版本清单尚未加载完成，请稍候。", parent=self._visible_parent())
            return
        name = (self.filters.get((key, "name")).get() or "").strip()
        gamever = self._filter_values(key)("gamever")
        source = self._filter_values(key)("source")
        ctype = self._filter_values(key)("ctype")
        loaders = None
        categories = None
        if ctype != "全部":
            loader_key = next((o for o, lab in content.LOADER_LABELS.items() if lab == ctype), None)
            if loader_key:
                loaders = [loader_key]
            else:
                cat = content.CATEGORY_MAP.get(ctype)
                if cat:
                    categories = [cat]
        gvs = None if gamever == "全部" else [gamever]
        source_key = "curseforge" if source == "CurseForge" else (
            "modrinth" if source == "Modrinth" else "both")
        self.result_src[key] = source_key
        ctx = {"ptype": key, "name": name, "gamever": gamever, "gvs": gvs, "ctype": ctype,
               "source": source, "loaders": loaders, "categories": categories,
               "cf_off": 0, "mr_off": 0, "done": False}
        self.search_ctx[key] = ctx
        self.content_loading[key] = False
        cached = self.content_cache.get(self._cache_key(key, ctx))
        if cached and time.time() - cached[0] < 180:
            ctx.update(cached[1])
            self._content_done(key, cached[2], quiet=True)
            self.set_status(f"找到 {len(cached[2])} 条结果（本地缓存，翻到页尾继续加载）")
            return
        self.set_status(f"正在搜索 {name or '热门'}…")
        # 首屏先拉 10 条（镜像单次约 3-4 秒即出结果），返回后再静默补齐整页
        # 首屏条数：有关键词时 10 条；留空是「热门榜」，CF 侧要按下载量全表排序（镜像更慢，
        # 实测资源包 4.2s / 光影 7.3s），先拉 6 条把首屏压到 3-4 秒，剩下的静默补齐
        first = min(10 if (name or "").strip() else 6, self.ui_per)
        q = run_async(lambda: self._fetch_batch(ctx, 0, 0, first))
        poll_queue(self.root, q, lambda res: self._search_ready(key, ctx, res), self._content_err)

    def _fetch_batch(self, ctx, cf_off, mr_off, limit):
        """按当前来源拉一批结果。「全部」时 CurseForge(镜像) 与 Modrinth(官方) 并行，省一段等待。"""
        source = ctx["source"]
        key_ = self.cfg.get("curseforgeKey", "")
        ptype = ctx["ptype"]
        name = ctx["name"]
        gver = ctx["gamever"] if ctx["gvs"] else ""
        cf_hits, mr_hits, err_cf = [], [], None

        def do_cf():
            return content.curse_search(key_, name, ptype, gver, limit=limit, offset=cf_off)

        def do_mr():
            return content.modrinth_search(name, ptype, game_versions=ctx["gvs"],
                                           loaders=ctx["loaders"], categories=ctx["categories"],
                                           limit=limit, offset=mr_off)

        if source == "全部":
            pool = ThreadPoolExecutor(max_workers=2)  # 不同域名，可并行
            try:
                f_cf = pool.submit(do_cf)
                f_mr = pool.submit(do_mr)
                try:
                    cf_hits = f_cf.result()
                except Exception as e:  # noqa: BLE001
                    err_cf = e
                mr_hits = f_mr.result()
            finally:
                pool.shutdown(wait=False)
        elif source == "CurseForge":
            cf_hits = do_cf()
        else:
            mr_hits = do_mr()

        hits = list(cf_hits) + list(mr_hits)
        hits.sort(key=lambda h: -(h.get("downloads") or 0))  # PCL 风格：两平台按下载量混排
        cf_off += len(cf_hits)
        mr_off += len(mr_hits)
        if source == "全部":
            done = (len(cf_hits) < limit or err_cf is not None) and len(mr_hits) < limit
        else:
            done = len(hits) < limit
        return {"hits": hits, "cf_off": cf_off, "mr_off": mr_off, "done": done, "err_cf": err_cf}

    def _cache_key(self, key, ctx):
        return (key, ctx["source"], ctx["name"], ctx["gamever"], ctx["ctype"])

    def _cache_put(self, key, ctx):
        self.content_cache[self._cache_key(key, ctx)] = (
            time.time(),
            {"cf_off": ctx["cf_off"], "mr_off": ctx["mr_off"], "done": ctx["done"]},
            list(self.results.get(key, []))
        )

    def _search_ready(self, key, ctx, res):
        ctx["cf_off"], ctx["mr_off"], ctx["done"] = res["cf_off"], res["mr_off"], res["done"]
        if res.get("err_cf"):
            self.set_status(f"CurseForge 搜索失败({res['err_cf']})，已仅显示 Modrinth 结果")
        self._content_done(key, res["hits"])
        self._cache_put(key, ctx)
        if not ctx["done"] and len(res["hits"]) < self.ui_per:
            # 首屏已出结果，后台静默把这一页补齐，用户不用干等
            self.root.after(30, lambda: self._more_content(key, quiet=True))

    def _more_content(self, key, quiet=False):
        """翻到页尾时补拉下一页，CurseForge 单页约数秒；quiet 时由首屏后台静默补齐。"""
        ctx = self.search_ctx.get(key)
        if not ctx or ctx.get("done") or self.content_loading.get(key):
            self._render_content_cards(key)
            return
        self.content_loading[key] = True
        if not quiet:
            self.set_status("正在加载下一页…（CurseForge 走 PCL 同款镜像，单页约数秒）")
            self._render_content_cards(key)
        q = run_async(lambda: self._fetch_batch(ctx, ctx["cf_off"], ctx["mr_off"], self.ui_per))
        poll_queue(self.root, q,
                   lambda res: self._more_ready(key, ctx, res),
                   lambda e: self._more_err(key, e))

    def _more_ready(self, key, ctx, res):
        self.content_loading[key] = False
        ctx["cf_off"], ctx["mr_off"], ctx["done"] = res["cf_off"], res["mr_off"], res["done"]
        if res.get("err_cf"):
            self.set_status(f"CurseForge 加载失败({res['err_cf']})")
        old = list(self.results.get(key, []))
        hits = self._sort_hits(old + list(res["hits"]))
        self.results[key] = hits
        self._cache_put(key, ctx)
        self._render_content_cards(key)
        self._kick_translate(key, hits)
        self.set_status(f"已加载 {len(hits)} 条" + ("（已到末尾）" if ctx["done"] else ""))

    def _more_err(self, key, e):
        self.content_loading[key] = False
        self.set_status(f"加载下一页失败: {e}，请稍后重试")
        self._render_content_cards(key)

    def _rescan_open_content(self):
        """重新搜索所有当前可见的下载页（模组/整合包/数据包/资源包/光影）"""
        for key, f in self.pages.items():
            if key in dict(CONTENT_TABS):
                try:
                    if f.winfo_ismapped() and f.winfo_viewable():
                        self.search_content(key)
                except Exception:  # noqa: BLE001
                    pass

    def _content_err(self, e):
        # 自动/手动搜索失败都不弹窗打断，仅提示并让用户重试
        self.set_status(f"搜索失败: {e}，请点「搜索」重试")
        self.search_err_shown = True

    def _kick_translate(self, key, hits):
        """模组/资源包/光影列表补中文名：后台批量翻译，回来就就地重绘卡片。
        整合包、数据包按需求不翻译。"""
        if key not in ("mod", "resourcepack", "shader"):
            return
        todo = [h for h in hits
                if (h.get("title") or "").strip() and not h.get("title_zh")
                and h["title"] not in self._zh_busy]
        if not todo:
            return
        titles = [h["title"] for h in todo]
        self._zh_busy.update(titles)

        def work():
            return content.translate_zh_many(titles)

        def done(res):
            self._zh_busy.difference_update(titles)
            got = 0
            for h in todo:
                zh = (res or {}).get(h["title"])
                if zh and zh != h["title"]:
                    h["title_zh"] = zh
                    got += 1
            if not got:
                return
            cv = self.content_canvas.get(key)
            pos = None
            try:
                pos = cv.yview()[0] if cv is not None else None
            except Exception:  # noqa: BLE001
                pos = None
            self._render_content_cards(key)
            if pos is not None:
                try:
                    cv.yview_moveto(pos)  # 补翻译时不要把人滚回顶部
                except Exception:  # noqa: BLE001
                    pass

        def failed(_e):
            self._zh_busy.difference_update(titles)

        q = run_async(work)
        poll_queue(self.root, q, done, failed)

    @staticmethod
    def _sort_hits(hits):
        """两个平台各占一条，混排后按下载量降序（PCL 的热度顺序），翻页也保持同一顺序"""
        return sorted(hits, key=lambda h: -(h.get("downloads") or 0))

    def _content_done(self, key, hits, quiet=False):
        hits = self._sort_hits(hits)
        self.results[key] = hits
        ps = self.page_state.get(key)
        if ps:
            ps["cur"] = 1
        self._render_content_cards(key)
        self._kick_translate(key, hits)
        if not quiet:
            self.set_status(f"找到 {len(hits)} 条结果（翻到页尾自动加载更多）")

    def _bind_card_click(self, widget, key, hit, msg=None):
        """把卡片及其所有子组件绑定点击打开详情（跳过按钮/输入框），
        Tkinter 事件不冒泡，只绑外层 frame 会点不中内部的文字/图标。"""
        try:
            if isinstance(widget, (tk.Button, ttk.Button, ttk.Combobox, tk.Entry, tk.Text)):
                return
            widget.configure(cursor="hand2")
            if msg:
                widget.bind("<Button-1>", lambda e: messagebox.showinfo("提示", msg,
                                                                        parent=self._visible_parent()))
            else:
                widget.bind("<Button-1>", lambda e, hh=hit: self._open_detail(key, hh))
        except Exception:  # noqa: BLE001
            pass
        for ch in widget.winfo_children():
            self._bind_card_click(ch, key, hit, msg=msg)

    def _render_content_cards(self, key):
        inner = self.content_inner.get(key)
        if inner is None:
            return
        for w in inner.winfo_children():
            w.destroy()
        hits = self.results.get(key, [])
        ps = self.page_state.get(key, {"cur": 1, "per": self.ui_per, "total": 1})
        ps["per"] = self.ui_per
        per = self.ui_per
        # 总页数 = 设置里"一共多少页"（默认 256），翻到没有内容时显示提示
        total = max(1, self.page_per)
        cur = min(max(1, ps.get("cur", 1)), total)
        ps["cur"], ps["total"] = cur, total
        if not hits:
            tk.Label(inner, text="搜索名称后显示结果（留空搜索为热门内容）；如加载失败请点「搜索」重试",
                     font=(FONT, 10), fg=FG_DIM, bg=BG).pack(anchor="w", pady=8)
        else:
            start = (cur - 1) * per
            if start >= len(hits):
                if self.content_loading.get(key):
                    tk.Label(inner, text="正在加载下一页…（CurseForge 走镜像，单页约数秒）",
                             font=(FONT, 10), fg=FG_DIM, bg=BG).pack(anchor="w", pady=8)
                else:
                    tk.Label(inner, text="该页暂无更多内容，点「◀ 上一页」返回",
                             font=(FONT, 10), fg=FG_DIM, bg=BG).pack(anchor="w", pady=8)
            for h in hits[start:start + per]:
                card = tk.Frame(inner, bg=PANEL, highlightbackground=PANEL2, highlightthickness=1)
                card.pack(fill="x", pady=4)
                row0 = tk.Frame(card, bg=PANEL)
                row0.pack(fill="x", padx=10, pady=(8, 2))
                icon = tk.Label(row0, text="", bg=PANEL, width=5, height=3)
                icon.pack(side="left", padx=(0, 8))
                fallback = (h.get("title") or "?")[:1].upper()
                ic = h.get("icon_url", "")
                if ic:
                    self._load_card_icon(ic, icon, fallback)
                else:
                    icon.configure(text=fallback, font=(FONT, 16, "bold"),
                                   fg=FG_DIM, bg=PANEL2)
                head = tk.Frame(row0, bg=PANEL)
                head.pack(side="left", fill="x", expand=True)
                en = h.get("title", "")
                zh = h.get("title_zh") or ""
                if zh and zh != en:  # 模组/资源包/光影：中文名（英文原名）
                    title_lbl = tk.Label(head, text=f"{zh}（{en}）", font=(FONT, 11, "bold"), fg=FG,
                                         bg=PANEL, anchor="w", justify="left", wraplength=620)
                else:
                    title_lbl = tk.Label(head, text=en, font=(FONT, 11, "bold"), fg=FG,
                                         bg=PANEL, anchor="w", justify="left", wraplength=620)
                title_lbl.pack(fill="x")
                head.bind("<Configure>",
                          lambda e, a=title_lbl: a.configure(wraplength=max(300, e.width - 12)))
                if h.get("author"):
                    tk.Label(head, text="作者: " + h.get("author", ""), font=(FONT, 8), fg=FG_DIM,
                             bg=PANEL, anchor="w").pack(fill="x")
                loaders_shown = [content.LOADER_LABELS.get(t, t) for t in h.get("loaders", []) if t in KNOWN_LOADERS]
                if loaders_shown:
                    tags = " / ".join(loaders_shown)
                else:
                    pt = h.get("project_type", "")
                    tags = TYPE_CN.get(pt, pt) if pt else ""
                if tags:
                    tk.Label(card, text=tags, font=(FONT, 9), fg=ACCENT, bg=PANEL,
                             anchor="w").pack(fill="x", padx=64)
                desc = (h.get("description") or "").strip()
                if desc:
                    tk.Label(card, text=desc, font=(FONT, 9), fg=FG_DIM, bg=PANEL,
                             anchor="w", justify="left", wraplength=560).pack(fill="x", padx=64)
                # PCL 风格版本显示：全版本 / 最低~ / ~最高 / 最低~最高（所有内容类型通用）
                raw_vers = [str(v) for v in (h.get("versions") or []) if str(v).strip()]
                mc_min, mc_max = self._mc_gv_bounds()
                vers = "版本：" + gv_span_text(raw_vers, mc_min, mc_max)
                tk.Label(card, text=vers, font=(FONT, 9), fg=ACCENT, bg=PANEL,
                         anchor="w", justify="left").pack(fill="x", padx=64, pady=(2, 0))
                row3 = tk.Frame(card, bg=PANEL)
                row3.pack(fill="x", padx=64, pady=(2, 8))
                srcs = h.get("sources") or [h.get("source")]
                src_label = " + ".join("CurseForge" if s == "curseforge" else "Modrinth"
                                       for s in srcs if s)
                info = f"↓{human_num(h.get('downloads', 0))}  ↑{human_time(h.get('date', ''))}   {src_label}"
                tk.Label(row3, text=info, font=(FONT, 9), fg=FG_DIM, bg=PANEL).pack(side="right")
                # 卡片构建完成后统一绑定：点任意位置打开详情（此前绑定过早，子组件未建好导致点标题/描述无反应）
                if h.get("project_id"):
                    card.configure(cursor="hand2")
                    self._bind_card_click(card, key, h)
                else:
                    card.configure(cursor="hand2")
                    self._bind_card_click(card, key, h, msg="该条目暂无详情数据，无法安装")
        # 分页状态
        pv = self.page_prev.get(key)
        pn = self.page_next.get(key)
        if pv is not None and pn is not None:
            pv.configure(state="disabled" if cur <= 1 else "normal")
            pn.configure(state="disabled" if cur >= total else "normal")
        lbl = self.page_cur.get(key)
        if lbl is not None:
            lbl.configure(text=f"{cur} / {total}")
        pgl = self.page_label.get(key)
        if pgl is not None:
            if hits:
                tail = "" if not self.content_loading.get(key) else " · 加载中…"
                pgl.set(f"已加载 {len(hits)} 条 · 每页 {per} 条 · 第 {cur} 页{tail}")
            else:
                pgl.set("暂无结果")

    def _page_go(self, key, delta):
        ps = self.page_state.get(key, {"cur": 1, "per": self.ui_per, "total": 1})
        ps["per"] = self.ui_per
        target = min(max(1, ps.get("cur", 1) + delta), ps.get("total", 1))
        hits = self.results.get(key, [])
        if delta > 0 and (target - 1) * self.ui_per >= len(hits):
            # 本页还没数据：触发增量加载，加载完自动显示这一页
            ctx = self.search_ctx.get(key)
            if ctx and not ctx.get("done") and not self.content_loading.get(key):
                ps["cur"] = target
                self._more_content(key)
                return
        ps["cur"] = target
        self._render_content_cards(key)

    def _load_card_icon(self, url, label, fallback):
        """图标：命中缓存立即画；否则后台下载一次，下载完进缓存。
        卡片会因增量加载/翻页反复重绘，若只靠 icon_loading 去重，重绘后的新 label 永远等
        不到回调（旧 label 已销毁），图标就会整片空白。"""
        if url in self.icon_cache:
            self._icon_ready(label, self.icon_cache[url], fallback)
            return
        if url in self.icon_loading:
            return
        self.icon_loading.add(url)

        def work():
            try:
                raw = net.get_bytes(url, timeout=15,
                                    headers={"User-Agent": "MCL/1.0 (MinecraftLauncher; +contact)"})
            except Exception:  # noqa: BLE001
                raw = None
            self.icon_cache[url] = raw
            self.icon_loading.discard(url)
            self.root.after(0, lambda: self._icon_ready(label, raw, fallback))

        threading.Thread(target=work, daemon=True).start()

    def _icon_ready(self, label, raw, fallback):
        try:
            if not label.winfo_exists():
                return
            img = self._decode_icon(raw) if raw else None
            if img is None:
                label.configure(text=fallback, font=(FONT, 16, "bold"),
                                fg=FG_DIM, bg=PANEL2)
                return
            label.configure(image=img, width=img.width(), height=img.height())
            label.image = img
        except Exception:  # noqa: BLE001
            pass

    @staticmethod
    def _decode_icon(raw):
        """Modrinth 图标多为 WEBP，用 Pillow 解码（PNG/JPEG/WEBP 均支持）"""
        try:
            from PIL import Image, ImageTk
            im = Image.open(io.BytesIO(raw)).convert("RGBA")
            im.thumbnail((48, 48), Image.LANCZOS)
            return ImageTk.PhotoImage(im)
        except Exception:  # noqa: BLE001
            try:
                return tk.PhotoImage(data=base64.b64encode(raw).decode("ascii"))
            except Exception:  # noqa: BLE001
                return None

    def _open_detail(self, key, hit):
        pid = hit.get("project_id")
        if not pid:
            return
        ContentDetail(self._visible_parent(), self, key, hit)

    def _current_gamever(self):
        """启动页当前在用的版本 → 游戏版本号（1.21.8-Forge_58.0.0 => 1.21.8）"""
        cur = ""
        for getter in (lambda: self.vid_var.get(), lambda: self.splash.vid_var.get()):
            try:
                v = getter()
            except Exception:  # noqa: BLE001
                continue
            if v and str(v) != "暂无已下载版本":
                cur = str(v).strip()
                break
        if not cur:
            try:
                cur = str(self.cfg.get("lastVersion") or "")
            except Exception:  # noqa: BLE001
                cur = ""
        parsed = content.parse_loader_vid(cur) if cur else None
        return parsed[0] if parsed else cur

    def _content_dest_dir(self, key, gamever, loaders=None):
        """下载落点：模组进「当前游戏版本+加载器」目录，资源包/数据包/光影进当前游戏版本目录；
        筛选是「全部」时按启动页当前版本走，绝不随手丢到共享 .minecraft 里。"""
        isolate = self.cfg.get("versionIsolation", True)
        if not isolate:
            return content.install_dir_for(key, isolate=False)
        gv = gamever if gamever != "全部" else self._current_gamever()
        if not gv:
            return content.install_dir_for(key, isolate=False)
        if key == "mod":
            vname = self._resolve_mod_version_dir(gv, (loaders or [None])[0])
        else:
            vname = gv
        return content.install_dir_for(key, version=vname, isolate=True)

    def _ask_save_path(self, dest_dir, filename):
        """Windows 原生「保存」对话框：初始目录=启动器算好的目录、初始文件名=要下的文件。
        点「保存」→ 返回目标路径（开始下载）；点「取消」→ 返回 None（不下载）。"""
        try:
            out = filedialog.asksaveasfilename(
                parent=self._visible_parent(), title="保存下载文件",
                initialdir=str(dest_dir), initialfile=filename,
                defaultextension=os.path.splitext(filename)[1] or ".jar",
                filetypes=[("所有文件", "*.*")])
            return out or None
        except Exception:  # noqa: BLE001
            return None

    def _download_uri(self, key, url, sha1, filename, name, size=None):
        """下载具体版本文件：先确认，再落到自动算好的目录，下完打开文件夹"""
        gamever = self._filter_values(key)("gamever")
        ctype = self._filter_values(key)("ctype")
        lk = next((o for o, lab in content.LOADER_LABELS.items() if lab == ctype), None) if ctype != "全部" else None
        dest_dir = self._content_dest_dir(key, gamever, [lk] if lk else None)
        self._download_to(name, dest_dir, url, filename, sha1, size,
                          note="下载完成后会自动打开该文件夹。")

    def _mc_gv_bounds(self):
        """MC 最老 / 最新正式版，用来判断支持的版本是不是一直升到最新、一路降到底"""
        try:
            rel = [v.get("id", "") for v in mf.list_versions(self.manifest)
                   if v.get("type") == "release" and v.get("id")]
        except Exception:  # noqa: BLE001
            rel = []
        if not rel:
            return None, None
        return min(rel, key=gv_sort_key), max(rel, key=gv_sort_key)

    def _download_card(self, key, hit):
        gamever = self._filter_values(key)("gamever")
        ctype = self._filter_values(key)("ctype")
        loaders = None
        if ctype != "全部":
            loader_key = next((o for o, lab in content.LOADER_LABELS.items() if lab == ctype), None)
            if loader_key:
                loaders = [loader_key]
        name = hit.get("title", "")
        dest_dir = self._content_dest_dir(key, gamever, loaders)
        if key == "modpack":
            self._install_modpack_hit(hit, loaders=loaders)
            return
        self._download_hit(key, hit, name, dest_dir, loaders, gamever)

    def _download_hit(self, key, hit, name, dest_dir, loaders=None, gamever="全部"):
        """取到具体下载信息 → 玩家确认 → 落到自动算好的目录 → 完成后只弹提示。"""
        label = (hit.get("title_zh") or name or "").strip() or name  # 模组/资源包/光影用中文名
        gvs = None if gamever == "全部" else [gamever]
        if hit.get("source") == "curseforge":
            if hit.get("cfw"):
                # 免密钥（CFWidget 直链）：文件名已知，直接进确认框
                fname = hit.get("file_name", "download.jar")
                self._download_to(label, dest_dir, content.cfw_file_url(hit["file_id"], fname),
                                  fname, None, hit.get("size") or hit.get("file_size"))
                return
            key_ = self.cfg.get("curseforgeKey", "")
            self.set_status(f"正在获取 {label} 的下载信息…")

            def on_file(info):
                self._download_to(label, dest_dir, info["url"],
                                  info.get("filename", "download.jar"), info.get("sha1"),
                                  info.get("size"))

            q1 = run_async(lambda: content.curse_pick_file(key_, hit),
                           on_error=lambda e: self._download_err(None, f"获取 {label} 下载信息失败", e))
            poll_queue(self.root, q1, on_file,
                       lambda e: self._download_err(None, f"获取 {label} 下载信息失败", e))
            return
        try:
            vinfo = content.modrinth_pick_version(hit["project_id"], game_versions=gvs, loaders=loaders)
        except Exception as e:  # noqa: BLE001
            messagebox.showerror("错误", f"获取下载信息失败：{e}", parent=self._visible_parent())
            self._dl_release()
            return
        ver = str(vinfo.get("version_number") or "").strip()
        self._download_to((f"{label} {ver}" if ver else label), dest_dir, vinfo.get("url", ""),
                          vinfo.get("filename", "download.jar"), vinfo.get("sha1"),
                          vinfo.get("size"))

    def _download_to(self, name, dest_dir, url, filename, sha1=None, size=None, note=""):
        """统一出口：先弹 Windows「保存」对话框（目录/文件名已预填），玩家点「保存」才下载。"""
        if not url:
            messagebox.showerror("错误", f"{name} 没有可用的下载地址", parent=self._visible_parent())
            self._dl_release()
            return
        filename = net.sanitize_filename(filename or "download.jar")
        default = Path(dest_dir) / filename
        chosen = self._ask_save_path(dest_dir, filename)
        if not chosen:
            self.set_status("已取消下载")
            self._dl_release()
            return
        out = str(chosen)
        target_dir = str(Path(chosen).parent)
        # 选的就是启动器算好的那个文件且已存在 → 不必重下；选到别的位置则照常写入
        skip_if_exists = str(Path(chosen).resolve()).lower() == str(default.resolve()).lower()
        self.set_status(f"正在下载 {name} → {target_dir}")
        pd = ProgressDialog(self._visible_parent(), f"下载 {name}", f"保存到 {target_dir}…")
        state = {"skipped": False}

        def work():
            dest = Path(out)
            if skip_if_exists and dest.exists():
                state["skipped"] = True
                return dest
            return net.download(url, dest, sha1=sha1,
                                progress=lambda d, t: (pd.set_text(f"下载中 {d // 1048576}MB"), pd.set(d, t)))

        def done(p):
            msg = (f"文件已存在，未重复下载:\n{p}" if state["skipped"] else f"已下载到:\n{p}")
            self._download_done(pd, msg)  # 完成只弹提示，不自动打开文件夹

        def failed(e):
            self._download_err(pd, f"下载 {name} 失败", e)

        q = run_async(work, on_done=done, on_error=failed)
        poll_queue(self.root, q, done, failed)

    def _selected_hit(self, key):
        tree = self.trees.get(key)
        if not tree:
            return None
        sel = tree.selection()
        if not sel:
            return None
        title = tree.item(sel[0], "values")[0]
        for h in self.results.get(key, []):
            if h.get("title") == title:
                return h
        return None

    def _visible_parent(self):
        """弹窗父窗口：下载/安装进行中优先挂在详情页上（详情页始终留在最前，不被主窗口顶掉）；
        否则有启动界面用启动界面，最后回落到主窗口。"""
        w = getattr(self, "_dl_win", None)
        try:
            if w is not None and w.winfo_exists():
                return w
        except Exception:  # noqa: BLE001
            pass
        try:
            sp = getattr(self, "splash", None)
            if sp is not None and sp.top.winfo_exists():
                return sp.top
        except Exception:  # noqa: BLE001
            pass
        return self.root

    def _dl_release(self):
        """下载/安装收尾：解除详情页绑定并把它提回最前。窗口本身不关闭，仍停在原详情页。"""
        w = getattr(self, "_dl_win", None)
        self._dl_win = None
        try:
            if w is not None and w.winfo_exists():
                w.deiconify()
                w.lift()
                w.focus_force()
        except Exception:  # noqa: BLE001
            pass

    # ================================================================ 下载
    def download_selected_version(self, key):
        vid = self.selected.get(key)
        if not vid:
            messagebox.showinfo("提示", "请先在列表中选择一个版本", parent=self._visible_parent())
            return
        self.download_version(vid)

    def download_version(self, vid, goto_loader=False):
        if not vid:
            messagebox.showinfo("提示", "该版本暂不可用", parent=self._visible_parent())
            return
        entry = self._find_entry(vid)
        if not entry:
            messagebox.showerror("错误", f"清单中找不到版本 {vid}", parent=self._visible_parent())
            return
        self.set_status(f"正在下载版本 {vid}…")
        pd = ProgressDialog(self._visible_parent(), f"下载 {vid}", "准备中…")
        try:
            vj = self._version_json_typed(entry)
        except Exception as e:  # noqa: BLE001
            pd.close()
            messagebox.showerror("下载失败", f"获取版本信息失败：{e}", parent=self._visible_parent())
            return
        done = lambda _: self._download_done(pd, f"版本 {vid} 下载完成", goto_loader, vid, silent=True)  # noqa: E731
        q = run_async(lambda: install.ensure_version(vj, lambda m, d, t: (pd.set_text(m), pd.set(d, t))),
                      on_done=done,
                      on_error=lambda e: self._download_err(pd, f"下载 {vid} 失败", e))
        poll_queue(self.root, q, done, lambda e: self._download_err(pd, f"下载 {vid} 失败", e))

    def _open_folder(self, path):
        """打开文件夹并在资源管理器里选中刚下载的文件"""
        try:
            p = str(path)
            if os.path.isfile(p):
                import subprocess
                subprocess.Popen(["explorer", "/select,", p])
                return True
            if os.path.isdir(p):
                os.startfile(p)
                return True
        except Exception:  # noqa: BLE001
            pass
        return False

    def _download_done(self, pd, msg, goto_loader=False, vid=None, open_dir=None, open_file=None, silent=False):
        try:
            pd.close()
        except Exception:  # noqa: BLE001
            pass
        self.set_status(msg)
        if goto_loader and vid:
            # 原版下好了，直接带去加载器选择页，版本号已填，玩家挑加载器即可
            try:
                self.ver_var.set(vid)
                self._sync_ver_name()
                self.show_page("loader")
            except Exception:  # noqa: BLE001
                pass
        # 下载游戏：完成即关掉下载窗口、不弹提示，直接回到界面
        if silent:
            self._dl_release()
            self._refresh_statuses()
            return
        # 先打开文件夹（/select 选中文件），再弹完成提示，避免对话框把窗口挡在前面
        opened = False
        if open_file:
            opened = self._open_folder(open_file)
        if not opened and open_dir:
            opened = self._open_folder(open_dir)
        if opened:
            msg = msg + "\n\n已在资源管理器中打开所在文件夹。"
        messagebox.showinfo("完成", msg, parent=self._visible_parent())
        # 从详情页发起的安装/下载：提示关掉后详情页仍留在最前，不退出、不关闭
        self._dl_release()
        self._refresh_statuses()

    def _download_err(self, pd, title, e):
        try:
            pd.close()
        except Exception:  # noqa: BLE001
            pass
        self.set_status(f"{title}: {e}")
        messagebox.showerror(title, str(e), parent=self._visible_parent())
        self._dl_release()

    def _resolve_mod_version_dir(self, gamever, loader_key=None):
        """模组落点必须是「这个游戏版本 + 这个加载器」的目录，不能瞎猜：
        1) 类型筛选指定了加载器（Forge/NeoForge/Fabric/Quilt）就只认它；
        2) 候选多个时优先玩家当前启动选中的版本；
        3) 再按加载器版本号取最高的（同版本不会串到别的加载器）。"""
        base = paths.versions_dir()
        if not base.is_dir():
            return gamever
        cands = []
        for d in base.iterdir():
            if not d.is_dir() or d.name == gamever:
                continue
            if not d.name.startswith(gamever + "-"):
                continue
            p = content.parse_loader_vid(d.name)
            if not p or p[0] != gamever:
                continue
            if p[1] not in ("fabric", "forge", "neoforge", "quilt", "optifine", "liteloader"):
                continue
            if loader_key and p[1] != loader_key:
                continue
            cands.append((d, p[1], p[2]))
        if not cands:
            return gamever
        # 玩家当前选中的启动版本优先（启动页那个「当前版本」）
        cur = ""
        for getter in (lambda: self.vid_var.get(),
                       lambda: self.splash.vid_var.get(),
                       lambda: self.cfg.get("lastVersion")):
            try:
                v = getter()
            except Exception:  # noqa: BLE001
                continue
            if v and str(v) not in ("暂无已下载版本",):
                cur = str(v).strip()
                break
        for d, _, _ in cands:
            if cur and d.name == cur:
                return d.name

        def key_rank(item):
            _, _, v = item
            nums = []
            for part in str(v).replace("_", ".").split("."):
                nums.append(int(part) if part.isdigit() else -1)
            return nums

        def usage_rank(item):
            """mods 里文件越多说明玩家越在用这个版本，优先"""
            d = item[0]
            n = 0
            try:
                md = d / "mods"
                if md.is_dir():
                    n = sum(1 for f in md.iterdir()
                            if f.suffix.lower() in (".jar", ".zip", ".disabled", ".old"))
            except Exception:  # noqa: BLE001
                n = 0
            return (n, key_rank(item))

        try:
            cands.sort(key=usage_rank, reverse=True)
        except Exception:  # noqa: BLE001
            pass
        return cands[0][0].name

    def download_selected_content(self, key):
        hit = self._selected_hit(key)
        if not hit:
            messagebox.showinfo("提示", "请先在列表中选择一个内容", parent=self._visible_parent())
            return
        gamever = self._filter_values(key)("gamever")
        ctype = self._filter_values(key)("ctype")
        loaders = None
        if ctype != "全部":
            loader_key = next((o for o, lab in content.LOADER_LABELS.items() if lab == ctype), None)
            if loader_key:
                loaders = [loader_key]
        name = hit.get("title", "")
        dest_dir = self._content_dest_dir(key, gamever, loaders)
        if key == "modpack":
            self._install_modpack_hit(hit, loaders=loaders)
            return
        self._download_hit(key, hit, name, dest_dir, loaders, gamever)

    # ================================================================ 整合包
    def _version_forge_build(self, vid):
        """返回 (版本名里写的 Forge build 号, 那个 forge jar 自报的 build 号)。
        解析不到返回 (None, None)。"""
        m = re.search(r"14\.23\.5\.(\d+)", vid or "")
        if not m:
            return None, None
        want = int(m.group(1))
        jar = None
        lib = paths.libraries_dir() / "net" / "minecraftforge" / "forge"
        try:
            for d in sorted(lib.iterdir()):
                if not d.is_dir() or f"14.23.5.{want}" not in d.name:
                    continue
                for f in sorted(d.glob("forge-*.jar")):
                    if "installer" in f.name.lower():
                        continue
                    jar = f
                    break
                if jar is not None:
                    break
        except OSError:
            return want, None
        if jar is None:
            return want, None
        return want, install.forge_reported_build(jar)

    def _is_modpack_version(self, vid):
        jf = paths.versions_dir() / vid / f"{vid}.json"
        try:
            return bool(json.loads(jf.read_text(encoding="utf-8")).get("_mclModpackDir"))
        except Exception:  # noqa: BLE001
            return False

    def _modpack_base_version(self, mc, deps, hint=""):
        """给整合包挑一个「底下跑的版本」。
        Forge 包优先挑包名里写的那个构建（PCL 导出的包名一般带
        14.23.5.2847 这种完整版本号），并排除自报版本号坏掉的构建——
        比如 1.12.2 的 14.23.5.2856 会把自己报成 14.23.5.0，
        CTM 这类要求 forge >= 2807 的模组就会拒绝加载。"""
        deps = deps or {}
        loader = ""
        for key, label in (("fabric-loader", "fab"), ("quilt-loader", "quil"),
                           ("forge", "forge"), ("neoforge", "neoforge"),
                           ("liteloader", "liteloader")):
            if deps.get(key):
                loader = label
                break
        try:
            names = [p.name for p in paths.versions_dir().iterdir() if p.is_dir()]
        except OSError:
            names = []
        # 不能拿整合包自己（或别的整合包指针目录）当父版本：否则 inheritsFrom 指回自己，
        # 合并解析拿不到客户端/库，启动时会去 BMCL 下载一个不存在的版本而 404
        names = [n for n in names if not self._is_modpack_version(n)]
        self_names = {n for n in names if hint and n in str(hint)}
        names = [n for n in names if n not in self_names]
        if mc:
            cands = [n for n in names if n == mc or n.startswith(mc + "-")]
            if loader == "forge":
                fcands = [n for n in cands if n != mc]
                if fcands:
                    text = " ".join([hint or "", str(deps.get("forge") or "")])
                    m = re.search(r"14\.23\.5\.(\d+)", text)
                    want = int(m.group(1)) if m else None
                    infos = {}
                    for n in fcands:
                        infos[n] = self._version_forge_build(n)
                    if want is not None:
                        for n in fcands:  # 自报版本正好是包要的那个
                            if infos[n][1] == want:
                                return n
                        for n in fcands:  # 名字里写着包要的那个
                            if f"14.23.5.{want}" in n:
                                return n
                    sane = [n for n in fcands
                            if infos[n][1] is None or infos[n][1] == infos[n][0]]
                    pool = sane or fcands
                    # 优先干净的本体加载器版本，别继承另一个整合包的版本目录
                    free = [n for n in pool if not self._is_modpack_version(n)]
                    pool = free or pool
                    return sorted(pool, key=lambda n: (len(n), n))[0]
            if loader and loader != "forge":
                hit = [n for n in cands if loader in n.lower()]
                if hit:
                    return sorted(hit, key=len)[0]
            others = [n for n in cands if n != mc]
            if others:
                return sorted(others, key=len)[0]
            if mc in names:
                return mc
            return mc
        # 没有 minecraft 依赖（普通 zip 包）：用最后选的版本兜底
        last = str(self.cfg.get("lastVersion") or "")
        if last in names:
            return last
        return ""

    def _set_version_game_dir(self, vid, pack_dir):
        """把整合包的游戏目录记进版本设置，启动时直接用它（不走版本隔离目录）"""
        p = paths.mcl_dir() / "cache" / "version_settings.json"
        try:
            if p.exists():
                with open(p, "r", encoding="utf-8") as f:
                    d = json.load(f)
            else:
                d = {}
            if not isinstance(d, dict):
                d = {}
            cur = d.get(vid) or {}
            cur["gameDir"] = pack_dir
            d[vid] = cur
            p.parent.mkdir(parents=True, exist_ok=True)
            with open(p, "w", encoding="utf-8") as f:
                json.dump(d, f, ensure_ascii=False, indent=1)
        except Exception:  # noqa: BLE001
            pass


    def _register_modpack_version(self, record):
        """把整合包做成一个「版本」，直接出现在启动页的版本列表里。
        版本 json 只写继承关系 + jar，启动时游戏目录指向整合包实例目录。
        返回版本 id；失败返回 None。"""
        pack_dir = str(record.get("dir") or "")
        if not pack_dir:
            return None
        name = (record.get("name") or Path(pack_dir).name).strip()
        mc = (record.get("mc") or "").strip()
        # 包名/目录名一般带完整加载器版本（如 ...Forge_14.23.5.2847...），拿它当提示
        base = self._modpack_base_version(
            mc, record.get("deps"), f"{name} {Path(pack_dir).name}")
        if not base:
            return None
        vdir = paths.versions_dir()
        pd_path = Path(pack_dir)
        # 整合包实例就在 .minecraft\versions 里：版本目录与实例目录合二为一，
        # 指针 json 直接写进这个目录，不再另建一个同名版本文件夹
        try:
            inside = pd_path.resolve().parent == vdir.resolve()
        except Exception:  # noqa: BLE001
            inside = False
        if inside:
            vid = pd_path.name
            jf = pd_path / f"{vid}.json"
            try:
                cur = json.loads(jf.read_text(encoding="utf-8")) if jf.exists() else {}
            except Exception:  # noqa: BLE001
                cur = {}
            if not isinstance(cur, dict):
                cur = {}
            cur.update({"id": vid, "type": "release", "inheritsFrom": base,
                        "jar": base, "_mclModpackDir": pack_dir})
            try:
                jf.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
            except OSError as e:
                logging.getLogger("mcl.ui").warning("注册整合包版本失败: %s", e)
                return None
            self._set_version_game_dir(vid, pack_dir)
            record["vid"] = vid
            return vid
        vid = net.sanitize_filename(name) or Path(pack_dir).name
        n = 2
        while True:
            vd = vdir / vid
            jf = vd / f"{vid}.json"
            if not vd.exists():
                break
            if jf.exists():
                try:
                    cur = json.loads(jf.read_text(encoding="utf-8"))
                except Exception:  # noqa: BLE001
                    cur = {}
                if str(cur.get("_mclModpackDir") or "") == pack_dir:
                    # 之前注册过：底层版本换了（例如原来继承的 Forge 构建把
                    # 版本号编译丢了）就地把指针改过去，不必重建版本目录
                    if str(cur.get("inheritsFrom") or "") != base:
                        cur["inheritsFrom"] = base
                        cur["jar"] = base
                        cur["id"] = vid
                        try:
                            jf.write_text(json.dumps(cur, ensure_ascii=False, indent=2),
                                          encoding="utf-8")
                        except OSError:
                            pass
                    self._set_version_game_dir(vid, pack_dir)
                    record["vid"] = vid
                    return vid
            vid = f"{net.sanitize_filename(name)} ({n})"
            n += 1
        try:
            vd.mkdir(parents=True, exist_ok=True)
            vj = {
                "id": vid,
                "type": "release",
                "inheritsFrom": base,
                "jar": base,
                "_mclModpackDir": pack_dir,
            }
            (vd / f"{vid}.json").write_text(
                json.dumps(vj, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError as e:
            logging.getLogger("mcl.ui").warning("注册整合包版本失败: %s", e)
            return None
        self._set_version_game_dir(vid, pack_dir)
        record["vid"] = vid
        return vid

    def _select_version_everywhere(self, vid):
        """安装完成后把启动页选中的版本切到新装的这个。"""
        try:
            self._remember_version(vid)
        except Exception:  # noqa: BLE001
            pass
        for holder in (getattr(self, "splash", None), self):
            var = getattr(holder, "vid_var", None) if holder is not None else None
            try:
                if var is not None:
                    var.set(vid)
            except Exception:  # noqa: BLE001
                pass

    def _pack_busy(self):
        busy = getattr(self, "_packs_installing", None)
        if busy is None:
            busy = self._packs_installing = set()
        return busy

    def _archive_pack_file(self, pack_file, record):
        """把下载下来的整合包文件从 cache\\packs 移进它自己的实例目录，别一直堆在缓存里。"""
        try:
            src = Path(str(pack_file))
            ddir = Path(str(record.get("dir") or ""))
            if not src.is_file() or not ddir.is_dir():
                return
            dst = ddir / src.name
            if dst.exists():
                dst.unlink()
            shutil.move(str(src), str(dst))
        except Exception as e:  # noqa: BLE001
            log_warn = getattr(self, "set_status", None)
            if log_warn:
                log_warn(f"整合包文件归档失败：{e}")

    def _add_instance(self, record):
        """往整合包列表里登记；同一个目录只留一条，装完才加。"""
        d = str(record.get("dir") or "")
        self.instances = [i for i in self.instances if str(i.get("dir") or "") != d]
        self.instances.append(record)
        self.cfg.set("instances", self.instances)
        self.cfg.save()

    def _install_modpack_hit(self, hit, loaders=None, fileinfo=None):
        name = hit.get("title", "")
        if not messagebox.askokcancel(
                "安装整合包",
                f"确定安装整合包「{name}」吗？\n\n会先下载整合包再解压到新的实例目录，"
                f"模组较多时需要等待；完成后可在整合包分栏启动。",
                parent=self._visible_parent()):
            self.set_status("已取消安装")
            self._dl_release()
            return
        key = str(hit.get("project_id") or name)
        busy = self._pack_busy()
        if key in busy:
            self.set_status(f"「{name}」正在安装中，等它装完再来")
            self._dl_release()
            return
        pd = ProgressDialog(self._visible_parent(), f"安装整合包 {name}", "正在下载整合包…")
        busy.add(key)

        def work():
            cache = paths.mcl_dir() / "cache" / "packs"
            cache.mkdir(parents=True, exist_ok=True)
            vinfo = fileinfo or content.modrinth_pick_version(hit["project_id"], loaders=loaders)
            pack_file = cache / net.sanitize_filename(vinfo["filename"])
            net.download(vinfo["url"], pack_file, sha1=vinfo.get("sha1"),
                         progress=lambda d, t: (pd.set_text(f"下载整合包 {d // 1048576}MB"), pd.set(d, t)))
            record = content.install_modpack_file(pack_file, name=name, progress=lambda m, d, t: (pd.set_text(m), pd.set(d, t)))
            record["source"] = "modrinth"
            self._archive_pack_file(pack_file, record)
            return record

        def done(record):
            busy.discard(key)
            try:
                pd.close()
            except Exception:  # noqa: BLE001
                pass
            self._add_instance(record)
            vid = self._register_modpack_version(record)
            if vid:
                self._select_version_everywhere(vid)
            self._build_instances_area()
            self.set_status(f"整合包已安装: {record['name']}")
            if vid:
                messagebox.showinfo(
                    "安装完成",
                    f"整合包「{record['name']}」已安装，并已加入启动页的版本列表（版本名：{vid}）。\n"
                    f"现在直接在启动界面选它就能启动，不用再手动挑加载器版本。",
                    parent=self._visible_parent())
            else:
                messagebox.showinfo(
                    "安装完成",
                    f"整合包「{record['name']}」已安装，但没能自动加入版本列表。\n"
                    f"请先下载对应的游戏版本/加载器后再启动。",
                    parent=self._visible_parent())
            self._dl_release()

        def fail(e):
            busy.discard(key)
            self._download_err(pd, f"安装 {name} 失败", e)

        q = run_async(work, on_done=done, on_error=fail)
        poll_queue(self.root, q, done, fail)

    def install_modpack_file(self):
        path = filedialog.askopenfilename(
            parent=self._visible_parent(), title="选择整合包文件",
            filetypes=[("整合包", "*.mrpack *.zip *.rar"), ("Modrinth 整合包", "*.mrpack"),
                       ("压缩包", "*.zip *.rar"), ("所有文件", "*.*")])
        if not path:
            return
        pd = ProgressDialog(self._visible_parent(), "安装整合包", "正在解压安装…")
        q = run_async(lambda: content.install_modpack_file(path),
                      on_done=lambda r: self._download_done(pd, f"整合包「{r['name']}」已安装"),
                      on_error=lambda e: self._download_err(pd, "安装失败", e))
        poll_queue(self.root, q, lambda r: self._install_local_done(pd, r, path),
                   lambda e: self._download_err(pd, "安装失败", e))

    def _install_local_done(self, pd, record, src_path=None):
        try:
            pd.close()
        except Exception:  # noqa: BLE001
            pass
        record["source"] = "local"
        # 本地选的包原文件不动，只往实例目录里留一份副本，方便日后重装/迁移
        try:
            if src_path and Path(str(src_path)).is_file():
                ddir = Path(str(record.get("dir") or ""))
                if ddir.is_dir():
                    shutil.copy2(str(src_path), str(ddir / Path(str(src_path)).name))
        except Exception:  # noqa: BLE001
            pass
        self._add_instance(record)
        vid = self._register_modpack_version(record)
        if vid:
            self._select_version_everywhere(vid)
        self._build_instances_area()
        self.set_status(f"整合包已安装: {record['name']}")
        if vid:
            messagebox.showinfo(
                "安装完成",
                f"整合包「{record['name']}」已安装，并已加入启动页的版本列表（版本名：{vid}）。",
                parent=self._visible_parent())
        else:
            messagebox.showinfo(
                "安装完成",
                f"整合包「{record['name']}」已安装，但没能自动加入版本列表。",
                parent=self._visible_parent())

    def remove_instance(self, inst):
        if not inst:
            return
        if not messagebox.askyesno("删除整合包", f"确定从列表中移除「{inst.get('name')}」？\n(不会删除磁盘上的文件)", parent=self._visible_parent()):
            return
        # 顺带把它在启动页版本列表里的那个「版本」移除（只是个指向整合包目录的 json，不含游戏文件）
        vid = str(inst.get("vid") or "")
        if vid:
            vd = paths.versions_dir() / vid
            jf = vd / f"{vid}.json"
            try:
                if jf.exists():
                    cur = json.loads(jf.read_text(encoding="utf-8"))
                    if str(cur.get("_mclModpackDir") or "") == str(inst.get("dir") or ""):
                        # 实例目录就在 versions 里（新式布局）：只删指针 json，不删游戏文件
                        if vd.resolve() == Path(str(inst.get("dir") or ".")).resolve():
                            jf.unlink()
                        else:
                            shutil.rmtree(vd, ignore_errors=True)
            except Exception:  # noqa: BLE001
                pass
            p = paths.mcl_dir() / "cache" / "version_settings.json"
            try:
                with open(p, "r", encoding="utf-8") as f:
                    d = json.load(f)
                if isinstance(d, dict) and vid in d:
                    d.pop(vid, None)
                    with open(p, "w", encoding="utf-8") as f:
                        json.dump(d, f, ensure_ascii=False, indent=1)
            except Exception:  # noqa: BLE001
                pass
        self.instances = [i for i in self.instances if i.get("dir") != inst.get("dir")]
        self.cfg.set("instances", self.instances)
        self.cfg.save()
        self._build_instances_area()

    # ================================================================ 启动
    def launch_selected_version(self, key):
        vid = self.selected.get(key)
        if not vid:
            messagebox.showinfo("提示", "请先在列表中选择一个版本", parent=self._visible_parent())
            return
        self.launch_version(vid)

    def launch_instance(self, inst):
        if not inst:
            return
        vid = str(inst.get("vid") or "")
        if vid and (paths.versions_dir() / vid / f"{vid}.json").exists():
            self.launch_version(vid, game_dir=inst.get("dir"))
            return
        mc = (inst.get("mc") or "").strip()
        vid = self._pick_version_for_mc(mc)
        if not vid:
            messagebox.showerror("无法启动", f"清单中找不到适合该整合包的 Minecraft 版本({mc or '未知'})", parent=self._visible_parent())
            return
        self.launch_version(vid, game_dir=inst.get("dir"))

    def _pick_version_for_mc(self, mc):
        if not self.manifest_ready:
            return None
        if mc:
            for v in mf.list_versions(self.manifest):
                if v.get("id") == mc:
                    return mc
            fam = mf.version_family(mc)
            for v in mf.versions_by_tab(self.manifest, "release"):
                if mf.version_family(v.get("id", "")) == fam:
                    return v.get("id")
        rel = mf.latest_release(self.manifest)
        return rel.get("id")

    def launch_version(self, vid, game_dir=None):
        if not vid:
            return
        try:  # 记住这次选的版本，下次开启动器自动选中
            if str(self.cfg.get("lastVersion") or "") != str(vid):
                self.cfg.set("lastVersion", str(vid))
                self.cfg.save()
        except Exception:  # noqa: BLE001
            pass
        entry = self._find_entry(vid)
        if not entry:
            messagebox.showerror("错误", f"清单中找不到版本 {vid}", parent=self._visible_parent())
            return
        vs = load_version_settings(vid)
        iso = vs.get("isolation")
        if game_dir is None:
            # 整合包注册成的版本：游戏目录固定为整合包实例目录
            custom = str(vs.get("gameDir") or "").strip()
            if custom:
                game_dir = custom
            elif iso == "on" or (iso != "off" and self.cfg.get("versionIsolation", True)):
                game_dir = str(paths.version_game_dir(vid))
            else:
                game_dir = str(paths.game_dir())
        account = self.cfg.get("account", {})
        if not account or not account.get("name"):
            account = mclconfig.make_offline_account("Steve")
            self.cfg.set("account", account)
            self.cfg.save()
        if not account.get("uuid"):
            account = dict(account)
            account["uuid"] = mclconfig.offline_uuid(account.get("name", "Steve"))
            account["token"] = account.get("token") or "0"
            self.cfg.set("account", account)
            self.cfg.save()
        self.set_status(f"准备启动 {vid}…")
        pd = ProgressDialog(self._visible_parent(), f"启动 {vid}", "准备中…")
        try:
            vj = self._version_json_typed(entry)
        except Exception as e:  # noqa: BLE001
            pd.close()
            messagebox.showerror("启动失败", f"获取版本信息失败：{e}", parent=self._visible_parent())
            return
        needed = install.java_major(vj)

        def prepare():
            # 刷新微软账号
            if account.get("type") == "ms":
                rt = (account.get("ms") or {}).get("refresh_token")
                if rt:
                    try:
                        pd.set_text("正在刷新微软登录…")
                        new = auth.ms_refresh(self.cfg.get("msClientId", "c36a9fb6-4f2a-41ff-90bd-ae7cc92031eb"), rt)
                        self.cfg.set("account", new)
                        self.cfg.save()
                        return new
                    except Exception as e:  # noqa: BLE001
                        pd.set_text(f"刷新登录失败，使用缓存登录信息: {e}")
                        return account
            return account

        # 阶段1：JDK
        jexe = java.find_java(needed)
        jpath = (vs or {}).get("javaPath", "")
        if jpath and os.path.isfile(jpath):
            jexe = jpath
        if not jexe:
            pd.close()
            if messagebox.askyesno("缺少 JDK", f"版本 {vid} 需要 JDK{needed}，但尚未安装。\n是否现在下载并安装？",
                                   parent=self._visible_parent()):
                self.install_one_jdk(needed, then_launch=(vid, game_dir))
            else:
                self.set_status(f"未安装 JDK{needed}，无法启动 {vid}")
            return

        def _continue(acc):
            self.update_account_bar()
            self._launch_stage2(vj, acc, jexe, pd, game_dir)

        q = run_async(prepare, on_done=_continue,
                      on_error=lambda e: self._download_err(pd, "启动失败", e))
        poll_queue(self.root, q, _continue, lambda e: self._download_err(pd, "启动失败", e))

    def _launch_stage2(self, vj, account, jexe, pd, game_dir):
        vid = vj.get("id", "")

        def prep():
            t0 = time.time()
            # 阶段2：下载文件
            install.ensure_version(vj, lambda m, d, t: (pd.set_text(m), pd.set(d, t)))
            paths.ensure_version_subdirs(vid)
            # 第三方登录需要 authlib-injector
            authlib_jar = auth_server = None
            if account.get("type") == "yggdrasil":
                auth_server = (account.get("ygg") or {}).get("server", "")
                authlib_jar = self._ensure_authlib(pd)
            vs = load_version_settings(vid)
            mmode = vs.get("memoryMode")
            if mmode == "auto":
                mem = java.auto_memory_mb()
            elif mmode == "custom":
                try:
                    mem = int(vs.get("memoryMB") or 0)
                except (TypeError, ValueError):
                    mem = 0
                if mem < 256:
                    mem = int(self.cfg.get("memoryMB", 4096))
            else:
                mem = java.auto_memory_mb() if self.cfg.get("memoryAuto", True) else int(self.cfg.get("memoryMB", 4096))
            natives = install.ensure_natives(vj, lambda m, d, t: None)
            gdir = game_dir or paths.game_dir()
            # 启动前把游戏语言写成简体中文（老版本 options.txt 同样适用）
            try:
                install.ensure_language(gdir)
            except Exception:  # noqa: BLE001
                pass
            cmd = install.build_command(
                vj, account, jexe, mem, natives,
                extra_jvm=self.cfg.get("jvmArgs", ""),
                game_dir=game_dir,
                resolution=self.cfg.get("resolution", ""),
                authlib_jar=authlib_jar, auth_server=auth_server,
                ms_client_id=self.cfg.get("msClientId", ""),
                xuid=(account.get("ms") or {}).get("xuid", ""),
            )
            cost = time.time() - t0
            logging.getLogger("mcl.ui").info("启动前自检耗时 %.2fs (%s)", cost, vid)
            return cmd, str(gdir), cost

        q = run_async(prep, on_done=lambda r: self._launch_stage3(vj, r, pd),
                      on_error=lambda e: self._download_err(pd, f"启动 {vid} 失败", e))
        poll_queue(self.root, q, lambda r: self._launch_stage3(vj, r, pd),
                   lambda e: self._download_err(pd, f"启动 {vid} 失败", e))

    def _ensure_authlib(self, pd):
        dest = paths.authlib_path()
        if dest.exists():
            return str(dest)
        pd.set_text("正在下载 authlib-injector(第三方登录组件)…")
        # 依次尝试：GitHub API 最新版 -> 已知版本直链
        urls = []
        try:
            rel = net.get_json("https://api.github.com/repos/yushijinhun/authlib-injector/releases/latest", timeout=20)
            urls.append(rel["assets"][0]["browser_download_url"])
        except Exception:  # noqa: BLE001
            pass
        urls.append("https://github.com/yushijinhun/authlib-injector/releases/download/v1.2.8/authlib-injector-1.2.8.jar")
        last = None
        for u in urls:
            try:
                return str(net.download(u, dest, progress=lambda d, t: (pd.set_text(f"下载 authlib-injector {d // 1024}KB"), pd.set(d, t))))
            except Exception as e:  # noqa: BLE001
                last = e
        raise last or RuntimeError("authlib-injector 下载失败")

    def _launch_stage3(self, vj, result, pd):
        try:
            pd.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            cmd, cwd, cost = result
        except (ValueError, TypeError):
            cmd, cwd, cost = result[0], result[1], 0.0
        vid = vj.get("id", "")
        self.set_status(f"正在启动 {vid}…")
        win = LogWindow(self.root, f"MCL · {vid} 运行日志")
        win.append(f"启动前自检 {cost:.1f} 秒，正在运行游戏…")

        def run():
            code = launch.run_game(cmd, cwd, on_line=lambda line: win.append(line))
            return code

        q = run_async(run, on_done=lambda code: self._game_exit(vid, code, win),
                      on_error=lambda e: self._download_err(None, f"运行 {vid} 失败", e))
        poll_queue(self.root, q, lambda code: self._game_exit(vid, code, win),
                   lambda e: self._download_err(None, f"运行 {vid} 失败", e))

    def _save_crash_log(self, vid, body):
        """把这次崩溃的运行日志存成 MCL-<版本>.log；同名已存在就依次加 (2)、(3)…"""
        d = paths.mcl_dir() / "logs"
        try:
            d.mkdir(parents=True, exist_ok=True)
        except OSError:
            return None
        base = net.sanitize_filename(f"MCL-{vid}") or "MCL-crash"
        p = d / f"{base}.log"
        n = 2
        while p.exists():
            p = d / f"{base}({n}).log"
            n += 1
        try:
            with open(p, "w", encoding="utf-8") as f:
                f.write(body)
        except OSError:
            return None
        return p

    def _game_exit(self, vid, code, win):
        self.set_status(f"游戏 {vid} 已退出，退出码 {code}")
        try:
            win.append(f"\n===== 游戏已退出，退出码 {code} =====")
        except Exception:  # noqa: BLE001
            pass
        body = ""
        try:
            body = win.text()
        except Exception:  # noqa: BLE001
            pass
        try:
            win.close()  # 游戏结束自动关闭运行日志黑窗
        except Exception:  # noqa: BLE001
            pass
        if code != 0:
            p = self._save_crash_log(vid, body) if body else None
            msg = f"游戏退出码 {code}（非 0）。"
            msg += f"\n崩溃日志已保存：\n{p}" if p else "\n可查看运行日志定位问题。"
            messagebox.showwarning("游戏退出", msg, parent=self._visible_parent())

    # ================================================================ JDK
    def install_one_jdk(self, ver, then_launch=None):
        if java.is_installed(ver):
            messagebox.showinfo("提示", f"JDK{ver} 已安装。", parent=self._visible_parent())
            if then_launch:
                self.launch_version(*then_launch)
            return
        pd = ProgressDialog(self._visible_parent(), f"下载 JDK{ver}", f"正在获取 JDK{ver} 下载地址…")
        q = run_async(lambda: java.download_jdk(ver, lambda m, d, t: (pd.set_text(m), pd.set(d, t))),
                      on_done=lambda _: self._jdk_done(pd, ver, then_launch),
                      on_error=lambda e: self._download_err(pd, f"JDK{ver} 下载失败", e))
        poll_queue(self.root, q, lambda _: self._jdk_done(pd, ver, then_launch),
                   lambda e: self._download_err(pd, f"JDK{ver} 下载失败", e))

    def install_all_jdks(self, then_launch=None):
        vers = list(java.SUPPORTED_JDK)
        need = [v for v in vers if not java.is_installed(v)]
        pd = ProgressDialog(self._visible_parent(), "下载全部 JDK",
                            "准备下载 JDK 8/17/21/25…", overall=True)

        def work():
            n = len(need)
            if not n:
                pd.set_text("JDK 8/17/21/25 已全部安装，无需下载。")
                pd.set(1, 1)
                pd.set_overall(100, "已完成")
                return True
            for i, ver in enumerate(need):
                pd.set_text(f"({i + 1}/{n}) 正在下载 JDK{ver} …")

                def cb(m, d, t, i=i, ver=ver, n=n):
                    pd.set_text(m)
                    pd.set(d, t)
                    frac = (float(d) / float(t)) if t else 0.0
                    pd.set_overall(((i + min(1.0, frac)) / n) * 100.0,
                                   f"总进度：第 {i + 1}/{n} 个（JDK{ver}）")

                java.download_jdk(ver, cb)
                pd.set_overall(((i + 1) / n) * 100.0, f"总进度：第 {i + 1}/{n} 个（JDK{ver}）已完成")
            return True

        q = run_async(work, on_done=lambda _: self._jdk_done(pd, None, then_launch),
                      on_error=lambda e: self._download_err(pd, "JDK 下载失败", e))
        poll_queue(self.root, q, lambda _: self._jdk_done(pd, None, then_launch),
                   lambda e: self._download_err(pd, "JDK 下载失败", e))

    def _jdk_done(self, pd, ver, then_launch):
        try:
            pd.close()
        except Exception:  # noqa: BLE001
            pass
        self.update_java_bar()
        if ver:
            self.set_status(f"JDK{ver} 安装完成")
            messagebox.showinfo("完成", f"JDK{ver} 安装完成。", parent=self._visible_parent())
        else:
            self.set_status("全部 JDK 安装完成")
            messagebox.showinfo("完成", "JDK 8/17/21/25 全部安装完成。", parent=self._visible_parent())
        if then_launch:
            self.launch_version(*then_launch)

    # ================================================================ 账号
    def show_splash(self):
        """回到启动界面：隐藏主窗口，重新打开启动界面（保持最大化状态）"""
        zoomed = False
        try:
            zoomed = self.root.state() == "zoomed"
        except Exception:  # noqa: BLE001
            pass
        try:
            if getattr(self, "splash", None):
                self.splash.top.destroy()
        except Exception:  # noqa: BLE001
            pass
        self.root.withdraw()
        self.splash = SplashScreen(self.root, self, self.cfg)
        if zoomed:
            try:
                self.splash.top.state("zoomed")
            except Exception:  # noqa: BLE001
                pass

    def open_login(self):
        LoginDialog(self.root, self.cfg, on_login=lambda acc: self.update_account_bar())

    def update_account_bar(self):
        acc = self.cfg.get("account", {})
        name = acc.get("name", "Steve")
        label = ACC_LABEL.get(acc.get("type", "offline"), "离线")
        self.account_btn.config(text=f"{name} · {label}  |  切换账号")

    def update_java_bar(self):
        inst = [v for v in java.SUPPORTED_JDK if java.is_installed(v)]
        if inst:
            self.jdk_btn.config(text="JDK: " + "/".join(f"JDK{v}" for v in inst), fg=FG_DIM)
        else:
            self.jdk_btn.config(text="JDK: 未安装", fg=WARN)

    def update_memory_label(self):
        mem = java.auto_memory_mb() if self.cfg.get("memoryAuto", True) else int(self.cfg.get("memoryMB", 4096))
        self.mem_btn.config(text=f"内存: {fmt_mb(mem)}" + ("(自动)" if self.cfg.get("memoryAuto", True) else ""))

    # ================================================================ 设置
    def _lang_changed(self, _e=None):
        """设置页切换界面语言：写入配置，重启后完整生效。"""
        want = self.lang_var.get()
        code = next((c for c, n, _x in i18n.LANGUAGES if n == want), i18n.DEFAULT_LANG)
        i18n.set_lang(code)
        self.cfg.set("language", code)
        self.cfg.save()
        self.set_status(f"界面语言：{i18n.label()}")
        messagebox.showinfo(
            "Language / 界面语言",
            f"已选择：{i18n.label()}\n\n重启 MCL 后界面文案完整生效。",
            parent=self._visible_parent(),
        )

    def _toggle_update_check(self):
        try:
            self.cfg.set("updateCheck", bool(self.update_check_var.get()))
            self.cfg.save()
        except Exception:  # noqa: BLE001
            pass

    def _toggle_game_update(self):
        try:
            self.cfg.set("gameUpdateCheck", bool(self.game_upd_var.get()))
            self.cfg.save()
        except Exception:  # noqa: BLE001
            pass

    def check_update_now(self):
        """设置页手动检查更新：有新版（含预览版）弹提示框，否则提示已是最新。"""
        from . import update

        self.set_status("正在检查更新…")
        try:
            self.update_btn.config(state="disabled")
        except tk.TclError:
            pass

        local_paths = self._update_manifest_paths()
        ignored = str(self.cfg.get("ignoredUpdate") or "")
        murl = str(self.cfg.get("updateUrl") or "").strip()

        def work():
            return update.check_update(MCL_VERSION, current_build=MCL_BUILD,
                                       local_paths=local_paths, manifest_url=murl)

        def done(info):
            try:
                self.update_btn.config(state="normal")
            except tk.TclError:
                pass
            if info:
                if ignored and update.update_key(info) == ignored:
                    # 手动检查也尊重「忽略」，但要让玩家知道确实查到了新版本
                    self.set_status("发现新版本（已被忽略）")
                    if messagebox.askyesno(
                            "检查更新",
                            f"已发现新版本 {info.get('version') or info.get('tag')}"
                            f"（构建 {info.get('build') or '?'}），但这个版本你之前选择了忽略。\n\n仍要打开更新提示吗？",
                            parent=self._visible_parent()):
                        self.update_dialog = UpdateDialog(self.root, info, current=MCL_VERSION,
                                                          on_ignore=self._ignore_update)
                    return
                self.set_status(f"发现新版本 {info.get('version') or info.get('tag')}")
                self.update_dialog = UpdateDialog(self.root, info, current=MCL_VERSION,
                                                  on_ignore=self._ignore_update)
            else:
                self.set_status("已是最新版本")
                messagebox.showinfo(
                    "检查更新",
                    f"当前已是最新版本：{MCL_VERSION}（构建 {MCL_BUILD}）。",
                    parent=self._visible_parent(),
                )

        def fail(err):
            try:
                self.update_btn.config(state="normal")
            except tk.TclError:
                pass
            self.set_status("检查更新失败")
            messagebox.showwarning("检查更新", f"无法获取版本信息：{err}",
                                   parent=self._visible_parent())

        poll_queue(self.root, run_async(work), done, fail)

    def _settings_wheel(self, e):
        d = getattr(e, "delta", 0)
        if not d:
            return
        units = int(-d / 120)
        if units == 0:
            units = 1 if d < 0 else -1
        self._settings_canvas.yview_scroll(units, "units")

    def _in_settings(self, w):
        t = self._settings_inner
        while w is not None:
            if w is t:
                return True
            w = getattr(w, "master", None)
        return False

    def _on_wheel_anywhere(self, e):
        try:
            w = self.root.winfo_containing(e.x_root, e.y_root)
        except Exception:  # noqa: BLE001
            return
        if w is None:
            return
        if w is self.mem_spin:
            self._spin_wheel(e)
        elif self._in_settings(w):
            self._settings_wheel(e)
        else:
            for cv in self.content_canvas.values():
                if self._inside(w, cv):
                    cv.yview_scroll(-1 if e.delta > 0 else 1, "units")
                    return

    def _inside(self, w, target):
        while w is not None:
            if w is target:
                return True
            try:
                w = w.master
            except Exception:  # noqa: BLE001
                return False
        return False

    def _spin_wheel(self, e=None):
        try:
            cur = int(self.mem_spin.get())
        except (ValueError, tk.TclError):
            cur = int(self.cfg.get("memoryMB", 4096))
        delta = getattr(e, "delta", 0)
        step = 256
        if delta < 0:
            cur -= step
        elif delta > 0:
            cur += step
        else:
            cur += step
        cur = max(256, min(65536, cur))
        self.mem_spin.set(cur)
        self.cfg.set("memoryMB", cur)
        self.cfg.save()
        self.update_memory_label()

    def _spin_save(self, e=None):
        try:
            v = int(self.mem_spin.get())
        except (ValueError, tk.TclError):
            v = int(self.cfg.get("memoryMB", 4096))
        self.cfg.set("memoryMB", v)
        self.cfg.save()
        self.update_memory_label()
        self.set_status(f"手动内存已保存: {v} MB")

    def _page_spin_save(self, e=None):
        try:
            v = int(self.page_spin.get())
        except (ValueError, tk.TclError):
            v = int(self.cfg.get("pageSize", 256))
        v = max(128, min(4096, v))
        self.page_spin.set(v)
        self.cfg.set("pageSize", v)
        self.cfg.save()
        self.page_per = v
        # 让已打开的下载页按新页数重新搜索
        self._auto_searched.clear()
        for key in list(self.results):
            self.results.pop(key, None)
            self.page_state.pop(key, None)
        self.set_status(f"总页数已保存: {v} 页，正在重新加载下载列表…")
        self.root.after(300, self._rescan_open_content)

    def _mem_auto_changed(self):
        self.cfg.set("memoryAuto", bool(self.mem_auto_var.get()))
        self.cfg.save()
        self.update_memory_label()

    def save_settings(self):
        self.cfg.set("memoryAuto", bool(self.mem_auto_var.get()))
        try:
            self.cfg.set("memoryMB", int(self.mem_spin.get()))
        except ValueError:
            pass
        self.cfg.set("versionIsolation", bool(self.iso_var.get()))
        try:
            pv = max(128, min(4096, int(self.page_spin.get())))
            self.cfg.set("pageSize", pv)
            self.page_per = pv
        except ValueError:
            pass
        self.cfg.set("jvmArgs", self.jvm_entry.get().strip())
        self.cfg.set("resolution", self.res_entry.get().strip())
        for key, e in self.setting_entries.items():
            self.cfg.set(key, e.get().strip())
        gd = getattr(self, "game_dir_var", None)
        if gd is not None:
            new_gd = gd.get().strip()
            if new_gd and new_gd != str(paths.game_dir()):
                self.cfg.set("gameDir", new_gd)
        self.cfg.save()
        self.update_memory_label()
        # 页数改了的话，让下载页按新页数重新加载
        self._auto_searched.clear()
        for key in list(self.results):
            self.results.pop(key, None)
            self.page_state.pop(key, None)
        self.root.after(300, self._rescan_open_content)
        self.set_status("设置已保存，下载列表已按新设置重新加载")

    def reload_manifest(self):
        self.set_status("正在刷新版本清单…")
        q = run_async(lambda: mf.fetch_manifest(force=True), on_done=self._manifest_loaded, on_error=self._manifest_err)
        poll_queue(self.root, q, self._manifest_loaded, self._manifest_err)

    def open_game_dir(self):
        os.startfile(str(paths.game_dir()))

    def _browse_game_dir(self):
        d = filedialog.askdirectory(title="选择游戏目录（下载/运行 .minecraft 的位置）")
        if d:
            self.game_dir_var.set(d)

    def open_mcl_dir(self):
        os.startfile(str(paths.mcl_dir()))

    def _refresh_statuses(self):
        for key, _ in VERSION_TABS:
            self.refresh_version_tab(key)

    # ================================================================ 工具
    def _find_entry(self, vid):
        for v in mf.list_versions(self.manifest):
            if v.get("id") == vid:
                return v
        # 本地版本（如已改名/清单外的整合包版本）：直接读本地 json
        p = paths.versions_dir() / vid / f"{vid}.json"
        if p.exists():
            try:
                with open(p, "r", encoding="utf-8") as f:
                    return {"id": vid, "url": "", "json": json.load(f)}
            except Exception:  # noqa: BLE001
                return {"id": vid, "url": ""}
        return None

    def _version_json_typed(self, entry):
        """取官方版本 json，并把清单里标定的类型写进去。

        官方版本清单把预览版单独放在 snapshots 里（type=snapshot），但直接拿到的
        json 有时是 release；不纠正的话下载出来的版本列表里还是草方块图标 + 正式版。
        """
        vj = install.get_version_json(entry)
        t = str(entry.get("type") or "").strip()
        if t:
            vj["type"] = t
        return vj

    def _fix_version_types(self):
        """把以前下坏的 type 就地改正（只看能按版本号判断出来的预览版/愚人节版）。"""
        try:
            vdir = paths.versions_dir()
        except Exception:  # noqa: BLE001
            return
        if not vdir.is_dir():
            return
        for d in vdir.iterdir():
            if not d.is_dir():
                continue
            jf = d / f"{d.name}.json"
            if not jf.exists():
                continue
            try:
                vj = json.loads(jf.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                continue
            if not isinstance(vj, dict) or vj.get("_mclModpackDir"):
                continue
            t = content.effective_type(vj, d.name)
            if t != str(vj.get("type") or ""):
                vj["type"] = t
                try:
                    jf.write_text(json.dumps(vj, ensure_ascii=False, indent=2), encoding="utf-8")
                    logging.getLogger("mcl.ui").info("修正版本类型 %s -> %s", d.name, t)
                except OSError:
                    pass

    def set_status(self, text):
        self.status.set(text)


def load_version_settings(vid: str) -> dict:
    """读取某版本的独立设置（MCL\\cache\\version_settings.json）。"""
    p = paths.mcl_dir() / "cache" / "version_settings.json"
    try:
        with open(p, "r", encoding="utf-8") as f:
            d = json.load(f)
    except Exception:  # noqa: BLE001
        return {}
    return d.get(vid, {}) if isinstance(d, dict) else {}


# ================================================================ 版本设置窗口（HMCL 风格：概览 / 设置 / Mod管理）
class VersionSettings:
    """针对单个游戏版本的设置窗口。"""

    def __init__(self, parent, app, vid, splash=None):
        self.app = app
        self.splash = splash
        self.vid = vid
        self.vs = load_version_settings(vid)
        self.top = tk.Toplevel(parent)
        self.top.title(f"版本设置 - {vid}")
        self.top.geometry("880x660")
        self.top.minsize(780, 580)
        self.top.configure(bg=BG)
        self.top.transient(parent if isinstance(parent, tk.Tk) else parent.winfo_toplevel())
        self.top.update_idletasks()
        try:
            sw, sh = self.top.winfo_screenwidth(), self.top.winfo_screenheight()
            self.top.geometry(f"880x660+{max(0, (sw - 880) // 2)}+{max(0, (sh - 660) // 3)}")
        except Exception:  # noqa: BLE001
            pass
        self.top.lift()
        self.top.focus_force()
        self._build()
        self.top.after(150, self._refresh_mods)

    # ---------------------------------------------------------- 数据
    def _save(self):
        p = paths.mcl_dir() / "cache" / "version_settings.json"
        try:
            with open(p, "r", encoding="utf-8") as f:
                d = json.load(f)
        except Exception:  # noqa: BLE001
            d = {}
        if not isinstance(d, dict):
            d = {}
        d[self.vid] = self.vs
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)

    def _game_dir(self):
        # 整合包版本：mods/存档/截图都在整合包实例目录里（启动时 --gameDir 指的就是它），
        # 不能按版本隔离目录去算，否则 Mod 管理会看到空文件夹
        gd = str(self.vs.get("gameDir") or "")
        if gd:
            return Path(gd)
        iso = self.vs.get("isolation")
        if iso == "on":
            return paths.version_game_dir(self.vid)
        if iso == "off":
            return paths.game_dir()
        return paths.version_game_dir(self.vid) if self.app.cfg.get("versionIsolation", True) else paths.game_dir()

    def _version_json(self):
        p = paths.versions_dir() / self.vid / f"{self.vid}.json"
        try:
            with open(p, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:  # noqa: BLE001
            return None

    def _loader(self, vj):
        if not vj:
            return None
        # 整合包版本的 json 只是个指针（继承底层 Forge/Fabric 版本），
        # 必须先合并继承链，才能看出它到底跑在什么加载器上
        try:
            vj = install.resolve_inherited(vj)
        except Exception:  # noqa: BLE001
            pass
        joined = " ".join(str(l.get("name", "")) for l in vj.get("libraries", [])).lower()
        for key, label in (("fabric", "Fabric"), ("neoforge", "NeoForge"), ("forge", "Forge"),
                           ("liteloader", "LiteLoader"), ("quilt", "Quilt")):
            if key in joined:
                return label
        return None

    def _type_label(self, vj):
        t = content.effective_type(vj, self.vid)
        m = {"release": "正式版", "snapshot": "预览版", "old_beta": "远古版(beta)", "old_alpha": "远古版(alpha)",
             "april": "愚人节版"}
        return m.get(t, str(t))

    # ---------------------------------------------------------- 界面
    def _build(self):
        nb = ttk.Notebook(self.top)
        nb.pack(fill="both", expand=True, padx=10, pady=(10, 8))
        self._build_overview(nb)
        self._build_version_settings(nb)
        self._build_mods(nb)
        self._build_export(nb)

    def _row(self, parent):
        f = tk.Frame(parent, bg=PANEL)
        f.pack(fill="x", padx=14, pady=4)
        return f

    # ---- 概览
    def _build_overview(self, nb):
        tab = tk.Frame(nb, bg=PANEL)
        nb.add(tab, text="概览")
        vj = self._version_json()
        loader = self._loader(vj)
        ttype = self._type_label(vj)
        tk.Label(tab, text=self.vid, font=("Segoe UI", 16, "bold"), fg=FG, bg=PANEL).pack(anchor="w", padx=16, pady=(18, 0))
        tk.Label(tab, text=f"{ttype}  {'· ' + loader if loader else '(原版)'}",
                 font=(FONT, 10), fg=FG_DIM, bg=PANEL).pack(anchor="w", padx=16)
        gd = str(self.vs.get("gameDir") or "")
        if gd:
            tk.Label(tab, text="整合包目录：" + gd, font=(FONT, 9), fg=FG_DIM, bg=PANEL,
                     wraplength=780, justify="left").pack(anchor="w", padx=16, pady=(2, 0))

        self._row(tab)
        tk.Label(tab, text="个性化", font=(FONT, 11, "bold"), fg=ACCENT, bg=PANEL).pack(anchor="w", padx=16, pady=(10, 2))
        r = self._row(tab)
        tk.Button(r, text="修改版本名", command=self._rename, bg=PANEL2, fg=FG, relief="flat", padx=10).pack(side="left", padx=(16, 8), pady=4)
        tk.Button(r, text="修改版本描述", command=self._edit_desc, bg=PANEL2, fg=FG, relief="flat", padx=10).pack(side="left", padx=8, pady=4)
        if self.vs.get("desc"):
            tk.Label(tab, text="描述：" + self.vs.get("desc", ""), font=(FONT, 9), fg=FG_DIM, bg=PANEL).pack(anchor="w", padx=16)

        self._row(tab)
        tk.Label(tab, text="快捷方式", font=(FONT, 11, "bold"), fg=ACCENT, bg=PANEL).pack(anchor="w", padx=16, pady=(10, 2))
        r = self._row(tab)
        tk.Button(r, text="版本文件夹", command=lambda: os.startfile(str(self._game_dir() if gd else paths.versions_dir() / self.vid)), bg=PANEL2, fg=FG, relief="flat", padx=10).pack(side="left", padx=(16, 8), pady=4)
        tk.Button(r, text="存档文件夹", command=lambda: self._open_sub("saves"), bg=PANEL2, fg=FG, relief="flat", padx=10).pack(side="left", padx=8, pady=4)
        tk.Button(r, text="截图文件夹", command=lambda: self._open_sub("screenshots"), bg=PANEL2, fg=FG, relief="flat", padx=10).pack(side="left", padx=8, pady=4)
        tk.Button(r, text="Mods文件夹", command=lambda: self._open_sub("mods"), bg=PANEL2, fg=FG, relief="flat", padx=10).pack(side="left", padx=8, pady=4)

        self._row(tab)
        tk.Label(tab, text="高级管理", font=(FONT, 11, "bold"), fg=ACCENT, bg=PANEL).pack(anchor="w", padx=16, pady=(10, 2))
        r = self._row(tab)
        tk.Button(r, text="补全文件", command=self._repair_files, bg=PANEL2, fg=FG, relief="flat", padx=10).pack(side="left", padx=(16, 8), pady=4)
        tk.Button(r, text="删除版本", command=self._delete_version, bg="#3a2023", fg=ERR, relief="flat", padx=10).pack(side="left", padx=8, pady=4)
        tk.Label(tab, text="  删除版本将移除 .minecraft\\versions\\" + self.vid + " 整个文件夹（含该版本存档）。",
                 font=(FONT, 9), fg=FG_DIM, bg=PANEL).pack(anchor="w", padx=16, pady=(4, 0))

    def _open_sub(self, sub):
        d = self._game_dir() / sub
        d.mkdir(parents=True, exist_ok=True)
        os.startfile(str(d))

    def _rename(self):
        new = simpledialog.askstring("修改版本名", "输入新版本名（将重命名版本文件夹，存档随目录一起移动）：",
                                     initialvalue=self.vid, parent=self.top)
        if not new or new.strip() == self.vid:
            return
        new = new.strip()
        old_dir = paths.versions_dir() / self.vid
        new_dir = paths.versions_dir() / new
        if new_dir.exists():
            messagebox.showerror("错误", f"已存在同名版本 {new}", parent=self.top)
            return
        try:
            os.rename(str(old_dir), str(new_dir))
            for old_name in (self.vid + ".jar", self.vid + ".json"):
                src = new_dir / old_name
                if src.exists():
                    os.rename(str(src), str(new_dir / old_name.replace(self.vid, new, 1)))
            # 迁移独立设置
            p = paths.mcl_dir() / "cache" / "version_settings.json"
            try:
                with open(p, "r", encoding="utf-8") as f:
                    d = json.load(f)
                if isinstance(d, dict) and self.vid in d:
                    d[new] = d.pop(self.vid)
                    with open(p, "w", encoding="utf-8") as f:
                        json.dump(d, f, ensure_ascii=False, indent=1)
            except Exception:  # noqa: BLE001
                pass
        except OSError as e:
            messagebox.showerror("错误", f"重命名失败：{e}", parent=self.top)
            return
        self.vid = new
        self.top.title(f"版本设置 - {new}")
        if self.splash:
            try:
                self.splash.vid_var.set(new)
            except Exception:  # noqa: BLE001
                pass
        messagebox.showinfo("完成", f"已重命名为 {new}。", parent=self.top)

    def _edit_desc(self):
        cur = self.vs.get("desc", "")
        text = simpledialog.askstring("修改版本描述", "输入版本描述：", initialvalue=cur, parent=self.top)
        if text is None:
            return
        self.vs["desc"] = text.strip()
        self._save()
        messagebox.showinfo("完成", "版本描述已保存。", parent=self.top)

    def _repair_files(self):
        vj = self._version_json()
        if not vj:
            messagebox.showwarning("提示", "本地缺少该版本的 version json，请先在下载页重新下载此版本。", parent=self.top)
            return
        # 整合包版本是指针 json，要先把底层版本合并进来才知道有哪些库/客户端文件
        try:
            vj = install.resolve_inherited(vj)
        except Exception:  # noqa: BLE001
            pass
        pd = ProgressDialog(self.top, f"补全文件 {self.vid}", "正在检查并补全缺失文件…")

        def done(_):
            self._repair_done(pd)

        def err(e):
            try:
                pd.close()
            except Exception:  # noqa: BLE001
                pass
            messagebox.showerror("补全文件失败", str(e), parent=self.top)

        q = run_async(lambda: install.ensure_version(vj, lambda m, d, t: (pd.set_text(m), pd.set(d, t))),
                      on_done=done, on_error=err)
        poll_queue(self.top, q, done, err)

    def _repair_done(self, pd):
        try:
            pd.close()
        except Exception:  # noqa: BLE001
            pass
        messagebox.showinfo("完成", "文件补全完成。", parent=self.top)

    def _delete_version(self):
        pack_dir = str((self._version_json() or {}).get("_mclModpackDir") or "")
        if pack_dir:
            msg = (f"「{self.vid}」是整合包 {Path(pack_dir).name} 对应的版本。\n"
                   f"删除后这个整合包不会再出现在启动页版本列表和整合包分栏里，"
                   f"整合包自己的文件（mods、存档）不会动。\n\n继续？")
        else:
            msg = f"确定删除版本 {self.vid}？\n将移除 versions\\{self.vid} 整个文件夹，此操作不可恢复。"
        if not messagebox.askyesno("删除版本", msg, parent=self.top):
            return
        d = paths.versions_dir() / self.vid
        try:
            shutil.rmtree(str(d), ignore_errors=True)
        except Exception as e:  # noqa: BLE001
            messagebox.showerror("错误", f"删除失败：{e}", parent=self.top)
            return
        # 整合包版本的删除要连实例记录一起清掉，否则下次启动又会自动补登记回来
        if pack_dir:
            try:
                insts = [i for i in (self.app.cfg.get("instances") or [])
                         if str(i.get("dir") or "") != pack_dir]
                self.app.cfg.set("instances", insts)
                self.app.instances = insts
                self.app.cfg.save()
                self.app._build_instances_area()
            except Exception:  # noqa: BLE001
                pass
        try:
            p = paths.mcl_dir() / "cache" / "version_settings.json"
            with open(p, "r", encoding="utf-8") as f:
                ds = json.load(f)
            if isinstance(ds, dict) and self.vid in ds:
                del ds[self.vid]
                with open(p, "w", encoding="utf-8") as f:
                    json.dump(ds, f, ensure_ascii=False, indent=1)
        except Exception:  # noqa: BLE001
            pass
        if self.splash:
            try:
                self.splash._poll_manifest()
            except Exception:  # noqa: BLE001
                pass
        self.top.destroy()
        messagebox.showinfo("完成", f"版本 {self.vid} 已删除。", parent=self._visible_parent())

    def _visible_parent(self):
        try:
            if self.splash and self.splash.top.winfo_exists():
                return self.splash.top
        except Exception:  # noqa: BLE001
            pass
        return self.app.root

    # ---- 设置
    def _build_version_settings(self, nb):
        tab = tk.Frame(nb, bg=PANEL)
        nb.add(tab, text="设置")
        tk.Label(tab, text="这些设置只对该游戏版本生效，不影响其他版本。",
                 font=(FONT, 10), fg=FG_DIM, bg=PANEL).pack(anchor="w", padx=16, pady=(14, 8))
        if self.vs.get("gameDir"):
            tk.Label(tab, text="整合包版本固定使用整合包自己的目录（mods/存档都在里面），下面的「版本隔离」对它不生效。",
                     font=(FONT, 9), fg=WARN, bg=PANEL, wraplength=780, justify="left").pack(anchor="w", padx=16, pady=(0, 6))

        def combo_row(label, key, options, vals):
            r = self._row(tab)
            tk.Label(r, text=label, font=(FONT, 10), fg=FG, bg=PANEL).pack(side="left", padx=(16, 12), pady=4)
            var = tk.StringVar(value=vals.get(self.vs.get(key, ""), options[0]))
            self._combos[key] = var
            ttk.Combobox(r, values=options, textvariable=var, state="readonly", width=14).pack(side="left", pady=4)
            return r

        self._combos = {}
        combo_row("版本隔离", "isolation", ["跟随全局", "开启", "关闭"], {"on": "开启", "off": "关闭", "": "跟随全局"})

        r = combo_row("游戏窗口标题", "windowTitleMode", ["跟随全局", "自定义"], {})
        self._title_entry = tk.Entry(r, bg=PANEL2, fg=FG, insertbackground=FG, relief="flat", width=30)
        self._title_entry.pack(side="left", padx=12, pady=4)
        self._title_entry.insert(0, self.vs.get("windowTitle", ""))

        combo_row("自定义信息", "customInfoMode", ["跟随全局", "自定义"], {})

        r = combo_row("Java", "javaMode", ["自动选择", "自定义路径"], {})
        self._java_entry = tk.Entry(r, bg=PANEL2, fg=FG, insertbackground=FG, relief="flat", width=30)
        self._java_entry.pack(side="left", padx=12, pady=4)
        self._java_entry.insert(0, self.vs.get("javaPath", ""))
        tk.Button(r, text="浏览", command=self._browse_java, bg=PANEL2, fg=FG, relief="flat", padx=8).pack(side="left", pady=4)

        r = combo_row("内存分配", "memoryMode", ["跟随全局", "自动配置", "自定义"], {})
        self._mem_entry = tk.Entry(r, bg=PANEL2, fg=FG, insertbackground=FG, relief="flat", width=10)
        self._mem_entry.pack(side="left", padx=12, pady=4)
        self._mem_entry.insert(0, str(self.vs.get("memoryMB", "")))
        tk.Label(r, text="MB", font=(FONT, 9), fg=FG_DIM, bg=PANEL).pack(side="left", pady=4)

        combo_row("启动游戏前进行内存优化", "optimizeMemory", ["跟随全局", "开启", "关闭"],
                  {"on": "开启", "off": "关闭", "": "跟随全局"})

        r = self._row(tab)
        ttk.Button(r, text="保存设置", command=self._save_version_settings).pack(side="left", padx=(16, 8), pady=10)

    def _browse_java(self):
        f = filedialog.askopenfilename(parent=self.top, title="选择 java.exe",
                                       filetypes=[("Java 可执行文件", "*.exe")])
        if f:
            self._java_entry.delete(0, "end")
            self._java_entry.insert(0, f)

    def _save_version_settings(self):
        mode_map = {"开启": "on", "关闭": "off", "跟随全局": ""}
        self.vs["isolation"] = mode_map.get(self._combos["isolation"].get(), "")
        self.vs["windowTitleMode"] = self._combos["windowTitleMode"].get()
        self.vs["windowTitle"] = self._title_entry.get().strip()
        self.vs["customInfoMode"] = self._combos["customInfoMode"].get()
        self.vs["javaMode"] = self._combos["javaMode"].get()
        self.vs["javaPath"] = self._java_entry.get().strip()
        self.vs["memoryMode"] = self._combos["memoryMode"].get()
        try:
            mem = int(self._mem_entry.get().strip() or 0)
            self.vs["memoryMB"] = mem if mem >= 256 else ""
        except ValueError:
            self.vs["memoryMB"] = ""
        self.vs["optimizeMemory"] = mode_map.get(self._combos["optimizeMemory"].get(), "")
        self._save()
        messagebox.showinfo("完成", "版本设置已保存，下次启动生效。", parent=self.top)

    # ---- Mod 管理
    def _build_mods(self, nb):
        tab = tk.Frame(nb, bg=PANEL)
        nb.add(tab, text="Mod管理")
        self._mods_tab = tab
        vj = self._version_json()
        loader = self._loader(vj)
        self._mods_loader = loader

        head = tk.Frame(tab, bg=PANEL)
        head.pack(fill="x", padx=16, pady=(12, 6))
        tk.Label(head, text="Mod 管理" + (f"  ·  {loader}" if loader else "  ·  原版"),
                 font=(FONT, 11, "bold"), fg=ACCENT, bg=PANEL).pack(side="left")

        bar = tk.Frame(tab, bg=PANEL)
        bar.pack(fill="x", padx=16, pady=4)
        self._search_var = tk.StringVar()
        ttk.Entry(bar, textvariable=self._search_var, width=26).pack(side="left", padx=(0, 10))
        tk.Button(bar, text="打开文件夹", command=lambda: self._open_sub("mods"), bg=PANEL2, fg=FG, relief="flat", padx=8).pack(side="left", padx=4)
        tk.Button(bar, text="从文件安装", command=self._install_from_file, bg=PANEL2, fg=FG, relief="flat", padx=8).pack(side="left", padx=4)
        tk.Button(bar, text="下载新 Mod", command=self._goto_download, bg=PANEL2, fg=FG, relief="flat", padx=8).pack(side="left", padx=4)
        tk.Button(bar, text="全选", command=self._select_all, bg=PANEL2, fg=FG, relief="flat", padx=8).pack(side="left", padx=4)
        tk.Button(bar, text="刷新", command=self._refresh_mods, bg=PANEL2, fg=FG, relief="flat", padx=8).pack(side="left", padx=4)
        self._search_var.trace_add("write", lambda *_: self._refresh_mods())

        body = tk.Frame(tab, bg=PANEL)
        body.pack(fill="both", expand=True, padx=16, pady=4)
        self._mod_list = tk.Listbox(body, bg=PANEL2, fg=FG, selectmode="extended", relief="flat",
                                    highlightthickness=0, font=(FONT, 10))
        sb = ttk.Scrollbar(body, orient="vertical", command=self._mod_list.yview)
        self._mod_list.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self._mod_list.pack(side="left", fill="both", expand=True)

        bottom = tk.Frame(tab, bg=PANEL)
        bottom.pack(fill="x", padx=16, pady=6)
        tk.Button(bottom, text="禁用选中", command=lambda: self._set_mods_enabled(False), bg=PANEL2, fg=FG, relief="flat", padx=8).pack(side="left", padx=4)
        tk.Button(bottom, text="启用选中", command=lambda: self._set_mods_enabled(True), bg=PANEL2, fg=FG, relief="flat", padx=8).pack(side="left", padx=4)
        tk.Button(bottom, text="删除选中", command=self._delete_mods, bg="#3a2023", fg=ERR, relief="flat", padx=8).pack(side="left", padx=4)
        self._mods_hint = tk.Label(tab, text="", font=(FONT, 9), fg=FG_DIM, bg=PANEL)

        if not loader:
            self._show_no_loader(tab)

    # ------------------------------------------------------------ 导出（仿 PCL2）
    @staticmethod
    def _name_list(paths, limit=3, suffix=""):
        """把文件/文件夹名拼成「a、b、c…等 N 个」的简短说明"""
        names = []
        for p in paths:
            n = p.name
            if suffix and n.endswith(suffix):
                n = n[: -len(suffix)]
            names.append(n)
        if not names:
            return ""
        if len(names) <= limit:
            return "、".join(names)
        return "、".join(names[:limit]) + f"…等 {len(names)} 个"

    def _export_hint(self, key):
        """按磁盘实际情况给出该条目的说明文字（PCL 风格：标题 + 灰字）"""
        gd = Path(self._game_dir())
        try:
            if key == "mods":
                jars = sorted((gd / "mods").glob("*.jar")) if (gd / "mods").is_dir() else []
                if not jars:
                    return "没有 Mod"
                return f"共 {len(jars)} 个：{self._name_list(jars)}"
            if key == "mods_off":
                jars = sorted((gd / "mods").glob("*.jar.disabled")) if (gd / "mods").is_dir() else []
                if not jars:
                    return "没有已禁用的 Mod"
                return f"共 {len(jars)} 个：{self._name_list(jars, suffix='.disabled')}"
            if key == "resourcepacks":
                items = sorted((gd / "resourcepacks").iterdir()) if (gd / "resourcepacks").is_dir() else []
                if not items:
                    return "没有资源包"
                return f"已下载 {len(items)} 个：{self._name_list(items)}"
            if key == "shaders":
                items = sorted((gd / "shaderpacks").iterdir()) if (gd / "shaderpacks").is_dir() else []
                if not items:
                    return "没有光影包"
                return f"已下载 {len(items)} 个：{self._name_list(items)}"
            if key == "saves":
                n = len([p for p in (gd / "saves").iterdir() if p.is_dir()]) if (gd / "saves").is_dir() else 0
                return f"共 {n} 个存档" if n else "没有存档"
            if key == "screenshots":
                n = len(list((gd / "screenshots").glob("*.png"))) if (gd / "screenshots").is_dir() else 0
                return f"共 {n} 张" if n else "没有截图"
            if key == "maps":
                n = len(list((gd / "saves").glob("*/data/map_*"))) if (gd / "saves").is_dir() else 0
                return f"共 {n} 个地图" if n else "没有已创建的地图"
            if key == "servers":
                return "servers.dat" if (gd / "servers.dat").is_file() else "没有服务器列表"
            if key == "launcher":
                return "MCL.exe"
            if key == "body":
                return f"本版本 · {self.vid}"
            if key == "vcfg":
                return "独立版本设置"
            if key == "personal":
                return "options.txt 等"
            if key == "modcfg":
                return "config、defaultconfigs"
        except Exception:  # noqa: BLE001
            pass
        return ""

    def _toggle_export_group(self, gv, keys, forced_keys=()):
        on = bool(gv.get())
        for k in keys:
            if k in forced_keys:
                continue
            try:
                self._export_vars[k].set(on)
            except Exception:  # noqa: BLE001
                pass
            for pv in (self._pick_vars.get(k) or {}).values():
                try:
                    pv.set(on)
                except Exception:  # noqa: BLE001
                    pass

    def _sync_export_group(self, gvar, keys):
        try:
            gvar.set(any(self._export_vars[k].get() for k in keys))
        except Exception:  # noqa: BLE001
            pass

    def _export_group(self, parent, title, keys, hint, var=None, forced_keys=(), forced=False):
        gv = var if var is not None else tk.BooleanVar(value=True)
        row = tk.Frame(parent, bg=PANEL2)
        row.pack(fill="x", pady=(7, 1))
        cb = tk.Checkbutton(row, text=title, variable=gv, font=(FONT, 10, "bold"), fg=FG, bg=PANEL2,
                            selectcolor=PANEL2, activebackground=PANEL2, activeforeground=FG,
                            anchor="w", padx=2, highlightthickness=0, cursor="hand2",
                            command=lambda: self._toggle_export_group(gv, keys, forced_keys))
        cb.pack(side="left")
        if forced:
            cb.pack_forget()
            cb.destroy()
            gv.set(True)
            tk.Label(row, text=title, font=(FONT, 10, "bold"), fg=FG, bg=PANEL2,
                     padx=2).pack(side="left")
        tk.Label(row, text=hint, font=(FONT, 9), fg=FG_DIM, bg=PANEL2).pack(side="left", padx=(12, 0))
        return gv

    def _export_child(self, parent, key, label, hint, gvar=None, gkeys=None, forced=False, pick_key=None):
        v = tk.BooleanVar(value=True if forced else (key in content.EXPORT_DEFAULT_ON))
        self._export_vars[key] = v
        row = tk.Frame(parent, bg=PANEL2)
        row.pack(fill="x", pady=1)
        cb = tk.Checkbutton(row, text=label, variable=v, font=(FONT, 10), fg=FG, bg=PANEL2,
                            selectcolor=PANEL2, activebackground=PANEL2, activeforeground=FG,
                            anchor="w", padx=2, highlightthickness=0, cursor="hand2",
                            command=(lambda: self._on_agg_toggle(v, pick_key)) if pick_key else None)
        cb.pack(side="left", padx=(26, 0))
        if forced:
            cb.configure(state="disabled")
            v.set(True)
        if hint:
            lab = tk.Label(row, text=hint, font=(FONT, 9), fg=FG_DIM, bg=PANEL2,
                           justify="left", anchor="w")
            if len(hint) > 44:
                lab.configure(wraplength=690)
                lab.pack(side="left", padx=(12, 8), fill="x", expand=True)
            else:
                lab.pack(side="left", padx=(12, 0))
        if gvar is not None and gkeys:
            v.trace_add("write", lambda *_: self._sync_export_group(gvar, gkeys))
        if pick_key:
            self._pick_agg[pick_key] = v

    def _export_items(self, parent, key, sub, patterns, agg_var):
        """把某个目录里已下载的每个文件/文件夹，列成可勾选的独立子项"""
        self._pick_vars[key] = {}
        self._pick_agg[key] = agg_var
        d = Path(self._game_dir()) / sub
        if not d.is_dir():
            return
        rows = []
        for p in sorted(d.iterdir()):
            try:
                if p.is_dir():
                    rows.append((p.name, "文件夹"))
                elif any(p.name.endswith(x) for x in patterns):
                    sz = p.stat().st_size
                    txt = f"{sz / 1048576:.1f} MB" if sz >= 1048576 else f"{max(1, sz // 1024)} KB"
                    rows.append((p.name, txt))
            except OSError:
                continue
        for name, hint in rows:
            pv = tk.BooleanVar(value=True)
            row = tk.Frame(parent, bg=PANEL2)
            row.pack(fill="x")
            tk.Checkbutton(row, text=name, variable=pv, font=(FONT, 9), fg=FG_DIM, bg=PANEL2,
                           selectcolor=PANEL2, activebackground=PANEL2, activeforeground=FG,
                           anchor="w", padx=2, highlightthickness=0, cursor="hand2",
                           command=lambda k=key: self._sync_pick_done(k)).pack(side="left", padx=(52, 0))
            tk.Label(row, text=hint, font=(FONT, 9), fg=FG_DIM, bg=PANEL2).pack(side="left", padx=(10, 0))
            self._pick_vars[key][name] = pv
            pv.trace_add("write", lambda *_, k=key: self._sync_pick_done(k))

    def _on_agg_toggle(self, agg_var, pick_key):
        """勾/取消父项时，把它下面每个文件一起勾/取消"""
        try:
            on = bool(agg_var.get())
            for pv in self._pick_vars.get(pick_key, {}).values():
                pv.set(on)
        except Exception:  # noqa: BLE001
            pass

    def _sync_pick_done(self, key):
        agg = self._pick_agg.get(key)
        picks = self._pick_vars.get(key) or {}
        if agg is None or not picks:
            return
        try:
            agg.set(any(pv.get() for pv in picks.values()))
        except Exception:  # noqa: BLE001
            pass

    def _build_export(self, nb):
        tab = tk.Frame(nb, bg=PANEL)
        nb.add(tab, text="导出")
        tab.grid_columnconfigure(0, weight=1)
        tab.grid_rowconfigure(1, weight=1)
        self._export_vars = {}
        self._pick_vars = {}
        self._pick_agg = {}
        names = {k: l for k, l, _h in content.EXPORT_SECTIONS}

        # 顶部：整合包名称 + 整合包版本
        top = tk.Frame(tab, bg=PANEL)
        top.grid(row=0, column=0, sticky="ew", padx=16, pady=(10, 6))
        tk.Label(top, text="整合包名称", font=(FONT, 9), fg=FG_DIM, bg=PANEL).pack(side="left")
        self._export_name = tk.StringVar(value=self.vid)
        tk.Entry(top, textvariable=self._export_name, font=(FONT, 10), bg=PANEL2, fg=FG, relief="flat",
                 insertbackground=FG, width=32).pack(side="left", padx=(8, 20), ipady=4)
        tk.Label(top, text="整合包版本", font=(FONT, 9), fg=FG_DIM, bg=PANEL).pack(side="left")
        self._export_ver = tk.StringVar(value="1.0.0")
        tk.Entry(top, textvariable=self._export_ver, font=(FONT, 10), bg=PANEL2, fg=FG, relief="flat",
                 insertbackground=FG, width=10).pack(side="left", padx=(8, 0), ipady=4)

        # 导出内容清单（树状：分组 → 子项，可滚动）
        card = tk.Frame(tab, bg=PANEL2)
        tk.Label(card, text="导出内容清单", font=(FONT, 11, "bold"), fg=FG, bg=PANEL2).pack(anchor="w", padx=12, pady=(6, 2))
        wrap = tk.Frame(card, bg=PANEL2)
        wrap.pack(fill="both", expand=True, padx=(10, 4), pady=(0, 6))
        cv = tk.Canvas(wrap, bg=PANEL2, highlightthickness=0, bd=0, takefocus=0)
        sb = ttk.Scrollbar(wrap, orient="vertical", command=cv.yview)
        cv.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        cv.pack(side="left", fill="both", expand=True)
        body = tk.Frame(cv, bg=PANEL2)
        _win = cv.create_window((0, 0), window=body, anchor="nw")
        body.bind("<Configure>", lambda e: cv.configure(scrollregion=cv.bbox("all")))
        cv.bind("<Configure>", lambda e: cv.itemconfigure(_win, width=e.width))

        def _wheel(e):
            try:
                cv.yview_scroll(int(-e.delta / 120), "units")
            except Exception:  # noqa: BLE001
                pass
            return "break"

        for w in (cv, body):
            w.bind("<MouseWheel>", _wheel)

        # 游戏本体（强制导出，勾状态固定）
        self._export_vars["body"] = tk.BooleanVar(value=True)
        gv1 = self._export_group(body, "游戏本体", ("vcfg", "personal", "maps"),
                                 self._export_hint("body"), var=self._export_vars["body"], forced=True)
        g1 = ("vcfg", "personal", "maps")
        for k in g1:
            self._export_child(body, k, names.get(k, k), self._export_hint(k) or "", gvar=gv1, gkeys=g1)
        g2 = ("mods", "mods_off", "modcfg")
        gv2 = self._export_group(body, "Mod", g2, "")
        for k in g2:
            self._export_child(body, k, names.get(k, k), self._export_hint(k), gvar=gv2, gkeys=g2,
                               pick_key=("mods" if k == "mods" else None))
            if k == "mods":
                self._export_items(body, "mods", "mods", (".jar",), self._export_vars["mods"])
        g3 = ("resourcepacks", "shaders")
        gv3 = self._export_group(body, "资源包与光影", g3, "")
        for k in g3:
            self._export_child(body, k, names.get(k, k), self._export_hint(k), gvar=gv3, gkeys=g3,
                               pick_key=k)
            if k == "resourcepacks":
                self._export_items(body, k, "resourcepacks", (".zip", ".jar"), self._export_vars[k])
            elif k == "shaders":
                self._export_items(body, k, "shaderpacks", (".zip",), self._export_vars[k])
        g4 = ("saves", "screenshots", "servers", "launcher")
        gv4 = self._export_group(body, "其他内容", g4, "")
        for k in g4:
            self._export_child(body, k, names.get(k, k), self._export_hint(k), gvar=gv4, gkeys=g4)
        for gv, gkeys in ((gv2, g2), (gv3, g3), (gv4, g4)):
            self._sync_export_group(gv, gkeys)

        # 装了什么就默认勾什么：光影包 / 已绘制的地图
        gd = Path(self._game_dir())
        for key, sub, pat in (("shaders", "shaderpacks", "*"), ("maps", "saves", "*/data/map_*")):
            has = any((gd / sub).glob(pat)) if (gd / sub).is_dir() else False
            if has:
                self._export_vars[key].set(True)

        # 开始导出（先占底部，保证不被裁掉）
        bottom = tk.Frame(tab, bg=PANEL)
        bottom.grid(row=3, column=0, sticky="ew", padx=16, pady=(2, 8))
        tk.Button(bottom, text="开始导出", command=self._do_export, bg=ACCENT, fg="#ffffff",
                  activebackground=ACCENT, activeforeground="#ffffff", relief="flat",
                  font=(FONT, 11, "bold"), padx=30, pady=5, cursor="hand2",
                  highlightthickness=0).pack(side="left")
        self._export_msg = tk.Label(bottom, text="", font=(FONT, 9), fg=FG_DIM, bg=PANEL)
        self._export_msg.pack(side="left", padx=12)

        # 高级选项（折叠）
        self._adv_open = tk.BooleanVar(value=False)
        advwrap = tk.Frame(tab, bg=PANEL)
        advwrap.grid(row=2, column=0, sticky="ew", padx=16, pady=(0, 0))
        tk.Checkbutton(advwrap, text="高级选项", variable=self._adv_open, font=(FONT, 10), fg=FG_DIM,
                       bg=PANEL, selectcolor=PANEL2, activebackground=PANEL, activeforeground=FG,
                       anchor="w", highlightthickness=0, cursor="hand2",
                       command=self._toggle_adv).pack(anchor="w")
        self._adv_box = tk.Frame(advwrap, bg=PANEL)
        row = tk.Frame(self._adv_box, bg=PANEL)
        row.pack(anchor="w", padx=(26, 0), pady=(2, 0))
        tk.Label(row, text="导出格式", font=(FONT, 9), fg=FG_DIM, bg=PANEL).pack(side="left")
        self._export_fmt = tk.StringVar(value="zip")
        ttk.Combobox(row, textvariable=self._export_fmt, values=["zip", "mrpack", "rar"],
                     state="readonly", width=9).pack(side="left", padx=(8, 14))
        tk.Label(row, text="zip 最通用；mrpack 供 Modrinth 启动器识别；rar 需要 WinRAR",
                 font=(FONT, 9), fg=FG_DIM, bg=PANEL).pack(side="left")

        # 最后才 pack 清单卡片：底部按钮与高级选项先占位，卡片只吃剩余空间
        card.grid(row=1, column=0, sticky="nsew", padx=16, pady=(0, 4))

    def _toggle_adv(self):
        try:
            if self._adv_open.get():
                self._adv_box.pack(anchor="w", fill="x")
            else:
                self._adv_box.pack_forget()
        except Exception:  # noqa: BLE001
            pass

    def _ask_export_format(self):
        dlg = tk.Toplevel(self.top)
        dlg.title("选择导出格式")
        dlg.configure(bg=BG)
        dlg.resizable(False, False)
        try:
            if self.top.winfo_ismapped():
                dlg.transient(self.top)
        except tk.TclError:
            pass
        dlg.grab_set()
        res = {"v": None}
        var = tk.StringVar(value="zip")
        tk.Label(dlg, text="导出成什么格式？", font=(FONT, 11, "bold"), fg=FG, bg=BG).pack(anchor="w", padx=16, pady=(14, 6))
        for val, label, hint in (("zip", ".zip", "最通用，谁都能解压"),
                                 ("mrpack", ".mrpack", "Modrinth 整合包，启动器能直接识别"),
                                 ("rar", ".rar", "需要 WinRAR（本机已装）")):
            r = tk.Frame(dlg, bg=BG)
            r.pack(fill="x", padx=16, pady=2)
            tk.Radiobutton(r, text=label, variable=var, value=val, font=(FONT, 10), fg=FG, bg=BG,
                           selectcolor=PANEL2, activebackground=BG, activeforeground=FG,
                           highlightthickness=0).pack(side="left")
            tk.Label(r, text=hint, font=(FONT, 9), fg=FG_DIM, bg=BG).pack(side="left", padx=(10, 0))
        bar = tk.Frame(dlg, bg=BG)
        bar.pack(fill="x", padx=16, pady=(10, 14))

        def ok():
            res["v"] = var.get()
            dlg.destroy()

        ttk.Button(bar, text="开始导出", command=ok).pack(side="right")
        ttk.Button(bar, text="取消", command=dlg.destroy).pack(side="right", padx=(0, 8))
        dlg.update_idletasks()
        x = self.top.winfo_rootx() + (self.top.winfo_width() - dlg.winfo_width()) // 2
        y = self.top.winfo_rooty() + (self.top.winfo_height() - dlg.winfo_height()) // 3
        dlg.geometry(f"+{max(x, 0)}+{max(y, 0)}")
        self.top.wait_window(dlg)
        return res["v"]

    def _export_deps(self, vj):
        src = (vj.get("inheritsFrom") if isinstance(vj, dict) else "") or ""
        deps = {"minecraft": (src.split("-")[0] or self.vid.split("-")[0])}
        for key, pat in (("fabric-loader", r"fabric[-_ ]([\d.]+)"),
                         ("quilt-loader", r"quilt[-_ ]([\d.]+)"),
                         ("neoforge", r"neoforge[-_ ]([\d.]+)"),
                         ("forge", r"forge[-_ ]([\d.]+)")):
            m = re.search(pat, src or self.vid, re.I)
            if m:
                deps[key] = m.group(1)
                break
        return deps

    def _do_export(self):
        fmt = (self._export_fmt.get() or "zip").strip().lower()
        if fmt not in ("zip", "mrpack", "rar"):
            fmt = "zip"
        pack_name = (self._export_name.get() or "").strip() or self.vid
        pack_ver = (self._export_ver.get() or "").strip() or "1.0.0"
        name = net.sanitize_filename(pack_name) or "mcl-export"
        types = {"zip": ("ZIP 压缩包", "*.zip"), "mrpack": ("Modrinth 整合包", "*.mrpack"),
                 "rar": ("RAR 压缩包", "*.rar")}[fmt]
        dest = filedialog.asksaveasfilename(parent=self.top, title="导出到",
                                            defaultextension="." + fmt,
                                            initialfile=f"{name}.{fmt}", filetypes=[types])
        if not dest:
            return
        opts = {k: bool(v.get()) for k, v in self._export_vars.items()}
        opts["pick"] = {k: {n for n, pv in d.items() if pv.get()}
                        for k, d in getattr(self, "_pick_vars", {}).items()}
        pd = ProgressDialog(self.top, "正在导出", "正在收集要导出的文件…", can_cancel=False)
        q = run_async(lambda: self._run_export(opts, fmt, dest, pd, pack_name, pack_ver))
        poll_queue(self.top, q, lambda r: self._export_ok(pd, r),
                   lambda e: self._export_fail(pd, e))

    def _run_export(self, opts, fmt, dest, pd, pack_name=None, pack_ver=None):
        vj = self._version_json() or {}
        gd = self._game_dir()
        vdir = paths.versions_dir() / self.vid
        exe = sys.executable if getattr(sys, "frozen", False) and str(sys.executable).lower().endswith(".exe") else None
        pd.set_text("正在收集要导出的文件…")
        files, note = content.collect_export(self.vid, gd, vdir, opts, launcher_exe=exe)
        meta = {"formatVersion": 1, "game": "minecraft", "versionId": pack_ver or "1.0.0",
                "name": pack_name or self.vid, "summary": f"MCL 导出的 {self.vid}",
                "files": [], "dependencies": self._export_deps(vj),
                "mclExport": {"version": self.vid, "sections": [k for k, v in opts.items() if v],
                              "created": time.strftime("%Y-%m-%d %H:%M:%S")}}
        pd.set_text(f"正在导出（{len(files)} 个文件）…")
        pd.set(0, 0)
        content.write_export_pack(files, dest, fmt, meta=meta,
                                  progress=lambda m, d, t: (pd.set_text(m), pd.set(0, 0)))
        return dest

    def _export_ok(self, pd, dest):
        pd.close()
        try:
            size = Path(dest).stat().st_size
        except OSError:
            size = 0
        self._export_msg.config(text=f"已导出：{Path(dest).name}  {human_size(size)}")
        messagebox.showinfo("导出完成", f"已导出到：\n{dest}\n\n大小：{human_size(size)}", parent=self.top)

    def _export_fail(self, pd, err):
        pd.close()
        logging.getLogger("mcl.ui").exception("导出失败: %s", err)
        messagebox.showerror("导出失败", str(err), parent=self.top)

    def _show_no_loader(self, tab):
        box = tk.Frame(tab, bg=PANEL2)
        box.pack(fill="x", padx=16, pady=20)
        tk.Label(box, text="该版本不可使用 Mod", font=("Segoe UI", 13, "bold"), fg=WARN, bg=PANEL2).pack(anchor="w", padx=14, pady=(12, 6))
        tk.Label(box, text="你需要先安装 Forge、Fabric 等 Mod 加载器才能使用 Mod，请在下载页面安装这些版本。",
                 font=(FONT, 9), fg=FG, bg=PANEL2, justify="left").pack(anchor="w", padx=14)
        tk.Label(box, text="如果你已经安装过了 Mod 加载器，那么你很可能选择了错误的版本，请点击版本选择按钮切换版本。",
                 font=(FONT, 9), fg=FG_DIM, bg=PANEL2, justify="left").pack(anchor="w", padx=14, pady=(2, 8))
        r = tk.Frame(box, bg=PANEL2)
        r.pack(anchor="w", padx=14, pady=(0, 12))
        ttk.Button(r, text="转到下载页面", command=self._goto_download).pack(side="left", padx=(0, 8))
        ttk.Button(r, text="版本选择", command=self._goto_version_pick).pack(side="left")

    def _goto_download(self):
        if self.splash:
            try:
                self.splash.open_main()
            except Exception:  # noqa: BLE001
                pass
        try:
            self.app.show_page("download")
        except Exception:  # noqa: BLE001
            pass
        try:
            self.top.destroy()
        except Exception:  # noqa: BLE001
            pass

    def _goto_version_pick(self):
        if self.splash:
            try:
                self.splash.pick_version()
            except Exception:  # noqa: BLE001
                pass
        try:
            self.top.destroy()
        except Exception:  # noqa: BLE001
            pass

    def _mods_dir(self):
        d = self._game_dir() / "mods"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _list_mods(self):
        d = self._mods_dir()
        try:
            names = [p.name for p in d.iterdir() if p.suffix.lower() == ".jar" or p.name.endswith(".jar.disabled")]
        except OSError:
            return []
        names.sort(key=str.lower)
        q = self._search_var.get().strip().lower()
        if q:
            names = [n for n in names if q in n.lower()]
        return names

    def _refresh_mods(self):
        if not hasattr(self, "_mod_list"):
            return
        names = self._list_mods()
        self._mod_list.delete(0, "end")
        for n in names:
            # 直接显示真实文件名：启用是 xxx.jar，禁用是 xxx.jar（已禁用）
            disp = n[:-len(".disabled")] + "（已禁用）" if n.endswith(".jar.disabled") else n
            self._mod_list.insert("end", disp)
            if n.endswith(".jar.disabled"):
                self._mod_list.itemconfig("end", foreground=FG_DIM)
        cnt = len(self._list_mods())
        self._mods_hint.config(text=f"共 {cnt} 个 Mod  ·  目录：{self._mods_dir()}")
        self._mods_hint.pack(anchor="w", padx=16, pady=(2, 6))

    def _selected_mods(self):
        sel = list(self._mod_list.curselection())
        names = self._list_mods()
        return [names[i] for i in sel if 0 <= i < len(names)]

    def _install_from_file(self):
        f = filedialog.askopenfilename(parent=self.top, title="选择 Mod 文件（.jar）",
                                       filetypes=[("Mod 文件", "*.jar")])
        if not f:
            return
        dest = self._mods_dir() / os.path.basename(f)
        try:
            shutil.copyfile(f, str(dest))
        except OSError as e:
            messagebox.showerror("错误", f"复制失败：{e}", parent=self.top)
            return
        self._refresh_mods()
        messagebox.showinfo("完成", f"已安装 Mod：{os.path.basename(f)}", parent=self.top)

    def _select_all(self):
        self._mod_list.selection_set(0, "end")

    def _set_mods_enabled(self, enable):
        """禁用：xxx.jar → xxx.jar.disabled；启用：再改回来。两个动作分开，各自只处理对应状态的文件。"""
        sel = self._selected_mods()
        if not sel:
            messagebox.showinfo("提示", "请先在列表里选中要操作的 Mod（可按住 Ctrl 多选）", parent=self.top)
            return
        d = self._mods_dir()
        changed = 0
        skipped = 0
        errors = []
        for n in sel:
            src = d / n
            is_disabled = n.endswith(".jar.disabled")
            if enable:
                if not is_disabled:
                    skipped += 1
                    continue
                dst = d / n[:-len(".disabled")]
            else:
                if is_disabled:
                    skipped += 1
                    continue
                dst = d / (n + ".disabled")
            try:
                if dst.exists():
                    errors.append(f"{dst.name} 已存在，先处理同名文件")
                    continue
                os.rename(str(src), str(dst))
                changed += 1
            except OSError as e:
                errors.append(f"{n}：{e}")
        self._refresh_mods()
        act = "启用" if enable else "禁用"
        msg = f"已{act} {changed} 个 Mod"
        if skipped:
            msg += f"；{skipped} 个本来就已经是{'启用' if enable else '禁用'}状态"
        self._mods_hint.config(text=msg + f"  ·  目录：{d}")
        if errors:
            messagebox.showwarning(f"{act}部分失败", "\n".join(errors[:8]), parent=self.top)

    def _delete_mods(self):
        sel = self._selected_mods()
        if not sel:
            return
        if not messagebox.askyesno("删除 Mod", f"确定删除选中的 {len(sel)} 个 Mod？", parent=self.top):
            return
        d = self._mods_dir()
        for n in sel:
            try:
                (d / n).unlink()
            except OSError:
                pass
        self._refresh_mods()


# ================================================================ 内容详情窗口（PCL2 风格：点击模组卡片打开）
class ContentDetail:
    """模组/资源包等内容的详情窗口：介绍、标签、版本列表、分页。"""

    def __init__(self, parent, app, key, hit):
        self.app = app
        self.key = key
        self.hit = hit
        self.pid = hit.get("project_id", "")
        self.source = "curseforge" if hit.get("source") == "curseforge" else "modrinth"
        self.versions = []
        self.detail = {}
        self.filter = "全部"
        self.page = 1
        self.per = 20
        self.top = tk.Toplevel(parent)
        self.top.title(hit.get("title", "详情"))
        # 跟随父窗口状态：全屏→真全屏；最大化→最大化；普通→按父窗口尺寸
        try:
            try:
                parent_is_fs = bool(parent.attributes("-fullscreen"))
            except Exception:  # noqa: BLE001
                parent_is_fs = False
            parent_state = "normal"
            try:
                parent_state = parent.state()
            except Exception:  # noqa: BLE001
                pass
            if parent_is_fs:
                self.top.attributes("-fullscreen", True)
            elif parent_state == "zoomed":
                self.top.state("zoomed")
            else:
                parent.update_idletasks()
                pw = parent.winfo_width()
                ph = parent.winfo_height()
                sw = self.top.winfo_screenwidth()
                sh = self.top.winfo_screenheight()
                if pw > 0 and ph > 0:
                    w = max(820, min(pw, sw))
                    h = max(560, min(ph, sh))
                    self.top.geometry(f"{w}x{h}")
                else:
                    self.top.geometry("920x660")
        except Exception:  # noqa: BLE001
            self.top.geometry("920x660")
        self.top.minsize(820, 560)
        self.top.configure(bg=BG)
        self._loading = tk.Label(self.top, text="正在加载详情…", font=(FONT, 11), fg=FG_DIM, bg=BG)
        self._loading.pack(pady=40)
        threading.Thread(target=self._load, daemon=True).start()

    # ---------------------------------------------------------- 加载
    def _load(self):
        # 详情/版本/前置 三路并行请求，避免串行排队造成长时间"加载中"
        results = {}

        def fetch(kind, fn):
            try:
                results[kind] = ("ok", fn())
            except Exception as e:  # noqa: BLE001
                results[kind] = ("err", str(e))

        threads = []
        if self.source == "curseforge":
            api_key = self.app.cfg.get("curseforgeKey", "")
            if not api_key and self.hit.get("cfw"):
                # 旧 CFWidget 结果：由 CFWidget 提供详情与版本直链
                for kind, fn in (("detail", lambda: content.cfwidget_project(self.hit.get("slug", ""))),
                                 ("versions", lambda: content.cfwidget_project(self.hit.get("slug", "")).get("cfw_versions", []) or [])):
                    t = threading.Thread(target=fetch, args=(kind, fn), daemon=True)
                    t.start()
                    threads.append(t)
                results["deps"] = ("ok", [])
            else:
                # 有密钥走官方 API，无密钥走镜像（curseforge_project_* 内部自动选择通道）
                for kind, fn in (("detail", lambda: content.curseforge_project_detail(api_key, self.pid)),
                                 ("versions", lambda: content.curseforge_project_versions(api_key, self.pid))):
                    t = threading.Thread(target=fetch, args=(kind, fn), daemon=True)
                    t.start()
                    threads.append(t)
                results["deps"] = ("ok", [])
        else:
            for kind, fn in (("detail", lambda: content.modrinth_project_detail(self.pid)),
                             ("versions", lambda: content.modrinth_project_versions(self.pid)),
                             ("deps", lambda: content.modrinth_project_dependencies(self.pid))):
                t = threading.Thread(target=fetch, args=(kind, fn), daemon=True)
                t.start()
                threads.append(t)
        self._join_load(threads, results)

    def _join_load(self, threads, results):
        alive = [t for t in threads if t.is_alive()]
        if alive:
            self.top.after(100, lambda: self._join_load(alive, results))
            return
        for kind in ("detail", "versions", "deps"):
            st, val = results.get(kind, ("err", "无数据"))
            if st == "err":
                self.top.after(0, lambda: self._load_fail(str(val)))
                return
        detail, versions, deps = results["detail"][1], results["versions"][1], results["deps"][1]
        self.top.after(0, lambda: self._render(detail, versions, deps))

    def _load_fail(self, err):
        self._loading.destroy()
        tk.Label(self.top, text=f"详情加载失败：{err}", font=(FONT, 11), fg=ERR, bg=BG).pack(pady=40)

    # ---------------------------------------------------------- 渲染
    def _load_shot(self, url, label):
        """详情页截图：后台下载后缩放到卡片大小。"""
        def work():
            try:
                raw = net.get_bytes(url, timeout=20)
                from PIL import Image, ImageTk
                im = Image.open(io.BytesIO(raw)).convert("RGB")
                im.thumbnail((180, 100), Image.LANCZOS)
                img = ImageTk.PhotoImage(im)
            except Exception:  # noqa: BLE001
                return
            self.top.after(0, lambda: self._shot_ready(label, img))

        threading.Thread(target=work, daemon=True).start()

    def _shot_ready(self, label, img):
        try:
            if not label.winfo_exists():
                return
            label.configure(image=img, text="", width=img.width(), height=img.height())
            label.image = img
        except Exception:  # noqa: BLE001
            pass

    @staticmethod
    def _norm_gv(gv):
        # 正式版本保留完整版本号（1.12.2 仍是 1.12.2，不再压成 1.12，否则 1.11.2 的文件会被算进 1.12）；
        # 带后缀的快照/预览（26.4-snapshot-10、1.21-Snapshot）仍归到大版本，避免按钮一排几百个
        s = str(gv).strip()
        m = re.match(r"^(\d+)\.(\d+)(?:\.(\d+))?$", s)
        if m:
            out = f"{m.group(1)}.{m.group(2)}"
            if m.group(3):
                out += f".{m.group(3)}"
            return out
        m2 = re.match(r"^(\d+)\.(\d+)", s)
        return f"{m2.group(1)}.{m2.group(2)}" if m2 else s

    @staticmethod
    def _gv_sort_key(g):
        try:
            parts = [int(p) for p in g.split(".")]
        except ValueError:
            return (0, 0, 0)
        while len(parts) < 3:
            parts.append(0)
        return tuple(parts[:3])

    def _render(self, detail, versions, deps=None):
        self._loading.destroy()
        self.detail = detail
        self.versions = versions
        self.deps = deps or []
        body = tk.Frame(self.top, bg=BG)
        body.pack(fill="both", expand=True, padx=14, pady=(12, 8))

        # 标题 + 来源 + 项目图标（CurseForge 走镜像也带 logo，别让它显示成空白）
        head = tk.Frame(body, bg=BG)
        head.pack(fill="x")
        ic = detail.get("icon_url") or self.hit.get("icon_url", "")
        if ic:
            icon = tk.Label(head, text="", bg=BG, width=3, height=2)
            icon.pack(side="left", padx=(0, 8))
            try:
                self.app._load_card_icon(ic, icon, (detail.get("title") or "?")[:1].upper())
            except Exception:  # noqa: BLE001
                pass
        tk.Label(head, text=detail.get("title", self.hit.get("title", "")),
                 font=("Segoe UI", 15, "bold"), fg=FG, bg=BG).pack(side="left")
        tk.Label(head, text="CurseForge" if self.source == "curseforge" else "Modrinth",
                 font=(FONT, 9), fg=ACCENT, bg=BG).pack(side="left", padx=(10, 0), pady=(4, 0))

        # 按钮行
        btns = tk.Frame(body, bg=BG)
        btns.pack(fill="x", pady=(8, 0))
        slug = detail.get("slug") or str(self.hit.get("project_id", ""))
        ttl = detail.get("title") or self.hit.get("title", "")
        if self.source == "curseforge":
            cf_url = detail.get("url") or f"https://www.curseforge.com/minecraft/mc-mods/{slug}"
            ttk.Button(btns, text="转到 CurseForge",
                       command=lambda: (os.startfile(cf_url) if cf_url else None)).pack(side="left", padx=(0, 8))
        else:
            ptype = detail.get("project_type") or self.hit.get("project_type", "mod")
            mr_url = f"https://modrinth.com/{ptype}/{slug}" if slug else ""
            ttk.Button(btns, text="转到 Modrinth",
                       command=lambda: (os.startfile(mr_url) if mr_url else None)).pack(side="left", padx=(0, 8))
        ttk.Button(btns, text="转到 MC 百科",
                   command=lambda: os.startfile("https://www.mcmod.cn/?key=" + _urllib_quote(ttl))).pack(side="left", padx=(0, 8))
        ttk.Button(btns, text="复制名称", command=lambda: self._copy_name(ttl)).pack(side="left")

        # 信息行
        info = tk.Frame(body, bg=BG)
        info.pack(fill="x", pady=(8, 0))
        loaders = detail.get("loaders") or []
        gvs = [g for g in (detail.get("game_versions") or []) if self._is_gv(g)]
        if loaders:
            lab = " / ".join(content.LOADER_LABELS.get(l.lower(), l) for l in loaders if l.lower() in content.LOADER_LABELS) or " / ".join(loaders)
        else:
            lab = "全部加载器"
        gv_range = ""
        raw_gvs = [str(g) for g in (detail.get("game_versions") or []) if str(g).strip()]
        if raw_gvs:
            try:
                mc_min, mc_max = self.app._mc_gv_bounds()
            except Exception:  # noqa: BLE001
                mc_min, mc_max = None, None
            gv_range = " " + gv_span_text(raw_gvs, mc_min, mc_max)  # PCL 风格：全版本 / 1.20.1 ~ / ~ 26.3 / 1.20.1 ~ 26.3
        tk.Label(info, text=f"{lab}{gv_range}  ·  ↓{human_num(detail.get('downloads', 0))}  ·  更新: {detail.get('date', '')}",
                 font=(FONT, 9), fg=FG_DIM, bg=BG).pack(side="left")

        # 描述（保存引用，窗口缩放时自动重排）
        desc = (detail.get("description") or "").strip()
        if desc:
            self._desc_label = tk.Label(body, text=desc, font=(FONT, 9), fg=FG, bg=BG, justify="left",
                                        wraplength=860, anchor="w")
            self._desc_label.pack(fill="x", pady=(10, 4))
        body.bind("<Configure>", self._on_body_resize)

        # 项目截图（PCL2 详情页同款；点开用浏览器看原图）
        shots = [u for u in (detail.get("screenshots") or []) if u]
        if shots:
            shotf = tk.Frame(body, bg=BG)
            shotf.pack(fill="x", pady=(4, 2))
            for u in shots[:4]:
                lb = tk.Label(shotf, text="", bg=PANEL2, width=22, height=8, cursor="hand2")
                lb.pack(side="left", padx=(0, 8))
                lb.bind("<Button-1>", lambda e, uu=u: (os.startfile(uu) if uu else None))
                self._load_shot(u, lb)

        # 前置模组（必装依赖），按加载器分组显示，点击跳转对应详情页
        if self.source != "curseforge" and deps:
            depf = tk.Frame(body, bg=BG)
            depf.pack(fill="x", pady=(2, 2))
            tk.Label(depf, text="前置模组（必装）:", font=(FONT, 9, "bold"), fg=WARN, bg=BG).pack(side="left")
            for d in deps:
                dtitle = d.get("title") or "（标题获取失败）"
                dloaders = [content.LOADER_LABELS.get(str(l).lower(), str(l)) for l in (d.get("loaders") or [])]
                dlabel = ("[" + " / ".join(dloaders) + "] ") if dloaders else ""
                lb = tk.Label(depf, text=dlabel + dtitle, font=(FONT, 9), fg=ACCENT, bg=BG, cursor="hand2")
                lb.pack(side="left", padx=(8, 0))
                lb.bind("<Button-1>",
                        lambda e, pid=d.get("project_id", ""), ttl=dtitle: self._open_dep(pid, ttl))

        # 版本过滤行：全部游戏版本都列出来，超出宽度用横向滚动条（滚动条放在按钮上方）
        extra_gv = [str(g) for g in (self.hit.get("versions") or [])] + \
                   [str(g) for g in (detail.get("game_versions") or [])]
        all_norm = sorted(
            {self._norm_gv(g) for v in versions for g in v.get("game_versions", []) if self._is_gv(g)} |
            {self._norm_gv(g) for g in extra_gv if self._is_gv(g)},
            key=self._gv_sort_key, reverse=True)
        vf_box = tk.Frame(body, bg=BG)
        vf_box.pack(fill="x", pady=(10, 2))
        self._flt_var = tk.StringVar(value="全部")
        self._vflt_canvas = tk.Canvas(vf_box, bg=BG, highlightthickness=0, height=40)
        try:
            ttk.Style().configure("Gv.Horizontal.TScrollbar", troughcolor=PANEL, background=PANEL2,
                                  bordercolor=BG, darkcolor=PANEL2, lightcolor=PANEL2,
                                  arrowcolor=FG_DIM, arrowsize=12)
        except Exception:  # noqa: BLE001
            pass
        self._vflt_bar = ttk.Scrollbar(vf_box, orient="horizontal", style="Gv.Horizontal.TScrollbar",
                                      command=self._vflt_canvas.xview)
        self._vflt_canvas.configure(xscrollcommand=self._vflt_bar.set)
        self._vflt_bar.pack(side="top", fill="x")
        self._vflt_canvas.pack(side="top", fill="x")
        filt = tk.Frame(self._vflt_canvas, bg=BG)
        self._vflt_canvas.create_window((0, 0), window=filt, anchor="nw")

        def _sync_vflt_bar(_e=None):
            """一排按钮放得下就把滚动条藏起来，放不下才显示（版本少的项目不该留一条空滑轨）"""
            try:
                need = filt.winfo_reqwidth() > self._vflt_canvas.winfo_width() + 2
                shown = bool(self._vflt_bar.winfo_ismapped())
            except Exception:  # noqa: BLE001
                return
            if need and not shown:
                self._vflt_bar.pack(side="top", fill="x", before=self._vflt_canvas)
            elif (not need) and shown:
                self._vflt_bar.pack_forget()

        def _on_filt_conf(_e=None):
            self._vflt_canvas.configure(scrollregion=self._vflt_canvas.bbox("all"))
            _sync_vflt_bar()

        filt.bind("<Configure>", _on_filt_conf)
        self._vflt_canvas.bind("<Configure>", _sync_vflt_bar)

        def _vflt_wheel(e):
            # 鼠标滚轮在版本行上直接横向滚动；Shift+滚轮同理
            self._vflt_canvas.xview_scroll(-1 if e.delta > 0 else 1, "units")

        def _vflt_drag_start(e):
            self._vflt_canvas.scan_mark(e.x, e.y)

        def _vflt_drag_move(e):
            self._vflt_canvas.scan_dragto(e.x, e.y, gain=1)

        self._vflt_canvas.bind("<Shift-MouseWheel>", _vflt_wheel)
        self._vflt_canvas.bind("<MouseWheel>", _vflt_wheel)
        self._vflt_canvas.bind("<Button-1>", _vflt_drag_start)
        self._vflt_canvas.bind("<B1-Motion>", _vflt_drag_move)
        # 版本按钮专用样式：width=0 让按钮按文字自然宽度（便宜省地方，十几个版本一屏就能排下）
        try:
            ttk.Style().configure("Gv.TButton", width=0, padding=(10, 3))
        except Exception:  # noqa: BLE001
            pass
        ttk.Button(filt, text="全部", style="Gv.TButton",
                   command=lambda: self._set_filter("全部")).pack(side="left", padx=(0, 4))
        for g in all_norm:
            btn = ttk.Button(filt, text=g, style="Gv.TButton",
                             command=lambda gg=g: self._set_filter(gg))
            btn.pack(side="left", padx=3)
            btn.bind("<MouseWheel>", _vflt_wheel)
            btn.bind("<Shift-MouseWheel>", _vflt_wheel)

        # 版本列表
        lst = tk.Frame(body, bg=BG)
        lst.pack(fill="both", expand=True, pady=(4, 0))
        self._canvas = tk.Canvas(lst, bg=BG, highlightthickness=0)
        sb = ttk.Scrollbar(lst, orient="vertical", command=self._canvas.yview)
        self._inner = tk.Frame(self._canvas, bg=BG)
        self._canvas.configure(yscrollcommand=sb.set)
        self._canvas.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        win_id = self._canvas.create_window((0, 0), window=self._inner, anchor="nw")
        self._inner.bind("<Configure>", lambda e: self._canvas.configure(scrollregion=self._canvas.bbox("all")))
        self._canvas.bind("<Configure>", lambda e: self._canvas.itemconfigure(win_id, width=e.width))

        # 分页条
        pbar = tk.Frame(body, bg=BG)
        pbar.pack(fill="x", pady=(4, 0))
        self._pinfo = tk.StringVar(value="")
        tk.Label(pbar, textvariable=self._pinfo, font=(FONT, 9), fg=FG_DIM, bg=BG).pack(side="left")
        pr = tk.Frame(pbar, bg=BG)
        pr.pack(side="right")
        self._pprev = ttk.Button(pr, text="◀ 上一页", width=8, command=lambda: self._page(-1))
        self._pprev.pack(side="left", padx=(0, 6))
        self._pcur = tk.Label(pr, text="1 / 1", font=(FONT, 9), fg=FG, bg=BG)
        self._pcur.pack(side="left", padx=4)
        self._pnext = ttk.Button(pr, text="下一页 ▶", width=8, command=lambda: self._page(1))
        self._pnext.pack(side="left", padx=(6, 0))

        self._render_rows()

    def _open_dep(self, pid, ttl):
        """点击前置模组 → 打开该模组的详情窗口。"""
        if not pid:
            return
        ContentDetail(self.top, self.app, self.key,
                      {"project_id": pid, "title": ttl, "slug": "", "project_type": "mod",
                       "description": "", "source": "modrinth"})

    def _on_body_resize(self, e):
        """窗口缩放时让描述文字按新宽度重排。"""
        lbl = getattr(self, "_desc_label", None)
        if lbl is None:
            return
        try:
            if lbl.winfo_exists():
                lbl.configure(wraplength=max(400, e.width - 30))
        except Exception:  # noqa: BLE001
            pass

    def _copy_name(self, ttl):
        self.top.clipboard_clear()
        self.top.clipboard_append(ttl)
        messagebox.showinfo("完成", f"已复制名称：{ttl}", parent=self.top)

    def _set_filter(self, g):
        self.filter = g
        self.page = 1
        self._render_rows()

    def _page(self, delta):
        self.page = min(max(1, self.page + delta), self._pages())
        self._render_rows()

    def _pages(self):
        rows = self._filtered()
        return max(1, (len(rows) + self.per - 1) // self.per)

    @staticmethod
    def _is_gv(g):
        # 只认 x.y 形式（1.20.1 / 26.4-snapshot-10 都归一到大版本 1.20 / 26.4），
        # 周快照 20w45a 这类不进筛选按钮，否则一排按钮会有几百个
        return bool(re.match(r"^\d+\.\d+", str(g).strip()))

    def _filtered(self):
        if self.filter == "全部":
            return self.versions
        return [v for v in self.versions
                if any(self._is_gv(g) and self._norm_gv(g) == self.filter for g in v.get("game_versions", []))]

    def _render_rows(self):
        for w in self._inner.winfo_children():
            w.destroy()
        rows = self._filtered()
        total = len(rows)
        pages = max(1, (total + self.per - 1) // self.per)
        self.page = min(max(1, self.page), pages)
        start = (self.page - 1) * self.per
        try:
            mc_min, mc_max = self.app._mc_gv_bounds()
        except Exception:  # noqa: BLE001
            mc_min, mc_max = None, None
        for v in rows[start:start + self.per]:
            row = tk.Frame(self._inner, bg=PANEL, highlightbackground=PANEL2, highlightthickness=1)
            row.pack(fill="x", pady=3)
            text = tk.Frame(row, bg=PANEL)
            text.pack(side="left", fill="both", expand=True, padx=10, pady=6)
            gvs = [str(g) for g in v.get("game_versions", [])]
            # 行标题用这个文件实际适配的版本区间（PCL 详情页同款），不再拿列表里第一个快照号冒充
            gv = gv_span_text(gvs, mc_min, mc_max)
            loaders = [str(l).lower() for l in v.get("loaders", [])]
            # 只认真正的加载器：CF 会把 Minecraft/Client/Server 混进 loaders，不能显示成 "minecraft"
            loader_label = next((content.LOADER_LABELS[l] for l in loaders if l in KNOWN_LOADERS), None) or "原版"
            vnum = v.get("version_number", "")
            preview = "预览版" if any(k in vnum.lower() for k in ("preview", "beta", "alpha", "rc")) else ""
            head = f"{loader_label} {gv}"
            tk.Label(text, text=f"{head}{(' ' + preview) if preview else ''}",
                     font=(FONT, 10, "bold"), fg=FG, bg=PANEL, anchor="w").pack(fill="x")
            tk.Label(text, text=f"{vnum}  ·  {v.get('date', '')}", font=(FONT, 8), fg=FG_DIM, bg=PANEL, anchor="w").pack(fill="x")
            ttk.Button(row, text="下载",
                       command=lambda vv=v: self._dl(vv)).pack(side="right", padx=10, pady=6)
        if not rows:
            tk.Label(self._inner, text="没有符合该过滤条件的版本", font=(FONT, 9), fg=FG_DIM, bg=BG).pack(pady=10)
        self._pinfo.set(f"共 {total} 条 · 每页 {self.per} 条 · 共 {pages} 页")
        self._pcur.configure(text=f"{self.page} / {pages}")
        self._pprev.configure(state="disabled" if self.page <= 1 else "normal")
        self._pnext.configure(state="disabled" if self.page >= pages else "normal")

    def _dl(self, v):
        name = (v.get("filename") or v.get("version_number") or "download")
        # 从详情页发起：保存框/进度/提示都挂在详情页上，装完回到这一页，窗口不关
        self.app._dl_win = self.top
        try:
            self.top.lift()
        except Exception:  # noqa: BLE001
            pass
        if self.key == "modpack":
            self.app._install_modpack_hit(
                self.hit,
                fileinfo={"url": v.get("url", ""),
                          "filename": v.get("filename") or "pack.mrpack",
                          "sha1": v.get("sha1")})
            return
        self.app._download_uri(self.key, v.get("url", ""), v.get("sha1"), v.get("filename", "download"),
                               self.detail.get("title", name) + " " + v.get("version_number", ""),
                               v.get("size"))






















