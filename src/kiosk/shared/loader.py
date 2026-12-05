"""扩展自动发现。

扩展目录约定（与 docs/DEVELOPMENT.md 一致）：

    <extensions_dir>/client/*.py    Client 侧扩展（命令、端点、外设、Probe...）
    <extensions_dir>/server/*.py    Server 侧扩展（业务服务、数据库、面板页面）

安全约束：
    * 扩展在宿主进程内运行，只允许管理员放置；
    * 目录属主必须是 root 或当前用户，且不允许组/其他用户写入；
    * 单个扩展导入失败只记录日志，不影响框架启动。
"""

from __future__ import annotations

import importlib.util
import logging
import os
import stat
import sys
from types import ModuleType
from typing import List

LOG = logging.getLogger("kiosk.loader")

_VALID_SIDES = ("client", "server")
# Windows 的 st_mode/st_uid 不反映真实 ACL，权限校验只在 POSIX 上生效
_POSIX = os.name == "posix"


def _dir_trusted(path: str) -> bool:
    try:
        st = os.stat(path)
    except OSError:
        return False
    if not stat.S_ISDIR(st.st_mode):
        LOG.warning("扩展路径不是目录: %s", path)
        return False
    if not _POSIX:
        return True
    euid = os.geteuid() if hasattr(os, "geteuid") else 0
    if st.st_uid not in (0, euid):
        LOG.error("拒绝不可信属主的扩展目录: %s (uid=%d)", path, st.st_uid)
        return False
    if st.st_mode & 0o022:
        LOG.error("拒绝可被非属主写入的扩展目录: %s (mode=%o)", path, st.st_mode & 0o777)
        return False
    return True


def discover_modules(extensions_dir: str, side: str) -> List[ModuleType]:
    """扫描 `<extensions_dir>/<side>/*.py` 并导入。目录不存在时返回空列表。"""
    if side not in _VALID_SIDES:
        raise ValueError("未知扩展侧: %s" % side)
    if not extensions_dir:
        return []

    root = os.path.realpath(extensions_dir)
    side_dir = os.path.join(root, side)
    if not os.path.isdir(side_dir):
        # 兼容把 client/server 目录直接作为 extensions_dir 传入的场景
        if os.path.basename(root) == side and os.path.isdir(root):
            side_dir = root
        else:
            LOG.info("扩展目录不存在（跳过）: %s", side_dir)
            return []

    if not _dir_trusted(side_dir):
        return []

    modules: List[ModuleType] = []
    for name in sorted(os.listdir(side_dir)):
        if not name.endswith(".py") or name.startswith("_"):
            continue
        path = os.path.join(side_dir, name)
        if not os.path.isfile(path):
            continue
        module = _import_file(path, side)
        if module is not None:
            modules.append(module)
    LOG.info("已加载 %d 个 %s 侧扩展（%s）", len(modules), side, side_dir)
    return modules


def _import_file(path: str, side: str) -> ModuleType:
    stem = os.path.splitext(os.path.basename(path))[0]
    module_name = "kiosk_ext_%s_%s" % (side, stem)
    existing = sys.modules.get(module_name)
    if existing is not None:
        return existing
    try:
        spec = importlib.util.spec_from_file_location(module_name, path)
        if spec is None or spec.loader is None:
            LOG.warning("无法构建扩展模块: %s", path)
            return None
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        spec.loader.exec_module(module)
        LOG.info("扩展已导入: %s", path)
        return module
    except Exception:                              # noqa: BLE001
        LOG.exception("扩展导入失败: %s", path)
        sys.modules.pop(module_name, None)
        return None
