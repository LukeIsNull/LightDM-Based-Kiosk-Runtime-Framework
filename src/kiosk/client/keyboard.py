"""屏幕键盘（onboard）控制：单例、限流、按真实分辨率定位。

为什么保留 onboard：页内键盘覆盖 ASCII/数字/符号，中文输入仍需 onboard 的输入法。
默认配置 keyboard_mode=page，只有需要中文或完整布局时才启用 onboard。
"""

from __future__ import annotations

import logging
import time

from ..shared.security import run, spawn

LOG = logging.getLogger("kiosk.client.keyboard")


class OnboardController:
    def __init__(self, path: str, height: int, layout: str = "Compact") -> None:
        self._path = path
        self._height = max(int(height), 200)
        self._layout = layout or "Compact"
        self._proc = None
        self._last_toggle = 0.0
        self._screen = (1024, 768)

    def set_screen(self, width: int, height: int) -> None:
        self._screen = (max(width, 320), max(height, 240))

    def is_running(self) -> bool:
        if self._proc is not None and self._proc.poll() is None:
            return True
        # 兜底：进程句柄失效（例如被外部启动）时用 pgrep 精确匹配
        result = run(["pgrep", "-x", "onboard"], timeout=1.0)
        return bool(result and result.returncode == 0 and result.stdout.strip())

    def show(self) -> bool:
        now = time.monotonic()
        if now - self._last_toggle < 0.5:
            return False
        self._last_toggle = now

        if self.is_running():
            LOG.info("onboard 已在运行，跳过")
            return True

        width, height = self._screen
        args = [
            self._path,
            "--size", "%dx%d" % (width, self._height),
            "--layout", self._layout,
            "-x", "0",
            "-y", str(max(height - self._height, 0)),
        ]
        self._proc = spawn(args)
        if self._proc is None:
            LOG.warning("onboard 启动失败: %s", self._path)
            return False
        LOG.info("onboard 已启动 pid=%s 位置=(0,%d) 尺寸=%dx%d",
                 self._proc.pid, max(height - self._height, 0), width, self._height)
        return True

    def hide(self) -> bool:
        if self._proc is not None and self._proc.poll() is None:
            try:
                self._proc.terminate()
                return True
            except OSError:
                pass
        result = run(["pkill", "-x", "onboard"], timeout=1.0)
        return bool(result and result.returncode == 0)

    def toggle(self) -> bool:
        if self.is_running():
            return self.hide()
        return self.show()

    def shutdown(self) -> None:
        self.hide()
