"""外设聚合门面。

职责：
    * 只装配业务方注册的 Provider（框架无内置外设）；
    * 每个 Provider 在独立线程里探测，带超时，任何一个慢/挂都不会拖住界面；
    * 可选接入 pyudev，热插拔时立刻刷新（替代低频轮询）。
"""

from __future__ import annotations

import logging
import threading
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from typing import Callable, List, Optional

from ..shared.config import sanitize_for_display
from ..shared.slots import SlotRegistry
from .base import UNAVAILABLE, Device, Provider

LOG = logging.getLogger("kiosk.peripherals")

PROBE_TIMEOUT = 2.5


class ProviderRegistry(SlotRegistry):
    """外设 Provider 插槽：name -> Provider 实例。"""

    def __init__(self) -> None:
        super().__init__("peripheral_providers")


class PeripheralManager:
    def __init__(self, providers: Optional[List[Provider]] = None) -> None:
        self._providers: List[Provider] = [p for p in (providers or []) if p is not None]

        # 每个 provider 使用固定的单线程 executor：SANE 等原生驱动既不能并发
        # 进入，也不应每次从不同的线程初始化/退出。
        self._executors = {
            provider: ThreadPoolExecutor(max_workers=1,
                                         thread_name_prefix="kiosk-%s" % provider.kind)
            for provider in self._providers
        }
        self._futures = {}
        self._state_lock = threading.Lock()
        self._stopped = False
        self._watch_thread: Optional[threading.Thread] = None
        self._watch_stop = threading.Event()
        self._last_change = 0.0

    @property
    def providers(self) -> List[Provider]:
        return list(self._providers)

    # ---------- 探测 ----------
    def snapshot(self) -> List[dict]:
        """并发探测全部 provider，返回可直接交给前端的数据。

        注意：这里不会抛异常。探测超时/异常统一降级为 UNAVAILABLE。
        """
        with self._state_lock:
            if self._stopped:
                return []
            futures = {}
            for provider in self._providers:
                future = self._futures.get(provider)
                # 原生调用超时后仍可能在运行。复用同一个 future，绝不把新的
                # 探测排进队列；并发的页面刷新/轮询也只等待这一次探测。
                if future is None:
                    future = self._executors[provider].submit(self._safe_probe, provider)
                    self._futures[provider] = future
                futures[provider] = future

        devices: List[dict] = []
        for provider, future in futures.items():
            try:
                probed = future.result(timeout=PROBE_TIMEOUT)
            except FutureTimeout:
                LOG.warning("外设探测超时: %s", provider.kind)
                devices.append(self._normalize(
                    Device(provider.kind, provider.label, UNAVAILABLE, "探测超时")
                ))
            except Exception:                       # noqa: BLE001
                self._mark_consumed(provider, future)
                LOG.exception("外设探测异常: %s", provider.kind)
                devices.append(self._normalize(
                    Device(provider.kind, provider.label, UNAVAILABLE, "探测异常")
                ))
            else:
                self._mark_consumed(provider, future)
                for device in probed:
                    devices.append(self._normalize(device))
        return devices

    def _mark_consumed(self, provider: Provider, future) -> None:
        """只有取到结果后才允许下一轮创建新任务；超时的结果不能丢弃。"""
        with self._state_lock:
            if self._futures.get(provider) is future:
                del self._futures[provider]

    @staticmethod
    def _safe_probe(provider: Provider) -> List[Device]:
        try:
            return provider.probe() or [Device(provider.kind, provider.label, UNAVAILABLE, "无结果")]
        except Exception:                            # noqa: BLE001
            LOG.exception("provider probe 抛出异常: %s", provider.kind)
            return [Device(provider.kind, provider.label, UNAVAILABLE, "驱动异常")]

    @staticmethod
    def _normalize(device: Device) -> dict:
        payload = device.to_dict()
        payload["name"] = sanitize_for_display(payload.get("name", ""), 40)
        payload["detail"] = sanitize_for_display(payload.get("detail", ""), 60)
        return payload

    # ---------- 热插拔 ----------
    def start_watch(self, on_change: Callable[[], None], min_interval: float = 1.0) -> bool:
        """接入 udev 事件；pyudev 不可用时返回 False，由调用方回落到轮询。"""
        try:
            import pyudev  # type: ignore
        except Exception:
            LOG.info("pyudev 不可用，外设状态按轮询刷新")
            return False

        def _run() -> None:
            try:
                context = pyudev.Context()
                monitor = pyudev.Monitor.from_netlink(context)
                monitor.filter_by(subsystem="usb")
                import time
                for _device in monitor:
                    now = time.time()
                    if now - self._last_change < min_interval:
                        continue
                    self._last_change = now
                    try:
                        on_change()
                    except Exception:              # noqa: BLE001
                        LOG.exception("热插拔回调异常")
            except Exception:                       # noqa: BLE001
                LOG.exception("udev 监听退出")

        self._watch_thread = threading.Thread(target=_run, name="kiosk-udev", daemon=True)
        self._watch_thread.start()
        return True

    def stop(self) -> None:
        self._watch_stop.set()
        with self._state_lock:
            if self._stopped:
                return
            self._stopped = True
            executors = list(self._executors.values())

        # wait=True：原生驱动可能仍在调用中，等它返回再退出，避免解释器收尾时崩溃。
        for executor in executors:
            executor.shutdown(wait=True)
