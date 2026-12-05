"""Kiosk Server HTTP API。

标准接口：
    GET  /api/v1/health                    健康检查
    GET  /api/v1/update                    最新更新包信息
    GET  /api/v1/update/package/<file>     下载更新包
    GET  /api/v1/screensaver               屏保播放列表
    GET  /api/v1/files/<path>              文件 / 媒体下发
    GET  /api/v1/events                    SSE 长连接
    POST /api/v1/heartbeat                 终端心跳
    POST /api/v1/logs                      终端日志上传
    业务接口由 Server 扩展通过 ServiceRegistry 注册
"""

from __future__ import annotations

import hmac
import ipaddress
import json
import logging
import os
import queue
import shutil
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Dict, Optional, Tuple
from urllib.parse import parse_qsl, unquote, urlsplit

from .. import __version__
from ..shared.protocol import (EVENT_CONNECTED, Result, error_response, now_ts,
                               ok_response, sse_comment, sse_frame)
from ..shared.config import sanitize_client_id
from ..shared.templates import TEMPLATE_CATALOG
from .services import ServiceContext, match_route
from .services import Route

LOG = logging.getLogger("kiosk.server.api")

MAX_BODY = 4 * 1024 * 1024


def _header_value(headers: Dict[str, str], name: str) -> str:
    """HTTP 头名大小写不敏感；这里统一按小写比较，避免客户端大小写差异导致 403。"""
    target = name.lower()
    for key, value in headers.items():
        if key.lower() == target:
            return value
    return ""


class ServerKernel:
    """把 HTTP 请求映射到各子系统的门面，方便单元测试直接调用 handle()。"""

    def __init__(self, cfg, db, services, routes: list, sse, channels, terminals,
                 logs, updates, files, templates=None) -> None:
        self.cfg = cfg
        self.db = db
        self.services = services
        self.routes: list = routes
        self.sse = sse
        self.channels = channels          # MessageChannelManager：接入审批与频道推送
        self.terminals = terminals
        self.logs = logs
        self.updates = updates
        self.files = files
        self.templates = templates        # TemplateRegistry：插槽模板描述（可空）

    # ---------- 鉴权 ----------
    def authorize(self, headers: Dict[str, str], query: Dict[str, str]) -> bool:
        token = self.cfg.api_token
        if not token:
            return True
        auth = headers.get("Authorization", "")
        provided = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
        if not provided:
            provided = query.get("token", "")
        return bool(provided) and hmac.compare_digest(provided, token)

    def ip_allowed(self, remote_addr: str) -> bool:
        allow = self.cfg.allow_clients
        if not allow:
            return True
        try:
            address = ipaddress.ip_address((remote_addr or "").split("%")[0])
        except ValueError:
            return False
        for cidr in allow:
            try:
                if address in ipaddress.ip_network(cidr, strict=False):
                    return True
            except ValueError:
                LOG.warning("忽略非法的 allow_clients 条目: %s", cidr)
        return False

    @staticmethod
    def public_base(headers: Dict[str, str], fallback_port: int = 8080) -> str:
        host = headers.get("Host") or "127.0.0.1:%d" % fallback_port
        return "http://%s" % host

    # ---------- 路由 ----------
    def handle(self, method: str, path: str, query: Dict[str, str],
               payload: Optional[dict], headers: Dict[str, str],
               remote_addr: str) -> Tuple[int, dict]:
        if not self.ip_allowed(remote_addr):
            return 403, error_response("来源地址不在允许列表")
        if not self.authorize(headers, query):
            return 401, error_response("未授权")

        payload = payload or {}
        base = self.public_base(headers, self.cfg.listen_port)

        if method == "GET" and path == "/api/v1/health":
            return 200, ok_response({
                "status": "ok",
                "version": __version__,
                "time": now_ts(),
                "terminals": self.terminals.summary(),
                "sse_clients": self.sse.count(),
                "channels": self.channels.summary(),
            })

        # ---------- 首次订阅（接入审批 + 密钥交换） ----------
        if method == "POST" and path == "/api/v1/channel/register":
            client_id = sanitize_client_id(payload.get("client_id", ""))
            if not client_id:
                return 400, error_response("缺少合法的 client_id")
            try:
                record = self.channels.register(
                    client_id, payload.get("meta"), remote_addr)
            except ValueError as exc:
                return 400, error_response(str(exc))
            # auto/off 模式直接返回密钥；approve 模式必须先由管理员批准，
            # 终端随后通过 /channel/key 显式交换密钥（见架构图的 exchange message key）。
            include_key = self.channels.mode in ("auto", "off")
            return 200, ok_response(self.channels.payload(record, include_key=include_key))

        if method in ("GET", "POST") and path == "/api/v1/channel/status":
            client_id = sanitize_client_id(query.get("client_id")
                                           or payload.get("client_id", ""))
            if not client_id:
                return 400, error_response("缺少合法的 client_id")
            return 200, ok_response(self.channels.status_payload(client_id))

        if method == "POST" and path == "/api/v1/channel/key":
            client_id = sanitize_client_id(payload.get("client_id", ""))
            if not client_id:
                return 400, error_response("缺少合法的 client_id")
            message_key, reason = self.channels.exchange_key(
                client_id, str(payload.get("channel_id", "")))
            if message_key is None:
                record = self.channels.get(client_id)
                status = 403 if record and record.state in ("denied", "revoked") else 409
                return status, error_response(reason)
            record = self.channels.get(client_id)
            data = self.channels.payload(record) if record else {"client_id": client_id}
            data["message_key"] = message_key
            return 200, ok_response(data)

        # ---------- 插槽模板目录（供 AI / 面板 / 自检读取） ----------
        if method == "GET" and path == "/api/v1/slots":
            registered = self.templates.describe() if self.templates is not None else []
            return 200, ok_response({
                "registered": registered,
                "catalog": [dict(entry) for entry in TEMPLATE_CATALOG],
            })

        if method == "GET" and path == "/api/v1/update":
            return 200, ok_response(self.updates.latest(base) or {})

        if method == "GET" and path == "/api/v1/screensaver":
            return 200, ok_response(self.files.screensaver_playlist(base))

        if method == "POST" and path == "/api/v1/heartbeat":
            try:
                state = self.terminals.ingest(payload, remote_addr)
            except ValueError as exc:
                return 400, error_response(str(exc))
            return 200, ok_response({"server_time": now_ts(),
                                     "client_id": state.client_id})

        if method == "POST" and path == "/api/v1/logs":
            try:
                summary = self.logs.ingest(payload, remote_addr)
            except ValueError as exc:
                return 400, error_response(str(exc))
            if summary.get("errors"):
                self.sse.publish("notice", {
                    "level": "warning",
                    "text": "终端 %s 上报了 %d 条错误日志" % (
                        summary["client_id"], summary["errors"]),
                })
            return 200, ok_response(summary)

        matched = match_route(self.routes, method, path)
        if matched is not None:
            route, params = matched
            ctx = ServiceContext(
                name=route.name, method=method, path=path, params=params,
                payload=payload, query=query,
                client_id=sanitize_client_id(payload.get("client_id", "")),
                remote_addr=remote_addr, runtime=self, ts=now_ts(),
            )
            return self._normalize(self._invoke(route, ctx))

        return 404, error_response("接口不存在: %s %s" % (method, path))

    @staticmethod
    def _invoke(route: Route, ctx: ServiceContext):
        from .services import invoke
        return invoke(route, ctx)

    @staticmethod
    def _normalize(result) -> Tuple[int, dict]:
        if isinstance(result, Result):
            status = result.status or (200 if result.ok else 500)
            return status, (ok_response(result.data) if result.ok
                            else error_response(result.error, result.data))
        if isinstance(result, dict) and "ok" in result:
            return (200 if result.get("ok") else 400), result
        return 200, ok_response(result)

    # ---------- 文件 ----------
    def open_package(self, filename: str) -> Optional[str]:
        return self.updates.resolve(filename)

    def open_file(self, relative: str) -> Optional[str]:
        return self.files.resolve(relative)


class ApiHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "kiosk-server/%s" % __version__

    # ---------- 日志 ----------
    def log_message(self, fmt, *args):              # noqa: A003
        LOG.debug("%s %s", self.address_string(), fmt % args)

    def handle_one_request(self):
        # 客户端（curl/浏览器）中途断开在长连接上很常见，不算服务端错误
        try:
            super().handle_one_request()
        except (ConnectionError, OSError):
            self.close_connection = True

    # ---------- HTTP 方法 ----------
    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_PUT(self):
        self._dispatch("PUT")

    def do_DELETE(self):
        self._dispatch("DELETE")

    def do_PATCH(self):
        self._dispatch("PATCH")

    # ---------- 分发 ----------
    def _dispatch(self, method: str) -> None:
        parsed = urlsplit(self.path)
        path = unquote(parsed.path)
        query = dict(parse_qsl(parsed.query, keep_blank_values=True))
        headers = {key: value for key, value in self.headers.items()}
        remote = self.client_address[0] if self.client_address else ""
        kernel: ServerKernel = self.server.kernel          # type: ignore[attr-defined]

        if not kernel.ip_allowed(remote):
            self._send_json(403, error_response("来源地址不在允许列表"))
            return

        if path == "/api/v1/events":
            self._serve_sse(kernel, query, headers, remote)
            return

        if path.startswith("/api/v1/update/package/"):
            if not kernel.authorize(headers, query):
                self._send_json(401, error_response("未授权"))
                return
            filename = path[len("/api/v1/update/package/"):]
            target = kernel.open_package(filename)
            if target is None:
                self._send_json(404, error_response("更新包不存在"))
                return
            self._send_file(target)
            return

        if path.startswith("/api/v1/files/"):
            if not kernel.authorize(headers, query):
                self._send_json(401, error_response("未授权"))
                return
            target = kernel.open_file(path[len("/api/v1/files/"):])
            if target is None:
                self._send_json(404, error_response("文件不存在"))
                return
            self._send_file(target)
            return

        payload, error = self._read_payload()
        if error:
            self._send_json(413, error_response(error))
            return
        try:
            status, body = kernel.handle(method, path, query, payload, headers, remote)
        except Exception as exc:                       # noqa: BLE001
            LOG.exception("请求处理异常 %s %s", method, path)
            status, body = 500, error_response("服务内部错误：%s" % exc)
        self._send_json(status, body)

    # ---------- SSE ----------
    def _serve_sse(self, kernel: ServerKernel, query: Dict[str, str],
                   headers: Dict[str, str], remote: str = "") -> None:
        if not kernel.authorize(headers, query):
            self._send_json(401, error_response("未授权"))
            return
        client_id = sanitize_client_id(query.get("client_id", ""))
        if not client_id:
            client_id = "anonymous"
        # 优先读请求头（推荐）；同时兼容查询参数，方便 curl 排查。
        channel_id = str(_header_value(headers, "X-Channel-Id")
                         or query.get("channel_id", "") or "")[:64]
        message_key = str(_header_value(headers, "X-Channel-Key")
                          or query.get("key", "") or "")[:128]
        allowed, reason, record = kernel.channels.guard_sse(
            client_id, channel_id, message_key, remote)
        if not allowed:
            # 首次订阅被拒时返回明确的 JSON，终端据此提示“等待审批/被拒绝”，
            # 而不是反复重连把日志刷满。
            self._send_json(403, error_response(reason or "接入未批准"))
            return

        subscriber = kernel.sse.subscribe(client_id)
        self.close_connection = True
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache, no-store")
            self.send_header("Connection", "keep-alive")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()
            self.wfile.write(sse_frame(EVENT_CONNECTED, {
                "client_id": client_id,
                "server_time": now_ts(),
                "channel_id": record.channel_id if record is not None else "",
                "channel_state": record.state if record is not None else "legacy",
            }))
            self.wfile.flush()

            keepalive = max(int(kernel.cfg.sse_keepalive), 5)
            while True:
                try:
                    frame = subscriber.queue.get(timeout=keepalive)
                except queue.Empty:
                    frame = sse_comment()
                self.wfile.write(frame)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            kernel.sse.unsubscribe(subscriber)

    # ---------- 响应 ----------
    def _read_payload(self) -> Tuple[Optional[dict], str]:
        length = 0
        raw_length = self.headers.get("Content-Length")
        if raw_length:
            try:
                length = int(raw_length)
            except ValueError:
                return None, "Content-Length 非法"
        if length > MAX_BODY:
            return None, "请求体过大"
        if length <= 0:
            return {}, ""
        raw = self.rfile.read(length)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return None, "请求体不是合法 JSON"
        if not isinstance(payload, dict):
            return None, "请求体必须是 JSON 对象"
        return payload, ""

    def _send_json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    def _send_file(self, path: str) -> None:
        from .files import content_type

        try:
            size = os.path.getsize(path)
        except OSError:
            self._send_json(404, error_response("文件不存在"))
            return
        try:
            self.send_response(200)
            self.send_header("Content-Type", content_type(path))
            self.send_header("Content-Length", str(size))
            self.send_header("Cache-Control", "public, max-age=300")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            with open(path, "rb") as handle:
                shutil.copyfileobj(handle, self.wfile)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass


class ApiServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
