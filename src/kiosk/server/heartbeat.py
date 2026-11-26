"""心跳接收与终端状态管理。

Server 通过心跳判断终端在线/离线；管理面板直接读取本模块的快照。
"""

from __future__ import annotations

import logging
import threading
import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from ..shared.config import sanitize_client_id, sanitize_for_display

LOG = logging.getLogger("kiosk.server.heartbeat")


@dataclass
class TerminalState:
    client_id: str
    last_seen: float = 0.0
    version: str = ""
    status: Dict[str, Any] = field(default_factory=dict)
    remote_addr: str = ""

    def to_dict(self, timeout: int, now: Optional[float] = None) -> dict:
        now = now if now is not None else time.time()
        age = max(int(now - self.last_seen), 0) if self.last_seen else timeout + 1
        return {
            "client_id": self.client_id,
            "online": age <= timeout,
            "last_seen": int(self.last_seen),
            "age": age,
            "version": self.version,
            "remote_addr": self.remote_addr,
            "status": self.status,
        }


class TerminalRegistry:
    def __init__(self, timeout: int = 60) -> None:
        self._timeout = max(int(timeout), 10)
        self._lock = threading.RLock()
        self._terminals: Dict[str, TerminalState] = {}

    def ingest(self, payload: dict, remote_addr: str = "") -> TerminalState:
        if not isinstance(payload, dict):
            raise ValueError("心跳载荷必须是对象")
        client_id = sanitize_client_id(payload.get("client_id", ""))
        if not client_id:
            # 兜底：用来源 IP 生成稳定标识，避免直接拒绝终端
            client_id = sanitize_client_id("terminal-%s" % (remote_addr or "unknown"))
        if not client_id:
            raise ValueError("缺少合法的 client_id")

        status = payload.get("status")
        if not isinstance(status, dict):
            status = {}
        state = TerminalState(
            client_id=client_id,
            last_seen=time.time(),
            version=sanitize_for_display(payload.get("version", ""), 32),
            status=status,
            remote_addr=remote_addr,
        )
        with self._lock:
            self._terminals[client_id] = state
        return state

    def get(self, client_id: str) -> Optional[TerminalState]:
        with self._lock:
            return self._terminals.get(client_id)

    def snapshot(self) -> List[dict]:
        now = time.time()
        with self._lock:
            states = list(self._terminals.values())
        return [state.to_dict(self._timeout, now) for state in
                sorted(states, key=lambda item: item.client_id)]

    def summary(self) -> dict:
        items = self.snapshot()
        online = sum(1 for item in items if item["online"])
        versions = Counter(item["version"] or "unknown" for item in items)
        return {
            "total": len(items),
            "online": online,
            "offline": len(items) - online,
            "versions": dict(versions),
        }
