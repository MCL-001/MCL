# -*- coding: utf-8 -*-
"""MCL 内置 MCP 服务（JSON-RPC 2.0 over HTTP，仅监听 127.0.0.1）。

让 Claude Desktop / Cursor / 各类 vibe-coding 工具通过 HTTP POST 调用启动器的
模组搜索、项目详情、版本列表、下载、本地实例与游戏版本清单等功能。

协议极简：
    POST /mcp  body: {"jsonrpc":"2.0","id":1,"method":"tools/call","params":{...}}
    GET  /health     → {"ok": true, "port": ..., "tools": n}
    GET  /tools      → 工具清单（JSON）

只绑定回环地址，不对外网暴露；下载类工具在请求线程内同步执行，返回落盘路径。
"""
import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import config as mclconfig, content, install, manifest as mf, moddeps, paths

log = logging.getLogger("mcl.mcp")

DEFAULT_PORT = 7319

# 工具输入 schema（JSON Schema 子集，供客户端生成表单 / 参数提示）
TOOLS = [
    {
        "name": "search_content",
        "description": "搜索 Modrinth / CurseForge 上的模组、整合包、数据包、资源包、光影。",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "搜索关键词（支持中文别名）"},
                "type": {"type": "string", "enum": ["mod", "modpack", "datapack", "resourcepack", "shader"], "default": "mod"},
                "game_version": {"type": "string", "description": "限定游戏版本，如 1.21.1，留空不限"},
                "loaders": {"type": "array", "items": {"type": "string"}, "description": "加载器过滤：forge/fabric/neoforge/quilt/optifine/iris/liteloader"},
                "source": {"type": "string", "enum": ["auto", "modrinth", "curseforge"], "default": "auto"},
                "limit": {"type": "integer", "default": 20},
            },
            "required": ["query"],
        },
    },
    {
        "name": "project_detail",
        "description": "获取某个项目的详情（简介、下载量、图标、链接等）。",
        "parameters": {
            "type": "object",
            "properties": {
                "project_id": {"type": "string"},
                "source": {"type": "string", "enum": ["modrinth", "curseforge"], "default": "modrinth"},
            },
            "required": ["project_id"],
        },
    },
    {
        "name": "project_versions",
        "description": "列出某个项目的可下载版本（文件名、游戏版本、加载器、版本号）。",
        "parameters": {
            "type": "object",
            "properties": {
                "project_id": {"type": "string"},
                "source": {"type": "string", "enum": ["modrinth", "curseforge"], "default": "modrinth"},
                "game_version": {"type": "string"},
                "loader": {"type": "string"},
            },
            "required": ["project_id"],
        },
    },
    {
        "name": "download_content",
        "description": "把项目的最新匹配版本下载到本地实例目录（模组/资源包/光影/数据包/整合包）。",
        "parameters": {
            "type": "object",
            "properties": {
                "project_id": {"type": "string"},
                "source": {"type": "string", "enum": ["modrinth", "curseforge"], "default": "modrinth"},
                "type": {"type": "string", "enum": ["mod", "modpack", "datapack", "resourcepack", "shader"], "default": "mod"},
                "game_version": {"type": "string"},
                "loaders": {"type": "array", "items": {"type": "string"}},
                "version": {"type": "string", "description": "指定本地实例版本 id（版本隔离用），留空装到全局目录"},
                "dest_dir": {"type": "string", "description": "自定义下载目录，覆盖默认分类目录"},
                "isolate": {"type": "boolean", "default": True},
            },
            "required": ["project_id"],
        },
    },
    {
        "name": "list_instances",
        "description": "列出本机已安装的游戏实例（版本 id、加载器、游戏版本、目录）。",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "list_game_versions",
        "description": "列出官方版本清单（release / snapshot / old / april 分组）。",
        "parameters": {
            "type": "object",
            "properties": {
                "tab": {"type": "string", "enum": ["release", "snapshot", "old", "april"], "default": "release"},
                "limit": {"type": "integer", "default": 60},
            },
        },
    },
    {
        "name": "download_game_version",
        "description": "下载并安装一个官方游戏版本（原版 / 自动补全库与资源）。",
        "parameters": {
            "type": "object",
            "properties": {"vid": {"type": "string", "description": "版本 id，如 1.21.1"}},
            "required": ["vid"],
        },
    },
    {
        "name": "list_instance_mods",
        "description": "列出某个实例 mods 目录下已安装的模组文件。",
        "parameters": {
            "type": "object",
            "properties": {"instance_id": {"type": "string"}},
            "required": ["instance_id"],
        },
    },
]


def _cfg():
    return mclconfig.Config(paths.config_path())


def _cf_key() -> str:
    return _cfg().get("curseforgeKey", "") or ""


# ---------------------------------------------------------------- 工具实现

def _t_search(args: dict) -> list:
    query = (args.get("query") or "").strip()
    if not query:
        raise ValueError("query 不能为空")
    ptype = args.get("type") or "mod"
    gv = [args["game_version"]] if args.get("game_version") else None
    loaders = args.get("loaders") or None
    source = args.get("source") or "auto"
    limit = int(args.get("limit") or 20)
    out = []
    if source in ("auto", "modrinth"):
        try:
            out.extend(content.modrinth_search(query, ptype, game_versions=gv,
                                               loaders=loaders, limit=limit))
        except Exception as e:  # noqa: BLE001
            log.warning("MCP Modrinth 搜索失败: %s", e)
            if source == "modrinth":
                raise
    if source in ("auto", "curseforge"):
        try:
            out.extend(content.curse_search(_cf_key(), query, ptype,
                                            game_version=args.get("game_version") or "",
                                            limit=limit))
        except Exception as e:  # noqa: BLE001
            log.warning("MCP CurseForge 搜索失败: %s", e)
            if source == "curseforge":
                raise
    return out[:limit]


def _t_detail(args: dict) -> dict:
    pid = str(args["project_id"])
    source = args.get("source") or "modrinth"
    if source == "curseforge":
        return content.curseforge_project_detail(_cf_key(), pid)
    return content.modrinth_project_detail(pid)


def _t_versions(args: dict) -> list:
    pid = str(args["project_id"])
    source = args.get("source") or "modrinth"
    gv = args.get("game_version")
    loader = args.get("loader")
    if source == "curseforge":
        rows = content.curseforge_project_versions(_cf_key(), pid)
        if gv:
            rows = [r for r in rows if gv in (r.get("game_versions") or [])]
        if loader:
            rows = [r for r in rows if loader in (r.get("loaders") or [])]
        return rows
    rows = content.modrinth_project_versions(pid)
    if gv:
        rows = [r for r in rows if gv in (r.get("game_versions") or [])]
    if loader:
        rows = [r for r in rows if loader in (r.get("loaders") or [])]
    return rows


def _t_download(args: dict) -> dict:
    pid = str(args["project_id"])
    source = args.get("source") or "modrinth"
    ptype = args.get("type") or "mod"
    gv = [args["game_version"]] if args.get("game_version") else None
    loaders = args.get("loaders") or None
    version = args.get("version") or None
    dest_dir = args.get("dest_dir") or None
    isolate = bool(args.get("isolate", True))
    hit = {"project_id": pid}
    if source == "curseforge":
        dest = content.curse_download(_cf_key(), hit, ptype, dest_dir=dest_dir,
                                      version=version, isolate=isolate)
    else:
        dest = content.download_content(hit, ptype, game_versions=gv, loaders=loaders,
                                        dest_dir=dest_dir, version=version, isolate=isolate)
    return {"path": str(dest), "source": source, "project_id": pid}


def _t_instances(_args: dict = None) -> list:
    out = []
    vdir = paths.versions_dir()
    try:
        dirs = [p for p in vdir.iterdir() if p.is_dir()]
    except OSError:
        return out
    for d in dirs:
        vid = d.name
        vj = install.load_local_json(vid) or {}
        loader = moddeps.detect_loader(vj) if vj else ""
        mcver = moddeps.mc_version_of(vj, vid) if vj else ""
        out.append({
            "instance_id": vid,
            "loader": loader,
            "game_version": mcver,
            "dir": str(d),
            "has_json": bool(vj),
        })
    return out


def _t_game_versions(args: dict) -> list:
    man = mf.fetch_manifest()
    tab = args.get("tab") or "release"
    limit = int(args.get("limit") or 60)
    rows = mf.versions_by_tab(man, tab)
    return [{"id": v.get("id"), "type": v.get("type"), "url": v.get("url")}
            for v in rows[:limit]]


def _t_download_version(args: dict) -> dict:
    vid = (args.get("vid") or "").strip()
    if not vid:
        raise ValueError("vid 不能为空")
    man = mf.fetch_manifest()
    entry = next((v for v in man.get("versions", []) if v.get("id") == vid), None)
    if not entry:
        raise ValueError(f"清单中找不到版本 {vid}")
    vj = install.get_version_json(entry)
    install.ensure_version(vj, lambda m, d=None, t=None: None)
    return {"instance_id": vid, "dir": str(paths.version_game_dir(vid))}


def _t_instance_mods(args: dict) -> list:
    vid = str(args["instance_id"])
    d = paths.version_game_dir(vid) / "mods"
    if not d.is_dir():
        d = paths.game_dir() / "mods"
    out = []
    try:
        for p in sorted(d.iterdir()):
            if p.is_file() and p.suffix.lower() == ".jar":
                out.append({"file": p.name, "path": str(p), "size": p.stat().st_size})
    except OSError:
        pass
    return out


HANDLERS = {
    "search_content": _t_search,
    "project_detail": _t_detail,
    "project_versions": _t_versions,
    "download_content": _t_download,
    "list_instances": _t_instances,
    "list_game_versions": _t_game_versions,
    "download_game_version": _t_download_version,
    "list_instance_mods": _t_instance_mods,
}


# ---------------------------------------------------------------- HTTP 服务

class _Handler(BaseHTTPRequestHandler):
    server_version = "MCL-MCP/1.0"

    def log_message(self, fmt, *args):  # 静默访问日志，避免刷屏
        log.debug("MCP HTTP: %s", fmt % args)

    def _send(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self._send(204, {})

    def do_GET(self):
        parsed = urllib_parse(self.path)
        if parsed.path in ("/health", "/"):
            self._send(200, {"ok": True, "port": self.server.mcp_port,
                              "tools": len(TOOLS)})
        elif parsed.path == "/tools":
            self._send(200, {"tools": TOOLS})
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self):
        parsed = urllib_parse(self.path)
        if parsed.path != "/mcp":
            self._send(404, {"error": "not found"})
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b"{}"
            req = json.loads(raw.decode("utf-8") or "{}")
        except Exception as e:  # noqa: BLE001
            self._send(400, {"jsonrpc": "2.0", "error": {"code": -32700, "message": f"无效的 JSON: {e}"}})
            return

        rid = req.get("id")
        method = req.get("method")
        params = req.get("params") or {}

        if method == "initialize":
            self._send(200, {"jsonrpc": "2.0", "id": rid, "result": {
                "server": {"name": "MCL", "title": "MCL 启动器 MCP"},
                "capabilities": {"tools": {}},
            }})
            return
        if method == "tools/list":
            self._send(200, {"jsonrpc": "2.0", "id": rid, "result": {"tools": TOOLS}})
            return
        if method == "tools/call":
            name = params.get("name") or req.get("name")
            args = params.get("arguments") or {}
            handler = HANDLERS.get(name)
            if not handler:
                self._send(200, {"jsonrpc": "2.0", "id": rid,
                                  "error": {"code": -32601, "message": f"未知工具: {name}"}})
                return
            try:
                result = handler(args)
                self._send(200, {"jsonrpc": "2.0", "id": rid, "result": {
                    "content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}],
                    "structured": result,
                }})
            except Exception as e:  # noqa: BLE001
                log.exception("MCP 工具 %s 执行失败", name)
                self._send(200, {"jsonrpc": "2.0", "id": rid, "error": {
                    "code": -32000, "message": f"{type(e).__name__}: {e}"}})
            return
        self._send(200, {"jsonrpc": "2.0", "id": rid,
                          "error": {"code": -32601, "message": f"未知方法: {method}"}})


def urllib_parse(path: str):
    from urllib.parse import urlparse
    return urlparse(path)


class MCPServer:
    """后台线程里跑的本地 MCP HTTP 服务。"""

    def __init__(self):
        self._httpd = None
        self._thread = None
        self._port = 0
        self._lock = threading.Lock()

    @property
    def port(self) -> int:
        return self._port

    def is_running(self) -> bool:
        return self._httpd is not None

    def start(self, port: int = DEFAULT_PORT) -> int:
        with self._lock:
            if self._httpd is not None:
                return self._port
            httpd = ThreadingHTTPServer(("127.0.0.1", int(port)), _Handler)
            httpd.mcp_port = int(port)
            self._httpd = httpd
            self._port = int(port)
            self._thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            self._thread.start()
            log.info("MCP 服务已启动: http://127.0.0.1:%d/mcp", port)
            return self._port

    def stop(self) -> None:
        with self._lock:
            if self._httpd is None:
                return
            try:
                self._httpd.shutdown()
                self._httpd.server_close()
            except Exception:  # noqa: BLE001
                pass
            self._httpd = None
            self._thread = None
            self._port = 0
            log.info("MCP 服务已停止")


# 进程级单例，供 UI 开关接线
_server = MCPServer()


def instance() -> MCPServer:
    return _server


def configured_port() -> int:
    try:
        p = int(_cfg().get("mcpPort") or DEFAULT_PORT)
        return p if 1024 <= p <= 65535 else DEFAULT_PORT
    except Exception:  # noqa: BLE001
        return DEFAULT_PORT
