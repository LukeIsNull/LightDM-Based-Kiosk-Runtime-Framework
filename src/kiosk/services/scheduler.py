"""后台轮询调度（对应审查报告 S1 / S2）。

设计目标：
    * 采集与设备探测全部放到工作线程，主循环只做"把结果丢给 UI"；
    * 单次异常绝不允许终止轮询（原实现在回调抛异常时会让 GLib 定时器被永久移除）；
    * emit 由调用方注入，因此在无 GTK 环境下也能做单元测试。
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Callable, Optional

LOG = logging.getLogger("kiosk.scheduler")


class Poller:
    """周期性执行 producer()，并把结果交给 emit()。线程安全、可停止。"""

    def __init__(self, interval: float, producer: Callable[[], object],
                 emit: Callable[[object], None], name: str = "poller"):
        self._interval = max(float(interval), 0.5)
        self._producer = producer
        self._emit = emit
        self._name = name
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._failures = 0

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="kiosk-%s" % self._name, daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=timeout)

    def _run(self) -> None:
        # 启动时立即先跑一次，避免首屏空等一个周期
        while not self._stop.is_set():
            started = time.monotonic()
            try:
                payload = self._producer()
                if payload is not None:
                    self._emit(payload)
                self._failures = 0
            except Exception:                          # noqa: BLE001 - 必须兜住一切
                self._failures += 1
                LOG.exception("采集任务 %s 失败（第 %d 次）", self._name, self._failures)
            elapsed = time.monotonic() - started
            self._stop.wait(max(self._interval - elapsed, 0.1))


class OneShotWorker:
    """一次性后台任务（例如"查询一次后端""打印一个作业"）。

    结果通过 done(ok, payload, error) 回主线程，调用方决定如何渲染。
    """

    def __init__(self, name: str, done: Callable[[bool, object, Optional[str]], None]):
        self._name = name
        self._done = done
        self._thread: Optional[threading.Thread] = None

    def is_alive(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def submit(self, func: Callable[[], object]) -> threading.Thread:
        def _run() -> None:
            try:
                payload = func()
            except Exception as exc:                   # noqa: BLE001
                LOG.exception("任务 %s 异常", self._name)
                self._done(False, None, str(exc))
                return
            self._done(True, payload, None)

        thread = threading.Thread(target=_run, name="kiosk-task-%s" % self._name, daemon=True)
        self._thread = thread
        thread.start()
        return thread
