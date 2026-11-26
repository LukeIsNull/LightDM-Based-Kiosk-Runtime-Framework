"""受控下载：只允许 https 或本机回环 http，限制大小并强制 SHA-256 校验。

调用方（更新器 / 屏保缓存）只关心"给我一个可信的本地文件"，所有安全策略
集中在这里：
    * 初始 URL 与每一次重定向都必须满足协议/主机策略；
    * 禁用系统代理，避免流量被环境变量劫持；
    * 边下边算 SHA-256，同时限制总字节数，超限立即中止；
    * 先写同目录临时文件，校验通过后 os.replace 原子落盘，权限 0600。
"""

from __future__ import annotations

import hashlib
import ipaddress
import logging
import os
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable, Optional

LOG = logging.getLogger("kiosk.download")

_CHUNK = 64 * 1024
_MAX_REDIRECTS = 5

Progress = Optional[Callable[[int, int], None]]


class DownloadError(Exception):
    """下载失败：策略拒绝、网络异常、超限或校验不符。"""


def _is_loopback(host: str) -> bool:
    if not host:
        return False
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host.strip().lower() == "localhost"


def url_allowed(url: str, allow_http: bool = False) -> bool:
    """https 一律允许；http 只允许本机回环，除非显式开启 allow_http。"""
    try:
        parsed = urllib.parse.urlsplit(str(url or "").strip())
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    if not parsed.hostname:
        return False
    if parsed.username or parsed.password:
        return False                      # 不允许在 URL 里夹带凭据
    if parsed.scheme == "http" and not (allow_http or _is_loopback(parsed.hostname)):
        return False
    return True


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    max_redirections = _MAX_REDIRECTS

    def __init__(self, allow_http: bool) -> None:
        super().__init__()
        self._allow_http = allow_http

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: N802
        if not url_allowed(newurl, self._allow_http):
            raise DownloadError("重定向到不允许的地址: %s" % newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _opener(allow_http: bool):
    # 显式清空代理：不信任 HTTP(S)_PROXY 等环境变量
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}), _SafeRedirect(allow_http))


def download(url: str, dest_path: str, *, sha256: str, max_bytes: int,
             allow_http: bool = False, timeout: float = 20.0,
             progress: Progress = None) -> str:
    """下载到 dest_path 并返回实际 SHA-256；任何不满足策略都抛 DownloadError。"""
    if not url_allowed(url, allow_http):
        raise DownloadError("下载地址不被允许: %s" % url)
    expected = str(sha256 or "").strip().lower()
    if len(expected) != 64 or any(ch not in "0123456789abcdef" for ch in expected):
        raise DownloadError("SHA-256 格式不正确")
    if max_bytes <= 0:
        raise DownloadError("下载大小上限无效")

    directory = os.path.dirname(dest_path) or "."
    try:
        os.makedirs(directory, mode=0o700, exist_ok=True)
    except OSError as exc:
        raise DownloadError("无法创建缓存目录 %s: %s" % (directory, exc))

    request = urllib.request.Request(url, headers={
        "User-Agent": "kiosk-suite/1.0",
        "Accept": "*/*",
        "Cache-Control": "no-cache",
    })

    handle, tmp_path = tempfile.mkstemp(prefix=".dl-", dir=directory)
    digest = hashlib.sha256()
    total = 0
    try:
        with os.fdopen(handle, "wb") as sink:
            try:
                with _opener(allow_http).open(request, timeout=timeout) as response:
                    final_url = response.geturl()
                    if not url_allowed(final_url, allow_http):
                        raise DownloadError("响应地址不被允许: %s" % final_url)
                    declared = response.headers.get("Content-Length")
                    if declared:
                        try:
                            declared_int = int(declared)
                        except ValueError:
                            declared_int = 0
                        if declared_int > max_bytes:
                            raise DownloadError("文件大小 %d 超过上限 %d" % (
                                declared_int, max_bytes))
                    while True:
                        chunk = response.read(_CHUNK)
                        if not chunk:
                            break
                        total += len(chunk)
                        if total > max_bytes:
                            raise DownloadError("文件超过大小上限 %d 字节" % max_bytes)
                        digest.update(chunk)
                        sink.write(chunk)
                        if progress:
                            progress(total, declared_int if declared else 0)
            except DownloadError:
                raise
            except urllib.error.HTTPError as exc:
                raise DownloadError("下载失败：HTTP %s" % exc.code)
            except urllib.error.URLError as exc:
                raise DownloadError("下载失败：网络不可达（%s）" % getattr(exc, "reason", exc))
            except (TimeoutError, OSError, ValueError) as exc:
                raise DownloadError("下载失败：%s" % exc)
            sink.flush()
            os.fsync(sink.fileno())

        actual = digest.hexdigest()
        if actual != expected:
            raise DownloadError("SHA-256 校验失败（期望 %s，实际 %s）" % (expected, actual))
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, dest_path)
        tmp_path = ""
        LOG.info("下载完成 %s → %s (%d 字节)", url, dest_path, total)
        return actual
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
