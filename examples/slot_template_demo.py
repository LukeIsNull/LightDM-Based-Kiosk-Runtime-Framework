#!/usr/bin/env python3
"""插槽模板端到端演示。

模拟一条完整业务链路：

    扫码枪(peripheral) → 前端(frontend) → 后端 API(api) → 数据库(db)
                                                      ↓
    屏保(screensaver) / 后台处理(process) / 面板(panel) / 推送(publish)
                                                      ↓
                                              消息通道(channel)

覆盖的模板：frontend、screensaver、peripheral、process、api、db、panel、publish，
以及框架内置的消息通道。运行不需要 GUI、网络或外部数据库。

    python3 examples/slot_template_demo.py
    # 或
    PYTHONPATH=src python3 examples/slot_template_demo.py

退出码：0 表示全部通过，1 表示有失败项。
"""

from __future__ import annotations

import os
import sys
from types import SimpleNamespace

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SRC = os.path.join(_REPO, "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from kiosk.server.channel import MessageChannelManager
from kiosk.server.database import SQLiteProvider
from kiosk.server.services import (ServiceContext, ServiceRegistry,
                                   compile_routes, invoke, match_route)
from kiosk.server.sse import SSEBroker
from kiosk.services.screensaver import normalize_items
from kiosk.shared.templates import (
    ApiSlot, DatabaseSlot, FrontendSlot, MSG_API_CALL, MSG_FRONTEND_COMMAND,
    MSG_FRONTEND_UPDATE, MSG_PANEL_UPDATE, MSG_PERIPHERAL_COMMAND,
    MSG_PROCESS_COMMAND, MSG_SCREENSAVER_UPDATE, PanelSlot, PeripheralSlot,
    ProcessSlot, PublishSlot, ScreenSaverSlot, SlotMessage, TemplateRegistry,
)

_SEED = (
    ("A1001", "示例记录一", "待领取", "一号窗口"),
    ("A1002", "示例记录二", "已受理", "二号窗口"),
    ("B2001", "示例记录三", "已完成", "三号窗口"),
)


class DemoDatabaseSlot(DatabaseSlot):
    template_id = "demo_db"
    description = "演示数据库：业务记录 + 处理事件"

    def schema(self):
        return [
            "CREATE TABLE IF NOT EXISTS demo_records ("
            "code TEXT PRIMARY KEY, name TEXT NOT NULL, "
            "status TEXT NOT NULL, window TEXT NOT NULL)",
            "CREATE TABLE IF NOT EXISTS demo_events ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, event TEXT NOT NULL, "
            "detail TEXT NOT NULL)",
        ]


class DemoApiSlot(ApiSlot):
    template_id = "demo_api"
    description = "演示接口：查询记录/统计"

    def call(self, payload, ctx=None):
        db = getattr(ctx, "db", None) if ctx is not None else None
        action = str(payload.get("action", "lookup")).strip().lower()
        if action == "lookup":
            code = str(payload.get("code", "")).strip().upper()
            row = db.query_one(
                "SELECT code, name, status, window FROM demo_records WHERE code = ?",
                code) if db is not None else None
            return {"ok": True, "found": bool(row), "code": code, "record": row or {}}
        if action == "stats":
            records = db.query_one("SELECT COUNT(*) AS n FROM demo_records")["n"]
            events = db.query_one("SELECT COUNT(*) AS n FROM demo_events")["n"]
            return {"ok": True, "records": int(records), "events": int(events)}
        return {"ok": False, "error": "不支持的 action: %s" % action}

    def on_message(self, message):
        if message.type == MSG_API_CALL:
            return self.call(message.payload)
        return {"ok": False, "error": "不支持的消息"}


class DemoFrontendSlot(FrontendSlot):
    template_id = "demo_frontend"
    description = "演示前端：接收扫码结果并渲染查询结果"

    def __init__(self, api, db):
        super().__init__("demo_frontend")
        self._api = api
        self._db = db

    def update(self, payload, ctx=None):
        return {"title": "演示前端", "record": payload.get("record", {})}

    def on_message(self, message):
        if message.type != MSG_FRONTEND_COMMAND:
            return {"ok": False, "error": "不支持的消息"}
        command = str(message.payload.get("command", ""))
        if command != "lookup":
            return {"ok": False, "error": "不支持的命令: %s" % command}
        code = str(message.payload.get("code", "")).strip().upper()
        # 真实环境里这里是 ApiClient 调用；演示中用同一 ApiSlot 模拟后端返回。
        result = self._api.call({"action": "lookup", "code": code},
                                SimpleNamespace(db=self._db))
        return {
            "ok": True,
            "command": "lookup",
            "found": result.get("found", False),
            "code": code,
            "record": result.get("record", {}),
        }


class DemoPeripheralSlot(PeripheralSlot):
    template_id = "demo_peripheral"
    description = "演示外设：模拟扫码枪"

    def probe(self):
        return [{"kind": "scanner", "name": "演示扫描器", "status": "ok"}]

    def scan(self):
        return {"kind": "scanner", "status": "ok", "code": "A1001"}

    def on_message(self, message):
        if message.type == MSG_PERIPHERAL_COMMAND:
            return self.scan()
        return {"ok": False, "error": "不支持的消息"}


class DemoScreenSaverSlot(ScreenSaverSlot):
    template_id = "demo_screensaver"
    description = "演示屏保：返回一张可校验的媒体条目"

    def fetch_playlist(self):
        return {"items": [
            {"type": "image", "url": "https://example.invalid/demo.png",
             "sha256": "0" * 64, "caption": "演示图片"},
        ]}


class DemoProcessSlot(ProcessSlot):
    template_id = "demo_process"
    description = "演示后台处理：记录一次处理事件"

    def __init__(self, db):
        super().__init__("demo_process")
        self._db = db

    def run(self, payload, runtime=None):
        db = getattr(runtime, "db", None) or self._db
        db.execute("INSERT INTO demo_events (event, detail) VALUES (?, ?)",
                   "process", str(payload.get("action", "run")))
        return {"ok": True, "event": "process", "action": payload.get("action", "run")}

    def on_message(self, message):
        if message.type == MSG_PROCESS_COMMAND:
            return self.run(message.payload)
        return {"ok": False, "error": "不支持的消息"}


class DemoPanelSlot(PanelSlot):
    template_id = "demo_panel"
    description = "演示面板：展示记录与事件统计"

    def __init__(self, db):
        super().__init__("demo_panel")
        self._db = db

    def panel(self, runtime=None):
        db = getattr(runtime, "db", None) or self._db
        records = db.query_one("SELECT COUNT(*) AS n FROM demo_records")["n"]
        events = db.query_one("SELECT COUNT(*) AS n FROM demo_events")["n"]
        return {"template": self.qualified_id, "records": int(records),
                "events": int(events)}


class DemoPublishSlot(PublishSlot):
    template_id = "demo_publish"
    description = "演示推送：向已批准终端发布通知"

    def event(self, payload):
        # broadcast 会把业务 payload 交给这里；允许覆盖事件名，默认 demo.notice。
        return str(payload.get("event", "demo.notice")), payload.get("data", payload)


class _Checker:
    def __init__(self):
        self.passed = 0
        self.failed = 0

    def check(self, name, func):
        try:
            result = func()
            if result is False:
                raise AssertionError("返回 False")
        except Exception as exc:                       # noqa: BLE001
            self.failed += 1
            print("FAIL  %-46s %s" % (name, exc))
            return False
        self.passed += 1
        print("PASS  %s" % name)
        return True


def _eq(actual, expected):
    if actual != expected:
        raise AssertionError("期望 %r，实际 %r" % (expected, actual))
    return True


def _contains(text, part):
    if isinstance(text, bytes):
        needle = part if isinstance(part, bytes) else str(part).encode("utf-8")
        if needle not in text:
            raise AssertionError("缺少 %r：%r" % (needle, text))
        return True
    if str(part) not in str(text):
        raise AssertionError("缺少 %r：%r" % (part, text))
    return True


def _seed(db):
    for code, name, status, window in _SEED:
        db.execute(
            "INSERT OR REPLACE INTO demo_records (code, name, status, window)"
            " VALUES (?, ?, ?, ?)", code, name, status, window)


def run_demo() -> int:
    checker = _Checker()
    print("== 插槽模板端到端演示 ==")

    db = SQLiteProvider(":memory:")
    client = TemplateRegistry("client")
    server = TemplateRegistry("server")

    database = DemoDatabaseSlot()
    api = DemoApiSlot()
    frontend = DemoFrontendSlot(api, db)
    peripheral = DemoPeripheralSlot()
    screensaver = DemoScreenSaverSlot()
    process = DemoProcessSlot(db)
    panel = DemoPanelSlot(db)
    publish = DemoPublishSlot()

    print("\n[模板注册]")
    for slot in (frontend, screensaver, peripheral):
        client.register(slot.template_id, slot)
    for slot in (process, api, database, panel, publish):
        server.register(slot.template_id, slot)
    checker.check("Client 注册 3 个模板", lambda: _eq(len(client), 3))
    checker.check("Server 注册 5 个模板", lambda: _eq(len(server), 5))
    described = client.describe() + server.describe()
    loggers = [item["logger"] for item in described]
    checker.check("每个模板 logger 唯一", lambda: _eq(len(loggers), len(set(loggers))))
    checker.check("logger 命名正确",
                  lambda: _contains(loggers, "kiosk.slot.demo_frontend"))
    checker.check("describe 覆盖全部 kind",
                  lambda: _eq(sorted(item["kind"] for item in described),
                              ["api", "db", "frontend", "panel", "peripheral",
                               "process", "publish", "screensaver"]))

    # ------------------------------------------------------------------ DB + API
    print("\n[后端 DB / API]")

    def db_migrate_and_seed():
        executed = database.migrate(db)
        _eq(len(executed), 2)
        _seed(db)
        row = db.query_one(
            "SELECT name, status FROM demo_records WHERE code = ?", "A1001")
        _eq(row, {"name": "示例记录一", "status": "待领取"})
        return True
    checker.check("demo db 建表 + 种子数据", db_migrate_and_seed)

    def api_via_service_route():
        services = ServiceRegistry()
        services.register("demo_lookup", {
            "handler": lambda ctx: api.call(ctx.payload, ctx),
            "method": "POST",
            "path": "/api/v1/demo/lookup",
        })
        routes = compile_routes(services)
        matched = match_route(routes, "POST", "/api/v1/demo/lookup")
        if matched is None:
            raise AssertionError("业务路由未匹配")
        route, params = matched
        ctx = ServiceContext(
            name=route.name, method="POST", path="/api/v1/demo/lookup",
            params=params, payload={"action": "lookup", "code": "A1001"},
            runtime=SimpleNamespace(db=db),
        )
        result = invoke(route, ctx)
        if not result.get("found"):
            raise AssertionError("API 未查到 A1001")
        _eq(result["record"]["name"], "示例记录一")
        return True
    checker.check("demo api 经 ServiceRegistry 查询成功", api_via_service_route)

    # ------------------------------------------------------------------ 用户链路
    print("\n[模拟用户链路：扫码 → 前端 → API → DB]")

    scan_result = {}

    def peripheral_scan():
        result = client.dispatch(SlotMessage(MSG_PERIPHERAL_COMMAND, {}))
        _eq(result["kind"], "scanner")
        scan_result.update(result)
        return True
    checker.check("peripheral 扫码枪返回条码", peripheral_scan)

    def frontend_lookup():
        page = client.dispatch(SlotMessage(MSG_FRONTEND_COMMAND, {
            "command": "lookup", "code": scan_result.get("code", ""),
        }))
        if not page.get("found"):
            raise AssertionError("前端未查到记录")
        _eq(page["record"]["status"], "待领取")
        _eq(page["code"], "A1001")
        # 模拟页面渲染数据
        rendered = frontend.update(page)
        _eq(rendered["title"], "演示前端")
        _eq(rendered["record"]["window"], "一号窗口")
        return True
    checker.check("frontend 命令 → api 查询 → 页面渲染", frontend_lookup)
    checker.check("frontend.update 可派发",
                  lambda: _eq(client.dispatch(SlotMessage(
                      MSG_FRONTEND_UPDATE, {"record": {"code": "A1001"}}))["title"],
                      "演示前端"))

    def process_run():
        result = server.dispatch(SlotMessage(MSG_PROCESS_COMMAND, {"action": "daily"}))
        _eq(result["ok"], True)
        row = db.query_one("SELECT COUNT(*) AS n FROM demo_events")
        _eq(int(row["n"]), 1)
        return True
    checker.check("process 执行并写入事件", process_run)

    # ------------------------------------------------------------------ 屏保/面板
    print("\n[屏保 / 面板]")

    def screensaver_items():
        playlist = screensaver.fetch_playlist()
        items = normalize_items(playlist, max_items=5, allow_http=True)
        _eq(len(items), 1)
        _eq(items[0]["type"], "image")
        return True
    checker.check("screensaver 播放列表可被规范化", screensaver_items)

    def panel_stats():
        data = panel.panel(SimpleNamespace(db=db))
        _eq(data["records"], 3)
        _eq(data["events"], 1)
        _eq(data["template"], "panel.demo_panel")
        return True
    checker.check("panel 读取记录与事件统计", panel_stats)

    # ------------------------------------------------------------------ 推送 + 通道
    print("\n[推送 / 消息通道]")

    def publish_sse():
        broker = SSEBroker()
        channels = MessageChannelManager("auto", broker)
        channels.register("demo-client")
        subscriber = broker.subscribe("demo-client")
        runtime = SimpleNamespace(channels=channels)
        delivered = publish.publish(runtime, "demo.notice", {"text": "欢迎"}, "demo-client")
        _eq(delivered, 1)
        frame = subscriber.queue.get(timeout=2)
        _contains(frame, b"event: demo.notice")
        broadcast = publish.broadcast(runtime, {"event": "demo.broadcast",
                                                "data": {"text": "广播"}})
        _eq(broadcast, 1)
        frame = subscriber.queue.get(timeout=2)
        _contains(frame, b"event: demo.broadcast")
        return True
    checker.check("publish 单播/广播进入 SSE", publish_sse)

    def channel_flow():
        broker = SSEBroker()
        manager = MessageChannelManager("approve", broker)
        pending = manager.register("demo-channel")
        _eq(pending.state, "pending")
        key, _reason = manager.exchange_key("demo-channel", "")
        if key is not None:
            raise AssertionError("未批准前不应拿到密钥")
        subscriber = broker.subscribe("demo-channel")
        approved = manager.approve("demo-channel", "demo approval")
        frame = subscriber.queue.get(timeout=2)
        _contains(frame, b"event: channel_approved")
        key, _reason = manager.exchange_key("demo-channel", approved.channel_id)
        if not key:
            raise AssertionError("批准后应能交换密钥")
        if not manager.authorize("demo-channel", approved.channel_id, key):
            raise AssertionError("正确密钥应通过校验")
        allowed, _reason, _record = manager.guard_sse(
            "demo-channel", approved.channel_id, key)
        if not allowed:
            raise AssertionError("SSE 闸门应放行")
        _eq(manager.publish("demo.notice", {}, "demo-channel"), 1)
        return True
    checker.check("register → approve → key → SSE → publish", channel_flow)

    def deny_flow():
        broker = SSEBroker()
        manager = MessageChannelManager("approve", broker)
        manager.register("demo-denied")
        manager.deny("demo-denied", "demo deny")
        allowed, _reason, _record = manager.guard_sse("demo-denied", "", "")
        if allowed:
            raise AssertionError("被拒绝终端不应通过 SSE 闸门")
        _eq(manager.publish("demo.notice", {}, "demo-denied"), 0)
        return True
    checker.check("deny 阻断密钥与推送", deny_flow)

    # 避免“未使用变量”的静态告警，同时证明 update 消息可派发
    checker.check("panel.update 可派发",
                  lambda: server.dispatch(SlotMessage(MSG_PANEL_UPDATE, {})) is None)
    checker.check("screensaver.update 可派发",
                  lambda: client.dispatch(SlotMessage(MSG_SCREENSAVER_UPDATE, {})) is None)

    db.close()
    print("\n== 结果: %d 通过, %d 失败 ==" % (checker.passed, checker.failed))
    return 0 if checker.failed == 0 else 1


if __name__ == "__main__":
    sys.exit(run_demo())
