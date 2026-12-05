"""消息通道管理器：首次订阅、管理员审批、密钥交换与 SSE 推送。

对应架构图里的 “First Subscribe” 时序：

    kiosk client                      kiosk server
        │                                 │
        │  register（POST /channel/register）
        │ ───────────────────────────────►│
        │                                 │── 管理员同意 → allocate client channel
        │  exchange message key            │
        │ ◄───────────────────────────────│
        │  SSE publish（携带频道+密钥）      │
        │ ◄───────────────────────────────│
        │                                 │
        │  管理员拒绝时：response deny       │
        │ ◄───────────────────────────────│

设计取舍
--------
* 记录保存在内存：Kiosk Server 通常与终端同机房、可随时重启；重启后终端会
  自动重新申请（``auto`` 模式无感，``approve`` 模式需要管理员再次批准）。
  这样做避免把“审批状态”写进数据库后还要处理迁移与并发写。
* 消息密钥只在“交换密钥”或 ``auto`` 模式的注册响应里返回，``GET /channel/status``
  永远不返回密钥，管理面板也永远拿不到密钥。
* 推送（publish）只发给已批准/已激活的终端，未批准终端即使知道事件名也收不到。
"""

from __future__ import annotations

import hmac
import logging
import re
import secrets
import threading
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from ..shared.config import sanitize_client_id, sanitize_for_display
from ..shared.protocol import (EVENT_CHANNEL_APPROVED, EVENT_CHANNEL_DENIED,
                               EVENT_CHANNEL_REVOKED, now_ts)

LOG = logging.getLogger("kiosk.server.channel")

# ---------- 终端接入状态 ----------
STATE_UNKNOWN = "unknown"
STATE_PENDING = "pending"       # 已申请，等待管理员
STATE_APPROVED = "approved"     # 已批准，可交换密钥
STATE_ACTIVE = "active"         # 已交换密钥，可正式使用 SSE
STATE_DENIED = "denied"         # 管理员拒绝
STATE_REVOKED = "revoked"       # 已批准后被吊销

# ---------- 接入模式 ----------
MODE_OFF = "off"           # 关闭审批：兼容旧客户端，SSE 不校验频道
MODE_AUTO = "auto"         # 默认：终端注册即自动批准（无需管理员）
MODE_APPROVE = "approve"   # 必须管理员在面板批准后才允许 SSE
MODE_DENY = "deny"         # 拒绝所有终端接入（维护窗口用）
MODES = (MODE_OFF, MODE_AUTO, MODE_APPROVE, MODE_DENY)

_META_KEYS = ("version", "hostname", "service", "backend")
_SAFE_ID_RE = re.compile(r"[^A-Za-z0-9_.-]+")


def _clean_meta(meta: Any) -> Dict[str, str]:
    """只保留少量已知字段，避免把终端上报的任意内容原样存进内存/面板。"""
    if not isinstance(meta, dict):
        return {}
    result: Dict[str, str] = {}
    for key in _META_KEYS:
        if key not in meta:
            continue
        value = sanitize_for_display(meta.get(key, ""), 48)
        if value:
            result[key] = value
    return result


def _new_channel_id(client_id: str) -> str:
    prefix = _SAFE_ID_RE.sub("", client_id)[:12] or "client"
    return "ch-%s-%s" % (prefix, secrets.token_hex(4))


@dataclass
class ChannelRecord:
    """一个终端的接入记录。``message_key`` 永远不进 ``public()``。"""

    client_id: str
    state: str = STATE_PENDING
    channel_id: str = ""
    message_key: str = ""
    reason: str = ""
    meta: Dict[str, str] = field(default_factory=dict)
    remote_addr: str = ""
    created_at: int = 0
    approved_at: int = 0
    key_issued_at: int = 0
    last_seen: int = 0

    def public(self) -> dict:
        """可安全展示给管理面板/终端的字段（不含密钥）。"""
        return {
            "client_id": self.client_id,
            "state": self.state,
            "channel_id": self.channel_id,
            "reason": self.reason,
            "meta": dict(self.meta),
            "remote_addr": self.remote_addr,
            "created_at": self.created_at,
            "approved_at": self.approved_at,
            "key_issued_at": self.key_issued_at,
            "last_seen": self.last_seen,
            "has_key": bool(self.message_key),
        }


class MessageChannelManager:
    """终端接入与频道管理的唯一入口。

    典型调用顺序（Server 内部）：
        register()      → 终端申请接入（自动/待审批/拒绝）
        approve()/deny()→ 管理员在面板操作
        exchange_key()  → 终端拿到消息密钥
        authorize()     → SSE 连接时校验频道与密钥
        publish()       → 业务模板向终端推送消息
    """

    def __init__(self, mode: str = MODE_AUTO, broker: Optional[Any] = None) -> None:
        normalized = str(mode or "").strip().lower()
        self.mode = normalized if normalized in MODES else MODE_AUTO
        self._broker = broker
        self._lock = threading.RLock()
        self._records: Dict[str, ChannelRecord] = {}

    # ---------- 基础设施 ----------
    @property
    def broker(self) -> Optional[Any]:
        return self._broker

    def set_broker(self, broker: Optional[Any]) -> None:
        """运行时可注入 SSEBroker；构造时也可以直接传入。"""
        self._broker = broker

    def get(self, client_id: str) -> Optional[ChannelRecord]:
        with self._lock:
            return self._records.get(sanitize_client_id(client_id))

    def _deliver(self, events: List[Tuple[str, str, Any]]) -> None:
        """把审批结果推给已建立的 SSE 连接；没有连接时静默丢弃。"""
        if self._broker is None:
            return
        for client_id, event, data in events:
            try:
                delivered = self._broker.publish(event, data, client_id)
                LOG.info("频道事件 %s → %s（%d 个连接）", event, client_id, delivered)
            except Exception:                              # noqa: BLE001
                LOG.exception("频道事件推送失败: %s %s", event, client_id)

    # ---------- 注册 ----------
    def register(self, client_id: str, meta: Any = None,
                 remote_addr: str = "") -> ChannelRecord:
        """终端申请接入（对应图中的 register）。

        返回值与当前模式有关：
            auto/off   → 直接 approved（auto 模式的响应里会带密钥）
            approve    → pending，等待管理员在面板批准
            deny       → denied
        """
        cid = sanitize_client_id(client_id)
        if not cid:
            raise ValueError("缺少合法的 client_id")

        events: List[Tuple[str, str, Any]] = []
        with self._lock:
            record = self._records.get(cid)
            if record is None:
                record = ChannelRecord(client_id=cid, created_at=now_ts())
                self._records[cid] = record
                LOG.info("终端申请接入: %s（来源 %s）", cid, remote_addr or "-")

            record.meta.update(_clean_meta(meta))
            if remote_addr:
                record.remote_addr = remote_addr
            record.last_seen = now_ts()

            # 已批准/已激活：视为重连，保持原频道与密钥，不重新审批。
            if record.state in (STATE_APPROVED, STATE_ACTIVE):
                return record
            # 被拒绝/吊销的记录只能由管理员在面板重新批准，终端重复注册不能“洗白”。
            if record.state in (STATE_DENIED, STATE_REVOKED):
                return record

            if self.mode in (MODE_AUTO, MODE_OFF):
                events = self._approve_locked(record, "自动批准")
            elif self.mode == MODE_DENY:
                events = self._deny_locked(record, "服务器已关闭终端接入")
            # approve 模式保持 pending，事件为空。

        self._deliver(events)
        return record

    # ---------- 管理员操作 ----------
    def approve(self, client_id: str, note: str = "") -> ChannelRecord:
        """管理员批准接入：分配频道并生成消息密钥（幂等）。"""
        cid = sanitize_client_id(client_id)
        with self._lock:
            record = self._records.get(cid)
            if record is None:
                raise ValueError("终端尚未申请接入: %s" % (client_id or "空"))
            # 重新批准被拒绝/吊销的终端时换新密钥，避免旧密钥继续可用。
            if record.state in (STATE_DENIED, STATE_REVOKED):
                record.channel_id = ""
                record.message_key = ""
                record.key_issued_at = 0
            events = self._approve_locked(record, note or "管理员批准")
        self._deliver(events)
        return record

    def deny(self, client_id: str, reason: str = "") -> ChannelRecord:
        """管理员拒绝接入：清空密钥，并通知已连接的终端。"""
        cid = sanitize_client_id(client_id)
        with self._lock:
            record = self._records.get(cid)
            if record is None:
                raise ValueError("终端尚未申请接入: %s" % (client_id or "空"))
            events = self._deny_locked(record, reason or "管理员拒绝接入")
        self._deliver(events)
        return record

    def revoke(self, client_id: str, reason: str = "") -> ChannelRecord:
        """吊销已批准的终端：强制断开后续 SSE 重连，直到再次批准。"""
        cid = sanitize_client_id(client_id)
        with self._lock:
            record = self._records.get(cid)
            if record is None:
                raise ValueError("终端不存在: %s" % (client_id or "空"))
            record.state = STATE_REVOKED
            record.reason = reason or "管理员吊销接入"
            record.message_key = ""
            record.key_issued_at = 0
            data = record.public()
            events = [(record.client_id, EVENT_CHANNEL_REVOKED, data)]
            LOG.warning("已吊销终端接入: %s（%s）", record.client_id, record.reason)
        self._deliver(events)
        return record

    def _approve_locked(self, record: ChannelRecord,
                        note: str) -> List[Tuple[str, str, Any]]:
        record.state = STATE_APPROVED
        record.reason = ""
        record.approved_at = now_ts()
        if not record.channel_id:
            record.channel_id = _new_channel_id(record.client_id)
        if not record.message_key:
            record.message_key = secrets.token_urlsafe(24)
        LOG.info("已批准终端接入: %s（频道 %s）", record.client_id, record.channel_id)
        return [(record.client_id, EVENT_CHANNEL_APPROVED, record.public())]

    def _deny_locked(self, record: ChannelRecord,
                     reason: str) -> List[Tuple[str, str, Any]]:
        record.state = STATE_DENIED
        record.reason = sanitize_for_display(reason, 96) or "管理员拒绝接入"
        record.message_key = ""
        record.key_issued_at = 0
        LOG.warning("已拒绝终端接入: %s（%s）", record.client_id, record.reason)
        return [(record.client_id, EVENT_CHANNEL_DENIED, record.public())]

    # ---------- 密钥交换与校验 ----------
    def exchange_key(self, client_id: str,
                     channel_id: str) -> Tuple[Optional[str], str]:
        """交换消息密钥，返回 ``(密钥, 错误原因)``。

        只有 approved/active 状态可以换密钥；重复调用返回同一把密钥，
        这样终端进程重启后不需要管理员重新批准。
        """
        cid = sanitize_client_id(client_id)
        channel_id = str(channel_id or "").strip()
        with self._lock:
            record = self._records.get(cid)
            # 先判断“终端是否存在/处于什么状态”，再判断频道号：
            # 待审批时终端还拿不到 channel_id，直接报“频道不存在”会误导排查。
            if record is None:
                return None, "终端尚未申请接入"
            if record.state == STATE_PENDING:
                return None, "等待管理员批准接入"
            if record.state in (STATE_DENIED, STATE_REVOKED):
                return None, record.reason or "接入已被拒绝"
            if not channel_id or record.channel_id != channel_id:
                return None, "频道不存在或已失效"
            if record.state not in (STATE_APPROVED, STATE_ACTIVE) or not record.message_key:
                return None, "频道状态异常，请重新申请接入"
            if record.state == STATE_APPROVED:
                record.state = STATE_ACTIVE
                record.key_issued_at = now_ts()
                LOG.info("终端已交换密钥: %s（频道 %s）",
                         record.client_id, record.channel_id)
            record.last_seen = now_ts()
            return record.message_key, ""

    def authorize(self, client_id: str, channel_id: str, key: str) -> bool:
        """校验 SSE 频道凭据；使用常量时间比较，避免时序侧信道。"""
        cid = sanitize_client_id(client_id)
        channel_id = str(channel_id or "").strip()
        provided = str(key or "")
        with self._lock:
            record = self._records.get(cid)
            if record is None or not channel_id or record.channel_id != channel_id:
                return False
            if record.state not in (STATE_APPROVED, STATE_ACTIVE):
                return False
            if not record.message_key or not provided:
                return False
            try:
                matched = hmac.compare_digest(
                    provided.encode("utf-8"), record.message_key.encode("utf-8"))
            except TypeError:
                return False
            if matched:
                record.last_seen = now_ts()
            return matched

    def guard_sse(self, client_id: str, channel_id: str, key: str,
                  remote_addr: str = "") -> Tuple[bool, str, Optional[ChannelRecord]]:
        """SSE 连接前的总闸门，返回 ``(是否允许, 原因, 记录)``。

        兼容策略：
            * 模式 off/auto 且终端没有携带频道凭据 —— 允许连接并自动登记，
              让未升级的旧客户端继续工作；
            * 模式 approve —— 必须已批准且密钥正确；
            * 模式 deny —— 一律拒绝。
        """
        cid = sanitize_client_id(client_id)
        if not cid:
            return False, "缺少客户端标识", None
        if self.mode == MODE_DENY:
            return False, "服务器已关闭终端接入", None

        if channel_id or key:
            if not self.authorize(cid, channel_id, key):
                return False, "频道凭据无效或已被吊销", None
            return True, "", self.get(cid)

        if self.mode == MODE_APPROVE:
            record = self.get(cid)
            if record is None:
                return False, "终端尚未申请接入", None
            if record.state == STATE_PENDING:
                return False, "等待管理员批准接入", None
            if record.state in (STATE_DENIED, STATE_REVOKED):
                return False, record.reason or "接入已被拒绝", None
            return False, "缺少频道凭据", None

        # off / auto：兼容旧客户端，连接时自动登记。
        record = self.register(cid, remote_addr=remote_addr)
        return True, "", record

    # ---------- 推送 ----------
    def publish(self, event: str, data: Any, client_id: Optional[str] = None) -> int:
        """向已批准终端推送；未批准终端不会收到任何业务事件。"""
        if self._broker is None:
            return 0
        if client_id is None:
            return self._broker.publish(event, data)
        cid = sanitize_client_id(client_id)
        with self._lock:
            record = self._records.get(cid)
        if record is None or record.state not in (STATE_APPROVED, STATE_ACTIVE):
            LOG.info("拒绝向未批准终端推送 %s: %s", event, client_id or "空")
            return 0
        return self._broker.publish(event, data, cid)

    # ---------- 查询 ----------
    def payload(self, record: ChannelRecord, include_key: bool = False) -> dict:
        """注册/状态接口的统一响应体。"""
        data = record.public()
        data["mode"] = self.mode
        if include_key and record.state in (STATE_APPROVED, STATE_ACTIVE):
            data["message_key"] = record.message_key
        return data

    def status_payload(self, client_id: str) -> dict:
        record = self.get(client_id)
        if record is None:
            return {"client_id": sanitize_client_id(client_id),
                    "state": STATE_UNKNOWN, "mode": self.mode}
        return self.payload(record, include_key=False)

    def list_all(self) -> List[dict]:
        with self._lock:
            records = sorted(self._records.values(),
                             key=lambda item: (item.created_at, item.client_id))
        return [record.public() for record in records]

    def summary(self) -> dict:
        with self._lock:
            states = [record.state for record in self._records.values()]
        counts = {state: states.count(state) for state in set(states)}
        return {
            "mode": self.mode,
            "total": len(states),
            "pending": counts.get(STATE_PENDING, 0),
            "approved": counts.get(STATE_APPROVED, 0) + counts.get(STATE_ACTIVE, 0),
            "active": counts.get(STATE_ACTIVE, 0),
            "denied": counts.get(STATE_DENIED, 0),
            "revoked": counts.get(STATE_REVOKED, 0),
        }
