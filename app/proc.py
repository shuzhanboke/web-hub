"""跨平台的进程工具：启动子进程、逐行读取输出、结束进程树、检测 PID。"""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import threading
from typing import Callable, Iterable, Optional

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def run(args: Iterable[str], timeout: float = 15) -> tuple[int, str, str]:
    """同步执行命令并返回 (退出码, 标准输出, 标准错误)，编码统一用 UTF-8。"""
    try:
        result = subprocess.run(
            list(args),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=CREATE_NO_WINDOW,
        )
        return result.returncode, result.stdout or "", result.stderr or ""
    except subprocess.TimeoutExpired:
        return -1, "", f"命令超时（{timeout} 秒）"
    except OSError as exc:
        return -1, "", str(exc)


def spawn(args: Iterable[str], cwd: Optional[str] = None) -> subprocess.Popen:
    """启动常驻子进程；标准错误合并到标准输出，方便统一解析日志。"""
    return subprocess.Popen(
        list(args),
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        creationflags=CREATE_NO_WINDOW,
    )


def read_lines(stream, callback: Callable[[str], None], stop_event: Optional[threading.Event] = None) -> None:
    """在后台线程里逐行读取子进程输出，读到结尾或收到停止信号后退出。"""
    try:
        for line in iter(stream.readline, ""):
            if stop_event is not None and stop_event.is_set():
                break
            line = line.strip()
            if line:
                callback(line)
    except (ValueError, OSError):
        pass
    finally:
        try:
            stream.close()
        except Exception:
            pass


def pid_alive(pid: Optional[int]) -> bool:
    """判断 PID 是否仍然存活。"""
    if not pid:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def kill_tree(pid: Optional[int]) -> None:
    """结束进程及其子进程；Windows 用 taskkill，其它平台用 psutil。"""
    if not pid:
        return
    if sys.platform == "win32":
        run(["taskkill", "/PID", str(pid), "/T", "/F"], timeout=10)
        return
    try:
        import psutil

        proc = psutil.Process(pid)
        for child in proc.children(recursive=True):
            try:
                child.kill()
            except Exception:
                pass
        proc.kill()
    except Exception:
        pass


def free_port(start: int = 20000, end: int = 30000) -> int:
    """在本机找一个空闲端口，用于 cloudflared 的本地指标服务。"""
    for port in range(start, end):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    return 0


def port_listening(port: int, host: str = "127.0.0.1", timeout: float = 0.6) -> bool:
    """快速检查某个端口是否可建立 TCP 连接。"""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False
