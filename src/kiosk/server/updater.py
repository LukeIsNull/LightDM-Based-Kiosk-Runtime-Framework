"""更新包仓库：扫描 deb、解析版本、计算摘要、安全取包。

仓库目录约定：

    <update_repo>/kiosk-suite_1.2.3_amd64.deb

文件名中的三段版本号是唯一可信来源；管理面板与 Client 都读取 latest()。
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

LOG = logging.getLogger("kiosk.server.updater")

_VERSION_RE = re.compile(r"(\d+\.\d+\.\d+(?:[-+~][0-9A-Za-z.\-]+)?)")
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-+~]{0,127}\.deb$")


def version_key(text: str) -> Tuple[int, ...]:
    """用于比较的数值元组；非数字后缀忽略（1.2.3-rc1 与 1.2.3 视为同版本）。"""
    parts: List[int] = []
    for chunk in str(text or "").split("."):
        digits = re.match(r"(\d+)", chunk)
        parts.append(int(digits.group(1)) if digits else 0)
    return tuple(parts)


@dataclass
class UpdatePackage:
    filename: str
    version: str
    path: str
    size: int
    sha256: str

    def to_dict(self, base_url: str = "") -> dict:
        return {
            "version": self.version,
            "filename": self.filename,
            "size": self.size,
            "sha256": self.sha256,
            "url": ("%s/api/v1/update/package/%s" % (base_url.rstrip("/"), self.filename)
                    if base_url else "/api/v1/update/package/%s" % self.filename),
        }


class UpdateRepository:
    def __init__(self, directory: str) -> None:
        self._dir = directory
        os.makedirs(self._dir, mode=0o755, exist_ok=True)
        self._digest_cache: Dict[Tuple[str, int, int], str] = {}

    @property
    def directory(self) -> str:
        return self._dir

    def packages(self) -> List[UpdatePackage]:
        try:
            names = os.listdir(self._dir)
        except OSError:
            return []
        result: List[UpdatePackage] = []
        for name in names:
            if not _NAME_RE.match(name):
                continue
            path = os.path.join(self._dir, name)
            if os.path.islink(path) or not os.path.isfile(path):
                continue
            match = _VERSION_RE.search(name)
            if not match:
                continue
            try:
                size = os.path.getsize(path)
            except OSError:
                continue
            result.append(UpdatePackage(name, match.group(1), path, size,
                                        self._sha256(path, size)))
        return result

    def latest(self, base_url: str = "") -> Optional[dict]:
        packages = self.packages()
        if not packages:
            return None
        best = max(packages, key=lambda item: version_key(item.version))
        return best.to_dict(base_url)

    def resolve(self, filename: str) -> Optional[str]:
        """校验文件名并返回仓库内真实路径，拒绝任何目录穿越。"""
        name = os.path.basename(filename or "")
        if not _NAME_RE.match(name):
            return None
        path = os.path.realpath(os.path.join(self._dir, name))
        root = os.path.realpath(self._dir)
        if path != root and not path.startswith(root + os.sep):
            return None
        if not os.path.isfile(path) or os.path.islink(path):
            return None
        return path

    def _sha256(self, path: str, size: int) -> str:
        try:
            st = os.stat(path)
        except OSError:
            return ""
        key = (path, size, int(st.st_mtime))
        cached = self._digest_cache.get(key)
        if cached:
            return cached
        digest = hashlib.sha256()
        try:
            with open(path, "rb") as handle:
                for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                    digest.update(chunk)
        except OSError as exc:
            LOG.warning("计算更新包摘要失败 %s: %s", path, exc)
            return ""
        value = digest.hexdigest()
        self._digest_cache[key] = value
        return value
