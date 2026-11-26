"""窗口与 WebView 装配。

关键加固（对应审查报告 V4 / P0-3 / P1-4 / V10）：
    * 显式收紧 WebKitSettings：禁止顶层导航、禁止模态弹窗、关闭开发者扩展；
    * decide-policy 只放行配置声明的 ui_dir 目录内的 file://，其余一律拒绝；
    * 有 WM 用 fullscreen()，无 WM（LightDM 钩子阻塞期间就是无 WM）用 move+resize；
    * 拦截 delete-event，窗口永不因"关闭"而销毁进程；
    * load-failed / web-process-terminated 都做兜底，避免白屏常驻。
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Tuple

LOG = logging.getLogger("kiosk.client.window")


def _apply_settings(webview, WebKit2) -> None:
    """逐项设置并容忍版本差异，任何一项失败都不影响启动。"""
    settings = None
    try:
        settings = WebKit2.Settings()
    except Exception:
        try:
            settings = webview.get_settings()
        except Exception:
            settings = None
    if settings is None:
        return

    wanted = {
        "allow-top-navigation": False,
        "allow-modal-dialogs": False,
        "enable-developer-extras": False,
        "allow-file-access-from-file-urls": False,
        "enable-universal-access-from-file-urls": False,
        "enable-page-cache": False,
        "allow-running-of-insecure-content": False,
        "javascript-can-open-windows-automatically": False,
    }
    for key, value in wanted.items():
        try:
            settings.set_property(key, value)
        except Exception:
            LOG.debug("WebKit 设置项不可用: %s", key)
    try:
        webview.set_settings(settings)
    except Exception:
        LOG.debug("set_settings 不可用，沿用默认设置")


def _geometry(Gdk) -> Tuple[int, int, bool]:
    """返回 (宽, 高, 是否检测到窗口管理器)。"""
    screen = Gdk.Screen.get_default()
    width, height = 1280, 800
    has_wm = True
    if screen is not None:
        try:
            width, height = screen.get_width(), screen.get_height()
        except Exception:
            pass
        try:
            has_wm = bool(screen.get_window_manager_name())
        except Exception:
            has_wm = True
    return width, height, has_wm


class KioskWindow:
    def __init__(self, cfg, Gtk, Gdk, WebKit2, GLib) -> None:
        self._cfg = cfg
        self._Gtk = Gtk
        self._Gdk = Gdk
        self._WebKit2 = WebKit2
        self._GLib = GLib
        self.window = None
        self.webview = None
        self.width, self.height, self.has_wm = _geometry(Gdk)

    # ---------- 构建 ----------
    def build(self):
        win = self._Gtk.Window(title="Kiosk Dashboard")
        win.set_decorated(False)
        win.set_default_size(self.width, self.height)

        webview = self._WebKit2.WebView()
        _apply_settings(webview, self._WebKit2)

        # 关闭窗口 = 不退出进程（kiosk 不能被"关掉"）
        win.connect("delete-event", self._on_delete)
        win.connect("key-press-event", self._on_key)
        webview.connect("decide-policy", self._on_decide_policy)
        webview.connect("load-failed", self._on_load_failed)
        try:
            webview.connect("web-process-terminated", self._on_web_process_terminated)
        except TypeError:
            LOG.info("当前 WebKit 不支持 web-process-terminated 信号")

        win.add(webview)
        self.window, self.webview = win, webview
        return win, webview

    def show(self) -> None:
        self.window.show_all()
        if self.has_wm:
            # 有 WM：fullscreen 才会被处理
            try:
                self.window.fullscreen()
            except Exception:
                LOG.debug("fullscreen 调用失败")
        else:
            # 无 WM：fullscreen 是空操作，直接定位到 (0,0) 并铺满
            try:
                self.window.move(0, 0)
                self.window.resize(self.width, self.height)
            except Exception:
                LOG.debug("move/resize 调用失败")
            LOG.info("未检测到窗口管理器，按 (0,0)+%dx%d 定位", self.width, self.height)
        try:
            self.window.set_keep_above(True)      # 有 WM 时为提示，无 WM 时无副作用
        except Exception:
            pass
        self.webview.grab_focus()
        LOG.info("窗口已显示 %dx%d (wm=%s)", self.width, self.height, self.has_wm)

    # ---------- 信号 ----------
    def _on_delete(self, *_args) -> bool:
        LOG.warning("收到窗口关闭请求，已拦截（kiosk 不允许关闭）")
        return True

    def _on_key(self, _widget, event) -> bool:
        keyval = event.keyval
        if keyval == self._Gdk.KEY_F5:
            self.webview.reload()
            LOG.info("F5 刷新页面")
            return True
        if keyval == self._Gdk.KEY_Escape:
            if self._cfg.exit_pin:
                # 配置了退出 PIN 时，Esc 只打开校验框，绝不直接结束进程。
                self._prompt_exit()
                return True
            if not self._cfg.allow_escape_exit:
                return True                       # 默认吞掉，防止一键逃逸
            LOG.warning("Esc 退出已启用（allow_escape_exit=true），退出应用")
            self._Gtk.main_quit()
            return True
        return False

    def _prompt_exit(self) -> None:
        script = "window.kioskShowExitPrompt && window.kioskShowExitPrompt();"
        try:
            # 与 Bridge 保持一致：WebKitGTK ≥ 2.40 只保留 evaluate_javascript
            if hasattr(self.webview, "evaluate_javascript"):
                self.webview.evaluate_javascript(script, -1, None, None, None, None, None)
            else:
                self.webview.run_javascript(script, None, None, None)
        except Exception:                       # noqa: BLE001
            LOG.exception("打开退出 PIN 对话框失败")

    def _on_decide_policy(self, _webview, decision, decision_type) -> bool:
        try:
            if decision_type != self._WebKit2.PolicyDecisionType.NAVIGATION_ACTION:
                return False
            uri = decision.get_navigation_action().get_request().get_uri() or ""
        except Exception:
            return False
        if self._uri_allowed(uri):
            return False
        LOG.warning("拦截越界导航: %s", uri[:120])
        decision.ignore()
        return True

    def _uri_allowed(self, uri: str) -> bool:
        """只放行配置声明的 ui_dir 目录内的 file://。

        按目录边界比较：用字符串前缀比较时 `file:///usr/share/kiosk-ui-x` 也能通过。
        """
        for ui_dir in self._cfg.ui_dirs:
            base = Path(os.path.realpath(ui_dir)).as_uri().rstrip("/")
            if uri == base or uri.startswith(base + "/"):
                return True
        return False

    def _on_load_failed(self, webview, event, failing_uri, error) -> bool:
        LOG.error("页面加载失败: %s (%s)", (failing_uri or "")[:120], error)
        if event == self._WebKit2.LoadEvent.STARTED:
            return False
        # 落到内置兜底页：黑底提示，不暴露路径与异常细节
        fallback = (
            "<html><head><meta charset='utf-8'><style>"
            "html,body{height:100%;margin:0;background:#0b0d17;color:#7d87a8;"
            "font-family:sans-serif;display:flex;align-items:center;justify-content:center}"
            "</style></head><body><div>服务组件加载失败，正在重试…</div></body></html>"
        )
        try:
            # 基址必须落在 ui_dir 内，否则这条兜底页自己就会被 decide-policy 拦掉
            webview.load_html(fallback, self._html_uri())
        except Exception:
            pass
        self._GLib.timeout_add_seconds(3, self._reload)
        return True

    def _reload(self) -> bool:
        try:
            self.webview.load_uri(self._html_uri())
        except Exception:
            pass
        return False

    def _html_uri(self) -> str:
        return Path(self._cfg.html_path()).as_uri()

    def _on_web_process_terminated(self, _webview, reason=None) -> None:
        LOG.error("渲染进程终止（reason=%s），3 秒后重建页面", reason)
        self._GLib.timeout_add_seconds(3, self._reload)

    def load(self) -> None:
        self.webview.load_uri(self._html_uri())
        LOG.info("加载页面: %s", self._html_uri())

    # ---------- 便捷 ----------
    def current_screen_size(self) -> Tuple[int, int]:
        return self.width, self.height
