"""心跳发送器：Client 定期向 Kiosk Server 报告存活与运行状态。

网络不可达时由 Client 自行判定并通知界面（`on_state("offline", reason)`），
不把"断网"当成 Server 侧错误上报；只有非网络类异常才写日志等待 Server 解析。
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Callable, Optional

from ..shared.protocol import Result

LOG = logging.getLogger("kiosk.client.heartbeat")


class Heartbeat:
    def __init__(self, transport, client_id: str, version: str, interval: int,
                 status_provider: Callable[[], dict],
                 on_state: Optional[Callable[[str, str], None]] = None) -> None:
        self._transport = transport
        self._client_id = client_id
        self._version = version
        self._interval = max(int(interval), 5)
        self._status_provider = status_provider
        self._on_state = on_state
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._state = "unknown"

    @property
    def state(self) -> str:
        return self._state

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="kiosk-heartbeat", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        # 错开启动瞬间：先让日志上传/页面加载完成，再发第一次心跳
        if self._stop.wait(2.0):
            return
        while not self._stop.is_set():
            self._beat()
            if self._stop.wait(self._interval):
                break

    def _beat(self) -> None:
        try:
            status = self._status_provider() or {}
        except Exception:                          # noqa: BLE001
            LOG.exception("心跳状态采集失败")
            status = {}
        payload = {
            "client_id": self._client_id,
            "version": self._version,
            "ts": int(time.time()),
            "status": status,
        }
        result: Result = self._transport.request(
            "POST", "/api/v1/heartbeat", payload, timeout=max(self._interval, 5)
        )
        if result.ok:
            self._set_state("online", "")
        else:
            self._set_state("offline", result.error)

    def _set_state(self, state: str, reason: str) -> None:
        if state == self._state:
            return
        self._state = state
        if state == "online":
            LOG.info("心跳恢复，Server 在线")
        else:
            # 断网属于终端本地可感知问题：只提示并记录，不向 Server 重复报错
            LOG.warning("Server 不可达，终端继续离线运行: %s", reason)
        if self._on_state is not None:
            try:
                self._on_state(state, reason)
            except Exception:                      # noqa: BLE001
                LOG.exception("心跳状态回调失败")
