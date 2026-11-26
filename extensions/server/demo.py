"""示例 Server 扩展：演示业务服务与管理面板扩展插槽。

这个文件不是框架的一部分，可以整体删除或替换为业务实现。
"""

from __future__ import annotations

import time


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
