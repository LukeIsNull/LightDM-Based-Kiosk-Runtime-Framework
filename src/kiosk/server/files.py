"""文件 / 资源下发。

仓库目录由 `[server] file_repo` 指定，对外统一走 `/api/v1/files/<相对路径>`。
所有路径解析都按 realpath 做目录边界校验，拒绝目录穿越与符号链接逃逸。

屏保素材约定：

    <file_repo>/screensaver/manifest.json
    <file_repo>/screensaver/*.mp4|png|...

manifest.json 示例：

    {"items": [{"file": "welcome.mp4", "type": "video", "caption": "欢迎使用"}]}
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from typing import Dict, List, Optional, Tuple
from urllib.parse import quote

LOG = logging.getLogger("kiosk.server.files")

_IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
_VIDEO_EXT = {".mp4", ".webm", ".ogv", ".m4v"}
_MANAGED_EXT = _IMAGE_EXT | _VIDEO_EXT


class FileRepository:
    def __init__(self, root: str) -> None:
        self._root = os.path.realpath(root)
        os.makedirs(self._root, mode=0o755, exist_ok=True)
        self._digest_cache: Dict[Tuple[str, int, int], str] = {}

    @property
    def root(self) -> str:
        return self._root

    def resolve(self, relative: str) -> Optional[str]:
        """把相对路径解析成仓库内的真实文件路径；越界返回 None。"""
        text = (relative or "").lstrip("/")
        if not text:
            return None
        path = os.path.realpath(os.path.join(self._root, text))
        if path != self._root and not path.startswith(self._root + os.sep):
            LOG.warning("拦截越界文件请求: %s", text[:160])
            return None
        if not os.path.isfile(path) or os.path.islink(path):
            return None
        return path

    # ---------- 屏保 ----------
    def screensaver_playlist(self, base_url: str = "") -> dict:
        manifest = os.path.join(self._root, "screensaver", "manifest.json")
        try:
            with open(manifest, "r", encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            return {"items": []}

        raw_items = data.get("items") if isinstance(data, dict) else None
        if not isinstance(raw_items, list):
            return {"items": []}

        items: List[dict] = []
        for entry in raw_items:
            if not isinstance(entry, dict):
                continue
            name = os.path.basename(str(entry.get("file", "")))
            if not name:
                continue
            suffix = os.path.splitext(name)[1].lower()
            if suffix not in _MANAGED_EXT:
                continue
            kind = "video" if suffix in _VIDEO_EXT else "image"
            path = self.resolve("screensaver/%s" % name)
            if path is None:
                LOG.info("屏保文件不存在，已忽略: %s", name)
                continue
            declared = str(entry.get("sha256", "")).strip().lower()
            sha256 = declared if len(declared) == 64 else self._sha256(path)
            if len(sha256) != 64:
                continue
            caption = " ".join(str(entry.get("caption", "")).split())[:64]
            url = "%s/api/v1/files/screensaver/%s" % (
                base_url.rstrip("/"), quote(name))
            items.append({"type": kind, "url": url, "sha256": sha256,
                          "caption": caption})
        return {"items": items}

    # ---------- 内部 ----------
    def _sha256(self, path: str) -> str:
        try:
            st = os.stat(path)
        except OSError:
            return ""
        key = (path, st.st_size, int(st.st_mtime))
        cached = self._digest_cache.get(key)
        if cached:
            return cached
        digest = hashlib.sha256()
        try:
            with open(path, "rb") as handle:
                for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                    digest.update(chunk)
        except OSError as exc:
            LOG.warning("计算文件摘要失败 %s: %s", path, exc)
            return ""
        value = digest.hexdigest()
        self._digest_cache[key] = value
        return value


def content_type(path: str) -> str:
    import mimetypes
    guessed, _ = mimetypes.guess_type(path)
    return guessed or "application/octet-stream"
