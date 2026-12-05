"""示例 Client 扩展：演示命令插槽与系统信息 Probe 插槽。

这个文件不是框架的一部分，可以整体删除或替换为业务实现。
"""

from __future__ import annotations

import hashlib
import os
import time
from typing import Dict, Optional, Tuple

from kiosk.shared.templates import FrontendSlot


# --------------------------------------------------------------------------- 插槽模板
class DemoFrontendSlot(FrontendSlot):
    """演示“前端插槽模板”：AI 生成业务代码时可以照这个骨架扩展。

    关键点：
        * template_id 全局唯一，日志会自动落在 ``kiosk.slot.demo_frontend``；
        * update() 对应架构图里的 “update function”；
        * 注册钩子统一叫 ``register_slot_templates``。
    """

    kind = "frontend"
    template_id = "demo_frontend"
    description = "演示前端插槽：接收更新并回显"

    def update(self, payload, ctx=None):
        self.logger.info("演示插槽收到更新: %s", sorted((payload or {}).keys()))
        return payload


def register_slot_templates(registry) -> None:
    registry.register("demo_frontend", DemoFrontendSlot())


# --------------------------------------------------------------------------- 命令
def register_client_commands(registry) -> None:
    registry.register("lookup", _cmd_lookup)
    registry.register("print", _cmd_print)
    registry.register("card", _cmd_card)


def _cmd_lookup(data: dict, ctx) -> None:
    code = str(data.get("code", ""))[:32]
    ctx.push("busy", {"action": "lookup"})
    ctx.run_async("lookup", lambda: ctx.api.lookup_record(code),
                  lambda result: ctx.push("lookup", {
                      "ok": result.ok, "data": result.data, "error": result.error}))


def _cmd_print(data: dict, ctx) -> None:
    title = str(data.get("title", ""))[:64]
    try:
        copies = int(data.get("copies", 1))
    except (TypeError, ValueError):
        copies = 1
    ctx.push("busy", {"action": "print"})
    ctx.run_async("print", lambda: ctx.api.create_print_job(title, copies),
                  lambda result: ctx.push("print", {
                      "ok": result.ok, "data": result.data, "error": result.error}))


def _cmd_card(data: dict, ctx) -> None:
    """接收读卡器/扫码器送入的原文，只在内存里做一次哈希，绝不上屏、不落盘。"""
    raw = str(data.get("card", ""))[:64]
    if not raw:
        ctx.push("card", {"ok": False, "data": None, "error": "未读取到卡片信息"})
        return
    card_hash = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    ctx.push("busy", {"action": "card"})
    ctx.run_async("card", lambda: ctx.api.verify_card(card_hash),
                  lambda result: ctx.push("card", {
                      "ok": result.ok, "data": result.data, "error": result.error,
                      "masked": "****" + raw[-4:] if len(raw) >= 4 else "****"}))


# --------------------------------------------------------------------------- 系统信息
def register_system_probes(registry) -> None:
    registry.register("demo", DemoSystemProbe())


class DemoSystemProbe:
    """演示用 /proc 采集器；业务方可按需替换为自己的实现。"""

    name = "demo"
    interval = 2.0

    def __init__(self) -> None:
        self._last: Optional[Dict[str, Tuple[int, int]]] = None
        self._last_time: Optional[float] = None

    def collect(self) -> dict:
        info: dict = {"ok": {}}
        info.update(self._collect_load())
        info.update(self._collect_mem())
        info.update(self._collect_net())
        info.update(self._collect_uptime())
        return info

    @staticmethod
    def _collect_load() -> dict:
        try:
            load1 = os.getloadavg()[0]
        except (OSError, AttributeError):
            return {"load": None, "load_over": False, "ok": {"load": False}}
        cpu_count = os.cpu_count() or 1
        percent = (load1 / cpu_count) * 100.0
        return {
            "load": round(min(percent, 100.0), 1),
            "load_raw": round(percent, 1),
            "load_over": percent > 100.0,
            "ok": {"load": True},
        }

    @staticmethod
    def _collect_mem() -> dict:
        values: Dict[str, int] = {}
        try:
            with open("/proc/meminfo", "r", encoding="utf-8") as handle:
                for line in handle:
                    if ":" not in line:
                        continue
                    key, rest = line.split(":", 1)
                    parts = rest.split()
                    if parts and parts[0].isdigit():
                        values[key.strip()] = int(parts[0])
        except OSError:
            return {"mem": None, "ok": {"mem": False}}
        total = values.get("MemTotal", 0)
        available = values.get("MemAvailable", values.get("MemFree", 0))
        if total <= 0:
            return {"mem": None, "ok": {"mem": False}}
        used = max(0, min(int(((total - available) / total) * 100), 100))
        return {"mem": used, "ok": {"mem": True}}

    @staticmethod
    def _read_counters() -> Optional[Dict[str, Tuple[int, int]]]:
        try:
            with open("/proc/net/dev", "r", encoding="utf-8") as handle:
                lines = handle.readlines()
        except OSError:
            return None
        counters: Dict[str, Tuple[int, int]] = {}
        for line in lines[2:]:
            if ":" not in line:
                continue
            iface, rest = line.split(":", 1)
            iface = iface.strip()
            parts = rest.split()
            if not iface or iface == "lo" or len(parts) < 9:
                continue
            try:
                counters[iface] = (int(parts[0]), int(parts[8]))
            except ValueError:
                continue
        return counters

    def _collect_net(self) -> dict:
        now = time.time()
        counters = self._read_counters()
        if counters is None:
            self._last_time = now
            return {"net": None, "net_ifaces": 0, "ok": {"net": False}}
        mbps = 0.0
        if self._last is not None and self._last_time is not None:
            elapsed = now - self._last_time
            if elapsed > 0:
                total = 0
                for iface, (rx, tx) in counters.items():
                    prev = self._last.get(iface)
                    if not prev:
                        continue
                    total += max(rx - prev[0], 0) + max(tx - prev[1], 0)
                mbps = (total * 8.0) / elapsed / 1024.0 / 1024.0
        self._last = counters
        self._last_time = now
        return {"net": round(mbps, 2), "net_ifaces": len(counters), "ok": {"net": True}}

    @staticmethod
    def _collect_uptime() -> dict:
        try:
            with open("/proc/uptime", "r", encoding="utf-8") as handle:
                uptime = float(handle.read().split()[0])
        except (OSError, ValueError, IndexError):
            return {"uptime": "--:--:--", "ok": {"uptime": False}}
        hours = int(uptime // 3600)
        minutes = int((uptime % 3600) // 60)
        seconds = int(uptime % 60)
        return {"uptime": "%02d:%02d:%02d" % (hours, minutes, seconds),
                "ok": {"uptime": True}}
