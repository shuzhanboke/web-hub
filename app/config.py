"""配置读写、工具路径探测与各公网渠道的可用性检查。"""
from __future__ import annotations

import glob
import json
import os
import shutil
import threading
import time
from pathlib import Path
from typing import Any

import psutil

from . import paths
from .proc import run

DEFAULT_CONFIG: dict[str, Any] = {
    "port": 8300,
    "host": "127.0.0.1",
    "default_provider": "cpolar",
    "refresh_seconds": 5,
    "ignore_ports": [],
    "advanced": {
        "cpolar_path": "",
        "cloudflared_path": "",
        "tailscale_path": "",
    },
    "first_run": True,
}

_lock = threading.Lock()
_tool_cache: dict[str, Any] = {"at": 0.0, "data": None}
_quick_cache: dict[str, Any] = {"at": 0.0, "data": None}


def load_config() -> dict[str, Any]:
    """读取配置并与默认值合并，文件损坏时自动回退默认值。"""
    with _lock:
        data: dict[str, Any] = {}
        try:
            with open(paths.config_file(), "r", encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            data = {}
        merged = json.loads(json.dumps(DEFAULT_CONFIG))
        for key, value in data.items():
            if key == "advanced" and isinstance(value, dict):
                merged["advanced"].update(value)
            else:
                merged[key] = value
        return merged


def save_config(patch: dict[str, Any]) -> dict[str, Any]:
    """合并并保存配置，只允许已知字段，避免写进意外内容。"""
    with _lock:
        current = load_config()
        for key in ("port", "refresh_seconds", "default_provider", "ignore_ports", "first_run"):
            if key in patch:
                current[key] = patch[key]
        if isinstance(patch.get("advanced"), dict):
            current["advanced"].update(patch["advanced"])
        tmp = paths.config_file().with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(current, handle, ensure_ascii=False, indent=2)
        os.replace(tmp, paths.config_file())
        return current


def _running_exe(keyword: str) -> str:
    """从正在运行的进程里找可执行文件路径。"""
    keyword = keyword.lower()
    for proc in psutil.process_iter(["name", "exe"]):
        try:
            name = (proc.info.get("name") or "").lower()
            exe = proc.info.get("exe") or ""
            if keyword in name and exe and Path(exe).exists():
                return exe
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return ""


def _running_exact(filename: str) -> str:
    """按完整进程名查找可执行文件，避免把 GUI 进程当成命令行工具。"""
    target = filename.lower()
    for proc in psutil.process_iter(["name", "exe"]):
        try:
            if (proc.info.get("name") or "").lower() == target:
                exe = proc.info.get("exe") or ""
                if exe and Path(exe).exists():
                    return exe
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return ""


def _first_existing(candidates: list[str]) -> str:
    for item in candidates:
        if not item:
            continue
        expanded = os.path.expandvars(os.path.expanduser(item))
        if Path(expanded).is_file():
            return str(Path(expanded))
    return ""


def detect_cpolar() -> str:
    """定位 cpolar 可执行文件。"""
    cfg = load_config()["advanced"].get("cpolar_path", "")
    home = Path.home()
    candidates = [
        cfg,
        shutil.which("cpolar") or "",
        _running_exe("cpolar"),
        str(home / "Desktop" / "cpolar-stable-windows-amd64-setup" / "cpolar" / "cpolar.exe"),
        r"C:\Program Files\cpolar\cpolar.exe",
        r"C:\Program Files (x86)\cpolar\cpolar.exe",
    ]
    candidates += glob.glob(str(home / "Desktop" / "cpolar*" / "cpolar" / "cpolar.exe"))
    candidates += glob.glob(r"C:\Program Files\cpolar*\cpolar.exe")
    return _first_existing(candidates)


def detect_cloudflared() -> str:
    """定位 cloudflared 可执行文件，优先复用同目录项目里已有的二进制。"""
    cfg = load_config()["advanced"].get("cloudflared_path", "")
    sibling = paths.base_dir().parent / "gpu-lab" / "bin" / "cloudflared.exe"
    candidates = [
        cfg,
        shutil.which("cloudflared") or "",
        _running_exe("cloudflared"),
        str(sibling),
        str(Path.home() / ".cloudflared" / "cloudflared.exe"),
        str(paths.data_dir() / "tools" / "cloudflared.exe"),
    ]
    candidates += glob.glob(r"C:\Program Files\cloudflared\cloudflared.exe")
    return _first_existing(candidates)


def detect_tailscale() -> str:
    """定位 tailscale 可执行文件。"""
    cfg = load_config()["advanced"].get("tailscale_path", "")
    candidates = [
        cfg,
        shutil.which("tailscale") or "",
        _running_exact("tailscale.exe"),
        r"C:\Program Files\Tailscale\tailscale.exe",
        r"C:\Program Files (x86)\Tailscale\tailscale.exe",
    ]
    return _first_existing(candidates)


def cpolar_logged_in() -> bool:
    """检查 cpolar 本地配置里是否有 authtoken。"""
    conf = Path.home() / ".cpolar" / "cpolar.yml"
    try:
        text = conf.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("authtoken:") and stripped.split(":", 1)[1].strip():
            return True
    return False


def _tailscale_status() -> dict[str, Any]:
    """读取 tailscale 登录状态和本机域名。"""
    code, out, _ = run([detect_tailscale(), "status", "--json"], timeout=20) if detect_tailscale() else (-1, "", "")
    if code != 0 or not out.strip():
        return {}
    try:
        data = json.loads(out)
    except ValueError:
        return {}
    self_info = data.get("Self") or {}
    return {
        "backend": data.get("BackendState") or "",
        "dns_name": (self_info.get("DNSName") or "").rstrip("."),
        "online": bool(self_info.get("Online")),
    }


def quick_tool_status(force: bool = False) -> dict[str, Any]:
    """只做路径和登录状态检查，不运行版本命令，保证页面和启动按钮快速响应。"""
    global _quick_cache
    now = time.time()
    if not force and _quick_cache["data"] and now - _quick_cache["at"] < 30:
        return _quick_cache["data"]

    cpolar = detect_cpolar()
    cloudflared = detect_cloudflared()
    tailscale = detect_tailscale()

    data = {
        "cpolar": {"path": cpolar, "found": bool(cpolar), "version": "", "logged_in": cpolar_logged_in()},
        "cloudflared": {
            "path": cloudflared,
            "found": bool(cloudflared),
            "version": "",
            "logged_in": (Path.home() / ".cloudflared" / "cert.pem").exists(),
        },
        "tailscale": {
            "path": tailscale,
            "found": bool(tailscale),
            "version": "",
            "logged_in": bool(tailscale),
            "dns_name": "",
            "online": False,
        },
        "ngrok": {"path": shutil.which("ngrok") or "", "found": bool(shutil.which("ngrok")), "logged_in": False},
        "frp": {"path": "", "found": False, "logged_in": False},
    }
    _quick_cache = {"at": now, "data": data}
    return data


def tool_status(force: bool = False) -> dict[str, Any]:
    """汇总三个工具的完整信息（含版本号），结果缓存 60 秒。"""
    global _tool_cache
    now = time.time()
    if not force and _tool_cache["data"] and now - _tool_cache["at"] < 60:
        return _tool_cache["data"]

    data = json.loads(json.dumps(quick_tool_status(force=force)))
    cpolar = data["cpolar"]["path"]
    cloudflared = data["cloudflared"]["path"]
    tailscale = data["tailscale"]["path"]

    if cpolar:
        code, out, err = run([cpolar, "version"], timeout=8)
        data["cpolar"]["version"] = (out or err).strip().splitlines()[0] if (out or err).strip() else ""
    if cloudflared:
        code, out, err = run([cloudflared, "--version"], timeout=8)
        data["cloudflared"]["version"] = (out or err).strip().splitlines()[0] if (out or err).strip() else ""
    if tailscale:
        ts = _tailscale_status()
        data["tailscale"]["logged_in"] = ts.get("backend") == "Running"
        data["tailscale"]["dns_name"] = ts.get("dns_name", "")
        data["tailscale"]["online"] = ts.get("online", False)
        code, out, err = run([tailscale, "version"], timeout=8)
        data["tailscale"]["version"] = (out or err).strip().splitlines()[0] if (out or err).strip() else ""

    _tool_cache = {"at": now, "data": data}
    return data


def providers(tools: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """给前端用的渠道清单，文案面向非技术用户。

    tools 传入时使用完整检测结果（含 Tailscale 登录态），否则用快速检测。
    """
    tools = tools or quick_tool_status()
    cp, ts = tools["cpolar"], tools["tailscale"]
    cp_ready = bool(cp["found"] and cp["logged_in"])
    ts_ready = bool(ts["found"] and ts["logged_in"])

    if not cp["found"]:
        cp_reason = "这台电脑上没找到 cpolar。先安装并登录，再回来检测。"
    elif not cp["logged_in"]:
        cp_reason = "cpolar 还没登录。点下面的按钮打开登录页，登录后会自动继续。"
    else:
        cp_reason = ""
    if not ts["found"]:
        ts_reason = "这台电脑上没找到 Tailscale。先安装并登录，再回来检测。"
    elif not ts["logged_in"]:
        ts_reason = "Tailscale 已安装，但还没登录。打开登录页完成登录后会自动继续。"
    else:
        ts_reason = ""

    return [
        {
            "id": "cpolar",
            "name": "cpolar",
            "title": "国内直连（推荐）",
            "available": cp_ready,
            "recommended": True,
            "badge": "推荐" if cp_ready else ("需登录" if cp["found"] else "未安装"),
            "description": "速度稳定，适合发给国内的朋友。每次启动地址会变化，免费版同时只能开少量通道。",
            "detail": cp["version"] or "",
            "reason": cp_reason,
            "can_configure": True,
            "download_url": "https://www.cpolar.com/download",
            "login_url": "https://dashboard.cpolar.com/auth",
            "configure_hint": "点一下自动准备：需要登录时只会打开官方登录页，不用填写 token 或路径。",
        },
        {
            "id": "tailscale",
            "name": "Tailscale",
            "title": "只给同账号设备看",
            "available": ts_ready,
            "recommended": False,
            "badge": "已登录" if ts_ready else ("未登录" if ts["found"] else "未安装"),
            "description": "不公开到互联网，只给登录同一 Tailscale 账号的手机或电脑访问，适合自己用。需要先在 Tailscale 管理台开启一次 Serve。",
            "detail": ts["dns_name"] or "",
            "reason": ts_reason,
            "can_configure": True,
            "download_url": "https://tailscale.com/download/windows",
            "login_url": "https://login.tailscale.com/admin/machines",
            "configure_hint": "打开 Tailscale 登录页完成登录；登录后还要在管理台开启一次 Serve，才能生成地址。",
        },
    ]
