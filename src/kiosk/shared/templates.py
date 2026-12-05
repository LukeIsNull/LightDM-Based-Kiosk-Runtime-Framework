"""插槽模板（Slot Template）与消息类型。

为什么需要这一层
----------------
业务方（尤其是让 AI 辅助开发的同学）通常只会描述“我要一个能查订单的页面”。
本模块把自然语言需求映射成固定的插槽模板：

    选模板（kind） → 看模板支持的消息（message_types） → 在 extensions/ 写实现

对应架构图里的两块 “AI work”：

    Client 侧（显示终端）                 Server 侧（后端服务）
    --------------------                 --------------------
    frontend    前端插槽                  process   处理插槽
    screensaver 屏保插槽                  api       接口插槽
    peripheral  外设插槽                  db        数据库插槽
         │                                    │
         ├─ update function                   ├─ panel function   （管理面板）
         └─ message channel                   ├─ publish function （向终端推送）
                                              └─ message channel manager

三条硬约定
----------
1. 每个插槽模板都有唯一的 ``template_id``，并拥有独立 logger：
   ``kiosk.slot.<template_id>``。日志里可以按这个名字直接定位到某个插槽，
   AI 排查问题时不需要在整份日志里猜。
2. 模板只声明“能接收哪些消息”，真正的业务代码放在 ``extensions/``，
   框架核心代码不需要为每个业务改动。
3. 消息类型是前后端、AI 与人工之间的共同语言。新增消息类型时先改这里，
   再同步 ``docs/DEVELOPMENT.md``，避免代码与文档各说各话。

与既有插槽的关系
----------------
``shared/slots.py`` 的 ``SlotRegistry`` 负责“名字 → 对象”的基础注册；
本模块的 ``TemplateRegistry`` 是它的增强版：要求注册的是 ``SlotTemplate``，
并自动补齐 ``template_id``、校验所属侧、提供 ``describe()`` 供接口/面板/AI 读取。
旧扩展钩子（``register_client_commands`` 等）保持兼容，不需要改动。
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .slots import SlotRegistry

# --------------------------------------------------------------------------- 插槽种类
SLOT_KIND_FRONTEND = "frontend"
SLOT_KIND_SCREENSAVER = "screensaver"
SLOT_KIND_PERIPHERAL = "peripheral"
SLOT_KIND_PROCESS = "process"
SLOT_KIND_API = "api"
SLOT_KIND_DB = "db"
SLOT_KIND_PANEL = "panel"
SLOT_KIND_PUBLISH = "publish"
SLOT_KIND_CHANNEL = "channel"

SLOT_SIDE_CLIENT = "client"
SLOT_SIDE_SERVER = "server"

#: 每种插槽模板属于哪一侧。channel 是双方共用的通道概念，由框架实现。
SLOT_SIDES: Dict[str, str] = {
    SLOT_KIND_FRONTEND: SLOT_SIDE_CLIENT,
    SLOT_KIND_SCREENSAVER: SLOT_SIDE_CLIENT,
    SLOT_KIND_PERIPHERAL: SLOT_SIDE_CLIENT,
    SLOT_KIND_PROCESS: SLOT_SIDE_SERVER,
    SLOT_KIND_API: SLOT_SIDE_SERVER,
    SLOT_KIND_DB: SLOT_SIDE_SERVER,
    SLOT_KIND_PANEL: SLOT_SIDE_SERVER,
    SLOT_KIND_PUBLISH: SLOT_SIDE_SERVER,
    SLOT_KIND_CHANNEL: "both",
}

# --------------------------------------------------------------------------- 消息类型
# 消息类型统一使用 “领域.动作” 形式，方便日志过滤、前端 switch 与 AI 生成代码。

# 接入通道（首次订阅流程：register → approve → exchange key → SSE publish）
MSG_CHANNEL_REGISTER = "channel.register"
MSG_CHANNEL_APPROVED = "channel.approved"
MSG_CHANNEL_DENIED = "channel.denied"
MSG_CHANNEL_REVOKED = "channel.revoked"
MSG_CHANNEL_KEY = "channel.key"
MSG_CHANNEL_PUBLISH = "channel.publish"

# Client 侧
MSG_FRONTEND_UPDATE = "frontend.update"
MSG_FRONTEND_COMMAND = "frontend.command"
MSG_FRONTEND_EVENT = "frontend.event"

MSG_SCREENSAVER_UPDATE = "screensaver.update"
MSG_SCREENSAVER_PLAY = "screensaver.play"
MSG_SCREENSAVER_STOP = "screensaver.stop"

MSG_PERIPHERAL_UPDATE = "peripheral.update"
MSG_PERIPHERAL_EVENT = "peripheral.event"
MSG_PERIPHERAL_COMMAND = "peripheral.command"

# Server 侧
MSG_PROCESS_UPDATE = "process.update"
MSG_PROCESS_COMMAND = "process.command"
MSG_PROCESS_STATUS = "process.status"

MSG_API_CALL = "api.call"
MSG_API_RESULT = "api.result"
MSG_API_PUSH = "api.push"

MSG_DB_QUERY = "db.query"
MSG_DB_EXECUTE = "db.execute"
MSG_DB_MIGRATE = "db.migrate"

MSG_PANEL_UPDATE = "panel.update"
MSG_PANEL_ACTION = "panel.action"

MSG_PUBLISH_EVENT = "publish.event"
MSG_PUBLISH_BROADCAST = "publish.broadcast"

#: 每种模板的脚手架示例命令；其余元数据从模板类自身读取，避免两处维护。
_SCAFFOLD_HINTS: Dict[str, str] = {
    SLOT_KIND_FRONTEND: "python3 -m kiosk scaffold frontend my_page",
    SLOT_KIND_SCREENSAVER: "python3 -m kiosk scaffold screensaver my_posters",
    SLOT_KIND_PERIPHERAL: "python3 -m kiosk scaffold peripheral my_scanner",
    SLOT_KIND_PROCESS: "python3 -m kiosk scaffold process nightly_job",
    SLOT_KIND_API: "python3 -m kiosk scaffold api orders",
    SLOT_KIND_DB: "python3 -m kiosk scaffold db orders_table",
    SLOT_KIND_PANEL: "python3 -m kiosk scaffold panel orders_stats",
    SLOT_KIND_PUBLISH: "python3 -m kiosk scaffold publish notice",
}

#: 消息通道是框架内置能力，没有对应的模板类，单独描述。
_CHANNEL_CATALOG: Dict[str, Any] = {
    "kind": SLOT_KIND_CHANNEL,
    "side": "both",
    "class": "MessageChannelManager",
    "description": "消息通道：框架内置的接入审批、密钥交换与 SSE 推送，不建议业务方重复实现。",
    "message_types": [
        MSG_CHANNEL_REGISTER, MSG_CHANNEL_APPROVED, MSG_CHANNEL_DENIED,
        MSG_CHANNEL_REVOKED, MSG_CHANNEL_KEY, MSG_CHANNEL_PUBLISH,
    ],
    "scaffold": "（无需脚手架，直接看 server/channel.py）",
}

LOG = logging.getLogger("kiosk.templates")

_SAFE_ID_RE = re.compile(r"[^a-z0-9_.-]+")


def normalize_template_id(value: str, fallback: str = "template") -> str:
    """把业务方填写的名字收敛成可用于 logger 名的安全标识。"""
    text = _SAFE_ID_RE.sub("_", str(value or "").strip().lower()).strip("._-")
    return text or fallback


def slot_logger(template_id: str) -> logging.Logger:
    """返回插槽模板专属 logger：``kiosk.slot.<template_id>``。

    约定：一个模板一个 logger，不要共用业务模块的 logger。这样：
        * 运维可以 ``grep 'kiosk.slot.orders'`` 直接看某个插槽；
        * AI 读取日志时能准确知道是哪个插槽出错；
        * 后续如果给某个插槽单独配置日志级别/文件，不需要改业务代码。
    """
    return logging.getLogger("kiosk.slot.%s" % normalize_template_id(template_id))


@dataclass
class SlotMessage:
    """插槽之间传递的一条消息。

    字段含义：
        type         消息类型，必须来自本模块定义的 ``MSG_*`` 常量
        payload      业务数据（JSON 可序列化）
        client_id    相关终端标识（服务端消息通常需要）
        template_id  目标插槽模板；为空时由注册表按 ``type`` 自动匹配
        ts           Unix 秒；为空时取当前时间
    """

    type: str
    payload: Dict[str, Any] = field(default_factory=dict)
    client_id: str = ""
    template_id: str = ""
    ts: int = 0

    def __post_init__(self) -> None:
        self.type = str(self.type or "").strip()
        if not self.type:
            raise ValueError("消息类型不能为空")
        if not isinstance(self.payload, dict):
            self.payload = {}
        if not self.ts:
            self.ts = int(time.time())

    def to_dict(self) -> dict:
        return {
            "type": self.type,
            "payload": self.payload,
            "client_id": self.client_id,
            "template_id": self.template_id,
            "ts": self.ts,
        }

    @classmethod
    def from_dict(cls, data: Any) -> "SlotMessage":
        if isinstance(data, cls):
            return data
        if not isinstance(data, dict):
            raise ValueError("消息必须是 JSON 对象")
        try:
            ts = int(data.get("ts") or 0)
        except (TypeError, ValueError):
            ts = 0
        return cls(
            type=str(data.get("type", "")),
            payload=data.get("payload") if isinstance(data.get("payload"), dict) else {},
            client_id=str(data.get("client_id", "") or ""),
            template_id=str(data.get("template_id", "") or ""),
            ts=ts,
        )


class SlotTemplate:
    """插槽模板基类。

    子类至少要做两件事：
        1. 设定 ``kind`` 与 ``message_types``；
        2. 实现 ``handle(message)``（或使用下面的客户端/服务端专用基类）。

    注意：``template_id`` 可以写在类里，也可以在注册时由
    ``TemplateRegistry.register()`` 自动填充。建议写在类里，便于代码搜索。
    """

    kind: str = "generic"
    side: str = "any"
    template_id: str = ""
    description: str = "通用插槽模板"
    message_types: Tuple[str, ...] = ()

    def __init__(self, template_id: str = "", description: str = "") -> None:
        if template_id:
            self.template_id = template_id
        if not self.template_id:
            self.template_id = self.__class__.__name__
        self.template_id = normalize_template_id(self.template_id)
        if description:
            self.description = description
        self._logger = slot_logger(self.template_id)

    @property
    def logger(self) -> logging.Logger:
        """本模板唯一 logger，禁止在业务代码里另建同名 logger 取而代之。"""
        return self._logger

    @property
    def qualified_id(self) -> str:
        """形如 ``api.orders``，用于日志和接口展示。"""
        return "%s.%s" % (self.kind, self.template_id)

    def handles(self, message_type: str) -> bool:
        return str(message_type or "") in self.message_types

    def describe(self) -> dict:
        """给管理面板 / ``GET /api/v1/slots`` / AI 读取的元数据。"""
        return {
            "kind": self.kind,
            "side": self.side,
            "template_id": self.template_id,
            "qualified_id": self.qualified_id,
            "description": self.description,
            "message_types": list(self.message_types),
            "logger": self.logger.name,
            "class": self.__class__.__name__,
            "module": self.__class__.__module__,
        }

    def on_message(self, message: SlotMessage) -> Any:
        """处理一条消息。子类实现；默认只记录日志并返回 None。"""
        self.logger.info("模板未实现 on_message，已忽略消息: %s", message.type)
        return None

    def handle(self, message: SlotMessage) -> Any:
        """统一入口：先记日志，再交给子类。异常由注册表捕获，不拖垮框架。"""
        self.logger.debug("处理消息 %s from=%s", message.type, message.client_id or "-")
        return self.on_message(message)


class ClientSlotTemplate(SlotTemplate):
    """Client 侧模板：对应架构图里的 “update function”。"""

    side = SLOT_SIDE_CLIENT

    def update(self, payload: dict, ctx: Any = None) -> Any:
        """把后端/本地数据更新到页面或设备。子类按需实现。"""
        self.logger.info("收到更新，键=%s", sorted((payload or {}).keys())[:8])
        return None

    def handle(self, message: SlotMessage) -> Any:
        if message.type.endswith(".update"):
            return self.update(message.payload)
        return self.on_message(message)


class ServerSlotTemplate(SlotTemplate):
    """Server 侧模板：对应架构图里的 “panel function / publish function”。"""

    side = SLOT_SIDE_SERVER

    def panel(self, runtime: Any) -> dict:
        """返回管理面板展示的数据；默认只返回模板自身信息。"""
        return {
            "template": self.qualified_id,
            "message_types": list(self.message_types),
        }

    def publish(self, runtime: Any, event: str, data: Any,
                client_id: Optional[str] = None) -> int:
        """通过消息通道推送。只推送给已批准接入的终端，返回值是送达连接数。"""
        channels = getattr(runtime, "channels", None)
        if channels is None:
            self.logger.warning("运行时没有消息通道，publish 被忽略: %s", event)
            return 0
        delivered = channels.publish(event, data, client_id)
        self.logger.info("发布 %s → %s，送达 %d 个连接",
                         event, client_id or "全部终端", delivered)
        return delivered


# --------------------------------------------------------------------------- 具体模板
class FrontendSlot(ClientSlotTemplate):
    kind = SLOT_KIND_FRONTEND
    description = "前端页面插槽：推送页面数据、处理页面命令"
    message_types = (MSG_FRONTEND_UPDATE, MSG_FRONTEND_COMMAND, MSG_FRONTEND_EVENT)

    def command(self, name: str, data: dict, ctx: Any = None) -> Any:
        """处理页面命令。子类可覆盖；默认不处理。"""
        self.logger.info("未实现的前端命令: %s", name)
        return {"ok": False, "error": "未实现的前端命令: %s" % name}


class ScreenSaverSlot(ClientSlotTemplate):
    kind = SLOT_KIND_SCREENSAVER
    description = "屏保插槽：提供播放列表，框架负责下载与本地缓存"
    message_types = (MSG_SCREENSAVER_UPDATE, MSG_SCREENSAVER_PLAY, MSG_SCREENSAVER_STOP)

    def fetch_playlist(self) -> dict:
        """返回 ``{"items": [...]}``；默认空列表表示使用内置品牌屏保。"""
        return {"items": []}


class PeripheralSlot(ClientSlotTemplate):
    kind = SLOT_KIND_PERIPHERAL
    description = "外设插槽：探测本机设备并上报状态"
    message_types = (MSG_PERIPHERAL_UPDATE, MSG_PERIPHERAL_EVENT, MSG_PERIPHERAL_COMMAND)

    def probe(self) -> Iterable[Any]:
        """返回设备列表。框架自带的 ``peripherals.Device`` 或 dict 均可。"""
        return []


class ProcessSlot(ServerSlotTemplate):
    kind = SLOT_KIND_PROCESS
    description = "处理插槽：后台任务、批量处理"
    message_types = (MSG_PROCESS_UPDATE, MSG_PROCESS_COMMAND, MSG_PROCESS_STATUS)

    def run(self, payload: dict, runtime: Any = None) -> Any:
        """执行一次后台处理。子类实现；默认返回未实现。"""
        self.logger.info("未实现的后台处理，payload 键=%s", sorted((payload or {}).keys()))
        return {"ok": False, "error": "未实现的后台处理"}


class ApiSlot(ServerSlotTemplate):
    kind = SLOT_KIND_API
    description = "接口插槽：业务 HTTP 接口与调用"
    message_types = (MSG_API_CALL, MSG_API_RESULT, MSG_API_PUSH)

    def call(self, payload: dict, ctx: Any = None) -> Any:
        """处理一次接口调用。ctx 是 ``server.services.ServiceContext``。"""
        self.logger.info("未实现的接口调用，payload 键=%s", sorted((payload or {}).keys()))
        return {"ok": False, "error": "未实现的接口调用"}


class DatabaseSlot(ServerSlotTemplate):
    kind = SLOT_KIND_DB
    description = "数据库插槽：建表、查询与写入"
    message_types = (MSG_DB_QUERY, MSG_DB_EXECUTE, MSG_DB_MIGRATE)

    def schema(self) -> List[str]:
        """返回建表/迁移 SQL 列表；Server 启动后可调用 ``migrate()`` 执行。"""
        return []

    def migrate(self, db: Any) -> List[str]:
        """按顺序执行 ``schema()``，返回已执行的 SQL（便于日志与排查）。"""
        executed: List[str] = []
        for sql in self.schema():
            db.execute(sql)
            executed.append(sql)
        if executed:
            self.logger.info("已完成 %d 条建表/迁移语句", len(executed))
        return executed


class PanelSlot(ServerSlotTemplate):
    kind = SLOT_KIND_PANEL
    description = "面板插槽：管理面板自定义页面"
    message_types = (MSG_PANEL_UPDATE, MSG_PANEL_ACTION)


class PublishSlot(ServerSlotTemplate):
    kind = SLOT_KIND_PUBLISH
    description = "发布插槽：向终端推送消息"
    message_types = (MSG_PUBLISH_EVENT, MSG_PUBLISH_BROADCAST)

    def event(self, payload: dict) -> Tuple[str, Any]:
        """把业务 payload 转成 ``(事件名, 数据)``。默认原样转发。"""
        event = str(payload.get("event", MSG_PUBLISH_EVENT))
        return event, payload.get("data", payload)

    def broadcast(self, runtime: Any, payload: dict) -> int:
        event, data = self.event(payload or {})
        return self.publish(runtime, event, data, None)


#: 模板类注册顺序即目录展示顺序。描述与消息类型只从类上读取，避免复制粘贴不一致。
_TEMPLATE_CLASSES: Dict[str, type] = {
    SLOT_KIND_FRONTEND: FrontendSlot,
    SLOT_KIND_SCREENSAVER: ScreenSaverSlot,
    SLOT_KIND_PERIPHERAL: PeripheralSlot,
    SLOT_KIND_PROCESS: ProcessSlot,
    SLOT_KIND_API: ApiSlot,
    SLOT_KIND_DB: DatabaseSlot,
    SLOT_KIND_PANEL: PanelSlot,
    SLOT_KIND_PUBLISH: PublishSlot,
}


def _build_catalog() -> Tuple[Dict[str, Any], ...]:
    items: List[Dict[str, Any]] = []
    for kind, template_cls in _TEMPLATE_CLASSES.items():
        items.append({
            "kind": kind,
            "side": SLOT_SIDES.get(kind, "both"),
            "class": template_cls.__name__,
            "description": template_cls.description,
            "message_types": list(template_cls.message_types),
            "scaffold": _SCAFFOLD_HINTS.get(
                kind, "python3 -m kiosk scaffold %s <名字>" % kind),
        })
    items.append(dict(_CHANNEL_CATALOG))
    return tuple(items)


#: 面向“小白 + AI”的模板目录：用于文档、``GET /api/v1/slots`` 与脚手架。
TEMPLATE_CATALOG: Tuple[Dict[str, Any], ...] = _build_catalog()


class TemplateRegistry(SlotRegistry):
    """插槽模板注册表。

    与普通 ``SlotRegistry`` 的区别：
        * 只接受 ``SlotTemplate`` 实例，注册时自动补齐 ``template_id``；
        * 校验模板属于当前侧（client/server），防止把服务端模板塞进客户端；
        * ``describe()`` 输出可直接 JSON 化，供管理面板、``GET /api/v1/slots`` 与 AI 使用；
        * ``dispatch()`` 按消息类型路由，异常只影响当前消息。
    """

    def __init__(self, side: str = "both") -> None:
        super().__init__("slot_templates")
        if side not in (SLOT_SIDE_CLIENT, SLOT_SIDE_SERVER, "both"):
            raise ValueError("未知插槽侧: %s" % side)
        self.side = side

    def register(self, key: str, item: SlotTemplate) -> None:
        if not isinstance(item, SlotTemplate):
            raise TypeError(
                "插槽模板必须是 SlotTemplate 子类实例（key=%s，实际类型=%s）；"
                "如果只想注册普通对象，请继续使用 SlotRegistry"
                % (key, type(item).__name__)
            )
        expected = SLOT_SIDES.get(item.kind, "both")
        if self.side != "both" and expected not in ("both", self.side):
            raise ValueError(
                "插槽 %s 属于 %s 侧，不能注册到 %s 侧注册表"
                % (item.kind, expected, self.side)
            )
        if not item.template_id or item.template_id == item.__class__.__name__:
            item.template_id = normalize_template_id(key)
        item.template_id = normalize_template_id(item.template_id)
        item._logger = slot_logger(item.template_id)          # noqa: SLF001 - 注册时统一命名
        super().register(key, item)
        item.logger.info("插槽已注册 kind=%s id=%s", item.kind, item.template_id)

    def describe(self) -> List[dict]:
        """按 kind + template_id 排序的模板描述列表，便于稳定输出与测试。"""
        items = [item.describe() for item in self._items.values()]
        return sorted(items, key=lambda entry: (entry["kind"], entry["template_id"]))

    def dispatch(self, message: Any) -> Any:
        """把消息路由给匹配的模板；没有匹配项时记录 warning 并返回 None。"""
        try:
            msg = SlotMessage.from_dict(message)
        except ValueError as exc:
            LOG.warning("非法插槽消息: %s", exc)
            return None

        target: Optional[SlotTemplate] = None
        if msg.template_id:
            target = self._items.get(normalize_template_id(msg.template_id))
        if target is None:
            target = next((item for item in self._items.values()
                           if item.handles(msg.type)), None)
        if target is None:
            LOG.warning("没有插槽模板处理消息类型 %s", msg.type)
            return None
        try:
            return target.handle(msg)
        except Exception:                                  # noqa: BLE001
            target.logger.exception("插槽消息处理失败: %s", msg.type)
            return None
