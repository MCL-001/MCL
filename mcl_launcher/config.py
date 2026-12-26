# -*- coding: utf-8 -*-
"""MCL 启动器 - 配置读写"""
import json
import logging
import time
import uuid as uuid_mod
from pathlib import Path

from . import paths

log = logging.getLogger("mcl.config")

DEFAULT = {
    "firstRunDone": False,          # 首次 JDK 询问是否完成
    "account": {                   # 当前登录账号
        "type": "offline",         # offline / ms / yggdrasil
        "name": "Steve",
        "uuid": "",
        "token": "",
        "ms": {},                  # 微软账号数据(含 refresh_token)
        "ygg": {},                 # 第三方登录数据
    },
    "memoryAuto": True,            # 自动分配内存
    "memoryMB": 0,                 # 手动覆盖时的内存(MB)
    "versionIsolation": True,      # 版本隔离：存档放在 .minecraft\versions\<版本> 里
    "msClientId": "c36a9fb6-4f2a-41ff-90bd-ae7cc92031eb",
    "authServer": "https://littleskin.cn/api/yggdrasil",
    "curseforgeKey": "",
    "jvmArgs": "",                 # 额外 JVM 参数
    "resolution": "",              # 窗口分辨率，如 1920x1080
    "instances": [],               # 已安装的整合包实例
    "filters": {},                 # 各分栏搜索条件记忆(可选)
    "updateCheck": True,           # 启动时检查更新（update.json / GitHub）
    "updateUrl": "",               # 自定义更新清单 URL（update.json 直链）
    "ignoredUpdate": "",           # 玩家点过「忽略此版本」的构建/版本标记
    "gameUpdateCheck": True,       # 启动时检查 Minecraft 有没有新的正式版/快照
    "mcSeenRelease": "",           # 上次见到的官方最新正式版 id
    "mcSeenSnapshot": "",          # 上次见到的官方最新快照 id
    "ignoredMcVersion": "",        # 玩家点过「忽略此版本」的游戏版本 id
    "accentColor": "",             # 界面强调色（#rrggbb），空用默认绿
    "fgColor": "",                 # 字体（前景）颜色（#rrggbb），空用默认白
    "theme": "dark",               # 昼夜主题：dark=夜晚 / light=白天
    "mcpEnabled": False,           # 内置 MCP 服务（仅 127.0.0.1），默认关闭
    "mcpPort": 7319,               # MCP 端口
}


class Config:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.data = {}
        self.load()

    def load(self):
        d = dict(DEFAULT)
        try:
            if self.path.exists():
                with open(self.path, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                if isinstance(loaded, dict):
                    d.update(loaded)
        except Exception as e:  # noqa: BLE001
            log.warning("配置读取失败，使用默认值: %s", e)
        # 旧版微软登录 Client ID 已失效，自动迁移到可用 ID
        if d.get("msClientId") == "00000000402b5328":
            d["msClientId"] = "c36a9fb6-4f2a-41ff-90bd-ae7cc92031eb"
        # 这两个提醒开关已锁定为开启，旧配置里的关闭值一并强制纠正
        d["updateCheck"] = True
        d["gameUpdateCheck"] = True
        self.data = d

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=2)
        tmp.replace(self.path)

    def get(self, key, default=None):
        return self.data.get(key, default)

    def set(self, key, value):
        self.data[key] = value


def offline_uuid(name: str) -> str:
    """复刻 Java UUID.nameUUIDFromBytes(("OfflinePlayer:"+name).getBytes())"""
    import hashlib
    raw = hashlib.md5(("OfflinePlayer:" + name).encode("utf-8")).digest()
    u = uuid_mod.UUID(bytes=raw)
    return str(u)


def make_offline_account(name: str) -> dict:
    return {
        "type": "offline",
        "name": name,
        "uuid": offline_uuid(name),
        "token": "0",
        "ms": {},
        "ygg": {},
    }


def resolve_uuid(u: str) -> str:
    u = u.replace("-", "")
    if len(u) != 32:
        return u
    return "-".join([u[0:8], u[8:12], u[12:16], u[16:20], u[20:32]])
