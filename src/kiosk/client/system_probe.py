"""系统信息采集插槽。

框架**不内置任何采集器**（原 SystemInfoCollector 已移除）。需要展示设备信息的业务方
在 Client 扩展中注册 Probe：

    def register_system_probes(registry):
        registry.register("cpu", CpuProbe())

多个 Probe 的返回 dict 会被合并成一个 payload 推送给前端；键名冲突时后注册者覆盖。
"""

from __future__ import annotations

from typing import Any, Dict

from ..shared.slots import SlotRegistry


class SystemProbe:
    """采集器基类。collect() 必须快速返回（<100ms）且不抛异常。"""

    name = "probe"
    interval = 2.0

    def collect(self) -> Dict[str, Any]:          # pragma: no cover - 抽象方法
        raise NotImplementedError


class SystemProbeRegistry(SlotRegistry):
    """name -> SystemProbe。"""

    def __init__(self) -> None:
        super().__init__("system_probes")
