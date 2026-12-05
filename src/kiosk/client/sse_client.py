"""SSE 长连接客户端。

Client 与 Kiosk Server 保持一条 `text/event-stream` 长连接，用于接收：
    * update_available / config_changed / screensaver_updated
    * remote_command（仅 reload / restart 白名单）
    * notice

断线自动重连（指数退避），连接失败不会影响终端本地主流程。
"""

from __future__ import annotations

import json
import logging
import threading
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable, Optional

LOG = logging.getLogger("kiosk.client.sse")


class SSEClient:
    def __init__(self, base_url: str, token: str, client_id: str,
                 on_event: Callable[[str, object], None],
                 keepalive: int = 20,
                 on_state: Optional[Callable[[str, str], None]] = None,
                 channel_id: str = "",
                 message_key: str = "") -> None:
        self._base = (base_url or "").rstrip("/")
        self._token = token
        self._client_id = client_id
        # 首次订阅后拿到的频道凭据；为空表示走兼容模式（旧 Server 无频道功能）
        self._channel_id = channel_id
        self._message_key = message_key
        self._on_event = on_event
        self._on_state = on_state
        self._keepalive = max(int(keepalive), 5)
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._response = None
        self._lock = threading.Lock()

    def start(self) -> None:
        if not self._base or self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="kiosk-sse", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        with self._lock:
            response = self._response
        try:
            if response is not None:
                response.close()
        except Exception:                          # noqa: BLE001
            pass

    # ---------- 内部 ----------
    def _url(self) -> str:
        # 频道密钥走请求头而不是 URL：URL 更容易被代理/访问日志记录下来。
        params = {"client_id": self._client_id}
        query = urllib.parse.urlencode(params)
        return "%s/api/v1/events?%s" % (self._base, query)

    def _run(self) -> None:
        backoff = 1.0
        while not self._stop.is_set():
            try:
                self._connect_and_read()
                backoff = 1.0
            except Exception as exc:               # noqa: BLE001
                if self._stop.is_set():
                    break
                LOG.info("SSE 连接中断: %s（%.0fs 后重连）", exc, backoff)
                self._notify_state("offline", str(exc))
            if self._stop.wait(backoff):
                break
            backoff = min(backoff * 2, 30.0)

    def _connect_and_read(self) -> None:
        headers = {"Accept": "text/event-stream", "Cache-Control": "no-cache"}
        if self._token:
            headers["Authorization"] = "Bearer %s" % self._token
        if self._channel_id:
            headers["X-Channel-Id"] = self._channel_id
        if self._message_key:
            headers["X-Channel-Key"] = self._message_key
        request = urllib.request.Request(self._url(), headers=headers, method="GET")
        timeout = max(self._keepalive * 3, 30)
        with urllib.request.urlopen(request, timeout=timeout) as response:
            with self._lock:
                self._response = response
            self._notify_state("online", "")
            LOG.info("SSE 已连接: %s", self._base)

            event = "message"
            data_lines = []
            for raw in response:
                if self._stop.is_set():
                    break
                line = raw.decode("utf-8", "replace").rstrip("\r\n")
                if not line:
                    if data_lines:
                        self._dispatch(event, "\n".join(data_lines))
                    event, data_lines = "message", []
                    continue
                if line.startswith(":"):
                    continue                       # 注释/心跳
                if line.startswith("event:"):
                    event = line[6:].strip() or "message"
                elif line.startswith("data:"):
                    data_lines.append(line[5:].strip())

    def _dispatch(self, event: str, raw: str) -> None:
        try:
            data = json.loads(raw)
        except (ValueError, TypeError):
            data = raw
        try:
            self._on_event(event, data)
        except Exception:                          # noqa: BLE001
            LOG.exception("SSE 事件处理失败: %s", event)

    def _notify_state(self, state: str, reason: str) -> None:
        if self._on_state is None:
            return
        try:
            self._on_state(state, reason)
        except Exception:                          # noqa: BLE001
            LOG.exception("SSE 状态回调失败")
