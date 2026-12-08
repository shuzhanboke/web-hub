"""本机端口扫描与 Web 服务识别。

思路：读取系统监听表 → 关联进程信息 → 并发发一次 HTTP/HTTPS 请求 →
根据响应头、页面标题和框架特征打分 → 过滤系统/数据库/桌面软件内部端口。
只做只读探测，不修改任何服务。
"""
from __future__ import annotations

import re
import socket
import ssl
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Optional

import psutil

from . import paths
from .config import load_config

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_scan_lock = threading.Lock()
_cache: dict[str, Any] = {"at": 0.0, "services": [], "errored": ""}

# 系统保留端口：不作为可分享服务展示
SYSTEM_PORTS = {
    135, 137, 138, 139, 445, 902, 912, 1462, 1947, 4369, 5040, 5283, 5284, 5285,
    5355, 5357, 5672, 6000, 7611, 7680, 8006, 15118, 23031, 24031, 25672,
    33060, 49664, 49665, 49666, 49667, 49697, 49705, 49706, 49707, 54321,
}

INTERNAL_PROCS = {
    "weixin", "todesk", "quark", "workbuddy", "workbuddyai", "larkshell", "editor_sdk",
    "browser-bridge", "androws", "androwsstore", "marvissvr", "gameviewerserver",
    "deepseek harness", "msi.centralserver", "msi.terminalserver", "sentinelams",
    "localservicecontrol", "onedrive.sync.service", "apifoxappagent", "xwin_mobax",
    "hasplms", "svchost", "system", "lsass", "services", "wininit", "spoolsv",
}
PROXY_PROCS = {"xray", "sing-box", "mihomo", "cage", "ssh", "tailscaled", "tailscale-ipn"}
DB_PROCS = {"mysqld", "redis-server", "erl", "epmd", "mongod", "postgres"}
TOOL_PORTS = {
    3001: "Grafana",
    4040: "cpolar 本地接口",
    4060: "cpolar 本地接口",
    9200: "cpolar 控制台",
    11435: "Ollama",
    15672: "RabbitMQ 管理台",
    18788: "Anthropic 兼容代理",
}
NO_EXPOSE_PORTS = {8300, 4040, 4060, 9200}
NO_EXPOSE_PROCS = {"cloudflared"}
HIDE_PORTS = {8300}


def _proc_key(name: str) -> str:
    """进程名统一去掉 .exe 后缀并转小写，方便做黑白名单匹配。"""
    return re.sub(r"\.exe$", "", (name or "").strip().lower())


def lan_ip() -> str:
    """获取本机局域网 IPv4 地址，失败时返回空字符串。"""
    try:
        for name, addrs in psutil.net_if_addrs().items():
            if any(word in name.lower() for word in ("loopback", "vethernet", "vmware", "docker", "tailscale")):
                continue
            for addr in addrs:
                if addr.family == socket.AF_INET and not addr.address.startswith("127."):
                    return addr.address
    except Exception:
        pass
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 80))
            return sock.getsockname()[0]
    except OSError:
        return ""


def _listeners_psutil() -> list[dict[str, Any]]:
    """用 psutil 读取 TCP 监听项。"""
    result = []
    for conn in psutil.net_connections(kind="tcp"):
        if conn.status == psutil.CONN_LISTEN and conn.laddr:
            result.append({"port": conn.laddr.port, "addr": conn.laddr.ip, "pid": conn.pid or 0})
    return result


def _listeners_netstat() -> list[dict[str, Any]]:
    """psutil 拿不到时退回 netstat 解析。"""
    try:
        out = subprocess.run(
            ["netstat", "-ano", "-p", "tcp"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=12,
            creationflags=CREATE_NO_WINDOW,
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    result = []
    pattern = re.compile(r"^\s*TCP\s+(\S+):(\d+)\s+\S+\s+LISTENING\s+(\d+)", re.IGNORECASE)
    for line in out.splitlines():
        match = pattern.match(line)
        if match:
            result.append({"port": int(match.group(2)), "addr": match.group(1), "pid": int(match.group(3))})
    return result


def _process_info(pid: int) -> dict[str, str]:
    """读取进程名、可执行路径和命令行。"""
    try:
        proc = psutil.Process(pid)
        name = proc.name()
        try:
            exe = proc.exe()
        except (psutil.AccessDenied, psutil.NoSuchProcess):
            exe = ""
        try:
            cmdline = " ".join(proc.cmdline())
        except (psutil.AccessDenied, psutil.NoSuchProcess):
            cmdline = ""
        return {"name": name, "exe": exe, "cmdline": cmdline}
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return {"name": "", "exe": "", "cmdline": ""}


def _parse_response(raw: bytes) -> dict[str, Any]:
    """解析原始 HTTP 响应，返回状态码、响应头和正文。"""
    head, _, body = raw.partition(b"\r\n\r\n")
    lines = head.split(b"\r\n")
    status = 0
    if lines:
        match = re.match(rb"HTTP/\d\.\d\s+(\d+)", lines[0])
        if match:
            status = int(match.group(1))
    headers: dict[str, str] = {}
    for line in lines[1:]:
        if b":" in line:
            key, _, value = line.partition(b":")
            try:
                headers[key.decode("latin1").strip().lower()] = value.decode("latin1").strip()
            except UnicodeDecodeError:
                continue
    charset = "utf-8"
    ctype = headers.get("content-type", "")
    match = re.search(r"charset=([\w-]+)", ctype, re.IGNORECASE)
    if match:
        charset = match.group(1)
    try:
        text = body.decode(charset, errors="replace")
    except LookupError:
        text = body.decode("utf-8", errors="replace")
    return {"status": status, "headers": headers, "body": text, "ctype": ctype}


def _request(host: str, port: int, use_tls: bool) -> Optional[dict[str, Any]]:
    """向指定端口发一次 GET 请求，兼容自签名证书。"""
    try:
        sock = socket.create_connection((host, port), timeout=0.9)
        sock.settimeout(1.4)
        if use_tls:
            context = ssl._create_unverified_context()
            sock = context.wrap_socket(sock, server_hostname="localhost")
        request = (
            f"GET / HTTP/1.1\r\nHost: localhost:{port}\r\n"
            "User-Agent: WebHub/1.0\r\nAccept: text/html,application/json,*/*\r\n"
            "Connection: close\r\n\r\n"
        )
        sock.sendall(request.encode("latin1"))
        chunks = []
        total = 0
        while total < 65536:
            data = sock.recv(8192)
            if not data:
                break
            chunks.append(data)
            total += len(data)
        sock.close()
        raw = b"".join(chunks)
        if not raw:
            return None
        parsed = _parse_response(raw)
        return parsed if parsed["status"] else None
    except (OSError, ssl.SSLError):
        return None


def _short(text: str, limit: int = 70) -> str:
    """压缩空白并截断长文本。"""
    text = re.sub(r"\s+", " ", text or "").strip()
    return text[:limit]


def _fingerprint(port: int, info: dict[str, str], resp: dict[str, Any], scheme: str) -> dict[str, Any]:
    """根据响应内容识别框架、类型和展示名称。"""
    headers = resp["headers"]
    body = resp["body"]
    lower = body[:20000].lower()
    status = resp["status"]
    server = headers.get("server", "")
    powered = headers.get("x-powered-by", "")
    ctype = resp["ctype"].lower()

    signals: list[str] = []
    for value in (server, powered):
        if value:
            signals.append(value)

    framework = ""
    checks = [
        ("vite", ["/@vite/client", "vite"], "Vite"),
        ("next.js", ["__next_data__"], "Next.js"),
        ("nuxt", ["__nuxt__"], "Nuxt"),
        ("comfyui", ["comfyui"], "ComfyUI"),
        ("grafana", ["grafana"], "Grafana"),
        ("rabbitmq", ["rabbitmq management"], "RabbitMQ"),
        ("tomcat", ["apache tomcat"], "Tomcat"),
        ("flask", ["werkzeug"], "Flask"),
        ("django", ["csrfmiddlewaretoken"], "Django"),
        ("uvicorn", ["uvicorn"], "Uvicorn"),
        ("aiohttp", ["aiohttp"], "aiohttp"),
        ("express", ["express"], "Express"),
        ("python http.server", ["simplehttp/"], "Python 静态服务"),
        ("python", ["basehttp/"], "Python 服务"),
        ("nginx", ["nginx"], "Nginx"),
        ("caddy", ["caddy"], "Caddy"),
        ("apache", ["apache"], "Apache"),
        ("ollama", ["ollama is running"], "Ollama"),
    ]
    haystack = lower + " " + server.lower() + " " + powered.lower()
    for _key, needles, label in checks:
        if any(needle in haystack for needle in needles):
            framework = label
            break

    title = ""
    match = re.search(r"<title[^>]*>(.*?)</title>", body, re.IGNORECASE | re.DOTALL)
    if match:
        title = _short(match.group(1))

    looks_json = ctype.startswith("application/json") or lower.lstrip().startswith(("{", "["))
    looks_html = "text/html" in ctype or "<html" in lower or "<!doctype" in lower

    if status >= 500:
        kind = "api" if looks_json else "unknown"
    elif looks_json:
        kind = "api"
    elif 300 <= status < 400 and headers.get("location"):
        kind = "page"
    elif looks_html and (title or 200 <= status < 400):
        kind = "page"
    elif 200 <= status < 400:
        kind = "page" if looks_html else "api"
    else:
        kind = "unknown"

    proc_name = _proc_key(info.get("name") or "")
    category = "app"
    if proc_name in INTERNAL_PROCS or proc_name in PROXY_PROCS or proc_name in DB_PROCS:
        category = "internal"
    elif re.fullmatch(r"[0-9a-f]{40,}", proc_name):
        category = "internal"
    elif port in TOOL_PORTS:
        category = "tool"
    elif kind == "api":
        category = "api"
    elif kind == "unknown":
        category = "internal"

    display = title
    if not display and port in TOOL_PORTS:
        display = TOOL_PORTS[port]
    if not display and framework:
        display = f"{framework} 服务"
    if not display and info.get("name"):
        display = f"{info['name']} 的内部服务"
    if not display:
        display = f"端口 {port} 上的服务"

    confidence = "high" if title else ("medium" if (server or powered or looks_json) else "low")
    if status >= 400 and not title:
        confidence = "low"

    return {
        "name": display,
        "framework": framework,
        "kind": kind,
        "category": category,
        "confidence": confidence,
        "status_code": status,
        "signals": signals[:4],
    }


def _probe_port(item: dict[str, Any]) -> dict[str, Any]:
    """探测单个端口，返回前端需要的完整服务信息。"""
    port = item["port"]
    addrs = item["addrs"]
    bind_all = any(addr in ("0.0.0.0", "::", "") for addr in addrs)
    host = "127.0.0.1"
    if not any(addr in ("0.0.0.0", "::", "127.0.0.1", "") for addr in addrs):
        host = addrs[0]

    resp = _request(host, port, use_tls=False)
    scheme = "http"
    if resp is None:
        resp = _request(host, port, use_tls=True)
        scheme = "https"

    info = item["proc"]
    proc_name = (info.get("name") or "").lower()
    local_ip = item["lan_ip"]

    if resp is None:
        return {
            "port": port,
            "name": f"{info.get('name') or '未知程序'}（非网页服务）",
            "address": host,
            "bind": "all" if bind_all else ("local" if host.startswith("127.") or host == "::1" else "lan"),
            "local_url": "",
            "lan_url": "",
            "scheme": "",
            "online": True,
            "is_web": False,
            "kind": "none",
            "category": "internal",
            "framework": "",
            "confidence": "low",
            "status_code": 0,
            "process": info.get("name") or "",
            "pid": item["pid"],
            "exe": info.get("exe") or "",
            "title": "",
            "hidden": True,
            "no_expose": True,
        }

    meta = _fingerprint(port, info, resp, scheme)
    local_url = f"{scheme}://127.0.0.1:{port}/"
    lan_url = f"{scheme}://{local_ip}:{port}/" if bind_all and local_ip else ""
    proc_key = _proc_key(info.get("name") or "")
    no_expose = port in NO_EXPOSE_PORTS or proc_key in NO_EXPOSE_PROCS
    hidden = meta["category"] == "internal" or meta["confidence"] == "low" or port in HIDE_PORTS

    return {
        "port": port,
        "name": meta["name"],
        "address": host,
        "bind": "all" if bind_all else ("local" if host.startswith("127.") or host == "::1" else "lan"),
        "local_url": local_url,
        "lan_url": lan_url,
        "scheme": scheme,
        "online": True,
        "is_web": True,
        "kind": meta["kind"],
        "category": meta["category"],
        "framework": meta["framework"],
        "confidence": meta["confidence"],
        "status_code": meta["status_code"],
        "process": info.get("name") or "",
        "pid": item["pid"],
        "exe": info.get("exe") or "",
        "title": meta["name"],
        "hidden": hidden,
        "no_expose": no_expose,
    }


def cached_scan() -> dict[str, Any]:
    """只读取上一次扫描结果，不做任何端口探测；用于页面首屏快速返回。"""
    with _scan_lock:
        return {"services": _cache["services"], "scanned_at": _cache["at"], "cached": True, "error": _cache["errored"]}


def scan(force: bool = False) -> dict[str, Any]:
    """扫描本机监听端口；结果缓存 4 秒，force=True 时立即重扫。"""
    global _cache
    with _scan_lock:
        now = time.time()
        if not force and _cache["services"] and now - _cache["at"] < 4:
            return {"services": _cache["services"], "scanned_at": _cache["at"], "cached": True, "error": _cache["errored"]}

        try:
            listeners = _listeners_psutil()
        except (psutil.AccessDenied, OSError):
            listeners = _listeners_netstat()

        grouped: dict[int, dict[str, Any]] = {}
        for item in listeners:
            port = item["port"]
            if port < 80 or port in SYSTEM_PORTS:
                continue
            entry = grouped.setdefault(port, {"port": port, "addrs": set(), "pids": set()})
            entry["addrs"].add(str(item["addr"]))
            if item["pid"]:
                entry["pids"].add(item["pid"])

        ip = lan_ip()
        tasks = []
        for entry in grouped.values():
            pid = sorted(entry["pids"])[0] if entry["pids"] else 0
            tasks.append({
                "port": entry["port"],
                "addrs": sorted(entry["addrs"]),
                "pid": pid,
                "proc": _process_info(pid) if pid else {"name": "", "exe": "", "cmdline": ""},
                "lan_ip": ip,
            })

        services = []
        if tasks:
            with ThreadPoolExecutor(max_workers=32) as pool:
                services = list(pool.map(_probe_port, tasks))

        ignore = set(load_config().get("ignore_ports") or [])
        for service in services:
            service["ignored"] = service["port"] in ignore
            if service["ignored"]:
                service["hidden"] = True

        rank = {"app": 0, "tool": 1, "api": 2, "internal": 3}
        services.sort(key=lambda item: (rank.get(item["category"], 9), not item["is_web"], item["port"]))

        _cache = {"at": time.time(), "services": services, "errored": ""}
        return {"services": services, "scanned_at": _cache["at"], "cached": False, "error": ""}


def visible_services(services: list[dict[str, Any]], include_all: bool = False) -> list[dict[str, Any]]:
    """从扫描结果中筛出适合在向导里展示的服务：只留可点击打开的网页。"""
    if include_all:
        return services
    return [
        item for item in services
        if not item["hidden"] and item["is_web"] and item["kind"] == "page" and not item["no_expose"]
    ]
