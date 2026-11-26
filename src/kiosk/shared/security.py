"""进程与命令执行的安全基线。

规则：
    1. 固定 PATH，绝不继承调用者环境；
    2. 所有外部命令走绝对路径 / SAFE_PATH 解析，并校验属主与权限；
    3. 丢弃可被劫持的环境变量（LD_PRELOAD / PYTHONPATH / WEBKIT_INSPECTOR_SERVER 等）；
    4. 统一子进程封装，强制超时，禁止 shell=True。
"""

from __future__ import annotations

import logging
import os
import shutil
import stat
import subprocess
from typing import Iterable, Optional, Sequence

SAFE_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

_DROP_ENV = (
    "LD_PRELOAD",
    "LD_LIBRARY_PATH",
    "LD_AUDIT",
    "PYTHONPATH",
    "PYTHONHOME",
    "PYTHONSTARTUP",
    "WEBKIT_INSPECTOR_SERVER",
    "GTK_MODULES",
    "GTK3_MODULES",
)

LOG = logging.getLogger("kiosk.security")


def harden_environment(keep: Optional[Iterable[str]] = None) -> None:
    """收敛环境变量。必须在启动早期调用一次（仅 POSIX 生效）。"""
    if os.name != "posix":
        return
    os.environ["PATH"] = SAFE_PATH
    for name in _DROP_ENV:
        if keep and name in keep:
            continue
        os.environ.pop(name, None)


def _trusted(path: str) -> bool:
    """可执行文件必须属主为 root 或当前用户，且不允许组/其他用户写。"""
    try:
        st = os.stat(path)
    except OSError:
        return False
    if not stat.S_ISREG(st.st_mode):
        return False
    if st.st_uid not in (0, os.geteuid()):
        LOG.warning("拒绝不可信属主的可执行文件: %s (uid=%d)", path, st.st_uid)
        return False
    if st.st_mode & 0o022:
        LOG.warning("拒绝可被非属主写入的可执行文件: %s (mode=%o)", path, st.st_mode & 0o777)
        return False
    if not os.access(path, os.X_OK):
        return False
    return True


def resolve_exec(name: str, verify: bool = True) -> Optional[str]:
    """把命令名解析成受信任的绝对路径；解析失败返回 None（调用方必须处理）。"""
    if os.path.isabs(name):
        candidate = name
    else:
        candidate = shutil.which(name, path=SAFE_PATH)
    if not candidate:
        return None
    if verify and not _trusted(candidate):
        return None
    return candidate


def run(argv: Sequence[str], timeout: float = 3.0, env: Optional[dict] = None,
        cwd: Optional[str] = None) -> Optional[subprocess.CompletedProcess]:
    """执行受信任命令；超时、缺失、权限问题一律返回 None，不抛异常。"""
    if not argv:
        return None
    resolved = resolve_exec(argv[0])
    if resolved is None:
        LOG.info("命令不可用: %s", argv[0])
        return None
    full_env = dict(os.environ)
    if env:
        full_env.update(env)
    try:
        return subprocess.run(
            [resolved] + list(argv[1:]),
            capture_output=True,
            text=True,
            timeout=timeout,
            env=full_env,
            cwd=cwd,
            check=False,
        )
    except subprocess.TimeoutExpired:
        LOG.warning("命令超时(%ss): %s", timeout, argv[0])
        return None
    except OSError as exc:
        LOG.warning("命令执行失败 %s: %s", argv[0], exc)
        return None


def spawn(argv: Sequence[str], env: Optional[dict] = None) -> Optional[subprocess.Popen]:
    """拉起长驻子进程（如 onboard），同样要求受信任的绝对路径。"""
    resolved = resolve_exec(argv[0]) if argv else None
    if resolved is None:
        LOG.warning("无法启动进程: %s", argv[0] if argv else "<empty>")
        return None
    full_env = dict(os.environ)
    if env:
        full_env.update(env)
    try:
        return subprocess.Popen(
            [resolved] + list(argv[1:]),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=full_env,
        )
    except OSError as exc:
        LOG.warning("进程启动失败 %s: %s", argv[0], exc)
        return None
