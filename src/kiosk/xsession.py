"""X 会话探测（改造自原 kiosk-demo.py 的环境自检部分）。

相对原实现的改动：
    * 不再用 `ps aux` 的文本输出当权威来源（V8），改读 /proc/<pid>/cmdline 并校验
      /proc/<pid>/exe 确实是 Xorg；
    * 检查 /tmp/.X11-unix 下的 socket 类型与属主（该目录世界可写，可被伪造）；
    * 探测失败不再直接 sys.exit，改为抛出异常由上层决定（便于重试与降级）；
    * 等待 X 就绪（带退避重试），解决"服务先起、X 后起"的启动竞态。
"""

from __future__ import annotations

import logging
import os
import stat
import time
from typing import List, Optional, Tuple

from .shared.security import resolve_exec, run

LOG = logging.getLogger("kiosk.xsession")

XORG_EXEC_HINTS = ("/usr/lib/xorg/Xorg", "/usr/lib/xorg/Xorg.wrap", "/usr/bin/Xorg")


class DisplayUnavailable(Exception):
    """没有任何可用 X display。"""


def list_displays() -> List[str]:
    """枚举 /tmp/.X11-unix/X* 对应的 display 号。"""
    displays: List[str] = []
    pattern = "/tmp/.X11-unix"
    try:
        names = sorted(os.listdir(pattern))
    except OSError:
        return displays
    for name in names:
        if not name.startswith("X"):
            continue
        suffix = name[1:]
        if suffix.isdigit():
            displays.append(":" + suffix)
    return displays


def _socket_trusted(display: str) -> bool:
    """socket 必须是 S_IFSOCK，且属主为 root 或当前用户（防伪造 socket）。"""
    path = "/tmp/.X11-unix/X" + display.lstrip(":")
    try:
        st = os.lstat(path)
    except OSError:
        return False
    if not stat.S_ISSOCK(st.st_mode):
        LOG.warning("%s 不是 socket，忽略", path)
        return False
    if st.st_uid not in (0, os.geteuid()):
        LOG.warning("%s 属主 uid=%d 不可信，忽略", path, st.st_uid)
        return False
    return True


def probe(display: str, auth: Optional[str], timeout: float = 3.0) -> bool:
    """用 xdpyinfo 验证 display 可用；xdpyinfo 缺失时退化为"socket 存在即可用"。"""
    env = {"DISPLAY": display}
    if auth:
        env["XAUTHORITY"] = auth
    binary = resolve_exec("xdpyinfo")
    if binary is None:
        LOG.info("xdpyinfo 不可用，退化为 socket 存在性判断")
        return _socket_trusted(display)
    result = run(["xdpyinfo", "-display", display], timeout=timeout, env=env)
    return bool(result and result.returncode == 0)


def xauth_from_proc() -> Optional[str]:
    """从 Xorg 进程的 cmdline 取 -auth 路径，并校验可执行文件身份。

    比解析 `ps aux` 文本可靠：只接受 exe 指向 Xorg 的进程。
    """
    try:
        pids = [name for name in os.listdir("/proc") if name.isdigit()]
    except OSError:
        return None
    for pid in pids:
        try:
            with open("/proc/%s/cmdline" % pid, "rb") as handle:
                argv = handle.read().split(b"\0")
            exe = os.path.realpath(os.readlink("/proc/%s/exe" % pid))
        except (OSError, PermissionError):
            continue
        if not any(exe.startswith(hint) for hint in XORG_EXEC_HINTS):
            continue
        parts = [part.decode("utf-8", "replace") for part in argv if part]
        for index, token in enumerate(parts):
            if token == "-auth" and index + 1 < len(parts):
                candidate = parts[index + 1]
                if os.path.isfile(candidate):
                    return candidate
    return None


def _candidates() -> List[Tuple[str, Optional[str]]]:
    env_display = os.environ.get("DISPLAY")
    env_auth = os.environ.get("XAUTHORITY")
    proc_auth = xauth_from_proc()

    pairs: List[Tuple[str, Optional[str]]] = []
    if env_display and _socket_trusted(env_display):
        pairs.append((env_display, env_auth or proc_auth))
    for display in list_displays():
        if not _socket_trusted(display):
            continue
        if any(display == existing for existing, _ in pairs):
            continue
        pairs.append((display, proc_auth))
    return pairs


def ensure_display(timeout: float = 30.0, interval: float = 1.0) -> str:
    """等待并返回一个可用 display；超时抛 DisplayUnavailable。

    与 LightDM 的配合：钩子在 X 启动后执行，正常情况下第一次即可命中；
    若 X 尚未就绪（例如 Xorg 重启），这里会重试而不是直接退出。
    """
    deadline = time.time() + max(timeout, 1.0)
    attempt = 0
    last_error = "未知"
    while True:
        attempt += 1
        pairs = _candidates()
        if not pairs:
            last_error = "未发现可信的 X socket"
        for display, auth in pairs:
            if probe(display, auth):
                os.environ["DISPLAY"] = display
                if auth:
                    os.environ["XAUTHORITY"] = auth
                LOG.info("使用 DISPLAY=%s XAUTHORITY=%s（第 %d 次探测）",
                         display, "已设置" if auth else "未设置", attempt)
                return display
            last_error = "display %s 不可用" % display
        if time.time() >= deadline:
            raise DisplayUnavailable(last_error)
        time.sleep(interval)
