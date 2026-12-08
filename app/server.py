"""web-hub 的本地 HTTP 服务：静态页面 + JSON 接口。

只用 Python 标准库，双击启动不需要额外安装 Web 框架。
服务默认只绑定 127.0.0.1，不对外网开放。
"""
from __future__ import annotations

import json
import mimetypes
import re
import subprocess
import sys
import threading
import time
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Optional

from . import paths
from .config import load_config, providers, quick_tool_status, save_config, tool_status
from .discovery import cached_scan, lan_ip, scan, visible_services
from .store import store
from .tunnels import TunnelError, ensure_cloudflared, existing_exposures, manager

VERSION = "1.0.0"


def _json_bytes(data: Any, status: int = 200) -> tuple[int, bytes]:
    return status, json.dumps(data, ensure_ascii=False).encode("utf-8")


class Handler(BaseHTTPRequestHandler):
    """处理所有页面和接口请求。"""

    server_version = "WebHub/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        """不向控制台刷访问日志。"""
        return

    # ------------------------------------------------------------ 响应工具
    def _send(self, status: int, body: bytes, content_type: str = "application/json; charset=utf-8") -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _send_json(self, data: Any, status: int = 200) -> None:
        code, body = _json_bytes(data, status)
        self._send(code, body)

    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > 1024 * 1024:
            return {}
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
            return data if isinstance(data, dict) else {}
        except (ValueError, UnicodeDecodeError):
            return {}

    # ------------------------------------------------------------ 路由
    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)
        try:
            if path == "/api/health":
                self._send_json({"ok": True, "name": "WebHub", "version": VERSION, "time": time.time()})
            elif path == "/api/overview":
                self._overview()
            elif path == "/api/services":
                force = query.get("refresh", ["0"])[0] == "1"
                include_all = query.get("all", ["0"])[0] == "1"
                self._services(force, include_all)
            elif path == "/api/providers":
                tools = tool_status()
                self._send_json({"ok": True, "providers": providers(tools), "tools": tools})
            elif re.fullmatch(r"/api/providers/[\w-]+/status", path):
                self._provider_status(path.split("/")[3])
            elif path == "/api/tunnels":
                self._send_json({"ok": True, "tunnels": manager.active(), "existing": existing_exposures()})
            elif re.fullmatch(r"/api/tunnels/[\w-]+", path):
                session = store.get(path.rsplit("/", 1)[-1])
                if not session:
                    self._send_json({"ok": False, "message": "找不到这条通道。"}, 404)
                else:
                    self._send_json({"ok": True, "tunnel": session.to_dict()})
            elif path == "/api/config":
                tools = tool_status(force=True)
                self._send_json({
                    "ok": True,
                    "config": load_config(),
                    "tools": tools,
                    "providers": providers(tools),
                    "data_dir": str(paths.data_dir()),
                })
            elif path == "/api/events":
                limit = min(200, int(query.get("limit", ["60"])[0] or 60))
                self._send_json({"ok": True, "events": store.events(limit)})
            elif path == "/api/existing":
                self._send_json({"ok": True, "existing": existing_exposures()})
            elif path == "/api/healthz":
                self._send_json({"ok": True})
            else:
                self._static(path)
        except Exception as exc:  # 兜底，避免连接被直接掐断
            self._send_json({"ok": False, "message": f"服务内部出错：{exc}"}, 500)

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        try:
            if path == "/api/services/refresh":
                self._services(True, False)
            elif path == "/api/tunnels":
                self._start_tunnel()
            elif re.fullmatch(r"/api/tunnels/[\w-]+/stop", path):
                session_id = path.split("/")[3]
                session = manager.stop(session_id)
                self._send_json({"ok": True, "tunnel": session.to_dict()})
            elif path == "/api/config/ignore":
                self._toggle_ignore()
            elif path == "/api/config/test":
                tools = tool_status(force=True)
                self._send_json({"ok": True, "tools": tools, "providers": providers(tools)})
            elif re.fullmatch(r"/api/providers/[\w-]+/prepare", path):
                self._prepare_provider(path.split("/")[3])
            else:
                self._send_json({"ok": False, "message": "接口不存在。"}, 404)
        except TunnelError as exc:
            self._send_json({"ok": False, "message": exc.message, "hint": exc.hint}, 400)
        except Exception as exc:
            self._send_json({"ok": False, "message": f"操作失败：{exc}", "hint": "稍后再试，或查看专业视图里的事件记录。"}, 500)

    def do_PUT(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path != "/api/config":
            self._send_json({"ok": False, "message": "接口不存在。"}, 404)
            return
        try:
            payload = self._read_json()
            patch: dict[str, Any] = {}
            if "default_provider" in payload:
                patch["default_provider"] = str(payload["default_provider"])
            if "refresh_seconds" in payload:
                value = int(payload["refresh_seconds"])
                if not 3 <= value <= 60:
                    raise TunnelError("刷新间隔需要在 3 到 60 秒之间。")
                patch["refresh_seconds"] = value
            if "first_run" in payload:
                patch["first_run"] = bool(payload["first_run"])
            if "advanced" in payload and isinstance(payload["advanced"], dict):
                patch["advanced"] = {key: str(value) for key, value in payload["advanced"].items()}
            if "port" in payload:
                value = int(payload["port"])
                if not 1024 <= value <= 65535:
                    raise TunnelError("管理台端口需要在 1024 到 65535 之间。")
                patch["port"] = value
            config = save_config(patch)
            self._send_json({"ok": True, "config": config, "note": "端口修改需要重启后生效。"})
        except TunnelError as exc:
            self._send_json({"ok": False, "message": exc.message}, 400)
        except Exception as exc:
            self._send_json({"ok": False, "message": f"保存失败：{exc}"}, 500)

    # ------------------------------------------------------------ 业务处理
    def _services(self, force: bool, include_all: bool) -> None:
        result = scan(force=force)
        services = result["services"]
        visible = visible_services(services, include_all=include_all)
        self._send_json({
            "ok": True,
            "services": visible,
            "all_count": len(services),
            "visible_count": len(visible_services(services)),
            "web_count": len([item for item in services if item["is_web"]]),
            "scanned_at": result["scanned_at"],
            "cached": result["cached"],
            "error": result["error"],
        })

    def _overview(self) -> None:
        result = cached_scan()
        services = result["services"]
        config = load_config()
        active = manager.active()
        self._send_json({
            "ok": True,
            "version": VERSION,
            "lan_ip": lan_ip(),
            "service_count": len(visible_services(services)),
            "total_count": len(services),
            "active_count": len([item for item in active if item["status"] in ("starting", "online")]),
            "active": active,
            "existing": existing_exposures(),
            "providers": providers(),
            "tools": quick_tool_status(),
            "config": config,
            "first_run": bool(config.get("first_run", True)),
        })

    def _start_tunnel(self) -> None:
        payload = self._read_json()
        provider = str(payload.get("provider") or "").strip()
        try:
            port = int(payload.get("port"))
        except (TypeError, ValueError):
            raise TunnelError("请先选择一个服务或填写端口。")
        session = manager.start(provider, port)
        self._send_json({"ok": True, "tunnel": session.to_dict()}, 202)

    def _toggle_ignore(self) -> None:
        payload = self._read_json()
        port = int(payload.get("port") or 0)
        if not 1 <= port <= 65535:
            raise TunnelError("端口号不正确。")
        ignored = bool(payload.get("ignored"))
        config = load_config()
        ports = set(config.get("ignore_ports") or [])
        if ignored:
            ports.add(port)
        else:
            ports.discard(port)
        save_config({"ignore_ports": sorted(ports)})
        scan(force=True)
        self._send_json({"ok": True, "ignore_ports": sorted(ports)})

    def _provider_status(self, provider_id: str) -> None:
        """返回单个渠道的最新状态，供登录轮询使用。"""
        if provider_id not in ("cpolar", "cloudflared", "tailscale"):
            raise TunnelError("这个渠道暂不支持自动检测。")
        tools = tool_status(force=True) if provider_id == "tailscale" else quick_tool_status(force=True)
        provider_list = providers(tools)
        info = next((item for item in provider_list if item["id"] == provider_id), None)
        self._send_json({
            "ok": True,
            "provider": info,
            "providers": provider_list,
            "tools": tools,
        })

    def _prepare_provider(self, provider_id: str) -> None:
        """自动准备渠道：能用就直接用；需要登录时只打开官方登录页，登录后自动继续。

        不要求用户填写 token、程序路径或任何技术配置。
        """
        if provider_id not in ("cpolar", "cloudflared", "tailscale"):
            raise TunnelError("这个渠道暂不支持自动准备。")

        if provider_id == "cpolar":
            tools = quick_tool_status(force=True)
            provider_list = providers(tools)
            info = next((item for item in provider_list if item["id"] == "cpolar"), None)
            if info and info.get("available"):
                self._send_json({
                    "ok": True,
                    "provider": "cpolar",
                    "providers": provider_list,
                    "tools": tools,
                    "message": "cpolar 已经可以使用。",
                })
                return
            cpolar = tools.get("cpolar") or {}
            if not cpolar.get("found"):
                webbrowser.open("https://www.cpolar.com/download")
                self._send_json({
                    "ok": True,
                    "provider": "cpolar",
                    "poll": False,
                    "providers": provider_list,
                    "tools": tools,
                    "message": "已经打开 cpolar 官方下载页；安装并登录后，回来点一下“重新检测”。",
                })
                return
            # 已安装但未登录：只打开官方登录页，由用户完成账号登录，不在页面里填 token。
            webbrowser.open("https://dashboard.cpolar.com/auth")
            self._send_json({
                "ok": True,
                "provider": "cpolar",
                "poll": True,
                "providers": provider_list,
                "tools": tools,
                "message": "已经打开 cpolar 登录页；完成登录后这里会自动继续。",
            })
            return

        if provider_id == "cloudflared":
            ensure_cloudflared()
            tools = quick_tool_status(force=True)
            provider_list = providers(tools)
            self._send_json({
                "ok": True,
                "provider": "cloudflared",
                "providers": provider_list,
                "tools": tools,
                "message": "Cloudflare 临时通道已经准备好，不需要登录。",
            })
            return

        tools = tool_status(force=True)
        provider_list = providers(tools)
        info = next((item for item in provider_list if item["id"] == "tailscale"), None)
        if info and info.get("available"):
            self._send_json({
                "ok": True,
                "provider": "tailscale",
                "providers": provider_list,
                "tools": tools,
                "message": "Tailscale 已经可以使用。",
            })
            return

        tailscale = tools.get("tailscale") or {}
        if not tailscale.get("found"):
            webbrowser.open("https://tailscale.com/download/windows")
            self._send_json({
                "ok": True,
                "provider": "tailscale",
                "poll": False,
                "providers": provider_list,
                "tools": tools,
                "message": "已经打开 Tailscale 安装页；安装并登录后，回来点一下“重新检测”。",
            })
            return

        try:
            subprocess.Popen(
                [tailscale.get("path") or "tailscale", "login"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
            )
        except OSError:
            webbrowser.open("https://login.tailscale.com/start")
        self._send_json({
            "ok": True,
            "provider": "tailscale",
            "poll": True,
            "providers": provider_list,
            "tools": tools,
            "message": "已经打开 Tailscale 登录页；完成登录后这里会自动继续。",
        })

    # ------------------------------------------------------------ 静态文件
    def _static(self, path: str) -> None:
        if path in ("/", "/index.html"):
            file_path = paths.static_dir() / "index.html"
        else:
            name = path.lstrip("/")
            if "/" in name or "\\" in name or name.startswith("."):
                self._send_json({"ok": False, "message": "页面不存在。"}, 404)
                return
            file_path = paths.static_dir() / name
        if not file_path.is_file():
            self._send_json({"ok": False, "message": "页面不存在。"}, 404)
            return
        content_type = mimetypes.guess_type(str(file_path))[0] or "application/octet-stream"
        if content_type.startswith("text/") or content_type in ("application/javascript", "application/json"):
            content_type += "; charset=utf-8"
        try:
            body = file_path.read_bytes()
        except OSError as exc:
            self._send_json({"ok": False, "message": f"读取页面失败：{exc}"}, 500)
            return
        self._send(200, body, content_type)


class WebHubServer(ThreadingHTTPServer):
    """允许端口复用，并支持优雅关闭。"""

    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, address: tuple[str, int], handler=Handler):
        super().__init__(address, handler)

    def handle_error(self, request, client_address) -> None:
        """浏览器提前断开连接时不必打印整段异常堆栈。"""
        error = sys.exc_info()[1]
        if isinstance(error, (ConnectionResetError, BrokenPipeError, ConnectionAbortedError)):
            return
        super().handle_error(request, client_address)


def create_server(host: Optional[str] = None, port: Optional[int] = None) -> WebHubServer:
    """按配置创建 HTTP 服务。"""
    config = load_config()
    return WebHubServer((host or config.get("host", "127.0.0.1"), int(port or config.get("port", 8300))), Handler)


def start_background(host: Optional[str] = None, port: Optional[int] = None) -> tuple[WebHubServer, threading.Thread]:
    """后台线程启动服务，供 exe 入口使用。"""
    server = create_server(host, port)
    thread = threading.Thread(target=server.serve_forever, daemon=True, name="web-hub-http")
    thread.start()
    return server, thread
