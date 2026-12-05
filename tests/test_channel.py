"""server.channel 单元测试。

覆盖：auto/approve/deny 三种接入模式、密钥交换、常量时间校验、
吊销、SSE 闸门与“只向已批准终端推送”。
"""
from __future__ import annotations

import sys
import unittest

sys.path.insert(0, "src")

from kiosk.server.channel import (
    MODE_APPROVE, MODE_AUTO, MODE_DENY, STATE_ACTIVE, STATE_APPROVED,
    STATE_DENIED, STATE_PENDING, STATE_REVOKED, MessageChannelManager,
)


class _FakeBroker:
    def __init__(self):
        self.events = []

    def publish(self, event, data, client_id=None):
        self.events.append((event, data, client_id))
        return 1


class AutoModeTest(unittest.TestCase):
    def setUp(self):
        self.broker = _FakeBroker()
        self.manager = MessageChannelManager(MODE_AUTO, self.broker)

    def test_register_auto_approved_with_key(self):
        record = self.manager.register("term-001", {"version": "2.0.0"})
        self.assertEqual(record.state, STATE_APPROVED)
        self.assertTrue(record.channel_id)
        self.assertTrue(record.message_key)
        payload = self.manager.payload(record, include_key=True)
        self.assertEqual(payload["message_key"], record.message_key)

    def test_status_never_returns_key(self):
        self.manager.register("term-001")
        payload = self.manager.status_payload("term-001")
        self.assertNotIn("message_key", payload)
        # has_key 只说明“服务端已有密钥”，不泄露密钥内容
        self.assertTrue(payload["has_key"])

    def test_authorize_with_correct_key(self):
        record = self.manager.register("term-001")
        self.assertTrue(self.manager.authorize(
            "term-001", record.channel_id, record.message_key))
        self.assertFalse(self.manager.authorize(
            "term-001", record.channel_id, "wrong"))

    def test_publish_only_to_approved(self):
        self.manager.register("term-001")
        delivered = self.manager.publish("notice", {"text": "hi"}, "term-001")
        self.assertEqual(delivered, 1)
        self.assertEqual(self.manager.publish("notice", {}, "term-404"), 0)


class ApproveModeTest(unittest.TestCase):
    def setUp(self):
        self.broker = _FakeBroker()
        self.manager = MessageChannelManager(MODE_APPROVE, self.broker)

    def test_pending_then_approve_then_exchange(self):
        record = self.manager.register("term-002")
        self.assertEqual(record.state, STATE_PENDING)
        key, reason = self.manager.exchange_key("term-002", record.channel_id)
        self.assertIsNone(key)
        self.assertIn("等待", reason)

        self.manager.approve("term-002", "ok")
        status = self.manager.status_payload("term-002")
        self.assertEqual(status["state"], STATE_APPROVED)
        self.assertNotIn("message_key", status)

        key, reason = self.manager.exchange_key(
            "term-002", status["channel_id"])
        self.assertTrue(key)
        self.assertEqual(reason, "")
        self.assertEqual(self.manager.get("term-002").state, STATE_ACTIVE)
        # 幂等：再次交换返回同一把密钥
        again, _ = self.manager.exchange_key("term-002", status["channel_id"])
        self.assertEqual(key, again)

    def test_deny_blocks_key_and_publish(self):
        self.manager.register("term-003")
        self.manager.deny("term-003", "不允许")
        record = self.manager.get("term-003")
        self.assertEqual(record.state, STATE_DENIED)
        key, reason = self.manager.exchange_key("term-003", record.channel_id)
        self.assertIsNone(key)
        self.assertEqual(reason, "不允许")
        self.assertEqual(self.manager.publish("notice", {}, "term-003"), 0)

    def test_guard_sse_requires_approval(self):
        allowed, reason, _ = self.manager.guard_sse("term-004", "", "")
        self.assertFalse(allowed)
        self.assertIn("尚未申请", reason)

        record = self.manager.register("term-004")
        allowed, reason, _ = self.manager.guard_sse("term-004", "", "")
        self.assertFalse(allowed)
        self.assertIn("等待", reason)

        approved = self.manager.approve("term-004")
        key, _ = self.manager.exchange_key("term-004", approved.channel_id)
        allowed, _, _ = self.manager.guard_sse(
            "term-004", approved.channel_id, key)
        self.assertTrue(allowed)

    def test_revoke_clears_key(self):
        record = self.manager.approve(self.manager.register("term-005").client_id)
        key, _ = self.manager.exchange_key("term-005", record.channel_id)
        self.manager.revoke("term-005", "设备报废")
        self.assertEqual(self.manager.get("term-005").state, STATE_REVOKED)
        self.assertFalse(self.manager.authorize("term-005", record.channel_id, key))
        self.assertEqual(self.manager.publish("notice", {}, "term-005"), 0)


class DenyModeTest(unittest.TestCase):
    def test_deny_mode_rejects_everything(self):
        manager = MessageChannelManager(MODE_DENY, _FakeBroker())
        record = manager.register("term-006")
        self.assertEqual(record.state, STATE_DENIED)
        allowed, reason, _ = manager.guard_sse("term-006", "", "")
        self.assertFalse(allowed)
        self.assertIn("关闭", reason)


if __name__ == "__main__":
    unittest.main()
