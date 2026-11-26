"""Client 传输层：HTTP 与 Mock 两种实现，统一 Result 返回。

所有网络异常都被收敛成 Result(ok=False)，调用方永远不需要 try/except。
"""

from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Optional

from ..shared.protocol import Result

LOG = logging.getLogger("kiosk.client.transport")


class Transport:
    name = "base"

    def request(self, method: str, path: str, payload: Optional[dict] = None,
                timeout: float = 4.0) -> Result:      # pragma: no cover - 抽象
        raise NotImplementedError


class HttpTransport(Transport):
    name = "http"

    def __init__(self, base_url: str, token: str = "", retries: int = 1) -> None:
        self._base = base_url.rstrip("/")
        self._token = token
        self._retries = max(int(retries), 0)

    def _build_url(self, path: str) -> str:
        if not path.startswith("/"):
            path = "/" + path
        # 只允许相对路径，避免用拼接出来的绝对 URL 打别的主机
        return urllib.parse.urljoin(self._base + "/", path.lstrip("/"))

    def request(self, method: str, path: str, payload: Optional[dict] = None,
                timeout: float = 4.0) -> Result:
        if not self._base:
            return Result(ok=False, error="未配置后端地址", source=self.name)
        url = self._build_url(path)
        if not url.startswith(self._base + "/") and url != self._base:
            return Result(ok=False, error="非法接口路径", source=self.name)

        body = None
        headers = {"Accept": "application/json"}
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        if self._token:
            headers["Authorization"] = "Bearer %s" % self._token

        last_error = ""
        status = 0
        for attempt in range(self._retries + 1):
            request = urllib.request.Request(url, data=body, headers=headers, method=method)
            try:
                with urllib.request.urlopen(request, timeout=timeout) as response:
                    raw = response.read()
                    return Result(ok=True, data=self._decode(raw), status=response.status,
                                  source=self.name)
            except urllib.error.HTTPError as exc:
                detail = self._decode_safe(exc.read())
                message = detail.get("error") or detail.get("message") if isinstance(detail, dict) else ""
                last_error = "接口返回 %s%s" % (exc.code, ("：" + message) if message else "")
                status = exc.code
                if 400 <= exc.code < 500 and exc.code != 429:
                    break                       # 客户端错误不重试
            except urllib.error.URLError as exc:
                last_error = "网络不可达：%s" % getattr(exc, "reason", exc)
            except (TimeoutError, OSError) as exc:
                last_error = "网络异常：%s" % exc
            except ValueError as exc:
                last_error = "响应解析失败：%s" % exc

            if attempt < self._retries:
                time.sleep(0.3 * (attempt + 1))

        LOG.info("接口失败 %s %s: %s", method, path, last_error)
        return Result(ok=False, error=last_error, status=status, source=self.name)

    @staticmethod
    def _decode(raw: bytes) -> Any:
        if not raw:
            return {}
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return {"raw": raw[:512].decode("utf-8", "replace")}

    @classmethod
    def _decode_safe(cls, raw: bytes) -> Any:
        try:
            return cls._decode(raw)
        except Exception:                        # noqa: BLE001
            return {}


class MockTransport(Transport):
    """离线演示：返回与 framework demo 服务一致的数据。

    用途：现场没有后端、或演示机上无法起服务时，界面仍能跑通完整交互。
    正式部署把 `backend_mode` 设为 http 即可脱离 Mock。
    """

    name = "mock"

    def __init__(self) -> None:
        self._records = {
            "A1001": {"code": "A1001", "name": "示例记录一", "status": "待领取",
                      "updated": "2026-11-20 09:12", "location": "一号窗口"},
            "A1002": {"code": "A1002", "name": "示例记录二", "status": "已受理",
                      "updated": "2026-11-20 09:30", "location": "二号窗口"},
            "B2001": {"code": "B2001", "name": "示例记录三", "status": "已完成",
                      "updated": "2026-11-21 14:05", "location": "三号窗口"},
            "C3001": {"code": "C3001", "name": "示例记录四", "status": "受理中",
                      "updated": "2026-11-22 08:40", "location": "四号窗口"},
        }

    def request(self, method: str, path: str, payload: Optional[dict] = None,
                timeout: float = 4.0) -> Result:
        clean = path.split("?", 1)[0].rstrip("/")

        if clean in ("/api/v1/health", "/api/v1/service/status"):
            return Result(ok=True, data={
                "service": "demo",
                "state": "online",
                "window": "1",
                "notice": "演示模式：数据来自本地 Mock",
                "updated": time.strftime("%Y-%m-%d %H:%M:%S"),
            }, status=200, source=self.name)

        if clean.startswith("/api/v1/records/"):
            code = urllib.parse.unquote(clean.rsplit("/", 1)[-1]).upper()
            record = self._records.get(code)
            if not record:
                return Result(ok=False, error="未找到该编号的记录", status=404, source=self.name)
            return Result(ok=True, data=record, status=200, source=self.name)

        if clean == "/api/v1/cards/verify":
            card = str((payload or {}).get("card_hash", ""))
            if len(card) < 8:
                return Result(ok=False, error="卡号格式不正确", status=400, source=self.name)
            return Result(ok=True, data={"valid": True, "masked": "****" + card[-4:],
                                        "holder": "示例用户"}, status=200, source=self.name)

        if clean == "/api/v1/print/jobs":
            return Result(ok=True, data={"job_id": "DEMO-%d" % int(time.time()),
                                        "state": "queued"}, status=201, source=self.name)

        if clean == "/api/v1/update":
            from .. import __version__
            return Result(ok=True, data={"version": __version__}, status=200, source=self.name)

        if clean == "/api/v1/screensaver":
            # 空列表：前端使用内置的品牌屏保，不下载任何媒体。
            return Result(ok=True, data={"items": []}, status=200, source=self.name)

        return Result(ok=False, error="演示模式未实现该接口", status=404, source=self.name)
