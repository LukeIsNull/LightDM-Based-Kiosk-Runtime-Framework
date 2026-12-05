"""管理面板 Web 服务（独立端口，避免与终端 API 混用）。

安全策略：
    * 设置 panel_token 时必须携带 `?token=` 或 `X-Panel-Token`；
    * 未设置 token 时仅允许本机（127.0.0.1 / ::1）访问；
    * 静态资源只允许面板 static 目录内的白名单文件。
"""

from __future__ import annotations

import hmac
import ipaddress
import json
import logging
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Optional
from urllib.parse import parse_qsl, unquote, urlsplit

from ...shared.protocol import error_response, ok_response
from . import routes

LOG = logging.getLogger("kiosk.server.panel")

_STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")
_MAX_BODY = 16 * 1024
_STATIC_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
}


class PanelHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "kiosk-panel"

    def log_message(self, fmt, *args):              # noqa: A003
        LOG.debug("%s %s", self.address_string(), fmt % args)

    def do_GET(self):
        parsed = urlsplit(self.path)
        path = unquote(parsed.path)
        query = dict(parse_qsl(parsed.query, keep_blank_values=True))
        runtime = self.server.runtime                 # type: ignore[attr-defined]

        if not self._authorized(runtime, query):
            self._send_json(401, error_response("未授权"))
            return

        if path in ("/", "/index.html"):
            self._send_static("index.html")
            return
        if path.startswith("/panel/static/"):
            self._send_static(path[len("/panel/static/"):])
            return

        try:
            if path == "/panel/api/overview":
                self._send_json(200, ok_response(routes.overview(runtime)))
                return
            if path == "/panel/api/terminals":
                self._send_json(200, ok_response(routes.terminals(runtime)))
                return
            if path == "/panel/api/channels":
                self._send_json(200, ok_response(routes.channels(runtime)))
                return
            if path.startswith("/panel/api/terminals/"):
                client_id = path[len("/panel/api/terminals/"):]
                detail = routes.terminal_detail(runtime, client_id)
                if detail is None:
                    self._send_json(404, error_response("终端不存在"))
                else:
                    self._send_json(200, ok_response(detail))
                return
            if path == "/panel/api/errors":
                try:
                    limit = int(query.get("limit", "100"))
                except ValueError:
                    limit = 100
                self._send_json(200, ok_response(routes.errors(runtime, limit)))
                return
            if path.startswith("/panel/api/ext/"):
                key = path[len("/panel/api/ext/"):]
                data = routes.extension_data(runtime, key, query)
                if data is None:
                    self._send_json(404, error_response("扩展页面不存在"))
                else:
                    self._send_json(200, ok_response(data))
                return
        except Exception as exc:                       # noqa: BLE001
            LOG.exception("面板请求处理失败: %s", path)
            self._send_json(500, error_response("面板内部错误：%s" % exc))
            return

        self._send_json(404, error_response("面板接口不存在"))

    def do_POST(self):
        parsed = urlsplit(self.path)
        path = unquote(parsed.path)
        query = dict(parse_qsl(parsed.query, keep_blank_values=True))
        runtime = self.server.runtime                 # type: ignore[attr-defined]

        if not self._authorized(runtime, query):
            self._send_json(401, error_response("未授权"))
            return

        payload, error = self._read_payload()
        if error:
            self._send_json(400, error_response(error))
            return

        try:
            if path.startswith("/panel/api/terminals/") and path.endswith("/command"):
                client_id = path[len("/panel/api/terminals/"):-len("/command")]
                data = routes.remote_command(
                    runtime, client_id, str(payload.get("command", "")))
            elif path.startswith("/panel/api/channels/"):
                # 路径形如 /panel/api/channels/<client_id>/<approve|deny|revoke>
                rest = path[len("/panel/api/channels/"):]
                parts = [part for part in rest.split("/") if part]
                if len(parts) != 2:
                    self._send_json(404, error_response("面板接口不存在"))
                    return
                client_id, action = parts
                note = str(payload.get("reason") or payload.get("note") or "")
                if action == "approve":
                    data = routes.approve_channel(runtime, client_id, note)
                elif action == "deny":
                    data = routes.deny_channel(runtime, client_id, note)
                elif action == "revoke":
                    data = routes.revoke_channel(runtime, client_id, note)
                else:
                    self._send_json(404, error_response("不支持的审批操作: %s" % action))
                    return
            elif path == "/panel/api/update/trigger":
                host = (self.headers.get("Host") or "").split(":")[0] or "127.0.0.1"
                base = "http://%s:%d" % (host, runtime.cfg.listen_port)
                data = routes.trigger_update(
                    runtime, base, str(payload.get("client_id", "")))
            else:
                self._send_json(404, error_response("面板接口不存在"))
                return
        except ValueError as exc:
            self._send_json(400, error_response(str(exc)))
            return
        except Exception as exc:                       # noqa: BLE001
            LOG.exception("面板请求处理失败: %s", path)
            self._send_json(500, error_response("面板内部错误：%s" % exc))
            return
        self._send_json(200, ok_response(data))

    # ---------- 鉴权 ----------
    def _authorized(self, runtime, query) -> bool:
        token = runtime.cfg.panel_token
        if token:
            provided = self.headers.get("X-Panel-Token", "") or query.get("token", "")
            return bool(provided) and hmac.compare_digest(provided, token)
        # 未设置 token 时只允许本机访问，避免把无鉴权面板暴露到网络
        remote = self.client_address[0] if self.client_address else ""
        return _loopback(remote)

    def _read_payload(self) -> tuple:
        raw_length = self.headers.get("Content-Length")
        if not raw_length:
            return {}, ""
        try:
            length = int(raw_length)
        except ValueError:
            return None, "Content-Length 非法"
        if length < 0 or length > _MAX_BODY:
            return None, "请求体过大"
        if length == 0:
            return {}, ""
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return None, "请求体不是合法 JSON"
        return (payload, "") if isinstance(payload, dict) else (None, "请求体必须是 JSON 对象")

    # ---------- 响应 ----------
    def _send_json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    def _send_static(self, name: str) -> None:
        safe = os.path.basename(name or "")
        suffix = os.path.splitext(safe)[1].lower()
        if suffix not in _STATIC_TYPES:
            self._send_json(404, error_response("资源不存在"))
            return
        path = os.path.realpath(os.path.join(_STATIC_DIR, safe))
        if not path.startswith(os.path.realpath(_STATIC_DIR) + os.sep):
            self._send_json(404, error_response("资源不存在"))
            return
        try:
            with open(path, "rb") as handle:
                body = handle.read()
        except OSError:
            self._send_json(404, error_response("资源不存在"))
            return
        try:
            self.send_response(200)
            self.send_header("Content-Type", _STATIC_TYPES[suffix])
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass


class PanelServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def _loopback(addr: str) -> bool:
    try:
        return ipaddress.ip_address(addr).is_loopback
    except ValueError:
        return False


def start(runtime) -> Optional[PanelServer]:
    cfg = runtime.cfg
    if not cfg.panel_enabled:
        LOG.info("管理面板未启用")
        return None
    try:
        server = PanelServer((cfg.listen_host, cfg.panel_port), PanelHandler)
    except OSError as exc:
        LOG.error("管理面板启动失败: %s", exc)
        return None
    server.runtime = runtime                        # type: ignore[attr-defined]
    thread = threading.Thread(target=server.serve_forever, name="kiosk-panel", daemon=True)
    thread.start()
    LOG.info("管理面板已启动: http://%s:%d/", cfg.listen_host, cfg.panel_port)
    return server
