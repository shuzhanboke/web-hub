"""会话状态与事件记录的持久化。

state.json 保存隧道会话，便于管理台重启后继续显示或停止；
events.jsonl 追加记录每次操作，方便回溯。
"""
from __future__ import annotations

import json
import os
import threading
import time
from collections import deque
from typing import Any, Optional

from . import paths


class Session:
    """一条隧道会话，包含运行状态、公网地址和日志。"""

    def __init__(self, provider: str, port: int, session_id: str = "", host: str = "127.0.0.1"):
        self.id = session_id or f"{int(time.time() * 1000):x}{os.urandom(2).hex()}"
        self.provider = provider
        self.port = port
        self.host = host
        self.status = "starting"  # starting / online / stopping / stopped / failed
        self.public_url = ""
        self.pid: Optional[int] = None
        self.error = ""
        self.hint = ""
        self.started_at = time.time()
        self.updated_at = self.started_at
        self.stopped_at = 0.0
        self.logs: deque[str] = deque(maxlen=400)
        self.meta: dict[str, Any] = {}

    def log(self, line: str) -> None:
        """追加一行带时间的日志。"""
        line = (line or "").strip()
        if not line:
            return
        stamp = time.strftime("%H:%M:%S")
        self.logs.append(f"[{stamp}] {line}")
        self.updated_at = time.time()

    def set(self, status: Optional[str] = None, url: Optional[str] = None, error: Optional[str] = None) -> None:
        """更新状态字段。"""
        if status is not None:
            self.status = status
        if url is not None:
            self.public_url = url
        if error is not None:
            self.error = error
        self.updated_at = time.time()

    def to_dict(self, include_logs: bool = True) -> dict[str, Any]:
        data = {
            "id": self.id,
            "provider": self.provider,
            "port": self.port,
            "host": self.host,
            "status": self.status,
            "public_url": self.public_url,
            "pid": self.pid,
            "error": self.error,
            "hint": self.hint,
            "started_at": self.started_at,
            "updated_at": self.updated_at,
            "stopped_at": self.stopped_at,
            "meta": self.meta,
        }
        if include_logs:
            data["logs"] = list(self.logs)
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Session":
        session = cls(
            provider=data.get("provider", ""),
            port=int(data.get("port") or 0),
            session_id=data.get("id") or "",
            host=data.get("host") or "127.0.0.1",
        )
        for key in ("status", "public_url", "error", "hint"):
            setattr(session, key, data.get(key) or "")
        session.pid = data.get("pid")
        session.started_at = float(data.get("started_at") or time.time())
        session.updated_at = float(data.get("updated_at") or session.started_at)
        session.stopped_at = float(data.get("stopped_at") or 0)
        session.meta = data.get("meta") or {}
        return session


class Store:
    """线程安全的会话容器与事件日志。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.sessions: dict[str, Session] = {}
        self._load()

    def _load(self) -> None:
        try:
            with open(paths.state_file(), "r", encoding="utf-8") as handle:
                data = json.load(handle)
            for item in data.get("sessions", []):
                session = Session.from_dict(item)
                self.sessions[session.id] = session
        except (OSError, ValueError):
            pass

    def save(self) -> None:
        """把当前会话写入 state.json。"""
        with self._lock:
            payload = {"sessions": [session.to_dict(include_logs=False) for session in self.sessions.values()]}
            tmp = paths.state_file().with_suffix(".tmp")
            try:
                with open(tmp, "w", encoding="utf-8") as handle:
                    json.dump(payload, handle, ensure_ascii=False, indent=2)
                os.replace(tmp, paths.state_file())
            except OSError:
                pass

    def add(self, session: Session) -> None:
        with self._lock:
            self.sessions[session.id] = session
            self.save()

    def get(self, session_id: str) -> Optional[Session]:
        with self._lock:
            return self.sessions.get(session_id)

    def all(self) -> list[Session]:
        with self._lock:
            return sorted(self.sessions.values(), key=lambda item: item.started_at, reverse=True)

    def remove(self, session_id: str) -> None:
        with self._lock:
            self.sessions.pop(session_id, None)
            self.save()

    def event(self, kind: str, message: str, **extra: Any) -> None:
        """追加一条事件到 events.jsonl，并限制文件大小。"""
        record = {"at": time.time(), "time": time.strftime("%Y-%m-%d %H:%M:%S"), "kind": kind, "message": message}
        record.update(extra)
        try:
            with open(paths.events_file(), "a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            if paths.events_file().stat().st_size > 2 * 1024 * 1024:
                self._trim_events()
        except OSError:
            pass

    def _trim_events(self) -> None:
        """事件文件过大时只保留最近 500 条。"""
        try:
            lines = paths.events_file().read_text(encoding="utf-8", errors="ignore").splitlines()[-500:]
            paths.events_file().write_text("\n".join(lines) + "\n", encoding="utf-8")
        except OSError:
            pass

    def events(self, limit: int = 60) -> list[dict[str, Any]]:
        try:
            lines = paths.events_file().read_text(encoding="utf-8", errors="ignore").splitlines()[-limit:]
            return [json.loads(line) for line in lines if line.strip()]
        except (OSError, ValueError):
            return []


store = Store()
