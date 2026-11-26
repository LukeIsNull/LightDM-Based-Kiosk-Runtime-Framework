"""Client 本地命令插槽。

框架只内置四个与"终端本身"相关的命令（键盘、刷新、退出），
业务命令由 Client 扩展通过 `register_client_commands(registry)` 注册。

命令处理函数签名：

    def handler(data: dict, ctx: CommandContext) -> None

处理函数运行在主线程（Bridge 回调线程即 GTK 主线程）。需要耗时操作时
使用 `ctx.run_async`，不要阻塞主循环。
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Optional

from ..shared.slots import SlotRegistry

LOG = logging.getLogger("kiosk.client.commands")


class CommandRegistry(SlotRegistry):
    """name -> handler(data, ctx)。"""

    def __init__(self) -> None:
        super().__init__("client_commands")


class CommandContext:
    """命令处理器可用的能力集合（按需暴露，不把整个应用对象丢给扩展）。"""

    def __init__(self, *, push: Callable[[str, Any], None],
                 post: Callable[[str, Any], None],
                 run_async: Callable, config, api, peripherals,
                 server=None, client_id: str = "") -> None:
        self._push = push
        self._post = post
        self._run_async = run_async
        self.config = config
        self.api = api
        self.peripherals = peripherals
        self.server = server              # 与 Kiosk Server 的传输层（未启用时为 None）
        self.client_id = client_id

    def push(self, kind: str, payload: Any) -> None:
        """向页面推送消息。只能在主线程调用（命令处理函数内是安全的）。"""
        self._push(kind, payload)

    def post(self, kind: str, payload: Any) -> None:
        """线程安全版本：后台线程里向页面推送请用这个方法。"""
        self._post(kind, payload)

    def run_async(self, name: str, func: Callable, then: Optional[Callable] = None) -> None:
        """在后台线程执行 func()，完成后在主线程执行 then(result)。"""
        self._run_async(name, func, then)
