"""配置加载：Client（显示终端）与 Server（后端服务）共用同一解析实现。

设计原则：
    * 所有键都有安全默认值，旧配置文件缺键不会导致启动失败；
    * 未知键一律忽略，避免业务方升级框架时被旧配置卡住；
    * 前端目录不再是硬编码白名单，而是由 `ui_dir` 显式声明（分号分隔多个），
      但仍校验绝对路径、目录属主与权限，保持 fail-closed。
"""

from __future__ import annotations

import configparser
import hashlib
import os
import re
import stat
from dataclasses import dataclass, replace
from typing import Dict, List, Optional, Tuple

CONF_PATH = "/etc/kiosk/config.ini"
UI_ASSETS = ("index.html", "style.css", "app.js")

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07")
_PIN_RE = re.compile(r"^\d{4,12}$")
_CLIENT_ID_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,64}$")
_ENDPOINT_METHODS = {"GET", "POST", "PUT", "DELETE", "PATCH"}


class ConfigError(Exception):
    """配置或资源校验失败。启动早期抛出，由上层决定退出码。"""


# --------------------------------------------------------------------------- 基础转换
def _bool(value: str, default: bool = False) -> bool:
    if value is None:
        return default
    text = str(value).strip().lower()
    if text in _TRUE:
        return True
    if text in _FALSE:
        return False
    return default


def _clamp_int(value, low: int, high: int, default: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(number, high))


def _sanitize_dir(value, default: str) -> str:
    """目录只接受绝对路径；相对路径回退默认值，避免被当前工作目录劫持。"""
    text = str(value or "").strip()
    return os.path.normpath(text) if text and os.path.isabs(text) else default


def _split_dirs(value) -> Tuple[str, ...]:
    """把 `a;/b` 形式的多目录配置解析成绝对路径元组，非法项直接丢弃。"""
    result: List[str] = []
    for part in str(value or "").split(";"):
        text = part.strip()
        if not text or not os.path.isabs(text):
            continue
        norm = os.path.normpath(text)
        if norm not in result:
            result.append(norm)
    return tuple(result)


def _sanitize_pin(value: str) -> str:
    """退出 PIN 只接受 4-12 位数字；非法值按未配置处理，绝不放宽为免校验退出。"""
    pin = str(value or "").strip()
    return pin if _PIN_RE.match(pin) else ""


def sanitize_client_id(value: str) -> str:
    """终端标识只允许字母、数字、下划线、点与连字符，避免用于路径或日志拼接时越界。"""
    text = str(value or "").strip()
    return text if _CLIENT_ID_RE.match(text) else ""


def sanitize_for_display(text: str, limit: int = 48) -> str:
    """把外设/后端返回的字符串压成单行纯文本，交给前端 textContent 使用。"""
    if text is None:
        return ""
    raw = str(text)
    raw = _ANSI_RE.sub("", raw)             # 去掉终端控制序列（\x1b[31m 之类）
    cleaned = "".join(ch if 32 <= ord(ch) < 127 or ord(ch) > 159 else " " for ch in raw)
    cleaned = " ".join(cleaned.split())
    return cleaned[:limit]


def _parse_endpoint(value: str) -> Optional[Tuple[str, str]]:
    """`GET /api/v1/orders/{code}` → ("GET", "/api/v1/orders/{code}")。"""
    parts = str(value or "").strip().split(None, 1)
    if len(parts) != 2:
        return None
    method, path = parts[0].upper(), parts[1].strip()
    if method not in _ENDPOINT_METHODS or not path.startswith("/"):
        return None
    return method, path


# --------------------------------------------------------------------------- Client 配置
@dataclass(frozen=True)
class ClientConfig:
    """Kiosk Client（显示终端）运行期配置。"""

    # ---------- 前端资源 ----------
    ui_dirs: Tuple[str, ...] = ("/usr/share/kiosk-ui",)
    html_name: str = "index.html"
    poll_interval: float = 2.0

    # ---------- 运行行为 ----------
    allow_escape_exit: bool = False
    exit_pin: str = ""
    service_display_name: str = "公众服务终端"

    # ---------- 屏幕键盘 ----------
    keyboard_mode: str = "page"
    onboard_path: str = "/usr/bin/onboard"
    onboard_height: int = 300
    onboard_layout: str = "Compact"

    # ---------- 业务后端 ----------
    backend_mode: str = "demo"          # demo | http
    backend_url: str = "http://127.0.0.1:18080"
    backend_token: str = ""
    backend_timeout: float = 4.0
    backend_retries: int = 1
    endpoints: Tuple[Tuple[str, str, str], ...] = ()

    # ---------- Kiosk Server 协同（可选） ----------
    server_enabled: bool = False
    server_url: str = ""
    server_token: str = ""
    client_id: str = ""
    heartbeat_interval: int = 15
    log_upload_on_start: bool = True
    log_upload_lines: int = 500

    # ---------- 首次订阅 / 消息通道 ----------
    # 启用后，Client 会先调用 /api/v1/channel/register 申请接入；
    # Server 处于 approve 模式时需要管理员在面板批准，终端拿到消息密钥后才建立 SSE。
    channel_enabled: bool = True
    channel_poll_interval: int = 5       # 等待审批时的轮询间隔（秒）
    channel_retry_interval: int = 60     # 被拒绝/服务不可达时的重试间隔（秒）

    # ---------- 屏保 ----------
    screensaver_enabled: bool = True
    screensaver_idle: int = 120
    screensaver_refresh: int = 21600
    screensaver_cache_dir: str = "/var/cache/kiosk/screensaver"
    screensaver_max_items: int = 30
    screensaver_max_mb: int = 512

    # ---------- 在线更新 ----------
    update_enabled: bool = True
    update_check_interval: int = 21600
    update_max_mb: int = 200
    update_allow_http: bool = False
    update_cache_dir: str = "/var/cache/kiosk/update"

    # ---------- 扩展与运维 ----------
    extensions_dir: str = "/usr/lib/kiosk/extensions"
    integrity_manifest: str = ""
    ready_file: str = "/run/kiosk/ready"
    state_file: str = "/run/kiosk/state"
    log_file: str = "/var/log/kiosk/kiosk.log"
    log_level: str = "INFO"

    @property
    def ui_dir(self) -> str:
        """主前端目录（兼容单目录调用方）。"""
        return self.ui_dirs[0] if self.ui_dirs else "/usr/share/kiosk-ui"

    def html_path(self) -> str:
        return os.path.realpath(os.path.join(self.ui_dir, self.html_name))


# 旧配置段与新配置段都接受，方便现场平滑升级。
_CLIENT_FIELDS: Dict[str, Tuple[str, object]] = {
    "ui_dir": ("ui_dirs", _split_dirs),
    "html_name": ("html_name", str),
    "poll_interval": ("poll_interval", float),
    "allow_escape_exit": ("allow_escape_exit", _bool),
    "exit_pin": ("exit_pin", str),
    "service_display_name": ("service_display_name", str),
    "keyboard_mode": ("keyboard_mode", str),
    "onboard_path": ("onboard_path", str),
    "onboard_height": ("onboard_height", int),
    "onboard_layout": ("onboard_layout", str),
    "screensaver_enabled": ("screensaver_enabled", _bool),
    "screensaver_idle": ("screensaver_idle", int),
    "screensaver_refresh": ("screensaver_refresh", int),
    "screensaver_cache_dir": ("screensaver_cache_dir", str),
    "screensaver_max_items": ("screensaver_max_items", int),
    "screensaver_max_mb": ("screensaver_max_mb", int),
    "update_enabled": ("update_enabled", _bool),
    "update_check_interval": ("update_check_interval", int),
    "update_max_mb": ("update_max_mb", int),
    "update_allow_http": ("update_allow_http", _bool),
    "update_cache_dir": ("update_cache_dir", str),
    "extensions_dir": ("extensions_dir", str),
    "integrity_manifest": ("integrity_manifest", str),
    "ready_file": ("ready_file", str),
    "state_file": ("state_file", str),
    "server_enabled": ("server_enabled", _bool),
    "server_url": ("server_url", str),
    "server_token": ("server_token", str),
    "client_id": ("client_id", str),
    "heartbeat_interval": ("heartbeat_interval", int),
    "log_upload_on_start": ("log_upload_on_start", _bool),
    "log_upload_lines": ("log_upload_lines", int),
    "channel_enabled": ("channel_enabled", _bool),
    "channel_poll_interval": ("channel_poll_interval", int),
    "channel_retry_interval": ("channel_retry_interval", int),
    # 旧 [backend] 段键名保持兼容
    "mode": ("backend_mode", str),
    "base_url": ("backend_url", str),
    "token": ("backend_token", str),
    "timeout": ("backend_timeout", float),
    "retries": ("backend_retries", int),
}

_CLIENT_SECTIONS = ("client", "kiosk", "backend", "screensaver", "update")

_CLIENT_ENV = {
    "KIOSK_UI_DIR": ("ui_dirs", _split_dirs),
    "KIOSK_HTML": ("html_name", str),
    "KIOSK_POLL_INTERVAL": ("poll_interval", float),
    "KIOSK_KEYBOARD_MODE": ("keyboard_mode", str),
    "KIOSK_BACKEND_MODE": ("backend_mode", str),
    "KIOSK_BACKEND_URL": ("backend_url", str),
    "KIOSK_ALLOW_ESCAPE_EXIT": ("allow_escape_exit", _bool),
    "KIOSK_EXTENSIONS_DIR": ("extensions_dir", str),
    "KIOSK_SERVER_URL": ("server_url", str),
    "KIOSK_CLIENT_ID": ("client_id", str),
    "KIOSK_CHANNEL_ENABLED": ("channel_enabled", _bool),
}


def _read_parser(path: str) -> configparser.ConfigParser:
    parser = configparser.ConfigParser()
    try:
        # 显式 UTF-8：pre-login 下 locale 常为 C/POSIX，不能依赖进程 locale
        parser.read(path, encoding="utf-8")
    except (configparser.Error, UnicodeDecodeError) as exc:
        raise ConfigError("配置文件语法错误: %s (%s)" % (path, exc))
    return parser


def load_client_config(path: str = CONF_PATH) -> ClientConfig:
    cfg = ClientConfig()
    parser = _read_parser(path)
    changes: Dict[str, object] = {}
    endpoints: Dict[str, Tuple[str, str]] = {}

    for section in _CLIENT_SECTIONS:
        if not parser.has_section(section):
            continue
        for key, value in parser.items(section):
            if key.startswith("endpoint."):
                name = key.split(".", 1)[1].strip()
                parsed = _parse_endpoint(value)
                if name and parsed:
                    endpoints[name] = parsed
                continue
            target = _CLIENT_FIELDS.get(key)
            if not target:
                continue
            field_name, caster = target
            try:
                changes[field_name] = caster(value)
            except (TypeError, ValueError):
                continue

    if endpoints:
        changes["endpoints"] = tuple(
            (name, method, path) for name, (method, path) in endpoints.items()
        )

    cfg = replace(cfg, **changes) if changes else cfg
    cfg = _apply_client_env(cfg)
    cfg = _sanitize_client(cfg)
    return cfg


def _apply_client_env(cfg: ClientConfig) -> ClientConfig:
    changes: Dict[str, object] = {}
    for env_key, (field_name, caster) in _CLIENT_ENV.items():
        raw = os.environ.get(env_key)
        if raw is None:
            continue
        try:
            changes[field_name] = caster(raw)
        except (TypeError, ValueError):
            continue
    return replace(cfg, **changes) if changes else cfg


def _sanitize_client(cfg: ClientConfig) -> ClientConfig:
    ui_dirs = cfg.ui_dirs
    if not ui_dirs:
        ui_dirs = ("/usr/share/kiosk-ui",)
    return replace(
        cfg,
        ui_dirs=ui_dirs,
        exit_pin=_sanitize_pin(cfg.exit_pin),
        client_id=sanitize_client_id(cfg.client_id),
        keyboard_mode=(cfg.keyboard_mode if cfg.keyboard_mode in ("page", "onboard", "both")
                       else "page"),
        backend_mode=(cfg.backend_mode if cfg.backend_mode in ("demo", "http") else "demo"),
        poll_interval=float(max(cfg.poll_interval, 0.5)) if cfg.poll_interval else 2.0,
        onboard_height=_clamp_int(cfg.onboard_height, 200, 1200, 300),
        backend_timeout=float(max(cfg.backend_timeout, 0.5)) if cfg.backend_timeout else 4.0,
        backend_retries=_clamp_int(cfg.backend_retries, 0, 5, 1),
        heartbeat_interval=_clamp_int(cfg.heartbeat_interval, 5, 300, 15),
        log_upload_lines=_clamp_int(cfg.log_upload_lines, 10, 5000, 500),
        channel_poll_interval=_clamp_int(cfg.channel_poll_interval, 2, 120, 5),
        channel_retry_interval=_clamp_int(cfg.channel_retry_interval, 10, 3600, 60),
        screensaver_idle=_clamp_int(cfg.screensaver_idle, 10, 3600, 120),
        screensaver_refresh=_clamp_int(cfg.screensaver_refresh, 300, 86400, 21600),
        screensaver_max_items=_clamp_int(cfg.screensaver_max_items, 1, 100, 30),
        screensaver_max_mb=_clamp_int(cfg.screensaver_max_mb, 16, 4096, 512),
        screensaver_cache_dir=_sanitize_dir(
            cfg.screensaver_cache_dir, "/var/cache/kiosk/screensaver"),
        update_check_interval=_clamp_int(cfg.update_check_interval, 300, 604800, 21600),
        update_max_mb=_clamp_int(cfg.update_max_mb, 1, 1024, 200),
        update_cache_dir=_sanitize_dir(cfg.update_cache_dir, "/var/cache/kiosk/update"),
        extensions_dir=_sanitize_dir(cfg.extensions_dir, "/usr/lib/kiosk/extensions"),
    )


# --------------------------------------------------------------------------- Server 配置
@dataclass(frozen=True)
class ServerConfig:
    """Kiosk Server（后端服务）运行期配置。"""

    listen_host: str = "0.0.0.0"
    listen_port: int = 8080
    allow_clients: Tuple[str, ...] = ()
    api_token: str = ""
    database_url: str = "sqlite:///var/lib/kiosk/kiosk.db"
    update_repo: str = "/var/lib/kiosk/updates"
    file_repo: str = "/var/lib/kiosk/files"
    log_dir: str = "/var/lib/kiosk/logs"
    panel_enabled: bool = True
    panel_port: int = 8081
    panel_token: str = ""
    extensions_dir: str = "/usr/lib/kiosk/extensions"
    demo_mode: bool = False
    heartbeat_timeout: int = 60
    sse_keepalive: int = 20
    # 首次订阅/消息通道：off=不校验；auto=终端注册即批准（默认，兼容旧客户端）；
    # approve=必须管理员在面板批准；deny=维护窗口内拒绝全部接入。
    channel_mode: str = "auto"
    log_file: str = "/var/log/kiosk/server.log"
    log_level: str = "INFO"


_SERVER_FIELDS: Dict[str, Tuple[str, object]] = {
    "listen_host": ("listen_host", str),
    "listen_port": ("listen_port", int),
    "allow_clients": ("allow_clients", lambda v: tuple(
        part.strip() for part in str(v or "").split(";") if part.strip())),
    "api_token": ("api_token", str),
    "database_url": ("database_url", str),
    "update_repo": ("update_repo", str),
    "file_repo": ("file_repo", str),
    "log_dir": ("log_dir", str),
    "panel_enabled": ("panel_enabled", _bool),
    "panel_port": ("panel_port", int),
    "panel_token": ("panel_token", str),
    "extensions_dir": ("extensions_dir", str),
    "demo_mode": ("demo_mode", _bool),
    "heartbeat_timeout": ("heartbeat_timeout", int),
    "sse_keepalive": ("sse_keepalive", int),
    "channel_mode": ("channel_mode", lambda v: str(v or "").strip().lower()),
    "log_file": ("log_file", str),
    "log_level": ("log_level", str),
}

_SERVER_ENV = {
    "KIOSK_SERVER_HOST": ("listen_host", str),
    "KIOSK_SERVER_PORT": ("listen_port", int),
    "KIOSK_SERVER_TOKEN": ("api_token", str),
    "KIOSK_DATABASE_URL": ("database_url", str),
    "KIOSK_EXTENSIONS_DIR": ("extensions_dir", str),
    "KIOSK_CHANNEL_MODE": ("channel_mode", lambda v: str(v or "").strip().lower()),
}


def load_server_config(path: str = CONF_PATH) -> ServerConfig:
    cfg = ServerConfig()
    parser = _read_parser(path)
    changes: Dict[str, object] = {}
    if parser.has_section("server"):
        for key, value in parser.items("server"):
            target = _SERVER_FIELDS.get(key)
            if not target:
                continue
            field_name, caster = target
            try:
                changes[field_name] = caster(value)
            except (TypeError, ValueError):
                continue

    cfg = replace(cfg, **changes) if changes else cfg
    env_changes: Dict[str, object] = {}
    for env_key, (field_name, caster) in _SERVER_ENV.items():
        raw = os.environ.get(env_key)
        if raw is None:
            continue
        try:
            env_changes[field_name] = caster(raw)
        except (TypeError, ValueError):
            continue
    if env_changes:
        cfg = replace(cfg, **env_changes)

    return replace(
        cfg,
        listen_port=_clamp_int(cfg.listen_port, 1, 65535, 8080),
        panel_port=_clamp_int(cfg.panel_port, 1, 65535, 8081),
        heartbeat_timeout=_clamp_int(cfg.heartbeat_timeout, 10, 600, 60),
        sse_keepalive=_clamp_int(cfg.sse_keepalive, 5, 120, 20),
        # 非法值回退 auto：宁可少一层审批，也不要让一个拼写错误锁死整个服务
        channel_mode=(cfg.channel_mode if cfg.channel_mode in ("off", "auto", "approve", "deny")
                      else "auto"),
        update_repo=_sanitize_dir(cfg.update_repo, "/var/lib/kiosk/updates"),
        file_repo=_sanitize_dir(cfg.file_repo, "/var/lib/kiosk/files"),
        log_dir=_sanitize_dir(cfg.log_dir, "/var/lib/kiosk/logs"),
        extensions_dir=_sanitize_dir(cfg.extensions_dir, "/usr/lib/kiosk/extensions"),
        log_level=str(cfg.log_level or "INFO").upper(),
    )


# --------------------------------------------------------------------------- 资源校验
def _geteuid() -> int:
    """Windows 上没有 geteuid；统一按 root(0) 处理，便于跨平台自检。"""
    return os.geteuid() if hasattr(os, "geteuid") else 0


# Windows 的 st_mode/st_uid 不反映真实 ACL，属主与写权限校验只在 POSIX 上生效
_POSIX = os.name == "posix"


def _check_file(path: str) -> List[str]:
    problems: List[str] = []
    try:
        st = os.stat(path)
    except OSError as exc:
        return ["%s 不可访问: %s" % (path, exc)]
    if not stat.S_ISREG(st.st_mode):
        problems.append("%s 不是普通文件" % path)
    if _POSIX:
        allowed_uids = (0, _geteuid())
        if st.st_uid not in allowed_uids:
            problems.append("%s 属主 uid=%d 不可信（应为 root 或当前用户）" % (path, st.st_uid))
        if st.st_mode & 0o022:
            problems.append("%s 允许组或其他用户写入（mode=%o）" % (path, st.st_mode & 0o777))
    if os.path.islink(path):
        problems.append("%s 是符号链接，拒绝加载" % path)
    return problems


def _check_dir(path: str) -> List[str]:
    problems: List[str] = []
    try:
        st = os.stat(path)
    except OSError as exc:
        return ["%s 不可访问: %s" % (path, exc)]
    if not stat.S_ISDIR(st.st_mode):
        return ["%s 不是目录" % path]
    if _POSIX:
        if st.st_uid not in (0, _geteuid()):
            problems.append("%s 属主 uid=%d 不可信" % (path, st.st_uid))
        if st.st_mode & 0o022:
            problems.append("%s 允许组或其他用户写入（mode=%o）" % (path, st.st_mode & 0o777))
    return problems


def verify_assets(cfg: ClientConfig) -> None:
    """校验前端目录与资源文件，任何不满足都抛 ConfigError（fail-closed）。"""
    problems: List[str] = []
    for ui_dir in cfg.ui_dirs:
        if not os.path.isabs(ui_dir):
            problems.append("ui_dir 必须是绝对路径: %s" % ui_dir)
            continue
        problems.extend(_check_dir(os.path.realpath(ui_dir)))
    if problems:
        raise ConfigError("；".join(problems))

    primary = os.path.realpath(cfg.ui_dir)
    html = os.path.realpath(os.path.join(primary, cfg.html_name))
    if html != primary and not html.startswith(primary + os.sep):
        raise ConfigError("html 路径越界: %s" % html)
    if not os.path.exists(html):
        raise ConfigError("缺少前端入口: %s" % html)
    problems.extend(_check_file(html))

    for name in UI_ASSETS:
        if name == cfg.html_name:
            continue
        target = os.path.join(primary, name)
        if os.path.exists(target):
            problems.extend(_check_file(target))

    if problems:
        raise ConfigError("；".join(problems))

    if cfg.integrity_manifest:
        verify_manifest(primary, cfg.integrity_manifest)


def verify_manifest(ui_dir: str, manifest_path: str) -> None:
    """比对 SHA-256 清单，格式为每行 `<hash>  <filename>`。"""
    ui_dir = os.path.realpath(ui_dir)
    try:
        with open(manifest_path, "r", encoding="utf-8") as handle:
            lines = [line.strip() for line in handle if line.strip()]
    except OSError as exc:
        raise ConfigError("无法读取完整性清单 %s: %s" % (manifest_path, exc))

    for line in lines:
        parts = line.split()
        if len(parts) != 2:
            continue
        expected, name = parts[0].lower(), parts[1]
        target = os.path.realpath(os.path.join(ui_dir, name))
        # 清单只允许指向 ui_dir 内部，避免用 "../" 去校验/读取其他文件
        if target != ui_dir and not target.startswith(ui_dir + os.sep):
            raise ConfigError("完整性清单包含越界路径: %s" % name)
        digest = hashlib.sha256()
        try:
            with open(target, "rb") as handle:
                for chunk in iter(lambda: handle.read(65536), b""):
                    digest.update(chunk)
        except OSError as exc:
            raise ConfigError("完整性校验失败（读取 %s）: %s" % (target, exc))
        if digest.hexdigest() != expected:
            raise ConfigError("完整性校验失败: %s 内容与清单不符" % target)
