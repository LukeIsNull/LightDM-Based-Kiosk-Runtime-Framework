"""桌面图标的启动检查器（图形化 bootstrap）。

运维双击桌面图标后由 pkexec 以 root 启动本程序：
    1. 逐项执行启动前检查（配置、前端资源、完整性清单、显示、后端、启动器）；
    2. 检查结果以直观的列表展示，全部通过后才允许点击"启动 Kiosk"；
    3. 点击启动后拉起 /usr/bin/kiosk-run（缺失时回退 python -m kiosk），
       并沿用当前桌面的 DISPLAY / XAUTHORITY。

pkexec 会清理环境变量，因此 DISPLAY 需要从父进程 /proc/<ppid>/environ 恢复。
`--headless` 可在无图形环境下复用同一套检查逻辑。
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import threading
from dataclasses import dataclass
from typing import Dict, List, Optional

try:                                    # preflight 面向 Linux；在开发机上仍可导入
    import pwd
except ImportError:                     # pragma: no cover - Windows
    pwd = None                          # type: ignore[assignment]

from .. import __version__
from ..shared.config import (CONF_PATH, ClientConfig, ConfigError, load_client_config,
                             verify_assets, verify_manifest)
from ..shared.security import harden_environment

_CHECK_NAMES = ("配置文件", "前端资源", "完整性清单", "显示环境",
                "后端接口", "启动器", "运行实例")
_ENV_KEYS = ("DISPLAY", "XAUTHORITY", "XDG_RUNTIME_DIR", "WAYLAND_DISPLAY",
             "DBUS_SESSION_BUS_ADDRESS")


@dataclass
class Check:
    name: str
    ok: bool
    detail: str
    blocking: bool = True


def _is_root() -> bool:
    return (os.geteuid() if hasattr(os, "geteuid") else 0) == 0


# --------------------------------------------------------------------------- 环境恢复
def display_env() -> Dict[str, str]:
    """从自身环境与 pkexec 父进程恢复桌面会话变量。"""
    env: Dict[str, str] = {}
    for key in _ENV_KEYS:
        value = os.environ.get(key)
        if value:
            env[key] = value

    raw = b""
    try:
        with open("/proc/%d/environ" % os.getppid(), "rb") as handle:
            raw = handle.read(256 * 1024)
    except OSError:
        raw = b""
    for item in raw.split(b"\0"):
        if b"=" not in item:
            continue
        key, value = item.split(b"=", 1)
        name = key.decode("utf-8", "replace")
        if name in _ENV_KEYS:
            env.setdefault(name, value.decode("utf-8", "replace"))

    env.setdefault("DISPLAY", ":0")
    if "XAUTHORITY" not in env:
        uid = os.environ.get("PKEXEC_UID", "").strip()
        if pwd is not None and uid.isdigit():
            try:
                home = pwd.getpwuid(int(uid)).pw_dir
                candidate = os.path.join(home, ".Xauthority")
                if os.path.isfile(candidate):
                    env["XAUTHORITY"] = candidate
            except (KeyError, ValueError, OSError):
                pass
    elif not os.path.exists(env["XAUTHORITY"]):
        env.pop("XAUTHORITY", None)
    return env


def apply_display_env(env: Dict[str, str]) -> None:
    for key, value in env.items():
        os.environ[key] = value


# --------------------------------------------------------------------------- 检查项
def _check_config(cfg_path: str) -> Check:
    try:
        mode = os.stat(cfg_path).st_mode & 0o777
    except OSError as exc:
        return Check("配置文件", False, "无法读取 %s: %s" % (cfg_path, exc))
    if mode & 0o077:
        # 生产环境以 root 运行必须 0600；开发目录仅提示，不阻塞调试
        return Check("配置文件", not _is_root(),
                     "%s（模式=%o，含 PIN/令牌应设为 0600）" % (cfg_path, mode),
                     blocking=_is_root())
    return Check("配置文件", True, "%s（模式=%o）" % (cfg_path, mode))


def _check_assets(cfg: ClientConfig) -> Check:
    try:
        verify_assets(cfg)
    except ConfigError as exc:
        return Check("前端资源", False, str(exc))
    return Check("前端资源", True, ";".join(cfg.ui_dirs))


def _check_manifest(cfg: ClientConfig) -> Check:
    if not cfg.integrity_manifest:
        return Check("完整性清单", True, "未配置（跳过）")
    try:
        verify_manifest(os.path.realpath(cfg.ui_dir), cfg.integrity_manifest)
    except ConfigError as exc:
        return Check("完整性清单", False, str(exc))
    return Check("完整性清单", True, cfg.integrity_manifest)


def _check_display(timeout: float) -> Check:
    from ..xsession import DisplayUnavailable, ensure_display
    try:
        display = ensure_display(timeout=timeout, interval=0.5)
    except DisplayUnavailable as exc:
        return Check("显示环境", False, str(exc))
    except Exception as exc:                      # noqa: BLE001
        return Check("显示环境", False, "显示环境探测异常：%s" % exc)
    return Check("显示环境", True, "DISPLAY=%s" % display)


def _check_backend(cfg: ClientConfig) -> Check:
    try:
        from ..client.api_client import ApiClient
        client = ApiClient(cfg)
        result = client.health()
    except Exception as exc:                      # noqa: BLE001
        return Check("后端接口", False, "接口异常：%s" % exc, blocking=False)
    if not result.ok:
        # 后端不可达时界面仍可离线运行，因此只提示不阻塞
        return Check("后端接口", False, result.error or "后端不可达", blocking=False)
    return Check("后端接口", True, "在线（%s）" % client.mode)


def _check_launcher() -> Check:
    runner = "/usr/bin/kiosk-run"
    if os.path.isfile(runner) and os.access(runner, os.X_OK):
        return Check("启动器", True, runner)
    return Check("启动器", True, "未安装 kiosk-run，使用 python -m kiosk", blocking=False)


def _check_instance(cfg: ClientConfig) -> Check:
    ready = cfg.ready_file
    try:
        with open(ready, "r", encoding="utf-8") as handle:
            pid = int(handle.read().strip() or 0)
    except (OSError, ValueError):
        return Check("运行实例", True, "未检测到运行中的 kiosk")
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return Check("运行实例", True, "残留就绪标记（PID %d 已退出）" % pid, blocking=False)
    except PermissionError:
        return Check("运行实例", False, "已有 kiosk 正在运行（PID %d）" % pid)
    return Check("运行实例", False, "已有 kiosk 正在运行（PID %d）" % pid)


def collect_checks(cfg: ClientConfig, cfg_path: str, display_timeout: float = 3.0) -> List[Check]:
    return [
        _check_config(cfg_path),
        _check_assets(cfg),
        _check_manifest(cfg),
        _check_display(display_timeout),
        _check_backend(cfg),
        _check_launcher(),
        _check_instance(cfg),
    ]


def all_passed(checks: List[Check]) -> bool:
    return all(check.ok or not check.blocking for check in checks)


# --------------------------------------------------------------------------- 启动
def launch_command(cfg_path: str) -> List[str]:
    runner = "/usr/bin/kiosk-run"
    if os.path.isfile(runner) and os.access(runner, os.X_OK):
        return [runner, "--config", cfg_path]
    return [sys.executable, "-m", "kiosk", "--config", cfg_path]


def launch_kiosk(cfg_path: str, env: Dict[str, str]) -> Optional[str]:
    """拉起 kiosk；成功返回 None，失败返回错误信息。"""
    full_env = dict(os.environ)
    full_env.update(env)
    try:
        subprocess.Popen(launch_command(cfg_path), env=full_env,
                         start_new_session=True, close_fds=True)
    except OSError as exc:
        return "启动失败：%s" % exc
    return None


# --------------------------------------------------------------------------- 图形界面
class PreflightWindow:
    def __init__(self, cfg: ClientConfig, cfg_path: str, env: Dict[str, str]) -> None:
        import gi
        gi.require_version("Gtk", "3.0")
        from gi.repository import Gdk, Gtk
        self._Gtk = Gtk
        self._cfg = cfg
        self._cfg_path = cfg_path
        self._env = env
        self._checks: List[Check] = []
        self._busy = False

        self._window = Gtk.Window(title="kiosk-suite 启动检查")
        self._window.set_default_size(640, 560)
        self._window.set_position(Gtk.WindowPosition.CENTER)
        self._window.connect("destroy", Gtk.main_quit)

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        outer.set_border_width(22)
        self._window.add(outer)

        title = Gtk.Label()
        title.set_markup("<b>公众服务终端 · 启动检查</b>")
        title.set_xalign(0)
        outer.pack_start(title, False, False, 0)

        subtitle = Gtk.Label(label="逐项确认运行条件，全部通过后即可启动 kiosk 界面")
        subtitle.set_xalign(0)
        subtitle.get_style_context().add_class("dim-label")
        outer.pack_start(subtitle, False, False, 0)

        self._list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        outer.pack_start(self._list, True, True, 0)

        self._summary = Gtk.Label(label="正在检查…")
        self._summary.set_xalign(0)
        outer.pack_start(self._summary, False, False, 0)

        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        actions.set_halign(Gtk.Align.END)
        self._recheck = Gtk.Button(label="重新检查")
        self._recheck.connect("clicked", lambda _btn: self._start_checks())
        self._launch = Gtk.Button(label="启动 Kiosk")
        self._launch.get_style_context().add_class("suggested-action")
        self._launch.set_sensitive(False)
        self._launch.connect("clicked", lambda _btn: self._on_launch())
        quit_button = Gtk.Button(label="关闭")
        quit_button.connect("clicked", lambda _btn: self._window.destroy())
        actions.pack_start(quit_button, False, False, 0)
        actions.pack_start(self._recheck, False, False, 0)
        actions.pack_start(self._launch, False, False, 0)
        outer.pack_start(actions, False, False, 0)

        self._install_css(Gdk, Gtk)

    def _install_css(self, Gdk, Gtk) -> None:
        css = b"""
        .check-title { font-weight: 600; }
        .check-ok { color: #1a7f37; }
        .check-err { color: #c62828; }
        .check-warn { color: #b26a00; }
        .check-row { padding: 6px 2px; }
        """
        try:
            provider = Gtk.CssProvider()
            provider.load_from_data(css)
            screen = Gdk.Screen.get_default()
            if screen is not None:
                Gtk.StyleContext.add_provider_for_screen(
                    screen, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        except Exception:                          # noqa: BLE001
            pass

    # ---------- 界面刷新 ----------
    def _clear(self, box) -> None:
        for child in list(box.get_children()):
            box.remove(child)

    def _render(self, checks: List[Check]) -> None:
        Gtk = self._Gtk
        self._checks = checks
        self._clear(self._list)

        for check in checks:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            row.get_style_context().add_class("check-row")

            tag = Gtk.Label(label="通过" if check.ok else ("提示" if not check.blocking else "失败"))
            tag.set_size_request(44, -1)
            tag.set_xalign(0)
            tag.get_style_context().add_class(
                "check-ok" if check.ok else ("check-warn" if not check.blocking else "check-err"))
            row.pack_start(tag, False, False, 0)

            text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            name = Gtk.Label(label=check.name)
            name.set_xalign(0)
            name.get_style_context().add_class("check-title")
            detail = Gtk.Label(label=check.detail)
            detail.set_xalign(0)
            detail.set_line_wrap(True)
            detail.set_max_width_chars(64)
            detail.get_style_context().add_class("dim-label")
            text.pack_start(name, False, False, 0)
            text.pack_start(detail, False, False, 0)
            row.pack_start(text, True, True, 0)
            self._list.pack_start(row, False, False, 0)

        passed = all_passed(checks)
        failed = [c.name for c in checks if c.blocking and not c.ok]
        context = self._summary.get_style_context()
        context.remove_class("check-ok")
        context.remove_class("check-err")
        if passed:
            self._summary.set_text("检查通过，可以启动 kiosk 界面")
            self._summary.get_style_context().add_class("check-ok")
        else:
            self._summary.set_text("未通过：" + "、".join(failed))
            self._summary.get_style_context().add_class("check-err")
        self._launch.set_sensitive(passed and not self._busy)
        self._window.show_all()

    # ---------- 检查 ----------
    def _start_checks(self) -> None:
        if self._busy:
            return
        self._busy = True
        self._recheck.set_sensitive(False)
        self._launch.set_sensitive(False)
        self._summary.set_text("正在检查…")
        threading.Thread(target=self._work, name="kiosk-preflight", daemon=True).start()

    def _work(self) -> None:
        try:
            checks = collect_checks(self._cfg, self._cfg_path)
        except Exception as exc:                   # noqa: BLE001
            checks = [Check("启动检查", False, "检查过程异常：%s" % exc)]
        from gi.repository import GLib
        GLib.idle_add(self._done, checks)

    def _done(self, checks: List[Check]) -> bool:
        self._busy = False
        self._recheck.set_sensitive(True)
        self._render(checks)
        return False

    # ---------- 启动 ----------
    def _on_launch(self) -> None:
        if self._busy or not all_passed(self._checks):
            return
        error = launch_kiosk(self._cfg_path, self._env)
        if error:
            self._summary.set_text(error)
            return
        self._window.destroy()

    def run(self) -> int:
        self._window.show_all()
        self._start_checks()
        self._Gtk.main()
        return 0


# --------------------------------------------------------------------------- 入口
def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(prog="kiosk-preflight",
                                     description="kiosk-suite 图形化启动检查")
    parser.add_argument("--config", default=None, help="配置文件路径（默认 /etc/kiosk/config.ini）")
    parser.add_argument("--ui-dir", default=None, help="覆盖前端目录（调试用）")
    parser.add_argument("--headless", action="store_true", help="仅输出检查结果，不显示界面")
    parser.add_argument("--version", action="version", version="kiosk-suite %s" % __version__)
    args = parser.parse_args(argv)

    harden_environment()
    if args.ui_dir:
        # 与 Client 入口一致：命令行调试参数允许相对路径
        os.environ["KIOSK_UI_DIR"] = os.path.abspath(args.ui_dir)

    cfg_path = args.config or CONF_PATH
    try:
        cfg = load_client_config(cfg_path)
    except ConfigError as exc:
        print("配置错误: %s" % exc, file=sys.stderr)
        return 2

    env = display_env()
    apply_display_env(env)

    if args.headless:
        checks = collect_checks(cfg, cfg_path, display_timeout=2.0)
        for check in checks:
            status = "通过" if check.ok else ("提示" if not check.blocking else "失败")
            print("[%s] %-6s %s" % (status, check.name, check.detail))
        return 0 if all_passed(checks) else 1

    try:
        from ..xsession import DisplayUnavailable, ensure_display
        ensure_display(timeout=6.0, interval=0.5)
    except DisplayUnavailable as exc:
        print("显示环境不可用: %s" % exc, file=sys.stderr)
        return 3

    try:
        return PreflightWindow(cfg, cfg_path, env).run()
    except Exception as exc:                       # noqa: BLE001
        print("图形界面不可用: %s" % exc, file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
