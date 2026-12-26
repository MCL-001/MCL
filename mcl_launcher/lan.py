# -*- coding: utf-8 -*-
"""MCL 内置联机大厅

启动器自带 Terracotta（陶瓦联机）内核（未经修改的官方二进制，AGPL-3.0，
Copyright (c) Burning_TNT），通过它的本地 HTTP 接口（127.0.0.1 随机端口）
在启动器界面里直接建房 / 加入，不打开浏览器。
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

from . import paths

import tkinter as tk

CREATE_NO_WINDOW = 0x08000000

STATE_TEXT = {
    "waiting": "待机中",
    "host-scanning": "正在扫描本机 Minecraft 端口…",
    "host-starting": "正在创建房间…",
    "host-ok": "房间已就绪",
    "guest-connecting": "正在连接房主…",
    "guest-starting": "正在建立 P2P 连接…",
    "guest-ok": "已加入房间",
    "exception": "出错了",
}
EXCEPTION_TEXT = {
    0: "无法连接房主：房间已关闭或网络不稳定",
    1: "与房主的连接中断",
    2: "加入方联机内核崩溃",
    3: "房主联机内核崩溃",
    4: "房主退出了存档，房间已自动关闭",
    5: "联机内核协议错误",
}
DIFFICULTY_TEXT = {"EASIEST": "很顺畅", "SIMPLE": "顺畅", "MEDIUM": "一般", "TOUGH": "较吃力", "UNKNOWN": "未知"}


def _core_name():
    return "terracotta.exe" if os.name == "nt" else "terracotta"


def _bundled_dir():
    """打包后在 _MEIPASS/assets/terracotta；源码运行时在包目录。"""
    cands = []
    if getattr(sys, "frozen", False):
        cands.append(Path(getattr(sys, "_MEIPASS", "")) / "assets" / "terracotta")
    here = Path(__file__).resolve().parent
    cands.append(here / "assets" / "terracotta")
    cands.append(here.parent / "assets" / "terracotta")
    for c in cands:
        if (c / _core_name()).exists():
            return c
    return None


def _stable_dir() -> Path:
    """固定目录：exe 旁边的 MCL/assets/terracotta，路径长期不变。"""
    return paths.mcl_dir() / "assets" / "terracotta"


def find_core():
    """返回固定目录下的联机内核；首次启动把内置组件复制过去。

    单文件打包每次都解压到新的 _MEI 临时目录，路径会变，Windows 防火墙
    记住的放行规则对不上，导致每次弹窗。复制到固定目录后路径长期不变，
    规则只需允许一次。
    """
    src = _bundled_dir()
    if src is None:
        return None
    dst = _stable_dir()
    try:
        dst.mkdir(parents=True, exist_ok=True)
        for name in os.listdir(src):
            s = src / name
            d = dst / name
            if s.is_file() and (not d.exists() or d.stat().st_size != s.stat().st_size):
                shutil.copy2(s, d)
        exe = dst / _core_name()
        if exe.exists():
            return str(exe)
    except Exception:  # noqa: BLE001
        pass
    fallback = src / _core_name()
    return str(fallback) if fallback.exists() else None


def _ensure_firewall_rule(exe: str) -> None:
    """Windows：有权限时预置「专用网络」放行规则；无权限则跳过，
    由用户在弹窗里点一次允许（固定路径下之后不会再问）。"""
    if os.name != "nt" or not exe:
        return
    try:
        import ctypes
        if not ctypes.windll.shell32.IsUserAnAdmin():
            return
        rule_name = "MCL Terracotta"
        show = subprocess.run(
            ["netsh", "advfirewall", "firewall", "show", "rule", f"name={rule_name}"],
            capture_output=True, text=True, creationflags=CREATE_NO_WINDOW)
        if show.returncode == 0 and rule_name in (show.stdout or ""):
            return
        subprocess.run(
            ["netsh", "advfirewall", "firewall", "add", "rule",
             f"name={rule_name}", "dir=in", "action=allow",
             f"program={exe}", "enable=yes", "profile=private"],
            capture_output=True, text=True, creationflags=CREATE_NO_WINDOW)
    except Exception:  # noqa: BLE001
        pass


def _lock_port():
    lock = Path(tempfile.gettempdir()) / "terracotta" / "terracotta.lock"
    try:
        raw = lock.read_bytes()[:2]
        return int.from_bytes(raw, "big")
    except Exception:  # noqa: BLE001
        return None


def _probe(port, timeout=1.5):
    """确认端口上真的跑着联机内核（锁文件可能是上次崩溃留下的）。"""
    if not port:
        return False
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/meta", timeout=timeout) as r:
            json.loads(r.read().decode("utf-8", "replace") or "{}")
            return True
    except Exception:  # noqa: BLE001
        return False


class Core:
    """对内置联机内核的薄封装。"""

    def __init__(self):
        self.port = None
        self.error = ""

    def start(self, timeout=12):
        if self.port:
            return True
        port = _lock_port()
        if port and _probe(port):
            self.port = port
            return True
        if port:
            # 锁文件是上一次异常退出留下的，清掉后重新拉起
            try:
                (Path(tempfile.gettempdir()) / "terracotta" / "terracotta.lock").unlink()
            except Exception:  # noqa: BLE001
                pass
        exe = find_core()
        if not exe:
            self.error = "找不到内置联机组件（assets/terracotta）"
            return False
        _ensure_firewall_rule(exe)
        pf = Path(tempfile.gettempdir()) / "mcl_terracotta_port.json"
        try:
            pf.unlink()
        except Exception:  # noqa: BLE001
            pass
        try:
            subprocess.Popen([exe, "--hmcl", str(pf)], cwd=str(Path(exe).parent),
                             creationflags=CREATE_NO_WINDOW if os.name == "nt" else 0,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception as e:  # noqa: BLE001
            self.error = f"联机组件启动失败：{e}"
            return False
        t0 = time.time()
        while time.time() - t0 < timeout:
            candidate = None
            try:
                if pf.exists():
                    candidate = int(json.loads(pf.read_text(encoding="utf-8"))["port"])
            except Exception:  # noqa: BLE001
                candidate = None
            candidate = candidate or _lock_port()
            if candidate and _probe(candidate):
                self.port = candidate
                return True
            time.sleep(0.25)
        self.error = "联机组件启动超时"
        return False

    def get(self, path, **params):
        if not self.port:
            return None
        url = f"http://127.0.0.1:{self.port}{path}"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        try:
            with urllib.request.urlopen(url, timeout=3) as r:
                body = r.read().decode("utf-8", "replace")
                return json.loads(body) if body.strip() else {}
        except Exception as e:  # noqa: BLE001
            self.error = str(e)
            return None

    def state(self):
        return self.get("/state")

    def host(self, name):
        return self.get("/state/scanning", player=name)

    def join(self, room, name):
        return self.get("/state/guesting", room=room, player=name)

    def reset(self):
        return self.get("/state/ide")

    def quit(self):
        self.get("/panic", peaceful="true")
        self.port = None


class LanPanel:
    """联机大厅页（挂到主窗口的 pagebox 里）。"""

    def __init__(self, app, parent):
        self.app = app
        self.core = Core()
        self.last_index = -1
        self.room = ""
        self.starting = False
        self._build(parent)
        parent.after(200, self._boot)

    # ---------- 界面
    def _build(self, f):
        head = tk.Frame(f, bg="#16181d")
        head.pack(fill="x", padx=16, pady=(14, 6))
        tk.Label(head, text="联机大厅", font=("Microsoft YaHei UI", 15, "bold"),
                 fg="#e8eaed", bg="#16181d").pack(side="left")
        tk.Label(head, text="内置陶瓦联机 · Terracotta v0.4.2 · AGPL-3.0 · Burning_TNT",
                 font=("Microsoft YaHei UI", 9), fg="#9aa4b0", bg="#16181d").pack(side="left", padx=(10, 0), pady=(4, 0))
        self.status_var = tk.StringVar(value="正在启动联机组件…")
        tk.Label(f, textvariable=self.status_var, font=("Microsoft YaHei UI", 10),
                 fg="#9aa4b0", bg="#16181d", anchor="w", justify="left").pack(fill="x", padx=16)

        # 邀请码
        card = tk.Frame(f, bg="#20242c", padx=16, pady=12)
        card.pack(fill="x", padx=16, pady=(10, 8))
        tk.Label(card, text="房间邀请码", font=("Microsoft YaHei UI", 9), fg="#9aa4b0", bg="#20242c").pack(anchor="w")
        row = tk.Frame(card, bg="#20242c")
        row.pack(fill="x", pady=(2, 0))
        self.room_var = tk.StringVar(value="—")
        tk.Label(row, textvariable=self.room_var, font=("Consolas", 16, "bold"),
                 fg="#3fb950", bg="#20242c").pack(side="left")
        tk.Button(row, text="复制", font=("Microsoft YaHei UI", 9), bg="#262b34", fg="#e8eaed",
                  relief="flat", padx=10, command=self._copy_room).pack(side="left", padx=(12, 0))

        # 成员
        tk.Label(f, text="房间里的人", font=("Microsoft YaHei UI", 9), fg="#9aa4b0", bg="#16181d").pack(anchor="w", padx=18)
        self.members = tk.Listbox(f, height=5, bg="#20242c", fg="#e8eaed", relief="flat",
                                  highlightthickness=0, font=("Microsoft YaHei UI", 10))
        self.members.pack(fill="both", expand=True, padx=16, pady=(2, 8))

        # 操作
        ops = tk.Frame(f, bg="#16181d")
        ops.pack(fill="x", padx=16, pady=(0, 6))
        tk.Button(ops, text="创建房间（当房主）", font=("Microsoft YaHei UI", 10), bg="#2ea043", fg="#ffffff",
                  relief="flat", padx=14, pady=6, command=self._host).pack(side="left")
        tk.Label(ops, text="邀请码", font=("Microsoft YaHei UI", 10), fg="#e8eaed", bg="#16181d").pack(side="left", padx=(18, 6))
        self.code_var = tk.StringVar()
        ent = tk.Entry(ops, textvariable=self.code_var, font=("Consolas", 11), width=28, relief="flat",
                       bg="#2a3038", fg="#e8eaed", insertbackground="#e8eaed")
        ent.pack(side="left", ipady=4)
        ent.bind("<Return>", lambda e: self._join())
        tk.Button(ops, text="加入（当房客）", font=("Microsoft YaHei UI", 10), bg="#262b34", fg="#e8eaed",
                  relief="flat", padx=14, pady=6, command=self._join).pack(side="left", padx=(8, 0))
        tk.Button(ops, text="返回待机", font=("Microsoft YaHei UI", 9), bg="#262b34", fg="#9aa4b0",
                  relief="flat", padx=10, pady=5, command=self._reset).pack(side="right")

        tk.Label(f, text="房主：先进存档 → Esc → 对局域网开放，再点上面的「创建房间」，把邀请码发给朋友。\n"
                         "房客：填邀请码点「加入」，连上后游戏「多人游戏」列表里会直接出现房间。\n"
                         "联机走 P2P 直连，不需要公网 IP 和端口映射；连接质量取决于双方网络。",
                 font=("Microsoft YaHei UI", 9), fg="#9aa4b0", bg="#16181d", justify="left", anchor="w").pack(
            fill="x", padx=18, pady=(0, 12))

    # ---------- 行为
    def _boot(self):
        def work():
            ok = self.core.start()
            self.app.root.after(0, lambda: self._on_boot(ok))
        threading.Thread(target=work, daemon=True).start()

    def _on_boot(self, ok):
        if ok:
            self.status_var.set("联机组件已就绪，可以创建或加入房间。")
            self.last_index = -1
            self._poll()
        else:
            self.status_var.set(self.core.error or "联机组件不可用")

    def _poll(self):
        st = self.core.state()
        if st:
            idx = st.get("index", 0)
            if idx != self.last_index:
                self.last_index = idx
                self._render(st)
        self.app.root.after(800, self._poll)

    def _render(self, st):
        state = st.get("state", "")
        self.room = st.get("room", "") or ""
        self.room_var.set(self.room or "—")
        text = STATE_TEXT.get(state, state or "未知")
        if state == "host-scanning":
            text += "（房主需已进存档并对局域网开放）"
        if state == "guest-starting" and st.get("difficulty"):
            text += f"（网络难度：{DIFFICULTY_TEXT.get(st['difficulty'], st['difficulty'])}）"
        if state == "guest-ok" and st.get("url"):
            text += f"　直连地址：{st['url']}"
        if state == "exception":
            text = "出错了：" + EXCEPTION_TEXT.get(st.get("type"), f"未知错误({st.get('type')})")
        self.status_var.set(text)
        self.members.delete(0, tk.END)
        for p in st.get("profiles") or []:
            kind = {"HOST": "房主", "LOCAL": "本机", "GUEST": "加入"}.get(p.get("kind", ""), p.get("kind", ""))
            self.members.insert(tk.END, f"{kind}　{p.get('name', '')}")

    def _name(self):
        acc = self.app.cfg.get("account", {}) or {}
        return acc.get("name") or "MCL 玩家"

    def _host(self):
        if not self.core.port:
            self.status_var.set("联机组件还没就绪")
            return
        self.core.host(self._name())
        self.status_var.set("已请求开房：请确认游戏里已对局域网开放…")

    def _join(self):
        code = (self.code_var.get() or "").strip()
        if not code:
            self.status_var.set("先填邀请码，例如 U/XXXX-XXXX-XXXX-XXXX")
            return
        if not self.core.port:
            self.status_var.set("联机组件还没就绪")
            return
        self.core.join(code, self._name())
        self.status_var.set("正在加入…")

    def _reset(self):
        self.core.reset()
        self.last_index = -1
        self.status_var.set("已返回待机")

    def _copy_room(self):
        if not self.room:
            return
        try:
            self.app.root.clipboard_clear()
            self.app.root.clipboard_append(self.room)
            self.status_var.set("邀请码已复制到剪贴板")
        except Exception:  # noqa: BLE001
            pass
