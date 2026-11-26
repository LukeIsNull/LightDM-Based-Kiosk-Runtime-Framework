"""Kiosk Server 应用编排。

启动顺序：
    配置 → 日志 → 插槽注册（演示服务 → 扩展服务）→ 数据库 → 子系统 → HTTP 服务 → 管理面板

Server 只承担后端职责：接口响应、数据库、更新下发、文件下发、终端心跳/日志/状态。
没有任何 UI 与外设代码。
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import sys
import threading
from dataclasses import replace
from typing import Optional

from .. import __version__
from ..shared.config import CONF_PATH, ConfigError, load_server_config
from ..shared.loader import discover_modules
from ..shared.logging_setup import setup as setup_logging
from ..shared.security import harden_environment
from ..shared.slots import SlotLoader
from .api import ApiHandler, ApiServer, ServerKernel
from .database import DatabaseRegistry, MemoryProvider, build_database
from .demo import register_demo_services
from .files import FileRepository
from .heartbeat import TerminalRegistry
from .logs import LogStore
from .panel import app as panel_app
from .panel.routes import PanelExtensionRegistry
from .services import ServiceRegistry, compile_routes
from .sse import SSEBroker
from .updater import UpdateRepository

LOG = logging.getLogger("kiosk.server.app")
DEFAULT_LOG = "/var/log/kiosk/server.log"


class ServerRuntime:
    def __init__(self, cfg, db, services: ServiceRegistry,
                 panel_extensions: Optional[PanelExtensionRegistry] = None) -> None:
        self.cfg = cfg
        self.db = db
        self.services = services
        self.panel_extensions = panel_extensions or PanelExtensionRegistry()
        self.routes = compile_routes(services)
        self.updates = UpdateRepository(cfg.update_repo)
        self.files = FileRepository(cfg.file_repo)
        self.logs = LogStore(cfg.log_dir)
        self.terminals = TerminalRegistry(cfg.heartbeat_timeout)
        self.sse = SSEBroker()
        self.kernel = ServerKernel(
            cfg, db, services, self.routes, self.sse,
            self.terminals, self.logs, self.updates, self.files,
        )
        self._stop = threading.Event()
        self._api_server: Optional[ApiServer] = None
        self._panel_server = None

    # ---------- 生命周期 ----------
    def serve(self) -> int:
        try:
            self._api_server = ApiServer(
                (self.cfg.listen_host, self.cfg.listen_port), ApiHandler)
        except OSError as exc:
            LOG.error("监听 %s:%d 失败: %s", self.cfg.listen_host, self.cfg.listen_port, exc)
            return 4
        self._api_server.kernel = self.kernel                 # type: ignore[attr-defined]

        self._panel_server = panel_app.start(self)

        LOG.info("Kiosk Server v%s 已启动: http://%s:%d/",
                 __version__, self.cfg.listen_host, self.cfg.listen_port)
        worker = threading.Thread(target=self._api_server.serve_forever,
                                  name="kiosk-api", daemon=True)
        worker.start()
        try:
            self._stop.wait()
        finally:
            self.shutdown()
        return 0

    def request_stop(self) -> None:
        self._stop.set()

    def shutdown(self) -> None:
        LOG.info("正在停止 Kiosk Server")
        if self._api_server is not None:
            self._api_server.shutdown()
            self._api_server.server_close()
        if self._panel_server is not None:
            self._panel_server.shutdown()
            self._panel_server.server_close()
        try:
            self.db.close()
        except Exception:                              # noqa: BLE001
            LOG.debug("关闭数据库连接失败", exc_info=True)
        LOG.info("Kiosk Server 已停止")


# --------------------------------------------------------------------------- 插槽装配
def load_server_extensions(cfg, services: ServiceRegistry,
                           databases: DatabaseRegistry,
                           panels: PanelExtensionRegistry) -> None:
    modules = discover_modules(cfg.extensions_dir, "server")
    SlotLoader.load(modules, "register_services", services)
    SlotLoader.load(modules, "register_database", databases)
    SlotLoader.load(modules, "register_panel_pages", panels)


def build_runtime(cfg) -> ServerRuntime:
    services = ServiceRegistry()
    databases = DatabaseRegistry()
    panels = PanelExtensionRegistry()

    # 演示服务先注册，业务扩展后注册即可覆盖
    if cfg.demo_mode:
        register_demo_services(services)
    load_server_extensions(cfg, services, databases, panels)

    if cfg.demo_mode and len(databases) == 0:
        db = MemoryProvider()
        LOG.info("演示模式使用内存数据库")
    else:
        db = build_database(cfg, databases)
    return ServerRuntime(cfg, db, services, panels)


# --------------------------------------------------------------------------- 入口
def _log_file(path_arg: Optional[str]) -> Optional[str]:
    candidates = [path_arg] if path_arg else [DEFAULT_LOG,
                                             os.path.join(os.path.expanduser("~"),
                                                          "kiosk-server.log")]
    for candidate in candidates:
        if not candidate:
            continue
        try:
            os.makedirs(os.path.dirname(candidate) or ".", exist_ok=True)
            return candidate
        except OSError:
            continue
    return None


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(prog="kiosk server", description="Kiosk Server 后端服务")
    parser.add_argument("--config", default=None, help="配置文件路径（默认 /etc/kiosk/config.ini）")
    parser.add_argument("--host", default=None, help="监听地址（覆盖 [server] listen_host）")
    parser.add_argument("--port", type=int, default=None, help="监听端口（覆盖 [server] listen_port）")
    parser.add_argument("--extensions-dir", default=None, help="覆盖扩展目录")
    parser.add_argument("--log-file", default=None)
    parser.add_argument("--demo", action="store_true", help="启用演示服务与内存数据库")
    parser.add_argument("--print-config", action="store_true")
    parser.add_argument("--version", action="version", version="kiosk-suite server %s" % __version__)
    args = parser.parse_args(argv)

    harden_environment()
    if args.extensions_dir:
        os.environ["KIOSK_EXTENSIONS_DIR"] = args.extensions_dir
    setup_logging(log_file=_log_file(args.log_file), level=logging.INFO)

    cfg_path = args.config or CONF_PATH
    try:
        cfg = load_server_config(cfg_path)
    except ConfigError as exc:
        LOG.error("配置错误: %s", exc)
        return 2

    overrides = {}
    if args.host:
        overrides["listen_host"] = args.host
    if args.port:
        overrides["listen_port"] = args.port
    if args.demo:
        overrides["demo_mode"] = True
    if overrides:
        cfg = replace(cfg, **overrides)

    if args.print_config:
        masked = {}
        for key, value in cfg.__dict__.items():
            if key in ("api_token", "panel_token") and value:
                masked[key] = "<已设置>"
            else:
                masked[key] = value
        print(json.dumps(masked, ensure_ascii=False, indent=2, default=list))
        return 0

    runtime = build_runtime(cfg)

    def _on_signal(_signum, _frame):
        LOG.warning("收到退出信号，准备停止 Server")
        runtime.request_stop()

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(sig, _on_signal)
        except (ValueError, OSError):
            pass

    return runtime.serve()


if __name__ == "__main__":
    sys.exit(main())
