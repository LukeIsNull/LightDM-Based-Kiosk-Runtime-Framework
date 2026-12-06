#!/usr/bin/env python3
"""插槽模板可用性演示。

覆盖全部模板种类：

    Client  frontend / screensaver / peripheral
    Server  process / api / db / panel / publish
    通道    register → approve → key → authorize → publish / deny

运行方式（在工程根目录）：

    python3 examples/slot_template_demo.py
    # 或
    PYTHONPATH=src python3 examples/slot_template_demo.py

不需要 GUI、网络或数据库服务：数据库使用内存 SQLite，SSE 使用假 broker。
退出码：0 表示全部通过，1 表示有失败项。
"""

from __future__ import annotations

import os
import sys
import types

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SRC = os.path.join(_REPO, "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from kiosk.server.channel import MessageChannelManager
from kiosk.server.database import SQLiteProvider
from kiosk.shared.templates import (
    ApiSlot, DatabaseSlot, FrontendSlot, MSG_API_CALL, MSG_FRONTEND_COMMAND,
    MSG_FRONTEND_UPDATE, MSG_PANEL_UPDATE, MSG_PERIPHERAL_COMMAND,
    MSG_PERIPHERAL_UPDATE, MSG_PROCESS_COMMAND, MSG_SCREENSAVER_UPDATE,
    PanelSlot, PeripheralSlot, ProcessSlot, PublishSlot, ScreenSaverSlot,
    SlotMessage, TemplateRegistry,
)


class _FakeBroker:
    """记录频道推送，不建立真实 SSE 连接。"""

    def __init__(self) -> None:
        self.events = []

    def publish(self, event, data, client_id=None):
        self.events.append((event, data, client_id))
        return 1


class DemoFrontendSlot(FrontendSlot):
    template_id = "demo_frontend"
    description = "演示前端插槽"

    def update(self, payload, ctx=None):
        return {"title": payload.get("title", ""), "count": len(payload)}

    def on_message(self, message):
        return {"command": message.type, "code": message.payload.get("code", "")}


class DemoScreenSaverSlot(ScreenSaverSlot):
    template_id = "demo_screensaver"
    description = "演示屏保插槽"

    def fetch_playlist(self):
        return {"items": [
            {"type": "image", "url": "https://example.invalid/demo.png",
             "sha256": "0" * 64, "caption": "演示图片"},
        ]}


class DemoPeripheralSlot(PeripheralSlot):
    template_id = "demo_peripheral"
    description = "演示外设插槽"

    def probe(self):
        return [{"kind": "scanner", "name": "演示扫描器", "status": "ok"}]

    def on_message(self, message):
        return {"device": "scanner", "command": message.type}


class DemoProcessSlot(ProcessSlot):
    template_id = "demo_process"
    description = "演示后台处理插槽"

    def run(self, payload, runtime=None):
        return {"ok": True, "handled": sorted(payload)}

    def on_message(self, message):
        if message.type == MSG_PROCESS_COMMAND:
            return self.run(message.payload)
        return {"ok": False, "error": "不支持的消息"}


class DemoApiSlot(ApiSlot):
    template_id = "demo_api"
    description = "演示接口插槽"

    def call(self, payload, ctx=None):
        return {"ok": True, "code": payload.get("code", "")}

    def on_message(self, message):
        if message.type == MSG_API_CALL:
            return self.call(message.payload)
        return {"ok": False, "error": "不支持的消息"}


class DemoDatabaseSlot(DatabaseSlot):
    template_id = "demo_db"
    description = "演示数据库插槽"

    def schema(self):
        return [
            "CREATE TABLE IF NOT EXISTS demo_slot_items ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL)",
        ]


class DemoPanelSlot(PanelSlot):
    template_id = "demo_panel"
    description = "演示面板插槽"

    def panel(self, runtime):
        return {"template": self.qualified_id, "runtime": runtime is not None}


class DemoPublishSlot(PublishSlot):
    template_id = "demo_publish"
    description = "演示发布插槽"


class _Checker:
    def __init__(self) -> None:
        self.passed = 0
        self.failed = 0

    def check(self, name, func):
        try:
            result = func()
            if result is False:
                raise AssertionError("返回 False")
        except Exception as exc:                       # noqa: BLE001
            self.failed += 1
            print("FAIL  %-42s %s" % (name, exc))
            return False
        self.passed += 1
        print("PASS  %s" % name)
        return True


def _eq(actual, expected):
    if actual != expected:
        raise AssertionError("期望 %r，实际 %r" % (expected, actual))
    return True


def _contains(text, part):
    if str(part) not in str(text):
        raise AssertionError("缺少 %r：%r" % (part, text))
    return True


def run_demo() -> int:
    checker = _Checker()
    print("== 插槽模板可用性演示 ==")

    # ------------------------------------------------------------------ 注册
    client = TemplateRegistry("client")
    server = TemplateRegistry("server")

    frontend = DemoFrontendSlot()
    screensaver = DemoScreenSaverSlot()
    peripheral = DemoPeripheralSlot()
    process = DemoProcessSlot()
    api = DemoApiSlot()
    database = DemoDatabaseSlot()
    panel = DemoPanelSlot()
    publish = DemoPublishSlot()

    for slot in (frontend, screensaver, peripheral):
        client.register(slot.template_id, slot)
    for slot in (process, api, database, panel, publish):
        server.register(slot.template_id, slot)

    print("\n[注册与唯一 logger]")
    checker.check("Client 注册 3 个模板", lambda: _eq(len(client), 3))
    checker.check("Server 注册 5 个模板", lambda: _eq(len(server), 5))
    described = client.describe() + server.describe()
    loggers = [item["logger"] for item in described]
    checker.check("每个模板 logger 唯一", lambda: _eq(len(loggers), len(set(loggers))))
    checker.check("logger 命名正确",
                  lambda: _contains(loggers, "kiosk.slot.demo_frontend"))
    checker.check("describe 包含 kind/template_id",
                  lambda: _eq(sorted(item["kind"] for item in described),
                              ["api", "db", "frontend", "panel", "peripheral",
                               "process", "publish", "screensaver"]))

    # ------------------------------------------------------------------ Client
    print("\n[Client 模板]")
    checker.check("frontend.update",
                  lambda: _eq(client.dispatch(SlotMessage(
                      MSG_FRONTEND_UPDATE, {"title": "首页", "items": [1, 2]})),
                      {"title": "首页", "count": 2}))
    checker.check("frontend.command",
                  lambda: _eq(client.dispatch(SlotMessage(
                      MSG_FRONTEND_COMMAND, {"code": "A1001"})),
                      {"command": MSG_FRONTEND_COMMAND, "code": "A1001"}))
    checker.check("screensaver.fetch_playlist",
                  lambda: _eq(len(screensaver.fetch_playlist()["items"]), 1))
    checker.check("screensaver.update 可派发",
                  lambda: client.dispatch(SlotMessage(MSG_SCREENSAVER_UPDATE, {})) is None)
    checker.check("peripheral.probe",
                  lambda: _eq(peripheral.probe()[0]["kind"], "scanner"))
    checker.check("peripheral.command",
                  lambda: _eq(client.dispatch(SlotMessage(
                      MSG_PERIPHERAL_COMMAND, {})),
                      {"device": "scanner", "command": MSG_PERIPHERAL_COMMAND}))

    # ------------------------------------------------------------------ Server
    print("\n[Server 模板]")
    checker.check("process.command",
                  lambda: _eq(server.dispatch(SlotMessage(
                      MSG_PROCESS_COMMAND, {"a": 1, "b": 2})),
                      {"ok": True, "handled": ["a", "b"]}))
    checker.check("api.call",
                  lambda: _eq(server.dispatch(SlotMessage(
                      MSG_API_CALL, {"code": "A1001"})),
                      {"ok": True, "code": "A1001"}))

    def db_roundtrip():
        db = SQLiteProvider(":memory:")
        try:
            executed = database.migrate(db)
            _eq(len(executed), 1)
            db.execute("INSERT INTO demo_slot_items (name) VALUES (?)", "示例")
            row = db.query_one("SELECT name FROM demo_slot_items WHERE id = 1")
            _eq(row["name"], "示例")
            return True
        finally:
            db.close()
    checker.check("db.schema + migrate + 查询", db_roundtrip)

    checker.check("panel.panel",
                  lambda: _eq(panel.panel(types.SimpleNamespace())["template"],
                              "panel.demo_panel"))
    checker.check("panel.update 可派发",
                  lambda: server.dispatch(SlotMessage(MSG_PANEL_UPDATE, {})) is None)

    broker = _FakeBroker()
    channels = MessageChannelManager("auto", broker)
    record = channels.register("demo-client")
    runtime = types.SimpleNamespace(channels=channels)
    checker.check("publish 单播",
                  lambda: _eq(publish.publish(
                      runtime, "demo.event", {"n": 1}, record.client_id), 1))
    checker.check("publish 广播",
                  lambda: _eq(publish.broadcast(runtime, {"n": 2}), 1))
    checker.check("publish 消息已进入 broker",
                  lambda: _contains(broker.events, ("demo.event", {"n": 1}, "demo-client")))

    # ------------------------------------------------------------------ Channel
    print("\n[消息通道]")
    channel_broker = _FakeBroker()
    manager = MessageChannelManager("approve", channel_broker)

    def channel_flow():
        pending = manager.register("demo-channel")
        _eq(pending.state, "pending")
        key, _reason = manager.exchange_key("demo-channel", "")
        if key is not None:
            raise AssertionError("未批准前不应拿到密钥")
        approved = manager.approve("demo-channel", "demo approval")
        _eq(approved.state, "approved")
        key, _reason = manager.exchange_key("demo-channel", approved.channel_id)
        if not key:
            raise AssertionError("批准后应能交换密钥")
        if not manager.authorize("demo-channel", approved.channel_id, key):
            raise AssertionError("正确密钥应通过校验")
        allowed, _reason, _record = manager.guard_sse(
            "demo-channel", approved.channel_id, key)
        if not allowed:
            raise AssertionError("SSE 闸门应放行")
        if manager.publish("demo.notice", {}, "demo-channel") != 1:
            raise AssertionError("已批准终端应能收到推送")
        return True
    checker.check("register → approve → key → SSE → publish", channel_flow)

    def deny_flow():
        manager.register("demo-denied")
        manager.deny("demo-denied", "demo deny")
        allowed, _reason, _record = manager.guard_sse("demo-denied", "", "")
        if allowed:
            raise AssertionError("被拒绝终端不应通过 SSE 闸门")
        if manager.publish("demo.notice", {}, "demo-denied") != 0:
            raise AssertionError("被拒绝终端不应收到推送")
        return True
    checker.check("deny 阻断密钥与推送", deny_flow)

    # ------------------------------------------------------------------ 结果
    print("\n== 结果: %d 通过, %d 失败 ==" % (checker.passed, checker.failed))
    return 0 if checker.failed == 0 else 1


if __name__ == "__main__":
    sys.exit(run_demo())
