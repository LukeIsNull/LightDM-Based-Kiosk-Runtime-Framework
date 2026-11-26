"""屏保媒体缓存：后端下发播放列表 → 本地校验/下载 → file:// 播放。

页面本身不直接访问外网：所有媒体先落到 root 私有的缓存目录，再由前端用
`file:///var/cache/kiosk/screensaver/...` 播放。这样即使网络中断或后端被攻破，
也不会让 WebView 加载任意远程资源。

目录约定：
    <cache>/<sha256>.<ext>   已验证的媒体文件（权限 0600）
    <cache>/.manifest.json   最近一次成功同步的播放列表（权限 0600）
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
import urllib.parse
from typing import Dict, List, Optional

from .download import DownloadError, download, url_allowed

LOG = logging.getLogger("kiosk.screensaver")

MANIFEST_NAME = ".manifest.json"
_IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
_VIDEO_EXT = {".mp4", ".webm", ".ogv", ".m4v"}
_SHA_RE = re.compile(r"^[0-9a-f]{64}$")
_MANAGED_RE = re.compile(r"^[0-9a-f]{64}\.[a-z0-9]{2,5}$")


class ScreensaverError(Exception):
    """播放列表不合法或缓存写入失败。"""


class ScreensaverProvider:
    """屏保内容来源插槽基类。业务方可通过扩展替换默认实现。"""

    def fetch_playlist(self) -> dict:
        """返回后端原始播放列表 payload（形如 {"items": [...]}），不合法时抛异常。"""
        raise NotImplementedError


class ApiScreensaverProvider(ScreensaverProvider):
    """默认实现：从已配置的业务后端 / Kiosk Server 获取播放列表。"""

    def __init__(self, api) -> None:
        self._api = api

    def fetch_playlist(self) -> dict:
        result = self._api.call("screensaver_playlist")
        if not result.ok:
            raise ScreensaverError(result.error or "屏保列表获取失败")
        return result.data if isinstance(result.data, dict) else {"items": []}



def file_uri(path: str) -> str:
    return "file://" + urllib.parse.quote(os.path.abspath(path), safe="/")


def _suffix(url: str) -> str:
    return os.path.splitext(urllib.parse.urlsplit(url).path)[1].lower()


def normalize_items(payload, *, max_items: int, allow_http: bool) -> List[dict]:
    """把后端 payload 收敛为可信条目；任何不合规的条目直接丢弃。"""
    if not isinstance(payload, dict):
        return []
    raw = payload.get("items")
    if not isinstance(raw, list):
        return []

    result: List[dict] = []
    seen = set()
    for entry in raw:
        if len(result) >= max_items:
            break
        if not isinstance(entry, dict):
            continue
        kind = str(entry.get("type", "")).strip().lower()
        if kind not in ("image", "video"):
            continue
        url = str(entry.get("url", "")).strip()
        sha256 = str(entry.get("sha256", "")).strip().lower()
        suffix = _suffix(url)
        allowed = _IMAGE_EXT if kind == "image" else _VIDEO_EXT
        if suffix not in allowed:
            LOG.info("屏保条目扩展名不受支持，已忽略: %s", url)
            continue
        if not url_allowed(url, allow_http):
            LOG.info("屏保地址不被允许，已忽略: %s", url)
            continue
        if not _SHA_RE.match(sha256) or sha256 in seen:
            continue
        seen.add(sha256)
        caption = " ".join(str(entry.get("caption", "")).split())[:64]
        result.append({"type": kind, "url": url, "sha256": sha256,
                       "suffix": suffix, "caption": caption})
    return result


class ScreensaverCache:
    def __init__(self, cfg) -> None:
        self._dir = cfg.screensaver_cache_dir
        self._max_items = cfg.screensaver_max_items
        self._max_bytes = max(cfg.screensaver_max_mb, 1) * 1024 * 1024
        self._allow_http = cfg.update_allow_http

    # ---------- 目录 ----------
    @property
    def directory(self) -> str:
        return self._dir

    def _manifest_path(self) -> str:
        return os.path.join(self._dir, MANIFEST_NAME)

    def _ensure_dir(self) -> None:
        try:
            os.makedirs(self._dir, mode=0o700, exist_ok=True)
        except OSError as exc:
            raise ScreensaverError("无法创建屏保缓存目录 %s: %s" % (self._dir, exc))

    def _managed_files(self) -> Dict[str, int]:
        """目录内由本模块管理的媒体文件（名称即内容哈希）。"""
        try:
            names = os.listdir(self._dir)
        except OSError:
            return {}
        files = {}
        for name in names:
            if not _MANAGED_RE.match(name):
                continue
            path = os.path.join(self._dir, name)
            try:
                if os.path.isfile(path) and not os.path.islink(path):
                    files[name] = os.path.getsize(path)
            except OSError:
                continue
        return files

    # ---------- 清单 ----------
    def load(self) -> List[dict]:
        """读取上次成功的播放列表（离线可用）；文件缺失的条目不返回。"""
        try:
            with open(self._manifest_path(), "r", encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            return []
        items = data.get("items") if isinstance(data, dict) else None
        if not isinstance(items, list):
            return []
        result = []
        for entry in items:
            if len(result) >= self._max_items or not isinstance(entry, dict):
                break
            kind = str(entry.get("type", "")).strip().lower()
            name = str(entry.get("file", "")).strip()
            if kind not in ("image", "video") or not _MANAGED_RE.match(name):
                continue
            path = os.path.join(self._dir, name)
            # 与 _managed_files 保持一致：符号链接一律不播放
            if os.path.islink(path) or not os.path.isfile(path):
                continue
            result.append({"type": kind, "src": file_uri(path),
                           "caption": str(entry.get("caption", ""))[:64]})
        return result

    def _save_manifest(self, entries: List[dict]) -> None:
        payload = {"version": 1, "updated": time.strftime("%Y-%m-%d %H:%M:%S"),
                   "items": entries}
        target = self._manifest_path()
        tmp = target + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2)
            os.chmod(tmp, 0o600)
            os.replace(tmp, target)
        except OSError as exc:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise ScreensaverError("无法写入屏保清单: %s" % exc)

    # ---------- 同步 ----------
    def sync(self, payload, progress=None) -> List[dict]:
        """校验并下载播放列表，返回可直接播放的本地条目。"""
        # 格式错误不能当成"空列表"处理，否则一次异常响应就会清空本地素材
        if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
            raise ScreensaverError("播放列表格式不正确")
        items = normalize_items(payload, max_items=self._max_items,
                                allow_http=self._allow_http)
        if not items:
            # 后端下发空列表：清掉旧媒体，前端回退到内置品牌屏保。
            self._ensure_dir()
            self._cleanup(set())
            self._save_manifest([])
            return []

        self._ensure_dir()
        managed = self._managed_files()
        # 目录里可能还留着上一轮的旧素材，它们稍后会被 cleanup 删除；
        # 若把它们的体积算进预算，新列表就会被误判为"缓存已满"而下载失败。
        keep = {item["sha256"] + item["suffix"] for item in items}
        used = sum(size for name, size in managed.items() if name in keep)
        entries: List[dict] = []
        for item in items:
            name = item["sha256"] + item["suffix"]
            path = os.path.join(self._dir, name)
            if not os.path.isfile(path):
                remaining = self._max_bytes - used
                if remaining <= 0:
                    LOG.warning("屏保缓存已达上限，跳过 %s", item["url"])
                    continue
                try:
                    download(item["url"], path, sha256=item["sha256"],
                             max_bytes=remaining, allow_http=self._allow_http,
                             progress=progress)
                except DownloadError as exc:
                    LOG.warning("屏保媒体下载失败 %s: %s", item["url"], exc)
                    continue
                try:
                    used += os.path.getsize(path)
                except OSError:
                    pass
            entries.append({"type": item["type"], "file": name,
                            "sha256": item["sha256"], "caption": item["caption"]})

        if not entries:
            LOG.warning("屏保媒体全部不可用，回退内置屏保")
            return []

        self._save_manifest(entries)
        self._cleanup(keep)
        return [{"type": entry["type"],
                 "src": file_uri(os.path.join(self._dir, entry["file"])),
                 "caption": entry["caption"]} for entry in entries]

    def _cleanup(self, keep: set) -> None:
        """删除不再被引用的托管文件；只碰符合命名规则的普通文件。"""
        for name in self._managed_files():
            if name in keep:
                continue
            try:
                os.unlink(os.path.join(self._dir, name))
            except OSError:
                pass
