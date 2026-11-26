# Kiosk-Suite 通用化代码框架架构文档

> 目标：将当前面向特定公众服务终端的代码工程，重构为一个**通用 Kiosk 运行时框架**，支持**终端独立运行**与**终端 + 后端 Server 协同**两种部署形态。业务方只需提供自己的前端页面、配置文件和可选的 Python 扩展模块，即可获得完整的 Kiosk 模式安全与可靠性保障。

---

## 1. 设计原则

### 1.1 框架与业务的分离

| 维度 | 框架负责（不可变） | 业务负责（可配置/可扩展） |
|------|---------------------|--------------------------|
| 前端展示 | Kiosk 窗口加固、导航锁定、崩溃兜底、消息通道协议 | 页面内容、交互逻辑、业务命令 |
| 安全基线 | PATH 收敛、命令校验、完整性校验、退出 PIN、进程隔离、Server 通信加密 | 无（框架统一保障） |
| 消息通道 | Bridge 协议、白名单机制、速率限制、载荷约束、SSE 长连接、心跳机制 | 命令处理器注册、业务服务实现 |
| 后端交互 | Transport 抽象（HTTP/Mock）、超时重试、错误收敛 | ENDPOINTS 定义、业务语义化方法 |
| 外设管理 | Provider 基类、并发探测、超时控制、热插拔 | **全部外设实现**（框架无内置外设，运行在终端） |
| 系统信息 | **无内置采集器**，仅提供插槽 | 业务方自定义采集指标与采集方式 |
| 运维能力 | 屏保、在线更新、自检、preflight、日志、管理面板 | 无（框架统一提供） |

### 1.2 全插槽化设计

框架中**所有允许业务方自定义的接入点，统一通过插槽（Slot）机制**提供。插槽具有相同的生命周期：

```
注册（register） → 框架装配（assemble） → 运行时调度（dispatch） → 状态反馈（feedback）
```

| 插槽名称 | 运行侧 | 注册方式 | 用途 |
|---------|--------|---------|------|
| `ui_dir` | Client | 配置文件 | 前端页面路径 |
| `CommandRegistry` | Client | `register_client_commands()` | 本地命令处理器 |
| `EndpointRegistry` | Client | `register_endpoints()` | 后端 API 端点 |
| `ProviderRegistry` | Client | `register_providers()` | 本机外设 Provider |
| `SystemProbeRegistry` | Client | `register_system_probes()` | 系统信息采集器（可选） |
| `ScreensaverProvider` | Client | `register_screensaver_provider()` | 屏保内容来源（可选） |
| `UpdateProvider` | Client | `register_update_provider()` | 更新来源（可选） |
| `ServiceRegistry` | Server | `register_services()` | 业务 API 服务 |
| `DatabaseProvider` | Server | `register_database()` | 数据库连接与操作 |
| `PanelExtension` | Server | `register_panel_pages()` | 管理面板自定义页面 |

### 1.3 终端与 Server 的职责划分

```
┌─────────────────────────────────────────────────────────────────────────────┐
│                              Kiosk Client（显示终端）                         │
│  运行在自助终端设备上，直接面对用户                                             │
│                                                                             │
│  ┌──────────────┐    Bridge     ┌─────────────────────────────────────┐    │
│  │   前端页面    │ ◄──────────► │           Client 运行时              │    │
│  │  (业务自写)   │  cmd / push  │  - 窗口管理 / WebView 加固            │    │
│  └──────────────┘              │  - 本地命令（键盘、退出、刷新）          │    │
│                                │  - 外设管理（Provider 插槽）            │    │
│                                │  - 系统信息（SystemProbe 插槽，可选）    │    │
│                                │  - Server API 客户端                  │    │
│                                │  - SSE 客户端 / 心跳 / 日志上传        │    │
│                                └─────────────────────────────────────┘    │
│                                              │                              │
│                                              │ HTTP API + SSE + 心跳         │
│                                              ▼                              │
│                                ┌─────────────────────────────────────┐      │
│                                │           Kiosk Server             │      │
│                                │  - 业务接口响应                      │      │
│                                │  - 数据库操作                        │      │
│                                │  - 程序更新下发                      │      │
│                                │  - 文件 / 资源下发                   │      │
│                                │  - 配置管理                          │      │
│                                │  - 管理面板（终端状态 / 日志 / 错误）  │      │
│                                └─────────────────────────────────────┘      │
└─────────────────────────────────────────────────────────────────────────────┘
```

**核心定位：**
- **Client = 显示终端**：负责 UI、本机外设、用户交互、本地安全。可以独立运行，也可以连接后端 Server。
- **Server = 后端服务**：负责业务接口、数据库、更新包管理、文件下发、配置管理、终端监控与管理面板。

---

## 2. 运行模式

### 2.1 独立终端模式（Standalone Client）

终端不依赖框架提供的 Server，直接对接业务方已有的后端 API：

```
┌──────────────┐         HTTP          ┌─────────────────┐
│ Kiosk Client │ ◄───────────────────► │  业务方已有后端   │
│  (显示终端)   │                       │  (业务接口/DB)   │
└──────────────┘                       └─────────────────┘
```

- Client 内置 `ApiClient`，通过配置文件或扩展注册业务接口端点
- 系统信息、屏保、更新等功能均可通过插槽关闭或替换
- 适合已有成熟后端、只需快速实现 Kiosk 终端的场景

### 2.2 终端 + Kiosk Server 模式

终端连接框架提供的 Kiosk Server，由 Server 统一管理业务接口、更新、文件下发与终端监控：

```
┌──────────────┐    HTTP API + SSE    ┌─────────────────┐         ┌──────────┐
│ Kiosk Client │ ◄──────────────────► │  Kiosk Server   │ ◄─────► │ 数据库   │
│  (显示终端)   │    心跳 / 日志上传     │  (后端服务)      │         └──────────┘
└──────────────┘                       └─────────────────┘
                                              │
                                              ▼
                                       ┌─────────────┐
                                       │ 更新包仓库   │
                                       │ 文件资源库   │
                                       │ 管理面板     │
                                       └─────────────┘
```

- Server 提供标准 REST API，Client 通过 `ApiClient` 调用
- Client 与 Server 保持 **SSE 长连接**，接收实时推送（更新通知、配置变更、远程命令）
- Client 定期发送**心跳**，Server 据此判断终端在线状态
- Client 启动时上传日志，Server 解析并识别运行错误
- Server 提供**管理面板**，展示终端状态、日志、错误统计、版本分布等

---

## 3. 目录结构（重构后）

```
kiosk-suite/
├── src/kiosk/                          ← 框架核心（不可修改）
│   ├── __init__.py
│   ├── __main__.py                     ← 统一入口：kiosk client / kiosk server
│   │
│   ├── client/                         ← Kiosk Client（显示终端）
│   │   ├── app.py                      ← Client 应用编排
│   │   ├── window.py                   ← Kiosk 窗口 + WebView 加固
│   │   ├── keyboard.py                 ← 屏幕键盘（onboard / 页内）
│   │   ├── bridge.py                   ← 前端 ↔ Client 消息通道
│   │   ├── commands.py                 ← Client 本地命令注册表
│   │   ├── api_client.py               ← Server / 后端 API 客户端
│   │   ├── sse_client.py               ← SSE 长连接客户端
│   │   ├── heartbeat.py                ← 心跳发送器
│   │   └── log_uploader.py             ← 启动日志上传
│   │
│   ├── server/                         ← Kiosk Server（后端服务，可选部署）
│   │   ├── app.py                      ← Server 应用编排
│   │   ├── api.py                      ← HTTP API 路由
│   │   ├── services.py                 ← 业务服务注册表
│   │   ├── database.py                 ← 数据库连接与操作抽象
│   │   ├── updater.py                  ← 更新包管理与下发
│   │   ├── files.py                    ← 文件 / 资源下发
│   │   ├── sse.py                      ← SSE 连接管理
│   │   ├── heartbeat.py                ← 心跳接收与终端状态管理
│   │   ├── logs.py                     ← 日志接收与解析
│   │   └── panel/                      ← 管理面板
│   │       ├── app.py                  ← 面板 Web 服务
│   │       ├── routes.py               ← 面板 API 路由
│   │       └── static/                 ← 面板前端资源
│   │
│   ├── shared/                         ← Client / Server 共享组件
│   │   ├── config.py                   ← 配置加载
│   │   ├── protocol.py                 ← API 通信协议 / 数据模型
│   │   ├── security.py                 ← 安全基线
│   │   ├── slots.py                    ← 插槽注册与装配框架
│   │   └── logging_setup.py
│   │
│   ├── services/                       ← 框架级服务（Client 侧使用）
│   │   ├── scheduler.py                ← Poller / OneShotWorker
│   │   ├── screensaver.py              ← 屏保缓存与播放
│   │   ├── updater.py                  ← 终端在线更新（从 Server 拉取）
│   │   ├── download.py                 ← 安全下载
│   │   └── preflight.py                ← 启动检查
│   │
│   ├── peripherals/                    ← 外设抽象（**无内置实现**，Client 侧）
│   │   ├── base.py                     ← Provider 基类 + Device 模型
│   │   └── manager.py                  ← 并发探测 + 超时 + 热插拔
│   │
│   └── frontend/                       ← 框架默认前端（可选使用）
│       ├── index.html
│       ├── style.css
│       └── app.js
│
├── extensions/                         ← 扩展目录（业务方放置）
│   ├── client/                         ← Client 侧扩展
│   │   └── __init__.py
│   └── server/                         ← Server 侧扩展
│       └── __init__.py
│
├── packaging/
└── docs/
```

**关键变化：**
1. `client/` 包含终端运行时全部能力：窗口、Bridge、外设、API 客户端、SSE、心跳、日志上传
2. `server/` 是可选部署的后端服务，提供 API、数据库、更新、文件下发、SSE、心跳、日志、管理面板
3. `peripherals/` 只保留抽象，**不再内置任何外设实现**
4. `services/system_info.py` **删除**，改为 `SystemProbeRegistry` 插槽
5. 扩展目录按 `client/` 与 `server/` 分离，框架自动扫描对应侧

---

## 4. 核心机制详解

### 4.1 插槽统一抽象

所有插槽遵循同一套注册与装配规范：

```python
# src/kiosk/shared/slots.py

from typing import Callable, Dict, List, TypeVar, Generic

T = TypeVar("T")

class SlotRegistry(Generic[T]):
    """通用插槽注册表。"""
    
    def __init__(self, name: str):
        self._name = name
        self._items: Dict[str, T] = {}
    
    def register(self, key: str, item: T) -> None:
        """注册插槽项，同名覆盖。"""
        self._items[key] = item
    
    def get(self, key: str) -> T:
        return self._items.get(key)
    
    def all(self) -> Dict[str, T]:
        return dict(self._items)
    
    def __contains__(self, key: str) -> bool:
        return key in self._items


class SlotLoader:
    """插槽加载器，负责从扩展模块中收集注册项。"""
    
    @staticmethod
    def load(modules: list, hook_name: str, registry: SlotRegistry) -> None:
        for module in modules:
            hook = getattr(module, hook_name, None)
            if not hook:
                continue
            try:
                hook(registry)
            except Exception as exc:
                LOG.error("插槽加载失败 %s.%s: %s", module.__name__, hook_name, exc)
```

### 4.2 可配置的前端路径

```ini
[client]
; 前端资源路径（支持多个，用 ; 分隔）
ui_dir = /usr/share/kiosk-ui;/opt/myapp/frontend;/home/dev/my-project/dist

; 完整性清单（可选，增强安全）
integrity_manifest = /opt/myapp/frontend/MANIFEST.sha256
```

### 4.3 Client 本地命令与远程命令

Client 收到前端命令后，按以下优先级处理：

1. **本地命令**：由 Client 直接处理，不经过网络
   - `showKeyboard` / `hideKeyboard`：屏幕键盘
   - `requestExit`：退出 PIN 校验
   - `refresh`：刷新外设状态、系统信息（如果注册了 SystemProbe）
   - 业务方注册的本地命令（如直接操作本机外设）

2. **远程命令**：通过 `ApiClient` 调用后端接口

```python
# src/kiosk/client/commands.py

class CommandRegistry(SlotRegistry):
    """Client 本地命令插槽。"""


class CommandContext:
    def push(self, kind: str, payload) -> None: ...
    def run_async(self, name: str, func, then) -> None: ...
    
    @property
    def config(self): ...
    
    @property
    def api(self):
        """调用后端 Server / 业务 API。"""
        ...
    
    @property
    def peripherals(self):
        """访问本机外设管理器。"""
        ...
```

### 4.4 外设 Provider 插槽（Client 侧，无内置实现）

```python
# src/kiosk/peripherals/base.py

class Provider:
    kind = "device"
    label = "设备"
    
    def probe(self) -> List[Device]:
        raise NotImplementedError


# src/kiosk/peripherals/manager.py
class PeripheralManager:
    def __init__(self, providers: List[Provider] = None):
        self._providers = providers or []
```

业务方通过 **Client 侧扩展**注册外设：

```python
# extensions/client/my_hardware.py
from kiosk.peripherals.base import Provider, Device

class MyReader(Provider):
    kind = "my_reader"
    label = "我的读卡器"
    
    def probe(self):
        return [Device(kind=self.kind, name=self.label, status="ok")]

def register_providers(registry):
    registry.register("my_reader", MyReader())
```

### 4.5 系统信息采集插槽（SystemProbeRegistry）

框架**不再内置 SystemInfoCollector**。如果业务方需要展示系统负载、内存、网络等信息，通过插槽自行注册采集器：

```python
# src/kiosk/client/system_probe.py

class SystemProbe:
    """系统信息采集器基类。"""
    
    name = "probe"
    interval = 2.0  # 采集间隔（秒）
    
    def collect(self) -> dict:
        """返回采集数据，由框架推送给前端。"""
        raise NotImplementedError


class SystemProbeRegistry(SlotRegistry):
    """系统信息采集器插槽。"""
```

业务方注册示例：

```python
# extensions/client/my_system.py
from kiosk.client.system_probe import SystemProbe
import os

class LoadProbe(SystemProbe):
    name = "load"
    interval = 2.0
    
    def collect(self):
        load = os.getloadavg()[0] if hasattr(os, "getloadavg") else 0
        return {"load": round(load * 100 / os.cpu_count(), 1)}

def register_system_probes(registry):
    registry.register("load", LoadProbe())
```

框架启动时：
- 若注册了 SystemProbe，则按各自 `interval` 启动 Poller
- 采集结果通过 `bridge.push("system", payload)` 推送给前端
- 若未注册任何 SystemProbe，则**不推送 system 事件**，前端无需处理

### 4.6 屏保与更新插槽

屏保内容来源和更新来源均抽象为插槽，默认实现连接 Kiosk Server，业务方可替换：

```python
# src/kiosk/services/screensaver.py

class ScreensaverProvider:
    def fetch_playlist(self) -> list:
        """返回播放列表 [{type, url, sha256, caption}]"""
        raise NotImplementedError


class ServerScreensaverProvider(ScreensaverProvider):
    """默认实现：从 Kiosk Server 获取。"""
    def __init__(self, api_client):
        self._api = api_client
    
    def fetch_playlist(self):
        result = self._api.call("screensaver_playlist")
        return result.data.get("items", []) if result.ok else []


# src/kiosk/services/updater.py

class UpdateProvider:
    def check_update(self) -> dict:
        """返回 {version, url, sha256, size}"""
        raise NotImplementedError


class ServerUpdateProvider(UpdateProvider):
    """默认实现：从 Kiosk Server 检查更新。"""
    ...
```

业务方可通过扩展替换：

```python
# extensions/client/my_update.py

def register_update_provider(registry):
    registry.register("default", MyCustomUpdateProvider())
```

### 4.7 SSE 长连接与心跳

#### 4.7.1 SSE 连接

Client 与 Server 建立 SSE 长连接，用于 Server 主动推送：

```
Client                          Server
  │                               │
  │  GET /api/v1/events (SSE)     │
  │ ────────────────────────────► │
  │                               │── 保持连接
  │  event: update_available      │
  │  data: {version: "1.1.0"}     │
  │ ◄──────────────────────────── │
  │                               │
  │  event: config_changed        │
  │  data: {key: "value"}         │
  │ ◄──────────────────────────── │
```

Server 推送事件类型：

| 事件 | 说明 |
|------|------|
| `update_available` | 有新版本可用 |
| `config_changed` | 配置变更，Client 可重新加载 |
| `screensaver_updated` | 屏保播放列表更新 |
| `remote_command` | 远程命令（如刷新页面、重启终端） |
| `notice` | 公告通知 |

#### 4.7.2 心跳机制

Client 定期向 Server 发送心跳：

```
Client                          Server
  │                               │
  │  POST /api/v1/heartbeat       │
  │  {client_id, version, status} │
  │ ────────────────────────────► │
  │                               │── 更新终端状态
  │  {ok: true}                   │
  │ ◄──────────────────────────── │
```

心跳内容：

```json
{
  "client_id": "terminal-001",
  "version": "1.0.0",
  "timestamp": 1732444800,
  "status": "running",
  "uptime": 3600,
  "network": "online",
  "errors": []
}
```

Server 根据心跳判断终端状态：
- **在线**：最近 30 秒内收到心跳
- **离线**：超过 60 秒未收到心跳
- **异常**：心跳中携带错误信息

#### 4.7.3 日志上传与错误解析

Client 启动时将本地日志上传给 Server：

```
Client                          Server
  │                               │
  │  POST /api/v1/logs            │
  │  {client_id, log_type, lines} │
  │ ────────────────────────────► │
  │                               │── 解析错误、存储、告警
  │  {ok: true}                   │
  │ ◄──────────────────────────── │
```

**错误分类处理原则：**

| 错误类型 | 处理方 | 说明 |
|---------|--------|------|
| 断网错误 | **Client 自行报错** | 网络不可达时无法连接 Server，由 Client 在 UI 显示"网络连接失败" |
| 外设故障 | Client 本地提示 + 上报 Server | 本地显示"设备不可用"，同时通过心跳/日志上报 |
| 后端接口错误 | Server 记录 + Client 显示 | Server 返回错误，Client 显示给用户 |
| Client 程序崩溃 | Server 通过日志解析识别 | 启动日志中检测异常退出标记 |
| 更新失败 | Server 记录 + Client 显示 | 本地显示更新失败，日志上报 Server |

### 4.8 Server 管理面板

管理面板是 Server 的 Web UI，供运维人员监控终端状态：

```
┌─────────────────────────────────────────────────────────────┐
│                      Kiosk Server 管理面板                    │
│                                                             │
│  ┌─────────────┐  ┌─────────────┐  ┌─────────────┐         │
│  │ 终端总览     │  │ 在线状态     │  │ 版本分布     │         │
│  │ 共 50 台     │  │ 在线 48 台   │  │ v1.0.0: 30  │         │
│  │             │  │ 离线 2 台    │  │ v1.1.0: 20  │         │
│  └─────────────┘  └─────────────┘  └─────────────┘         │
│                                                             │
│  ┌─────────────────────────────────────────────────────┐   │
│  │ 终端列表                                             │   │
│  │  ID        状态    版本    最后心跳    错误数  操作   │   │
│  │  term-001  在线    1.0.0   10s 前      0      详情   │   │
│  │  term-002  离线    1.0.0   5 分钟前    3      详情   │   │
│  └─────────────────────────────────────────────────────┘   │
│                                                             │
│  ┌─────────────────────────────────────────────────────┐   │
│  │ 错误日志                                             │   │
│  │  [term-002] WebView 渲染进程崩溃，已自动恢复           │   │
│  │  [term-002] 外设 my_reader 探测超时                   │   │
│  └─────────────────────────────────────────────────────┘   │
└─────────────────────────────────────────────────────────────┘
```

面板功能：
- 终端列表与实时状态
- 终端详情（版本、心跳历史、外设状态、日志）
- 错误日志查询与统计
- 远程操作（刷新页面、重启终端、触发更新）
- 版本分布与更新进度

业务方可通过 `register_panel_pages()` 扩展自定义面板页面。

---

## 5. 配置文件参考（通用版）

### 5.1 Client 配置（终端）

```ini
[client]
; ---------- 前端资源 ----------
ui_dir = /usr/share/kiosk-ui;/opt/myapp/frontend
html_name = index.html
; integrity_manifest = /opt/myapp/frontend/MANIFEST.sha256

; ---------- 运行行为 ----------
allow_escape_exit = false
exit_pin = 123456
service_display_name = 公众服务终端

; ---------- 屏幕键盘 ----------
keyboard_mode = page
onboard_path = /usr/bin/onboard
onboard_height = 300
onboard_layout = Compact

; ---------- 后端连接 ----------
; http = 连接远程后端（业务方已有后端或 Kiosk Server）
; demo = 本地演示模式
backend_mode = http
backend_url = https://api.mycompany.com
backend_token =
backend_timeout = 4.0
backend_retries = 1

; ---------- Kiosk Server 协同（可选）----------
; 启用后自动建立 SSE 连接、发送心跳、上传日志
server_enabled = true
server_url = https://kiosk-server.mycompany.com
client_id = terminal-001
heartbeat_interval = 15               ; 心跳间隔（秒）
log_upload_on_start = true            ; 启动时上传日志
log_upload_lines = 500                ; 上传最近 N 行日志

; ---------- 业务接口（可选，简单场景可直接配置）----------
; endpoint.query_order = GET /api/v1/orders/{code}

; ---------- 扩展模块 ----------
extensions_dir = /opt/myapp/kiosk-extensions


[screensaver]
enabled = true
idle = 120
refresh = 21600
cache_dir = /var/cache/kiosk/screensaver
max_items = 30
max_mb = 512


[update]
enabled = true
check_interval = 21600
max_mb = 200
allow_http = false
cache_dir = /var/cache/kiosk/update


[logging]
level = INFO
file = /var/log/kiosk/kiosk.log
```

### 5.2 Server 配置（后端，可选）

```ini
[server]
listen_host = 0.0.0.0
listen_port = 8080

; 允许连接的 Client 地址白名单（CIDR 或 IP，用 ; 分隔）
allow_clients = 192.168.1.0/24;10.0.0.0/8

; API 访问令牌
api_token = my-secret-token

; 数据库连接
database_url = sqlite:///var/lib/kiosk/kiosk.db

; 更新包仓库路径
update_repo = /var/lib/kiosk/updates

; 文件资源仓库路径
file_repo = /var/lib/kiosk/files

; 日志存储路径
log_dir = /var/lib/kiosk/logs

; 管理面板
panel_enabled = true
panel_port = 8081
panel_token = admin-secret-token

; 业务方扩展根目录
extensions_dir = /opt/myapp/kiosk-extensions
```

---

## 6. 协议规范

### 6.1 前端 ↔ Client（Bridge 协议）

```json
// 前端 → Client
{ "cmd": "queryOrder", "data": { "code": "A1001" } }

// Client → 前端
{ "kind": "queryResult", "payload": { "ok": true, "data": {...} } }
{ "kind": "boot", "payload": { "version": "1.0.0", ... } }
{ "kind": "system", "payload": {...} }
{ "kind": "peripherals", "payload": [...] }
```

### 6.2 Client ↔ Server（HTTP API）

```json
// 业务请求
POST /api/v1/orders/query
Authorization: Bearer <token>
{ "code": "A1001" }

// 响应
{ "ok": true, "data": { ... }, "error": "" }
```

### 6.3 SSE 事件流

```
GET /api/v1/events?client_id=terminal-001
Authorization: Bearer <token>

event: connected
data: { "client_id": "terminal-001", "server_time": 1732444800 }

event: update_available
data: { "version": "1.1.0", "url": "...", "sha256": "..." }

event: remote_command
data: { "command": "reload" }
```

### 6.4 心跳协议

```json
POST /api/v1/heartbeat
Authorization: Bearer <token>

{
  "client_id": "terminal-001",
  "version": "1.0.0",
  "timestamp": 1732444800,
  "status": "running",
  "uptime": 3600,
  "network": "online",
  "peripherals": [
    {"kind": "my_reader", "status": "ok"}
  ],
  "errors": []
}
```

### 6.5 日志上传协议

```json
POST /api/v1/logs
Authorization: Bearer <token>

{
  "client_id": "terminal-001",
  "log_type": "startup",
  "timestamp": 1732444800,
  "lines": [
    "[2026-11-24 10:00:00] INFO  启动 kiosk client v1.0.0",
    "[2026-11-24 10:00:01] ERROR 外设 my_reader 初始化失败"
  ]
}
```

---

## 7. 扩展开发指南

### 7.1 最简场景：独立终端 + 只改配置

```ini
[client]
ui_dir = /opt/myapp/frontend
exit_pin = 888888
backend_mode = http
backend_url = https://api.mycompany.com
endpoint.query_order = GET /api/v1/orders/{code}
```

### 7.2 中等场景：自定义业务命令与后端接口

```python
# /opt/myapp/kiosk-extensions/client/myapp.py
from kiosk.client.commands import CommandContext
import logging

LOG = logging.getLogger("myapp")

def register_endpoints(registry):
    registry.register("query_order", ("GET", "/api/v1/orders/{code}"))

def cmd_query_order(data: dict, ctx: CommandContext) -> None:
    code = str(data.get("code", ""))[:32]
    if not code:
        ctx.push("queryResult", {"ok": False, "error": "请输入订单号"})
        return
    
    ctx.push("busy", {"action": "query"})
    
    def do_query():
        return ctx.api.call("query_order", params={"code": code})
    
    def on_done(result):
        ctx.push("queryResult", {
            "ok": result.ok,
            "data": result.data,
            "error": result.error,
        })
    
    ctx.run_async("query", do_query, on_done)

def register_client_commands(registry):
    registry.register("queryOrder", cmd_query_order)
```

### 7.3 高级场景：自定义外设 + 系统信息

```python
# /opt/myapp/kiosk-extensions/client/my_hardware.py
from kiosk.peripherals.base import Provider, Device
from kiosk.client.system_probe import SystemProbe
import serial
import os
import logging

LOG = logging.getLogger("myapp.hardware")

class QrScannerProvider(Provider):
    kind = "qr_scanner"
    label = "二维码扫描器"
    
    def __init__(self, port="/dev/ttyUSB0"):
        self._port = port
    
    def probe(self):
        try:
            ser = serial.Serial(self._port, baudrate=9600, timeout=0.5)
            ser.close()
            return [Device(kind=self.kind, name=self.label, status="ok", detail="就绪")]
        except Exception as exc:
            LOG.warning("扫描器探测失败: %s", exc)
            return self.unavailable(str(exc))
    
    def read_code(self, timeout=5.0):
        try:
            ser = serial.Serial(self._port, baudrate=9600, timeout=timeout)
            try:
                return ser.readline().decode("utf-8", errors="replace").strip() or None
            finally:
                ser.close()
        except Exception as exc:
            LOG.error("扫描器读取失败: %s", exc)
            return None


class CpuProbe(SystemProbe):
    name = "cpu"
    interval = 2.0
    
    def collect(self):
        load = os.getloadavg()[0] if hasattr(os, "getloadavg") else 0
        return {"cpu": round(load * 100 / os.cpu_count(), 1)}


_scanner = None

def register_providers(registry):
    global _scanner
    _scanner = QrScannerProvider()
    registry.register("qr_scanner", _scanner)

def register_system_probes(registry):
    registry.register("cpu", CpuProbe())

def cmd_scan_qr(data: dict, ctx) -> None:
    if not _scanner:
        ctx.push("scanResult", {"ok": False, "error": "扫描器未就绪"})
        return
    code = _scanner.read_code(timeout=10)
    if code:
        ctx.push("scanResult", {"ok": True, "data": {"code": code}})
    else:
        ctx.push("scanResult", {"ok": False, "error": "未读取到二维码"})

def register_client_commands(registry):
    registry.register("scanQr", cmd_scan_qr)
```

### 7.4 Server 侧扩展：业务 API + 数据库

```python
# /opt/myapp/kiosk-extensions/server/myapp_api.py
from kiosk.server.services import ServiceContext
import logging

LOG = logging.getLogger("myapp.server")

def api_query_order(payload: dict, ctx: ServiceContext) -> dict:
    code = str(payload.get("code", ""))[:32]
    if not code:
        return {"ok": False, "error": "订单号不能为空"}
    
    order = ctx.db.query_one(
        "SELECT code, status, amount FROM orders WHERE code = ?", code
    )
    if not order:
        return {"ok": False, "error": "订单不存在"}
    
    return {"ok": True, "data": dict(order)}

def register_services(registry):
    registry.register("query_order", api_query_order)
```

### 7.5 Server 侧扩展：自定义管理面板页面

```python
# /opt/myapp/kiosk-extensions/server/my_panel.py

def register_panel_pages(registry):
    registry.register("my_stats", {
        "title": "业务统计",
        "path": "/panel/my-stats",
        "handler": my_stats_handler,
    })

def my_stats_handler(request):
    # 返回自定义面板页面数据
    return {"total_orders": 1000, "today": 50}
```

---

## 8. 启动流程

### 8.1 Client 启动（显示终端）

```
python3 -m kiosk client --config /etc/kiosk/client.ini
│
├─ 1. harden_environment()
├─ 2. load_config()
├─ 3. discover_extensions(extensions_dir, side="client")
│     ├─ 加载外设 Provider
│     ├─ 加载本地命令
│     ├─ 加载后端接口端点
│     ├─ 加载系统信息 Probe（可选）
│     ├─ 加载屏保 Provider（可选）
│     └─ 加载更新 Provider（可选）
├─ 4. verify_assets()
├─ 5. 构建 Client 核心对象
│     ├─ CommandRegistry + 本地命令
│     ├─ EndpointRegistry + ApiClient
│     ├─ PeripheralManager(providers=...)
│     ├─ SystemProbeRegistry + Poller（如果注册了 Probe）
│     ├─ ScreensaverCache + ScreensaverProvider
│     └─ Updater + UpdateProvider
├─ 6. 如果 server_enabled=true
│     ├─ 启动 SSE 客户端，连接 server_url
│     ├─ 启动心跳发送器
│     └─ 上传启动日志
├─ 7. GI 命名空间锁定 + 导入 GTK/WebKit
├─ 8. KioskWindow.build()
├─ 9. Bridge.register()
├─10. window.show() + window.load()
├─11. load-changed(FINISHED)
│     ├─ 写入 /run/kiosk/ready
│     ├─ push("boot", ...)
│     └─ 推送外设状态、系统信息（如果注册了 Probe）
├─12. 启动轮询任务
└─13. Gtk.main()
```

### 8.2 Server 启动（后端服务，可选）

```
python3 -m kiosk server --config /etc/kiosk/server.ini
│
├─ 1. harden_environment()
├─ 2. load_config()
├─ 3. discover_extensions(extensions_dir, side="server")
│     ├─ 加载业务 API 服务
│     └─ 加载管理面板扩展页面
├─ 4. 初始化数据库连接
├─ 5. 初始化更新包仓库、文件资源仓库、日志存储
├─ 6. 构建 ServiceRegistry + HTTP API 路由
├─ 7. 启动 SSE 连接管理器
├─ 8. 启动心跳接收与终端状态管理
├─ 9. 启动日志接收与解析服务
├─10. 如果 panel_enabled=true，启动管理面板 Web 服务
└─11. 启动主 HTTP 服务，等待 Client 请求
```

---

## 9. 当前代码到通用框架的迁移路线

### Phase 1：配置化白名单与目录重构（1-2 天）

- [ ] `config.py`：`ALLOWED_UI_DIRS` 改为从 `ui_dir` 配置项解析（支持 `;` 分隔）
- [ ] `window.py`：`_uri_allowed()` 支持多目录匹配
- [ ] 目录重构：`ui/` → `client/`，新增 `server/`、`shared/`

### Phase 2：插槽框架与 Client 命令/端点注册表（2-3 天）

- [ ] 新增 `shared/slots.py`：`SlotRegistry` + `SlotLoader`
- [ ] 新增 `client/commands.py`：`CommandRegistry` + `CommandContext`
- [ ] 新增 `client/api_client.py`：`ApiClient` + `EndpointRegistry`
- [ ] 修改 `client/bridge.py`：业务命令走注册表

### Phase 3：外设插槽与系统信息插槽（2-3 天）

- [ ] 删除 `peripherals/printer.py`、`reader.py`、`scanner.py`
- [ ] 删除 `services/system_info.py`
- [ ] 新增 `client/system_probe.py`：`SystemProbe` + `SystemProbeRegistry`
- [ ] 修改 `peripherals/manager.py`：不再自动装配内置 Provider
- [ ] 新增 `shared/loader.py`：扩展自动发现

### Phase 4：Kiosk Server 基础框架（3-4 天）

- [ ] 新增 `server/app.py`、`server/api.py`：HTTP 服务与路由
- [ ] 新增 `server/services.py`：`ServiceRegistry` + `ServiceContext`
- [ ] 新增 `server/database.py`：数据库抽象
- [ ] 实现标准 API：health、update、screensaver、files

### Phase 5：SSE、心跳与日志（2-3 天）

- [ ] 新增 `client/sse_client.py`、`client/heartbeat.py`、`client/log_uploader.py`
- [ ] 新增 `server/sse.py`、`server/heartbeat.py`、`server/logs.py`
- [ ] 实现错误分类：断网错误 Client 本地处理，其他错误上报 Server

### Phase 6：管理面板（3-4 天）

- [ ] 新增 `server/panel/`：面板 Web 服务与前端页面
- [ ] 实现终端列表、状态监控、日志查看、远程操作
- [ ] 支持 `register_panel_pages()` 扩展

### Phase 7：更新与文件下发（2-3 天）

- [ ] 新增 `server/updater.py`、`server/files.py`
- [ ] 修改 Client 更新与屏保逻辑，支持从 Server 拉取

### Phase 8：文档 + 示例（1-2 天）

- [ ] 编写扩展开发教程
- [ ] 提供独立终端与终端 + Server 两套完整示例

**总估算**：16-24 天完成全部通用化改造，每一个 Phase 都可独立交付。

---

## 10. 安全基线（框架统一保障，业务方无法绕过）

### 10.1 通用安全机制

| 机制 | 代码位置 | 作用 |
|------|---------|------|
| PATH 收敛 | `shared/security.py::harden_environment()` | 固定 `SAFE_PATH` |
| 危险变量清除 | `shared/security.py::_DROP_ENV` | LD_PRELOAD / PYTHONPATH 等一律清除 |
| 可执行文件校验 | `shared/security.py::_trusted()` | 外部命令必须属主可信且不可被其他用户写 |
| 前端完整性校验 | `shared/config.py::verify_assets()` | 文件属主、权限、可选 SHA-256 清单 |
| 退出 PIN 常量时间比对 | `client/app.py` | `hmac.compare_digest`，失败锁定 |

### 10.2 Client 侧安全

| 机制 | 代码位置 | 作用 |
|------|---------|------|
| WebKitSettings 收紧 | `client/window.py` | 禁止顶层导航、模态弹窗、开发者扩展等 |
| 导航锁定 | `client/window.py` | 只放行 `ui_dir` 内的 `file://` |
| Bridge 白名单 | `client/bridge.py` | 只接受注册过的命令 |
| 命令速率限制 | `client/bridge.py` | 同一命令 0.25s 内重复触发丢弃 |
| 载荷约束 | `client/bridge.py` | JSON ≤ 4KB，必须是 dict |
| 退出即交还 greeter | `kiosk-session.sh` | 进程退出后 LightDM 回到登录界面 |
| 卡死自动恢复 | `kiosk-session.sh` | 60 秒未 ready 则 TERM→KILL |
| 渲染进程崩溃兜底 | `client/window.py` | 3 秒后自动重建页面 |
| 外设 Provider 隔离 | `peripherals/manager.py` | 单 Provider 超时/异常不影响整体 |

### 10.3 Server 侧安全

| 机制 | 代码位置 | 作用 |
|------|---------|------|
| Client IP 白名单 | `server/api.py` | `allow_clients` 限制可连接地址 |
| API 令牌校验 | `server/api.py` | `api_token` 防止未授权访问 |
| SSE 连接认证 | `server/sse.py` | 建立 SSE 前校验 token 与 client_id |
| 请求速率限制 | `server/api.py` | 单 Client 请求频率限制 |
| 更新包校验 | `server/updater.py` | SHA-256 校验 + 包名/版本/架构校验 |
| 文件路径校验 | `server/files.py` | 防止路径穿越 |
| 管理面板认证 | `server/panel/` | `panel_token` 保护面板访问 |

**扩展安全注意**：
- 扩展代码在宿主进程内运行，**只允许管理员放置**（目录权限 0750，属主 root）
- 框架在 `discover_extensions()` 中校验目录权限，不安全时拒绝加载
- 扩展调用外部命令必须通过 `shared/security.py::run()` / `spawn()`

---

## 11. 与当前代码的映射表

| 当前文件 | 通用化后位置 | 变化说明 |
|---------|-------------|---------|
| `src/kiosk/app.py` | `client/app.py` | 保留 Client 编排 |
| `src/kiosk/bridge.py` | `client/bridge.py` | 保留，业务命令改走注册表 |
| `src/kiosk/config.py` | `shared/config.py` | 支持多 ui_dir、Server 配置 |
| `src/kiosk/security.py` | `shared/security.py` | 不变 |
| `src/kiosk/ui/window.py` | `client/window.py` | 重命名 |
| `src/kiosk/ui/keyboard.py` | `client/keyboard.py` | 重命名 |
| `src/kiosk/services/backend/client.py` | `client/api_client.py` | `ENDPOINTS` 改为 `EndpointRegistry` |
| `src/kiosk/services/peripherals/base.py` | `peripherals/base.py` | 保留 |
| `src/kiosk/services/peripherals/manager.py` | `peripherals/manager.py` | 移除内置 Provider 自动装配 |
| `src/kiosk/services/peripherals/printer.py` | **删除** | 由业务方 Client 扩展提供 |
| `src/kiosk/services/peripherals/reader.py` | **删除** | 由业务方 Client 扩展提供 |
| `src/kiosk/services/peripherals/scanner.py` | **删除** | 由业务方 Client 扩展提供 |
| `src/kiosk/services/system_info.py` | **删除** | 改为 `SystemProbeRegistry` 插槽 |
| `src/kiosk/services/scheduler.py` | `services/scheduler.py` | 保留 |
| `src/kiosk/services/screensaver.py` | `services/screensaver.py` | 保留，Provider 插槽化 |
| `src/kiosk/services/updater.py` | `services/updater.py` | 保留，Provider 插槽化 |
| — | `shared/slots.py`（新增） | 插槽统一抽象 |
| — | `shared/loader.py`（新增） | 扩展自动发现 |
| — | `shared/protocol.py`（新增） | API 数据模型 |
| — | `client/commands.py`（新增） | Client 本地命令插槽 |
| — | `client/system_probe.py`（新增） | 系统信息采集插槽 |
| — | `client/sse_client.py`（新增） | SSE 客户端 |
| — | `client/heartbeat.py`（新增） | 心跳发送器 |
| — | `client/log_uploader.py`（新增） | 日志上传 |
| — | `server/app.py`（新增） | Server 编排 |
| — | `server/api.py`（新增） | HTTP API 路由 |
| — | `server/services.py`（新增） | Server 业务服务插槽 |
| — | `server/database.py`（新增） | 数据库抽象 |
| — | `server/updater.py`（新增） | 更新包管理与下发 |
| — | `server/files.py`（新增） | 文件资源下发 |
| — | `server/sse.py`（新增） | SSE 连接管理 |
| — | `server/heartbeat.py`（新增） | 心跳接收与状态管理 |
| — | `server/logs.py`（新增） | 日志接收与解析 |
| — | `server/panel/`（新增） | 管理面板 |
| — | `extensions/client/`、`extensions/server/`（新增） | 业务方扩展 |

---

## 12. 总结

通用化改造的核心是**全插槽化 + 明确终端与后端职责**：

```
┌─────────────────────────────────────────────────────────────┐
│                   Kiosk Client（显示终端）                    │
│                                                             │
│   ┌──────────┐  ┌──────────┐  ┌──────────┐  ┌──────────┐   │
│   │  前端插槽 │  │  命令插槽 │  │ 外设插槽 │  │ 系统信息 │   │
│   │ ui_dir   │  │ Command  │  │ Provider │  │  Probe   │   │
│   │(多路径)  │  │ Registry │  │ Registry │  │ Registry │   │
│   └──────────┘  └──────────┘  └──────────┘  └──────────┘   │
│                                                             │
│   ┌──────────┐  ┌──────────┐  ┌──────────┐                 │
│   │ 后端插槽 │  │ 屏保插槽 │  │ 更新插槽 │                 │
│   │ Endpoint │  │Screensaver│  │ Update   │                 │
│   │ Registry │  │ Provider  │  │ Provider │                 │
│   └──────────┘  └──────────┘  └──────────┘                 │
│                                                             │
│   ┌─────────────────────────────────────────────────────┐   │
│   │              扩展目录 extensions/client               │   │
│   └─────────────────────────────────────────────────────┘   │
└─────────────────────────────────────────────────────────────┘
                              │
                              │ HTTP API + SSE + 心跳 + 日志
                              ▼
┌─────────────────────────────────────────────────────────────┐
│              Kiosk Server / 业务后端（可选）                  │
│                                                             │
│   ┌──────────┐  ┌──────────┐  ┌──────────┐  ┌──────────┐   │
│   │  API 插槽 │  │  更新插槽 │  │ 文件插槽 │  │  DB 插槽 │   │
│   │ Service  │  │ Updater  │  │  Files   │  │ Database │   │
│   │ Registry │  │          │  │          │  │          │   │
│   └──────────┘  └──────────┘  └──────────┘  └──────────┘   │
│                                                             │
│   ┌──────────┐  ┌──────────┐  ┌──────────┐                 │
│   │ SSE 管理 │  │ 心跳管理 │  │ 日志解析 │                 │
│   │          │  │          │  │          │                 │
│   └──────────┘  └──────────┘  └──────────┘                 │
│                                                             │
│   ┌─────────────────────────────────────────────────────┐   │
│   │              管理面板（终端监控 / 日志 / 远程操作）      │   │
│   └─────────────────────────────────────────────────────┘   │
│                                                             │
│   ┌─────────────────────────────────────────────────────┐   │
│   │              扩展目录 extensions/server               │   │
│   └─────────────────────────────────────────────────────┘   │
└─────────────────────────────────────────────────────────────┘
```

业务方接入框架的**三种复杂度**：

| 复杂度 | 业务方需要做的 | 部署形态 | 工作量 |
|-------|---------------|---------|-------|
| L1 最简 | 写前端 HTML/JS + 改 config.ini | 独立终端 + 已有后端 | 1-3 天 |
| L2 中等 | 写前端 + Client 扩展（命令 + 接口 + 外设） | 独立终端 + 已有后端 | 3-7 天 |
| L3 高级 | 写前端 + Client 扩展 + Server 扩展（API + DB + 面板） | 终端 + Kiosk Server | 1-2 周 |

框架升级时**只需替换 `src/kiosk/` 目录**，业务方的 `extensions/` 和前端代码完全不受影响。
