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
from tkinter import filedialog, font as tkfont, messagebox, scrolledtext, simpledialog, ttk, colorchooser
from urllib.parse import quote as _urllib_quote
from pathlib import Path

from . import auth, badges, config as mclconfig, content, i18n, install, java, lan, launch, legacy, manifest as mf, mcp_server, moddeps, net, oscompat, paths, skin
from .download_center import DownloadCenter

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

DEFAULT_ACCENT = "#3fb950"
DEFAULT_FG = "#e8eaed"

# 昼夜主题调色板：dark=夜晚（默认），light=白天
THEME_PALETTES = {
    "dark": {"BG": "#16181d", "PANEL": "#20242c", "PANEL2": "#262b34",
             "FG": "#e8eaed", "FG_DIM": "#9aa4b0"},
    "light": {"BG": "#f2f3f5", "PANEL": "#ffffff", "PANEL2": "#e6e8ec",
              "FG": "#1c1f23", "FG_DIM": "#5b6470"},
}
THEME = "dark"


def _shade(hex_color: str, factor: float = 0.82) -> str:
    """把 #rrggbb 压暗一档，生成深色按钮色。"""
    h = str(hex_color or "").lstrip("#")
    if len(h) != 6:
        return ACCENT_DARK
    r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
    r, g, b = (max(0, min(255, int(c * factor))) for c in (r, g, b))
    return "#%02x%02x%02x" % (r, g, b)


def _apply_theme(name: str) -> None:
    """把昼夜主题调色板写进全局常量。"""
    global THEME, BG, PANEL, PANEL2, FG, FG_DIM
    THEME = name if name in THEME_PALETTES else "dark"
    p = THEME_PALETTES[THEME]
    BG, PANEL, PANEL2 = p["BG"], p["PANEL"], p["PANEL2"]
    FG, FG_DIM = p["FG"], p["FG_DIM"]


def _apply_accent(hex_color: str) -> None:
    """把保存的强调色写进全局常量；深色按钮色由亮色自动压暗。"""
    global ACCENT, ACCENT_DARK
    ACCENT = str(hex_color or DEFAULT_ACCENT).strip()
    ACCENT_DARK = _shade(ACCENT)


def _apply_fg(hex_color: str) -> None:
    """把保存的字体（前景）颜色写进全局常量。"""
    global FG
    FG = str(hex_color or DEFAULT_FG).strip()


def _is_hex_color(s: str) -> bool:
    return bool(re.fullmatch(r"#[0-9a-fA-F]{6}", str(s or "")))

FONT = "Microsoft YaHei UI"
MCL_VERSION = "1.0.02.00"   # 对外版本号
MCL_STAGE = "Beta_version7"  # 发布通道标签：正式版留空串 ""，测试版沿用历史写法 Beta_versionN
MCL_BUILD = "277"
MCL_TITLE = ("MCL %s %s" % (MCL_VERSION, MCL_STAGE)).strip()  # 窗口标题：版本号在前，通道标签在后
NO_LOADER = "不选择加载器"   # 加载器下拉里表示「这个加载器不装」的占位项
MANUAL_PICK = "手动安装步骤"  # 没有官方版本清单的老加载器：选中它 = 装原版 + 弹出官方步骤

# 详情页结果缓存：同一个项目再打开就不重新拉（Key: (来源, 项目ID)）
_DETAIL_CACHE = {}
_DETAIL_LOCK = threading.Lock()           # 内部构建号，每次打包递增，仅用于部署追踪

# 打开着的详情窗口：滚轮改成全局分发，焦点不在详情窗口、指针停在哪个子控件上都能滚
_DETAIL_WINDOWS = []


def _detail_by_top(top):
    for d in list(_DETAIL_WINDOWS):
        try:
            if d.top is top:
                return d
        except Exception:  # noqa: BLE001
            continue
    return None


def _detail_wheel_global(e):
    """指针落在某个详情窗口里，就把滚轮交给那个窗口的版本列表。"""
    d = None
    try:
        d = _detail_by_top(e.widget.winfo_toplevel())
    except Exception:  # noqa: BLE001
        d = None
    if d is None:
        # 事件可能被主窗口接走（焦点在主窗口时），按指针位置再找一次
        try:
            w = e.widget.winfo_containing(e.x_root, e.y_root)
            if w is not None:
                d = _detail_by_top(w.winfo_toplevel())
        except Exception:  # noqa: BLE001
            d = None
    if d is not None:
        return d._wheel_any(e)
    return None

VERSION_TABS = [("release", "正式版"), ("snapshot", "预览版"), ("old", "远古版"), ("april", "愚人节版")]
CONTENT_TABS = [("mod", "模组"), ("modpack", "整合包"), ("datapack", "数据包"), ("resourcepack", "资源包"), ("shader", "光影")]
KNOWN_LOADERS = {"fabric", "forge", "neoforge", "liteloader", "quilt", "neofabric"}
TYPE_CN = {"mod": "模组", "modpack": "整合包", "datapack": "数据包",
           "resourcepack": "资源包", "shaderpack": "光影"}
VTYPE_CN = {"release": "正式版", "snapshot": "预览版", "old_beta": "远古版",
            "old_alpha": "远古版", "april": "愚人节版"}


def badge_widget(parent, ch, bg):
    """R/B/A 通道方块：优先用内嵌方块图标，取不到图时退回字符色块。"""
    img = badges.badge_photo(parent, ch)
    if img is not None:
        lb = tk.Label(parent, image=img, bg=bg, bd=0, padx=0, pady=0,
                      highlightthickness=0)
        lb._badge_img = img          # 留住引用，避免被回收成空白
        return lb
    c = (ch or "release").lower()
    if c == "alpha":
        letter, color = "A", "#f85149"
    elif c == "beta":
        letter, color = "B", "#d29922"
    else:
        letter, color = "R", "#2ea043"
    return tk.Label(parent, text=letter, font=(FONT, 8, "bold"), fg="#ffffff",
                    bg=color, width=2)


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


def _gv_era(v):
    """版本号拆成（时代, 小版本）：1.x 是一个时代，26.x 以后是另一个时代"""
    m = re.match(r"^(\d+)\.(\d+)", str(v))
    if not m:
        return None
    return (0 if int(m.group(1)) == 1 else 1, int(m.group(2)))


def _gv_adjacent(a, b):
    ea, eb = _gv_era(a), _gv_era(b)
    if not ea or not eb:
        return True
    if ea[0] == eb[0]:
        return abs(ea[1] - eb[1]) <= 5          # 1.18 和 1.17 挨着，1.18 和 1.12 就断了
    return abs(ea[0] - eb[0]) == 1              # 1.21 → 26.1 这种换时代算接着的


def meta_head(loaders, vers, mc_min=None, mc_max=None, idx_map=None):
    """PCL2 那种一行头：Fabric 1.17+ / Fabric/NeoForge 1.17+, 1.12.2。
    规则：加载器最多显两个，超过两个就不写加载器、只写版本；
    一条线支持到最新版 → 「最低版本+」；中间断开的另一条老版本线 → 追加「, 1.12.2」。"""
    labs = []
    for l in (loaders or []):
        s = str(l).strip()
        if not s or s.lower() not in content.LOADER_LABELS:
            continue                      # 「library」「optimization」这类分类不是加载器，不显示
        lab = content.LOADER_LABELS.get(s.lower(), s)
        if lab not in labs:
            labs.append(lab)
    prefix = ("/".join(labs[:2]) + " ") if 0 < len(labs) <= 2 else ""

    raw = [str(v).strip() for v in (vers or []) if re.match(r"^\d+\.\d+", str(v).strip())]
    bad = ("snapshot", "-pre", "-rc", "-alpha", "-beta")
    vs = [v for v in raw if not any(b in v.lower() for b in bad)] or raw
    if not vs:
        return "/".join(labs[:2]) if labs else ""

    desc = sorted(set(vs), key=gv_sort_key, reverse=True)

    def span(part, allow_plus):
        hi, lo = part[0], part[-1]
        if allow_plus and mc_max:
            a, b = gv_sort_key(hi)[:2], gv_sort_key(mc_max)[:2]
            if len(a) == 2 and len(b) == 2 and a >= b:
                return f"{lo}+"
        return lo if len(part) == 1 else f"{lo} ~ {hi}"

    # 从最新的往下连，连不动的那一段就是「另一个单独版本」
    chain = [desc[0]]
    for v in desc[1:]:
        if _gv_adjacent(chain[-1], v):
            chain.append(v)
        else:
            break
    rest = desc[len(chain):]
    parts = [span(chain, True)]
    if rest:
        parts.append(span(rest, False))
    return prefix + parts[0] + "".join(", " + p for p in parts[1:])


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
                 overall=False, cancel_text="取消", keep_on_cancel=False):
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
        self._keep_on_cancel = bool(keep_on_cancel)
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
        self._cancel_btn = ttk.Button(frame, text=cancel_text, command=self._cancel)
        if can_cancel:
            self._cancel_btn.pack(pady=(8, 0), anchor="e")
            if self._keep_on_cancel:
                # 点窗口右上角 × 也算停止，不能让它只是把窗口关掉、后台继续下
                self.top.protocol("WM_DELETE_WINDOW", self._cancel)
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
        if self._keep_on_cancel:
            # 下载这类能收手的任务：先只打标记，窗口留着显示「正在停止…」，
            # 等下载线程发现标记、清掉半截文件后由收尾逻辑统一关窗
            try:
                self._cancel_btn.config(text="正在停止…", state="disabled")
                self.msg.set("正在停止下载…")
            except tk.TclError:
                pass
            return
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
        _apply_theme(cfg.get("theme", "dark"))
        if _is_hex_color(cfg.get("accentColor", "")):
            _apply_accent(cfg.get("accentColor"))
        if _is_hex_color(cfg.get("fgColor", "")):
            _apply_fg(cfg.get("fgColor"))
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
        uri = dc.get("verification_uri") or "https://www.microsoft.com/link"
        self.ms_status.set(f"请在其他设备打开 {uri}\n输入代码：{code}")
        # 代码自动进剪贴板，浏览器里直接粘贴，不用手抄 8 位
        try:
            self.top.clipboard_clear()
            self.top.clipboard_append(code)
        except tk.TclError:
            pass
        if uri:
            try:
                webbrowser.open(uri)
            except Exception:  # noqa: BLE001
                pass
        pd.close()
        pd = ProgressDialog(self.top, "微软登录",
                            f"登录代码：{code}（已自动复制）\n在浏览器里粘贴该代码并登录…",
                            can_cancel=True)
        device_code = dc.get("device_code", "")

        def on_wait(sec, attempt):
            pd.set_text(f"登录代码：{code}（已自动复制）\n等待浏览器授权…已等 {int(sec)} 秒")

        def wait():
            tokens = auth.ms_poll_token(client_id, device_code, interval=max(3, int(dc.get("interval", 5))),
                                        timeout=int(dc.get("expires_in", 900)), on_wait=on_wait)
            pd.set_text("授权成功，正在换取 Minecraft 账号…")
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
        self._loader_labels = {"fabric": "Fabric", "forge": "Forge", "neoforge": "NeoForge",
                               "neofabric": "NeoFabric", "quilt": "Quilt",
                               "optifine": "OptiFine", "liteloader": "LiteLoader"}
        self._loader_photos = {}
        i18n.set_lang(cfg.get("language") or i18n.DEFAULT_LANG)
        _apply_theme(cfg.get("theme", "dark"))
        if _is_hex_color(cfg.get("accentColor", "")):
            _apply_accent(cfg.get("accentColor"))
        if _is_hex_color(cfg.get("fgColor", "")):
            _apply_fg(cfg.get("fgColor"))
        self.top = tk.Toplevel(root)
        self.top.title(MCL_TITLE)
        self.top.resizable(True, True)
        self.top.minsize(860, 480)
        self.top.configure(bg=PANEL)
        self.top.protocol("WM_DELETE_WINDOW", self._quit_all)
        self.vid_var = tk.StringVar(value=i18n.t("加载中…"))
        self.vid_var.trace_add("write", lambda *_: getattr(self, "_hero_title", None)
                               and self._hero_title.set_text(self.vid_var.get()))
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
        tk.Label(topbar, text=f"v{MCL_VERSION}", font=(FONT, 11), fg=FG_DIM, bg=PANEL2).pack(side="left", pady=8)
        for text, cmd in (("启动", self.do_launch),
                          ("下载", self._open_download),
                          ("联机", self._open_lan),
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
        self._head_canvas = tk.Canvas(head, width=96, height=96, bg=PANEL, highlightthickness=0)
        self._head_canvas.pack(side="left")
        self._head_photo = None
        self._head_pending = None      # 后台线程算好的头像图，等主线程来取
        self._head_lock = threading.Lock()
        self._refresh_head()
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
        self._hero_title = MarqueeLabel(holder, text=self.vid_var.get(),
                                        font=("Segoe UI", 30, "bold"),
                                        fg=ACCENT, bg=PANEL, anchor="center", speed=42,
                                        height=44)
        self._hero_title.pack(fill="x", expand=True)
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

    def _open_lan(self):
        """启动页顶部「联机」：进联机大厅页"""
        self.app.show_page("lan")
        self.open_main()

    def _open_mod(self):
        self.app.show_page("loader")
        self.open_main()

    def _about(self):
        messagebox.showinfo("关于 MCL", "MineCraftLauncher（MCL）\n"
                            f"版本: {MCL_VERSION} {MCL_STAGE or '正式版'} · 构建 {MCL_BUILD}\n\n"
                            "一个轻量的 Minecraft 启动器：\n"
                            "· 版本下载（正式版 / 预览版 / 远古版 / 愚人节版）\n"
                            "· 模组 / 整合包 / 数据包 / 资源包 / 光影下载\n"
                            "· JDK 自动分配、内存自动分配\n"
                            "· 离线 / 正版(微软) / LittleSkin 登录\n\n"
                            "免费发布，欢迎使用！", parent=self.top)

    # ---------------- 玩家皮肤头像
    def _refresh_head(self):
        """按当前账号后台加载皮肤头，完成后交主线程绘制到头像画布。

        注意：Tkinter 不是线程安全的，后台线程里直接调 after() 有可能抛异常
        （主循环还没起来 / 正在退出时尤其容易），以前那个异常被 except 吞掉，
        结果就是头像画布一直空着、日志里也什么都没有。这里改成只往
        self._head_pending 里放图，由主线程轮询取走再画。
        """
        acc = self.cfg.get("account", {})

        def work():
            try:
                im = skin.load_head(acc)
            except Exception as e:  # noqa: BLE001
                logging.getLogger("mcl.ui").warning("皮肤头像加载失败: %s", e)
                return
            with self._head_lock:
                self._head_pending = im
            try:
                self.top.after(0, self._paint_pending_head)
            except Exception:  # noqa: BLE001  主线程轮询会兜住，这里失败不要紧
                pass

        threading.Thread(target=work, daemon=True).start()
        # 主线程兜底轮询：即使后台线程的 after 没排上，也能把头像画上去
        try:
            self.top.after(120, self._paint_pending_head)
        except Exception:  # noqa: BLE001
            pass

    def _paint_pending_head(self):
        """主线程里取走待画头像并绘制；画布还没准备好就过一会儿再试。"""
        with self._head_lock:
            im = self._head_pending
        if im is None:
            return
        if not self._paint_head(im):
            try:
                self.top.after(200, self._paint_pending_head)
            except Exception:  # noqa: BLE001
                pass
            return
        with self._head_lock:
            if self._head_pending is im:
                self._head_pending = None

    def _paint_head(self, im) -> bool:
        """把 16×16 头像放大画到画布上；成功返回 True。"""
        try:
            if not self._head_canvas.winfo_exists():
                return False
        except tk.TclError:
            return False
        try:
            from PIL import Image, ImageTk
            big = im.resize((72, 72), Image.NEAREST)
            self._head_canvas.delete("all")
            self._head_photo = ImageTk.PhotoImage(big)
            self._head_canvas.create_image(12, 12, image=self._head_photo, anchor="nw")
            return True
        except Exception as e:  # noqa: BLE001
            logging.getLogger("mcl.ui").warning("头像绘制失败: %s", e)
            return False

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
        self._refresh_head()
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
        uri = dc.get("verification_uri") or "https://www.microsoft.com/link"
        try:
            self.top.clipboard_clear()
            self.top.clipboard_append(code)
        except tk.TclError:
            pass
        try:
            webbrowser.open(uri)
        except Exception:  # noqa: BLE001
            pass
        pd = ProgressDialog(self.top, "微软登录",
                            f"登录代码：{code}（已自动复制）\n在浏览器里粘贴该代码并登录…",
                            can_cancel=True)
        device_code = dc.get("device_code", "")

        def on_wait(sec, attempt):
            pd.set_text(f"登录代码：{code}（已自动复制）\n等待浏览器授权…已等 {int(sec)} 秒")

        def work():
            tokens = auth.ms_poll_token(client_id, device_code,
                                        interval=max(3, int(dc.get("interval", 5))),
                                        timeout=int(dc.get("expires_in", 900)), on_wait=on_wait)
            pd.set_text("授权成功，正在换取 Minecraft 账号…")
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
        self._refresh_head()

    def _open_login(self):
        key = self._mode_key()
        LoginDialog(self.top, self.cfg, on_login=lambda acc: self._on_login(acc), tab=key)

    def _on_login(self, acc):
        self.mode_var.set(ACC_LABEL.get(acc.get("type", "offline"), "离线"))
        self.name_var.set(acc.get("name", "Steve"))
        self.acc_var.set(self._acc_text())
        self._refresh_mode_state()
        self._refresh_head()

    def _dedupe_versions(self, names):
        """同一「MC版本 + 加载器 + 加载器版本」只算一个版本。
        整合包实例常带着它底下跑的加载器本体（名字只差一个空格/下划线，
        如 `1.21.8-Fabric 0.20.1` 继承 `1.21.8-Fabric_0.20.1`），
        本体是纯依赖，不在列表里单列，否则看着就是两个重名版本。"""
        import json as _json
        vdir = paths.versions_dir()

        def canon(vid):
            p = content.parse_loader_vid(vid)
            if p:
                return p
            p = content.parse_loader_vid(vid.replace(" ", "_"))
            return p if p else (vid, "", "")

        key = {n: canon(n) for n in names}
        hidden = set()
        for n in names:
            try:
                data = _json.loads((vdir / n / f"{n}.json").read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                continue
            inh = str(data.get("inheritsFrom") or "").strip()
            if inh in key and inh != n and key[inh] == key[n]:
                hidden.add(inh)

        # 2) 同一个规范名的重复安装（如 26.3-Fabric_0.20.1 与 fabric-loader-0.20.1-26.3
        #    互不继承）：玩过的那个留下，从没被当游戏目录用过的空壳不显示。
        def played(n):
            d = vdir / n
            return any((d / f).exists() for f in ("options.txt", "saves", "logs"))

        groups = {}
        for n in names:
            if n not in hidden and key[n][1]:
                groups.setdefault(key[n], []).append(n)
        for members in groups.values():
            if len(members) < 2:
                continue
            used = [n for n in members if played(n)]
            if len(used) == 1:
                for n in members:
                    if n != used[0]:
                        hidden.add(n)
        return [n for n in names if n not in hidden] if hidden else names

    def _downloaded_versions(self):
        """从 .minecraft\\versions\\ 读取已下载的版本文件夹(按清单顺序，新的在前)。"""
        try:
            dirs = [p.name for p in paths.versions_dir().iterdir() if p.is_dir()]
        except OSError:
            dirs = []
        if not dirs:
            return []
        dirs = self._dedupe_versions(dirs)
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
        tk.Label(bottom, text=f"MCL {MCL_VERSION} · 构建 {MCL_BUILD}", font=(FONT, 9),
                 fg=FG_DIM, bg=BG).pack(side="right", padx=(0, 14))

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
            # 没有对应图标的版本（识别不了）统一换成红石方块兜底图
            key = "unknown"
            b64 = content.LOADER_ICONS.get("unknown")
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

    # 超过 10 天没启动过的版本归入「不常用」
    _STALE_SECONDS = 10 * 86400

    def _pick_version_type(self, vid):
        return self._pick_info(vid)[0]

    def _pick_info(self, vid):
        """(类型, 加载器key, 加载器简称)：版本选择弹窗分组 + 行副标题共用，一次渲染只解析一遍。"""
        cache = getattr(self, "_pick_info_cache", None)
        if cache is None:
            cache = {}
            self._pick_info_cache = cache
        if vid in cache:
            return cache[vid]
        vj = None
        p = paths.versions_dir() / vid / f"{vid}.json"
        try:
            with open(p, "r", encoding="utf-8") as f:
                vj = json.load(f)
        except Exception:  # noqa: BLE001
            vj = None
        if not isinstance(vj, dict) or not vj:
            # 识别不了（没有此版本路径 / json 缺失或损坏）：列表里换成红石兜底图标
            try:
                bad = getattr(self, "_pick_bad_versions", None)
                if bad is None:
                    bad = set()
                    self._pick_bad_versions = bad
                bad.add(vid)
            except Exception:  # noqa: BLE001
                pass
        # 整合包版本/指针版本的 json 里没有库，要合并继承链才能看出它其实是 Forge 版本
        if vj and vj.get("inheritsFrom"):
            try:
                vj = install.resolve_inherited(vj)
            except Exception:  # noqa: BLE001
                pass
        loader_key = ""
        if vj:
            # NeoForge 也带 net.fabricmc:sponge-mixin，不能再靠裸字符串 "fabric" 判断，
            # 否则 1.21.1-NeoForge 会被标成 Fabric。统一走 moddeps 的加载器识别。
            try:
                loader_key = moddeps.detect_loader(vj) or ""
            except Exception:  # noqa: BLE001
                loader_key = ""
            joined = " ".join(str(l.get("name", "")) for l in vj.get("libraries", [])).lower()
            if "neofabric" in joined or "vyskoyenebo" in joined:
                loader_key = "neofabric"
        if not loader_key:
            p0 = content.parse_loader_vid(vid)
            loader_key = p0[1] if p0 else ""
        label = ""
        if loader_key:
            label = SHORT_LOADER_LABELS.get(loader_key) or self._loader_labels.get(
                loader_key, loader_key.capitalize())
        info = (content.effective_type(vj, vid), loader_key, label)
        cache[vid] = info
        return info

    def _render_version_rows(self):
        for w in self._pick_inner.winfo_children():
            w.destroy()
        self._pick_info_cache = {}
        self._pick_bad_versions = set()      # 每次重画都重新判定"识别不了的版本"
        dl = self._downloaded_versions()
        favs, moddable, regular, stale, april, broken = [], [], [], [], [], []
        now = time.time()
        for vid in dl:
            vs = load_version_settings(vid)
            # 先解析一遍：json 缺失/损坏的版本会被记进 _pick_bad_versions
            t, loader_key, _lab = self._pick_info(vid)
            if vid in self._pick_bad_versions:
                broken.append(vid)           # 识别不了的版本单独一栏，不混进常规分组
                continue
            if vs.get("favorite"):
                favs.append(vid)
                continue
            if t == "april":
                april.append(vid)
                continue
            if loader_key:
                # 带 Forge / NeoForge / Fabric 等加载器的版本单独成一栏，装模组一眼就能找到
                moddable.append(vid)
                continue
            lp = vs.get("lastPlay")
            if isinstance(lp, (int, float)) and now - float(lp) > self._STALE_SECONDS:
                stale.append(vid)
            else:
                regular.append(vid)
        any_ = False
        for label, items, open_default in (
            ("收藏夹", favs, True),
            ("可以装模组的版本", moddable, True),
            ("常规版本", regular, True),
            ("不常用版本（超过 10 天没打开）", stale, False),
            ("愚人节版本", april, False),
        ):
            if not items:
                continue
            any_ = True
            self._render_group(label, items, open_default)
        if broken:
            # 「错误的版本」默认收起：这些版本进不去，别挡着正常版本，需要时手动展开看
            any_ = True
            self._render_group("错误的版本", broken, False, color=ERR,
                               note="这些版本缺少 <版本名>.json 或目录不完整，启动器识别不了，无法启动。"
                                    "可以在这一栏里直接删除后重新下载。")
        if not any_:
            tk.Label(self._pick_inner, text="还没有下载任何版本。\n可在「下载」页下载版本后，再回来选择。",
                     font=(FONT, 10), fg=FG_DIM, bg=PANEL).pack(anchor="w", padx=4, pady=18)
        self._bind_pick_wheel()

    def _bind_pick_wheel(self):
        """版本选择弹窗：滚轮在列表任意位置都能滚（行是动态渲染的，渲染完再绑一次）。"""
        cv = getattr(self, "_pick_canvas", None)
        if cv is None:
            return

        def wheel(e):
            try:
                d = int(e.delta)
            except (TypeError, ValueError):
                d = 0
            if d == 0:
                return
            step = int(-d / 40)
            if step == 0:
                step = -1 if d > 0 else 1
            step = max(-12, min(12, step))
            cv.yview_scroll(step, "units")
            return "break"

        def bind(w):
            try:
                w.bind("<MouseWheel>", wheel)
            except Exception:
                pass
            for c in w.winfo_children():
                bind(c)

        bind(getattr(self, "_pick_inner", cv))
        cv.bind("<MouseWheel>", wheel)

    def _render_group(self, title, items, default_open, note="", color=ACCENT):
        head = tk.Frame(self._pick_inner, bg=PANEL, cursor="hand2")
        head.pack(fill="x", padx=4, pady=(10, 2))
        arrow = tk.Label(head, text="▼" if default_open else "▶", font=(FONT, 10, "bold"),
                         fg=color, bg=PANEL)
        arrow.pack(side="left", padx=(2, 6))
        lab = tk.Label(head, text=title + f" ({len(items)})", font=(FONT, 10, "bold"),
                       fg=color, bg=PANEL)
        lab.pack(side="left")
        body = tk.Frame(self._pick_inner, bg=PANEL)
        if default_open:
            body.pack(fill="x", padx=2)
        if note:
            tk.Label(body, text=note, font=(FONT, 9), fg=WARN, bg=PANEL, anchor="w",
                     justify="left", wraplength=500).pack(fill="x", padx=8, pady=(0, 4))

        def toggle(_e=None):
            if body.winfo_manager():
                body.pack_forget()
                arrow.configure(text="▶")
            else:
                body.pack(fill="x", padx=2)
                arrow.configure(text="▼")

        for w in (head, arrow, lab):
            w.bind("<Button-1>", toggle)
        for vid in items:
            self._render_pick_row(vid, parent=body)

    def _render_pick_row(self, vid, parent=None):
        parent = parent or self._pick_inner
        try:
            t, loader_key, loader = self._pick_info(vid)
        except Exception:  # noqa: BLE001
            t, loader_key, loader = "release", "", ""
        broken = vid in getattr(self, "_pick_bad_versions", ())
        tlabel = {"release": "正式版", "snapshot": "预览版", "old_beta": "远古版(beta)",
                  "old_alpha": "远古版(alpha)", "april": "愚人节版"}.get(t, str(t))
        if broken:
            sub = "无法识别（缺少版本 json 或目录不完整）"
        else:
            sub = tlabel + (f", {loader}" if loader else "") if tlabel else (loader or "原版")
            if not loader and not broken:
                # 老版本标上它能用哪些「以前加载器」（Babric/Ornithe/Rift/NilLoader/ModLoader）
                try:
                    lm = legacy.names_for(vid)
                except Exception:  # noqa: BLE001
                    lm = ""
                if lm:
                    sub += f" · 可装 {lm}"

        title = vid
        parsed = content.parse_loader_vid(vid)
        if parsed:
            mc2, lkey, lver = parsed
            label = SHORT_LOADER_LABELS.get(lkey) or self._loader_labels.get(lkey, lkey.capitalize())
            title = f"{mc2}-{label}_{lver}" if lver else f"{mc2}-{label}"

        row = tk.Frame(parent, bg=PANEL)
        row.pack(fill="x", padx=2, pady=2)
        # 加载器版本用加载器图标；整合包版本名不规范时按继承链里的加载器给图标；
        # 原版才按版本类型给方块图标（草方块/金块/原石/脉冲命令方块）
        icon_key = ("unknown" if broken
                    else (parsed[1] if parsed else (loader_key or content.TYPE_ICONS.get(t, "vanilla"))))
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
        tlab = MarqueeLabel(text, text=title, font=(FONT, 10, "bold"),
                            fg=FG, bg=row.cget("bg"), anchor="w", speed=30, height=20)
        tlab.pack(fill="x")
        tk.Label(text, text=sub, font=(FONT, 8), fg=FG_DIM, bg=row.cget("bg"), anchor="w").pack(fill="x")

        # 整行点哪儿都能选中：递归绑到这一行的每一个子控件（图标、标题、副标题、右侧空白），
        # 只有 ★ / 删除 / 设置 三个按钮保留各自功能
        self._pick_bind_row(row, vid)

    def _pick_bind_row(self, row, vid):
        """整行点哪儿都能选中，但不再随鼠标变色（去掉了悬停/选中的底色变化，
        只留手型光标提示可点）。★ / 删除 / 设置 三个按钮保留各自功能。"""

        def bind_all(w):
            try:
                w.configure(cursor="hand2")
            except Exception:  # noqa: BLE001
                pass
            if not isinstance(w, tk.Button):
                try:
                    w.bind("<Button-1>", lambda e, v=vid: self._pick_choose(v))
                except Exception:  # noqa: BLE001
                    pass
            for c in w.winfo_children():
                bind_all(c)

        bind_all(row)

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
                oscompat.open_path(url)  # 本地路径的更新包直接打开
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


class BootSplash:
    """启动进度小窗：在主界面构建期间显示真实百分比。

    单文件 exe 的解压阶段由 PyInstaller 的 splash 顶着，Python 起来之后到主界面
    出现之间还有一段时间（读配置 / 自检 / 构建几千个控件）。这段时间以前是白屏，
    看起来像「双击了没反应」；这里用自绘进度条把每一步标出来。
    """

    def __init__(self, root):
        self.root = root
        self._closed = False
        try:
            self.win = tk.Toplevel(root)
        except Exception:  # noqa: BLE001
            self.win = None
            return
        self.win.overrideredirect(True)
        self.win.configure(bg=PANEL)
        w, h = 520, 250
        try:
            sw = self.win.winfo_screenwidth()
            sh = self.win.winfo_screenheight()
        except Exception:  # noqa: BLE001
            sw, sh = 1280, 800
        self.win.geometry("%dx%d+%d+%d" % (w, h, max(0, (sw - w) // 2), max(0, (sh - h) // 2)))
        cv = tk.Canvas(self.win, width=w, height=h, bg=PANEL, highlightthickness=0)
        cv.pack(fill="both", expand=True)
        cv.create_rectangle(0, 0, w, 4, fill=ACCENT, width=0)
        cv.create_text(38, 78, text="MCL", anchor="w",
                       font=("Segoe UI", 44, "bold"), fill=ACCENT)
        cv.create_text(40, 122, text=i18n.t("轻量 Minecraft 启动器"), anchor="w",
                       font=(FONT, 11), fill=FG)
        x0, y0, x1, y1 = 40, 172, w - 40, 180
        cv.create_rectangle(x0, y0, x1, y1, fill=PANEL2, width=0)
        self._bar = cv.create_rectangle(x0, y0, x0, y1, fill=ACCENT, width=0)
        self._geom = (x0, y0, x1, y1)
        self._msg = cv.create_text(x0, 198, text="", anchor="w",
                                   font=(FONT, 9), fill=FG_DIM)
        self._pct = cv.create_text(x1, 198, text="0%", anchor="e",
                                   font=(FONT, 9), fill=FG_DIM)
        self.cv = cv
        self.set(8, i18n.t("正在初始化…"))
        # Toplevel 创建后不会自动映射：主流程是同步阻塞的，没有 mainloop 驱动，
        # 只 update_idletasks 的话窗口会一直不显示。这里强制刷一次完整事件循环。
        try:
            self.win.deiconify()
            self.win.lift()
            self.win.update()
        except Exception:  # noqa: BLE001
            pass

    def set(self, pct, msg=None):
        """推进进度（0~100）。同步阶段无法自动刷新，这里手动 update_idletasks。"""
        if self._closed or not getattr(self, "win", None):
            return
        try:
            x0, y0, x1, y1 = self._geom
            pct = max(0, min(100, int(pct)))
            self.cv.coords(self._bar, x0, y0, x0 + (x1 - x0) * pct / 100.0, y1)
            self.cv.itemconfig(self._pct, text="%d%%" % pct)
            if msg:
                self.cv.itemconfig(self._msg, text=msg)
            self.win.update_idletasks()
            self.win.update()
        except Exception:  # noqa: BLE001
            pass

    def close(self):
        if self._closed:
            return
        self._closed = True
        try:
            if getattr(self, "win", None):
                self.win.destroy()
        except Exception:  # noqa: BLE001
            pass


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
class MarqueeLabel(tk.Canvas):
    """长文本滚动字幕：放得下就静态显示；放不下就无限循环滚动，
    移出左侧后从右侧重新进入。窗口最小化时暂停。"""

    def __init__(self, parent, text="", font=None, fg=FG, bg=PANEL, anchor="w",
                 speed=36, gap=48, **kw):
        super().__init__(parent, bg=bg, highlightthickness=0, bd=0, **kw)
        self._text = str(text or "")
        self._font = tkfont.Font(font=font) if font else tkfont.Font()
        self._fg = fg
        self._anchor = anchor
        self._speed = speed
        self._gap = gap
        self._offset = 0.0
        self._tw = 0
        self._loop_id = None
        self._last = 0.0
        self.bind("<Configure>", lambda e: self._relayout())
        self.bind("<Destroy>", lambda e: self._loop_stop())
        self.set_text(self._text)

    def set_text(self, text):
        self._text = str(text or "")
        self._offset = 0.0
        self._relayout()

    def configure(self, **kw):
        if "fg" in kw:
            self._fg = kw.pop("fg")
        if "bg" in kw:
            super().configure(bg=kw.pop("bg"))
        if "font" in kw:
            self._font = tkfont.Font(font=kw.pop("font"))
        if "anchor" in kw:
            self._anchor = kw.pop("anchor")
        if kw:
            super().configure(**kw)
        self._relayout()

    def _relayout(self):
        if not self.winfo_exists():
            return
        w = self.winfo_width()
        self.delete("all")
        if not self._text or w <= 1:
            self._loop_stop()
            return
        self._tw = self._font.measure(self._text)
        h = self.winfo_height() or 22
        if self._tw <= w:
            self._loop_stop()
            if self._anchor == "center":
                x, anc = w / 2, "center"
            else:
                x, anc = 0, "w"
            self.create_text(x, h / 2, text=self._text, font=self._font,
                             fill=self._fg, anchor=anc)
            return
        self._last = time.time()
        self._loop_start()
        self._draw_frame()

    def _loop_start(self):
        if self._loop_id is None:
            self._loop_id = self.after(30, self._step)

    def _loop_stop(self):
        if self._loop_id is not None:
            try:
                self.after_cancel(self._loop_id)
            except tk.TclError:
                pass
            self._loop_id = None

    def _step(self):
        self._loop_id = None
        if not self.winfo_exists():
            return
        try:
            top = self.winfo_toplevel()
            if top.state() != "iconic":
                now = time.time()
                dt = now - self._last
                self._last = now
                self._offset -= self._speed * dt
                total = self._tw + self._gap
                if -self._offset >= total:
                    self._offset += total
                self._draw_frame()
        except tk.TclError:
            return
        if self.winfo_exists():
            self._loop_id = self.after(30, self._step)

    def _draw_frame(self):
        self.delete("all")
        w = self.winfo_width()
        h = self.winfo_height() or 22
        x = self._offset
        while x < w:
            self.create_text(x, h / 2, text=self._text, font=self._font,
                             fill=self._fg, anchor="w")
            x += self._tw + self._gap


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
        self.search_seq = {}        # content tab -> 搜索版本号，丢弃过期异步结果
        self.expanded = set()       # (tab, project_id) 当前展开的卡片
        self.expand_data = {}       # (tab, project_id) -> {"deps": [...], "versions": [...]} 缓存
        self.expand_all = set()     # (tab, project_id) 已点「显示全部版本」的卡片
        self._card_bodies = {}      # (tab, project_id) -> 展开体 Frame（每次重绘重建）
        self.content_cache = {}     # (tab,来源,词,版本,类型) -> (时间,进度,结果)：避免切页重复联网
        self.content_loading = {}   # content tab -> 是否正在增量加载
        self.icon_loading = set()
        self.icon_waiters = {}      # 图标 URL -> [(label, fallback)]，下载完成后统一回填，避免重绘丢图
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
        _apply_theme(cfg.get("theme", "dark"))
        if _is_hex_color(cfg.get("accentColor", "")):
            _apply_accent(cfg.get("accentColor"))
        if _is_hex_color(cfg.get("fgColor", "")):
            _apply_fg(cfg.get("fgColor"))
        self.root.title(MCL_TITLE)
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
        # 下载中心：后台任务队列 + 右下角进度球 + 左下角完成通知
        self.dlcenter = DownloadCenter(self)
        self._current_page = "home"
        self._dl_return_page = "home"
        self._toast_queue = []
        self._toast_busy = False
        self._ball_photo = None
        self._build_download_overlay()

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
        self._topbar = top
        tk.Label(top, text="MCL", font=("Segoe UI", 22, "bold"), fg=ACCENT, bg=PANEL).pack(side="left", padx=(16, 4), pady=10)
        tk.Label(top, text=f"v{MCL_VERSION}", font=(FONT, 11), fg=FG_DIM, bg=PANEL).pack(side="left", pady=10)
        for text, cmd in (("启动", self.show_splash),
                          ("下载", lambda: self.show_page("home")),
                          ("联机", lambda: self.show_page("lan")),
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
                            f"版本: {MCL_VERSION} {MCL_STAGE or '正式版'} · 构建 {MCL_BUILD}\n\n"
                            "一个轻量的 Minecraft 启动器：\n"
                            "· 版本下载（正式版 / 预览版 / 远古版 / 愚人节版）\n"
                            "· 模组 / 整合包 / 数据包 / 资源包 / 光影下载\n"
                            "· JDK 自动分配、内存自动分配\n"
                            "· 离线 / 正版(微软) / LittleSkin 登录\n\n"
                            "免费发布，欢迎使用！", parent=self._visible_parent())

    STATUS_H = 26          # 底部状态栏高度，通知条都往上让这么多
    BALL_SIZE = 24         # 状态栏里的小进度球边长（放在状态栏内，不压页面内容）

    def _build_statusbar(self):
        bar = tk.Frame(self.root, bg=PANEL2, height=self.STATUS_H)
        bar.pack(fill="x", side="bottom")
        bar.pack_propagate(False)
        self.status = tk.StringVar(value="就绪")
        tk.Label(bar, textvariable=self.status, font=(FONT, 9), fg=FG_DIM, bg=PANEL2,
                 anchor="w").pack(side="left", padx=12)
        # 小进度球（先不打包，有下载任务时才显示；位于状态栏内，不会挡住页面）
        self._ball = tk.Canvas(bar, width=self.BALL_SIZE, height=self.BALL_SIZE,
                               bg=PANEL2, highlightthickness=0, bd=0, cursor="hand2")
        self._ball.bind("<Button-1>", lambda e: self.open_download_center())
        # 状态栏右侧常驻入口：没有进度球时也能进下载管理
        self.dl_btn = tk.Button(bar, text="下载管理", font=(FONT, 9), bg=PANEL2, fg=FG,
                                activebackground="#2f3641", activeforeground=FG,
                                relief="flat", padx=8, command=self.open_download_center)
        self.dl_btn.pack(side="right", padx=(0, 8), pady=1)

    # ---------------- 下载中心（进度球 / 完成通知 / 下载面板） ----------------
    def _build_download_overlay(self):
        """左下角完成通知；小进度球建在状态栏里（见 _build_statusbar）。
        球只在有下载任务时出现，全部结束后自动隐藏。"""
        # 左下完成通知（初始藏在屏幕外左侧）：PCL2 式绿色横条，白字
        self._toast = tk.Frame(self.root, bg="#21A621", highlightthickness=0)
        self._toast_lbl = tk.Label(self._toast, text="", bg="#21A621", fg="#ffffff",
                                   font=(FONT, 10), padx=16, pady=9, anchor="w")
        self._toast_lbl.pack(fill="x")
        # 初始藏到窗口左边界外，y 抬到状态栏上方（负值），保证整条完整露出
        self._toast.place(relx=0, rely=1.0, anchor="sw", x=-600, y=-(self.STATUS_H + 8))

    def _build_dlcenter_page(self, f):
        head = tk.Frame(f, bg=BG)
        head.pack(fill="x", padx=14, pady=(12, 6))
        tk.Button(head, text="← 返回", font=(FONT, 10), bg=PANEL2, fg=FG,
                  activebackground="#2f3641", activeforeground=FG, relief="flat",
                  padx=12, pady=5, command=self.back_from_download_center).pack(side="left")
        tk.Label(head, text="下载管理", font=(FONT, 13, "bold"), fg=FG, bg=BG).pack(
            side="left", padx=(14, 0))
        body = tk.Frame(f, bg=BG)
        body.pack(fill="both", expand=True, padx=14, pady=6)
        self._dlc_canvas = tk.Canvas(body, bg=BG, highlightthickness=0)
        sb = ttk.Scrollbar(body, orient="vertical", command=self._dlc_canvas.yview)
        self._dlc_inner = tk.Frame(self._dlc_canvas, bg=BG)
        self._dlc_canvas.configure(yscrollcommand=sb.set)
        self._dlc_canvas.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        win = self._dlc_canvas.create_window((0, 0), window=self._dlc_inner, anchor="nw")
        self._dlc_inner.bind(
            "<Configure>",
            lambda e: self._dlc_canvas.configure(scrollregion=self._dlc_canvas.bbox("all")))
        self._dlc_canvas.bind("<Configure>", lambda e: self._dlc_canvas.itemconfigure(win, width=e.width))
        self._dlc_canvas.bind("<MouseWheel>",
                              lambda e: self._dlc_canvas.yview_scroll(-1 if e.delta > 0 else 1, "units"))

    def _draw_ball(self, pct, active):
        """PIL 画状态栏小进度球：蓝色圆底，下载中浅色填充从底部涨到顶部，
        白色下载列表图标（✓/○ + 两条横线）叠在最上。"""
        try:
            from PIL import Image, ImageDraw, ImageTk
        except Exception:  # noqa: BLE001
            return
        S = self.BALL_SIZE
        r = 10
        cx = cy = S // 2
        blue = "#127AE1"
        blue_light = "#8FC8F7"
        img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        # 主球蓝底
        d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=blue)
        if active:
            # 进度层：圆内底色为蓝，底部矩形为浅色，再整圆贴回主球（避免透明盖掉蓝底）
            prog = Image.new("RGBA", (S, S), blue)
            pd = ImageDraw.Draw(prog)
            h = int(round(2 * r * max(0.0, min(100.0, pct)) / 100.0))
            if h > 0:
                pd.rectangle((cx - r, cy + r - h, cx + r, cy + r), fill=blue_light)
            mask = Image.new("L", (S, S), 0)
            md = ImageDraw.Draw(mask)
            md.ellipse((cx - r, cy - r, cx + r, cy + r), fill=255)
            img.paste(prog, (0, 0), mask)
        # 白色任务列表图标（缩小版）
        d = ImageDraw.Draw(img)
        white = "#ffffff"
        d.line([(cx - 5, cy - 2), (cx - 2, cy + 1), (cx + 2, cy - 4)],
               fill=white, width=2, joint="curve")
        d.rectangle((cx + 3, cy - 3, cx + 8, cy - 1.5), fill=white)
        d.ellipse((cx - 4, cy + 2, cx - 1, cy + 5), outline=white, width=1)
        d.rectangle((cx + 3, cy + 3, cx + 8, cy + 4.5), fill=white)
        self._ball_photo = ImageTk.PhotoImage(img)
        self._ball.delete("all")
        self._ball.create_image(0, 0, anchor="nw", image=self._ball_photo)

    def refresh_download_center(self):
        """进度球与面板列表按任务现状刷新（主线程调用）。
        有在跑的任务才显示球；全部结束后球自动隐藏。"""
        active = self.dlcenter.active_tasks()
        if active:
            self._draw_ball(self.dlcenter.overall_pct(), True)
            # 小进度球放回状态栏右侧（下载管理按钮左边）
            if not self._ball.winfo_manager():
                self._ball.pack(side="right", padx=(0, 6), pady=1)
        else:
            self._ball.pack_forget()
        if hasattr(self, "dl_btn"):
            n = len(active)
            self.dl_btn.config(text=f"下载管理 ({n})" if n else "下载管理",
                               fg=ACCENT if n else FG)
        self._render_dlc_list()

    def _render_dlc_list(self):
        if not hasattr(self, "_dlc_inner"):
            return
        for w in self._dlc_inner.winfo_children():
            w.destroy()
        tasks = self.dlcenter.tasks
        if not tasks:
            tk.Label(self._dlc_inner, text="暂无下载任务", bg=BG, fg=FG_DIM,
                     font=(FONT, 10), pady=40).pack()
            return
        for t in tasks:
            card = tk.Frame(self._dlc_inner, bg=PANEL, padx=12, pady=10)
            card.pack(fill="x", pady=5)
            top = tk.Frame(card, bg=PANEL)
            top.pack(fill="x")
            name = t.name if len(t.name) <= 48 else t.name[:47] + "…"
            tk.Label(top, text=name, bg=PANEL, fg=FG, font=(FONT, 10, "bold"),
                     anchor="w").pack(side="left", fill="x")
            if t.is_active():
                # 版本下载由外部安装流程驱动，没有后台线程可取消，不显示 × 按钮
                if getattr(t, "kind", "file") == "file":
                    tk.Button(top, text="×", bg=PANEL, fg=ERR, relief="flat",
                              activebackground=PANEL2, activeforeground=ERR,
                              font=(FONT, 12, "bold"), padx=6,
                              command=lambda x=t: self.dlcenter.cancel(x)).pack(side="right")
            else:
                tk.Button(top, text="清除", bg=PANEL, fg=FG_DIM, relief="flat",
                          activebackground=PANEL2, activeforeground=FG,
                          font=(FONT, 9), padx=6,
                          command=lambda x=t: self.dlcenter.remove(x)).pack(side="right")
            if t.state in ("downloading", "stopping"):
                bar = ttk.Progressbar(card, maximum=100)
                bar.pack(fill="x", pady=(8, 4))
                bar["value"] = t.pct
                if getattr(t, "unit", "bytes") == "count":
                    info = f"{t.done} / {t.total} · {t.pct:.0f}%"
                    if getattr(t, "last_msg", ""):
                        info = f"{t.last_msg}（{info}）"
                elif t.total:
                    info = f"已下载 {human_size(t.done)} / 共 {human_size(t.total)} · {t.pct:.0f}%"
                else:
                    info = "下载中…"
                tk.Label(card, text=info, bg=PANEL, fg=FG_DIM, font=(FONT, 9),
                         anchor="w").pack(fill="x")
            elif t.state == "done":
                tk.Label(card, text="已完成", bg=PANEL, fg=ACCENT, font=(FONT, 9),
                         anchor="w").pack(fill="x", pady=(6, 0))
            elif t.state == "error":
                tk.Label(card, text=f"失败：{t.err}", bg=PANEL, fg=ERR, font=(FONT, 9),
                         anchor="w", wraplength=520).pack(fill="x", pady=(6, 0))
            elif t.state == "canceled":
                tk.Label(card, text="已取消", bg=PANEL, fg=FG_DIM, font=(FONT, 9),
                         anchor="w").pack(fill="x", pady=(6, 0))

    def open_download_center(self):
        self._dl_return_page = self._current_page
        self.show_page("dlcenter")

    def back_from_download_center(self):
        self.show_page(self._dl_return_page)

    # ---------------- 完成通知（左下角滑入滑出，不挡操作） ----------------
    def on_download_settled(self, t):
        if t.state == "done":
            self.set_status(f"已下载到: {t.dest}" if t.dest else f"已完成: {t.name}")
            prefix = "版本下载" if getattr(t, "kind", "file") == "version" else "Mod 下载"
            self._queue_toast(f"{prefix}：{t.name} 成功！")
            # 完成的任务不再堆在「下载管理」里占地方：留 1.5 秒让通知条走完就自动清掉
            self.root.after(1500, lambda x=t: self._auto_clear_task(x))
            if getattr(t, "kind", "file") == "file":
                self._check_new_mod_conflict(t)
        elif t.state == "error":
            self.set_status(f"下载 {t.name} 失败: {t.err}")
            # 版本下载的失败已经由 _download_err 弹过错误框，这里不再重复弹窗
            if getattr(t, "kind", "file") != "version":
                messagebox.showerror("下载失败", f"{t.name}\n{t.err}", parent=self._visible_parent())
        elif t.state == "canceled":
            self.set_status(f"已停止下载 {t.name}")

    def _auto_clear_task(self, t):
        """下载完成后自动从列表清掉（失败/取消的还留着，方便看原因）。"""
        try:
            self.dlcenter.remove(t)
            self.refresh_download_center()
        except Exception:  # noqa: BLE001
            pass

    def _check_new_mod_conflict(self, t):
        """刚下好的模组如果和 mods 里已有的模组互相声明不兼容，立刻提醒，
        别等进游戏看到红屏「Error loading mods」。"""
        try:
            dest = Path(t.dest)
        except Exception:  # noqa: BLE001
            return
        if dest.suffix.lower() != ".jar" or not dest.exists():
            return
        mods_dir = dest.parent
        name = dest.name

        def work():
            try:
                hits = moddeps.check_conflicts(mods_dir)
            except Exception as e:  # noqa: BLE001
                logging.getLogger("mcl.ui").warning("下载后冲突自检失败: %s", e)
                return []
            own = [h for h in hits if name in (h.get("file"), h.get("other_file"))]
            return own

        q = run_async(work, on_done=lambda hits: self._show_mod_conflicts(hits, only_jar=name),
                      on_error=lambda e: None)
        poll_queue(self.root, q, lambda hits: self._show_mod_conflicts(hits, only_jar=name),
                   lambda e: None)

    def _show_mod_conflicts(self, conflicts, only_jar=""):
        """弹窗列出模组冲突。only_jar 非空表示这次只关心新下的那个文件。"""
        if not conflicts:
            return
        lines = []
        for c in conflicts[:8]:
            lines.append("· " + c["msg"])
        if len(conflicts) > 8:
            lines.append(f"（还有 {len(conflicts) - 8} 条未列出）")
        head = f"刚下载的 {only_jar} 有冲突：" if only_jar else "检测到模组冲突："
        messagebox.showwarning(
            "模组冲突提醒",
            head + "\n\n" + "\n".join(lines) +
            "\n\n进游戏会直接红屏报 Error loading mods，建议先删掉其中一个再启动。",
            parent=self._visible_parent())

    def _queue_toast(self, msg):
        self._toast_queue.append(msg)
        if not self._toast_busy:
            self._run_toast()

    def _run_toast(self):
        if not self._toast_queue:
            self._toast_busy = False
            return
        self._toast_busy = True
        msg = self._toast_queue.pop(0)
        # 长名字换行，别让通知条冲出窗口右边
        self._toast_lbl.config(text=msg, wraplength=max(320, self.root.winfo_width() - 90))
        self._toast_slide(entering=True, on_done=lambda: self.root.after(1000, self._leave_toast))

    def _leave_toast(self):
        self._toast_slide(entering=False, on_done=self._run_toast)

    def _toast_slide(self, entering, on_done, x=None):
        """通知条横向滑动：y 固定在状态栏上方，只改 x，保证整条完整露出窗口内。"""
        up = -(self.STATUS_H + 8)
        self._toast.update_idletasks()
        width = max(220, self._toast.winfo_width())
        hidden = -(width + 24)          # 完全藏到窗口左边界外
        if x is None:
            x = hidden if entering else 18
            self._toast.place_configure(x=x, y=up)
            tk.Misc.tkraise(self._toast)
        target = 18 if entering else hidden
        if (entering and x >= target) or (not entering and x <= target):
            self._toast.place_configure(x=target, y=up)
            on_done()
            return
        # 缓动：越接近终点步子越小，收尾不突兀
        remain = abs(target - x)
        step = max(5, min(28, remain // 2 + 5))
        x += step if entering else -step
        self._toast.place_configure(x=x, y=up)
        self.root.after(16, lambda: self._toast_slide(entering, on_done, x))


    # ---------------- 标签页
    def _build_tabs(self):
        body = tk.Frame(self.root, bg=BG)
        self._tabs_body = body
        body.pack(fill="both", expand=True, padx=8, pady=(8, 4))
        nav = tk.Frame(body, bg=PANEL, width=190)
        pagebox = tk.Frame(body, bg=BG)
        nav.pack(side="left", fill="y")
        nav.pack_propagate(False)
        pagebox.pack(side="right", fill="both", expand=True)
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
        # 联机大厅页
        self.tab_lan = tk.Frame(pagebox, bg=BG)
        add_page("lan", self.tab_lan)
        self.lan_panel = lan.LanPanel(self, self.tab_lan)
        # 下载中心页（不进左侧导航，点右下角进度球进入）
        self.tab_dlcenter = tk.Frame(pagebox, bg=BG)
        add_page("dlcenter", self.tab_dlcenter)
        self._build_dlcenter_page(self.tab_dlcenter)
        self.show_page("home")

    # 这些顶级页面不显示左侧导航栏
    NO_SIDEBAR_PAGES = {"lan", "settings", "dlcenter"}
    # 这些「子页面」连顶部导航（启动/下载/联机/设置/更多）也一起收起来，
    # 页面自己带「← 返回」，不需要两套导航抢地方
    NO_TOPBAR_PAGES = {"dlcenter"}

    def _toggle_chrome(self, key):
        """左侧栏与顶部导航的显示切换。"""
        if key in self.NO_SIDEBAR_PAGES:
            self.nav.pack_forget()
        else:
            self.nav.pack(side="left", fill="y")
        bar = getattr(self, "_topbar", None)
        if bar is None:
            return
        if key in self.NO_TOPBAR_PAGES:
            bar.pack_forget()
        elif not bar.winfo_manager():
            bar.pack(fill="x", before=getattr(self, "_tabs_body", None))

    def show_page(self, key):
        f = self.pages.get(key)
        if f:
            f.tkraise()
        self._current_page = key
        self._toggle_chrome(key)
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
        # 两组加载器：现在加载器（默认）/ 以前加载器（只服务老版本）
        era = tk.Frame(f, bg=BG)
        era.pack(fill="x", padx=14, pady=(8, 2))
        self._loader_era = "now"
        self._loader_era_btns = {}
        for _k, _t in (("now", "现在加载器"), ("old", "以前加载器")):
            _b = tk.Button(era, text=_t, font=(FONT, 10), relief="flat", bd=0, padx=14, pady=5,
                           command=lambda kk=_k: self._loader_switch_era(kk))
            _b.pack(side="left", padx=(0, 6))
            self._loader_era_btns[_k] = _b
        self._loader_era_hint = tk.Label(era, text="", font=(FONT, 9), fg=FG_DIM, bg=BG, anchor="w")
        self._loader_era_hint.pack(side="left", padx=(8, 0))
        # 底部操作栏必须先 pack（side=bottom），否则会被下面 expand 的列表挤得看不见
        bottom = tk.Frame(f, bg=BG)
        bottom.pack(side="bottom", fill="x", padx=14, pady=(4, 8))
        tk.Button(bottom, text="下载游戏", font=(FONT, 11), bg=ACCENT_DARK, fg="#ffffff", relief="flat",
                  padx=14, pady=6, command=self._loader_download_game).pack(side="left")
        self._loader_msg = tk.Label(f, text="", font=(FONT, 9), fg=FG_DIM, bg=BG, justify="left",
                                    wraplength=920, anchor="w")
        self._loader_msg.pack(side="bottom", fill="x", padx=16, pady=(0, 8))
        holder = tk.Frame(f, bg=BG)
        holder.pack(fill="both", expand=True, padx=14, pady=4)
        # 两组都用带竖向滚动条的画布：窗口小的时候能滚，不会被裁掉
        nowframe, box, self._loader_now_canvas = self._make_scroll_area(holder)
        nowframe.place(x=0, y=0, relwidth=1, relheight=1)
        self._loader_box_now = nowframe
        oldframe, oldbox, self._loader_old_canvas = self._make_scroll_area(holder)
        oldframe.place(x=0, y=0, relwidth=1, relheight=1)
        self._loader_box_old = oldframe
        self._loader_rows = {}
        self._loader_photos = {}
        loader_names = [("fabric", "Fabric"), ("forge", "Forge"), ("neoforge", "NeoForge"),
                        ("neofabric", "NeoFabric"), ("quilt", "Quilt"),
                        ("optifine", "OptiFine（模组）"), ("liteloader", "LiteLoader")]
        self._loader_labels = dict(loader_names)
        self._loader_compat = {
            "fabric": {"fabric", "quilt"},
            "quilt": {"fabric", "quilt"},
            # NeoFabric 是 Fabric 的魔改分支，装它就不能再叠 Fabric/Quilt（Loader 会打架）
            "neofabric": {"neofabric"},
            "forge": {"forge", "optifine", "liteloader"},
            "neoforge": {"neoforge", "optifine"},
            "optifine": {"optifine", "forge", "neoforge", "liteloader"},
            "liteloader": {"liteloader", "forge", "optifine"},
        }
        for k, name in loader_names:
            outer = tk.Frame(box, bg=PANEL2)
            outer.pack(fill="x", pady=3)
            row = tk.Frame(outer, bg=PANEL2)
            row.pack(fill="x")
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
            if k == "neofabric":
                tk.Label(outer, text="⚠ 警告此加载器为测试版，请勿加载 Fabric 模组",
                         font=(FONT, 9), fg=WARN, bg=PANEL2, anchor="w").pack(
                    fill="x", padx=(44, 8), pady=(0, 4))
        # ---- 以前加载器：老版本专用；和「现在加载器」一样只用下拉选版本
        tk.Label(oldbox, text="只给老版本用。选好游戏版本后，下面会标出这个加载器能不能用，"
                              "并从官方接口取它自己的版本列表。想装哪个就在下拉里选版本，"
                              "再点左下角「下载游戏」，会连原版一起装好；"
                              "不选就保持「不选择加载器」。",
                 font=(FONT, 9), fg=FG_DIM, bg=BG, justify="left", wraplength=620,
                 anchor="w").pack(fill="x", pady=(0, 6))
        self._legacy_rows = {}
        self._legacy_vers = {}
        self._legacy_pending = []
        for _d in legacy.LEGACY_LOADERS:
            outer = tk.Frame(oldbox, bg=PANEL2)
            outer.pack(fill="x", pady=3)
            row = tk.Frame(outer, bg=PANEL2)
            row.pack(fill="x")
            ph = self._loader_icon_photo(_d["key"])
            if ph is not None:
                tk.Label(row, image=ph, bg=PANEL2).pack(side="left", padx=(8, 0))
            tk.Label(row, text=_d["name"], font=(FONT, 11), fg=FG, bg=PANEL2,
                     width=20, anchor="w").pack(side="left", padx=(4, 4))
            st = tk.Label(row, text=f"支持 {_d['support']}", font=(FONT, 10), fg=FG_DIM,
                          bg=PANEL2, width=20, anchor="w")
            st.pack(side="left")
            cb = ttk.Combobox(row, font=(FONT, 10), width=26, state="disabled")
            cb.pack(side="left", padx=6)
            cb.bind("<<ComboboxSelected>>", lambda e, dd=_d: self._legacy_picked(dd))
            tk.Label(outer, text=_d["note"], font=(FONT, 9), fg=FG_DIM, bg=PANEL2,
                     anchor="w").pack(fill="x", padx=(44, 8), pady=(0, 4))
            self._legacy_rows[_d["key"]] = {"state": st, "cb": cb, "vers": []}
        try:
            self.ver_var.trace_add("write", lambda *a: self._legacy_refresh())
        except Exception:  # noqa: BLE001
            pass
        self._bind_inner_wheel(box)
        self._bind_inner_wheel(oldbox)
        self._loader_switch_era("now")
        self._legacy_refresh()
        self.root.after(150, self._loader_fill_latest)
        self.root.after(600, self._migrate_version_names)

    def _make_scroll_area(self, parent):
        """带竖向滚动条的容器：内容超高时能滚，窗口再小也不会把行裁掉。
        返回 (外层Frame, 内层Frame, Canvas)，外层用 place 叠放。"""
        outer = tk.Frame(parent, bg=BG)
        canvas = tk.Canvas(outer, bg=BG, highlightthickness=0, bd=0, takefocus=0)
        bar = ttk.Scrollbar(outer, orient="vertical", command=canvas.yview)
        inner = tk.Frame(canvas, bg=BG)
        win = canvas.create_window((0, 0), window=inner, anchor="nw")
        canvas.configure(yscrollcommand=bar.set)
        canvas.pack(side="left", fill="both", expand=True)
        bar.pack(side="right", fill="y")

        def _sync(_e=None):
            try:
                canvas.configure(scrollregion=canvas.bbox("all"))
            except Exception:  # noqa: BLE001
                pass

        def _fit(e):
            try:
                canvas.itemconfigure(win, width=e.width)
            except Exception:  # noqa: BLE001
                pass
            _sync()

        inner.bind("<Configure>", _sync)
        canvas.bind("<Configure>", _fit)
        return outer, inner, canvas

    def _bind_inner_wheel(self, inner):
        """把鼠标滚轮绑到内容区里的每一个控件上（不用 bind_all，免得和版本列表抢）。"""
        canvas = inner.master
        if not isinstance(canvas, tk.Canvas):
            return

        def _wheel(e):
            try:
                step = int(-1 * (e.delta / 120))
                canvas.yview_scroll(step if step else (-1 if e.delta > 0 else 1), "units")
            except Exception:  # noqa: BLE001
                return "break"
            return "break"

        def walk(w):
            try:
                w.bind("<MouseWheel>", _wheel, add="+")
            except Exception:  # noqa: BLE001
                pass
            for c in w.winfo_children():
                walk(c)

        walk(inner)

    def _loader_switch_era(self, key):
        """在「现在加载器」和「以前加载器」之间切换，默认停在现在加载器。"""
        self._loader_era = "old" if key == "old" else "now"
        box = self._loader_box_old if self._loader_era == "old" else self._loader_box_now
        try:
            box.tkraise()
        except Exception:  # noqa: BLE001
            pass
        for k, b in getattr(self, "_loader_era_btns", {}).items():
            on = (k == self._loader_era)
            try:
                b.configure(bg=ACCENT_DARK if on else PANEL2, fg="#ffffff" if on else FG)
            except Exception:  # noqa: BLE001
                pass
        hint = getattr(self, "_loader_era_hint", None)
        if hint is not None:
            hint.configure(text="（老版本专用：每行右侧「安装」，能自动装的会直接装）"
                           if self._loader_era == "old" else "")
        self._legacy_refresh()

    def _legacy_open(self, d, url=None):
        try:
            webbrowser.open(url or d["url"])
            self.set_status(f"已在浏览器打开 {d['name']} 的官方页面")
        except Exception as e:  # noqa: BLE001
            messagebox.showinfo("提示", f"打不开浏览器：{e}", parent=self._visible_parent())

    def _legacy_refresh(self, mcver=None):
        """按当前选中的游戏版本，给「以前加载器」的每一行标上可用/不可用，并刷新版本下拉。"""
        rows = getattr(self, "_legacy_rows", None)
        if not rows:
            return
        if mcver is None:
            try:
                mcver = self.ver_var.get()
            except Exception:  # noqa: BLE001
                mcver = ""
        mcver = str(mcver or "").strip()
        for k, r in rows.items():
            d = legacy.BY_KEY.get(k)
            if not d:
                continue
            try:
                if not mcver:
                    r["state"].configure(text=f"支持 {d['support']}", fg=FG_DIM)
                elif legacy.matches(d, mcver):
                    r["state"].configure(text=f"✔ {mcver} 可用", fg=ACCENT)
                else:
                    r["state"].configure(text=f"此版本不支持（{d['support']}）", fg=WARN)
            except Exception:  # noqa: BLE001
                pass
        self._legacy_sched_versions(mcver)

    def _legacy_sched_versions(self, mcver):
        """版本列表要联网取，输入版本号时会连续触发，这里做个 400ms 去抖。"""
        h = getattr(self, "_legacy_ver_after", None)
        if h:
            try:
                self.root.after_cancel(h)
            except Exception:  # noqa: BLE001
                pass
        self._legacy_ver_after = self.root.after(400, lambda: self._legacy_query_versions(mcver))

    def _legacy_query_versions(self, mcver=None):
        """给版本下拉取「加载器自己的版本」：Ornithe 走 meta，Rift/Nil 走 GitHub 官方发布。"""
        if mcver is None:
            mcver = self.ver_var.get().strip()
        mcver = str(mcver or "").strip()
        rows = getattr(self, "_legacy_rows", None) or {}
        cache = getattr(self, "_legacy_vers", None)
        if cache is None:
            cache = self._legacy_vers = {}
        for k, r in rows.items():
            d = legacy.BY_KEY.get(k)
            cb = r.get("cb")
            if not d or cb is None:
                continue
            if not mcver or not legacy.matches(d, mcver):
                r["vers"] = []
                try:
                    cb.configure(values=[NO_LOADER], state="readonly")
                    cb.set(NO_LOADER)
                except Exception:  # noqa: BLE001
                    pass
                continue
            ck = (k, mcver)
            if ck in cache:
                self._legacy_fill_versions(k, cache[ck])
                continue
            if any(t.is_alive() for t, kk, mm in getattr(self, "_legacy_pending", []) if kk == k and mm == mcver):
                continue
            r["vers"] = []
            try:
                cb.configure(values=[NO_LOADER], state="readonly")
                cb.set("查询中…")
            except Exception:  # noqa: BLE001
                pass

            def _job(kk=k, mm=mcver):
                cache[(kk, mm)] = self._safe_loader_call(
                    lambda: content.legacy_loader_versions(kk, mm))

            t = threading.Thread(target=_job, daemon=True)
            t.start()
            if getattr(self, "_legacy_pending", None) is None:
                self._legacy_pending = []
            self._legacy_pending.append((t, k, mcver))
        self.root.after(200, self._legacy_join_versions)

    def _legacy_join_versions(self):
        pending = getattr(self, "_legacy_pending", None) or []
        alive = [p for p in pending if p[0].is_alive()]
        self._legacy_pending = alive
        if alive:
            self.root.after(200, self._legacy_join_versions)
            return
        try:
            cur = self.ver_var.get().strip()
        except Exception:  # noqa: BLE001
            cur = ""
        for (k, mcver), res in list(getattr(self, "_legacy_vers", {}).items()):
            if mcver == cur:
                self._legacy_fill_versions(k, res)

    def _legacy_fill_versions(self, key, result):
        r = (getattr(self, "_legacy_rows", None) or {}).get(key)
        if not r:
            return
        cb = r.get("cb")
        d = legacy.BY_KEY.get(key) or {}
        st, val = result if isinstance(result, tuple) and len(result) == 2 else ("ok", result)
        vers = [str(v) for v in list(val or [])] if st == "ok" else []
        if not vers:
            # 没有官方版本清单的（Babric / Rift 限流时 / ModLoader）：给出「手动安装步骤」
            # 这一条，选中后点「下载游戏」会把原版装好并把官方步骤弹出来
            r["vers"] = []
            vals = [NO_LOADER]
            if d.get("install") != "auto":
                vals.append(MANUAL_PICK)
            try:
                cb.configure(values=vals, state="readonly")
                cb.set(NO_LOADER)
            except Exception:  # noqa: BLE001
                pass
            return
        r["vers"] = vers
        try:
            old = cb.get()
            cb.configure(values=[NO_LOADER] + vers, state="readonly")
            # 和「现在加载器」一致：默认不选，只有玩家自己挑中才算要装
            cb.set(old if old in vers else NO_LOADER)
        except Exception:  # noqa: BLE001
            pass

    def _legacy_picked(self, d):
        """以前加载器的下拉被改动时的提示：选了就说明点「下载游戏」会连它一起装。"""
        cb = ((getattr(self, "_legacy_rows", None) or {}).get(d["key"]) or {}).get("cb")
        try:
            raw = str(cb.get() or "").strip() if cb is not None else ""
        except Exception:  # noqa: BLE001
            raw = ""
        if raw == MANUAL_PICK:
            self._loader_msg.configure(
                text=f"已选 {d['name']}：点「下载游戏」会装好原版，再给出官方安装步骤"
                     f"（这个加载器没有可自动化的安装接口）。")
            return
        ver = self._legacy_pick_version(d["key"])
        if not ver:
            self._loader_msg.configure(text="已设为不安装这个加载器。")
            return
        if d.get("install") == "auto":
            self._loader_msg.configure(
                text=f"已选 {d['name']} {ver}：点左下角「下载游戏」会连原版一起装好。")
        else:
            self._loader_msg.configure(
                text=f"已选 {d['name']} {ver}：点「下载游戏」会装好原版，再给出官方安装步骤"
                     f"（这个加载器没有可自动化的安装接口）。")

    def _legacy_selected(self):
        """返回 [(key, 版本)]：以前加载器里玩家真正选了版本的行（手动步骤记为 MANUAL_PICK）。"""
        out = []
        for k, r in (getattr(self, "_legacy_rows", None) or {}).items():
            cb = r.get("cb")
            if cb is None:
                continue
            try:
                raw = str(cb.get() or "").strip()
            except Exception:  # noqa: BLE001
                raw = ""
            if raw == MANUAL_PICK:
                out.append((k, MANUAL_PICK))
                continue
            if raw and raw in (r.get("vers") or []):
                out.append((k, raw))
        return out

    def _legacy_pick_version(self, key, mcver=None):
        r = (getattr(self, "_legacy_rows", None) or {}).get(key) or {}
        cb = r.get("cb")
        ver = cb.get().strip() if cb is not None else ""
        return ver if ver in (r.get("vers") or []) else ""

    def _legacy_install(self, d):
        """「以前加载器」每行右侧的「安装」：能一键装的直接装，只有手动装法的给步骤。"""
        mcver = self.ver_var.get().strip()
        if not mcver:
            messagebox.showinfo("提示", "请先在「版本名字」里选好游戏版本再装加载器",
                                parent=self._visible_parent())
            return
        if not legacy.matches(d, mcver):
            messagebox.showinfo(
                "提示", f"{d['name']} 不支持 {mcver}\n它只支持：{d['support']}",
                parent=self._visible_parent())
            return
        if d.get("install") != "auto":
            self._legacy_manual(d, mcver)
            return
        title = f"安装 {d['name']} {mcver}"
        pd = ProgressDialog(self._visible_parent(), title, "准备中…")
        q = run_async(lambda: self._legacy_install_worker(d, mcver, pd),
                      on_done=lambda r: self._loader_install_done(pd, r),
                      on_error=lambda e: self._loader_install_err(pd, e))
        poll_queue(self.root, q, lambda r: self._loader_install_done(pd, r),
                   lambda e: self._loader_install_err(pd, e))

    def _legacy_manual(self, d, mcver):
        """没有一键装法的加载器：把官方步骤摆出来，并给个直达下载页的入口。"""
        ver = self._legacy_pick_version(d["key"])
        url = d["url"]
        if d["key"] == "rift" and ver:
            url = f"https://github.com/DimensionalDevelopment/Rift/releases/tag/{ver}"
        steps = d.get("steps") or "这个加载器没有可自动化的安装接口。"
        tips = f"（当前游戏版本 {mcver}"
        if ver:
            tips += f"，已选 {d['name']} {ver}"
        tips += "）"
        if messagebox.askyesno(f"安装 {d['name']}", f"{steps}\n\n{tips}\n\n现在打开官方页面？",
                               parent=self._visible_parent()):
            self._legacy_open(d, url)

    def _legacy_install_worker(self, d, mcver, pd, ver=None):
        vdir = paths.versions_dir()
        entry = self._find_entry(mcver)
        if not entry:
            raise RuntimeError(f"版本清单里找不到 {mcver}")
        vj = self._version_json_typed(entry)
        if not install.local_version_path(mcver).exists():
            pd.set_text("正在下载游戏本体…")
            install.ensure_version(vj, lambda m, dd, t: (pd.set_text(m), pd.set(dd, t)))
        ver = ver or self._legacy_pick_version(d["key"])
        prog = lambda dd, t: pd.set(dd, t)  # noqa: E731
        if d["key"] == "ornithe":
            pd.set_text("正在安装 Ornithe…")
            ent = content.ornithe_entry(mcver, ver or None)
            if not ent:
                raise RuntimeError(f"Ornithe 没有发布 {mcver} 的加载器")
            vid = install.install_ornithe(mcver, ent, progress=prog, set_text=pd.set_text)
            ver = ent["loader"]["version"]
        elif d["key"] == "nilloader":
            vid = install.install_nilloader(mcver, ver or install.NILLOADER_VERSION,
                                            progress=prog, set_text=pd.set_text)
            ver = ver or install.NILLOADER_VERSION
        else:
            raise RuntimeError(f"{d['name']} 暂不支持一键安装，请按提示手动装")
        return {"msg": f"已安装 {d['name']} {ver}（{mcver}）", "vids": [vid]}

    def _loader_icon_photo(self, key, size=26):
        photos = getattr(self, "_loader_photos", None)
        if photos is None:
            photos = {}
            self._loader_photos = photos
        if key in photos:
            return photos[key]
        b64 = content.LOADER_ICONS.get(key)
        if not b64:
            # 没有对应图标的版本（识别不了）统一换成红石方块兜底图
            key = "unknown"
            b64 = content.LOADER_ICONS.get("unknown")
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
        self._legacy_refresh(mcver)
        self._query_results = {}
        jobs = (("fabric", lambda: content.fabric_loader_versions(mcver)),
                ("forge", lambda: content.forge_versions(mcver)),
                ("neoforge", lambda: content.neoforge_versions(mcver)),
                ("neofabric", lambda: content.neofabric_versions(mcver)),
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
        self._legacy_refresh(mcver)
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
            text=f"支持 {n_ok}/7 个。显示「此版本没有这个加载器」表示该加载器没为这个游戏版本发布过。想装哪个就在下拉里选版本，兼容的可同时选（会一起安装），不兼容的会自动禁用。OptiFine 是模组不是加载器，可与 Forge/NeoForge/LiteLoader 共存。NeoFabric 是 Fabric 魔改分支，只支持 1.20.1–1.20.6 与 1.21–1.21.11 这 18 个正式版，固定 Loader 1.2.0。")

    def _loader_download_game(self):
        mcver = self.ver_var.get().strip()
        if not mcver:
            messagebox.showinfo("提示", "请先输入游戏版本", parent=self._visible_parent())
            return
        # 选了加载器（现在 / 以前都算）：下载游戏本体 + 一并安装加载器，同一个进度窗
        picked = self._loader_selection_all()
        if picked:
            self._loader_install()
        else:
            self.download_version(mcver)

    def _legacy_keys(self):
        return {d["key"] for d in legacy.LEGACY_LOADERS}

    def _loader_selection_all(self):
        """现在加载器 + 以前加载器里玩家真正选了版本的项：[(key, 版本)]。"""
        picked = []
        for k, r in self._loader_rows.items():
            v = r["cb"].get() if r["vers"] else ""
            if v and v != NO_LOADER and not v.endswith("不兼容"):
                picked.append((k, v))
        picked.extend(self._legacy_selected())
        return picked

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
        picked = self._loader_selection_all()
        legacy_keys = self._legacy_keys()
        olds = [p for p in picked if p[0] in legacy_keys]
        nows = [p for p in picked if p[0] not in legacy_keys]
        if not picked:
            messagebox.showinfo("提示", "请先把某个加载器的版本下拉从「不选择加载器」改成要装的版本",
                                parent=self._visible_parent())
            return
        if olds and nows:
            messagebox.showinfo(
                "提示", "「以前加载器」不能和现在加载器同时装，请只留一个再下载。",
                parent=self._visible_parent())
            return
        if len(olds) > 1:
            messagebox.showinfo(
                "提示", "以前加载器一次只能装一个，请把其余的改回「不选择加载器」。",
                parent=self._visible_parent())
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
        title = "下载游戏 + 安装 " + " + ".join(v for _, v in picked)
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
        legacy_keys = self._legacy_keys()
        for sel, ver in picked:
            if sel in legacy_keys:
                msgs.append(self._install_legacy_one(sel, ver, mcver, pd, first=first,
                                                     base_needed=base_needed))
            else:
                msgs.append(self._install_one(sel, ver, mcver, pd, first=first,
                                              base_needed=base_needed, multi=multi))
            first = False
        after = {p.name for p in vdir.iterdir() if p.is_dir()}
        vids = [n for n in sorted(after - before) if n != mcver]
        return {"msg": "，".join(msgs) + f"（{mcver}）", "vids": vids}

    def _install_legacy_one(self, key, ver, mcver, pd, first=True, base_needed=True):
        """以前加载器：能一键装的直接装；只有手动装法的先备好原版，再把步骤弹出来。"""
        d = legacy.BY_KEY.get(key)
        if not d:
            raise RuntimeError(f"未知的加载器 {key}")
        if d.get("install") == "auto":
            r = self._legacy_install_worker(d, mcver, pd, ver=ver)
            return r["msg"]
        if first and base_needed:
            entry = self._find_entry(mcver)
            if not entry:
                raise RuntimeError(f"版本清单里找不到 {mcver}")
            vj = self._version_json_typed(entry)
            if not install.local_version_path(mcver).exists():
                pd.set_text("正在下载游戏本体…")
                install.ensure_version(vj, lambda m, dd, t: (pd.set_text(m), pd.set(dd, t)))
        # 工作线程里不开对话框，回到主线程再弹官方步骤
        self.root.after(500, lambda: self._legacy_manual(d, mcver))
        return f"{d['name']} 需要按官方步骤安装（步骤已在弹窗里给出）"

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
        elif sel == "neofabric":
            # NeoFabric 官方安装器会再从 GitHub 拖一遍 40MB 的 loader，网络差时基本卡死。
            # 这里按 loader jar 自带的 fabric-installer.json 直接生成版本 json，等价且快。
            jar = None
            install.install_neofabric(mcver, ver,
                                      progress=lambda d, t: pd.set(d, t),
                                      set_text=lambda m: pd.set_text(m))
            cmd = None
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
            # BMCLAPI 主站曾对 maven 直链返回 403，官方源在国内又常超时，
            # 这里按「可用镜像 → BMCLAPI → 官方」依次试，谁先成功用谁
            rel = f"net/neoforged/neoforge/{ver}/neoforge-{ver}-installer.jar"
            neoforge_urls = [
                f"https://mirror.zju.edu.cn/bmclapi/{rel}",
                f"https://bmclapi2.bangbang93.com/maven/{rel}",
                f"https://maven.neoforged.net/releases/{rel}",
            ]
            jar = cache / f"neoforge-{ver}-installer.jar"
            pd.set_text("正在下载 NeoForge 安装器（国内镜像）…")
            last_err = None
            for i, u in enumerate(neoforge_urls):
                try:
                    net.download(u, jar)
                    break
                except Exception as e:  # noqa: BLE001
                    last_err = e
                    logging.getLogger("mcl.ui").warning("NeoForge 安装器下载失败（源 %d）%s: %s", i + 1, u, e)
                    if i < len(neoforge_urls) - 1:
                        pd.set_text(f"镜像 {i + 1} 不可用，换下一个源…")
            else:
                raise RuntimeError(f"NeoForge 安装器下载失败：{last_err}")
            pd.set_text("正在安装…")
            # 安装器的库全挂在 maven.neoforged.net 上，国内经常卡死在这里，
            # 结果就是一个「json 有了、库没齐」的实例（启动时 neoforge/minecraft [MISSING]）。
            # 先按 install_profile 从国内镜像把库预下载好，安装器就只剩本地跑 processor。
            pd.set_text("预下载安装器依赖（国内镜像）…")
            try:
                install.seed_installer_libraries(
                    jar, progress=lambda m, d, t: pd.set(d, t), set_text=lambda m: pd.set_text(m))
            except Exception as e:  # noqa: BLE001
                logging.getLogger("mcl.ui").warning("预下载安装器依赖出错（继续尝试安装）：%s", e)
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
                                  **oscompat.hidden_kwargs())
        if proc is not None and proc.returncode != 0:
            tail = (proc.stdout or "")[-300:] + (proc.stderr or "")[-300:]
            raise RuntimeError(f"安装失败（退出码 {proc.returncode}）：{tail}")
        # 3. 独立版本收尾（对齐 PCL2：加载器版本自带原版 jar；
        #    Fabric/Quilt 把继承 json 合并为独立 json；本次新建的原版文件夹删除）
        new_fids = []
        if sel in ("fabric", "quilt", "neofabric", "forge", "neoforge"):
            for d in list(vdir.iterdir()):
                if d.is_dir() and d.name not in before:
                    fid = self._rename_version_dir(d.name, mcver, sel, ver, use_custom=not multi)
                    new_fids.append(fid)
                    self._finalize_standalone(fid, mcver, base_was_absent)
                    if sel == "neoforge":
                        # 安装器被网络卡住时只会写个 json 就退出，剩下的库和
                        # processor 产物全没有。这里当场查出来直接报错，
                        # 不让玩家带着半成品实例去启动（那样只会看到 [MISSING] 崩溃）。
                        miss = install.neoforge_missing_parts(ver, fid, jar)
                        if miss:
                            raise RuntimeError(
                                "NeoForge 安装没有跑完，缺这些文件：\n  - "
                                + "\n  - ".join(miss)
                                + "\n\n多半是官方安装器在 maven.neoforged.net 上下载卡住了。"
                                  "请重试一次；还不行就换个网络环境再装（或者先用别的启动器装好这套 NeoForge，"
                                  "再回 MCL 打开同一个 .minecraft）。")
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
                       "neofabric": "NeoFabric",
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
        e_name.bind("<Return>", lambda e, k=key: (self.refresh_version_tab(k), "break")[1])
        ttk.Button(top, text="重置条件", command=lambda: self.reset_filters(key)).pack(side="left")
        self.filters[(key, "name")] = e_name
        body = tk.Frame(parent, bg=BG)
        body.pack(fill="both", expand=True, padx=10, pady=6)
        cols = ("版本号", "类型", "发布时间", "Java", "状态", "简介")
        tree = ttk.Treeview(body, columns=cols, show="headings", height=12)
        for c in cols:
            tree.heading(c, text=c)
            tree.column(c, width=200 if c == "版本号" else 100, anchor="w")
        tree.column("发布时间", width=120)
        tree.column("简介", width=300)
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
        # 回车即搜索（模组/整合包/数据包/资源包/光影 各分栏通用）
        e_name.bind("<Return>", lambda e, k=key: (self.search_content(k), "break")[1])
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
            # 装好的整合包会直接成为启动页版本列表里的一项，这里不再重复列一遍
            self.instances_frame = None
        else:
            tk.Label(bottom, text="搜索后点卡片右侧「下载」按钮安装到对应目录",
                     font=(FONT, 9), fg=FG_DIM, bg=BG).pack(side="left")

    def _build_instances_area(self):
        frame = getattr(self, "instances_frame", None)
        if frame is None or not frame.winfo_exists():
            return
        for w in frame.winfo_children():
            w.destroy()
        if not self.instances:
            tk.Label(frame, text="还没有安装整合包。可点击上方「安装已有整合包」选择 .mrpack/.zip 文件，或在搜索结果中下载整合包。",
                     font=(FONT, 9), fg=FG_DIM, bg=BG).pack(anchor="w", padx=8, pady=4)
            return
        itree = ttk.Treeview(frame, columns=("名称", "游戏版本", "目录"), show="headings", height=4)
        for c, wd in (("名称", 160), ("游戏版本", 100), ("目录", 420)):
            itree.heading(c, text=c)
            itree.column(c, width=wd, anchor="w")
        for inst in self.instances:
            itree.insert("", "end", values=(inst.get("name", ""), inst.get("mc", ""), inst.get("dir", "")))
        itree.pack(side="left", fill="x", expand=True, padx=8, pady=4)
        btns = tk.Frame(frame, bg=BG)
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
            oscompat.open_path(str(inst["dir"]))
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
        # 左侧选择栏：普通设置 / 高级设置（样式与下载页左侧导航一致）
        sbar = tk.Frame(s, bg=PANEL, width=190)
        sbar.pack(side="left", fill="y")
        sbar.pack_propagate(False)
        tk.Label(sbar, text="设置", font=(FONT, 9, "bold"), fg=ACCENT,
                 bg=PANEL).pack(anchor="w", padx=16, pady=(12, 2))
        self._settings_mode = tk.StringVar(value="normal")
        self._settings_tabs = {}
        for key, text in (("normal", "普通设置"), ("advanced", "高级设置")):
            btn = tk.Button(sbar, text=text, font=(FONT, 11), bg=PANEL2, fg=FG,
                            activebackground="#2f3641", activeforeground=FG, relief="flat",
                            anchor="w", padx=14, pady=8, cursor="hand2",
                            command=lambda k=key: self._settings_switch(k))
            btn.pack(fill="x", padx=8, pady=1)
            self._settings_tabs[key] = btn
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
        # 高级设置（与普通设置同在一个滚动区，切换时只显示其中一个）
        self._settings_adv = tk.Frame(holder, bg=BG)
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
        # 外观主题（白天 / 夜晚）
        lft = tk.LabelFrame(frm, text="外观主题", bg=BG, fg=ACCENT)
        lft.pack(fill="x", pady=(0, 12))
        trow = tk.Frame(lft, bg=BG)
        trow.pack(fill="x", pady=2)
        self._theme_var = tk.StringVar(value=THEME)
        ttk.Radiobutton(trow, text="白天", value="light", variable=self._theme_var,
                        command=self._pick_theme).pack(side="left", padx=(4, 10))
        ttk.Radiobutton(trow, text="夜晚", value="dark", variable=self._theme_var,
                        command=self._pick_theme).pack(side="left", padx=(0, 10))
        tk.Label(lft, text="切换后立即生效；夜晚为深色，白天为浅色。",
                 font=(FONT, 9), fg=FG_DIM, bg=BG, justify="left").pack(anchor="w")
        # 字体颜色（文字前景色）
        lff = tk.LabelFrame(frm, text="字体颜色", bg=BG, fg=ACCENT)
        lff.pack(fill="x", pady=(0, 12))
        frow = tk.Frame(lff, bg=BG)
        frow.pack(fill="x", pady=2)
        self._fg_preview = tk.Frame(frow, bg=FG, width=38, height=22,
                                     highlightthickness=1, highlightbackground=PANEL2)
        self._fg_preview.pack(side="left", padx=(2, 4))
        self._fg_hex = tk.StringVar(value=FG)
        fhe = ttk.Entry(frow, textvariable=self._fg_hex, width=10, font=(FONT, 9))
        fhe.pack(side="left", padx=(0, 6))
        fhe.bind("<Return>", lambda e: self._fg_hex_apply())
        fhe.bind("<FocusOut>", lambda e: self._fg_hex_apply())
        tk.Label(frow, text="预设：", font=(FONT, 9), fg=FG_DIM, bg=BG).pack(side="left")
        fg_presets = [("默认白", DEFAULT_FG), ("米白", "#f0e6d2"), ("浅灰", "#c8d0d8"),
                      ("浅蓝", "#a8d8ff"), ("浅绿", "#b8e6b0"), ("粉", "#ffc2d1"),
                      ("黄", "#ffe6a8"), ("深灰", "#9aa4b0")]
        for name, color in fg_presets:
            b = tk.Button(frow, text="", bg=color, relief="flat", width=3, height=1,
                           activebackground=color, command=lambda c=color: self._pick_fg(c))
            b.pack(side="left", padx=2)
            b.tooltip = name
        ttk.Button(frow, text="自定义…", command=self._pick_fg_custom).pack(side="left", padx=(8, 0))
        ttk.Button(frow, text="恢复默认", command=self._reset_fg).pack(side="left", padx=(6, 0))
        tk.Label(lff, text="文字颜色用在正文、标题和列表文字上；选好立即生效。",
                 font=(FONT, 9), fg=FG_DIM, bg=BG, justify="left").pack(anchor="w")
        # 界面配色（强调色）
        lfc = tk.LabelFrame(frm, text="界面配色", bg=BG, fg=ACCENT)
        lfc.pack(fill="x", pady=(0, 12))
        crow = tk.Frame(lfc, bg=BG)
        crow.pack(fill="x", pady=2)
        self._accent_preview = tk.Frame(crow, bg=ACCENT, width=38, height=22,
                                        highlightthickness=1, highlightbackground=PANEL2)
        self._accent_preview.pack(side="left", padx=(2, 4))
        self._accent_hex = tk.StringVar(value=ACCENT)
        he = ttk.Entry(crow, textvariable=self._accent_hex, width=10, font=(FONT, 9))
        he.pack(side="left", padx=(0, 6))
        he.bind("<Return>", lambda e: self._accent_hex_apply())
        he.bind("<FocusOut>", lambda e: self._accent_hex_apply())
        tk.Label(crow, text="预设：", font=(FONT, 9), fg=FG_DIM, bg=BG).pack(side="left")
        presets = [("默认绿", DEFAULT_ACCENT), ("蓝", "#388bfd"), ("紫", "#a371f7"),
                   ("红", "#f85149"), ("橙", "#fb8500"), ("青", "#39c5cf"),
                   ("粉", "#f778ba"), ("黄", "#e3b341")]
        for name, color in presets:
            b = tk.Button(crow, text="", bg=color, relief="flat", width=3, height=1,
                          activebackground=color, command=lambda c=color: self._pick_accent(c))
            b.pack(side="left", padx=2)
            b.tooltip = name
        ttk.Button(crow, text="自定义…", command=self._pick_accent_custom).pack(side="left", padx=(8, 0))
        ttk.Button(crow, text="恢复默认", command=self._reset_accent).pack(side="left", padx=(6, 0))
        tk.Label(lfc, text="强调色用在按钮、选中标签、标题栏 Logo 和进度条上；选好立即生效，无需重启。",
                 font=(FONT, 9), fg=FG_DIM, bg=BG, justify="left").pack(anchor="w")
        # 版本与更新
        lfu = tk.LabelFrame(frm, text="版本与更新", bg=BG, fg=ACCENT)
        lfu.pack(fill="x", pady=(0, 12))
        urow = tk.Frame(lfu, bg=BG)
        urow.pack(fill="x", pady=2)
        tk.Label(urow, text=f"当前版本：{MCL_VERSION} {MCL_STAGE or '正式版'}（构建 {MCL_BUILD}）",
                 font=(FONT, 10), fg=FG, bg=BG).pack(side="left")
        self.update_btn = ttk.Button(urow, text="检查更新", command=self.check_update_now)
        self.update_btn.pack(side="left", padx=(12, 0))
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
        # ===== 高级设置 =====
        adv_head = tk.Frame(self._settings_adv, bg=BG)
        adv_head.pack(fill="x", pady=(0, 12))
        tk.Label(adv_head, text="高级设置", font=(FONT, 12, "bold"), fg=FG, bg=BG).pack(anchor="w")
        tk.Label(adv_head, text="这些开关面向进阶用法，改完立即生效；不确定就先别动。",
                 font=(FONT, 9), fg=FG_DIM, bg=BG).pack(anchor="w", pady=(2, 0))
        # MCP 服务器（供外部 AI / vibe-coding 工具调用搜索、下载等功能）
        lf_mcp = tk.LabelFrame(self._settings_adv, text="MCP 服务器（供外部 AI 工具调用搜索 / 下载）", bg=BG, fg=ACCENT)
        lf_mcp.pack(fill="x", pady=(0, 12))
        self.mcp_var = tk.BooleanVar(value=bool(self.cfg.get("mcpEnabled", False)))
        mrow = tk.Frame(lf_mcp, bg=BG)
        mrow.pack(anchor="w", pady=2)
        ttk.Checkbutton(mrow, text="开启", variable=self.mcp_var,
                        command=self._mcp_toggle).pack(side="left")
        self.mcp_status = tk.Label(mrow, text="", font=(FONT, 9, "bold"), fg=FG_DIM, bg=BG)
        self.mcp_status.pack(side="left", padx=(12, 0))
        mprow = tk.Frame(lf_mcp, bg=BG)
        mprow.pack(anchor="w", pady=2)
        tk.Label(mprow, text="端口:", font=(FONT, 9), fg=FG, bg=BG).pack(side="left")
        self.mcp_port_var = tk.StringVar(value=str(mcp_server.configured_port()))
        ttk.Entry(mprow, textvariable=self.mcp_port_var, width=8, font=(FONT, 9)).pack(side="left", padx=(6, 6))
        self.mcp_url_var = tk.StringVar()
        ttk.Button(mprow, text="复制连接地址", command=self._mcp_copy_url).pack(side="left", padx=(6, 0))
        tk.Label(lf_mcp, text="仅监听 127.0.0.1，不对外网开放；在 Claude Desktop / Cursor 等工具的 MCP 配置里填入下方地址，\n"
                             "即可搜索 / 下载模组、整合包、数据包、资源包、光影，查看本地实例与游戏版本清单。",
                 font=(FONT, 9), fg=FG_DIM, bg=BG, justify="left", wraplength=640).pack(anchor="w", pady=(4, 0))
        self._mcp_autostart()

        # 工具
        lf5 = tk.LabelFrame(frm, text="工具", bg=BG, fg=ACCENT)
        lf5.pack(fill="x")
        ttk.Button(lf5, text="刷新版本清单", command=self.reload_manifest).pack(side="left", padx=6, pady=6)
        ttk.Button(lf5, text="打开游戏目录(.minecraft)", command=self.open_game_dir).pack(side="left", padx=6, pady=6)
        ttk.Button(lf5, text="打开启动器目录(MCL)", command=self.open_mcl_dir).pack(side="left", padx=6, pady=6)
        ttk.Button(lf5, text="保存设置", command=self.save_settings).pack(side="left", padx=6, pady=6)

        # 版权声明（默认收起，点标题展开）
        lf_copy = tk.Frame(frm, bg=BG)
        lf_copy.pack(fill="x", pady=(0, 12))
        copy_head = tk.Frame(lf_copy, bg=PANEL, cursor="hand2")
        copy_head.pack(fill="x")
        copy_arrow = tk.Label(copy_head, text="▶", font=(FONT, 10, "bold"), fg=ACCENT, bg=PANEL)
        copy_arrow.pack(side="left", padx=(8, 6), pady=8)
        copy_title = tk.Label(copy_head, text="版权声明", font=(FONT, 10, "bold"), fg=ACCENT, bg=PANEL)
        copy_title.pack(side="left")
        copy_body = tk.Frame(lf_copy, bg=BG)
        copy_open = {"v": False}

        def toggle_copy(_e=None):
            if copy_open["v"]:
                copy_body.pack_forget()
                copy_arrow.configure(text="▶")
                copy_open["v"] = False
            else:
                copy_body.pack(fill="x", padx=8, pady=(6, 4))
                copy_arrow.configure(text="▼")
                copy_open["v"] = True

        for w in (copy_head, copy_arrow, copy_title):
            w.bind("<Button-1>", toggle_copy)

        copy_lines = [
            f"MCL 启动器 {MCL_VERSION}（构建 {MCL_BUILD}）",
            "本程序为非官方第三方启动器，与 Mojang Studios / Microsoft 无隶属关系；"
            "Minecraft 及其相关素材的版权归 Mojang Studios 与 Microsoft 所有。",
            "本程序以 CC BY-NC 4.0（署名-非商业性使用）许可发布：可自由分享、改编，禁止商用；"
            "使用时请署名 MCL 并注明是否修改。",
            "程序使用 Python 3.9、Tkinter、PyInstaller、Pillow 等开源组件；"
            "模组资源来自 Modrinth / CurseForge，版权归原作者所有。",
            "源码仓库：https://github.com/MCL-001/MCL",
            "用户在游戏内、服务器内的行为及其产生的法律后果，由用户自行承担；"
            "本启动器仅提供本地游戏启动与管理功能，不参与、不控制用户的游戏行为。\n"
            "若用户利用本启动器从事违法违规活动，开发者有权停止提供服务，"
            "并保留依法追究相关责任的权利。",
        ]
        for i, line in enumerate(copy_lines):
            tk.Label(copy_body, text=line, font=(FONT, 9),
                     fg=FG if i == 0 else FG_DIM, bg=BG, justify="left",
                     wraplength=640, anchor="w").pack(anchor="w", pady=2)

        tk.Label(copy_body, text="CC BY-NC 4.0 · Copyright (c) 2026 MCL",
                 font=(FONT, 9, "bold"), fg=FG, bg=BG, anchor="w").pack(anchor="w", pady=(8, 2))
        cc_lines = [
            "允许：分享（复制、再分发）；改编（混改、转换、二次创作）。",
            "条件：署名 — 注明作者 MCL、给出许可链接、标注是否修改；"
            "非商业性使用 — 不得用于商业目的；不得附加额外限制。",
            "本材料按“现状”提供，不作担保；许可未必覆盖你所需的全部权利。",
            "许可全文：https://creativecommons.org/licenses/by-nc/4.0/legalcode.en",
        ]
        for para in cc_lines:
            tk.Label(copy_body, text=para, font=(FONT, 8), fg=FG_DIM, bg=BG,
                     justify="left", wraplength=640, anchor="w").pack(anchor="w", pady=2)

        # 默认停在「普通设置」
        self._settings_switch("normal")

    def _settings_switch(self, which):
        """切换 普通设置 / 高级设置 两栏内容，默认普通设置。"""
        for key, btn in getattr(self, "_settings_tabs", {}).items():
            active = (key == which)
            btn.configure(bg=ACCENT_DARK if active else PANEL2,
                          fg="#ffffff" if active else FG,
                          activebackground=ACCENT_DARK if active else "#2f3641",
                          activeforeground="#ffffff" if active else FG)
        self._settings_mode.set(which)
        self._settings_inner.pack_forget()
        self._settings_adv.pack_forget()
        target = self._settings_adv if which == "advanced" else self._settings_inner
        target.pack(fill="both", expand=True, padx=18, pady=14)
        try:
            self._settings_canvas.yview_moveto(0)
        except Exception:  # noqa: BLE001
            pass

    def _open_curse_key_page(self):
        import webbrowser
        webbrowser.open("https://console.curseforge.com")

    # ---------------- 强调色（自定义配色）
    def _refresh_accent_preview(self):
        try:
            self._accent_preview.configure(bg=ACCENT)
            self._accent_hex.set(ACCENT)
        except Exception:  # noqa: BLE001
            pass

    def _recolor_accent(self, old_light, old_dark, old_fg=None):
        """遍历控件树，把旧强调色/深色按钮色/旧字体色替换成新色；ttk 控件走 _style() 刷新。"""
        def walk(w):
            for child in w.winfo_children():
                try:
                    for opt in ("fg", "foreground", "bg", "background",
                                "activebackground", "activeforeground"):
                        try:
                            val = str(child.cget(opt))
                        except tk.TclError:
                            continue
                        if not val:
                            continue
                        if val.lower() == old_light.lower():
                            child.configure(**{opt: ACCENT})
                        elif val.lower() == old_dark.lower():
                            child.configure(**{opt: ACCENT_DARK})
                        elif old_fg and val.lower() == old_fg.lower():
                            child.configure(**{opt: FG})
                except Exception:  # noqa: BLE001
                    pass
                walk(child)
        walk(self.root)
        self._style()

    def _pick_accent(self, color):
        if not _is_hex_color(color):
            return
        old_light, old_dark = ACCENT, ACCENT_DARK
        self.cfg.set("accentColor", color)
        self.cfg.save()
        _apply_accent(color)
        self._recolor_accent(old_light, old_dark)
        self._refresh_accent_preview()

    def _pick_accent_custom(self):
        try:
            _rgb, hex_color = colorchooser.askcolor(color=ACCENT, parent=self.tab_settings,
                                                    title="选择强调色")
        except Exception:  # noqa: BLE001
            return
        if hex_color:
            self._pick_accent(hex_color)

    def _reset_accent(self):
        old_light, old_dark = ACCENT, ACCENT_DARK
        self.cfg.set("accentColor", "")
        self.cfg.save()
        _apply_accent(DEFAULT_ACCENT)
        self._recolor_accent(old_light, old_dark)
        self._refresh_accent_preview()

    def _accent_hex_apply(self):
        v = (self._accent_hex.get() or "").strip()
        if _is_hex_color(v):
            self._pick_accent(v)
        else:
            self._refresh_accent_preview()

    # ---------------- 外观主题（白天 / 夜晚）
    def _recolor_theme(self, old_pal, new_pal):
        """遍历控件树，把旧主题调色板颜色替换成新主题颜色；ttk 控件走 _style() 刷新。"""
        keys = ("BG", "PANEL", "PANEL2", "FG", "FG_DIM")

        def walk(w):
            for child in w.winfo_children():
                try:
                    for opt in ("fg", "foreground", "bg", "background",
                                "activebackground", "activeforeground"):
                        try:
                            val = str(child.cget(opt))
                        except tk.TclError:
                            continue
                        if not val:
                            continue
                        low = val.lower()
                        for k in keys:
                            if low == old_pal[k].lower():
                                child.configure(**{opt: new_pal[k]})
                                break
                except Exception:  # noqa: BLE001
                    pass
                walk(child)
        walk(self.root)
        self._style()

    def _pick_theme(self):
        name = self._theme_var.get()
        if name not in THEME_PALETTES:
            return
        old_pal = {"BG": BG, "PANEL": PANEL, "PANEL2": PANEL2, "FG": FG, "FG_DIM": FG_DIM}
        self.cfg.set("theme", name)
        self.cfg.save()
        _apply_theme(name)
        if _is_hex_color(self.cfg.get("fgColor", "")):
            _apply_fg(self.cfg.get("fgColor"))
        new_pal = {"BG": BG, "PANEL": PANEL, "PANEL2": PANEL2, "FG": FG, "FG_DIM": FG_DIM}
        self._recolor_theme(old_pal, new_pal)

    # ---------------- 字体颜色（文字前景色）
    def _refresh_fg_preview(self):
        try:
            self._fg_preview.configure(bg=FG)
            self._fg_hex.set(FG)
        except Exception:  # noqa: BLE001
            pass

    def _pick_fg(self, color):
        if not _is_hex_color(color):
            return
        old_fg = FG
        self.cfg.set("fgColor", color)
        self.cfg.save()
        _apply_fg(color)
        self._recolor_accent(ACCENT, ACCENT_DARK, old_fg)
        self._refresh_fg_preview()

    def _pick_fg_custom(self):
        try:
            _rgb, hex_color = colorchooser.askcolor(color=FG, parent=self.tab_settings,
                                                    title="选择文字颜色")
        except Exception:  # noqa: BLE001
            return
        if hex_color:
            self._pick_fg(hex_color)

    def _reset_fg(self):
        old_fg = FG
        self.cfg.set("fgColor", "")
        self.cfg.save()
        _apply_fg(DEFAULT_FG)
        self._recolor_accent(ACCENT, ACCENT_DARK, old_fg)
        self._refresh_fg_preview()

    def _fg_hex_apply(self):
        v = (self._fg_hex.get() or "").strip()
        if _is_hex_color(v):
            self._pick_fg(v)
        else:
            self._refresh_fg_preview()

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
            blurb = mf.APRIL_BLURB.get(vid, "") if key == "april" else ""
            tree.insert("", "end", values=(vid, VTYPE_CN.get(t, t), v.get("releaseTime", "")[:10],
                                           f"约JDK{install.guess_java(vid)}", state, blurb))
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
        self._content_top(key)      # 一按搜索就先回到顶上，不用等结果回来
        ctx = {"ptype": key, "name": name, "gamever": gamever, "gvs": gvs, "ctype": ctype,
               "source": source, "loaders": loaders, "categories": categories,
               "cf_off": 0, "mr_off": 0, "done": False}
        # 中文关键词：本地「英文→中文」表反查英文原名，否则中文搜不到（列表里明明有）
        aliases = []
        if any("\u4e00" <= ch <= "\u9fff" for ch in name):
            try:
                aliases = [a for a in content.zh_reverse_query(name, limit=3) if a and a != name]
            except Exception:  # noqa: BLE001
                aliases = []
        ctx["aliases"] = aliases
        self.search_ctx[key] = ctx
        self.content_loading[key] = False
        # 新版本号：此前在途的异步批次回来时直接丢弃，避免旧搜索结果混入新列表
        self.search_seq[key] = self.search_seq.get(key, 0) + 1
        seq = self.search_seq[key]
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
        poll_queue(self.root, q, lambda res: self._search_ready(key, ctx, res, seq), self._content_err)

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

        n_cf, n_mr = len(cf_hits), len(mr_hits)
        # 中文关键词反查到的英文原名：首屏再补搜一次，命中的结果并进来（翻页偏移只按原名算）
        aliases = ctx.get("aliases") or []
        if aliases and cf_off == 0 and mr_off == 0 and not name.isascii():
            for alias in aliases:
                lim = min(limit, 6)
                if source in ("全部", "CurseForge"):
                    try:
                        cf_hits = list(cf_hits) + list(content.curse_search(key_, alias, ptype, gver,
                                                                           limit=lim, offset=0))
                    except Exception:  # noqa: BLE001
                        pass
                if source in ("全部", "Modrinth"):
                    try:
                        mr_hits = list(mr_hits) + list(content.modrinth_search(
                            alias, ptype, game_versions=ctx["gvs"], loaders=ctx["loaders"],
                            categories=ctx["categories"], limit=lim, offset=0))
                    except Exception:  # noqa: BLE001
                        pass
        hits = list(cf_hits) + list(mr_hits)
        seen = set()
        deduped = []
        for h in hits:
            k = (h.get("source"), h.get("project_id") or h.get("title"))
            if k in seen:
                continue
            seen.add(k)
            deduped.append(h)
        hits = deduped
        hits.sort(key=lambda h: -(h.get("downloads") or 0))  # PCL 风格：两平台按下载量混排
        cf_off += n_cf
        mr_off += n_mr
        if source == "全部":
            done = (n_cf < limit or err_cf is not None) and n_mr < limit
        else:
            done = (n_cf + n_mr) < limit
        return {"hits": hits, "cf_off": cf_off, "mr_off": mr_off, "done": done, "err_cf": err_cf}

    def _cache_key(self, key, ctx):
        return (key, ctx["source"], ctx["name"], ctx["gamever"], ctx["ctype"])

    def _cache_put(self, key, ctx):
        self.content_cache[self._cache_key(key, ctx)] = (
            time.time(),
            {"cf_off": ctx["cf_off"], "mr_off": ctx["mr_off"], "done": ctx["done"]},
            list(self.results.get(key, []))
        )

    def _search_ready(self, key, ctx, res, seq):
        if self.search_seq.get(key) != seq:
            return  # 已有更新的搜索，丢弃这份过期结果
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
        seq = self.search_seq.get(key, 0)
        self.content_loading[key] = True
        if not quiet:
            self.set_status("正在加载下一页…（CurseForge 走 PCL 同款镜像，单页约数秒）")
            self._render_content_cards(key)
        q = run_async(lambda: self._fetch_batch(ctx, ctx["cf_off"], ctx["mr_off"], self.ui_per))
        poll_queue(self.root, q,
                   lambda res: self._more_ready(key, ctx, res, seq),
                   lambda e: self._more_err(key, e))

    def _more_ready(self, key, ctx, res, seq):
        self.content_loading[key] = False
        if self.search_seq.get(key) != seq:
            return  # 已有更新的搜索，丢弃这份过期增量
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
        self._content_top(key)       # 换了搜索结果就回到最顶上
        self._kick_translate(key, hits)
        if not quiet:
            self.set_status(f"找到 {len(hits)} 条结果（翻到页尾自动加载更多）")

    def _content_top(self, key):
        """把这一页的列表滚回最顶上（搜索换了结果时用，不用自己一路往上拖）。"""
        cv = (self.content_canvas or {}).get(key)
        if cv is None:
            return
        try:
            cv.update_idletasks()
            cv.yview_moveto(0)
        except Exception:  # noqa: BLE001
            pass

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

    # ---------------- 卡片就地展开（PCL2 风格：前置资源 + 版本列表）
    def _bind_card_toggle(self, widget, key, hit):
        """点卡片任意位置展开/收起，按钮、输入框不接管。"""
        try:
            if isinstance(widget, (tk.Button, ttk.Button, ttk.Combobox, tk.Entry, tk.Text)):
                return
            widget.configure(cursor="hand2")
            widget.bind("<Button-1>", lambda e, hh=hit: self._toggle_card(key, hh))
        except Exception:  # noqa: BLE001
            pass
        for ch in widget.winfo_children():
            self._bind_card_toggle(ch, key, hit)

    def _toggle_card(self, key, hit):
        pid = str(hit.get("project_id") or hit.get("title") or "")
        ck = (key, pid)
        body = self._card_bodies.get(ck)
        if body is None:
            return
        try:
            alive = bool(body.winfo_exists())
        except Exception:  # noqa: BLE001
            alive = False
        if ck in self.expanded:
            self.expanded.discard(ck)
            try:
                body.pack_forget()
            except Exception:  # noqa: BLE001
                pass
            return
        if not hit.get("project_id"):
            return
        self.expanded.add(ck)
        if alive:
            body.pack(fill="x")
            self._render_expand_body(key, hit, body)

    def _render_expand_body(self, key, hit, body):
        """展开体：有缓存直接画，没有就先画「加载中」再后台拉版本/前置。"""
        pid = str(hit.get("project_id") or "")
        ck = (key, pid)
        cached = self.expand_data.get(ck)
        if cached:
            self._fill_expand_body(key, hit, body, cached)
            return
        for w in body.winfo_children():
            w.destroy()
        tk.Label(body, text="正在加载前置资源与版本列表…", font=(FONT, 9), fg=FG_DIM,
                 bg=PANEL, anchor="w").pack(fill="x", padx=64, pady=(2, 8))
        src = "curseforge" if hit.get("source") == "curseforge" else "modrinth"
        api_key = self.cfg.get("curseforgeKey", "")

        def work():
            out = {"deps": [], "versions": []}
            if src == "curseforge":
                out["versions"] = content.curseforge_project_versions(api_key, pid, limit=120)
                # CF 也有前置：文件里 relationType=3 的必装依赖，之前这里一直当空，表现为"有前置却不显示"
                try:
                    out["deps"] = content.curseforge_project_dependencies(api_key, pid)
                except Exception:  # noqa: BLE001
                    out["deps"] = []
            else:
                try:
                    out["deps"] = content.modrinth_project_dependencies(pid)
                except Exception:  # noqa: BLE001
                    out["deps"] = []
                out["versions"] = content.modrinth_project_versions(pid)
            return out

        def done(data):
            if not data:
                return
            self.expand_data[ck] = data
            try:
                if not body.winfo_exists():
                    return
            except Exception:  # noqa: BLE001
                return
            self._fill_expand_body(key, hit, body, data)

        def failed(e):
            try:
                if not body.winfo_exists():
                    return
            except Exception:  # noqa: BLE001
                return
            for w in body.winfo_children():
                w.destroy()
            tk.Label(body, text=f"加载失败：{e}", font=(FONT, 9), fg=ERR, bg=PANEL,
                     anchor="w").pack(fill="x", padx=64, pady=(2, 8))

        q = run_async(work)
        poll_queue(self.root, q, done, failed)

    @staticmethod
    def _channel_badge(ch):
        """R/B/A 通道方块：release 绿、beta 黄、alpha 红。"""
        c = (ch or "release").lower()
        if c == "alpha":
            return "A", "#f85149"
        if c == "beta":
            return "B", "#d29922"
        return "R", "#2ea043"

    def _fill_expand_body(self, key, hit, body, data):
        for w in body.winfo_children():
            w.destroy()
        tk.Frame(body, bg=PANEL2, height=1).pack(fill="x", padx=60, pady=(4, 6))
        deps = data.get("deps") or []
        versions = data.get("versions") or []
        pad = 64
        # ① 前置资源
        tk.Label(body, text="前置资源", font=(FONT, 9, "bold"), fg=ACCENT,
                 bg=PANEL, anchor="w").pack(fill="x", padx=pad)
        if deps:
            for d in deps:
                r = tk.Frame(body, bg=PANEL)
                r.pack(fill="x", padx=pad, pady=1)
                tk.Label(r, text=d.get("title") or d.get("project_id", ""), font=(FONT, 9),
                         fg=FG, bg=PANEL, anchor="w").pack(side="left")
                ld = " / ".join(content.LOADER_LABELS.get(l, l) for l in (d.get("loaders") or []))
                if ld:
                    tk.Label(r, text=ld, font=(FONT, 8), fg=FG_DIM, bg=PANEL).pack(side="left", padx=(8, 0))
                ttk.Button(r, text="下载", width=6,
                           command=lambda dd=d: self._download_dep(key, dd)).pack(side="right")
        else:
            tk.Label(body, text="无必装前置（只装本体即可）", font=(FONT, 9), fg=FG_DIM,
                     bg=PANEL, anchor="w").pack(fill="x", padx=pad, pady=(0, 4))
        # ② 版本列表（该项目的全部版本，最新的在前）
        tk.Label(body, text=f"版本列表（{len(versions)} 个）", font=(FONT, 9, "bold"), fg=ACCENT,
                 bg=PANEL, anchor="w").pack(fill="x", padx=pad, pady=(8, 2))
        if not versions:
            tk.Label(body, text="没有查到版本文件", font=(FONT, 9), fg=FG_DIM,
                     bg=PANEL, anchor="w").pack(fill="x", padx=pad)
        show = versions if (key, str(hit.get("project_id") or "")) in self.expand_all else versions[:40]
        gamever = self._filter_values(key)("gamever")
        _dest_cache = {}
        for v in show:
            row = tk.Frame(body, bg=PANEL)
            row.pack(fill="x", padx=pad, pady=1)
            bd = badge_widget(row, v.get("channel"), PANEL)
            bd.pack(side="left", padx=(0, 6))
            vn = v.get("version_number") or v.get("filename", "")
            tk.Label(row, text=vn, font=(FONT, 9), fg=FG, bg=PANEL, anchor="w",
                     width=30).pack(side="left")
            gvs = [str(g) for g in (v.get("game_versions") or [])]
            gtxt = ", ".join(gvs[:4]) + ("…" if len(gvs) > 4 else "")
            tk.Label(row, text=gtxt, font=(FONT, 8), fg=FG_DIM, bg=PANEL,
                     anchor="w").pack(side="left", padx=(0, 8))
            ld = " / ".join(content.LOADER_LABELS.get(l, l) for l in (v.get("loaders") or []))
            if ld:
                tk.Label(row, text=ld, font=(FONT, 8), fg=FG_DIM, bg=PANEL).pack(side="left", padx=(0, 8))
            # 落点目录里已经有同名文件：这一版不给下，按钮置灰并说明原因
            lk_key = tuple(v.get("loaders") or [])
            if lk_key not in _dest_cache:
                try:
                    _dest_cache[lk_key] = self._content_dest_dir(key, gamever, v.get("loaders") or None)
                except Exception:  # noqa: BLE001
                    _dest_cache[lk_key] = ""
            dup = self._dup_target(_dest_cache[lk_key], v.get("filename", ""))
            if not _dest_cache[lk_key] and key == "mod":
                # 这个游戏版本下没有加载器，.jar 装进去也跑不起来，按钮置灰并说明
                ttk.Button(row, text="下载", width=6, state="disabled").pack(side="right")
                tk.Label(row, text="需先装模组加载器", font=(FONT, 8), fg=FG_DIM,
                         bg=PANEL).pack(side="right", padx=(0, 8))
            elif dup is not None:
                ttk.Button(row, text="下载", width=6, state="disabled").pack(side="right")
                tk.Label(row, text="已有重名的文件无法下载", font=(FONT, 8), fg=FG_DIM,
                         bg=PANEL).pack(side="right", padx=(0, 8))
            else:
                ttk.Button(row, text="下载", width=6,
                           command=lambda vv=v: self._download_expand_version(key, hit, vv)).pack(side="right")
            tk.Label(row, text=v.get("date", ""), font=(FONT, 8), fg=FG_DIM,
                     bg=PANEL).pack(side="right", padx=(0, 8))
        if len(versions) > len(show):
            more = tk.Frame(body, bg=PANEL)
            more.pack(fill="x", padx=pad)
            ttk.Button(more, text=f"显示全部 {len(versions)} 个版本",
                       command=lambda: self._show_all_versions(key, hit, body)).pack(side="left", pady=(2, 0))

    def _show_all_versions(self, key, hit, body):
        ck = (key, str(hit.get("project_id") or ""))
        self.expand_all.add(ck)
        data = self.expand_data.get(ck)
        if data:
            self._fill_expand_body(key, hit, body, data)

    def _download_expand_version(self, key, hit, ver):
        """展开体里点某个具体版本的「下载」：直接落该版本文件。"""
        gamever = self._filter_values(key)("gamever")
        ctype = self._filter_values(key)("ctype")
        lk = next((o for o, lab in content.LOADER_LABELS.items() if lab == ctype), None) if ctype != "全部" else None
        loaders = [lk] if lk else (ver.get("loaders") or None)
        dest_dir = self._content_dest_dir(key, gamever, loaders)
        name = (hit.get("title_zh") or hit.get("title") or "内容").strip()
        vn = ver.get("version_number") or ""
        self._download_to(f"{name} {vn}".strip(), dest_dir, ver.get("url", ""),
                          ver.get("filename", "download.jar"), ver.get("sha1"), gamever=gamever)

    def _download_dep(self, key, dep):
        """展开体里点前置的「下载」：按当前筛选拉该前置的匹配版本。"""
        gamever = self._filter_values(key)("gamever")
        gvs = None if gamever == "全部" else [gamever]
        dest_dir = self._content_dest_dir(key, gamever, None)
        title = dep.get("title") or dep.get("project_id", "")
        hit = {"project_id": dep.get("project_id"), "title": title,
               "source": dep.get("source") or "modrinth"}
        self._download_hit(key, hit, title, dest_dir, None, gamever)

    def _render_content_cards(self, key):
        inner = self.content_inner.get(key)
        if inner is None:
            return
        for w in inner.winfo_children():
            w.destroy()
        self._card_bodies = {}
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
                # PCL2 式一行头：加载器 + 版本（最多两个加载器；超过两个只写版本；分段用「, 另一段」）
                raw_vers = [str(v) for v in (h.get("versions") or []) if str(v).strip()]
                mc_min, mc_max = self._mc_gv_bounds()
                head_txt = meta_head(h.get("loaders") or [], raw_vers, mc_min, mc_max, self._gv_index())
                if not head_txt:
                    pt = h.get("project_type", "")
                    head_txt = (TYPE_CN.get(pt, pt) if pt else "") or " ".join(loaders_shown)
                if head_txt:
                    tk.Label(card, text=head_txt, font=(FONT, 9), fg=ACCENT, bg=PANEL,
                             anchor="w").pack(fill="x", padx=64)
                desc = (h.get("description") or "").strip()
                if desc:
                    tk.Label(card, text=desc, font=(FONT, 9), fg=FG_DIM, bg=PANEL,
                             anchor="w", justify="left", wraplength=560).pack(fill="x", padx=64)
                row3 = tk.Frame(card, bg=PANEL)
                row3.pack(fill="x", padx=64, pady=(2, 8))
                srcs = h.get("sources") or [h.get("source")]
                src_label = " + ".join("CurseForge" if s == "curseforge" else "Modrinth"
                                       for s in srcs if s)
                info = f"↓{human_num(h.get('downloads', 0))}  ↑{human_time(h.get('date', ''))}   {src_label}"
                tk.Label(row3, text=info, font=(FONT, 9), fg=FG_DIM, bg=PANEL).pack(side="right")
                # 点击整张卡片就地展开/收起（PCL2 风格）：先绑头部，展开体后建，避免绑到展开体内部控件
                if h.get("project_id"):
                    card.configure(cursor="hand2")
                    self._bind_card_click(card, key, h)
                else:
                    card.configure(cursor="hand2")
                    self._bind_card_click(card, key, h, msg="该条目暂无详情数据，无法安装")
                body = tk.Frame(card, bg=PANEL)
                ck = (key, str(h.get("project_id") or h.get("title") or ""))
                self._card_bodies[ck] = body
                if ck in self.expanded and h.get("project_id"):
                    body.pack(fill="x")
                    self._render_expand_body(key, h, body)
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
        # 关键：下载中的图标也要把 label 记下来。卡片重绘会新建 label，
        # 老代码直接 return，新 label 就永远等不到回调，图标整片空白。
        self.icon_waiters.setdefault(url, []).append((label, fallback))
        if url in self.icon_loading:
            return
        self.icon_loading.add(url)

        def work():
            raw = None
            for attempt in range(3):        # 网络抖一下就永久空白太亏，重试两次
                try:
                    raw = net.get_bytes(url, timeout=15,
                                        headers={"User-Agent": "MCL/1.0 (MinecraftLauncher; +contact)"})
                    if raw:
                        break
                except Exception:  # noqa: BLE001
                    raw = None
                time.sleep(0.4 * (attempt + 1))
            if raw:
                self.icon_cache[url] = raw
            self.icon_loading.discard(url)

            def apply():
                items = self.icon_waiters.pop(url, [])
                for lb, fb in items:
                    self._icon_ready(lb, raw, fb)

            try:
                self.root.after(0, apply)
            except Exception:  # noqa: BLE001
                apply()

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

    # 能跑 .jar 模组的加载器
    _LOADER_KEYS = ("fabric", "forge", "neoforge", "quilt", "optifine", "liteloader", "neofabric")

    @staticmethod
    def _instance_gamever(d):
        """从版本 json 里推游戏版本号：inheritsFrom 优先（可能写成 1.20.1-Forge_47.4.28），
        其次 json 的 id。推不出返回空串。"""
        try:
            data = json.loads((d / f"{d.name}.json").read_text(encoding="utf-8", errors="ignore"))
        except Exception:  # noqa: BLE001
            return ""
        for k in ("inheritsFrom", "id"):
            v = str(data.get(k) or "").strip()
            if not v:
                continue
            p = content.parse_loader_vid(v) or content.parse_loader_vid(v.replace(" ", "_"))
            if p and p[0]:
                return p[0]
            m = re.match(r"^(\d+\.\d+(?:\.\d+)?)", v)
            if m:
                return m.group(1)
        return ""

    def _version_is_loader(self, d):
        """这个 versions 目录是不是带模组加载器的实例。
        名字规范（1.21.8-Forge_58.0.0）直接认；整合包那种自定义名字再看版本 json：
        inheritsFrom 指向加载器版本、或者 libraries 里有 forge / fabric / neoforge。"""
        p = content.parse_loader_vid(d.name) or content.parse_loader_vid(d.name.replace(" ", "_"))
        if p and p[1] in self._LOADER_KEYS:
            return True
        try:
            data = json.loads((d / f"{d.name}.json").read_text(encoding="utf-8", errors="ignore"))
        except Exception:  # noqa: BLE001
            return False
        inh = str(data.get("inheritsFrom") or "").strip()
        if inh:
            q = content.parse_loader_vid(inh) or content.parse_loader_vid(inh.replace(" ", "_"))
            if q and q[1] in self._LOADER_KEYS:
                return True
        blob = json.dumps(data, ensure_ascii=False).lower()
        for mark in ("net.minecraftforge", "fabric-loader", "net.fabricmc",
                     "net.neoforged", '"optifine"', "liteloader"):
            if mark in blob:
                return True
        return False

    def _has_loader_version(self, gamever, loader_key=None):
        """这个游戏版本下有没有能跑模组的实例（可指定加载器）。
        模组是 .jar，只有加载器会读；原版版本即使有 mods 文件夹也不生效。"""
        base = paths.versions_dir()
        if not base.is_dir():
            return False
        try:
            dirs = [d for d in base.iterdir() if d.is_dir()]
        except OSError:
            return False
        for d in dirs:
            p = content.parse_loader_vid(d.name) or content.parse_loader_vid(d.name.replace(" ", "_"))
            if p:
                if p[0] != gamever or p[1] not in self._LOADER_KEYS:
                    continue
                if loader_key and p[1] != loader_key:
                    continue
                return True
            # 名字不规范的整合包实例：靠 json 里的加载器库 + 推出来的游戏版本判断
            if loader_key:
                continue
            if self._version_is_loader(d) and self._instance_gamever(d) == gamever:
                return True
        return False

    def _content_dest_dir(self, key, gamever, loaders=None):
        """下载落点：模组进「当前游戏版本+加载器」目录，资源包/数据包/光影进当前游戏版本目录；
        筛选是「全部」时按启动页当前版本走，绝不随手丢到共享 .minecraft 里。

        模组返回 None 表示这个游戏版本下没有加载器实例：调用方要提示先装加载器，
        不能把 .jar 塞进原版目录（原版不读 mods，装了也不生效）。"""
        isolate = self.cfg.get("versionIsolation", True)
        gv = gamever if gamever != "全部" else self._current_gamever()
        if key == "mod":
            lk = (loaders or [None])[0]
            if not gv or not self._has_loader_version(gv, lk):
                return None
            if not isolate:
                return content.install_dir_for(key, isolate=False)
            return content.install_dir_for(key, version=self._resolve_mod_version_dir(gv, lk), isolate=True)
        if not isolate:
            return content.install_dir_for(key, isolate=False)
        if not gv:
            return content.install_dir_for(key, isolate=False)
        return content.install_dir_for(key, version=gv, isolate=True)

    def _need_loader_dialog(self, gamever):
        """点下载模组但这个版本没有加载器：说清原因，并直接带去安装加载器页。"""
        gv = str(gamever or self._current_gamever() or "").strip() or "这个版本"
        self.set_status(f"{gv} 下没有模组加载器，.jar 模组装进去不会生效")
        if messagebox.askyesno(
                "需要模组加载器",
                f"「{gv}」下面没有装模组加载器（Forge / NeoForge / Fabric）。\n\n"
                "模组都是 .jar 文件，只能由模组加载器读取；原版游戏根本不会加载 mods 文件夹，"
                "下载进去也不会生效。\n\n"
                "要现在去「安装加载器」页给这个版本装一个吗？",
                parent=self._visible_parent()):
            try:
                self.ver_var.set(str(gamever or self._current_gamever()))
                self._name_edited = False
                self._sync_ver_name()
            except Exception:  # noqa: BLE001
                pass
            self.show_page("loader")
            self._loader_query()

    @staticmethod
    def _dup_target(dest_dir, filename):
        """查重：目标目录里已有同名文件就返回它的路径，否则 None。
        版本行命中后显示「已有重名的文件无法下载」并把下载按钮变灰禁用；
        Windows 文件名不分大小写，这里统一按小写比对。"""
        if not dest_dir:
            return None
        try:
            fn = net.sanitize_filename(filename or "").strip()
        except Exception:  # noqa: BLE001
            fn = str(filename or "").strip()
        if not fn:
            return None
        try:
            d = Path(dest_dir)
            if not d.is_dir():
                return None
            low = fn.lower()
            with os.scandir(d) as it:
                for e in it:
                    if e.is_file() and e.name.lower() == low:
                        return Path(e.path)
        except OSError:
            return None
        return None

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
                          note="下载完成后会自动打开该文件夹。", gamever=gamever)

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

    def _gv_index(self):
        """MC 正式版在清单里的顺序号（越新越大），用来判断两个版本是不是挨着的"""
        cached = getattr(self, "_gv_idx_cache", None)
        if cached is not None:
            return cached
        idx = {}
        try:
            rel = [v.get("id", "") for v in mf.list_versions(self.manifest)
                   if v.get("type") == "release" and v.get("id")]
            n = len(rel)
            for i, vid in enumerate(rel):
                idx.setdefault(vid, n - i)
        except Exception:  # noqa: BLE001
            idx = {}
        self._gv_idx_cache = idx
        return idx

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
                                  fname, None, hit.get("size") or hit.get("file_size"),
                                  gamever=gamever)
                return
            key_ = self.cfg.get("curseforgeKey", "")
            self.set_status(f"正在获取 {label} 的下载信息…")

            def on_file(info):
                self._download_to(label, dest_dir, info["url"],
                                  info.get("filename", "download.jar"), info.get("sha1"),
                                  info.get("size"), gamever=gamever)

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
                          vinfo.get("size"), gamever=gamever)

    def _download_to(self, name, dest_dir, url, filename, sha1=None, size=None, note="", gamever=""):
        """统一出口：先弹 Windows「保存」对话框（目录/文件名已预填），玩家点「保存」才下载。
        下载交给右下角下载中心，后台进行、不挡主界面，完成后左下角弹通知。
        dest_dir 为空说明目标版本没模组加载器（见 _content_dest_dir），直接引导去装加载器。"""
        if not dest_dir:
            self._need_loader_dialog(gamever)
            self._dl_release()
            return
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
        out = Path(chosen)
        target_dir = str(out.parent)
        # 选的就是启动器算好的那个文件且已存在 → 不必重下；选到别的位置则照常写入
        skip_if_exists = str(out.resolve()).lower() == str(default.resolve()).lower()
        if out.exists() and (skip_if_exists or out.stat().st_size > 0):
            # 同名文件一律不覆盖：明确告诉玩家无法下载，避免冲掉已有模组
            self.set_status(f"已有重名的文件无法下载: {out}")
            messagebox.showwarning(
                "已有重名的文件无法下载",
                f"{name}\n\n目标目录里已经有同名文件：\n{out}\n\n"
                "要重新下载，请先把那个文件删掉或改名。",
                parent=self._visible_parent())
            self._dl_release()
            return
        self.set_status(f"正在下载 {name} → {target_dir}")
        self.dlcenter.start(name, url, out, sha1=sha1, size=size, note=target_dir)
        self._dl_release()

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
        # 同名版本已经装过就不许再下：重名会覆盖/冲突，玩家自己分不清哪个是新的
        try:
            if (paths.versions_dir() / vid).is_dir():
                self.set_status(f"已存在同名版本 {vid}，不重复下载")
                messagebox.showwarning(
                    "已有同名版本",
                    f"本地已经有版本「{vid}」，不能重复下载。\n\n"
                    "要重装请先在版本选择窗口里删除它，或者换个版本。",
                    parent=self._visible_parent())
                return
        except Exception:  # noqa: BLE001
            pass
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
        # 游戏版本下载也挂进下载中心：右下角进度球同步显示整体进度，
        # 进度由 install.ensure_version 的回调推进（任务是步骤/条目计数，不是单文件字节）
        vt = self.dlcenter.start_meta(f"版本 {vid}", note="游戏版本下载")

        def vp(m, d=None, tt=None):
            pd.set_text(m)
            if d is not None:
                pd.set(d, tt or 0)
            self.dlcenter.update_meta(vt, d or 0, tt or 0, m)

        def v_done(_):
            self.dlcenter.finish_meta(vt, "done")
            self._download_done(pd, f"版本 {vid} 下载完成", goto_loader, vid, silent=True)

        def v_err(e):
            self.dlcenter.finish_meta(vt, "error", e)
            self._download_err(pd, f"下载 {vid} 失败", e)

        q = run_async(lambda: install.ensure_version(vj, vp),
                      on_done=v_done, on_error=v_err)
        poll_queue(self.root, q, v_done, v_err)

    def _open_folder(self, path):
        """打开文件夹并在资源管理器里选中刚下载的文件"""
        return oscompat.reveal(path)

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
        if getattr(e, "pack_corrupted", False):
            # 整合包读不出来（下载不完整 / 文件损坏 / 格式认不出）统一一句话
            msg = content.PACK_CORRUPTED_MSG
            self.set_status(msg)
            messagebox.showerror("整合包已损坏", msg, parent=self._visible_parent())
            self._dl_release()
            return
        self.set_status(f"{title}: {e}")
        messagebox.showerror(title, str(e), parent=self._visible_parent())
        self._dl_release()

    def _download_cancelled(self, pd, name, path, had_file=False):
        """玩家点了「停止下载」：停掉下载线程，把没下完的半截文件删掉。
        原本就存在的同名文件不动（那种情况是续传/跳过，删了等于毁玩家文件）。"""
        try:
            pd.close()
        except Exception:  # noqa: BLE001
            pass
        p = Path(path)
        if not had_file:
            victims = [p, Path(str(p) + ".part")]
            try:
                victims += list(p.parent.glob(p.name + ".shard*"))
                victims += list(p.parent.glob(p.name + ".part.shard*"))
            except OSError:
                pass
            for f in victims:
                try:
                    if f.is_file():
                        f.unlink()
                except OSError:
                    pass
        self.set_status(f"已停止下载 {name}")
        messagebox.showinfo("已停止下载",
                            f"已停止下载「{name}」，没下完的文件已删除。",
                            parent=self._visible_parent())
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
            if p[1] not in ("fabric", "forge", "neoforge", "quilt", "optifine",
                            "liteloader", "neofabric"):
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
                    if not sane:
                        # 本地只剩「自报版本号坏掉」的构建（如 1.12.2 的 14.23.5.2856 自报
                        # 14.23.5.0），拿它垫底必然让 CTM/JEI 这类要求 forge>=2807 的模组
                        # 直接拒绝加载，宁可返回空让上层提示补装正确构建
                        return ""
                    pool = sane or fcands
                    # 优先干净的本体加载器版本，别继承另一个整合包的版本目录
                    free = [n for n in pool if not self._is_modpack_version(n)]
                    pool = free or pool
                    return sorted(pool, key=lambda n: (len(n), n))[0]
            if loader and loader != "forge":
                want = str(deps.get("fabric-loader") or deps.get("quilt-loader") or "").strip()
                def usable(n):
                    v = install.load_local_json(n)
                    return bool(v and (v.get("libraries") or v.get("inheritsFrom"))
                                and (v.get("mainClass") or v.get("inheritsFrom")))
                hit = [n for n in cands if loader in n.lower() and usable(n)]
                if want and hit:
                    exact = [n for n in hit if want in n]
                    if exact:  # 加载器版本要对得上（0.20.1 的包别继承到 0.19.5 去）
                        return sorted(exact, key=len)[0]
                if hit:
                    return sorted(hit, key=len)[0]
                # 没有任何可用的加载器版本：返回空，让上层提示先装加载器，
                # 不要写一个指向空目录的指针版（启动时只会 404
                return ""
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
        pd = ProgressDialog(self._visible_parent(), f"安装整合包 {name}", "正在下载整合包…",
                            cancel_text="停止下载", keep_on_cancel=True)
        busy.add(key)

        def work():
            cache = paths.mcl_dir() / "cache" / "packs"
            cache.mkdir(parents=True, exist_ok=True)
            vinfo = fileinfo or content.modrinth_pick_version(hit["project_id"], loaders=loaders)
            pack_file = cache / net.sanitize_filename(vinfo["filename"])
            net.download(vinfo["url"], pack_file, sha1=vinfo.get("sha1"),
                         progress=lambda d, t: (pd.set_text(f"下载整合包 {d // 1048576}MB"), pd.set(d, t)),
                         cancel=pd.is_cancelled)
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
            if isinstance(e, net.DownloadCancelled):
                try:
                    pd.close()
                except Exception:  # noqa: BLE001
                    pass
                self.set_status(f"已停止下载整合包 {name}")
                messagebox.showinfo("已停止下载",
                                    f"已停止下载整合包「{name}」，没下完的文件已删除。",
                                    parent=self._visible_parent())
                self._dl_release()
                return
            self._download_err(pd, f"安装 {name} 失败", e)

        q = run_async(work, on_done=done, on_error=fail)
        poll_queue(self.root, q, done, fail)

    def install_modpack_file(self):
        path = filedialog.askopenfilename(
            parent=self._visible_parent(), title="选择整合包文件",
            filetypes=[("整合包", "*.mrpack *.zip *.rar *.7z *.zip.001"), ("Modrinth 整合包", "*.mrpack"),
                       ("压缩包", "*.zip *.rar *.7z"), ("所有文件", "*.*")])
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

    def _repair_modpack_base(self, vid):
        """整合包指针版的底层版本丢了（典型的 json 指向一个空目录）时，
        在本机已装版本里挑一个同 MC 版本、同加载器、加载器版本也对的替换指针。
        返回新底层版本名，修不了返回 None。"""
        import json
        vdir = paths.versions_dir()
        jf = vdir / vid / f"{vid}.json"
        try:
            cur = json.loads(jf.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return None
        old = str(cur.get("inheritsFrom") or "")
        if not old:
            return None
        # 从旧指针名拆原版版本 / 加载器 / 加载器版本，如 26.2-Fabric_0.19.5
        m = re.match(r"^([0-9][^_-]*(?:-pre[0-9]+)?)-([A-Za-z]+)_(.+)$", old)
        mc, loader, ver = (m.group(1), m.group(2).lower(), m.group(3)) if m else (old, "", "")
        best = None
        alt = None
        try:
            dirs = [d for d in vdir.iterdir() if d.is_dir()]
        except OSError:
            return None
        for d in dirs:
            n = d.name
            if n == vid or self._is_modpack_version(n):
                continue
            if mc and not (n == mc or n.startswith(mc + "-")):
                continue
            if loader and loader not in n.lower():
                continue
            v = install.load_local_json(n)
            if not v or not (v.get("libraries") or []) or not v.get("mainClass"):
                continue
            if ver and ver in n:
                best = n
                break
            if alt is None:
                alt = n
        best = best or alt
        if not best or best == old:
            return None
        cur["inheritsFrom"] = best
        cur["jar"] = best
        try:
            jf.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            return None
        logging.getLogger("mcl.ui").warning("整合包 %s 底层版本 %s → %s", vid, old, best)
        return best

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
        set_version_setting(vid, "lastPlay", round(time.time(), 3))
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
        # 指针版整合包找不到底层版本（合并后没有 mainClass）：就近找一个同 MC、
        # 同加载器的可用版本把指针改过去，省得玩家手动重装加载器
        if not vj.get("mainClass") or not (vj.get("libraries") or []):
            if self._repair_modpack_base(vid):
                entry = self._find_entry(vid) or entry
                try:
                    vj = self._version_json_typed(entry)
                except Exception:  # noqa: BLE001
                    pass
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
            # 自动补齐模组前置：mods 里缺前置进游戏必报错，这里启动前补上
            # 只补「真缺的必装前置」：jar-in-jar 里已打包的、声明不兼容/可选的都不算，
            # 一个都不缺就直接跳过，不做任何联网搜索
            deps_left = []
            try:
                _mc = moddeps.mc_version_of(vj, vid)
                _ld = moddeps.detect_loader(vj)
                _miss = moddeps.missing(Path(gdir) / "mods", _mc, _ld)
                if not _miss:
                    pd.set_text("前置齐全，跳过补前置")
                else:
                    got, still = moddeps.ensure(
                        Path(gdir) / "mods",
                        _mc,
                        _ld,
                        progress=lambda m: pd.set_text(m),
                    )
                    deps_left = still or []
                    if got:
                        logging.getLogger("mcl.ui").info("启动前自动补齐前置: %s", ", ".join(got))
                    if deps_left:
                        logging.getLogger("mcl.ui").warning(
                            "仍有前置未补齐: %s", ", ".join(m for m, _o in deps_left))
                        pd.set_text("有 %d 个前置没自动补上" % len(deps_left))
                    else:
                        pd.set_text("前置已补齐")
            except Exception:  # noqa: BLE001
                logging.getLogger("mcl.ui").exception("自动补齐前置失败，已忽略")
            # 启动前模组冲突自检：两两声明不兼容、前置版本不符、前置仍缺
            conflicts = []
            try:
                conflicts = moddeps.check_conflicts(Path(gdir) / "mods")
                if conflicts:
                    logging.getLogger("mcl.ui").warning(
                        "模组冲突 %d 条: %s", len(conflicts),
                        "；".join(c["msg"] for c in conflicts[:6]))
            except Exception:  # noqa: BLE001
                logging.getLogger("mcl.ui").exception("模组冲突自检失败，已忽略")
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
            return cmd, str(gdir), cost, conflicts, deps_left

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
            cmd, cwd, cost = result[0], result[1], result[2]
            conflicts = result[3] if len(result) > 3 else []
            deps_left = result[4] if len(result) > 4 else []
        except (ValueError, TypeError):
            cmd, cwd, cost, conflicts, deps_left = result[0], result[1], 0.0, [], []
        vid = vj.get("id", "")
        # 前置没补上就直接进游戏必红屏，先把缺什么说清楚再问要不要继续
        if deps_left:
            lines = [f"· {m}（{ '、'.join(o[:3]) } 需要）" for m, o in deps_left[:8]]
            if len(deps_left) > 8:
                lines.append(f"（还有 {len(deps_left) - 8} 个）")
            ok = messagebox.askyesno(
                "缺少前置模组",
                "这些前置没自动补上，进游戏会报 Error loading mods：\n\n"
                + "\n".join(lines) +
                "\n\n可以到「Mod 搜索」里手动下载安装后重启启动器，或者先把需要它的模组删掉。\n\n仍要启动吗？",
                parent=self._visible_parent())
            if not ok:
                self.set_status("已取消启动：请先补齐前置模组")
                return
        # 有模组冲突就先停下来问一句：直接进游戏大概率红屏，白等一次加载
        if conflicts:
            lines = ["· " + c["msg"] for c in conflicts[:8]]
            if len(conflicts) > 8:
                lines.append(f"（还有 {len(conflicts) - 8} 条）")
            ok = messagebox.askyesno(
                "检测到模组冲突",
                "这个实例的模组互相冲突，进游戏会红屏报 Error loading mods：\n\n"
                + "\n".join(lines) +
                "\n\n建议先到 mods 里删掉冲突的一方再启动。\n\n仍要启动吗？",
                parent=self._visible_parent())
            if not ok:
                self.set_status("已取消启动：请先处理模组冲突")
                return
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
        targets = {self._settings_inner, getattr(self, "_settings_adv", None)}
        while w is not None:
            if w in targets:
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
        try:
            self.cfg.set("mcpPort", int(self.mcp_port_var.get()))
        except ValueError:
            pass
        for key, e in self.setting_entries.items():
            self.cfg.set(key, e.get().strip())
        gd = getattr(self, "game_dir_var", None)
        if gd is not None:
            new_gd = gd.get().strip()
            if new_gd and new_gd != str(paths.game_dir()):
                self.cfg.set("gameDir", new_gd)
                paths.set_game_dir(new_gd)
                paths.ensure_dirs()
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
        oscompat.open_path(str(paths.game_dir()))

    def _browse_game_dir(self):
        d = filedialog.askdirectory(title="选择游戏目录（下载/运行 .minecraft 的位置）")
        if d:
            self.game_dir_var.set(d)

    def open_mcl_dir(self):
        oscompat.open_path(str(paths.mcl_dir()))

    def _mcp_refresh_status(self):
        s = mcp_server.instance()
        if s.is_running():
            self.mcp_status.configure(text=f"✓ 已开启 · 端口 {s.port}", fg=ACCENT)
            self.mcp_url_var.set(f"http://127.0.0.1:{s.port}/mcp")
        else:
            self.mcp_status.configure(text="无（未开启）", fg=FG_DIM)
            self.mcp_url_var.set("")

    def _mcp_autostart(self):
        if not bool(self.cfg.get("mcpEnabled", False)):
            self._mcp_refresh_status()
            return
        try:
            mcp_server.instance().start(mcp_server.configured_port())
        except Exception:  # noqa: BLE001
            log.exception("MCP 自启动失败")
        self._mcp_refresh_status()

    def _mcp_toggle(self):
        s = mcp_server.instance()
        if self.mcp_var.get():
            try:
                port = int(self.mcp_port_var.get())
                if not (1024 <= port <= 65535):
                    raise ValueError("端口超出范围")
            except ValueError:
                messagebox.showwarning("端口无效", "MCP 端口需为 1024~65535 的数字", parent=self._visible_parent())
                self.mcp_var.set(False)
                return
            try:
                s.start(port)
                self.cfg.set("mcpEnabled", True)
                self.cfg.set("mcpPort", port)
                self.cfg.save()
            except Exception as e:  # noqa: BLE001
                messagebox.showerror("MCP 启动失败", f"端口 {port} 可能被占用：{e}", parent=self._visible_parent())
                self.mcp_var.set(False)
        else:
            s.stop()
            self.cfg.set("mcpEnabled", False)
            self.cfg.save()
        self._mcp_refresh_status()

    def _mcp_copy_url(self):
        url = self.mcp_url_var.get()
        if not url:
            messagebox.showinfo("MCP 未运行", "请先勾选「启用内置 MCP 服务」", parent=self._visible_parent())
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(url)
        messagebox.showinfo("已复制", f"MCP 地址：{url}", parent=self._visible_parent())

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


def set_version_setting(vid: str, key: str, value) -> None:
    """往某版本的独立设置里写一个键（收藏、lastPlay 等）。"""
    p = paths.mcl_dir() / "cache" / "version_settings.json"
    try:
        with open(p, "r", encoding="utf-8") as f:
            d = json.load(f)
    except Exception:
        d = {}
    if not isinstance(d, dict):
        d = {}
    vs = d.get(vid, {})
    vs[key] = value
    d[vid] = vs
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)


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
        # 和版本列表用同一套识别：NeoForge 的库列表里带 net.fabricmc:sponge-mixin，
        # 靠裸字符串先匹配 "fabric" 会把 NeoForge 标成 Fabric
        key = ""
        try:
            key = moddeps.detect_loader(vj) or ""
        except Exception:  # noqa: BLE001
            key = ""
        # NeoFabric 的库名里也带 fabric，必须先判，否则会被认成 Fabric
        if "neofabric" in joined or "vyskoyenebo" in joined:
            key = "neofabric"
        if not key:
            for k in ("neoforge", "forge", "quilt", "fabric", "liteloader", "optifine"):
                if k in joined:
                    key = k
                    break
        if not key:
            return None
        return {"fabric": "Fabric", "forge": "Forge", "neoforge": "NeoForge",
                "neofabric": "NeoFabric", "quilt": "Quilt", "liteloader": "LiteLoader",
                "optifine": "OptiFine"}.get(key, key.capitalize())

    def _type_label(self, vj):
        t = content.effective_type(vj, self.vid)
        m = {"release": "正式版", "snapshot": "预览版", "old_beta": "远古版(beta)", "old_alpha": "远古版(alpha)",
             "april": "愚人节版"}
        return m.get(t, str(t))

    # ---------------------------------------------------------- 界面
    def _build(self):
        nb = ttk.Notebook(self.top)
        nb.pack(fill="both", expand=True, padx=10, pady=(10, 8))
        # 每个标签页单独兜异常：某一页出错只让那页空着，后面的标签（如导出）不能被一起吞掉
        for name, fn in (("概览", self._build_overview), ("设置", self._build_version_settings),
                         ("Mod管理", self._build_mods), ("导出", self._build_export)):
            try:
                fn(nb)
            except Exception:  # noqa: BLE001
                logging.getLogger("mcl.ui").exception("版本设置「%s」页构建失败", name)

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
        tk.Button(r, text="版本文件夹", command=lambda: oscompat.open_path(str(self._game_dir() if gd else paths.versions_dir() / self.vid)), bg=PANEL2, fg=FG, relief="flat", padx=10).pack(side="left", padx=(16, 8), pady=4)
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
        oscompat.open_path(str(d))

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
        exe_name = oscompat.java_exe("java")
        f = filedialog.askopenfilename(
            parent=self.top, title="选择 " + exe_name,
            filetypes=[("Java 可执行文件", "*.exe" if oscompat.IS_WINDOWS else exe_name)])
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
        loader_label = self._loader(vj)
        self._mods_loader = moddeps._loader_key(loader_label) if loader_label else ""

        head = tk.Frame(tab, bg=PANEL)
        head.pack(fill="x", padx=16, pady=(12, 6))
        tk.Label(head, text="Mod 管理" + (f"  ·  {loader_label}" if loader_label else "  ·  原版"),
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
        tk.Button(bar, text="检查更新", command=lambda: self._check_mod_updates(False), bg=PANEL2, fg=FG, relief="flat", padx=8).pack(side="left", padx=4)
        self._search_var.trace_add("write", lambda *_: self._refresh_mods())

        body = tk.Frame(tab, bg=PANEL)
        body.pack(fill="both", expand=True, padx=16, pady=4)
        self._mod_list = tk.Listbox(body, bg=PANEL2, fg=FG, selectmode="extended", relief="flat",
                                    highlightthickness=0, font=(FONT, 10))
        sb = ttk.Scrollbar(body, orient="vertical", command=self._mod_list.yview)
        self._mod_list.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self._mod_list.pack(side="left", fill="both", expand=True)
        self._mod_updates = {}
        self._upd_cache = {}
        self._upd_checking = False
        self._mod_list.bind("<ButtonRelease-1>", self._on_mod_list_click)

        bottom = tk.Frame(tab, bg=PANEL)
        bottom.pack(fill="x", padx=16, pady=6)
        tk.Button(bottom, text="禁用选中", command=lambda: self._set_mods_enabled(False), bg=PANEL2, fg=FG, relief="flat", padx=8).pack(side="left", padx=4)
        tk.Button(bottom, text="启用选中", command=lambda: self._set_mods_enabled(True), bg=PANEL2, fg=FG, relief="flat", padx=8).pack(side="left", padx=4)
        tk.Button(bottom, text="删除选中", command=self._delete_mods, bg="#3a2023", fg=ERR, relief="flat", padx=8).pack(side="left", padx=4)
        tk.Button(bottom, text="模组信息", command=self._mod_info, bg=PANEL2, fg=ACCENT, relief="flat", padx=8).pack(side="left", padx=4)
        tk.Button(bottom, text="更新模组", command=self._update_selected_mod, bg=PANEL2, fg=ACCENT, relief="flat", padx=8).pack(side="left", padx=4)
        self._mods_hint = tk.Label(tab, text="", font=(FONT, 9), fg=FG_DIM, bg=PANEL)

        if not self._mods_loader:
            self._show_no_loader(tab)
        else:
            # 打开 Mod 管理页就后台查一次更新（有新版会在名字后面标 ↑）
            self.top.after(400, lambda: self._check_mod_updates(True))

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
                items = [p for p in (gd / "saves").iterdir() if p.is_dir()] if (gd / "saves").is_dir() else []
                if not items:
                    return "没有存档"
                return f"已下载 {len(items)} 个：{self._name_list(items)}"
            if key == "screenshots":
                n = len(list((gd / "screenshots").glob("*.png"))) if (gd / "screenshots").is_dir() else 0
                return f"共 {n} 张" if n else "没有截图"
            if key == "maps":
                n = len(list((gd / "saves").glob("*/data/map_*"))) if (gd / "saves").is_dir() else 0
                return f"共 {n} 个地图" if n else "没有已创建的地图"
            if key == "servers":
                return "servers.dat" if (gd / "servers.dat").is_file() else "没有服务器列表"
            if key == "launcher":
                return "MCL" + (".exe" if oscompat.IS_WINDOWS else "")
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

    def _export_items(self, parent, key, sub, patterns, agg_var, size_dirs=False):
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
                    if size_dirs:
                        sz = 0
                        for f in p.rglob("*"):
                            if f.is_file():
                                try:
                                    sz += f.stat().st_size
                                except OSError:
                                    pass
                        rows.append((p.name, human_size(sz)))
                    else:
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
            pk = "saves" if k == "saves" else None
            self._export_child(body, k, names.get(k, k), self._export_hint(k), gvar=gv4, gkeys=g4, pick_key=pk)
            if k == "saves":
                self._export_items(body, k, "saves", (), self._export_vars[k], size_dirs=True)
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
        exe = sys.executable if getattr(sys, "frozen", False) else None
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

    def _mod_display(self, name):
        """列表里显示的文字：禁用态加后缀，有更新在末尾加 ↑"""
        disp = name[:-len(".disabled")] + "（已禁用）" if name.endswith(".jar.disabled") else name
        if getattr(self, "_mod_updates", {}).get(name):
            disp += "  ↑"
        return disp

    def _refresh_mods(self):
        if not hasattr(self, "_mod_list"):
            return
        names = self._list_mods()
        self._mod_list.delete(0, "end")
        for n in names:
            # 直接显示真实文件名：启用是 xxx.jar，禁用是 xxx.jar（已禁用）；有新版多一个 ↑
            self._mod_list.insert("end", self._mod_display(n))
            if n.endswith(".jar.disabled"):
                self._mod_list.itemconfig("end", foreground=FG_DIM)
            elif getattr(self, "_mod_updates", {}).get(n):
                self._mod_list.itemconfig("end", foreground=ACCENT)
        cnt = len(self._list_mods())
        n_upd = len(getattr(self, "_mod_updates", {}) or {})
        tail = f"  ·  {n_upd} 个可更新（点名字后的 ↑ 更新）" if n_upd else ""
        self._mods_hint.config(text=f"共 {cnt} 个 Mod{tail}  ·  目录：{self._mods_dir()}")
        self._mods_hint.pack(anchor="w", padx=16, pady=(2, 6))

    # ------------------------------------------------------------ 检查/更新
    def _mod_ver_ctx(self):
        """当前版本的 (游戏版本号, 加载器)，给 Modrinth 筛版本用"""
        vj = self._version_json() or {}
        try:
            vj = install.resolve_inherited(vj)
        except Exception:  # noqa: BLE001
            pass
        return moddeps.mc_version_of(vj, self.vid), (getattr(self, "_mods_loader", "") or "")

    def _check_mod_updates(self, silent=True):
        """后台查每个 Mod 在 Modrinth 上有没有新版本，有的就在列表里标 ↑"""
        if getattr(self, "_upd_checking", False):
            return
        d = self._mods_dir()
        try:
            jars = sorted(p for p in d.iterdir() if p.suffix.lower() == ".jar")
        except OSError:
            jars = []
        if not jars:
            return
        self._upd_checking = True
        mcver, loader = self._mod_ver_ctx()
        api_key = self.app.cfg.get("curseforgeKey", "")
        cache = getattr(self, "_upd_cache", None)
        if not cache:
            cache = moddeps.load_project_cache()   # 跨次启动复用，命中就不发搜索请求
            self._upd_cache = cache
        if not silent:
            self._mods_hint.config(text=f"正在检查 {len(jars)} 个 Mod 的更新…")
            self._mods_hint.pack(anchor="w", padx=16, pady=(2, 6))

        def work():
            found = {}
            started = time.time()
            try:
                # 一次批量：本地算 sha1 → Modrinth 批量哈希接口问最新版（PCL2 同款），
                # 只有 Modrinth 认不出的文件才回退到逐个查询
                found = moddeps.check_updates_batch(
                    jars, loader, mcver, cache, api_key=api_key) or {}
            except Exception:  # noqa: BLE001
                logging.getLogger("mcl.ui").exception("批量检查更新失败，回退逐个查询")
                try:
                    def one(jar):
                        try:
                            info = moddeps.check_update(jar, loader, mcver, cache, api_key=api_key)
                        except Exception:  # noqa: BLE001
                            return None
                        return (jar.name, info) if info else None
                    with ThreadPoolExecutor(max_workers=max(12, min(24, len(jars)))) as ex:
                        for res in ex.map(one, jars):
                            if res:
                                found[res[0]] = res[1]
                except Exception:  # noqa: BLE001
                    pass
            try:
                logging.getLogger("mcl.ui").info(
                    "模组更新检查：%d 个 Mod，用时 %.1fs，%d 个可更新",
                    len(jars), time.time() - started, len(found))
            except Exception:  # noqa: BLE001
                pass
            try:
                moddeps.save_project_cache(cache)
            except Exception:  # noqa: BLE001
                pass

            def done():
                self._mod_updates = found
                self._upd_checking = False
                try:
                    self._refresh_mods()
                except Exception:  # noqa: BLE001
                    pass
                if not silent and not found:
                    try:
                        messagebox.showinfo("检查更新", "所有 Mod 都是最新版。",
                                            parent=self._visible_parent())
                    except Exception:  # noqa: BLE001
                        pass
            try:
                self.top.after(0, done)
            except Exception:  # noqa: BLE001
                pass

        threading.Thread(target=work, daemon=True).start()

    def _on_mod_list_click(self, event):
        """点中名字后面的 ↑ 就更新这个 Mod（点其它位置只是普通选中）"""
        try:
            idx = self._mod_list.nearest(event.y)
            bbox = self._mod_list.bbox(idx)
        except Exception:  # noqa: BLE001
            return
        if not bbox:
            return
        names = self._list_mods()
        if not (0 <= idx < len(names)):
            return
        name = names[idx]
        info = getattr(self, "_mod_updates", {}).get(name)
        if not info:
            return
        x, y, w, h = bbox
        try:
            tw = tkfont.Font(font=self._mod_list.cget("font")).measure(self._mod_display(name))
        except Exception:  # noqa: BLE001
            tw = w
        if event.x >= x + tw - 10:  # 落在末尾箭头附近
            self._update_mod(name, info)

    def _update_mod(self, name, info=None):
        """把选中的 Mod 更新到 Modrinth 上最新的兼容版本"""
        info = info or (getattr(self, "_mod_updates", {}) or {}).get(name)
        if not info:
            return
        d = self._mods_dir()
        title = info.get("title") or name
        wait = tk.Toplevel(self.top)
        wait.title("Mod 更新")
        wait.configure(bg=BG)
        wait.transient(self.top)
        tk.Label(wait, text=f"正在更新「{title}」\n{info.get('current', '?')} → {info.get('latest', '?')}",
                 font=(FONT, 10), fg=FG, bg=BG, justify="left").pack(padx=26, pady=20)

        def work():
            err = None
            try:
                fname = net.sanitize_filename(info.get("filename") or (Path(name).stem + ".jar"))
                tmp = d / (".mcl_upd_" + fname)
                net.download(info["url"], tmp, sha1=info.get("sha1"))
                dest = d / fname
                if dest.exists():
                    dest.unlink()
                tmp.replace(dest)
                old = d / name
                if old.exists() and old.name != dest.name:
                    old.unlink()
            except Exception as e:  # noqa: BLE001
                err = str(e)

            def done():
                try:
                    wait.destroy()
                except Exception:  # noqa: BLE001
                    pass
                if err:
                    messagebox.showerror("更新失败", f"{title}\n{err}", parent=self._visible_parent())
                    return
                self._mod_updates.pop(name, None)
                self._refresh_mods()
                messagebox.showinfo("更新完成",
                                    f"{title}\n{info.get('current', '?')} → {info.get('latest', '?')}",
                                    parent=self._visible_parent())
            try:
                self.top.after(0, done)
            except Exception:  # noqa: BLE001
                pass

        threading.Thread(target=work, daemon=True).start()

    def _update_selected_mod(self):
        """选中一个 Mod → 点「更新模组」更新这一个（缓存里没有就现场查一次）。"""
        sel = [n for n in self._selected_mods() if n]
        if len(sel) != 1:
            messagebox.showinfo("更新模组", "先在列表里选中一个 Mod（一次一个）",
                                parent=self._visible_parent())
            return
        name = sel[0]
        info = getattr(self, "_mod_updates", {}).get(name)
        if info:
            self._update_mod(name, info)
            return
        # 缓存里没有：现场查这个 Mod 有没有新版本
        mcver, loader = self._mod_ver_ctx()
        api_key = self.app.cfg.get("curseforgeKey", "")
        jar = self._mods_dir() / name
        wait = tk.Toplevel(self.top)
        wait.title("更新模组")
        wait.configure(bg=BG)
        wait.transient(self.top)
        tk.Label(wait, text="正在检查这个 Mod 的新版本…", font=(FONT, 10), fg=FG, bg=BG).pack(padx=26, pady=20)

        def work():
            try:
                info = moddeps.check_update(jar, loader, mcver, getattr(self, "_upd_cache", {}),
                                            api_key=api_key)
            except Exception:  # noqa: BLE001
                info = None

            def done():
                try:
                    wait.destroy()
                except Exception:  # noqa: BLE001
                    pass
                if not info:
                    messagebox.showinfo("更新模组", "这个 Mod 已是最新版，或没查到可更新的版本。",
                                        parent=self._visible_parent())
                    return
                self._mod_updates[name] = info
                self._update_mod(name, info)
            try:
                self.top.after(0, done)
            except Exception:  # noqa: BLE001
                pass

        threading.Thread(target=work, daemon=True).start()

    def _selected_mods(self):
        sel = list(self._mod_list.curselection())
        names = self._list_mods()
        return [names[i] for i in sel if 0 <= i < len(names)]

    def _mod_info(self):
        """选中一个 Mod → 查出它在 Modrinth 的项目 → 直接打开下载（详情）页"""
        sel = [n for n in self._selected_mods() if n]
        if len(sel) != 1:
            messagebox.showinfo("模组信息", "先在列表里选中一个 Mod（一次一个）",
                                parent=self._visible_parent())
            return
        name = sel[0]
        jar = self._mods_dir() / name
        try:
            meta = moddeps.read_meta(str(jar))
        except Exception:  # noqa: BLE001
            meta = {}
        vj = self._version_json() or {}
        try:
            vj = install.resolve_inherited(vj)
        except Exception:  # noqa: BLE001
            pass
        mcver = moddeps.mc_version_of(vj, self.vid)
        loader = getattr(self, "_mods_loader", "") or ""
        api_key = self.app.cfg.get("curseforgeKey", "")
        title = meta.get("name") or meta.get("id") or name
        wait = tk.Toplevel(self.top)
        wait.title("模组信息")
        wait.configure(bg=BG)
        wait.transient(self.top)
        tk.Label(wait, text=f"正在查找「{title}」的下载页…", font=(FONT, 10), fg=FG, bg=BG).pack(padx=26, pady=20)

        def done(hit):
            try:
                wait.destroy()
            except Exception:  # noqa: BLE001
                pass
            if not hit:
                messagebox.showinfo(
                    "模组信息",
                    f"没在 Modrinth 或 CurseForge 上找到这个 Mod 的下载页：\n{name}\n\n"
                    "它可能只发布在其他平台，或者这个 jar 不是公开发布的版本。",
                    parent=self._visible_parent())
                return
            ContentDetail(self._visible_parent(), self.app, "mod", hit)

        def work():
            hit = None
            try:
                hit = moddeps.find_project(meta, loader, mcver, name, api_key)
            except Exception:  # noqa: BLE001
                hit = None
            try:
                self.top.after(0, lambda: done(hit))
            except Exception:  # noqa: BLE001
                pass

        threading.Thread(target=work, daemon=True).start()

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
        self._stack = tk.Frame(self.top, bg=BG)
        self._stack.pack(fill="both", expand=True)
        self._view_stack = []
        self._wheel_canvas = None
        self.top.bind("<MouseWheel>", self._wheel_any)
        # 再把滚轮挂到全局：Windows 下焦点不在详情窗口时，事件会跑到主窗口去
        try:
            _DETAIL_WINDOWS.append(self)
            self.top.bind("<Destroy>", self._on_self_destroy, add="+")
            if not getattr(self.app, "_detail_wheel_hooked", False):
                self.top.bind_all("<MouseWheel>", _detail_wheel_global, add="+")
                self.app._detail_wheel_hooked = True
        except Exception:  # noqa: BLE001
            pass
        self._loading = tk.Label(self._stack, text="正在加载详情…", font=(FONT, 11), fg=FG_DIM, bg=BG)
        self._loading.pack(pady=40)
        self._results = {}
        self._groups = []
        self._expanded = set()
        self._drop = False
        self._old_floor = 0
        self._fold_old = False
        self._rendered = False
        self._deps_applied = False
        self._versions_failed = False
        self._polls = 0
        threading.Thread(target=self._load, daemon=True).start()
        self.top.after(80, self._poll_load)   # 轮询放在主线程，别从子线程碰 Tk

    # ---------------------------------------------------------- 加载
    def _load(self):
        # 详情/版本/前置 并行拉，命中缓存就直接用
        results = self._results
        ck = (self.source, str(self.pid))
        cached = _DETAIL_CACHE.get(ck) or {}
        for k in ("detail", "versions"):
            if k in cached:
                results[k] = ("ok", cached[k])

        def fetch(kind, fn):
            try:
                val = fn()
                results[kind] = ("ok", val)
                if kind in ("detail", "versions"):
                    with _DETAIL_LOCK:
                        _DETAIL_CACHE.setdefault(ck, {})[kind] = val
            except Exception as e:  # noqa: BLE001
                results[kind] = ("err", str(e))

        if self.source == "curseforge":
            api_key = self.app.cfg.get("curseforgeKey", "")
            if not api_key and self.hit.get("cfw"):
                # 旧 CFWidget 结果：由 CFWidget 提供详情与版本直链；
                # 前置仍然可以从镜像按项目 id 拿（CFWidget 的 id 就是 CF 项目 id）
                jobs = [("detail", lambda: content.cfwidget_project(self.hit.get("slug", ""))),
                        ("versions", lambda: content.cfwidget_project(self.hit.get("slug", "")).get("cfw_versions", []) or []),
                        ("deps", lambda: content.curseforge_project_dependencies("", self.pid))]
            else:
                # 有密钥走官方 API，无密钥走镜像（curseforge_project_* 内部自动选择通道）
                jobs = [("detail", lambda: content.curseforge_project_detail(api_key, self.pid)),
                        ("versions", lambda: content.curseforge_project_versions(api_key, self.pid)),
                        ("deps", lambda: content.curseforge_project_dependencies(api_key, self.pid))]
        else:
            jobs = [("detail", lambda: content.modrinth_project_detail(self.pid)),
                    ("versions", lambda: content.modrinth_project_versions(self.pid)),
                    ("deps", lambda: content.modrinth_project_dependencies(self.pid))]
        for kind, fn in jobs:
            if kind in results:
                continue
            threading.Thread(target=fetch, args=(kind, fn), daemon=True).start()

    def _poll_load(self):
        """主线程轮询：详情+版本一到就先画，前置晚到只补那一块。"""
        try:
            if not self.top.winfo_exists():
                return
        except Exception:  # noqa: BLE001
            return
        self._polls += 1
        r = self._results
        d, v, pt = r.get("detail"), r.get("versions"), r.get("deps")
        if d and d[0] == "err":
            self._load_fail(str(d[1]))
            return
        # 版本/前置拉取失败不整页打挂：按空列表降级，列表区给出可重试提示
        self._versions_failed = bool(v and v[0] == "err")
        # 必须等详情和版本都到位再首绘：版本晚到时不能用空列表先占住 _rendered，
        # 否则后续版本结果不会再补绘，列表就一直是 0 个文件。
        if not self._rendered and d and v:
            deps = pt[1] if (pt and pt[0] == "ok") else []
            self._render(d[1], v[1] if (v and v[0] == "ok") else [], deps)
        elif self._rendered and pt is not None and not self._deps_applied:
            self._deps_applied = True
            self._update_deps(pt[1] if pt[0] == "ok" else [])
        all_done = bool(d and v and pt)
        if not all_done and self._polls < 750:      # 最多等 60 秒
            try:
                self.top.after(80, self._poll_load)
            except Exception:  # noqa: BLE001
                pass
        elif not self._rendered:
            self._load_fail("无数据")

    def _load_fail(self, err):
        for w in self._stack.winfo_children():
            w.destroy()
        tk.Label(self._stack, text=f"详情加载失败：{err}", font=(FONT, 11), fg=ERR, bg=BG).pack(pady=40)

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

# ---------------------------------------------------------- 详情页：上面信息 + 下面可拖动的版本列表
    def _ensure_styles(self):
        try:
            ttk.Style().configure("Gv.TButton", width=0, padding=(10, 3))
            ttk.Style().configure("Ver.Vertical.TScrollbar", width=14, arrowsize=12)
        except Exception:  # noqa: BLE001
            pass

    def _new_view(self):
        for w in self._stack.winfo_children():
            w.destroy()
        view = tk.Frame(self._stack, bg=BG)
        view.pack(fill="both", expand=True)
        return view

    def _on_self_destroy(self, e):
        """详情窗口关掉：从滚轮分发表里摘掉，避免残留"""
        try:
            if e.widget is not self.top:
                return
        except Exception:  # noqa: BLE001
            return
        try:
            if self in _DETAIL_WINDOWS:
                _DETAIL_WINDOWS.remove(self)
        except Exception:  # noqa: BLE001
            pass

    def _wheel_any(self, e):
        """滚轮滚版本列表：一格约 3 行，指针在窗口任意位置都生效"""
        cv = getattr(self, "_list_canvas", None)
        try:
            if cv is None or not cv.winfo_exists():
                return None
            try:
                d = int(e.delta)
            except (TypeError, ValueError):
                d = 0
            if d == 0:
                return None
            step = int(-d / 40)                     # 120 → 3 个单位
            if step == 0:
                step = -1 if d > 0 else 1
            step = max(-12, min(12, step))
            cv.yview_scroll(step, "units")
        except Exception:  # noqa: BLE001
            return None
        return "break"

    def _bind_row_click(self, widget, cb):
        """整行可点：按钮、输入框不接管"""
        try:
            if isinstance(widget, (tk.Button, ttk.Button, ttk.Combobox, tk.Entry, tk.Text)):
                return
            widget.configure(cursor="hand2")
            widget.bind("<Button-1>", lambda e: cb())
        except Exception:  # noqa: BLE001
            pass
        for ch in widget.winfo_children():
            self._bind_row_click(ch, cb)

    def _render(self, detail, versions, deps=None):
        self.detail = detail or {}
        self.versions = versions or []
        self.deps = deps or []
        self._filter = "全部"
        self._expanded = set()
        self._shown = 60
        self._rendered = True
        self._deps_applied = bool(self.deps)
        self._compute_groups()
        self._ensure_styles()
        self._draw_project()

    def _update_deps(self, deps):
        """前置资源晚到：重新铺一遍列表，让每个版本长条里都能带上自己那份前置"""
        self.deps = deps or []
        self._deps_applied = True
        try:
            self._render_rows()
        except Exception:  # noqa: BLE001
            pass

    # ---------------------------------------------------------- 主页面
    def _draw_project(self):
        d = self.detail or {}
        view = self._new_view()
        pad = 14

        top = tk.Frame(view, bg=BG)
        top.pack(fill="x", padx=pad, pady=(4, 0))

        head = tk.Frame(top, bg=BG)
        head.pack(fill="x")
        ic = d.get("icon_url") or self.hit.get("icon_url", "")
        if ic:
            icon = tk.Label(head, text="", bg=BG, width=3, height=2)
            icon.pack(side="left", padx=(0, 8))
            try:
                self.app._load_card_icon(ic, icon, (d.get("title") or "?")[:1].upper())
            except Exception:  # noqa: BLE001
                pass
        tk.Label(head, text=d.get("title", self.hit.get("title", "")),
                 font=("Segoe UI", 15, "bold"), fg=FG, bg=BG).pack(side="left")
        tk.Label(head, text="CurseForge" if self.source == "curseforge" else "Modrinth",
                 font=(FONT, 9), fg=ACCENT, bg=BG).pack(side="left", padx=(10, 0), pady=(4, 0))

        btns = tk.Frame(top, bg=BG)
        btns.pack(fill="x", pady=(6, 0))
        slug = d.get("slug") or str(self.hit.get("project_id", ""))
        ttl = d.get("title") or self.hit.get("title", "")
        if self.source == "curseforge":
            cf_url = d.get("url") or f"https://www.curseforge.com/minecraft/mc-mods/{slug}"
            ttk.Button(btns, text="转到 CurseForge",
                       command=lambda: (webbrowser.open(cf_url) if cf_url else None)).pack(side="left", padx=(0, 8))
        else:
            ptype = d.get("project_type") or self.hit.get("project_type", "mod")
            mr_url = f"https://modrinth.com/{ptype}/{slug}" if slug else ""
            ttk.Button(btns, text="转到 Modrinth",
                       command=lambda: (webbrowser.open(mr_url) if mr_url else None)).pack(side="left", padx=(0, 8))
        ttk.Button(btns, text="转到 MC 百科",
                   command=lambda: webbrowser.open("https://www.mcmod.cn/?key=" + _urllib_quote(ttl))).pack(side="left", padx=(0, 8))
        ttk.Button(btns, text="复制名称", command=lambda: self._copy_name(ttl)).pack(side="left")

        info = tk.Frame(top, bg=BG)
        info.pack(fill="x", pady=(6, 0))
        loaders = d.get("loaders") or []
        raw_gvs = [str(g) for g in (d.get("game_versions") or []) if str(g).strip()]
        try:
            mc_min, mc_max = self.app._mc_gv_bounds()
            gv_idx = self.app._gv_index()
        except Exception:  # noqa: BLE001
            mc_min, mc_max, gv_idx = None, None, {}
        head_txt = meta_head(loaders, raw_gvs, mc_min, mc_max, gv_idx) or "全部加载器"
        tk.Label(info, text=f"{head_txt}  ·  ↓{human_num(d.get('downloads', 0))}  ·  更新: {d.get('date', '')}",
                 font=(FONT, 9), fg=FG_DIM, bg=BG).pack(side="left")

        desc = (d.get("description") or "").strip()
        if desc:
            if len(desc) > 400:
                desc = desc[:400] + "…"
            tk.Label(top, text=desc, font=(FONT, 9), fg=FG, bg=BG, justify="left",
                     wraplength=860, anchor="w").pack(fill="x", pady=(8, 2))

        shots = [u for u in (d.get("screenshots") or []) if u]
        if shots:
            shotf = tk.Frame(top, bg=BG)
            shotf.pack(fill="x", pady=(2, 0))
            for u in shots[:3]:
                lb = tk.Label(shotf, text="", bg=PANEL2, width=18, height=7, cursor="hand2")
                lb.pack(side="left", padx=(0, 8))
                lb.bind("<Button-1>", lambda e, uu=u: (webbrowser.open(uu) if uu else None))
                self._load_shot(u, lb)

        # 前置资源不再放在页面上方，改成展开某个版本长条时显示该版本自己的前置
        self._deps_box = None

        # 游戏版本按钮在最上面：一排横向排开，装不下才出现横向滚动条
        chips_wrap = tk.Frame(top, bg=BG)
        chips_wrap.pack(fill="x", pady=(8, 2))
        self._chips_canvas = tk.Canvas(chips_wrap, bg=BG, highlightthickness=0, height=34)
        self._chips_canvas.pack(fill="x")
        self._chips_box = tk.Frame(self._chips_canvas, bg=BG)
        self._chips_canvas.create_window((0, 0), window=self._chips_box, anchor="nw")
        self._chips_sb = ttk.Scrollbar(chips_wrap, orient="horizontal",
                                       command=self._chips_canvas.xview)
        self._chips_canvas.configure(xscrollcommand=self._chips_sb.set)
        self._chips_box.bind("<Configure>", self._chips_refresh_scroll)
        self._chips_canvas.bind("<Configure>", self._chips_refresh_scroll)
        self._chips_canvas.bind("<MouseWheel>", self._chips_wheel)
        self._chips_box.bind("<MouseWheel>", self._chips_wheel)
        self._render_chips()

        # 版本列表：固定占满剩余高度，右边是可以直接拖的滚动条
        lst = tk.Frame(view, bg=BG)
        lst.pack(fill="both", expand=True, padx=pad, pady=(6, 8))
        bar = tk.Frame(lst, bg=BG)
        bar.pack(fill="x")
        self._count_var = tk.StringVar(value="")
        tk.Label(bar, textvariable=self._count_var, font=(FONT, 9), fg=FG_DIM, bg=BG).pack(side="left")
        body = tk.Frame(lst, bg=BG)
        body.pack(fill="both", expand=True, pady=(4, 0))
        self._list_canvas = tk.Canvas(body, bg=BG, highlightthickness=0, yscrollincrement=22)
        sb = ttk.Scrollbar(body, orient="vertical", command=self._list_canvas.yview)
        self._list_box = tk.Frame(self._list_canvas, bg=BG)
        self._list_canvas.configure(yscrollcommand=sb.set)
        self._list_canvas.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        win = self._list_canvas.create_window((0, 0), window=self._list_box, anchor="nw")
        self._list_box.bind("<Configure>",
                            lambda e: self._list_canvas.configure(scrollregion=self._list_canvas.bbox("all")))
        self._list_canvas.bind("<Configure>",
                               lambda e: self._list_canvas.itemconfigure(win, width=e.width))

        self._render_rows()

    def _flow_buttons(self, parent, items, active, on_click):
        rowf = tk.Frame(parent, bg=BG)
        rowf.pack(fill="x")
        used = 0
        for g in items:
            width = 34 + len(str(g)) * 10
            if used and used + width > 760:
                rowf = tk.Frame(parent, bg=BG)
                rowf.pack(fill="x", pady=(4, 0))
                used = 0
            is_on = (g == active)
            b = tk.Button(rowf, text=str(g), font=(FONT, 9),
                          bg=ACCENT if is_on else PANEL2,
                          fg="#ffffff" if is_on else FG,
                          activebackground=ACCENT_DARK if is_on else PANEL2,
                          activeforeground="#ffffff" if is_on else FG,
                          relief="flat", bd=0, padx=10, pady=4, cursor="hand2",
                          command=lambda gg=g: on_click(gg))
            b.pack(side="left", padx=(0, 6), pady=1)
            used += width

# ---------------------------------------------------------- 游戏版本分组（照 PCL2 的做法）
    def _compute_groups(self):
        """分组：老版本一律折成「远古版」；条目还是太多就退成大版本（1.20）。"""
        for drop, floor in ((False, 12), (True, 12), (True, 20)):
            names = self._group_names(drop, floor)
            if len(names) <= 16:
                self._drop, self._old_floor = drop, floor
                self._fold_old = bool(floor)
                self._groups = names
                return names
        self._drop, self._old_floor, self._fold_old = True, 20, True
        self._groups = self._group_names(True, 20)
        return self._groups

    def _group_names(self, drop, floor):
        s = {self._group_name(g, drop, floor) for v in self.versions
             for g in (v.get("game_versions") or []) if self._is_gv(g)}
        s.discard("")
        return sorted(s, key=gv_sort_key, reverse=True)

    def _group_name(self, g, drop, floor):
        s = str(g).strip()
        if not s:
            return "其他"
        if re.match(r"^\d{2}w\d{2}", s) or "snapshot" in s.lower():
            return "快照版"
        m = re.match(r"^(\d+)\.(\d+)", s)
        if not m:
            return "其他"
        major, minor = int(m.group(1)), int(m.group(2))
        if floor and (major < 1 or (major == 1 and minor < floor)):
            return "远古版"
        if drop:
            return f"{major}.{minor}"
        return s

    def _versions_in(self, gname):
        out = []
        for v in self.versions:
            gvs = [str(x) for x in (v.get("game_versions") or []) if self._is_gv(x)]
            if not gvs:
                if gname == "其他":
                    out.append(v)
                continue
            if any(self._group_name(x, self._drop, self._old_floor) == gname for x in gvs):
                out.append(v)
        return out

    def _chips_refresh_scroll(self, _e=None):
        """一排按钮的宽度没超过可视宽度就不挂滚动条，超了才挂出来。"""
        try:
            need = self._chips_box.winfo_reqwidth()
            have = self._chips_canvas.winfo_width()
        except Exception:  # noqa: BLE001
            return
        if have <= 1:
            return
        try:
            self._chips_canvas.configure(scrollregion=self._chips_canvas.bbox("all"))
        except Exception:  # noqa: BLE001
            pass
        if need <= have:
            if self._chips_sb.winfo_manager():
                self._chips_sb.pack_forget()
            try:
                self._chips_canvas.xview_moveto(0)
            except Exception:  # noqa: BLE001
                pass
        elif not self._chips_sb.winfo_manager():
            self._chips_sb.pack(fill="x")

    def _chips_wheel(self, e):
        """滚轮在版本按钮上就是横向滚（有滚动条时才动）。"""
        try:
            if not self._chips_sb.winfo_manager():
                return
            self._chips_canvas.xview_scroll(-1 if e.delta > 0 else 1, "units")
        except Exception:  # noqa: BLE001
            pass

    def _render_chips(self):
        for w in self._chips_box.winfo_children():
            w.destroy()
        if len(self._groups) < 2:
            self._chips_canvas.after(30, self._chips_refresh_scroll)
            return
        for g in ["全部"] + list(self._groups):
            is_on = (g == self._filter)
            b = tk.Button(self._chips_box, text=str(g), font=(FONT, 9),
                          bg=ACCENT if is_on else PANEL2,
                          fg="#ffffff" if is_on else FG,
                          activebackground=ACCENT_DARK if is_on else PANEL2,
                          activeforeground="#ffffff" if is_on else FG,
                          relief="flat", bd=0, padx=10, pady=4, cursor="hand2",
                          command=lambda gg=g: self._set_gv(gg))
            b.pack(side="left", padx=(0, 6), pady=1)
            b.bind("<MouseWheel>", self._chips_wheel)
        self._chips_canvas.after(30, self._chips_refresh_scroll)

    def _set_gv(self, g):
        self._filter = g
        self._expanded = set()
        self._render_chips()
        self._render_rows()
        try:
            self._list_canvas.yview_moveto(0)
        except Exception:  # noqa: BLE001
            pass

    def _render_deps(self):
        if not getattr(self, "_deps_box", None):
            return                       # 前置已改成在版本长条里显示，这里不再画
        for w in self._deps_box.winfo_children():
            w.destroy()
        deps = self.deps or []
        if not deps:
            self._deps_box.pack_forget()   # 没有前置就整块不显示
            return
        chips = getattr(self, "_chips_box", None)
        if chips is not None and chips.winfo_manager():
            self._deps_box.pack(fill="x", pady=(8, 0), before=chips)   # 始终排在游戏版本按钮上面
        else:
            self._deps_box.pack(fill="x", pady=(8, 0))
        tk.Label(self._deps_box, text="前置资源（必装）", font=(FONT, 10, "bold"), fg=WARN,
                 bg=BG, anchor="w").pack(fill="x")
        for dep in deps[:12]:
            row = tk.Frame(self._deps_box, bg=PANEL, highlightbackground=PANEL2, highlightthickness=1)
            row.pack(fill="x", pady=2)
            dtitle = dep.get("title") or "（标题获取失败）"
            dlabs = [content.LOADER_LABELS.get(str(l).lower(), str(l)) for l in (dep.get("loaders") or [])]
            tk.Label(row, text=dtitle, font=(FONT, 9), fg=ACCENT, bg=PANEL, anchor="w").pack(
                side="left", padx=10, pady=5)
            if dlabs:
                tk.Label(row, text="[" + " / ".join(dlabs) + "]", font=(FONT, 8), fg=FG_DIM,
                         bg=PANEL).pack(side="left", padx=(6, 0))
            ttk.Button(row, text="查看", width=6,
                       command=lambda pid=dep.get("project_id", ""), ttl2=dtitle: self._open_dep(pid, ttl2)).pack(
                side="right", padx=8, pady=4)
            self._bind_row_click(row, lambda pid=dep.get("project_id", ""), ttl2=dtitle: self._open_dep(pid, ttl2))

    # ---------------------------------------------------------- 版本列表（可折叠的长条卡片）
    def _render_rows(self):
            for w in self._list_box.winfo_children():
                w.destroy()
            groups = list(self._groups) if self._filter == "全部" else [self._filter]
            groups = [g for g in groups if self._versions_in(g)]
            try:
                self._count_var.set(
                    f"共 {len(self.versions)} 个文件 · {len(self._groups)} 个游戏版本"
                    + ("" if self._filter == "全部" else f"（{self._filter}）"))
            except Exception:  # noqa: BLE001
                pass
            if not groups:
                msg = ("版本列表暂时加载失败（网关错误），返回重进即可重试"
                       if getattr(self, "_versions_failed", False) else "这个游戏版本没有可用文件")
                tk.Label(self._list_box, text=msg, font=(FONT, 9), fg=FG_DIM,
                         bg=BG, anchor="w").pack(fill="x", pady=8)
                return
            for gname in groups:
                vers = self._versions_in(gname)
                if gname == "远古版":
                    # 远古版也直接铺顶层长条（加载器 + 版本号），不再套「远古版」外层卡片
                    self._render_old_subs(self._list_box, vers)
                else:
                    # 现代版本不再套外层版本卡片，直接按加载器铺长条
                    self._render_loader_bars(self._list_box, vers, gname)

    # 加载器分组顺序：NeoForge / Forge / Fabric / Quilt / LiteLoader / 原版
    _LOADER_ORDER = ["neoforge", "forge", "fabric", "quilt", "liteloader", "vanilla"]

    @staticmethod
    def _gv_desc(gv):
        """版本号降序用的键：1.17.1 排在 1.17 前面"""
        try:
            k = (gv_sort_key(gv) + [0, 0, 0, 0])[:4]
            return tuple(-int(x) for x in k)
        except Exception:  # noqa: BLE001
            return (0,)

    def _bar_sort(self, k):
        lk = k[0]
        gv = k[2]
        order = self._LOADER_ORDER.index(lk) if lk in self._LOADER_ORDER else 99
        numeric = bool(re.match(r"^\d", str(gv)))
        # 和 PCL2 一样：先按游戏版本从新到旧，同一版本里再按 加载器 顺序
        # （NeoForge 1.21.11 / Fabric 1.21.11 / NeoForge 1.21.5……这样交错着排）
        return (0 if numeric else 1, self._gv_desc(gv), order)

    def _render_loader_bars(self, parent, vers, gname):
            """按「加载器 + 精确游戏版本」铺顶层长条：Fabric 1.17.1 / Fabric 1.17……
            一个文件支持多个小版本时，每个小版本里都列出来，不丢版本。"""
            by = {}
            for v in vers:
                gvs = [self._norm_gv(x) or str(x) for x in (v.get("game_versions") or [])
                       if self._is_gv(x)]
                # 只留属于当前这一段（分组名）的版本，避免同一个文件跑到别的版本段里重复出现
                keep = [g for g in gvs if self._group_name(g, self._drop, self._old_floor) == gname]
                gvs = sorted(set(keep), key=gv_sort_key, reverse=True) or [gname]
                # 一个文件同时支持多个加载器（CF 常见 Fabric+NeoForge）时，每个加载器各出一条长条，
                # 以前只取第一个，NeoForge 那几条会整段消失；加载器按「文件 + 这个游戏版本」判，
                # 没写标签的老文件才能落到该版本对应的加载器上，而不是单开一条「原版」
                for gv in gvs:
                    for lk, lab in self._loaders_of(v, gv):
                        by.setdefault((lk, lab, gv), []).append(v)
            for (lk, lab, gv) in sorted(by, key=self._bar_sort):
                files = by[(lk, lab, gv)]
                key = f"{gname}/{lk}/{gv}"
                open_ = key in self._expanded
                bar = tk.Frame(parent, bg=PANEL, highlightbackground=PANEL2, highlightthickness=1)
                bar.pack(fill="x", pady=3)
                tk.Label(bar, text=f"{lab} {gv}", font=(FONT, 11, "bold"), fg=FG, bg=PANEL, anchor="w").pack(
                    side="left", padx=(14, 0), pady=6)
                tk.Label(bar, text=f"{len(files)} 个文件", font=(FONT, 9), fg=FG_DIM, bg=PANEL).pack(
                    side="left", padx=(10, 0))
                tk.Label(bar, text="▲" if open_ else "▼", font=(FONT, 8), fg=FG_DIM, bg=PANEL).pack(
                    side="right", padx=(0, 14))
                self._bind_row_click(bar, lambda k=key: self._toggle_group(k))
                if not open_:
                    continue
                self._render_expanded(parent, files, lab, lk, only=gv)

    def _render_old_subs(self, parent, vers):
            """远古版直接铺顶层长条：加载器 + 版本号（Forge 1.11.2……），默认收起，点一下展开文件。"""
            floor = self._old_floor or 12
            subs = {}
            for v in vers:
                names = [self._norm_gv(x) or str(x) for x in (v.get("game_versions") or [])
                         if self._is_gv(x)]
                names = [nm for nm in names
                         if self._group_name(nm, True, floor) == "远古版"]
                names = sorted(set(names), key=gv_sort_key, reverse=True) or ["其他"]
                for nm in names:
                    for lk, lab in self._loaders_of(v, nm):
                        subs.setdefault((lk, lab, nm), []).append(v)
            keys = sorted(subs, key=self._bar_sort)
            for (lk, lab, nm) in keys:
                files = subs[(lk, lab, nm)]
                key = f"远古版/{lk}/{nm}"
                sub_open = key in self._expanded
                bar = tk.Frame(parent, bg=PANEL, highlightbackground=PANEL2, highlightthickness=1)
                bar.pack(fill="x", pady=3)
                tk.Label(bar, text=f"{lab} {nm}", font=(FONT, 11, "bold"), fg=FG, bg=PANEL, anchor="w").pack(
                    side="left", padx=(14, 0), pady=6)
                tk.Label(bar, text=f"{len(files)} 个文件", font=(FONT, 9), fg=FG_DIM, bg=PANEL).pack(
                    side="left", padx=(10, 0))
                tk.Label(bar, text="▲" if sub_open else "▼", font=(FONT, 8), fg=FG_DIM, bg=PANEL).pack(
                    side="right", padx=(0, 14))
                self._bind_row_click(bar, lambda k=key: self._toggle_group(k))
                if not sub_open:
                    continue
                self._render_expanded(parent, files, lab, lk, only=nm)

    # ---------------------------------------------------------- 展开体（前置 + 版本分节）
    @staticmethod
    def _mm_of(gv):
        """取 x.y 主次版本，用来把 1.17 / 1.17.1 的前置归到一起"""
        m = re.match(r"^(\d+)\.(\d+)", str(gv))
        return f"{m.group(1)}.{m.group(2)}" if m else str(gv)

    def _deps_for(self, lk, gv):
        """这个加载器 + 这个游戏版本真正需要的前置（Modrinth 的版本里带 dependency 信息）。
        上游数据里没写 game_versions/加载器（pairs 为空）的前置一律当通用前置显示，
        否则会表现为"明明有前置却一条都不显示"。"""
        mm = self._mm_of(gv)
        out = []
        seen = set()
        for d in (self.deps or []):
            pid = str(d.get("project_id") or "")
            if pid and pid in seen:
                continue
            pairs = d.get("pairs") or []
            if not pairs:
                out.append(d)
                if pid:
                    seen.add(pid)
                continue
            for pair in pairs:
                try:
                    g, ld = pair[0], str(pair[1]).lower()
                except Exception:  # noqa: BLE001
                    continue
                if ld == lk and (str(g) == str(gv) or self._mm_of(g) == mm):
                    out.append(d)
                    if pid:
                        seen.add(pid)
                    break
        return out

    def _render_expanded(self, parent, files, lab, lk, only=None):
        """展开一个长条：先给这个版本的前置资源，再列文件（版本已在长条标题上，不再套小标题）。"""
        box = tk.Frame(parent, bg=PANEL)
        box.pack(fill="x", padx=(14, 0), pady=(0, 4))
        gv = only
        if not gv:
            gvs = []
            for v in files:
                gvs += [self._norm_gv(x) or str(x) for x in (v.get("game_versions") or [])
                        if self._is_gv(x)]
            gv = sorted(set(gvs), key=gv_sort_key, reverse=True)[0] if gvs else "其他"
        self._render_dep_block(box, lk, gv)
        for v in files:
            self._render_file_row(box, v, gv=gv, lk=lk)

    def _render_dep_block(self, parent, lk, gv):
        """PCL2 那样的一小块「前置资源」：图标 + 名字 + 查看；没有前置就整块不画。"""
        deps = self._deps_for(lk, gv)
        if not deps:
            return
        wrap = tk.Frame(parent, bg=PANEL)
        wrap.pack(fill="x", pady=(4, 2))
        tk.Label(wrap, text="前置资源", font=(FONT, 9, "bold"), fg=WARN, bg=PANEL,
                 anchor="w").pack(fill="x")
        for dep in deps:
            row = tk.Frame(wrap, bg=PANEL2, highlightbackground=PANEL, highlightthickness=1)
            row.pack(fill="x", pady=1)
            title = dep.get("title") or "（标题获取失败）"
            ic = tk.Label(row, text="", bg=PANEL2, width=2, height=1)
            ic.pack(side="left", padx=(8, 6), pady=4)
            try:
                self.app._load_card_icon(dep.get("icon") or "", ic, (title[:1] or "?").upper())
            except Exception:  # noqa: BLE001
                ic.configure(text=(title[:1] or "?").upper())
            tk.Label(row, text=title, font=(FONT, 9), fg=ACCENT, bg=PANEL2, anchor="w").pack(
                side="left")
            ttk.Button(row, text="查看", width=6,
                       command=lambda pid=dep.get("project_id", ""), t=title,
                       s=dep.get("source", ""): self._open_dep(pid, t, s)).pack(
                side="right", padx=6, pady=3)
            # 整行点哪儿都能打开这个前置的详情（图标、名字、右侧空白都算），
            # 「查看」按钮保留自己的点击
            pid0 = dep.get("project_id", "")
            src0 = dep.get("source", "")

            def _bind_row(w, pid=pid0, t=title, s=src0):
                try:
                    w.configure(cursor="hand2")
                except Exception:  # noqa: BLE001
                    pass
                if not isinstance(w, (tk.Button, ttk.Button)):
                    try:
                        w.bind("<Button-1>", lambda e: self._open_dep(pid, t, s))
                    except Exception:  # noqa: BLE001
                        pass
                for c in w.winfo_children():
                    _bind_row(c)

            _bind_row(row)

    def _open_dep(self, pid, title="", source=""):
        """点前置的「查看」：开一个新详情窗口看那个前置项目。"""
        if not pid:
            return
        try:
            ContentDetail(self.top, self.app, self.key,
                          {"project_id": pid, "title": title or "前置资源",
                           "source": source or self.source})
        except Exception:  # noqa: BLE001
            pass
    def _render_file_row(self, parent, v, gv=None, lk=None):
            row = tk.Frame(parent, bg=PANEL2, highlightbackground=BG, highlightthickness=1)
            row.pack(fill="x", pady=1)
            bd = badge_widget(row, v.get("channel"), PANEL2)
            bd.pack(side="left", padx=(8, 8), pady=6)
            text = tk.Frame(row, bg=PANEL2)
            text.pack(side="left", fill="both", expand=True, pady=5)
            vn = v.get("version_number") or v.get("filename", "")
            tk.Label(text, text=vn, font=(FONT, 10), fg=FG, bg=PANEL2,
                     anchor="w").pack(fill="x")
            extra = [v.get("date", "")]
            if v.get("filename"):
                extra.append(str(v.get("filename")))
            if v.get("size"):
                extra.append(human_size(v.get("size")))
            tk.Label(text, text="  ·  ".join([x for x in extra if x]), font=(FONT, 8), fg=FG_DIM,
                     bg=PANEL2, anchor="w").pack(fill="x")
            # 落点目录已有同名文件：按钮置灰、标明原因，点了也不会下
            dup = None
            if gv:
                try:
                    dest_dir = self.app._content_dest_dir(self.key, gv, [lk] if lk else None)
                    dup = self.app._dup_target(dest_dir, v.get("filename", ""))
                except Exception:  # noqa: BLE001
                    dup = None
            if dup is not None:
                ttk.Button(row, text="下载", width=6, state="disabled").pack(side="right", padx=8)
                tk.Label(row, text="已有重名的文件无法下载", font=(FONT, 8), fg=FG_DIM,
                         bg=PANEL2).pack(side="right", padx=(0, 8))
            else:
                ttk.Button(row, text="下载", width=6,
                           command=lambda vv=v: self._dl(vv)).pack(side="right", padx=8)
                self._bind_row_click(row, lambda vv=v: self._dl(vv))
    def _toggle_group(self, g):
            if g in self._expanded:
                self._expanded.discard(g)
            else:
                self._expanded.add(g)
            self._render_rows()

    # ---------------------------------------------------------- 数据分组
    def _all_gvs(self):
        extra = [str(x) for x in (self.hit.get("versions") or [])] + \
                [str(x) for x in ((self.detail or {}).get("game_versions") or [])]
        s = {self._norm_gv(x) for v in self.versions for x in (v.get("game_versions") or []) if self._is_gv(x)}
        s |= {self._norm_gv(x) for x in extra if self._is_gv(x)}
        return sorted(s, key=self._gv_sort_key, reverse=True)

    def _gv_ok(self, v, g):
        return any(self._is_gv(x) and self._norm_gv(x) == g for x in (v.get("game_versions") or []))

    @staticmethod
    def _is_gv(g):
        # 只认 x.y 形式（1.20.1 / 26.4-snapshot-10 归一到大版本），周快照 20w45a 不进版本按钮
        return bool(re.match(r"^\d+\.\d+", str(g).strip()))

    def _loader_of(self, v):
        for l in (v.get("loaders") or []):
            lk = str(l).lower()
            if lk in KNOWN_LOADERS:
                return lk, content.LOADER_LABELS.get(lk, str(l))
        return "vanilla", "原版"

    def _loaders_of(self, v, gv=None):
        """这个文件在这个游戏版本下算哪些加载器。
        CF 的 gameVersions 里常同时写 Fabric 和 NeoForge，只取第一个会让另一个加载器
        那几条版本长条整段消失，所以先收全部显式标签；
        2019 年以前上传的老文件只有 "1.12.2" 这种游戏版本、没有任何加载器标签，
        这种要按同版本里别的文件兜底，不能直接算成「原版」。"""
        out, seen = [], set()
        for l in (v.get("loaders") or []):
            lk = str(l).lower()
            if lk in KNOWN_LOADERS and lk not in seen:
                seen.add(lk)
                out.append((lk, content.LOADER_LABELS.get(lk, str(l))))
        if out:
            return out
        near = [lk for lk in self._nearest_tagged(v, gv) if self._loader_ok_for_gv(lk, gv)]
        if near:
            return [(lk, content.LOADER_LABELS.get(lk, lk)) for lk in near]
        proj = [lk for lk in self._proj_loaders() if self._loader_ok_for_gv(lk, gv)]
        if proj:
            return [(lk, content.LOADER_LABELS.get(lk, lk)) for lk in proj]
        # 整个项目一个加载器标签都没有：模组（classId 6）至少是 Forge 时代的产物，
        # 资源包 / 数据包 / 光影本来就没有加载器概念，才真的是「原版」。
        try:
            is_mod = int((self.detail or {}).get("project_type") or 0) == 6
        except Exception:  # noqa: BLE001
            is_mod = False
        if is_mod:
            return [("forge", content.LOADER_LABELS.get("forge", "Forge"))]
        return [("vanilla", "原版")]

    @staticmethod
    def _date_ord(s):
        try:
            import datetime
            return datetime.date.fromisoformat(str(s)[:10]).toordinal()
        except Exception:  # noqa: BLE001
            return None

    @staticmethod
    def _loader_ok_for_gv(lk, gv):
        """加载器存在的时间下限：NeoForge 从 1.20.2 才有、Quilt 从 1.18.2、Fabric 从 1.14。
        兜底时先用这条把不可能的组合挡掉（否则 1.12.2 会被猜成 NeoForge）。"""
        if not gv:
            return True
        try:
            k = (gv_sort_key(gv) + [0, 0, 0])[:3]
        except Exception:  # noqa: BLE001
            return True
        floors = {"neoforge": [1, 20, 2], "quilt": [1, 18, 2], "fabric": [1, 14, 0]}
        floor = floors.get(lk)
        return True if floor is None else list(k) >= floor

    def _tag_index(self):
        """有加载器标签的文件按日期建索引：per_gv[游戏版本] = [(日期序号, [加载器...])]"""
        n = len(self.versions or [])
        cache = getattr(self, "_tag_index_cache", None)
        if cache is not None and cache[0] == n:
            return cache[1]
        per_gv, allf = {}, []
        for v in (self.versions or []):
            lds = [str(l).lower() for l in (v.get("loaders") or [])
                   if str(l).lower() in KNOWN_LOADERS]
            if not lds:
                continue
            d = self._date_ord(v.get("date"))
            allf.append((d, lds))
            for g in (v.get("game_versions") or []):
                gnorm = self._norm_gv(g) or str(g)
                per_gv.setdefault(gnorm, []).append((d, lds))
        idx = (per_gv, allf)
        self._tag_index_cache = (n, idx)
        return idx

    def _nearest_tagged(self, v, gv):
        """这个没有标签的文件，最可能属于哪个加载器：优先看同一游戏版本里日期最接近的
        有标签文件；同版本一个都没有，再看整个项目里日期最接近的那个。"""
        per_gv, allf = self._tag_index()
        cand = per_gv.get(self._norm_gv(gv)) or [] if gv else []
        if not cand:
            cand = allf
        if not cand:
            return []
        d0 = self._date_ord(v.get("date"))
        best, bd = [], None
        for d, lds in cand:
            if d0 is None or d is None:
                dist = 0
            else:
                dist = abs(d - d0)
            if bd is None or dist < bd:
                bd, best = dist, list(lds)
        return best

    def _proj_loaders(self):
        """整个项目里出现过的加载器（按 _LOADER_ORDER 排），给没有标签的老文件兜底。"""
        n = len(self.versions or [])
        cache = getattr(self, "_proj_loaders_cache", None)
        if cache is not None and cache[0] == n:
            return cache[1]
        got = []
        for v in (self.versions or []):
            for l in (v.get("loaders") or []):
                lk = str(l).lower()
                if lk in KNOWN_LOADERS and lk not in got:
                    got.append(lk)
        got.sort(key=lambda k: self._LOADER_ORDER.index(k) if k in self._LOADER_ORDER else 99)
        self._proj_loaders_cache = (n, got)
        return got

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























