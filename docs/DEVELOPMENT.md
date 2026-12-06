# LightDM-Based Kiosk Runtime Framework：架构与二次开发指南

本文合并了架构、插槽模板、消息通道与 AI 辅助开发说明。
部署与运维见 [INSTALL.md](INSTALL.md)，AI 编码约束见 [AGENTS.md](../AGENTS.md)。

---

## 1. 定位与目录

| 模块 | 负责 | 不负责 |
| --- | --- | --- |
| Client | 界面渲染、本机外设、退出 PIN、SSE/心跳/日志、频道注册 | 业务数据、数据库 |
| Server | 业务 API、数据库、更新/文件下发、心跳/日志、接入审批、管理面板 | 界面渲染、终端设备 |
| extensions/ | 页面、接口、数据库、外设、后台任务、面板页 | 框架核心逻辑 |

```
src/kiosk/
├── __main__.py        client / server / preflight / scaffold
├── scaffold.py        插槽脚手架
├── client/            窗口、Bridge、命令、API、SSE、心跳、频道
├── server/            运行时、API、通道、服务、DB、SSE、更新、文件、日志、面板
├── shared/            配置、协议、插槽、模板、扩展加载、安全、日志
├── services/          屏保、更新、下载、调度、启动检查
├── peripherals/       外设 Provider 基类与探测（无内置实现）
└── frontend/          默认前端页面
extensions/client|server  业务扩展，自动扫描 *.py
packaging/            deb 内容与 LightDM/Xorg/systemd 配置
```

框架核心 `src/kiosk/` 只提供稳定底座；业务升级时替换核心不影响 `extensions/`。

---

## 2. 运行模式

### 2.1 独立终端

Client 直接连接业务方已有后端：`[backend] mode = http`，接口由
`endpoint.<name>` 配置或 `register_endpoints()` 注册。

### 2.2 终端 + Kiosk Server

`[client] server_enabled = true`、`server_url = http://<server>:8080`。
Client 使用 Server 的业务 API，并建立心跳、日志上传与 SSE。
Server 可选启用管理面板（默认 `:8081`）。

---

## 3. 插槽模板

### 3.1 注册表与唯一 logger

- `SlotRegistry`：通用“名字 → 对象”注册表，兼容旧扩展钩子。
- `TemplateRegistry`：只接收 `SlotTemplate`，自动补齐 `template_id`、
  校验所属侧，并提供 `describe()` 与 `dispatch()`。

每个模板有唯一 `template_id` 和唯一 logger：

```
kiosk.slot.<template_id>
```

消息常量定义在 `src/kiosk/shared/templates.py` 的 `MSG_*`。

### 3.2 模板表

| kind | 侧 | 基类 | 关键方法 | 消息类型 |
| --- | --- | --- | --- | --- |
| frontend | client | `FrontendSlot` | `update` / `on_message` | `frontend.update/command/event` |
| screensaver | client | `ScreenSaverSlot` | `fetch_playlist` | `screensaver.update/play/stop` |
| peripheral | client | `PeripheralSlot` | `probe` | `peripheral.update/event/command` |
| process | server | `ProcessSlot` | `run` | `process.update/command/status` |
| api | server | `ApiSlot` | `call` | `api.call/result/push` |
| db | server | `DatabaseSlot` | `schema` / `migrate` | `db.query/execute/migrate` |
| panel | server | `PanelSlot` | `panel` | `panel.update/action` |
| publish | server | `PublishSlot` | `publish` / `broadcast` | `publish.event/broadcast` |
| channel | 双方 | 框架内置 | `MessageChannelManager` | `channel.register/approved/denied/revoked/key/publish` |

### 3.3 编写与注册

```python
# extensions/client/my_page.py
from kiosk.shared.templates import FrontendSlot

class MyPageSlot(FrontendSlot):
    kind = "frontend"
    template_id = "my_page"
    description = "我的页面"

    def update(self, payload, ctx=None):
        self.logger.info("收到更新: %s", sorted((payload or {}).keys()))
        return payload

    def on_message(self, message):
        self.logger.info("页面命令: %s", message.type)
        return {"ok": True}

def register_slot_templates(registry):
    registry.register("my_page", MyPageSlot())
```

要点：

- `template_id` 只允许小写字母、数字、下划线、点、连字符。
- 使用 `self.logger`，不要另建业务 logger。
- `api` 模板同时实现 `register_services` 暴露 HTTP 接口。
- `panel` 模板同时实现 `register_panel_pages` 注册面板入口。
- `probe()` 永远返回列表、不抛异常；设备不可用时返回空列表。

### 3.4 扩展钩子

| 侧 | 钩子 | 注册对象 |
| --- | --- | --- |
| Client | `register_client_commands` | 本地命令 |
| Client | `register_endpoints` | API 端点 |
| Client | `register_providers` | 外设 Provider |
| Client | `register_system_probes` | 系统信息采集 |
| Client | `register_screensaver_provider` | 屏保来源 |
| Client | `register_update_provider` | 更新来源 |
| 两侧 | `register_slot_templates` | 插槽模板 |
| Server | `register_services` | HTTP 业务服务 |
| Server | `register_database` | 数据库实现 |
| Server | `register_panel_pages` | 面板页面 |

扩展目录属主必须是 root 或当前用户，且不允许组/其他用户写入；
单个扩展导入失败只记录日志，不阻塞启动。

### 3.5 脚手架

```bash
python3 -m kiosk scaffold --list
python3 -m kiosk scaffold frontend my_page
python3 -m kiosk scaffold api orders
python3 -m kiosk scaffold db orders_table
```

默认生成到仓库 `extensions/client|server/`；安装环境回退到 `/usr/lib/kiosk/extensions`。
默认不覆盖同名文件（`--force`），`--print` 只输出不落盘。

模板目录接口：

```bash
curl -s http://127.0.0.1:8080/api/v1/slots | python3 -m json.tool
```

---

## 4. Client 运行时

启动顺序：

```
harden_environment → 读取配置 → 扫描扩展 → 校验前端资源
→ 检查 DISPLAY → 构建 GTK/WebKit 窗口 → 注册 Bridge
→ 启动轮询（系统/外设/后端/屏保/更新）
→ 启动 Server 协同（日志上传、心跳、频道注册 → SSE）
→ 写 /run/kiosk/ready → Gtk.main()
```

关键约束：

- 前端只允许加载 `ui_dir` 内的 `file://`；导航被锁定。
- Bridge 只接受已注册命令，载荷必须是 ≤4KB 的 JSON 对象，同命令 0.25s 内去重。
- 内置命令：`showKeyboard`、`hideKeyboard`、`refresh`、`requestExit`、`recognizeStroke`。
- 退出 PIN 只保存在进程内；连续失败锁定，成功后退出并把界面交还 LightDM。
- 屏保媒体只允许 https 或本机回环 http，必须带 SHA-256，先缓存再以 `file://` 播放。
- 更新只在版本更高时执行：下载 → SHA-256 → `dpkg-deb` 元数据校验 → 托管安装。

Bridge 的 world 隔离：当前注册在默认 world（`world=None`），通过命令白名单、
速率限制、载荷约束与导航锁定做等效加固。升级 WebKitGTK ≥ 2.40 并验证跨 world
通信后，可改为 `world="kiosk"`。

---

## 5. Server 运行时

启动顺序：

```
harden_environment → 读取配置 → 扫描扩展
→ 注册业务服务 / 数据库 / 面板页 / 插槽模板
→ 构建 SQLite（或扩展数据库）→ 更新库、文件库、日志库
→ 终端状态、SSE 广播、消息通道 → HTTP API + 管理面板
```

主要接口：

| 接口 | 说明 |
| --- | --- |
| `GET /api/v1/health` | 健康检查（含终端、SSE、频道统计） |
| `GET /api/v1/update`、`GET /api/v1/update/package/<file>` | 更新信息与包下载 |
| `GET /api/v1/screensaver` | 屏保播放列表 |
| `GET /api/v1/files/<path>` | 文件/媒体下发 |
| `POST /api/v1/heartbeat` | 终端心跳 |
| `POST /api/v1/logs` | 终端日志上传 |
| `GET /api/v1/events` | SSE 长连接 |
| `POST /api/v1/channel/register` | 终端申请接入 |
| `GET/POST /api/v1/channel/status` | 查询状态（不返回密钥） |
| `POST /api/v1/channel/key` | 交换频道密钥 |
| `GET /api/v1/slots` | 已注册模板与模板目录 |

配置 `api_token` 时所有接口要求 Bearer 令牌；`allow_clients` 可限制来源网段。

管理面板接口：

- `GET /panel/api/overview`、`/terminals`、`/errors`、`/channels`
- `POST /panel/api/terminals/<id>/command`（仅 `reload` / `restart`）
- `POST /panel/api/update/trigger`
- `POST /panel/api/channels/<id>/approve|deny|revoke`

设置 `panel_token` 时必须携带令牌；未设置时仅允许本机访问。

---

## 6. Client 与 Server 通信

### 6.1 心跳

Client 按 `heartbeat_interval` 发送 `POST /api/v1/heartbeat`，内容包含版本、
运行状态、后端模式、Server/频道状态、外设摘要与最近错误。
Server 以 `heartbeat_timeout` 判断在线/离线。

### 6.2 SSE

`GET /api/v1/events?client_id=...`，频道凭据通过请求头：

```
X-Channel-Id: ch-xxxx
X-Channel-Key: <message key>
```

事件：`connected`、`update_available`、`config_changed`、
`screensaver_updated`、`remote_command`、`notice`、
`channel_approved`、`channel_denied`、`channel_revoked`。
远程命令仅接受 `reload` / `restart`。

### 6.3 首次订阅

```
Client                          Server
  │ POST /channel/register        │
  │ ────────────────────────────► │  auto    → 立即批准
  │                               │  approve → 等待管理员
  │                               │  deny    → 直接拒绝
  │ ◄──────────────────────────── │
  │ 管理员在面板批准（approve）      │  分配 channel_id
  │ POST /channel/key             │
  │ ────────────────────────────► │
  │ ◄──── message_key ─────────── │
  │ GET /events + 频道请求头        │
  │ ────────────────────────────► │
  │ ◄──── SSE publish ─────────── │
```

| `channel_mode` | 行为 |
| --- | --- |
| `off` | 不校验频道，兼容旧客户端 |
| `auto`（默认） | 注册即批准，自动获取密钥 |
| `approve` | 必须管理员在面板批准 |
| `deny` | 拒绝全部终端 |

频道记录保存在 Server 内存：重启后 `auto` 模式自动恢复，`approve` 模式需重新批准。
旧 Server 没有接入接口时，Client 收到 404 自动回退到无频道模式。

### 6.4 日志

Client 启动与退出时上传最近日志；Server 按终端写入
`/var/lib/kiosk/logs/<client_id>.log`，并识别 ERROR/CRITICAL/Traceback 供面板展示。

---

## 7. 安全基线

| 机制 | 位置 |
| --- | --- |
| PATH 收敛、危险环境变量清除、可执行文件属主校验 | `shared/security.py` |
| 前端资源属主/权限/完整性清单校验 | `shared/config.py`、`client/app.py` |
| WebView 设置收紧、导航锁定、崩溃重载 | `client/window.py` |
| Bridge 命令白名单、速率限制、载荷约束 | `client/bridge.py` |
| 退出 PIN 常量时间比较与失败锁定 | `client/app.py` |
| 更新包 SHA-256、包名/版本/架构校验 | `services/download.py`、`services/updater.py` |
| API 令牌、来源网段、SSE 鉴权 | `server/api.py` |
| 频道密钥常量时间比较、推送闸门 | `server/channel.py` |
| 文件路径校验、面板令牌/本机限制 | `server/files.py`、`server/panel/app.py` |

---

## 8. AI 辅助开发

### 8.1 开始前让 AI 读

1. [AGENTS.md](../AGENTS.md)：工程边界与硬性规则
2. 本文：架构、模板、通道
3. [prompts/](../prompts/README.md)：可复制提示词

标准开场：

```text
你在维护 UOS-Kiosk-Mode 工程。先阅读 AGENTS.md、docs/DEVELOPMENT.md 和 prompts/README.md。

要求：
1. 业务代码只放 extensions/，不修改 src/kiosk/ 的框架逻辑；
2. 使用插槽模板，声明唯一 template_id，使用模板 logger；
3. 中文注释解释“为什么”；不引入新依赖；
4. 断网/无数据/设备故障必须有兜底；
5. 交付时列出修改文件、验证命令、验收标准、回滚方式。

我的需求：<描述业务>
```

### 8.2 需求六要素

1. 使用者：办事群众 / 窗口人员 / 运维
2. 界面位置：终端页面 / 管理面板 / 后台任务
3. 数据来源：已有接口 / 新数据库表 / 本地文件 / 外设
4. 操作流程：看到什么 → 点什么 → 系统做什么 → 返回什么
5. 异常兜底：断网、无数据、设备故障时如何提示
6. 验收标准：2-3 条可观察、可复现的结果

### 8.3 工作流

1. 复制 `prompts/` 中的模板并填写需求。
2. 让 AI 先输出“改哪些文件、选哪些模板、接口契约”。
3. 确认方案后再写代码。
4. 让 AI 按 AGENTS.md 的验收清单自查。
5. 执行验证命令；失败时提供完整报错与复现步骤。

一次只做一个模板或一个接口，便于回滚。

### 8.4 验证

```bash
python3 -m compileall -q src/kiosk
node --check src/kiosk/frontend/app.js
PYTHONPATH=src python3 -m unittest discover -s tests -v

PYTHONPATH=src python3 -m kiosk client --self-test \
    --ui-dir src/kiosk/frontend --config packaging/etc/kiosk/config.ini

PYTHONPATH=src python3 -m kiosk server --demo --port 8080
curl -s http://127.0.0.1:8080/api/v1/slots | python3 -m json.tool

# 全部插槽模板可用性演示（无需 GUI / 网络）
python3 examples/slot_template_demo.py
```

### 8.5 验收与常见问题

- [ ] 业务代码全在 `extensions/`，未改框架核心
- [ ] 使用正确模板，`template_id` 唯一
- [ ] 使用 `self.logger`，无敏感信息
- [ ] 断网/无数据/设备故障有兜底
- [ ] 新接口受 `api_token` 保护，SQL 参数化
- [ ] 配置样例与文档已同步
- [ ] 给出验证命令、预期输出与回滚方式

| 现象 | 原因 | 处理 |
| --- | --- | --- |
| 扩展不生效 | 放错 `client/` / `server/` | 用脚手架重新生成 |
| 终端一直“待审批” | Server 为 `approve` 模式 | 在管理面板批准 |
| SSE 403 | 密钥失效或频道被吊销 | 重新批准后重启终端 |
| 接口 404 | 未实现 `register_services` 或路径不符 | 检查注册与 `/api/v1/slots` |
| 日志找不到业务 | 用了自建 logger | 改用 `self.logger`，过滤 `kiosk.slot.<id>` |

---

## 9. 兼容与限制

1. 频道审批记录不落库，Server 重启后重新注册/审批。
2. 外设无内置实现，必须由业务扩展注册。
3. 页内键盘只覆盖 ASCII/数字/符号；中文输入依赖 `onboard`。
4. pre-login 以 root 运行，这是 LightDM `display-setup-script` 的固有约束。
5. 旧配置缺键不影响启动；未知键被忽略。
