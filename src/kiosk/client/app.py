"""Client 应用编排：配置 → 界面 → 通道 → 插槽 → 接口 → Server 协同。

分层关系：
    client/app.py       进程生命周期、线程与主循环的桥接
    client/window.py    窗口与 WebView 加固
    client/keyboard.py  屏幕键盘
    client/bridge.py    前端 ↔ Python 受控通道
    client/commands.py  本地命令插槽
    peripherals/...     外设插槽与聚合（无内置实现）
    services/...        屏保、更新、下载、调度

自检入口 `python3 -m kiosk client --self-test` 不依赖 GTK/WebKit，
可在装机后、登录前无图形环境时验证配置、插槽与后端连通性。
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import logging
import os
import signal
import socket
import sys
import threading
import time
from collections import deque
from types import SimpleNamespace
from typing import Deque, List, Optional

from .. import __version__
from ..peripherals.manager import PeripheralManager, ProviderRegistry
from ..services import updater
from ..services.download import DownloadError, download
from ..services.scheduler import OneShotWorker, Poller
from ..services.screensaver import ApiScreensaverProvider, ScreensaverCache
from ..services.updater import ApiUpdateProvider, UpdateError
from ..shared.config import (CONF_PATH, ClientConfig, ConfigError, load_client_config,
                             sanitize_client_id, verify_assets)
from ..shared.loader import discover_modules
from ..shared.logging_setup import resolve_log_file, sd_notify, setup as setup_logging
from ..shared.protocol import (EVENT_CONFIG_CHANGED, EVENT_NOTICE,
                               EVENT_REMOTE_COMMAND, EVENT_SCREENSAVER_UPDATED,
                               EVENT_UPDATE_AVAILABLE, REMOTE_COMMANDS)
from ..shared.security import harden_environment
from ..shared.slots import SlotLoader, SlotRegistry
from ..shared.templates import TemplateRegistry
from .api_client import ApiClient, EndpointRegistry, build_endpoints
from .bridge import Bridge
from .channel import ChannelRegistrar
from .commands import CommandContext, CommandRegistry
from . import handwrite
from .heartbeat import Heartbeat
from .log_uploader import (
    LogUploader, TYPE_SHUTDOWN, TYPE_CRASH, TYPE_PREFLIGHT_FAIL,
)
from .sse_client import SSEClient
from .system_probe import SystemProbeRegistry
from .transport import HttpTransport

LOG = logging.getLogger("kiosk.client.app")
DEFAULT_LOG = "/var/log/kiosk/kiosk.log"


def _require_gi_versions() -> None:
    """锁定 GI 命名空间版本。必须在 import gi.repository 之前调用。

    WebKitGTK 同时提供 WebKit2-4.0 与 WebKit2-4.1 两套 typelib，不显式要求版本时
    绑定到哪一套是未定义的（属性/信号在两者间有差异）。
    """
    import gi

    for namespace, versions in (("Gdk", ("3.0",)), ("Gtk", ("3.0",)),
                                ("WebKit2", ("4.1", "4.0"))):
        for version in versions:
            try:
                gi.require_version(namespace, version)
                break
            except ValueError:
                continue


# --------------------------------------------------------------------------- 扩展装配
def load_client_extensions(cfg: ClientConfig) -> dict:
    """扫描 Client 扩展并填充全部插槽。返回注册表字典。"""
    registry = {
        "commands": CommandRegistry(),
        "endpoints": EndpointRegistry(),
        "providers": ProviderRegistry(),
        "probes": SystemProbeRegistry(),
        "screensaver": SlotRegistry("screensaver_provider"),
        "update": SlotRegistry("update_provider"),
        # 插槽模板：与旧钩子并存，供 AI/面板/自检查看“这个终端提供了哪些能力”
        "templates": TemplateRegistry("client"),
    }
    modules = discover_modules(cfg.extensions_dir, "client")
    SlotLoader.load(modules, "register_client_commands", registry["commands"])
    SlotLoader.load(modules, "register_endpoints", registry["endpoints"])
    SlotLoader.load(modules, "register_providers", registry["providers"])
    SlotLoader.load(modules, "register_system_probes", registry["probes"])
    SlotLoader.load(modules, "register_screensaver_provider", registry["screensaver"])
    SlotLoader.load(modules, "register_update_provider", registry["update"])
    SlotLoader.load(modules, "register_slot_templates", registry["templates"])
    return registry


def _pick_provider(registry: Optional[SlotRegistry], default):
    if registry is None or len(registry) == 0:
        return default
    return registry.get("default") or list(registry.all().values())[-1]


def _resolve_client_id(cfg: ClientConfig) -> str:
    if cfg.client_id:
        return cfg.client_id
    host = socket.gethostname() or "kiosk"
    stable = ""
    try:
        with open("/etc/machine-id", "r", encoding="utf-8") as handle:
            stable = handle.read().strip()[:16]
    except OSError:
        stable = hashlib.sha1(host.encode("utf-8")).hexdigest()[:12]
    candidate = sanitize_client_id("%s-%s" % (host.split(".")[0], stable))
    return candidate or "kiosk-terminal"


class _ErrorBuffer(logging.Handler):
    """收集最近的 ERROR/CRITICAL 日志，供心跳上报给 Server。"""

    def __init__(self, limit: int = 20) -> None:
        super().__init__(level=logging.ERROR)
        self.records: Deque[str] = deque(maxlen=limit)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            text = self.format(record).splitlines()[0]
        except Exception:                          # noqa: BLE001
            text = record.getMessage()
        self.records.append(text[:240])


# --------------------------------------------------------------------------- 主应用
class ClientApp:
    def __init__(self, cfg: ClientConfig, cfg_path: str,
                 registries: Optional[dict] = None) -> None:
        self._cfg = cfg
        self._cfg_path = cfg_path
        self._registries = registries or {}

        self._command_registry: CommandRegistry = (
            self._registries.get("commands") or CommandRegistry())
        self._endpoints: EndpointRegistry = (
            self._registries.get("endpoints") or EndpointRegistry())
        self._probe_registry: SystemProbeRegistry = (
            self._registries.get("probes") or SystemProbeRegistry())
        self._templates: TemplateRegistry = (
            self._registries.get("templates") or TemplateRegistry("client"))

        self._api = ApiClient(cfg, endpoints=build_endpoints(cfg, self._endpoints))
        providers = list((self._registries.get("providers") or ProviderRegistry()).all().values())
        self._peripherals = PeripheralManager(providers)
        self._screensaver = ScreensaverCache(cfg)
        self._screensaver_provider = _pick_provider(
            self._registries.get("screensaver"), ApiScreensaverProvider(self._api))
        self._update_provider = _pick_provider(
            self._registries.get("update"), ApiUpdateProvider(self._api))

        self._ctx = CommandContext(
            push=self._push, post=self._post, run_async=self._run_async,
            config=cfg, api=self._api, peripherals=self._peripherals,
            server=None, client_id=_resolve_client_id(cfg),
        )
        self._register_builtin_commands()

        self._pollers: List[Poller] = []
        self._workers: List[OneShotWorker] = []
        self._bridge: Optional[Bridge] = None
        self._keyboard = None
        self._window = None
        self._webview = None
        self._page_ready = False
        self._last_peripherals: List[dict] = []

        # 更新只允许一个实例在跑；成功后置位，主循环退出后原地重启进程。
        self._update_lock = threading.Lock()
        self._update_busy = False
        self._restart_requested = False
        self._error_buffer = _ErrorBuffer()

        # 退出 PIN 只保存在进程内；校验失败次数用于限速，避免被暴力枚举。
        self._exit_pin = cfg.exit_pin
        self._exit_failures = 0
        self._exit_locked_until = 0.0
        if not self._exit_pin:
            LOG.warning("未配置退出 PIN，界面不提供退出入口")

        # ---------- Server 协同 ----------
        self._server_transport = None
        self._heartbeat: Optional[Heartbeat] = None
        self._sse: Optional[SSEClient] = None
        self._log_uploader: Optional[LogUploader] = None
        self._channel_registrar: Optional[ChannelRegistrar] = None
        self._server_state = "disabled"
        self._channel_state = "disabled"
        if cfg.server_enabled and cfg.server_url:
            self._server_transport = HttpTransport(cfg.server_url, cfg.server_token, retries=0)
            self._ctx.server = self._server_transport
            self._heartbeat = Heartbeat(
                self._server_transport, self._ctx.client_id, __version__,
                cfg.heartbeat_interval, self._status_snapshot, self._on_server_state,
            )
            self._log_uploader = LogUploader(
                self._server_transport, self._ctx.client_id, cfg.log_file,
                cfg.log_upload_lines, __version__,
            )
            if cfg.channel_enabled:
                # 首次订阅：先申请频道，批准并交换密钥后再建立 SSE。
                self._channel_state = "registering"
                self._channel_registrar = ChannelRegistrar(
                    self._server_transport, self._ctx.client_id,
                    meta_provider=self._channel_meta,
                    on_state=self._on_channel_state,
                    on_ready=self._on_channel_ready,
                    poll_interval=cfg.channel_poll_interval,
                    retry_interval=cfg.channel_retry_interval,
                )
            else:
                # 显式关闭频道功能：保持旧行为，直接连 SSE。
                self._channel_state = "disabled"
                self._sse = SSEClient(
                    cfg.server_url, cfg.server_token, self._ctx.client_id,
                    self._on_sse_event, keepalive=max(cfg.heartbeat_interval * 2, 20),
                    on_state=self._on_server_state,
                )
        elif cfg.server_enabled:
            LOG.warning("server_enabled=true 但未配置 server_url，跳过 Server 协同")

    # ---------- 本地命令 ----------
    def _register_builtin_commands(self) -> None:
        """框架自有命令最后注册，业务扩展无法覆盖退出与键盘行为。"""
        self._command_registry.register("showKeyboard", self._cmd_show_keyboard)
        self._command_registry.register("hideKeyboard", self._cmd_hide_keyboard)
        self._command_registry.register("refresh", self._cmd_refresh)
        self._command_registry.register("requestExit", self._cmd_request_exit)
        # 手写识别：内置 Zinnia（离线开源手写引擎）；业务扩展可注册同名命令覆盖
        self._command_registry.register("recognizeStroke", self._cmd_recognize_stroke)

    def _handlers(self) -> dict:
        handlers = {}
        for name, handler in self._command_registry.all().items():
            def _wrap(data, _handler=handler):
                try:
                    _handler(data, self._ctx)
                except Exception:                  # noqa: BLE001
                    LOG.exception("命令处理失败: %s", name)
            handlers[name] = _wrap
        return handlers

    # ---------- 启动 ----------
    def run(self) -> int:
        try:
            _require_gi_versions()
        except Exception as exc:                  # noqa: BLE001
            LOG.error("GI 命名空间检查失败: %s", exc)

        try:
            from gi.repository import Gdk, GLib, Gtk, WebKit2
        except Exception as exc:                  # noqa: BLE001
            LOG.error("图形栈不可用（gi/GTK/WebKit2）: %s", exc)
            return 3

        from .keyboard import OnboardController
        from .window import KioskWindow

        self._keyboard = OnboardController(
            self._cfg.onboard_path, self._cfg.onboard_height, self._cfg.onboard_layout
        )
        self._window = KioskWindow(self._cfg, Gtk, Gdk, WebKit2, GLib)
        _, webview = self._window.build()
        self._webview = webview
        self._keyboard.set_screen(*self._window.current_screen_size())

        self._bridge = Bridge(webview, self._handlers(), world=None)
        if not self._bridge.register():
            LOG.error("前端通道注册失败，界面将只显示不交互")
        webview.connect("load-changed", self._on_load_changed)

        # 必须走 KioskWindow.show()：它负责 show_all() 把 WebView 一并显示出来，
        # 只调用 Gtk.Window.show() 会留下 1x1 的隐藏 WebView 和一片白底。
        self._window.show()
        self._window.load()
        self._start_pollers()
        self._start_server_link()
        # 手写模型有十几 MB，后台线程预热，避免第一次识别卡顿
        threading.Thread(target=handwrite.preload, name="handwrite-preload",
                         daemon=True).start()

        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, self._quit_glib)
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGINT, self._quit_glib)
        GLib.timeout_add_seconds(30, self._heartbeat_tick)

        LOG.info("进入主循环")
        sd_notify("READY=1")
        self._write_state("running")
        try:
            Gtk.main()
        except Exception:                          # noqa: BLE001
            # 主循环未捕获异常——这是"崩溃"不是"正常退出"
            LOG.exception("主循环异常，准备崩溃日志上传")
            if self._log_uploader and self._server_transport is not None:
                try:
                    self._log_uploader.upload(
                        TYPE_CRASH, wait=True, timeout=3.0, max_lines=400,
                    )
                except Exception:                   # noqa: BLE001
                    pass
            raise
        finally:
            self._shutdown()

        if self._restart_requested:
            self._re_exec()
        return 0

    def _re_exec(self) -> None:
        """更新安装成功后原地重启，保持 PID 不变（会话脚本仍在 wait 本进程）。"""
        LOG.warning("更新完成，重启 kiosk 进程")
        try:
            os.execv(sys.executable, [sys.executable, "-m", "kiosk", "client",
                                      "--config", self._cfg_path])
        except OSError as exc:
            LOG.error("自动重启失败，请手动重启 kiosk: %s", exc)

    def _quit_glib(self) -> bool:
        LOG.warning("收到退出信号，准备退出主循环")
        try:
            from gi.repository import Gtk
            Gtk.main_quit()
        except Exception:                       # noqa: BLE001
            pass
        return False

    # ---------- 页面 ----------
    def _on_load_changed(self, webview, event) -> None:
        from gi.repository import WebKit2
        if event != WebKit2.LoadEvent.FINISHED:
            return
        self._page_ready = True
        LOG.info("页面加载完成，写入就绪标记")
        self._write_ready()
        self._push_boot()
        self._refresh_system()
        self._refresh_peripherals()
        self._push_screensaver(self._screensaver.load())
        self._refresh_screensaver()
        self._refresh_update()

    def _push_boot(self) -> None:
        if self._bridge:
            self._bridge.push("boot", {
                "version": __version__,
                "service": self._cfg.service_display_name,
                "keyboardMode": self._cfg.keyboard_mode,
                "backendMode": self._api.mode,
                "screensaver": {
                    "enabled": self._cfg.screensaver_enabled,
                    "idle": self._cfg.screensaver_idle,
                },
                "updateEnabled": self._cfg.update_enabled,
                "server": {
                    "enabled": self._cfg.server_enabled,
                    "state": self._server_state,
                    "channel": self._channel_state,
                },
                "slots": self._templates.describe(),
            })
        self._report_upgrade_result()

    def _report_upgrade_result(self) -> None:
        """托管升级由 systemd 收尾，升级结果只能在下次启动时回显。"""
        result = updater.read_upgrade_result()
        if not result:
            return
        updater.clear_upgrade_result()
        state = result.get("state", "")
        version = result.get("version", "") or __version__
        if state == "done":
            LOG.info("托管升级完成: %s", version)
            self._push("notice", {"level": "info",
                                  "text": "已升级到 %s" % version})
        elif state == "failed":
            LOG.warning("托管升级失败: rc=%s", result.get("rc", "?"))
            self._push("notice", {
                "level": "err",
                "text": "升级未完成（dpkg 返回 %s），仍在使用 %s"
                        % (result.get("rc", "?"), __version__),
            })

    # ---------- 本地命令实现 ----------
    def _cmd_show_keyboard(self, _data: dict, _ctx: CommandContext) -> None:
        LOG.info("前端请求屏幕键盘")
        if self._cfg.keyboard_mode in ("onboard", "both"):
            shown = self._keyboard.show()
            self._push("keyboardState", {"visible": bool(shown), "source": "onboard"})
        else:
            self._push("keyboardState", {"visible": True, "source": "page"})

    def _cmd_hide_keyboard(self, _data: dict, _ctx: CommandContext) -> None:
        if self._cfg.keyboard_mode in ("onboard", "both"):
            self._keyboard.hide()
        self._push("keyboardState", {"visible": False, "source": "page"})

    def _cmd_recognize_stroke(self, data: dict, _ctx: CommandContext) -> None:
        """手写识别：调用本地 Zinnia 引擎，返回候选字列表。"""
        strokes = (data or {}).get("strokes")
        try:
            chars = handwrite.recognize(strokes)
        except handwrite.HandwriteError as exc:
            LOG.warning("手写识别不可用: %s", exc)
            self._push("handwriteResult", {
                "ok": False, "chars": [], "error": str(exc),
            })
            return
        except Exception:                        # noqa: BLE001
            LOG.exception("手写识别异常")
            self._push("handwriteResult", {
                "ok": False, "chars": [], "error": "手写识别异常，请重试",
            })
            return
        if not chars:
            self._push("handwriteResult", {
                "ok": False, "chars": [], "error": "没有识别出文字，请重写一次",
            })
            return
        LOG.info("手写识别候选: %s", "".join(chars))
        self._push("handwriteResult", {"ok": True, "chars": chars})

    def _cmd_refresh(self, _data: dict, _ctx: CommandContext) -> None:
        self._refresh_system()
        self._refresh_peripherals()

    def _cmd_request_exit(self, data: dict, _ctx: CommandContext) -> None:
        """退出 PIN 校验：只有校验通过才结束主循环，失败只回提示、不影响业务。"""
        if self._update_busy:
            self._push("exitState", {"ok": False, "error": "系统正在升级，暂不可退出"})
            return
        pin = str(data.get("pin", "")).strip()[:32]
        if not self._exit_pin:
            self._push("exitState", {"ok": False, "error": "未启用退出 PIN"})
            return

        now = time.monotonic()
        if now < self._exit_locked_until:
            remain = int(self._exit_locked_until - now) + 1
            self._push("exitState", {"ok": False, "error": "尝试次数过多，请 %d 秒后再试" % remain})
            return

        # 按字节比较：compare_digest 对含非 ASCII 的 str 会抛 TypeError，
        # 那会让非法输入绕过"失败计数"并静默吞掉响应。
        if not hmac.compare_digest(pin.encode("utf-8"), self._exit_pin.encode("utf-8")):
            self._exit_failures += 1
            if self._exit_failures >= 5:
                self._exit_failures = 0
                self._exit_locked_until = now + 60.0
                LOG.warning("退出 PIN 连续校验失败，锁定 60 秒")
                self._push("exitState", {"ok": False, "error": "尝试次数过多，请 60 秒后再试"})
            else:
                LOG.warning("退出 PIN 校验失败（第 %d 次）", self._exit_failures)
                self._push("exitState", {"ok": False, "error": "PIN 不正确"})
            return

        self._exit_failures = 0
        self._exit_locked_until = 0.0
        LOG.warning("退出 PIN 校验通过，准备正常退出 kiosk")
        self._push("exitState", {"ok": True})
        from gi.repository import GLib
        # 留出一次主循环时间，让页面先显示"正在退出"，再走统一收尾流程。
        GLib.timeout_add(500, self._quit_glib)

    def _run_async(self, name: str, func, then) -> None:
        """后端调用一律在工作线程执行，结果回到主线程再推给页面。"""
        def _done(ok: bool, payload, error: Optional[str]) -> None:
            from gi.repository import GLib

            if not ok:
                LOG.warning("任务 %s 失败: %s", name, error)
                payload = SimpleNamespace(ok=False, data=None, error=error or "请求失败")
            GLib.idle_add(then, payload)

        # 常驻运行时命令会不断进来，已结束的 worker 必须回收，否则列表无限增长
        self._workers = [item for item in self._workers if item.is_alive()]
        worker = OneShotWorker(name, _done)
        self._workers.append(worker)
        worker.submit(func)

    # ---------- 采集 ----------
    def _start_pollers(self) -> None:
        if len(self._probe_registry):
            self._pollers.append(Poller(
                self._cfg.poll_interval, self._system_snapshot,
                lambda payload: self._push("system", payload) if payload else None,
                name="system",
            ))
        self._pollers.append(Poller(
            max(self._cfg.poll_interval * 3, 6.0), self._peripherals_snapshot,
            lambda payload: self._push("peripherals", payload), name="peripherals",
        ))
        self._pollers.append(Poller(
            max(self._cfg.poll_interval * 5, 15.0), self._service_snapshot,
            lambda payload: self._push("serviceStatus", payload), name="backend",
        ))
        if self._cfg.screensaver_enabled:
            self._pollers.append(Poller(
                self._cfg.screensaver_refresh, self._screensaver_snapshot,
                self._push_screensaver, name="screensaver",
            ))
        if self._cfg.update_enabled:
            self._pollers.append(Poller(
                self._cfg.update_check_interval, self._update_tick,
                lambda _payload: None, name="update",
            ))
        for poller in self._pollers:
            poller.start()

        if self._peripherals.start_watch(self._on_device_change):
            LOG.info("外设状态改由 udev 事件驱动（保留低频轮询做兜底）")

    def _on_device_change(self) -> None:
        from gi.repository import GLib
        GLib.idle_add(self._refresh_peripherals)

    def _system_snapshot(self) -> Optional[dict]:
        """合并所有 SystemProbe 的采集结果；未注册 Probe 时返回 None。"""
        merged = {}
        for name, probe in self._probe_registry.all().items():
            try:
                data = probe.collect()
            except Exception:                      # noqa: BLE001
                LOG.warning("系统信息 Probe 失败: %s", name, exc_info=True)
                continue
            if isinstance(data, dict):
                merged.update(data)
        return merged or None

    def _peripherals_snapshot(self) -> list:
        try:
            payload = self._peripherals.snapshot()
        except Exception:                          # noqa: BLE001
            LOG.exception("外设刷新失败")
            return []
        self._last_peripherals = payload
        return payload

    def _service_snapshot(self) -> dict:
        """后端状态快照；失败时返回离线态，而不是让界面卡在"连接中"。"""
        try:
            result = self._api.service_status()
        except Exception as exc:                 # noqa: BLE001
            return {"state": "offline", "notice": "服务状态获取失败：%s" % exc}
        if not result.ok:
            return {"state": "offline", "notice": result.error or "后端不可达"}
        payload = result.data if isinstance(result.data, dict) else {}
        payload.setdefault("state", "online")
        return payload

    # ---------- 屏保 ----------
    def _screensaver_snapshot(self):
        """拉取并缓存屏保播放列表；页面未就绪或失败时返回本地缓存。"""
        if not self._page_ready:
            return None
        try:
            payload = self._screensaver_provider.fetch_playlist()
        except Exception as exc:                   # noqa: BLE001
            LOG.warning("屏保列表获取失败: %s", exc)
            return self._screensaver.load()
        try:
            return self._screensaver.sync(payload)
        except Exception:                        # noqa: BLE001
            LOG.exception("屏保同步失败，沿用本地缓存")
            return self._screensaver.load()

    def _push_screensaver(self, items) -> None:
        if not isinstance(items, list):
            try:
                items = self._screensaver.load()
            except Exception:                    # noqa: BLE001
                items = []
        self._push("screensaverPlaylist", {"items": items})

    def _refresh_screensaver(self) -> None:
        if not self._cfg.screensaver_enabled:
            self._push_screensaver([])
            return
        self._run_async("screensaver", self._screensaver_snapshot, self._push_screensaver)

    # ---------- 在线更新 ----------
    def _update_tick(self):
        self._check_update()
        return None

    def _refresh_update(self) -> None:
        if not self._cfg.update_enabled:
            return
        self._run_async("update", self._check_update, lambda _payload: None)

    def _check_update(self) -> None:
        """检查 → 下载 → 校验 → 安装；整个过程只允许一个实例。"""
        if not self._page_ready or not self._cfg.update_enabled:
            return
        if not self._update_lock.acquire(blocking=False):
            return
        try:
            self._check_update_locked()
        except Exception as exc:                 # noqa: BLE001
            LOG.exception("更新流程异常")
            self._update_busy = False
            self._push_upgrade({"state": "failed", "error": "更新异常：%s" % exc})
        finally:
            self._update_lock.release()

    def _check_update_locked(self) -> None:
        try:
            info = self._update_provider.check_update()
            if not isinstance(info, dict):
                raise UpdateError("更新信息格式不正确")
            # 先只比较版本：没有新版本时后端无需下发下载字段
            version = str(info.get("version", "")).strip()
            if not updater.is_newer(version, __version__):
                return
            plan = updater.plan_from_info(info, self._cfg.update_allow_http)
        except (UpdateError, updater.UpdateError) as exc:
            LOG.warning("更新信息不可用: %s", exc)
            self._push_upgrade({"state": "failed", "error": "更新信息不合法",
                                "detail": str(exc)})
            return

        max_bytes = self._cfg.update_max_mb * 1024 * 1024
        if plan.size and plan.size > max_bytes:
            self._push_upgrade({"state": "failed", "version": plan.version,
                                "error": "更新包超过大小上限"})
            return

        self._update_busy = True
        self._push_upgrade({"state": "downloading", "version": plan.version,
                            "current": __version__, "percent": 0, "size": plan.size})

        path = updater.deb_path(self._cfg.update_cache_dir, plan.version)
        last = {"percent": -10}

        def on_progress(done: int, total: int) -> None:
            if total <= 0:
                return
            percent = min(99, int(done * 100 / total))
            if percent - last["percent"] >= 5:
                last["percent"] = percent
                self._push_upgrade({"state": "downloading", "version": plan.version,
                                    "current": __version__, "percent": percent,
                                    "size": plan.size})

        try:
            download(plan.url, path, sha256=plan.sha256, max_bytes=max_bytes,
                     allow_http=self._cfg.update_allow_http, progress=on_progress)
            self._push_upgrade({"state": "installing", "version": plan.version,
                                "percent": 100})
            updater.verify_deb(path, plan.version)
            # 交给 systemd 托管安装：旧包 prerm 会杀掉本进程，升级收尾不能依赖它
            updater.install_via_systemd(path, plan.version)
        except (DownloadError, updater.UpdateError) as exc:
            LOG.warning("更新失败（保持当前版本）: %s", exc)
            self._update_busy = False
            self._push_upgrade({"state": "failed", "version": plan.version,
                                "error": str(exc)})
            return

        LOG.warning("已提交托管升级任务，等待 systemd 完成安装: %s", plan.version)
        self._push_upgrade({
            "state": "installing", "version": plan.version, "percent": 100,
            "detail": "正在安装，安装完成后会自动恢复界面",
        })
        self._update_busy = False
        # 不再自行退出/重启：systemd 任务装完后会重启 lightdm 拉起新版本
        threading.Thread(target=self._watch_upgrade_result, args=(plan.version,),
                         name="upgrade-watch", daemon=True).start()

    def _watch_upgrade_result(self, expected_version: str,
                              timeout: float = 180.0) -> None:
        """安装失败时本进程还活着，主动把失败原因回显给现场。

        安装成功时旧包的 prerm 会杀掉本进程，结果由下次启动读取
        /run/kiosk/upgrade.result 展示，所以这里只处理失败分支。
        """
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            result = updater.read_upgrade_result()
            state = result.get("state", "")
            if state == "failed":
                updater.clear_upgrade_result()
                LOG.warning("托管升级失败: rc=%s", result.get("rc", "?"))
                self._post("upgradeState", {
                    "state": "failed", "version": expected_version,
                    "error": "升级失败（dpkg 返回 %s），仍在使用 %s"
                             % (result.get("rc", "?"), __version__),
                })
                return
            if state == "done":
                return
            time.sleep(2.0)

    def _push_upgrade(self, payload: dict) -> None:
        """升级状态可能来自工作线程，统一回主线程注入。"""
        self._post("upgradeState", dict(payload))

    # ---------- Server 协同 ----------
    def _start_server_link(self) -> None:
        if self._server_transport is None:
            return
        if self._cfg.log_upload_on_start and self._log_uploader:
            self._log_uploader.upload_startup()
        if self._heartbeat:
            self._heartbeat.start()
        if self._channel_registrar is not None:
            # SSE 由频道注册器在拿到密钥后再启动，避免未批准终端反复重连。
            self._channel_registrar.start()
        elif self._sse:
            self._sse.start()
        LOG.info("已启用 Server 协同: %s（client_id=%s，频道=%s）",
                 self._cfg.server_url, self._ctx.client_id, self._channel_state)

    # ---------- 首次订阅 / 消息通道 ----------
    def _channel_meta(self) -> dict:
        """随注册请求上报的终端信息；只包含非敏感字段。"""
        return {
            "version": __version__,
            "service": self._cfg.service_display_name,
            "backend": self._api.mode,
            "hostname": socket.gethostname()[:48],
        }

    def _on_channel_state(self, state: str, reason: str) -> None:
        self._channel_state = state
        self._post("channelStatus", {"state": state, "reason": reason or ""})
        if state in ("denied", "revoked") and self._sse is not None:
            # 权限被吊销后不要保留半死不活的 SSE：服务端已停止推送，
            # 客户端主动断开，等待重新批准后由 _on_channel_ready 重建。
            self._sse.stop()
            self._sse = None
        if state == "pending":
            self._post("notice", {"level": "info",
                                  "text": "等待管理员批准接入，终端当前离线运行"})
        elif state == "denied":
            self._post("notice", {
                "level": "err",
                "text": "接入被拒绝：%s；可联系管理员在管理面板重新批准" % (reason or "未说明原因"),
            })
        elif state == "legacy":
            LOG.info("服务端未启用接入审批，使用兼容模式")

    def _on_channel_ready(self, channel_id: str, message_key: str) -> None:
        """拿到频道凭据后（重新）建立 SSE；同一凭据重复回调会被注册器过滤。"""
        if self._cfg.server_url == "":
            return
        if self._sse is not None:
            self._sse.stop()
        self._sse = SSEClient(
            self._cfg.server_url, self._cfg.server_token, self._ctx.client_id,
            self._on_sse_event, keepalive=max(self._cfg.heartbeat_interval * 2, 20),
            on_state=self._on_server_state,
            channel_id=channel_id, message_key=message_key,
        )
        self._sse.start()
        self._post("channelStatus", {
            "state": "ready",
            "channel_id": channel_id,
            "mode": "channel" if channel_id else "legacy",
        })

    def _status_snapshot(self) -> dict:
        errors = getattr(self, "_error_buffer", None)
        return {
            "state": "running" if self._page_ready else "starting",
            "service": self._cfg.service_display_name,
            "backend": self._api.mode,
            "server": self._server_state,
            "channel": self._channel_state,
            "peripherals": self._last_peripherals[:10],
            "errors": list(errors.records) if errors else [],
        }

    def _on_server_state(self, state: str, reason: str) -> None:
        self._server_state = state
        self._post("serverStatus", {"state": state, "reason": reason or ""})

    def _on_sse_event(self, event: str, data) -> None:
        if event == EVENT_UPDATE_AVAILABLE:
            self._post("notice", {"level": "info", "text": "检测到新版本，开始后台更新"})
            self._refresh_update()
        elif event == EVENT_CONFIG_CHANGED:
            self._post("notice", {"level": "info", "text": "配置已更新，重启后生效"})
        elif event == EVENT_SCREENSAVER_UPDATED:
            self._refresh_screensaver()
        elif event == EVENT_REMOTE_COMMAND:
            self._handle_remote_command(data)
        elif event == EVENT_NOTICE:
            payload = data if isinstance(data, dict) else {"text": str(data)}
            self._post("notice", payload)

    def _handle_remote_command(self, data) -> None:
        command = ""
        if isinstance(data, dict):
            command = str(data.get("command", "")).strip()
        if command not in REMOTE_COMMANDS:
            LOG.warning("忽略未授权的远程命令: %r", command)
            return
        LOG.warning("收到远程命令: %s", command)
        from gi.repository import GLib
        if command == "reload":
            GLib.idle_add(self._reload_page)
        elif command == "restart":
            self._restart_requested = True
            GLib.idle_add(self._quit_glib)

    def _reload_page(self) -> bool:
        try:
            self._webview.reload()
        except Exception:                          # noqa: BLE001
            LOG.debug("重新加载页面失败")
        return False

    # ---------- 推送 ----------
    def _refresh_peripherals(self) -> None:
        self._push("peripherals", self._peripherals_snapshot())

    def _refresh_system(self) -> None:
        payload = self._system_snapshot()
        if payload:
            self._push("system", payload)

    def _push(self, kind: str, payload) -> None:
        if self._bridge is None or not self._page_ready:
            return
        self._bridge.push(kind, payload)

    def _post(self, kind: str, payload) -> None:
        """线程安全推送：后台线程统一回到 GLib 主循环再注入。"""
        try:
            from gi.repository import GLib
            GLib.idle_add(self._push, kind, payload)
        except Exception:                          # noqa: BLE001
            self._push(kind, payload)

    # ---------- 状态 ----------
    def _heartbeat_tick(self) -> bool:
        sd_notify("WATCHDOG=1")
        return True

    def _write_ready(self) -> None:
        try:
            path = self._cfg.ready_file
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(str(os.getpid()))
            os.chmod(path, 0o644)
        except OSError as exc:
            LOG.info("就绪标记写入失败（非致命）: %s", exc)

    def _write_state(self, state: str) -> None:
        try:
            path = self._cfg.state_file
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as handle:
                json.dump({"pid": os.getpid(), "state": state,
                           "since": time.strftime("%Y-%m-%d %H:%M:%S")}, handle)
        except OSError:
            pass

    # ---------- 收尾 ----------
    def _shutdown(self) -> None:
        # 先尝试把 shutdown 日志同步推给 Server。短超时（3s），绝不阻塞退出；
        # 断网/Server 不可达时 LogUploader 自己吞掉异常，不影响收尾逻辑。
        if self._log_uploader and self._server_transport is not None:
            try:
                self._log_uploader.upload(
                    TYPE_SHUTDOWN, wait=True, timeout=3.0, max_lines=300,
                )
            except Exception:                       # noqa: BLE001
                pass

        LOG.info("开始收尾")
        for poller in self._pollers:
            poller.stop()
        if self._heartbeat:
            self._heartbeat.stop()
        if self._channel_registrar:
            self._channel_registrar.stop()
        if self._sse:
            self._sse.stop()
        self._peripherals.stop()
        if self._keyboard:
            self._keyboard.shutdown()
        try:
            if os.path.exists(self._cfg.ready_file):
                os.unlink(self._cfg.ready_file)
        except OSError:
            pass
        self._write_state("stopped")
        sd_notify("STOPPING=1")


# --------------------------------------------------------------------------- 自检
def run_self_test(cfg: ClientConfig, cfg_path: str, registries: dict) -> int:
    ok = True
    print("== kiosk-suite Client 自检 v%s ==" % __version__)
    print("[配置] %s" % cfg_path)
    print("        前端目录: %s" % ";".join(cfg.ui_dirs))
    print("        后端模式=%s 地址=%s" % (cfg.backend_mode, cfg.backend_url))
    print("        Server 协同=%s%s" % (
        "启用" if cfg.server_enabled else "禁用",
        (" 地址=%s" % cfg.server_url) if cfg.server_url else ""))
    print("        首次订阅（接入审批）: %s" % (
        "启用" if (cfg.server_enabled and cfg.channel_enabled) else "未启用"))
    print("        退出 PIN: %s" % ("已启用" if cfg.exit_pin else "未启用"))
    print("        屏保: %s（空闲 %d 秒）" % (
        "启用" if cfg.screensaver_enabled else "禁用", cfg.screensaver_idle))
    print("        在线更新: %s（上限 %d MB）" % (
        "启用" if cfg.update_enabled else "禁用", cfg.update_max_mb))
    print("        扩展目录: %s" % cfg.extensions_dir)

    try:
        # 自检允许清单文件暂不存在（解包后尚未安装），正式启动仍会严格校验
        from dataclasses import replace as _replace
        verify_assets(_replace(cfg, integrity_manifest=""))
        print("[前端资源] 通过")
        if cfg.integrity_manifest:
            print("[完整性清单] 已配置: %s（自检跳过实际比对）" % cfg.integrity_manifest)
    except ConfigError as exc:
        print("[前端资源] 失败: %s" % exc)
        ok = False

    print("[插槽]")
    ext_commands = ", ".join(registries["commands"].keys()) or "无"
    print("        命令: 内置 showKeyboard/hideKeyboard/refresh/requestExit；扩展 %s" % ext_commands)
    print("        端点: %s" % (", ".join(registries["endpoints"].keys()) or "默认端点"))
    print("        外设 Provider: %s" % (", ".join(registries["providers"].keys()) or "无（由扩展注册）"))
    print("        SystemProbe: %s" % (", ".join(registries["probes"].keys()) or "无（由扩展注册）"))
    templates = registries.get("templates")
    if templates is not None:
        labels = ["%s:%s" % (item["kind"], item["template_id"])
                  for item in templates.describe()]
        print("        插槽模板: %s" % (", ".join(labels) or "无（由扩展注册）"))

    print("[后端接口]")
    try:
        client = ApiClient(cfg, endpoints=build_endpoints(cfg, registries["endpoints"]))
        result = client.health()
        print("        health %-4s %s" % ("ok" if result.ok else "err",
                                         result.error or "200"))
        if not result.ok and cfg.backend_mode == "http":
            ok = False
    except Exception as exc:                     # noqa: BLE001
        print("        失败: %s" % exc)
        ok = False

    if cfg.server_enabled and cfg.server_url:
        print("[Server 连通性]")
        try:
            transport = HttpTransport(cfg.server_url, cfg.server_token, retries=0)
            result = transport.request("GET", "/api/v1/health", timeout=3.0)
            print("        health %-4s %s" % ("ok" if result.ok else "err",
                                             result.error or "200"))
        except Exception as exc:                 # noqa: BLE001
            print("        失败: %s" % exc)

    print("== 结果: %s ==" % ("通过" if ok else "存在问题"))
    return 0 if ok else 1


# --------------------------------------------------------------------------- 入口
def _upload_preflight_log(cfg: ClientConfig, log_file: Optional[str],
                          reason: str) -> None:
    """ClientApp 尚未构建时，临时建一个 LogUploader 把启动失败日志推给 Server。

    仅当 server_enabled=true 且 log_file 存在时才尝试。任何异常都吞掉，
    启动失败本身比"让 Server 知道失败了"更重要。
    """
    if not (cfg.server_enabled and cfg.server_url and log_file):
        return
    try:
        transport = HttpTransport(cfg.server_url, cfg.server_token, retries=0)
        uploader = LogUploader(
            transport, _resolve_client_id(cfg), log_file,
            max_lines=300, version=__version__,
        )
        uploader.upload(reason, wait=True, timeout=2.0, max_lines=300)
    except Exception:                               # noqa: BLE001
        pass


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(prog="kiosk client", description="pre-login 公众服务终端")
    parser.add_argument("--config", default=None, help="配置文件路径（默认 /etc/kiosk/config.ini）")
    parser.add_argument("--ui-dir", default=None, help="覆盖前端目录（调试用）")
    parser.add_argument("--extensions-dir", default=None, help="覆盖扩展目录（调试用）")
    parser.add_argument("--log-file", default=None)
    parser.add_argument("--self-test", action="store_true", help="无图形环境下的自检")
    parser.add_argument("--print-config", action="store_true")
    parser.add_argument("--demo-server", action="store_true", help="启动内置演示 Server")
    parser.add_argument("--version", action="version", version="kiosk-suite %s" % __version__)
    args = parser.parse_args(argv)

    harden_environment()
    # 调试参数允许相对路径；配置文件里的 ui_dir 仍必须是绝对路径（防止被 cwd 劫持）。
    if args.ui_dir:
        os.environ["KIOSK_UI_DIR"] = os.path.abspath(args.ui_dir)
    if args.extensions_dir:
        os.environ["KIOSK_EXTENSIONS_DIR"] = os.path.abspath(args.extensions_dir)

    log_file = None if args.self_test else resolve_log_file(
        args.log_file, DEFAULT_LOG, "kiosk.log")
    setup_logging(log_file=log_file)

    cfg_path = args.config or CONF_PATH
    try:
        cfg = load_client_config(cfg_path)
    except ConfigError as exc:
        LOG.error("配置错误: %s", exc)
        return 2

    if args.print_config:
        sensitive = ("backend_token", "exit_pin", "server_token")
        payload = {key: ("<已设置>" if key in sensitive and value else value)
                   for key, value in cfg.__dict__.items()}
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=list))
        return 0

    if args.demo_server:
        from ..server.app import main as server_main
        forwarded = ["--demo"] + (["--config", cfg_path] if args.config else [])
        return server_main(forwarded)

    registries = load_client_extensions(cfg)

    if args.self_test:
        return run_self_test(cfg, cfg_path, registries)

    try:
        verify_assets(cfg)
    except ConfigError as exc:
        LOG.error("前端资源校验失败: %s", exc)
        _upload_preflight_log(cfg, log_file, TYPE_PREFLIGHT_FAIL)
        return 2

    from ..xsession import DisplayUnavailable, ensure_display
    try:
        ensure_display()
    except DisplayUnavailable as exc:
        LOG.error("X 显示不可用: %s", exc)
        _upload_preflight_log(cfg, log_file, TYPE_PREFLIGHT_FAIL)
        return 3

    install_glib_bridge()
    app = ClientApp(cfg, cfg_path, registries)
    logging.getLogger().addHandler(app._error_buffer)
    return app.run()


def install_glib_bridge() -> None:
    try:
        from ..shared.logging_setup import install_glib_log_bridge
        install_glib_log_bridge()
    except Exception:                            # noqa: BLE001
        pass


if __name__ == "__main__":
    sys.exit(main())
