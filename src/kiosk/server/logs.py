"""日志接收与错误解析。

Client 启动时上传最近日志，Server 落盘并扫描 ERROR / CRITICAL / Traceback，
结果供管理面板展示。断网类问题由 Client 自行提示，不在这里重复计入错误。
"""

from __future__ import annotations

import logging
import os
import re
import threading
import time
from collections import deque
from typing import Deque, Dict, List, Optional

from ..shared.config import sanitize_client_id, sanitize_for_display

LOG = logging.getLogger("kiosk.server.logs")

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07")
_MAX_LINES = 5000
_MAX_LINE_CHARS = 800


class LogStore:
    def __init__(self, directory: str, memory_limit: int = 500) -> None:
        self._dir = directory
        self._lock = threading.RLock()
        self._errors: Deque[dict] = deque(maxlen=max(int(memory_limit), 50))
        os.makedirs(self._dir, mode=0o750, exist_ok=True)

    # ---------- 接收 ----------
    def ingest(self, payload: dict, remote_addr: str = "") -> dict:
        if not isinstance(payload, dict):
            raise ValueError("日志载荷必须是对象")
        client_id = sanitize_client_id(payload.get("client_id", ""))
        if not client_id:
            client_id = sanitize_client_id("terminal-%s" % (remote_addr or "unknown"))
        if not client_id:
            raise ValueError("缺少合法的 client_id")

        raw_lines = payload.get("lines")
        if not isinstance(raw_lines, list):
            raw_lines = []
        version = sanitize_for_display(payload.get("version", ""), 32)
        log_type = sanitize_for_display(payload.get("log_type", "runtime"), 32)

        lines = [_clean(line) for line in raw_lines[-_MAX_LINES:]]
        lines = [line for line in lines if line]

        path = self._path(client_id)
        with self._lock:
            try:
                with open(path, "a", encoding="utf-8") as handle:
                    handle.write("# ---- %s upload type=%s version=%s ----\n"
                                 % (time.strftime("%Y-%m-%d %H:%M:%S"), log_type, version))
                    for line in lines:
                        handle.write(line + "\n")
                os.chmod(path, 0o600)
            except OSError as exc:
                LOG.warning("日志落盘失败 %s: %s", path, exc)

        found = 0
        for line in lines:
            level = _error_level(line)
            if not level:
                continue
            found += 1
            self._errors.append({
                "client_id": client_id,
                "ts": int(time.time()),
                "level": level,
                "line": line[:400],
            })

        LOG.info("接收终端日志 %s：%d 行，识别错误 %d 条", client_id, len(lines), found)
        return {"client_id": client_id, "accepted": len(lines), "errors": found}

    # ---------- 查询 ----------
    def recent_errors(self, limit: int = 100) -> List[dict]:
        with self._lock:
            items = list(self._errors)
        return items[-max(int(limit), 1):][::-1]

    def error_count(self) -> int:
        with self._lock:
            return len(self._errors)

    def tail(self, client_id: str, limit: int = 200) -> List[str]:
        client_id = sanitize_client_id(client_id)
        if not client_id:
            return []
        path = self._path(client_id)
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as handle:
                lines = handle.readlines()
        except OSError:
            return []
        return [_clean(line) for line in lines[-max(int(limit), 1):] if _clean(line)]

    def clients(self) -> List[str]:
        try:
            names = os.listdir(self._dir)
        except OSError:
            return []
        return sorted(os.path.splitext(name)[0] for name in names if name.endswith(".log"))

    # ---------- 内部 ----------
    def _path(self, client_id: str) -> str:
        return os.path.join(self._dir, "%s.log" % client_id)


def _clean(line) -> str:
    text = _ANSI_RE.sub("", str(line or "")).rstrip("\r\n")
    return sanitize_for_display(text, _MAX_LINE_CHARS)


def _error_level(line: str) -> Optional[str]:
    upper = line.upper()
    if "CRITICAL" in upper or "FATAL" in upper:
        return "critical"
    if "ERROR" in upper or "EXCEPTION" in upper:
        return "error"
    if "TRACEBACK (MOST RECENT CALL LAST)" in upper:
        return "traceback"
    return None
