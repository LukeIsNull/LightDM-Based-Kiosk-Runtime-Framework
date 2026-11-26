"""Server 业务服务插槽。

业务方在 Server 扩展中注册服务，两种写法：

    # 1) 简单的 callable：自动暴露为 POST /api/v1/service/<name>
    def register_services(registry):
        registry.register("query_order", query_order)

    # 2) 带路由信息：GET /api/v1/orders/{code}
    def register_services(registry):
        registry.register("query_order", {
            "handler": query_order,
            "method": "GET",
            "path": "/api/v1/orders/{code}",
        })

handler 接收 ServiceContext，返回 dict / list / Result / None。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import unquote

from ..shared.protocol import Result
from ..shared.slots import SlotRegistry

LOG = logging.getLogger("kiosk.server.services")

METHODS = {"GET", "POST", "PUT", "DELETE", "PATCH", "*"}


class ServiceRegistry(SlotRegistry):
    """name -> handler 或 {handler, method, path}。"""

    def __init__(self) -> None:
        super().__init__("server_services")


@dataclass
class ServiceContext:
    """一次业务调用的上下文。"""

    name: str
    method: str
    path: str
    params: Dict[str, str] = field(default_factory=dict)
    payload: Dict[str, Any] = field(default_factory=dict)
    query: Dict[str, str] = field(default_factory=dict)
    client_id: str = ""
    remote_addr: str = ""
    runtime: Any = None
    ts: int = 0

    @property
    def db(self):
        return self.runtime.db if self.runtime is not None else None


@dataclass
class Route:
    name: str
    method: str
    path: str
    handler: Callable
    segments: Tuple[str, ...]


def compile_routes(registry: ServiceRegistry) -> List[Route]:
    routes: List[Route] = []
    for name, item in registry.all().items():
        if isinstance(item, dict):
            handler = item.get("handler")
            method = str(item.get("method", "POST")).upper()
            path = str(item.get("path") or "/api/v1/service/%s" % name)
        else:
            handler = item
            method = "POST"
            path = "/api/v1/service/%s" % name
        if not callable(handler):
            LOG.warning("服务 %s 未提供可调用 handler，已跳过", name)
            continue
        if method not in METHODS:
            LOG.warning("服务 %s 的 method=%s 非法，已跳过", name, method)
            continue
        if not path.startswith("/"):
            LOG.warning("服务 %s 的 path 必须以 / 开头，已跳过", name)
            continue
        routes.append(Route(name, method, path, handler, _segments(path)))
    return routes


def match_route(routes: List[Route], method: str, path: str) -> Optional[Tuple[Route, Dict[str, str]]]:
    actual = _segments(path)
    for route in routes:
        if route.method != "*" and route.method != method:
            continue
        if len(route.segments) != len(actual):
            continue
        params: Dict[str, str] = {}
        for pattern, value in zip(route.segments, actual):
            if pattern.startswith("{") and pattern.endswith("}"):
                params[pattern[1:-1]] = unquote(value)
            elif pattern != value:
                break
        else:
            return route, params
    return None


def invoke(route: Route, ctx: ServiceContext) -> Any:
    """调用 handler 并收敛返回值，异常统一转成 Result(ok=False)。"""
    try:
        result = route.handler(ctx)
    except Exception as exc:                       # noqa: BLE001
        LOG.exception("业务服务执行失败: %s", route.name)
        return Result(ok=False, error="服务执行失败：%s" % exc)
    return result


def _segments(path: str) -> Tuple[str, ...]:
    return tuple(part for part in path.strip("/").split("/") if part)
