"""shared.templates 单元测试。

覆盖：模板唯一 logger、id 归一化、侧校验、按消息类型路由、describe 输出。
"""
from __future__ import annotations

import sys
import unittest

sys.path.insert(0, "src")

from kiosk.shared.templates import (
    FrontendSlot, MSG_FRONTEND_UPDATE, ProcessSlot, SlotMessage,
    TemplateRegistry, slot_logger,
)


class _DemoFrontend(FrontendSlot):
    def __init__(self):
        super().__init__("Demo Page")
        self.received = []

    def update(self, payload, ctx=None):
        self.received.append(payload)
        return payload


class _DemoProcess(ProcessSlot):
    def run(self, payload, runtime=None):
        return {"ok": True}


class SlotLoggerTest(unittest.TestCase):
    def test_logger_name_is_unique_per_template(self):
        logger = slot_logger("Orders 中文")
        self.assertTrue(logger.name.startswith("kiosk.slot."))
        self.assertNotIn(" ", logger.name)

    def test_template_uses_own_logger(self):
        slot = _DemoFrontend()
        self.assertEqual(slot.template_id, "demo_page")
        self.assertEqual(slot.logger.name, "kiosk.slot.demo_page")


class TemplateRegistryTest(unittest.TestCase):
    def test_register_fills_template_id(self):
        registry = TemplateRegistry("client")
        slot = FrontendSlot("my_page")
        registry.register("my_page", slot)
        self.assertEqual(slot.template_id, "my_page")
        self.assertEqual(slot.logger.name, "kiosk.slot.my_page")

    def test_rejects_wrong_side(self):
        registry = TemplateRegistry("client")
        with self.assertRaises(ValueError):
            registry.register("job", _DemoProcess())

    def test_rejects_plain_object(self):
        registry = TemplateRegistry("server")
        with self.assertRaises(TypeError):
            registry.register("x", object())

    def test_dispatch_by_message_type(self):
        registry = TemplateRegistry("client")
        slot = _DemoFrontend()
        registry.register("demo_page", slot)
        result = registry.dispatch(SlotMessage(MSG_FRONTEND_UPDATE, {"a": 1}))
        self.assertEqual(result, {"a": 1})
        self.assertEqual(slot.received, [{"a": 1}])

    def test_dispatch_unknown_returns_none(self):
        registry = TemplateRegistry("client")
        self.assertIsNone(registry.dispatch({"type": "nope.nothing"}))

    def test_describe_contains_logger(self):
        registry = TemplateRegistry("client")
        registry.register("demo_page", _DemoFrontend())
        items = registry.describe()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["logger"], "kiosk.slot.demo_page")
        self.assertEqual(items[0]["kind"], "frontend")


if __name__ == "__main__":
    unittest.main()
