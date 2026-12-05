"""插槽脚手架：按模板生成可运行的扩展骨架。

用法（在工程根目录执行）：

    python3 -m kiosk scaffold --list
    python3 -m kiosk scaffold frontend my_page
    python3 -m kiosk scaffold api orders
    python3 -m kiosk scaffold db orders_table --force

生成位置：
    <extensions_dir>/client/<name>.py     （前端/屏保/外设）
    <extensions_dir>/server/<name>.py     （处理/接口/数据库/面板/发布）

为什么需要它
------------
“小白 + AI”最常见的卡点是：不知道该建哪个文件、该用哪个钩子、消息类型叫什么。
脚手架把架构图里的插槽模板直接落成一个带 TODO 的文件，AI 只需要在 TODO 处补业务逻辑，
不需要重新猜框架结构。生成的文件默认带有：
    * 唯一的 ``template_id`` 与唯一的 ``kiosk.slot.<id>`` logger；
    * ``register_slot_templates`` 钩子（框架启动时自动发现）；
    * API/面板/DB 额外生成对应的 ``register_services`` / ``register_panel_pages`` 钩子。
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from typing import Dict, Optional

from .shared.templates import TEMPLATE_CATALOG, SLOT_SIDES

_SAFE_RE = re.compile(r"[^a-zA-Z0-9_]+")

# kind -> (基类名, 侧, 说明)
_KIND_INFO: Dict[str, dict] = {
    entry["kind"]: entry for entry in TEMPLATE_CATALOG if entry["kind"] != "channel"
}


def _slug(value: str) -> str:
    text = _SAFE_RE.sub("_", str(value or "").strip()).strip("_").lower()
    return text or "my_slot"


def _class_name(slug: str) -> str:
    parts = [part for part in re.split(r"[^a-zA-Z0-9]+", slug) if part]
    return "".join(part.capitalize() for part in parts) + "Slot"


def _default_extensions_dir() -> str:
    """开发时默认写到仓库 extensions/；安装后回退到 /usr/lib/kiosk/extensions。"""
    repo = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    candidate = os.path.join(repo, "extensions")
    if os.path.isdir(candidate):
        return candidate
    return "/usr/lib/kiosk/extensions"


# 每种模板的类体。占位符由 _render() 替换，避免在业务字符串里混用 % 格式化。
_BODY_FRONTEND = '''
class __CLASS__(FrontendSlot):
    """__DESCRIPTION__"""

    kind = "frontend"
    template_id = "__TEMPLATE_ID__"
    description = "__DESCRIPTION__"

    def update(self, payload, ctx=None):
        """把数据推给页面（ctx 在页面命令场景下可用）。"""
        self.logger.info("收到前端更新: %s", sorted((payload or {}).keys()))
        # TODO: 把 payload 转成页面真正需要的结构
        return payload

    def on_message(self, message):
        """页面发来的命令；message.type 见文件头部的消息类型。"""
        self.logger.info("前端命令: %s payload=%s", message.type, message.payload)
        # TODO: 实现命令逻辑；返回值会被框架记录
        return {"ok": True}


def register_slot_templates(registry):
    """框架启动时自动调用；注册后即可在日志里看到 kiosk.slot.__TEMPLATE_ID__。"""
    registry.register("__TEMPLATE_ID__", __CLASS__())
'''

_BODY_SCREENSAVER = '''
class __CLASS__(ScreenSaverSlot):
    """__DESCRIPTION__"""

    kind = "screensaver"
    template_id = "__TEMPLATE_ID__"
    description = "__DESCRIPTION__"

    def fetch_playlist(self):
        """返回播放列表。

        格式（媒体会先下载到本地缓存，再由页面以 file:// 播放）：
            {"items": [
                {"type": "image", "url": "https://example/a.png",
                 "sha256": "<64 位十六进制>", "caption": "欢迎"}
            ]}
        返回空列表表示使用内置品牌屏保。
        """
        # TODO: 换成你的内容来源（文件目录、业务接口、CMS 等）
        return {"items": []}


def register_slot_templates(registry):
    registry.register("__TEMPLATE_ID__", __CLASS__())
'''

_BODY_PERIPHERAL = '''
class __CLASS__(PeripheralSlot):
    """__DESCRIPTION__"""

    kind = "peripheral"
    template_id = "__TEMPLATE_ID__"
    description = "__DESCRIPTION__"

    def probe(self):
        """探测本机设备。

        约定：永远返回列表，永远不要抛异常；不可用时返回 [] 或
        ``Device(status="unavailable")``，让界面显示“设备不可用”而不是卡死。
        """
        # TODO: 在这里打开串口 / 调用驱动 / 读取 udev 信息
        return []

    def on_message(self, message):
        self.logger.info("外设命令: %s payload=%s", message.type, message.payload)
        return {"ok": True}


def register_slot_templates(registry):
    registry.register("__TEMPLATE_ID__", __CLASS__())
'''

_BODY_PROCESS = '''
class __CLASS__(ProcessSlot):
    """__DESCRIPTION__"""

    kind = "process"
    template_id = "__TEMPLATE_ID__"
    description = "__DESCRIPTION__"

    def run(self, payload, runtime=None):
        """执行一次后台处理。

        runtime 是 ServerRuntime：可用 ``runtime.db`` 访问数据库，
        ``runtime.channels.publish(event, data, client_id)`` 向终端推送进度。
        """
        self.logger.info("开始处理: %s", sorted((payload or {}).keys()))
        # TODO: 实现你的后台任务
        return {"ok": True, "processed": 0}


def register_slot_templates(registry):
    registry.register("__TEMPLATE_ID__", __CLASS__())
'''

_BODY_API = '''
class __CLASS__(ApiSlot):
    """__DESCRIPTION__"""

    kind = "api"
    template_id = "__TEMPLATE_ID__"
    description = "__DESCRIPTION__"

    def call(self, payload, ctx=None):
        """处理一次业务调用。

        ctx 是 server.services.ServiceContext：
            ctx.db       数据库（query_one / query_all / execute）
            ctx.payload  请求体
            ctx.params   路径参数
        """
        self.logger.info("接口调用: %s", sorted((payload or {}).keys()))
        # TODO: 查询数据库并返回业务数据
        return {"ok": True, "data": {}}


_SLOT = __CLASS__()


def _handle(ctx):
    """把 ServiceContext 转给 ApiSlot，保持业务代码只依赖模板接口。"""
    return _SLOT.call(ctx.payload, ctx)


def register_slot_templates(registry):
    registry.register("__TEMPLATE_ID__", _SLOT)


def register_services(registry):
    """把模板暴露成 HTTP 接口；路径可按需调整。"""
    registry.register("__TEMPLATE_ID__", {
        "handler": _handle,
        "method": "POST",
        "path": "/api/v1/__TEMPLATE_ID__",
    })
'''

_BODY_DB = '''
class __CLASS__(DatabaseSlot):
    """__DESCRIPTION__"""

    kind = "db"
    template_id = "__TEMPLATE_ID__"
    description = "__DESCRIPTION__"

    def schema(self):
        """建表/迁移语句；Server 启动后可以调用 migrate() 执行。"""
        return [
            "CREATE TABLE IF NOT EXISTS __TABLE__ ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT,"
            "code TEXT UNIQUE,"
            "name TEXT,"
            "created_at TEXT)",
        ]

    def on_message(self, message):
        self.logger.info("数据库消息: %s", message.type)
        return {"ok": True}


def register_slot_templates(registry):
    registry.register("__TEMPLATE_ID__", __CLASS__())
'''

_BODY_PANEL = '''
class __CLASS__(PanelSlot):
    """__DESCRIPTION__"""

    kind = "panel"
    template_id = "__TEMPLATE_ID__"
    description = "__DESCRIPTION__"

    def panel(self, runtime):
        """返回面板展示数据；runtime 可访问 terminals / channels / db 等。"""
        return {
            "template": self.qualified_id,
            "summary": {},
            "items": [],
        }


_SLOT = __CLASS__()


def _panel_page(runtime, query):
    return _SLOT.panel(runtime)


def register_slot_templates(registry):
    registry.register("__TEMPLATE_ID__", _SLOT)


def register_panel_pages(registry):
    """在管理面板里增加一个入口。"""
    registry.register("__TEMPLATE_ID__", {
        "title": "__DESCRIPTION__",
        "handler": _panel_page,
    })
'''

_BODY_PUBLISH = '''
class __CLASS__(PublishSlot):
    """__DESCRIPTION__"""

    kind = "publish"
    template_id = "__TEMPLATE_ID__"
    description = "__DESCRIPTION__"

    def broadcast(self, runtime, payload):
        """默认广播给所有已批准终端；指定终端请调用 self.publish(...)。"""
        return super().broadcast(runtime, payload)


def register_slot_templates(registry):
    registry.register("__TEMPLATE_ID__", __CLASS__())
'''

_BODIES = {
    "frontend": _BODY_FRONTEND,
    "screensaver": _BODY_SCREENSAVER,
    "peripheral": _BODY_PERIPHERAL,
    "process": _BODY_PROCESS,
    "api": _BODY_API,
    "db": _BODY_DB,
    "panel": _BODY_PANEL,
    "publish": _BODY_PUBLISH,
}

_BASES = {
    "frontend": "FrontendSlot",
    "screensaver": "ScreenSaverSlot",
    "peripheral": "PeripheralSlot",
    "process": "ProcessSlot",
    "api": "ApiSlot",
    "db": "DatabaseSlot",
    "panel": "PanelSlot",
    "publish": "PublishSlot",
}


def render(kind: str, name: str) -> str:
    """生成扩展文件内容（不写盘，便于测试与预览）。"""
    info = _KIND_INFO.get(kind)
    if info is None:
        raise ValueError("未知插槽种类: %s（可选：%s）" %
                         (kind, ", ".join(sorted(_KIND_INFO))))
    slug = _slug(name)
    template_id = slug
    class_name = _class_name(slug)
    if class_name[:1].isdigit():
        # 类名不能以数字开头；用户可能用“123”这种业务名
        class_name = "Slot" + class_name
    side = SLOT_SIDES.get(kind, "client")
    base = _BASES[kind]
    description = info["description"]

    messages = "\n".join("    - %s" % item for item in info["message_types"])
    body = _BODIES[kind]
    replacements = {
        "__CLASS__": class_name,
        "__TEMPLATE_ID__": template_id,
        "__DESCRIPTION__": description,
        "__TABLE__": slug,
    }
    for token, value in replacements.items():
        body = body.replace(token, value)

    header = '''"""%(description)s

插槽种类: %(kind)s（%(side)s 侧）
模板 ID : %(template_id)s
唯一日志: kiosk.slot.%(template_id)s
生成命令: python3 -m kiosk scaffold %(kind)s %(name)s

消息类型（详见 docs/DEVELOPMENT.md）:
%(messages)s

这个文件由脚手架生成，可以直接修改。
框架启动时会自动扫描 extensions/%(side)s/*.py，无需改 src/kiosk/。
"""

from __future__ import annotations

from kiosk.shared.templates import %(base)s
''' % {
        "description": description,
        "kind": kind,
        "side": side,
        "template_id": template_id,
        "name": name,
        "messages": messages,
        "base": base,
    }
    return header + body


def _list_kinds() -> int:
    print("可用的插槽模板：")
    for entry in TEMPLATE_CATALOG:
        print("  %-12s %-6s %s" % (entry["kind"], entry["side"], entry["description"]))
        print("       %s" % entry["scaffold"])
    return 0


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="kiosk scaffold", description="按插槽模板生成扩展骨架")
    parser.add_argument("kind", nargs="?", help="插槽种类：frontend/screensaver/...")
    parser.add_argument("name", nargs="?", help="业务名，例如 my_page / orders")
    parser.add_argument("--extensions-dir", default=None, help="扩展根目录")
    parser.add_argument("--force", action="store_true", help="覆盖同名文件")
    parser.add_argument("--list", action="store_true", help="列出全部插槽模板")
    parser.add_argument("--print", action="store_true", help="只打印内容，不写文件")
    args = parser.parse_args(argv)

    if args.list or not args.kind:
        return _list_kinds()
    if not args.name:
        parser.error("缺少业务名，例如：python3 -m kiosk scaffold frontend my_page")

    kind = str(args.kind).strip().lower()
    if kind not in _KIND_INFO:
        print("未知插槽种类：%s" % kind, file=sys.stderr)
        return 2

    content = render(kind, args.name)
    if args.print:
        print(content)
        return 0

    side = SLOT_SIDES.get(kind, "client")
    root = args.extensions_dir or _default_extensions_dir()
    target_dir = os.path.join(root, side)
    target = os.path.join(target_dir, "%s.py" % _slug(args.name))
    if os.path.exists(target) and not args.force:
        print("文件已存在：%s（如需覆盖请加 --force）" % target, file=sys.stderr)
        return 3
    try:
        os.makedirs(target_dir, exist_ok=True)
        with open(target, "w", encoding="utf-8") as handle:
            handle.write(content)
    except OSError as exc:
        print("写入失败：%s" % exc, file=sys.stderr)
        return 4

    print("已生成：%s" % target)
    print("下一步：")
    print("  1. 按文件内 TODO 补业务逻辑")
    print("  2. 必要时同步前端页面与 config.ini")
    print("  3. sudo kioskctl test / sudo systemctl restart kiosk-server")
    return 0


if __name__ == "__main__":
    sys.exit(main())
