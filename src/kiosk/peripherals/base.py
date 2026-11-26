"""外设抽象：统一状态模型与 Provider 基类。

本框架**不内置任何外设实现**。业务方通过 Client 侧扩展注册 Provider：

    def register_providers(registry):
        registry.register("my_reader", MyReader())

约定：provider 永远不抛异常、永远返回 Device 列表；不可用就返回 UNAVAILABLE，
由前端显示"设备不可用"，绝不让外设问题影响主界面。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import List

OK = "ok"                    # 正常可用
BUSY = "busy"                # 忙（打印中、扫描中）
WARN = "warn"                # 需要关注（缺纸、脱机、未配置）
ERROR = "error"              # 故障（卡纸、停止）
UNAVAILABLE = "unavailable"  # 不存在或驱动不可用

_VALID = {OK, BUSY, WARN, ERROR, UNAVAILABLE}


@dataclass
class Device:
    kind: str
    name: str
    status: str = UNAVAILABLE
    detail: str = ""

    def __post_init__(self) -> None:
        if self.status not in _VALID:
            self.status = UNAVAILABLE

    def to_dict(self) -> dict:
        return {
            "kind": self.kind,
            "name": self.name,
            "status": self.status,
            "detail": self.detail,
        }


class Provider:
    """外设提供者基类。子类实现 probe()，并保证不抛异常。"""

    kind = "device"
    label = "设备"

    def probe(self) -> List[Device]:           # pragma: no cover - 抽象方法
        raise NotImplementedError

    def unavailable(self, detail: str = "") -> List[Device]:
        return [Device(kind=self.kind, name=self.label, status=UNAVAILABLE, detail=detail)]
