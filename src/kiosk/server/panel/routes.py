"""管理面板的数据接口。

所有函数接收 ServerRuntime，返回可直接 JSON 化的 dict；
面板前端不做任何业务判断，只负责展示。
"""

from __future__ import annotations

from typing import Optional

from ... import __version__
from ...shared.config import sanitize_client_id
from ...shared.protocol import (EVENT_REMOTE_COMMAND, EVENT_UPDATE_AVAILABLE,
                                REMOTE_COMMANDS, now_ts)
from ...shared.slots import SlotRegistry


class PanelExtensionRegistry(SlotRegistry):
    """面板扩展页插槽：key -> {"title": str, "handler": callable(runtime, query) -> dict}。"""

    def __init__(self) -> None:
        super().__init__("panel_extensions")


def overview(runtime) -> dict:
    cfg = runtime.cfg
    return {
        "server": {
            "version": __version__,
            "time": now_ts(),
            "listen": "%s:%d" % (cfg.listen_host, cfg.listen_port),
            "demo": bool(cfg.demo_mode),
        },
        "terminals": runtime.terminals.summary(),
        "sse_clients": runtime.sse.count(),
        "error_count": runtime.logs.error_count(),
        "update": runtime.updates.latest("") or {},
        "extensions": extension_pages(runtime),
    }


def terminals(runtime) -> dict:
    return {"items": runtime.terminals.snapshot()}


def terminal_detail(runtime, client_id: str) -> Optional[dict]:
    client_id = sanitize_client_id(client_id)
    if not client_id:
        return None
    state = runtime.terminals.get(client_id)
    if state is None:
        return None
    detail = state.to_dict(runtime.cfg.heartbeat_timeout)
    detail["logs"] = runtime.logs.tail(client_id, 200)
    return detail


def errors(runtime, limit: int = 100) -> dict:
    return {"items": runtime.logs.recent_errors(limit)}


def extension_pages(runtime) -> list:
    registry = getattr(runtime, "panel_extensions", None)
    if registry is None:
        return []
    result = []
    for key, item in registry.all().items():
        title = item.get("title", key) if isinstance(item, dict) else key
        result.append({"key": key, "title": str(title)[:64],
                       "path": "/panel/api/ext/%s" % key})
    return result


def extension_data(runtime, key: str, query: dict) -> Optional[dict]:
    registry = getattr(runtime, "panel_extensions", None)
    if registry is None:
        return None
    item = registry.get(key)
    if not isinstance(item, dict):
        return None
    handler = item.get("handler")
    if not callable(handler):
        return None
    try:
        data = handler(runtime, query)
    except Exception as exc:                       # noqa: BLE001
        return {"error": "扩展页面执行失败：%s" % exc}
    return data if isinstance(data, dict) else {"data": data}


# --------------------------------------------------------------------------- 远程操作
def remote_command(runtime, client_id: str, command: str) -> dict:
    """向指定终端推送 remote_command（仅 reload / restart 白名单）。"""
    command = str(command or "").strip()
    if command not in REMOTE_COMMANDS:
        raise ValueError("不支持的远程命令: %s" % (command or "空"))
    client_id = sanitize_client_id(client_id)
    if not client_id:
        raise ValueError("缺少终端标识")
    delivered = runtime.sse.publish(
        EVENT_REMOTE_COMMAND, {"command": command, "issued": now_ts()}, client_id)
    return {"client_id": client_id, "command": command, "delivered": delivered}


def trigger_update(runtime, base_url: str = "", client_id: str = "") -> dict:
    """向在线终端推送 update_available；client_id 为空表示广播。"""
    latest = runtime.updates.latest(base_url) or {}
    if not latest.get("version"):
        raise ValueError("更新目录中没有可用的安装包")
    client_id = sanitize_client_id(client_id or "")
    delivered = runtime.sse.publish(
        EVENT_UPDATE_AVAILABLE, latest, client_id or None)
    return {"version": latest.get("version", ""),
            "client_id": client_id or "*", "delivered": delivered}
