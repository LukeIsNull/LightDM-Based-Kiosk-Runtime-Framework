"""示例 Server 扩展：演示业务服务与管理面板扩展插槽。

这个文件不是框架的一部分，可以整体删除或替换为业务实现。
"""

from __future__ import annotations

import time

from kiosk.shared.templates import ApiSlot, PanelSlot


# --------------------------------------------------------------------------- 插槽模板
class DemoApiSlot(ApiSlot):
    """演示“接口插槽模板”：与 register_services 配合暴露 HTTP 接口。

    对应架构图右栏 “api slot → panel function / publish function”：
        * call()  处理业务调用；
        * panel() 给管理面板提供统计；
        * publish() 可向已批准终端推送消息（由框架的 MessageChannelManager 实现）。
    """

    kind = "api"
    template_id = "demo_api"
    description = "演示接口插槽：返回服务端统计"

    def call(self, payload, ctx=None):
        runtime = getattr(ctx, "runtime", None)
        return {
            "ok": True,
            "data": {
                "services": list(runtime.services.keys()) if runtime else [],
                "terminals": runtime.terminals.summary() if runtime else {},
            },
        }


class DemoPanelSlot(PanelSlot):
    kind = "panel"
    template_id = "demo_panel"
    description = "演示面板插槽：展示终端与频道概览"

    def panel(self, runtime):
        return {
            "template": self.qualified_id,
            "terminals": runtime.terminals.summary(),
            "channels": runtime.channels.summary(),
        }


def register_slot_templates(registry) -> None:
    registry.register("demo_api", DemoApiSlot())
    registry.register("demo_panel", DemoPanelSlot())


def register_services(registry) -> None:
    # 简单 callable 形式：自动暴露为 POST /api/v1/service/stats
    registry.register("stats", {
        "handler": _stats,
        "method": "GET",
        "path": "/api/v1/ext/stats",
    })


def _stats(ctx) -> dict:
    return {
        "server_time": int(time.time()),
        "terminals": ctx.runtime.terminals.summary(),
        "services": ctx.runtime.services.keys(),
        "service_count": len(ctx.runtime.services),
    }


def register_panel_pages(registry) -> None:
    registry.register("sample", {"title": "扩展示例", "handler": _panel_page})


def _panel_page(runtime, query) -> dict:
    return {
        "terminals": runtime.terminals.summary(),
        "services": runtime.services.keys(),
        "panel_extensions": runtime.panel_extensions.keys(),
        "hint": "业务方可在这里返回任意统计信息",
    }
