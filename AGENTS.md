# AGENTS.md — 给 AI 编码助手的工程说明书

本工程是 **LightDM-Based Kiosk Runtime Framework**（包名 `kiosk-suite`），
面向统信 UOS / 麒麟等国产系统：
Client（显示终端）+ 可选 Kiosk Server（后端服务）+ 插槽模板扩展 + 首次订阅消息通道。

用户可能是“不熟悉 Python 的业务人员”，会通过自然语言让你改代码。
你的首要任务不是“写最多代码”，而是**按既有约定把需求落到正确的位置**。

---

## 1. 开始之前必须阅读

1. `docs/DEVELOPMENT.md`：架构、插槽模板、消息通道与 AI 辅助开发
2. `docs/INSTALL.md`：安装与运维
3. `prompts/README.md`：可直接复用的提示词模板

---

## 2. 架构速记

```
kiosk client ── heartbeat ──► kiosk server
kiosk client ── subscribe ──► kiosk server        （首次订阅：register → 审批 → 密钥）
kiosk client ◄── SSE publish ─ kiosk server

Client 侧插槽：frontend / screensaver / peripheral
Server 侧插槽：process / api / db / panel / publish
消息通道：MessageChannelManager（审批、密钥、推送）
每个插槽模板都有唯一 logger：kiosk.slot.<template_id>
```

---

## 3. 硬性规则（违反即返工）

1. **业务代码只放 `extensions/client/` 或 `extensions/server/`**。
   除非用户明确要求改框架，否则不要修改 `src/kiosk/` 的业务无关逻辑。
   新增通用能力（例如新的消息类型、模板基类）可以改 `src/kiosk/shared/templates.py`，
   但必须同步 `docs/DEVELOPMENT.md` 与 `shared/templates.py` 的 `MSG_*` 常量。
2. **先选插槽模板再写代码**。每个模板：
   - 有唯一 `template_id`（小写字母/数字/下划线/点/连字符）；
   - 有唯一 logger `kiosk.slot.<template_id>`，使用 `self.logger`；
   - 通过 `register_slot_templates(registry)` 注册。
3. **不要削弱安全基线**：
   - 不改 `shared/security.py` 的 PATH 收敛；
   - 不在前端使用 `innerHTML`；
   - 不把令牌、密钥、卡号原文写进日志或页面；
   - 新接口默认走现有 `api_token` 校验，不新增“无鉴权后门”。
4. **不引入新第三方依赖**，除非用户明确同意并说明安装方式。
5. **注释写“为什么”**：新增代码使用中文注释，解释设计取舍、边界与异常处理。
6. **保持离线可用**：网络/后端/外设故障时，终端必须继续营业，页面给可理解提示。
7. **配置向后兼容**：新增配置键必须有默认值；旧配置缺键不能导致启动失败。

---

## 4. 目录边界

| 目录 | 放什么 | 不要放什么 |
| --- | --- | --- |
| `src/kiosk/client/` | 终端运行时（窗口、Bridge、SSE、心跳、频道注册） | 业务页面/业务接口 |
| `src/kiosk/server/` | 后端运行时（API、DB、SSE、接入审批、面板） | 终端 UI/外设实现 |
| `src/kiosk/shared/` | 配置、协议、插槽、模板、日志、安全 | 业务逻辑 |
| `src/kiosk/services/` | 框架级服务（屏保、更新、调度、自检） | 某个客户专属流程 |
| `extensions/client/*.py` | 前端/屏保/外设/命令/端点扩展 | 数据库/后端接口 |
| `extensions/server/*.py` | 接口/数据库/后台处理/面板/发布扩展 | 终端 UI |
| `docs/`、`prompts/`、`.trae/` | 文档、提示词、AI 规则与技能 | 运行时代码 |

---

## 5. 插槽模板速查

| kind | 侧 | 基类 | 必写方法 | 说明 |
| --- | --- | --- | --- | --- |
| `frontend` | client | `FrontendSlot` | `update` / `on_message` | 页面数据与命令 |
| `screensaver` | client | `ScreenSaverSlot` | `fetch_playlist` | 播放列表 |
| `peripheral` | client | `PeripheralSlot` | `probe` | 本机设备 |
| `process` | server | `ProcessSlot` | `run` | 后台任务 |
| `api` | server | `ApiSlot` | `call` + `register_services` | HTTP 接口 |
| `db` | server | `DatabaseSlot` | `schema` | 建表/迁移 |
| `panel` | server | `PanelSlot` | `panel` + `register_panel_pages` | 管理面板 |
| `publish` | server | `PublishSlot` | `publish` / `broadcast` | 推送 |

消息类型定义在 `src/kiosk/shared/templates.py` 的 `MSG_*` 常量，
完整列表见 `docs/DEVELOPMENT.md` 第 3 节。

---

## 6. 首次订阅 / 消息通道

流程：`register → 管理员审批 → allocate channel → exchange message key → SSE publish`。

- Client 实现：`src/kiosk/client/channel.py`（后台注册器）。
- Server 实现：`src/kiosk/server/channel.py`（`MessageChannelManager`）。
- 模式：`[server] channel_mode = off|auto|approve|deny`，默认 `auto`。
- 管理面板：`/panel/api/channels`，支持 approve / deny / revoke。
- 密钥只通过 `/api/v1/channel/key` 返回；`status` 与面板永远不返回密钥。
- 旧 Server 没有接入接口时，Client 收到 404 会自动回退兼容模式，**不要删除这个回退**。

---

## 7. 常见任务的标准做法

### 7.1 新增业务页面

1. `python3 -m kiosk scaffold frontend <名字>` 生成 `extensions/client/<名字>.py`。
2. 在 `update()` 里组装页面数据；必要时在 `on_message()` 处理页面命令。
3. 前端页面通过 Bridge 发送命令；不要直接访问外网或执行任意脚本。
4. 验证：启动 Client，页面收到数据；断网时页面不白屏。

### 7.2 新增接口 + 数据库

1. `python3 -m kiosk scaffold db <表名>`，在 `schema()` 写幂等建表 SQL。
2. `python3 -m kiosk scaffold api <接口名>`，在 `call()` 里用 `ctx.db` 查询。
3. 确认 `register_services` 的 method/path 与 Client 端点配置一致。
4. 验证：`curl -H "Authorization: Bearer <token>" ...` 返回标准 `{ok,data,error}`。

### 7.3 新增外设

1. `python3 -m kiosk scaffold peripheral <设备名>`。
2. `probe()` 永远返回列表，不抛异常；设备不可用返回空列表。
3. 耗时操作放后台线程，不要阻塞主循环。
4. 验证：拔掉设备后页面显示“设备不可用”，插回后自动恢复。

### 7.4 新增屏保来源

1. `python3 -m kiosk scaffold screensaver <名字>`。
2. `fetch_playlist()` 返回 `{items:[{type,url,sha256,caption}]}`。
3. 媒体必须 https 或本机回环 http，且带 SHA-256。
4. 验证：断网后仍能播放本地缓存。

### 7.5 新增管理面板页面

1. `python3 -m kiosk scaffold panel <名字>`。
2. `panel(runtime)` 返回 JSON；`register_panel_pages` 注册入口。
3. 面板前端只展示，不做业务判断；危险操作必须有后端校验。

---

## 8. 命令速查

```bash
# 模板列表
python3 -m kiosk scaffold --list

# 语法检查
python3 -m compileall -q src/kiosk
node --check src/kiosk/frontend/app.js

# 单元测试
PYTHONPATH=src python3 -m unittest discover -s tests -v

# 无图形自检
PYTHONPATH=src python3 -m kiosk client --self-test \
    --ui-dir src/kiosk/frontend --config packaging/etc/kiosk/config.ini

# 演示 Server
PYTHONPATH=src python3 -m kiosk server --demo --port 8080

# 插槽目录
curl -s http://127.0.0.1:8080/api/v1/slots | python3 -m json.tool

# 全部插槽模板可用性演示
python3 examples/slot_template_demo.py
```

---

## 9. 交付前自查（逐条回答）

- [ ] 改动是否只在允许的目录？
- [ ] 是否使用插槽模板并声明唯一 `template_id`？
- [ ] 是否使用模板 logger，且没有泄露敏感信息？
- [ ] 断网/无数据/设备故障是否有兜底？
- [ ] 新接口是否受 `api_token` 保护？
- [ ] 配置样例与文档是否同步？
- [ ] 是否给出验证命令、预期输出与回滚方式？

---

## 10. 明确禁止

- 禁止把密钥、令牌、卡号原文、密码写入日志或页面。
- 禁止在前端拼 HTML 字符串（只用 `textContent`）。
- 禁止绕过 Pin / 退出校验 / 导航锁定等安全机制。
- 禁止为了让演示通过而硬编码生产数据或关闭错误处理。
- 禁止在未征得用户同意时删除既有扩展、配置或兼容逻辑。
