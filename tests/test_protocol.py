"""shared.protocol 单元测试。

Result 对象、标准响应 dict、SSE 帧编码、远程命令白名单。
"""
from __future__ import annotations

import sys
import time
import unittest

sys.path.insert(0, "src")

from kiosk.shared.protocol import (
    Result, REMOTE_COMMANDS,
    EVENT_CONNECTED, EVENT_UPDATE_AVAILABLE, EVENT_CONFIG_CHANGED,
    EVENT_REMOTE_COMMAND, EVENT_NOTICE,
    ok_response, error_response, now_ts, sse_frame, sse_comment,
)


class ResultTest(unittest.TestCase):
    def test_ok_default(self):
        r = Result(ok=True)
        self.assertTrue(r.ok)
        self.assertEqual(r.status, 0)
        self.assertIsNone(r.data)
        self.assertEqual(r.error, "")

    def test_ok_with_data(self):
        r = Result(ok=True, data={"a": 1}, status=201)
        self.assertTrue(r.ok)
        self.assertEqual(r.data, {"a": 1})
        self.assertEqual(r.status, 201)

    def test_fail_default(self):
        r = Result(ok=False, error="bad")
        self.assertFalse(r.ok)
        self.assertEqual(r.error, "bad")

    def test_to_dict_roundtrip(self):
        r = Result(ok=True, data=[1, 2, 3])
        d = r.to_dict()
        self.assertEqual(d["ok"], True)
        self.assertEqual(d["data"], [1, 2, 3])


class ResponseHelpersTest(unittest.TestCase):
    def test_ok_response_shape(self):
        d = ok_response("hello")
        self.assertEqual(d, {"ok": True, "data": "hello", "error": ""})

    def test_error_response_shape(self):
        d = error_response("no")
        self.assertEqual(d, {"ok": False, "data": None, "error": "no"})


class SSEToolsTest(unittest.TestCase):
    def test_now_ts_in_reasonable_range(self):
        now = int(time.time())
        t = now_ts()
        self.assertGreaterEqual(t, now - 5)
        self.assertLessEqual(t, now + 5)

    def test_sse_frame_encodes_json_and_id(self):
        frame = sse_frame("notice", {"text": "hi"})
        text = frame.decode("utf-8")
        self.assertIn("event: notice", text)
        self.assertIn('"text": "hi"', text)
        self.assertTrue(text.endswith("\n\n"))

    def test_sse_comment(self):
        c = sse_comment("keepalive")
        self.assertEqual(c, b": keepalive\n\n")


class ConstantsTest(unittest.TestCase):
    def test_remote_commands_safe_list(self):
        self.assertEqual(REMOTE_COMMANDS, ("reload", "restart"))

    def test_event_names_fixed(self):
        self.assertEqual(EVENT_CONNECTED, "connected")
        self.assertEqual(EVENT_UPDATE_AVAILABLE, "update_available")
        self.assertEqual(EVENT_CONFIG_CHANGED, "config_changed")
        self.assertEqual(EVENT_REMOTE_COMMAND, "remote_command")
        self.assertEqual(EVENT_NOTICE, "notice")


if __name__ == "__main__":
    unittest.main()
