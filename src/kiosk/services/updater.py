"""在线更新：版本比较、更新信息校验、deb 元数据校验与安装。

安全边界：
    * 只接受形如 1.2.3 / v1.2.3 的纯数字版本，避免用字符串比较得出错误结论；
    * 更新地址必须满足 download.url_allowed（https 或本机回环 http）；
    * SHA-256 必填，下载由 download.download 强制校验；
    * 安装前用 dpkg-deb 校验包名、版本、架构，防止装错包；
    * 只有 root 才能执行 dpkg，失败时保留现有版本继续营业。
"""

from __future__ import annotations

import logging
import os
import re
import shlex
import shutil
import subprocess
from dataclasses import dataclass
from typing import Callable, Dict, Optional

from .download import url_allowed

LOG = logging.getLogger("kiosk.update")

PACKAGE_NAME = "kiosk-suite"
_DEB = "/usr/bin/dpkg-deb"
# 脚本里用裸命令名：systemd 单元的 PATH 固定包含 /usr/bin 与 /bin，
# 写死 /usr/bin 在未做 usrmerge 的系统上会找不到。
_DPKG = "dpkg"
_SYSTEMCTL = "systemctl"
SCRIPT_PATH = "/run/kiosk/upgrade.sh"
RESULT_FILE = "/run/kiosk/upgrade.result"
_VERSION_RE = re.compile(r"^[vV]?(\d+(?:\.\d+){0,3})$")
_SHA_RE = re.compile(r"^[0-9a-f]{64}$")

Runner = Callable[..., subprocess.CompletedProcess]


class UpdateError(Exception):
    """更新流程中的可预期失败（信息不合法、校验失败、安装失败）。"""


class UpdateProvider:
    """更新来源插槽基类。返回 {"version", "url"/"deb", "sha256", "size"}。"""

    def check_update(self) -> dict:
        raise NotImplementedError


class ApiUpdateProvider(UpdateProvider):
    """默认实现：从已配置的业务后端 / Kiosk Server 检查更新。"""

    def __init__(self, api) -> None:
        self._api = api

    def check_update(self) -> dict:
        result = self._api.call("update_info")
        if not result.ok:
            raise UpdateError(result.error or "更新信息获取失败")
        if not isinstance(result.data, dict):
            raise UpdateError("更新信息格式不正确")
        return result.data



@dataclass(frozen=True)
class UpdatePlan:
    version: str
    url: str
    sha256: str
    size: int


def parse_version(text: str) -> tuple:
    match = _VERSION_RE.match(str(text or "").strip())
    if not match:
        raise UpdateError("版本号格式不正确: %r" % text)
    return tuple(int(part) for part in match.group(1).split("."))


def is_newer(remote: str, local: str) -> bool:
    """remote 是否比 local 新；缺省的段按 0 处理（1.1 == 1.1.0）。"""
    left, right = parse_version(remote), parse_version(local)
    width = max(len(left), len(right))
    left = left + (0,) * (width - len(left))
    right = right + (0,) * (width - len(right))
    return left > right


def plan_from_info(data, allow_http: bool = False) -> UpdatePlan:
    """把后端返回的更新信息收敛成可信的更新计划；不合法直接抛 UpdateError。"""
    if not isinstance(data, dict):
        raise UpdateError("更新信息格式不正确")

    version = str(data.get("version", "")).strip()
    parse_version(version)                      # 只校验，异常向上抛出

    deb = data.get("deb") if isinstance(data.get("deb"), dict) else {}
    url = str(deb.get("url") or data.get("url") or "").strip()
    sha256 = str(deb.get("sha256") or data.get("sha256") or "").strip().lower()
    size_raw = deb.get("size") or data.get("size") or 0

    if not url_allowed(url, allow_http):
        raise UpdateError("更新包地址不被允许: %s" % (url or "<空>"))
    if not _SHA_RE.match(sha256):
        raise UpdateError("更新包缺少合法的 SHA-256")
    try:
        size = int(size_raw)
    except (TypeError, ValueError):
        size = 0
    if size < 0:
        raise UpdateError("更新包大小不合法")
    return UpdatePlan(version=version, url=url, sha256=sha256, size=size)


def deb_path(cache_dir: str, version: str) -> str:
    safe = re.sub(r"[^0-9A-Za-z._-]", "_", version)
    return os.path.join(cache_dir, "%s_%s.deb" % (PACKAGE_NAME, safe))


def _run(runner: Runner, args, timeout: float, env=None) -> subprocess.CompletedProcess:
    try:
        if env is None:
            return runner(args, capture_output=True, text=True, timeout=timeout)
        return runner(args, capture_output=True, text=True, timeout=timeout, env=env)
    except FileNotFoundError as exc:
        raise UpdateError("缺少系统命令 %s: %s" % (args[0], exc))
    except (OSError, subprocess.SubprocessError) as exc:
        raise UpdateError("执行 %s 失败: %s" % (args[0], exc))


def inspect_deb(path: str, runner: Runner = subprocess.run) -> Dict[str, str]:
    """读取 deb 的 Package / Version / Architecture。"""
    proc = _run(runner, [_DEB, "-f", path, "Package", "Version", "Architecture"], 20.0)
    if proc.returncode != 0:
        raise UpdateError("无法读取更新包元数据: %s" % (proc.stderr or "").strip()[:200])
    meta: Dict[str, str] = {}
    for line in (proc.stdout or "").splitlines():
        key, sep, value = line.partition(":")
        if sep:
            meta[key.strip().lower()] = value.strip()
    if not meta.get("package"):
        raise UpdateError("更新包元数据不完整")
    return meta


def _same_version(deb_version: str, expected: str) -> bool:
    """允许 dpkg 版本带修订号（1.1.0-1）与 epoch（0:1.1.0）。"""
    base = str(deb_version).strip()
    base = re.sub(r"^\d+:", "", base)
    base = base.split("-", 1)[0]
    try:
        return parse_version(base) == parse_version(expected)
    except UpdateError:
        return False


def current_arch(runner: Runner = subprocess.run) -> str:
    proc = _run(runner, [_DPKG, "--print-architecture"], 10.0)
    if proc.returncode != 0:
        return "amd64"
    return (proc.stdout or "").strip() or "amd64"


def verify_deb(path: str, expected_version: str,
               runner: Runner = subprocess.run) -> Dict[str, str]:
    """安装前校验：包名、版本、架构必须匹配。"""
    meta = inspect_deb(path, runner)
    if meta.get("package") != PACKAGE_NAME:
        raise UpdateError("更新包名称不匹配: %s" % meta.get("package"))
    if not _same_version(meta.get("version", ""), expected_version):
        raise UpdateError("更新包版本不匹配: %s（期望 %s）" % (
            meta.get("version"), expected_version))
    arch = meta.get("architecture", "")
    if arch not in ("all", current_arch(runner)):
        raise UpdateError("更新包架构不匹配: %s" % arch)
    return meta


def _find_systemd_run() -> str:
    """定位 systemd-run（PATH 优先，兼容未做 usrmerge 的系统）。"""
    found = shutil.which("systemd-run")
    if found:
        return found
    for candidate in ("/usr/bin/systemd-run", "/bin/systemd-run"):
        if os.path.exists(candidate):
            return candidate
    return ""


def _require_root(geteuid: Optional[Callable[[], int]] = None) -> None:
    """非 root 不允许发起安装（Windows 上没有 geteuid，直接放行以便本地测试）。"""
    probe = geteuid if geteuid is not None else getattr(os, "geteuid", None)
    if probe is not None and probe() != 0:
        raise UpdateError("安装更新需要 root 权限")


def upgrade_script(deb_path: str, version: str,
                   result_file: str = RESULT_FILE) -> str:
    """生成托管升级脚本。

    由 systemd 的一次性 unit 执行：客户端进程即使被旧包 prerm 杀掉也不影响
    升级继续；脚本末尾重启后端服务与 LightDM，让新版本自动接管界面。
    """
    return """#!/bin/sh
# kiosk-suite 托管升级（由 systemd-run 启动，与客户端进程无关）
set -u
RESULT=%(result)s
mkdir -p "$(dirname "$RESULT")" 2>/dev/null || true

write_state() {
    printf 'state=%%s\\nversion=%%s\\nrc=%%s\\n' "$1" %(version)s "${2:-0}" >"$RESULT" 2>/dev/null || true
}

write_state installing 0

DEBIAN_FRONTEND=noninteractive %(dpkg)s --force-confdef --force-confold -i %(deb)s
rc=$?
if [ "$rc" -ne 0 ]; then
    write_state failed "$rc"
    exit "$rc"
fi

# 同机部署时后端进程内存里仍是旧代码，必须重启才是新版本
%(systemctl)s try-restart kiosk-server >/dev/null 2>&1 || true

write_state done 0
# 重新拉起 X 会话，新版本 kiosk 由 display-setup-script 启动
%(systemctl)s restart lightdm >/dev/null 2>&1 || true
exit 0
""" % {
        "result": shlex.quote(result_file),
        "version": shlex.quote(version),
        "dpkg": _DPKG,
        "systemctl": _SYSTEMCTL,
        "deb": shlex.quote(deb_path),
    }


def install_via_systemd(path: str, version: str, runner: Runner = subprocess.run,
                        script_path: str = SCRIPT_PATH,
                        result_file: str = RESULT_FILE) -> str:
    """用 systemd-run 提交一次性升级任务，返回脚本路径。

    为什么不在当前进程里直接 dpkg：
        升级时旧包的 prerm 会杀掉所有 `python3 -m kiosk` 进程（包含发起升级
        的 client 自己）。如果安装动作依赖本进程存活，就会出现"包装上了，
        但没人重启界面、也没人写升级结果"的半成品状态。交给 systemd 托管后，
        客户端被杀也不影响升级收尾。
    """
    _require_root()
    if not os.path.isfile(path):
        raise UpdateError("更新包不存在: %s" % path)
    systemd_run = _find_systemd_run()
    if not systemd_run:
        raise UpdateError("系统没有 systemd-run，请手动安装: %s" % path)

    script = upgrade_script(path, version, result_file)
    try:
        parent = os.path.dirname(script_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        handle = os.open(script_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o700)
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(script)
    except OSError as exc:
        raise UpdateError("无法写入升级脚本: %s" % exc) from None

    proc = _run(runner, [
        systemd_run,
        "--unit=kiosk-update",
        "--description=kiosk-suite upgrade",
        "--collect",
        "--property=Type=oneshot",
        "--no-block",
        "/bin/sh", script_path,
    ], 20.0, env=dict(os.environ, DEBIAN_FRONTEND="noninteractive"))
    if proc.returncode != 0:
        detail = ((proc.stderr or "") + " " + (proc.stdout or "")).strip()
        raise UpdateError("提交升级任务失败（systemd-run 返回 %d）: %s"
                          % (proc.returncode, detail[:300]))
    LOG.warning("已提交托管升级任务: %s（%s）", version, path)
    return script_path


def read_upgrade_result(path: str = RESULT_FILE) -> dict:
    """读取上次托管升级的结果（新进程启动时用于提示）。"""
    try:
        with open(path, "r", encoding="utf-8") as stream:
            lines = stream.read().splitlines()
    except OSError:
        return {}
    data = {}
    for line in lines:
        key, sep, value = line.partition("=")
        if sep:
            data[key.strip()] = value.strip()
    return data


def clear_upgrade_result(path: str = RESULT_FILE) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass
