"""运行示例程序 examples/slot_template_demo.py，确保全部插槽模板可用。"""
from __future__ import annotations

import os
import subprocess
import sys
import unittest

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_DEMO = os.path.join(_REPO, "examples", "slot_template_demo.py")


class SlotTemplateDemoTest(unittest.TestCase):
    def test_demo_passes(self):
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        proc = subprocess.run(
            [sys.executable, _DEMO], cwd=_REPO, env=env,
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=60,
        )
        output = (proc.stdout or "") + (proc.stderr or "")
        self.assertEqual(proc.returncode, 0, output)
        self.assertIn("PASS", output)
        self.assertIn("0 失败", output)


if __name__ == "__main__":
    unittest.main()
