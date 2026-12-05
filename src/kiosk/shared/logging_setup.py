"""日志、崩溃捕获与 systemd 心跳。

要点：
    * 一律写日志，不 print 到控制台（避免崩溃栈打在公众可见的屏幕上）；
    * faulthandler 捕获原生崩溃（GDK/WebKit 段错误）时的 Python 栈；
    * sd_notify 让 systemd/包装脚本能判断"已就绪"与"心跳正常"。
"""

from __future__ import annotations

import faulthandler
import logging
import os
import socket
import sys
from typing import Optional

_FHANDLE = None


def resolve_log_file(path_arg: Optional[str], default: str,
                     fallback_name: str) -> Optional[str]:
    """选择第一个可写的日志路径：显式参数 > 默认路径 > 用户目录兜底。

    Client 与 Server 的入口逻辑完全相同，统一放在这里，避免两边各写一份。
    """
    candidates = [path_arg] if path_arg else [
        default, os.path.join(os.path.expanduser("~"), fallback_name)]
    for candidate in candidates:
        if not candidate:
            continue
        try:
            os.makedirs(os.path.dirname(candidate) or ".", exist_ok=True)
            return candidate
        except OSError:
            continue
    return None


def sd_notify(state: str, unset: bool = False) -> bool:
    """向 systemd 发送状态（READY=1 / WATCHDOG=1 等）。无 NOTIFY_SOCKET 时静默失败。"""
    addr = os.environ.get("NOTIFY_SOCKET")
    if not addr:
        return False
    if addr.startswith("@"):          # 抽象命名空间
        addr = "\0" + addr[1:]
    try:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        sock.sendto(state.encode("utf-8"), addr)
        sock.close()
        if unset:
            os.environ.pop("NOTIFY_SOCKET", None)
        return True
    except OSError:
        return False


def setup(level: int = logging.INFO, log_file: Optional[str] = None) -> logging.Logger:
    """初始化根日志。log_file 可写时同时落盘，并启用 faulthandler。"""
    root = logging.getLogger()
    root.setLevel(level)
    for handler in list(root.handlers):
        root.removeHandler(handler)

    formatter = logging.Formatter(
        "%(asctime)s %(levelname)s [%(name)s] %(message)s", "%Y-%m-%d %H:%M:%S"
    )
    stream = logging.StreamHandler(sys.stderr)
    stream.setFormatter(formatter)
    root.addHandler(stream)

    global _FHANDLE
    if log_file:
        try:
            os.makedirs(os.path.dirname(log_file), exist_ok=True)
            file_handler = logging.FileHandler(log_file, encoding="utf-8")
            file_handler.setFormatter(formatter)
            root.addHandler(file_handler)
            _FHANDLE = open(log_file, "a", encoding="utf-8")   # faulthandler 需要长期句柄
            faulthandler.enable(_FHANDLE, all_threads=True)
        except OSError:
            logging.getLogger("kiosk.logging").warning("日志文件不可写: %s", log_file)

    # 未捕获异常也走日志，并保留 traceback
    def _excepthook(exc_type, exc_value, exc_tb):
        logging.getLogger("kiosk").critical(
            "未捕获异常", exc_info=(exc_type, exc_value, exc_tb)
        )

    sys.excepthook = _excepthook
    return root


def install_glib_log_bridge() -> None:
    """把 GLib 的 warning/critical 汇入 Python 日志（需在导入 gi 之后调用）。"""
    try:
        from gi.repository import GLib
    except Exception:            # pragma: no cover - 无 gi 环境
        return

    def _handler(domain, level, message, *args):
        logging.getLogger("glib").log(
            logging.WARNING if level in (GLib.LogLevelFlags.LEVEL_CRITICAL,
                                         GLib.LogLevelFlags.LEVEL_WARNING) else logging.DEBUG,
            "[%s] %s", domain, message,
        )

    GLib.log_set_handler("Gtk", GLib.LogLevelFlags.LEVEL_WARNING, _handler)
    GLib.log_set_handler("WebKit", GLib.LogLevelFlags.LEVEL_WARNING, _handler)
