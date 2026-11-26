"""内置演示业务服务（`--demo` / `[server] demo_mode = true`）。

这不是框架能力，只是让 demo 前端与 Server 在没有业务后端时也能跑通：
    GET  /api/v1/service/status
    GET  /api/v1/records/{code}
    POST /api/v1/cards/verify
    POST /api/v1/print/jobs

业务扩展注册同名服务即可覆盖这里的实现。
"""

from __future__ import annotations

import time

from ..shared.config import sanitize_for_display
from .services import ServiceRegistry

_SEED = (
    ("A1001", "示例记录一", "待领取", "一号窗口"),
    ("A1002", "示例记录二", "已受理", "二号窗口"),
    ("B2001", "示例记录三", "已完成", "三号窗口"),
    ("C3001", "示例记录四", "受理中", "四号窗口"),
)


def register_demo_services(registry: ServiceRegistry) -> None:
    registry.register("service_status", {
        "handler": _service_status, "method": "GET",
        "path": "/api/v1/service/status",
    })
    registry.register("lookup_record", {
        "handler": _lookup_record, "method": "GET",
        "path": "/api/v1/records/{code}",
    })
    registry.register("verify_card", {
        "handler": _verify_card, "method": "POST",
        "path": "/api/v1/cards/verify",
    })
    registry.register("create_print_job", {
        "handler": _create_print_job, "method": "POST",
        "path": "/api/v1/print/jobs",
    })


def _ensure_seed(db) -> None:
    """幂等：每次都建表 + INSERT OR REPLACE。

    不再用模块级 `_seeded` 全局——那会导致多个独立 SQLiteProvider 实例
    （测试、Server runtime、独立调用）共享同一个 flag，新实例看不到表。
    """
    if db is None:
        return
    db.execute(
        "CREATE TABLE IF NOT EXISTS demo_records ("
        "code TEXT PRIMARY KEY, name TEXT, status TEXT, location TEXT)"
    )
    for code, name, status, location in _SEED:
        db.execute(
            "INSERT OR REPLACE INTO demo_records (code, name, status, location)"
            " VALUES (?, ?, ?, ?)",
            code, name, status, location,
        )


def _service_status(ctx) -> dict:
    return {
        "service": "demo",
        "state": "online",
        "window": "1",
        "notice": "演示模式：数据来自 Kiosk Server",
        "updated": time.strftime("%Y-%m-%d %H:%M:%S"),
    }


def _lookup_record(ctx) -> dict:
    code = sanitize_for_display(ctx.params.get("code", ""), 32).upper()
    if not code:
        return {"name": "", "status": "error", "detail": "缺少编号"}
    _ensure_seed(ctx.db)
    row = ctx.db.query_one(
        "SELECT code, name, status, location FROM demo_records WHERE code = ?", code
    ) if ctx.db is not None else None
    if not row:
        return {"found": False, "code": code, "name": "", "status": "未找到",
                "detail": "未找到该编号的记录"}
    row["found"] = True
    row["detail"] = "请到 %s 办理" % row.get("location", "")
    row["updated"] = time.strftime("%Y-%m-%d %H:%M")
    return row


def _verify_card(ctx) -> dict:
    card = str(ctx.payload.get("card_hash", ""))
    if len(card) < 8:
        return {"valid": False, "detail": "卡号格式不正确"}
    return {"valid": True, "masked": "****" + card[-4:], "holder": "示例用户"}


def _create_print_job(ctx) -> dict:
    title = sanitize_for_display(ctx.payload.get("title", ""), 64)
    copies = ctx.payload.get("copies", 1)
    return {
        "job_id": "DEMO-%d" % int(time.time()),
        "state": "queued",
        "title": title,
        "copies": copies if isinstance(copies, int) else 1,
    }
