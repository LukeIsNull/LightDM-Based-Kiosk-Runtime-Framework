"""Client / Server 共享协议：返回模型、事件名与通用响应封装。

所有 HTTP 接口统一返回：

    {"ok": true,  "data": {...}, "error": ""}
    {"ok": false, "data": null, "error": "原因"}
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Optional

# ---------- SSE 事件名 ----------
EVENT_CONNECTED = "connected"
EVENT_UPDATE_AVAILABLE = "update_available"
EVENT_CONFIG_CHANGED = "config_changed"
EVENT_SCREENSAVER_UPDATED = "screensaver_updated"
EVENT_REMOTE_COMMAND = "remote_command"
EVENT_NOTICE = "notice"

# ---------- 首次订阅（接入审批）事件 ----------
# 与 shared/templates.py 的 MSG_CHANNEL_* 对应：消息类型描述“协议语义”，
# 事件名描述“SSE 传输时的 event 字段”，两者保持一一对应便于排查。
EVENT_CHANNEL_APPROVED = "channel_approved"
EVENT_CHANNEL_DENIED = "channel_denied"
EVENT_CHANNEL_REVOKED = "channel_revoked"

SSE_EVENTS = (
    EVENT_CONNECTED,
    EVENT_UPDATE_AVAILABLE,
    EVENT_CONFIG_CHANGED,
    EVENT_SCREENSAVER_UPDATED,
    EVENT_REMOTE_COMMAND,
    EVENT_NOTICE,
    EVENT_CHANNEL_APPROVED,
    EVENT_CHANNEL_DENIED,
    EVENT_CHANNEL_REVOKED,
)

# 允许 Server 通过 SSE 下发的远程命令（白名单，绝不下发任意可执行内容）
REMOTE_COMMANDS = ("reload", "restart")

# ---------- 终端状态 ----------
STATUS_RUNNING = "running"
STATUS_ONLINE = "online"
STATUS_OFFLINE = "offline"
STATUS_ERROR = "error"


@dataclass
class Result:
    """统一的接口返回模型，调用方无需 try/except。"""

    ok: bool
    data: Any = None
    error: str = ""
    status: int = 0
    source: str = ""

    def to_dict(self) -> dict:
        return {
            "ok": self.ok,
            "data": self.data,
            "error": self.error,
            "status": self.status,
            "source": self.source,
        }


@dataclass
class RemoteCall:
    """Server 业务服务的一次调用上下文（见 server.services.ServiceContext）。"""

    name: str
    method: str
    path: str
    params: dict
    payload: dict
    client_id: str = ""


def ok_response(data: Any = None) -> dict:
    return {"ok": True, "data": data, "error": ""}


def error_response(error: str, data: Any = None) -> dict:
    return {"ok": False, "data": data, "error": str(error or "请求失败")}


def is_error_response(payload: Any) -> bool:
    return isinstance(payload, dict) and payload.get("ok") is False


def unwrap(payload: Any, default: Optional[Any] = None) -> Any:
    """从标准响应中取出 data；非标准响应原样返回。"""
    if isinstance(payload, dict) and "ok" in payload:
        return payload.get("data") if payload.get("ok") else default
    return payload if payload is not None else default


def now_ts() -> int:
    return int(time.time())


def sse_frame(event: str, data: Any) -> bytes:
    """构造一条 SSE 帧。data 统一序列化为 JSON。"""
    import json

    body = json.dumps(data, ensure_ascii=False)
    return ("event: %s\ndata: %s\n\n" % (event, body)).encode("utf-8")


def sse_comment(text: str = "keepalive") -> bytes:
    return (": %s\n\n" % text).encode("utf-8")
