"""Client 首次订阅：申请接入 → 等待审批 → 交换密钥 → 启动 SSE。

对应架构图 “First Subscribe”：

    register → 管理员同意 → allocate client channel → exchange message key → SSE publish
                     └──── 管理员拒绝 → response deny

行为约定
--------
* Server 未启用该功能（旧版本）时，注册接口返回 404，注册器自动回退到
  “兼容模式”：不携带频道凭据直接连 SSE，保证升级期间不中断。
* 等待审批时不阻塞主线程：注册器在后台线程轮询，页面照常营业。
* 被拒绝时终端不退出，只把状态推给页面并降低重试频率；
  管理员之后在面板批准，终端下一轮轮询即可恢复。
"""

from __future__ import annotations

import logging
import threading
from typing import Any, Callable, Dict, Optional, Tuple

from ..shared.protocol import unwrap

LOG = logging.getLogger("kiosk.client.channel")

STATE_REGISTERING = "registering"
STATE_PENDING = "pending"
STATE_APPROVED = "approved"
STATE_DENIED = "denied"
STATE_LEGACY = "legacy"       # 服务端不支持频道，走旧路径
STATE_OFFLINE = "offline"     # 网络/服务不可达

# 与服务端 channel.py 的状态保持一致，避免两边各写一套字符串。
_APPROVED_STATES = ("approved", "active")
_DENIED_STATES = ("denied", "revoked")


class ChannelRegistrar:
    """后台注册器。成功后通过 ``on_ready(channel_id, message_key)`` 通知调用方。"""

    def __init__(self, transport, client_id: str,
                 meta_provider: Optional[Callable[[], dict]] = None,
                 on_state: Optional[Callable[[str, str], None]] = None,
                 on_ready: Optional[Callable[[str, str], None]] = None,
                 poll_interval: int = 5,
                 retry_interval: int = 60) -> None:
        self._transport = transport
        self._client_id = client_id
        self._meta_provider = meta_provider
        self._on_state = on_state
        self._on_ready = on_ready
        self._poll_interval = max(int(poll_interval), 2)
        self._retry_interval = max(int(retry_interval), 10)
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._state = ""
        self._last_ready: Optional[Tuple[str, str]] = None
        self._lock = threading.Lock()

    @property
    def state(self) -> str:
        return self._state

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="kiosk-channel", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    # ---------- 主循环 ----------
    def _run(self) -> None:
        backoff = 1.0
        while not self._stop.is_set():
            state, data, reason = self._register()

            if state == STATE_LEGACY:
                self._emit_state(STATE_LEGACY, reason)
                # 不携带频道凭据，走旧版 SSE 兼容路径
                self._emit_ready("", "")
                return

            if state == STATE_APPROVED:
                channel_id = str(data.get("channel_id", ""))
                message_key = str(data.get("message_key", ""))
                if not message_key:
                    # approve 模式下密钥不随注册响应下发，需要单独交换
                    message_key, reason = self._exchange_key(channel_id)
                if message_key:
                    self._emit_state(STATE_APPROVED, "")
                    self._emit_ready(channel_id, message_key)
                    if self._monitor(channel_id):
                        # 权限被吊销或服务端重启：回到外层重新申请
                        backoff = 1.0
                    continue
                # 交换密钥失败按“待审批”处理，下一轮继续尝试
                state, reason = STATE_PENDING, reason or "密钥交换失败"

            if state == STATE_PENDING:
                self._emit_state(STATE_PENDING, reason or "等待管理员批准接入")
                self._wait(self._poll_interval)
                continue

            if state == STATE_DENIED:
                self._emit_state(STATE_DENIED, reason or "管理员拒绝接入")
                self._wait(self._retry_interval)
                continue

            # 网络不可达 / 服务端异常
            self._emit_state(STATE_OFFLINE, reason or "Server 不可达")
            self._wait(backoff)
            backoff = min(backoff * 2, float(self._retry_interval))

    # ---------- 协议调用 ----------
    def _meta(self) -> dict:
        if self._meta_provider is None:
            return {}
        try:
            data = self._meta_provider()
            return data if isinstance(data, dict) else {}
        except Exception:                                  # noqa: BLE001
            LOG.debug("采集终端信息失败", exc_info=True)
            return {}

    def _register(self) -> Tuple[str, Dict[str, Any], str]:
        payload = {"client_id": self._client_id, "meta": self._meta()}
        result = self._transport.request(
            "POST", "/api/v1/channel/register", payload,
            timeout=max(self._poll_interval * 2, 5),
        )
        if result.status == 404:
            return STATE_LEGACY, {}, "服务端未启用接入审批"
        if not result.ok:
            return STATE_OFFLINE, {}, result.error or "接入申请失败"

        data = unwrap(result.data, {}) or {}
        state = str(data.get("state", "")).strip()
        if state in _APPROVED_STATES:
            return STATE_APPROVED, data, ""
        if state == STATE_PENDING:
            return STATE_PENDING, data, str(data.get("reason", ""))
        if state in _DENIED_STATES:
            return STATE_DENIED, data, str(data.get("reason", ""))
        return STATE_OFFLINE, {}, "接入响应格式不正确"

    def _exchange_key(self, channel_id: str) -> Tuple[str, str]:
        if not channel_id:
            return "", "服务端未分配频道"
        result = self._transport.request(
            "POST", "/api/v1/channel/key",
            {"client_id": self._client_id, "channel_id": channel_id},
            timeout=max(self._poll_interval * 2, 5),
        )
        if not result.ok:
            return "", result.error or "密钥交换失败"
        data = unwrap(result.data, {}) or {}
        key = str(data.get("message_key", ""))
        return (key, "") if key else ("", "密钥交换响应缺少 message_key")

    def _status(self, channel_id: str) -> Tuple[str, Dict[str, Any], str]:
        result = self._transport.request(
            "POST", "/api/v1/channel/status", {"client_id": self._client_id},
            timeout=max(self._poll_interval * 2, 5),
        )
        if result.status == 404:
            return STATE_LEGACY, {}, "服务端未启用接入审批"
        if not result.ok:
            return STATE_OFFLINE, {}, result.error or "状态查询失败"
        data = unwrap(result.data, {}) or {}
        state = str(data.get("state", "")).strip()
        if state in _APPROVED_STATES:
            return STATE_APPROVED, data, ""
        if state in _DENIED_STATES:
            return STATE_DENIED, data, str(data.get("reason", ""))
        return STATE_PENDING, data, str(data.get("reason", ""))

    def _monitor(self, channel_id: str) -> bool:
        """已批准后持续观察状态；返回 True 表示需要重新申请。"""
        while not self._stop.is_set():
            if self._stop.wait(self._poll_interval):
                return False
            state, _data, reason = self._status(channel_id)
            if state == STATE_APPROVED:
                continue
            if state == STATE_DENIED:
                # 状态变化交给外层统一等待/重试，避免这里和主循环各等一次
                self._emit_state(STATE_DENIED, reason or "接入已被吊销")
                return True
            if state == STATE_LEGACY:
                self._emit_state(STATE_LEGACY, reason)
                self._emit_ready("", "")
                return False
            if state == STATE_PENDING:
                # 例如 Server 重启后内存记录丢失，重新申请即可
                return True
            self._emit_state(STATE_OFFLINE, reason or "状态查询失败")
        return False

    # ---------- 回调 ----------
    def _wait(self, seconds: float) -> None:
        self._stop.wait(max(float(seconds), 0.5))

    def _emit_state(self, state: str, reason: str) -> None:
        with self._lock:
            if state == self._state:
                return
            self._state = state
        LOG.info("接入状态: %s%s", state, ("（%s）" % reason) if reason else "")
        if self._on_state is None:
            return
        try:
            self._on_state(state, reason)
        except Exception:                                  # noqa: BLE001
            LOG.exception("接入状态回调失败")

    def _emit_ready(self, channel_id: str, message_key: str) -> None:
        token = (channel_id, message_key)
        with self._lock:
            if token == self._last_ready:
                return
            self._last_ready = token
        LOG.info("频道就绪: %s", channel_id or "兼容模式（无频道）")
        if self._on_ready is None:
            return
        try:
            self._on_ready(channel_id, message_key)
        except Exception:                                  # noqa: BLE001
            LOG.exception("频道就绪回调失败")
