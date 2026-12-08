"""统一管理 web-hub 的静态资源、数据目录和运行环境路径。

数据目录固定放在用户主目录下的 .web-hub，避免打包成 exe 后被解压到临时目录导致配置丢失。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

APP_NAME = "WebHub"


def resource_dir() -> Path:
    """返回只读资源目录：源码运行时是项目根目录，exe 运行时是 PyInstaller 解压目录。"""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(getattr(sys, "_MEIPASS"))
    return Path(__file__).resolve().parent.parent


def static_dir() -> Path:
    """前端静态文件目录。"""
    return resource_dir() / "static"


def base_dir() -> Path:
    """程序所在目录：源码运行是项目根目录，exe 运行是 exe 所在目录。

    单文件启动器会通过 WEBHUB_HOME 传入原始目录，用于在同级目录里查找 cloudflared 等工具。
    """
    override = os.environ.get("WEBHUB_HOME")
    if override:
        return Path(override)
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def data_dir() -> Path:
    """可写数据目录，优先读环境变量，方便测试；默认在用户主目录。"""
    override = os.environ.get("WEBHUB_DATA_DIR")
    base = Path(override).expanduser() if override else (Path.home() / ".web-hub")
    base.mkdir(parents=True, exist_ok=True)
    return base


def config_file() -> Path:
    return data_dir() / "config.json"


def state_file() -> Path:
    return data_dir() / "state.json"


def events_file() -> Path:
    return data_dir() / "events.jsonl"


def log_dir() -> Path:
    path = data_dir() / "logs"
    path.mkdir(parents=True, exist_ok=True)
    return path
