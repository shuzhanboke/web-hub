"""web-hub 启动入口。

普通用户双击 启动.cmd 或 WebHub.exe 即可：自动打开浏览器、启动本地管理台。
关闭这个程序时，会顺手停掉由它启动的隧道，避免公网地址一直挂着。
"""
from __future__ import annotations

import argparse
import atexit
import json
import os
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

from app import paths
from app.config import load_config
from app.store import store
from app.tunnels import manager


def _log(message: str) -> None:
    """同时写到启动日志和标准输出（exe 无控制台时只写文件）。"""
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{stamp}] {message}"
    try:
        with open(paths.log_dir() / "app.log", "a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except OSError:
        pass
    try:
        if sys.stdout:
            print(line, flush=True)
    except Exception:
        pass


def _fatal(message: str) -> None:
    """启动失败时给出可见提示。"""
    _log("启动失败：" + message)
    try:
        if sys.stdout:
            print("\n" + message + "\n", flush=True)
    except Exception:
        pass
    if sys.platform == "win32" and getattr(sys, "frozen", False):
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(0, message, "WebHub 启动失败", 0x10)
        except Exception:
            pass


def _is_running(url: str) -> bool:
    """检查端口上是否已经有一个 WebHub 在运行。"""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url + "/api/health", timeout=1.5) as response:
            data = json.loads(response.read().decode("utf-8"))
            return bool(data.get("ok")) and data.get("name") == "WebHub"
    except Exception:
        return False


def _cleanup() -> None:
    """退出时停掉由本程序启动的隧道。"""
    try:
        for session in store.all():
            if session.status in ("starting", "online", "stopping"):
                try:
                    manager.stop(session.id)
                except Exception:
                    pass
    except Exception:
        pass


def main() -> int:
    parser = argparse.ArgumentParser(description="WebHub 本机服务公网助手")
    parser.add_argument("--no-browser", action="store_true", help="启动时不自动打开浏览器")
    parser.add_argument("--port", type=int, default=0, help="覆盖管理台端口")
    args = parser.parse_args()

    config = load_config()
    port = args.port or int(config.get("port") or 8300)
    host = config.get("host") or "127.0.0.1"
    url = f"http://{host}:{port}"
    no_browser = args.no_browser or bool(os.environ.get("WEBHUB_NO_BROWSER"))

    if _is_running(url):
        _log(f"WebHub 已经在运行：{url}")
        if not no_browser:
            webbrowser.open(url)
        return 0

    server = None
    try:
        from app.server import create_server

        server = create_server(host, port)
    except OSError as exc:
        _fatal(
            f"端口 {port} 被占用了，无法启动管理台。\n\n"
            f"可能已经打开了另一个 WebHub，或者别的程序占用了这个端口。\n"
            f"可以先关掉旧的窗口，或在 {paths.config_file()} 里改 port 后再试。\n\n"
            f"系统信息：{exc}"
        )
        return 1

    atexit.register(_cleanup)
    threading.Thread(target=server.serve_forever, daemon=True, name="web-hub-http").start()
    _log(f"WebHub 已启动：{url}（数据目录：{paths.data_dir()}）")

    if not no_browser:
        def open_later() -> None:
            """等端口真正可访问后再打开浏览器。"""
            for _ in range(30):
                if _is_running(url):
                    break
                time.sleep(0.2)
            webbrowser.open(url)

        threading.Thread(target=open_later, daemon=True).start()

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        _log("收到退出信号，正在清理隧道 ...")
    finally:
        _cleanup()
        if server:
            server.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
