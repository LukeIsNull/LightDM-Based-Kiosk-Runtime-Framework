"""前端 ↔ Client 的受控通道（对应审查报告 V3 / P0-1）。

设计决策说明（重要）：
    报告建议把消息处理器注册到独立 world。WebKitGTK 2.38 上"页面主 world 与
    独立 world 之间的 postMessage 是否互通"因版本而异，若贸然隔离，
    在部分版本上会导致键盘按钮彻底失效。因此这里采用**可达性优先 + 等效加固**：

      1. 处理器注册在页面 world（保证功能可用），但只接受白名单命令；
      2. 每个命令有最小调用间隔（防高频刷进程）；
      3. 导航被锁定在本机 UI 目录内（window.py 的 decide-policy），
         远程页面根本无法加载，也就无法触达该通道；
      4. 前端不再使用 innerHTML 渲染外部数据（app.js），注入面归零；
      5. 载荷只接受 JSON 且长度受限，Python 侧不信任任何字段。

    升级到 WebKitGTK ≥ 2.40 且验证过跨 world 通信后，可把 world 参数打开，
    见 register() 里的 try/except 分支。
"""

from __future__ import annotations

import json
import logging
import time
from typing import Callable, Dict, Optional

LOG = logging.getLogger("kiosk.client.bridge")

MAX_PAYLOAD = 4096
MIN_INTERVAL = 0.25            # 同一命令的最小间隔（秒）


class Bridge:
    def __init__(self, webview, handlers: Dict[str, Callable[[dict], None]],
                 world: Optional[str] = None) -> None:
        self._webview = webview
        self._handlers = handlers
        self._world = world
        self._last: Dict[str, float] = {}
        self._manager = None

    # ---------- 注册 ----------
    def register(self) -> bool:
        try:
            manager = self._webview.get_user_content_manager()
        except Exception as exc:
            LOG.error("获取 UserContentManager 失败: %s", exc)
            return False

        self._manager = manager
        registered = False
        if self._world:
            try:
                manager.register_script_message_handler("kiosk", self._world)
                registered = True
            except TypeError:
                LOG.info("当前 WebKit 不支持指定 world，回退到默认 world")
            except Exception as exc:
                LOG.warning("指定 world 注册失败，回退默认 world: %s", exc)

        if not registered:
            manager.register_script_message_handler("kiosk")

        manager.connect("script-message-received::kiosk", self._on_message)
        LOG.info("前端通道已注册（world=%s）", self._world or "default")
        return True

    # ---------- 收发 ----------
    def _on_message(self, manager, value, *args) -> None:
        text = self._message_text(value)
        if not text or len(text) > MAX_PAYLOAD:
            LOG.warning("丢弃非法消息（空或超长）")
            return
        try:
            payload = json.loads(text)
        except (ValueError, TypeError):
            LOG.warning("丢弃无法解析的消息")
            return
        if not isinstance(payload, dict):
            return

        command = payload.get("cmd")
        if not isinstance(command, str) or command not in self._handlers:
            LOG.warning("未知命令: %r", command)
            return

        now = time.monotonic()
        if now - self._last.get(command, 0.0) < MIN_INTERVAL:
            LOG.info("命令 %s 触发过快，已忽略", command)
            return
        self._last[command] = now

        data = payload.get("data")
        if not isinstance(data, dict):
            data = {}
        try:
            self._handlers[command](data)
        except Exception:                     # noqa: BLE001 - 命令处理绝不能影响主循环
            LOG.exception("命令处理失败: %s", command)

    @staticmethod
    def _message_text(value) -> str:
        """兼容 JSCValue（新）与 WebKitJavascriptResult（旧）两种回调参数。"""
        try:
            if hasattr(value, "to_string"):
                if hasattr(value, "is_string") and not value.is_string():
                    return ""
                return value.to_string() or ""
            if hasattr(value, "get_js_value"):
                return value.get_js_value().to_string() or ""
        except Exception:                     # noqa: BLE001
            return ""
        return ""

    # ---------- Python → 前端 ----------
    def push(self, kind: str, payload) -> bool:
        if not self._webview:
            return False
        js = ("if(window.Kiosk&&window.Kiosk.receive){window.Kiosk.receive(%s,%s);}"
              % (json.dumps(kind, ensure_ascii=False),
                 json.dumps(payload, ensure_ascii=False)))
        return self.evaluate(js)

    def evaluate(self, script: str) -> bool:
        # WebKitGTK 2.40 才引入 evaluate_javascript(script, length, ...)。
        # 某些发行版的 GIR typelib 比运行库新，会出现 hasattr 为 True 但调用失败，
        # 因此先看运行库版本，再回退到 2.38 一直可用的 run_javascript。
        use_new_api = False
        if hasattr(self._webview, "evaluate_javascript"):
            try:
                from gi.repository import WebKit2
                use_new_api = ((WebKit2.get_major_version(), WebKit2.get_minor_version())
                               >= (2, 40))
            except Exception:                 # noqa: BLE001
                use_new_api = False
        if use_new_api:
            try:
                self._webview.evaluate_javascript(script, -1, None, None, None, None, None)
                return True
            except Exception:                 # noqa: BLE001
                LOG.debug("evaluate_javascript 调用失败，回退 run_javascript", exc_info=True)
        try:
            self._webview.run_javascript(script, None, None, None)
            return True
        except Exception:                     # noqa: BLE001
            LOG.debug("页面尚未就绪，注入被忽略")
            return False
