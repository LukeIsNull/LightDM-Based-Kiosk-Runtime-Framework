"""LogUploader 单元测试。

用 FakeTransport 替代真实 HTTP，确保测试不依赖网络；LogUploader 会在
transport.request() 上调用 POST /api/v1/logs 并传入正确的 payload。
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, "src")

from kiosk.client.log_uploader import (
    LogUploader, TYPE_STARTUP, TYPE_SHUTDOWN, TYPE_CRASH, TYPE_PREFLIGHT_FAIL,
)
from kiosk.shared.protocol import Result


class _CalledTransport:
    """替代真实 transport：记录每次 request 调用，可配置返回值或抛异常。"""

    def __init__(self, fail=False, ok_payload=None):
        self.calls = []                   # [(method, path, payload, timeout)]
        self.fail = fail                  # True → 每次返回 Result.fail("broken")
        self.raise_exc = None             # 设置后在 request 上抛异常
        self.ok_payload = ok_payload or {}
        self.condition = threading.Condition()

    def request(self, method, path, payload=None, timeout=5.0):
        self.calls.append((method, path, payload, timeout))
        with self.condition:
            self.condition.notify_all()
        if self.raise_exc is not None:
            raise self.raise_exc
        if self.fail:
            return Result(ok=False, error="broken")
        return Result(ok=True, data=self.ok_payload)


class LogUploaderTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.NamedTemporaryFile(
            "w+", delete=False, suffix=".log", encoding="utf-8",
        )
        # 确保 tail 能读到有意义的行
        self._tmp.write("INFO 启动完成\n")
        self._tmp.write("ERROR 测试错误\n")
        self._tmp.write("WARN  警告\n")
        self._tmp.write("TRACEBACK (most recent call last):\n")
        self._tmp.write("  File 'app.py', line 10\n")
        self._tmp.flush()
        self._tmp.close()
        self.log_file = self._tmp.name

    def tearDown(self):
        try:
            os.unlink(self.log_file)
        except OSError:
            pass

    def _make(self, transport=None, max_lines=100):
        return LogUploader(
            transport, "term-001", self.log_file,
            max_lines=max_lines, version="2.0.0",
        )

    # ---------- 基础 payload ----------

    def test_upload_sends_correct_payload(self):
        tx = _CalledTransport()
        up = self._make(tx)
        ok = up.upload(TYPE_STARTUP, wait=True, timeout=1.0)
        self.assertTrue(ok)
        self.assertEqual(len(tx.calls), 1)
        method, path, payload, timeout = tx.calls[0]
        self.assertEqual(method, "POST")
        self.assertEqual(path, "/api/v1/logs")
        self.assertEqual(timeout, 1.0)
        self.assertEqual(payload["client_id"], "term-001")
        self.assertEqual(payload["version"], "2.0.0")
        self.assertEqual(payload["log_type"], TYPE_STARTUP)
        self.assertEqual(len(payload["lines"]), 5)

    def test_upload_max_lines_respected(self):
        tx = _CalledTransport()
        up = self._make(tx)
        up.upload(TYPE_SHUTDOWN, wait=True, max_lines=2, timeout=1.0, dedupe=False)
        payload = tx.calls[0][2]
        self.assertEqual(len(payload["lines"]), 2)

    # ---------- 异步模式 ----------

    def test_upload_async_starts_thread(self):
        tx = _CalledTransport()
        up = self._make(tx)
        ok = up.upload(TYPE_STARTUP, wait=False, timeout=1.0, dedupe=False)
        self.assertTrue(ok)
        with tx.condition:
            tx.condition.wait_for(lambda: len(tx.calls) >= 1, timeout=2.0)
        self.assertEqual(len(tx.calls), 1)

    # ---------- 异常吞掉 ----------

    def test_upload_swallows_transport_exception(self):
        tx = _CalledTransport()
        tx.raise_exc = ConnectionError("no server")
        up = self._make(tx)
        ok = up.upload(TYPE_SHUTDOWN, wait=True, timeout=0.5, dedupe=False)
        self.assertFalse(ok)

    def test_upload_handles_transport_fail_result(self):
        tx = _CalledTransport(fail=True)
        up = self._make(tx)
        ok = up.upload(TYPE_SHUTDOWN, wait=True, timeout=0.5, dedupe=False)
        self.assertFalse(ok)

    # ---------- 前置条件缺失 ----------

    def test_upload_no_transport(self):
        up = self._make(transport=None)
        ok = up.upload(TYPE_STARTUP, wait=True)
        self.assertFalse(ok)

    def test_upload_no_log_file(self):
        up = LogUploader(_CalledTransport(), "t", "", version="1.0")
        ok = up.upload(TYPE_STARTUP, wait=True)
        self.assertFalse(ok)

    # ---------- dedup ----------

    def test_dedup_prevents_second_upload(self):
        tx = _CalledTransport()
        up = self._make(tx)
        up.upload(TYPE_STARTUP, wait=True, timeout=1.0)
        up.upload(TYPE_STARTUP, wait=True, timeout=1.0)   # 重复
        self.assertEqual(len(tx.calls), 1)

    def test_dedup_disabled_allows_repeat(self):
        tx = _CalledTransport()
        up = self._make(tx)
        up.upload(TYPE_STARTUP, wait=True, dedupe=False, timeout=1.0)
        up.upload(TYPE_STARTUP, wait=True, dedupe=False, timeout=1.0)
        self.assertEqual(len(tx.calls), 2)

    # ---------- 所有四种 type ----------

    def test_all_four_types_accepted(self):
        tx = _CalledTransport()
        up = self._make(tx)
        for t in (TYPE_STARTUP, TYPE_SHUTDOWN, TYPE_CRASH, TYPE_PREFLIGHT_FAIL):
            up.upload(t, wait=True, dedupe=False, timeout=1.0)
        types_seen = {c[2]["log_type"] for c in tx.calls}
        self.assertEqual(types_seen, {
            TYPE_STARTUP, TYPE_SHUTDOWN, TYPE_CRASH, TYPE_PREFLIGHT_FAIL,
        })

    # ---------- 旧接口兼容 ----------

    def test_upload_startup_uses_async_mode(self):
        tx = _CalledTransport()
        up = self._make(tx)
        up.upload_startup()
        with tx.condition:
            tx.condition.wait_for(lambda: len(tx.calls) >= 1, timeout=2.0)
        self.assertEqual(tx.calls[0][2]["log_type"], TYPE_STARTUP)


if __name__ == "__main__":
    unittest.main()
