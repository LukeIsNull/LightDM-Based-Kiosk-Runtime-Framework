"""外设抽象：仅基类与聚合门面，无内置实现。"""

from .base import OK, BUSY, WARN, ERROR, UNAVAILABLE, Device, Provider
from .manager import PeripheralManager, ProviderRegistry

__all__ = ["OK", "BUSY", "WARN", "ERROR", "UNAVAILABLE",
           "Device", "Provider", "PeripheralManager", "ProviderRegistry"]
