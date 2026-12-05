"""kiosk.scaffold 单元测试：生成的扩展必须是合法 Python，且带唯一模板标识。"""
from __future__ import annotations

import sys
import unittest

sys.path.insert(0, "src")

from kiosk.scaffold import _KIND_INFO, render


class ScaffoldRenderTest(unittest.TestCase):
    def test_all_kinds_generate_valid_python(self):
        for kind in _KIND_INFO:
            with self.subTest(kind=kind):
                content = render(kind, "My Demo")
                compile(content, "<scaffold:%s>" % kind, "exec")
                self.assertIn('template_id = "my_demo"', content)
                self.assertIn("kiosk.slot.my_demo", content)
                self.assertIn("register_slot_templates", content)

    def test_unknown_kind_rejected(self):
        with self.assertRaises(ValueError):
            render("nope", "x")

    def test_name_starting_with_digit_is_valid_class(self):
        content = render("frontend", "123")
        compile(content, "<scaffold:123>", "exec")


if __name__ == "__main__":
    unittest.main()
