"""业务接口客户端 + 端点插槽。

框架内置一组标准端点（健康检查、更新、屏保等）；业务方可以通过：

    1. 配置文件：[client] endpoint.<name> = GET /api/v1/orders/{code}
    2. Client 扩展：def register_endpoints(registry): registry.register("name", ("POST", "/path"))

两种方式追加/覆盖端点，无需改动 ApiClient。
"""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, Optional, Tuple

from ..shared.config import ClientConfig
from ..shared.protocol import Result
from ..shared.slots import SlotRegistry
from .transport import HttpTransport, MockTransport, Transport

LOG = logging.getLogger("kiosk.client.api")

_CODE_RE = re.compile(r"^[A-Za-z0-9\-]{1,32}$")
_CARD_RE = re.compile(r"^[0-9A-Fa-f]{8,64}$")

DEFAULT_ENDPOINTS: Dict[str, Tuple[str, str]] = {
    "health": ("GET", "/api/v1/health"),
    "service_status": ("GET", "/api/v1/service/status"),
    "lookup_record": ("GET", "/api/v1/records/{code}"),
    "verify_card": ("POST", "/api/v1/cards/verify"),
    "create_print_job": ("POST", "/api/v1/print/jobs"),
    "update_info": ("GET", "/api/v1/update"),
    "screensaver_playlist": ("GET", "/api/v1/screensaver"),
}


class EndpointRegistry(SlotRegistry):
    """端点插槽：name -> (method, path_template)。"""

    def __init__(self) -> None:
        super().__init__("client_endpoints")


def build_endpoints(cfg: ClientConfig,
                    registry: Optional[EndpointRegistry] = None) -> EndpointRegistry:
    """默认端点 < 配置文件端点 < 扩展注册端点。"""
    merged = EndpointRegistry()
    for name, item in DEFAULT_ENDPOINTS.items():
        merged.register(name, item)
    for name, method, path in cfg.endpoints:
        merged.register(name, (method, path))
    if registry is not None:
        for name, item in registry.all().items():
            merged.register(name, item)
    return merged


class ApiClient:
    """对外只暴露 `call(name, ...)` 与少量语义化便捷方法。"""

    def __init__(self, cfg: ClientConfig, transport: Optional[Transport] = None,
                 endpoints: Optional[EndpointRegistry] = None) -> None:
        self._timeout = cfg.backend_timeout
        self._endpoints = endpoints or build_endpoints(cfg)
        if transport is not None:
            self._transport = transport
        elif cfg.backend_mode == "demo":
            self._transport = MockTransport()
        else:
            self._transport = HttpTransport(cfg.backend_url, cfg.backend_token,
                                            cfg.backend_retries)

    @property
    def mode(self) -> str:
        return getattr(self._transport, "name", "unknown")

    @property
    def endpoints(self) -> EndpointRegistry:
        return self._endpoints

    # ---------- 通用调用 ----------
    def call(self, name: str, payload: Optional[dict] = None,
             params: Optional[dict] = None) -> Result:
        entry = self._endpoints.get(name)
        if not entry:
            return Result(ok=False, error="未注册的接口: %s" % name, source=self.mode)
        method, template = entry
        path = template
        for key, value in (params or {}).items():
            path = path.replace("{%s}" % key, _quote(value))
        if "{" in path:
            return Result(ok=False, error="接口参数不完整: %s" % name, source=self.mode)
        return self._transport.request(method, path, payload, timeout=self._timeout)

    # ---------- 语义化便捷方法 ----------
    def health(self) -> Result:
        return self.call("health")

    def service_status(self) -> Result:
        return self.call("service_status")

    def update_info(self) -> Result:
        """后端最新版本与更新包信息（版本号、下载地址、SHA-256、大小）。"""
        return self.call("update_info")

    def screensaver_playlist(self) -> Result:
        """屏保媒体播放列表；媒体 URL 只允许 http(s)，由本地服务下载缓存。"""
        return self.call("screensaver_playlist")

    def lookup_record(self, code: str) -> Result:
        code = (code or "").strip().upper()
        if not _CODE_RE.match(code):
            return Result(ok=False, error="编号格式不正确（仅允许字母、数字与连字符）",
                          source=self.mode)
        return self.call("lookup_record", params={"code": code})

    def verify_card(self, card_hash: str) -> Result:
        """传入的是卡号哈希后的值，不是卡号原文。"""
        card_hash = (card_hash or "").strip()
        if not _CARD_RE.match(card_hash):
            return Result(ok=False, error="卡信息格式不正确", source=self.mode)
        return self.call("verify_card", payload={"card_hash": card_hash})

    def create_print_job(self, title: str, copies: int = 1,
                         document_ref: str = "") -> Result:
        if not title.strip():
            return Result(ok=False, error="打印标题不能为空", source=self.mode)
        payload = {
            "title": title.strip()[:64],
            "copies": max(1, min(int(copies), 20)),
            "document_ref": document_ref[:128],
        }
        return self.call("create_print_job", payload=payload)


def _quote(value: Any) -> str:
    from urllib.parse import quote
    return quote(str(value), safe="")
