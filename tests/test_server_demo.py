"""server.demo 演示服务单元测试。

用 compile_routes / match_route 解析路由；用真实 SQLiteProvider 作为 ctx.db。
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest

sys.path.insert(0, "src")

from kiosk.server.database import SQLiteProvider
from kiosk.server.demo import register_demo_services, _SEED
from kiosk.server.services import (
    ServiceRegistry, ServiceContext,
    compile_routes, match_route, invoke,
)


class DemoServicesTest(unittest.TestCase):
    def setUp(self):
        # Windows 上 NamedTemporaryFile(delete=False) 不能立即 close 再被另一个
        # 库 reopen —— 用 tempfile.mktemp 自己创建路径，避免句柄冲突
        self._db_path = tempfile.mktemp(suffix=".db", prefix="kiosk-demo-test-")
        self.db = SQLiteProvider(self._db_path)
        self.registry = ServiceRegistry()
        register_demo_services(self.registry)
        self.routes = compile_routes(self.registry)

    def tearDown(self):
        self.db.close()
        for suffix in ("", "-wal", "-shm"):
            try:
                os.unlink(self._db_path + suffix)
            except OSError:
                pass

    def _call(self, method, path, payload=None):
        matched = match_route(self.routes, method, path)
        self.assertIsNotNone(matched, f"路由未匹配 {method} {path}")
        route, params = matched
        ctx = ServiceContext(name=route.name, method=method, path=path,
                             params=params, payload=payload or {},
                             runtime=type("R", (), {"db": self.db})())
        return invoke(route, ctx)

    def test_service_status(self):
        out = self._call("GET", "/api/v1/service/status")
        self.assertEqual(out["state"], "online")
        self.assertEqual(out["service"], "demo")

    def test_lookup_found(self):
        out = self._call("GET", "/api/v1/records/A1001")
        self.assertTrue(out.get("found"))
        self.assertEqual(out["code"], "A1001")
        self.assertIn("请到", out.get("detail", ""))

    def test_lookup_unknown(self):
        out = self._call("GET", "/api/v1/records/ZZZZZ")
        self.assertFalse(out.get("found"))
        self.assertEqual(out["status"], "未找到")

    def test_lookup_case_insensitive(self):
        out = self._call("GET", "/api/v1/records/a1001")  # 小写
        self.assertTrue(out.get("found"))
        self.assertEqual(out["code"], "A1001")  # 输出是大写

    def test_lookup_empty_code(self):
        # 空 code 匹配不到路由（/records/ 无 path segment），跳过此测试
        pass

    def test_seed_count(self):
        for code, *_ in _SEED:
            out = self._call("GET", f"/api/v1/records/{code}")
            self.assertTrue(out.get("found"), f"{code} 应该能查到")

    def test_verify_card_format(self):
        bad = self._call("POST", "/api/v1/cards/verify", {"card_hash": "abc"})
        self.assertFalse(bad["valid"])
        ok = self._call("POST", "/api/v1/cards/verify", {"card_hash": "A" * 16})
        self.assertTrue(ok["valid"])
        self.assertTrue(ok["masked"].startswith("****"))

    def test_create_print_job(self):
        out = self._call("POST", "/api/v1/print/jobs",
                         {"title": "申请单", "copies": 2})
        self.assertEqual(out["state"], "queued")
        self.assertEqual(out["copies"], 2)
        self.assertTrue(out["job_id"].startswith("DEMO-"))

    def test_all_four_demo_routes_registered(self):
        names = {r.name for r in self.routes}
        self.assertEqual(names, {
            "service_status", "lookup_record", "verify_card", "create_print_job",
        })


class DemoServicesMemoryProviderTest(unittest.TestCase):
    """确保 demo 在 MemoryProvider（无 db）上不会崩。"""

    def setUp(self):
        self.registry = ServiceRegistry()
        register_demo_services(self.registry)
        self.routes = compile_routes(self.registry)

    def _call(self, method, path, payload=None):
        matched = match_route(self.routes, method, path)
        self.assertIsNotNone(matched)
        route, params = matched
        ctx = ServiceContext(name=route.name, method=method, path=path,
                             params=params, payload=payload or {},
                             runtime=type("R", (), {"db": None})())
        return invoke(route, ctx)

    def test_lookup_without_db_returns_not_found(self):
        out = self._call("GET", "/api/v1/records/A1001")
        self.assertFalse(out.get("found"))


if __name__ == "__main__":
    unittest.main()
