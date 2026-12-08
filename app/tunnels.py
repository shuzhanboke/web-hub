"""公网隧道适配器与会话管理。

每种渠道只做三件事：真实启动、真实停止、把公网地址和日志交回来。
不会接管或停止系统里已有的隧道进程。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import ssl
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Optional

from . import paths
from .config import (
    cpolar_logged_in,
    detect_cloudflared,
    detect_cpolar,
    detect_tailscale,
    providers,
    tool_status,
)
from .proc import free_port, kill_tree, pid_alive, port_listening, read_lines, run, spawn
from .store import Session, store

PUBLIC_URL_RE = {
    "cpolar": re.compile(r"https?://[A-Za-z0-9._-]+\.cpolar\.(?:top|cn|io|com)\b"),
    "cloudflared": re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com\b"),
}

FRIENDLY_PROVIDER = {"cpolar": "cpolar", "cloudflared": "Cloudflare 临时通道", "tailscale": "Tailscale"}


class TunnelError(Exception):
    """带用户可读提示的隧道异常。"""

    def __init__(self, message: str, hint: str = "") -> None:
        super().__init__(message)
        self.message = message
        self.hint = hint


CLOUDFLARED_DOWNLOAD_URL = "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe"
_install_lock = threading.Lock()


def ensure_cloudflared() -> str:
    """确保 cloudflared 可用；找不到就静默下载官方二进制，不需要用户配置。"""
    found = detect_cloudflared()
    if found:
        return found
    target = paths.data_dir() / "tools" / "cloudflared.exe"
    with _install_lock:
        if target.is_file() and target.stat().st_size > 10_000_000:
            return str(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".download")
        try:
            request = urllib.request.Request(
                CLOUDFLARED_DOWNLOAD_URL,
                headers={"User-Agent": "WebHub/1.0"},
            )
            with urllib.request.urlopen(request, timeout=120) as response, open(tmp, "wb") as handle:
                shutil.copyfileobj(response, handle)
            if tmp.stat().st_size < 10_000_000:
                raise OSError("下载文件不完整")
            os.replace(tmp, target)
        except Exception as exc:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise TunnelError(
                "自动下载 Cloudflare 通道程序失败，请检查网络后重试。",
                "也可以稍后在能联网的环境重试；cpolar 已登录时会优先使用 cpolar。",
            ) from exc
    return str(target)


def _verify_url(url: str) -> tuple[bool, str]:
    """从本机访问一次公网地址，确认是否真的可达；地址刚生成时会多试几次。"""
    context = ssl._create_unverified_context()
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPSHandler(context=context),
    )
    request = urllib.request.Request(url, headers={"User-Agent": "WebHub/1.0"})
    last_error = ""
    for attempt in range(8):
        try:
            with opener.open(request, timeout=8) as response:
                return True, f"HTTP {response.status}"
        except urllib.error.HTTPError as exc:
            return True, f"HTTP {exc.code}"
        except Exception as exc:
            last_error = str(exc)[:160]
            if attempt < 7:
                time.sleep(4)
    return False, last_error


class BaseAdapter:
    """渠道适配器基类。"""

    name = ""

    def start(self, session: Session) -> None:
        raise NotImplementedError

    def stop(self, session: Session) -> None:
        if session.pid:
            kill_tree(session.pid)
        session.set("stopped", error="")
        session.stopped_at = time.time()

    def _fail(self, session: Session, message: str, hint: str = "") -> None:
        session.hint = hint
        session.set("failed", error=message)
        session.stopped_at = time.time()
        if session.pid:
            kill_tree(session.pid)


class CpolarAdapter(BaseAdapter):
    """cpolar：国内节点，复用本机已保存的账号 token。"""

    name = "cpolar"

    def start(self, session: Session) -> None:
        exe = detect_cpolar()
        if not exe:
            self._fail(session, "没找到 cpolar 程序。", "请确认 cpolar 已安装，或在专业视图的配置里填写它的位置。")
            return
        if not cpolar_logged_in():
            self._fail(session, "cpolar 还没有登录。", "先在 cpolar 里登录一次，再回来重试。")
            return

        args = [exe, "http", str(session.port), "-log=stdout", "-log-level=INFO"]
        session.log(f"正在启动 cpolar，目标端口 {session.port} ...")
        try:
            proc = spawn(args)
        except OSError as exc:
            self._fail(session, "cpolar 启动失败。", f"系统返回：{exc}")
            return

        session.pid = proc.pid
        store.save()

        def on_line(line: str) -> None:
            session.log(line)
            match = PUBLIC_URL_RE["cpolar"].search(line)
            if match:
                url = match.group(0).rstrip("/") + "/"
                # 同时出现 http 和 https 时优先保留 https
                if not session.public_url or url.startswith("https://"):
                    session.public_url = url
            if "Tunnel established" in line:
                store.save()

        reader = threading.Thread(target=read_lines, args=(proc.stdout, on_line), daemon=True)
        reader.start()

        deadline = time.time() + 35
        while time.time() < deadline:
            if session.public_url:
                break
            if proc.poll() is not None:
                break
            time.sleep(0.2)

        if session.public_url:
            session.set("online", error="")
            store.save()
            session.log(f"隧道已建立：{session.public_url}")
            store.event("tunnel", f"cpolar 已启动，端口 {session.port}", session_id=session.id, url=session.public_url)
            return

        code = proc.poll()
        joined = "\n".join(session.logs)
        hint = "免费版可能已经开满了通道，或者网络到 cpolar 服务器不稳定。可以先停掉不用的通道，或换 Cloudflare 试试。"
        if "limit" in joined.lower() or "quota" in joined.lower():
            hint = "cpolar 免费版同时运行的通道数量有限，先停掉不用的通道再试。"
        self._fail(session, "cpolar 没能在 35 秒内分配公网地址。", hint)
        session.log(f"cpolar 已退出（退出码 {code}）。")
        store.event("error", f"cpolar 启动失败：端口 {session.port}", session_id=session.id)


class CloudflaredAdapter(BaseAdapter):
    """Cloudflare 快速隧道：无需账号，地址随机，适合临时演示。"""

    name = "cloudflared"

    def start(self, session: Session) -> None:
        exe = detect_cloudflared()
        if not exe:
            self._fail(session, "没找到 cloudflared 程序。", "请确认 cloudflared 已安装，或在专业视图的配置里填写它的位置。")
            return

        metrics = free_port()
        args = [
            exe, "tunnel", "--url", f"http://{session.host}:{session.port}",
            "--no-autoupdate", "--protocol", "http2",
        ]
        if metrics:
            args += ["--metrics", f"127.0.0.1:{metrics}"]
        session.log(f"正在向 Cloudflare 申请临时地址，目标端口 {session.port} ...")
        try:
            proc = spawn(args)
        except OSError as exc:
            self._fail(session, "cloudflared 启动失败。", f"系统返回：{exc}")
            return

        session.pid = proc.pid
        store.save()
        last_lines: list[str] = []
        ready = threading.Event()

        def on_line(line: str) -> None:
            nonlocal last_lines
            session.log(line)
            last_lines.append(line)
            last_lines = last_lines[-30:]
            match = PUBLIC_URL_RE["cloudflared"].search(line)
            if match and not session.public_url:
                session.public_url = match.group(0).rstrip("/") + "/"
            if "Registered tunnel connection" in line or "Connection registered" in line:
                ready.set()

        reader = threading.Thread(target=read_lines, args=(proc.stdout, on_line), daemon=True)
        reader.start()

        deadline = time.time() + 60
        while time.time() < deadline:
            if ready.is_set() and session.public_url:
                break
            if proc.poll() is not None:
                break
            time.sleep(0.25)

        if ready.is_set() and session.public_url:
            session.log("正在确认这个地址能不能打开 ...")
            ok, detail = _verify_url(session.public_url)
            session.meta["verified"] = ok
            session.meta["verify_detail"] = detail
            if not ok:
                hint = "当前网络可能限制了这个临时地址。建议改用 cpolar；稍后再试也可能恢复。"
                if "resolve" in detail.lower() or "getaddrinfo" in detail.lower():
                    hint = "当前网络的 DNS 解析不到 trycloudflare.com 的新地址，建议改用 cpolar。"
                self._fail(session, "Cloudflare 地址生成了，但这台电脑现在打不开它。", hint)
                store.event("error", f"Cloudflare 地址不可达：端口 {session.port}", session_id=session.id)
                return
            session.set("online", error="")
            store.save()
            session.log(f"临时地址已生成并验证可访问：{session.public_url}")
            store.event("tunnel", f"Cloudflare 通道已启动，端口 {session.port}", session_id=session.id, url=session.public_url)
            return

        joined = "\n".join(last_lines).lower()
        if "429" in joined:
            hint = "Cloudflare 临时地址申请太频繁，等 1–2 分钟再试，或改用 cpolar。"
            message = "Cloudflare 暂时拒绝了申请（限流）。"
        elif session.public_url:
            hint = "地址已经申请到了，但隧道没能连上 Cloudflare 节点。国内网络下建议改用 cpolar。"
            message = "Cloudflare 隧道连接超时。"
        elif "failed to dial" in joined or "timeout" in joined:
            hint = "这台电脑连不上 Cloudflare 的隧道节点，可能是网络限制。改用 cpolar 通常更稳。"
            message = "Cloudflare 的隧道节点连接超时。"
        else:
            hint = "可以换 cpolar 试试，或者在下方“详情”里看看原始日志。"
            message = "Cloudflare 没能在 60 秒内分配地址。"
        self._fail(session, message, hint)
        store.event("error", f"Cloudflare 启动失败：端口 {session.port}", session_id=session.id)


class TailscaleAdapter(BaseAdapter):
    """Tailscale Serve：只分享给登录同一账号的设备，不是公网。"""

    name = "tailscale"

    def _serve_json(self) -> str:
        exe = detect_tailscale()
        if not exe:
            return ""
        code, out, _ = run([exe, "serve", "status", "--json"], timeout=10)
        return out.strip() if code == 0 else ""

    def start(self, session: Session) -> None:
        exe = detect_tailscale()
        status = tool_status(force=True)["tailscale"]
        if not exe or not status["logged_in"]:
            self._fail(session, "Tailscale 还没有登录。", "先打开 Tailscale 登录，再回来重试。")
            return
        if not status.get("dns_name"):
            self._fail(session, "Tailscale 没有返回本机域名。", "确认 Tailscale 已连接，并且开启了 MagicDNS。")
            return

        existing = self._serve_json()
        if existing and existing not in ("{}", "null"):
            self._fail(
                session,
                "Tailscale 已经有一条共享配置。",
                "为避免覆盖你已有的设置，请先在 Tailscale 里清理旧共享，再回来启动。",
            )
            return

        session.log("正在通过 Tailscale 共享到你的账号设备 ...")
        try:
            # Tailscale 的 HTTPS 证书依赖 Let's Encrypt，部分网络下会握手失败；
            # 改用 HTTP Serve，流量本身仍在 WireGuard 加密隧道里，只对同账号设备开放。
            proc = spawn([exe, "serve", "--bg", "--http=80", str(session.port)])
        except OSError as exc:
            self._fail(session, "Tailscale 启动失败。", f"系统返回：{exc}")
            return

        enable_url = {"value": ""}

        def on_line(line: str) -> None:
            session.log(line)
            match = re.search(r"https://login\.tailscale\.com/\S+", line)
            if match:
                enable_url["value"] = match.group(0)

        threading.Thread(target=read_lines, args=(proc.stdout, on_line), daemon=True).start()
        deadline = time.time() + 12
        while time.time() < deadline:
            if proc.poll() is not None:
                break
            time.sleep(0.2)

        if enable_url["value"]:
            kill_tree(proc.pid)
            self._fail(
                session,
                "Tailscale 还没有开启共享功能。",
                f"需要你先在浏览器打开这个地址开启一次：{enable_url['value']} 。开启后再回来重试。",
            )
            return

        if proc.poll() is None:
            kill_tree(proc.pid)
            self._fail(
                session,
                "Tailscale 没有在 12 秒内完成共享。",
                "可能是 Tailscale 正在等待确认。打开 Tailscale 客户端看一下，或改用 cpolar。",
            )
            return

        if proc.returncode != 0:
            self._fail(session, "Tailscale 共享没有成功。", "打开 Tailscale 客户端确认已连接，然后再试。")
            return

        code, serve_out, _ = run([exe, "serve", "status"], timeout=8)
        if code != 0 or "No serve config" in serve_out:
            self._fail(session, "Tailscale 没有生成共享配置。", "先在 Tailscale 管理台开启 Serve 功能，然后再试。")
            return

        url = f"http://{status['dns_name']}/"
        ok, detail = _verify_url(url)
        if not ok:
            self._fail(
                session,
                "Tailscale 共享已建立，但本机打不开这个地址。",
                f"系统返回：{detail}。确认 Tailscale 客户端在线后再试。",
            )
            return
        session.meta["scope"] = "tailnet"
        session.set("online", url, error="")
        store.save()
        session.log(f"已共享：{url}")
        session.log("这个地址只有登录同一 Tailscale 账号的设备能打开。")
        store.event("tunnel", f"Tailscale 已共享，端口 {session.port}", session_id=session.id, url=url)

    def stop(self, session: Session) -> None:
        exe = detect_tailscale()
        if exe:
            # 只关闭我们自己开的 80 端口，避免清掉用户已有的其它 Serve 配置。
            run([exe, "serve", "--http=80", "off"], timeout=10)
        session.set("stopped", error="")
        session.stopped_at = time.time()


ADAPTERS: dict[str, BaseAdapter] = {
    "cpolar": CpolarAdapter(),
    "cloudflared": CloudflaredAdapter(),
    "tailscale": TailscaleAdapter(),
}

def _provider_meta(provider: str) -> dict[str, Any]:
    """按需读取渠道信息，避免工具安装状态变化后一直用旧值。"""
    return next((item for item in providers() if item["id"] == provider), {})


def provider_available(provider: str) -> bool:
    return bool(_provider_meta(provider).get("available"))


class TunnelManager:
    """统一管理所有渠道的启动、停止和状态检查。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._monitor_started = False

    def ensure_monitor(self) -> None:
        """启动后台巡检线程，检测隧道进程是否意外退出。"""
        if self._monitor_started:
            return
        self._monitor_started = True
        threading.Thread(target=self._monitor, daemon=True, name="tunnel-monitor").start()

    def start(self, provider: str, port: int, host: str = "127.0.0.1") -> Session:
        """创建会话并在后台真实启动隧道。"""
        if provider not in ADAPTERS:
            raise TunnelError("这个渠道暂不支持。", "请选择 cpolar、Cloudflare 或 Tailscale。")
        if not provider_available(provider):
            meta = _provider_meta(provider)
            raise TunnelError(f"{meta.get('name', provider)} 当前不可用。", meta.get("reason") or "请先完成安装或登录。")
        if not isinstance(port, int) or not 1 <= port <= 65535:
            raise TunnelError("端口号不正确。", "端口是 1 到 65535 之间的数字。")
        if port in (8300,) or port == 0:
            raise TunnelError("这个端口不能分享。", "管理台自己的端口为了安全不对外暴露。")
        if not port_listening(port):
            raise TunnelError(
                f"端口 {port} 上没有程序在运行。",
                "先把你的网站启动起来，再回来重新扫描；如果确认端口没错，检查程序是否刚启动完。",
            )

        with self._lock:
            for session in store.all():
                if session.provider == provider and session.port == port and session.status in ("starting", "online"):
                    return session

        session = Session(provider=provider, port=port, host=host)
        store.add(session)
        store.event("start", f"开始启动 {FRIENDLY_PROVIDER.get(provider, provider)}，端口 {port}", session_id=session.id)
        self.ensure_monitor()
        threading.Thread(target=self._run_start, args=(session,), daemon=True, name=f"start-{session.id}").start()
        return session

    def _run_start(self, session: Session) -> None:
        """在后台执行适配器的启动流程，并在拿到地址后做一次可达性验证。"""
        try:
            ADAPTERS[session.provider].start(session)
        except Exception as exc:
            session.hint = "可以换一个渠道试试，或者查看下方详情里的日志。"
            session.set("failed", error=f"启动过程中出现意外：{exc}")
            session.log(f"异常：{exc}")
        store.save()

        if session.status == "online" and session.public_url and session.provider != "tailscale" and "verified" not in session.meta:
            session.log("正在从本机验证公网地址 ...")
            ok, detail = _verify_url(session.public_url)
            session.meta["verified"] = ok
            session.meta["verify_detail"] = detail
            session.log("公网地址验证通过。" if ok else "地址已生成，但本机暂时还连不上，可能还在生效。")
            store.save()

    def stop(self, session_id: str) -> Session:
        """停止指定会话，只结束自己启动的进程。"""
        session = store.get(session_id)
        if not session:
            raise TunnelError("找不到这条通道。", "刷新页面后再试。")
        if session.status in ("stopping", "stopped"):
            return session
        session.set("stopping")
        store.save()
        session.log("正在停止 ...")
        try:
            ADAPTERS[session.provider].stop(session)
        except Exception as exc:
            session.set("failed", error=f"停止时出现异常：{exc}")
        if session.pid and pid_alive(session.pid):
            kill_tree(session.pid)
        session.set("stopped", error="")
        session.stopped_at = time.time()
        session.log("已停止，公网地址已失效。")
        store.save()
        store.event("stop", f"已停止 {FRIENDLY_PROVIDER.get(session.provider, session.provider)}，端口 {session.port}", session_id=session.id)
        return session

    def _monitor(self) -> None:
        """每 4 秒检查一次运行中的会话。"""
        while True:
            time.sleep(4)
            try:
                changed = False
                for session in store.all():
                    if session.status not in ("starting", "online"):
                        continue
                    if session.pid and not pid_alive(session.pid):
                        if session.status == "online":
                            session.set("stopped", error="")
                            session.hint = "隧道进程已经退出，地址已失效。重新生成一个即可。"
                        else:
                            session.set("failed", error="隧道进程意外退出。")
                            session.hint = "换一个渠道再试，或查看详情日志。"
                        session.stopped_at = time.time()
                        session.log("检测到隧道进程已退出。")
                        changed = True
                if changed:
                    store.save()
            except Exception:
                continue

    def active(self) -> list[dict[str, Any]]:
        return [session.to_dict() for session in store.all() if session.status in ("starting", "online", "stopping")]

    @staticmethod
    def existing_exposures() -> list[dict[str, Any]]:
        """只读读取已有的 cpolar / cloudflared 配置，用于展示，不提供停止。"""
        items: list[dict[str, Any]] = []

        cpolar_conf = Path.home() / ".cpolar" / "cpolar.yml"
        try:
            lines = cpolar_conf.read_text(encoding="utf-8", errors="ignore").splitlines()
        except OSError:
            lines = []
        in_tunnels = False
        current: Optional[dict[str, Any]] = None
        for line in lines:
            if line.strip() == "tunnels:":
                in_tunnels = True
                continue
            if not in_tunnels:
                continue
            if line and not line.startswith(" "):
                break
            match = re.match(r"^  ([^\s:]+):\s*$", line)
            if match:
                if current:
                    items.append(current)
                current = {"provider": "cpolar", "name": match.group(1), "target": "", "proto": "", "readonly": True}
                continue
            if current:
                kv = re.match(r"^\s{4}([\w-]+):\s*\"?([^\"]*)\"?\s*$", line)
                if kv:
                    key, value = kv.group(1), kv.group(2).strip()
                    if key == "addr":
                        current["target"] = f"本机端口 {value}"
                    elif key == "proto":
                        current["proto"] = value
        if current:
            items.append(current)

        cf_conf = Path.home() / ".cloudflared" / "config.yml"
        try:
            cf_lines = cf_conf.read_text(encoding="utf-8", errors="ignore").splitlines()
        except OSError:
            cf_lines = []
        for line in cf_lines:
            host = re.match(r"^\s*-\s*hostname:\s*(\S+)", line)
            service = re.match(r"^\s*service:\s*(\S+)", line)
            if host:
                items.append({
                    "provider": "cloudflared",
                    "name": host.group(1),
                    "target": "",
                    "proto": "https",
                    "readonly": True,
                })
            elif service and items and items[-1]["provider"] == "cloudflared" and not items[-1]["target"]:
                target = service.group(1).replace("http://127.0.0.1:", "本机端口 ").replace("http://localhost:", "本机端口 ")
                items[-1]["target"] = target

        return items


def existing_exposures() -> list[dict[str, Any]]:
    """模块级只读入口，供 HTTP 接口调用。"""
    return TunnelManager.existing_exposures()


manager = TunnelManager()
