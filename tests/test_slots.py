"""SlotRegistry / SlotLoader 单元测试。

覆盖：同名覆盖、空值拒绝、load 时模块异常隔离。
"""
from __future__ import annotations

import sys
import types
import unittest

sys.path.insert(0, "src")

from kiosk.shared.slots import SlotRegistry, SlotLoader


class _FakeMod:
    def __init__(self, hooks=None):
        self._hooks = hooks or {}

    def register_demo(self, registry):
        for name, item in self._hooks.items():
            registry.register(name, item)


class SlotRegistryTest(unittest.TestCase):
    def test_register_overwrite(self):
        reg = SlotRegistry("test")
        reg.register("a", 1)
        reg.register("a", 2)
        self.assertEqual(reg.get("a"), 2)

    def test_get_missing_returns_none(self):
        reg = SlotRegistry("test")
        self.assertIsNone(reg.get("missing"))

    def test_register_rejects_empty_name(self):
        reg = SlotRegistry("test")
        with self.assertRaises(ValueError):
            reg.register("", 1)
        with self.assertRaises(ValueError):
            reg.register("   ", 1)

    def test_iter_and_keys(self):
        reg = SlotRegistry("test")
        reg.register("a", 1)
        reg.register("b", 2)
        self.assertEqual(sorted(reg.keys()), ["a", "b"])
        self.assertEqual(sorted(reg.all().keys()), ["a", "b"])

    def test_unregister(self):
        reg = SlotRegistry("test")
        reg.register("a", 1)
        reg.unregister("a")
        self.assertIsNone(reg.get("a"))
        # 移除不存在的 key 静默忽略
        reg.unregister("nope")

    def test_len_and_contains(self):
        reg = SlotRegistry("test")
        self.assertEqual(len(reg), 0)
        reg.register("a", 1)
        self.assertEqual(len(reg), 1)
        self.assertIn("a", reg)
        self.assertNotIn("b", reg)

    def test_name_property(self):
        reg = SlotRegistry("commands")
        self.assertEqual(reg.name, "commands")


class SlotLoaderTest(unittest.TestCase):
    def test_load_collects_hook_results(self):
        reg = SlotRegistry("test")
        good = _FakeMod({"k1": "v1", "k2": "v2"})
        errors = SlotLoader.load([good], "register_demo", reg)
        self.assertEqual(errors, [])
        self.assertEqual(reg.get("k1"), "v1")
        self.assertEqual(reg.get("k2"), "v2")

    def test_load_skips_missing_hook(self):
        reg = SlotRegistry("test")
        bad = types.ModuleType("bad")
        good = _FakeMod({"a": 1})
        errors = SlotLoader.load([bad, good], "register_demo", reg)
        self.assertEqual(errors, [])
        self.assertEqual(len(reg), 1)

    def test_load_skips_module_that_raises(self):
        def boom(registry):
            raise RuntimeError("nope")

        bad = _FakeMod()
        bad.register_demo = boom

        good = _FakeMod({"ok": 1})
        reg = SlotRegistry("test")
        errors = SlotLoader.load([bad, good], "register_demo", reg)
        self.assertEqual(len(errors), 1)
        self.assertIn("nope", errors[0])
        self.assertEqual(reg.get("ok"), 1)


if __name__ == "__main__":
    unittest.main()
