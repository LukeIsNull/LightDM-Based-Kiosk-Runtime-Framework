"""server.logs.LogStore 单元测试。

要点：ingest 接收完整 payload dict；error_regex 识别 CRITICAL/FATAL/ERROR/EXCEPTION/Traceback；
error_count / tail / clients / recent_errors。
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest

sys.path.insert(0, "src")

from kiosk.server.logs import LogStore


_SAMPLE_OK = [
    "2026-11-25 10:00:00 INFO  [kiosk.client] 页面加载完成",
    "2026-11-25 10:00:01 INFO  [kiosk.client] 心跳恢复",
]

_SAMPLE_WITH_ERROR = [
    "2026-11-25 10:00:00 INFO  [kiosk.client] 启动完成",
    "2026-11-25 10:00:02 ERROR [kiosk.client] 外设探测超时: scanner",
    "2026-11-25 10:00:03 CRITICAL [kiosk.client] 主循环未捕获异常",
    "Traceback (most recent call last):",
    "  File 'app.py', line 123, in run",
    "    boom()",
    "Exception: boom",
]


class LogStoreTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="kiosk-logs-")
        self.store = LogStore(self._tmp)

    def tearDown(self):
        for name in os.listdir(self._tmp):
            try:
                os.unlink(os.path.join(self._tmp, name))
            except OSError:
                pass
        try:
            os.rmdir(self._tmp)
        except OSError:
            pass

    def _payload(self, client_id, lines, log_type="startup", version="2.0.0"):
        return {
            "client_id": client_id,
            "version": version,
            "log_type": log_type,
            "lines": list(lines),
        }

    def test_ingest_writes_file_with_header(self):
        result = self.store.ingest(self._payload("term-001", _SAMPLE_OK),
                                    remote_addr="127.0.0.1")
        self.assertEqual(result["accepted"], len(_SAMPLE_OK))
        path = os.path.join(self._tmp, "term-001.log")
        self.assertTrue(os.path.exists(path))
        with open(path, encoding="utf-8") as fh:
            head = fh.readline()
        self.assertIn("upload type=startup", head)
        self.assertIn("version=2.0.0", head)

    def test_ingest_appends_same_client(self):
        self.store.ingest(self._payload("term-001", _SAMPLE_OK, "startup"))
        self.store.ingest(self._payload("term-001", _SAMPLE_OK, "shutdown"))
        with open(os.path.join(self._tmp, "term-001.log"), encoding="utf-8") as fh:
            content = fh.read()
        self.assertEqual(content.count("# ----"), 2)

    def test_ingest_records_separate_client_files(self):
        self.store.ingest(self._payload("term-A", _SAMPLE_OK))
        self.store.ingest(self._payload("term-B", _SAMPLE_OK))
        files = os.listdir(self._tmp)
        self.assertEqual(sorted(files), ["term-A.log", "term-B.log"])

    def test_error_count_identifies_errors(self):
        self.store.ingest(self._payload("term-001", _SAMPLE_WITH_ERROR))
        self.assertGreater(self.store.error_count(), 0)

    def test_error_count_zero_for_clean_log(self):
        self.store.ingest(self._payload("term-001", _SAMPLE_OK))
        self.assertEqual(self.store.error_count(), 0)

    def test_recent_errors_returns_matched_lines(self):
        self.store.ingest(self._payload("term-001", _SAMPLE_WITH_ERROR))
        errs = self.store.recent_errors(limit=5)
        self.assertIsInstance(errs, list)
        self.assertTrue(any("ERROR" in e.get("line", "") or e.get("level") == "error"
                            for e in errs))
        self.assertTrue(any(e.get("level") == "critical" for e in errs))

    def test_tail_returns_last_n_lines(self):
        self.store.ingest(self._payload("term-001", _SAMPLE_OK + _SAMPLE_OK))
        tail = self.store.tail("term-001", limit=2)
        self.assertEqual(len(tail), 2)

    def test_tail_no_such_client(self):
        self.assertEqual(self.store.tail("nope", limit=10), [])

    def test_clients_lists_all(self):
        self.store.ingest(self._payload("term-001", _SAMPLE_OK))
        self.store.ingest(self._payload("term-002", _SAMPLE_OK))
        self.assertEqual(sorted(self.store.clients()), ["term-001", "term-002"])

    def test_clients_empty(self):
        self.assertEqual(self.store.clients(), [])

    def test_ingest_requires_payload_dict(self):
        with self.assertRaises(ValueError):
            self.store.ingest("not-a-dict")

    def test_ingest_auto_generates_client_id(self):
        # 缺失 client_id 时不抛，会用 remote_addr 兜底生成一个
        result = self.store.ingest({"lines": _SAMPLE_OK}, remote_addr="10.0.0.1")
        self.assertTrue(result["client_id"].startswith("terminal-"))


if __name__ == "__main__":
    unittest.main()
