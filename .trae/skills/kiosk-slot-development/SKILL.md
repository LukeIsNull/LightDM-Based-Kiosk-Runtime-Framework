---
name: kiosk-slot-development
description: 在 UOS-Kiosk-Mode 工程中新增或修改插槽模板、业务扩展、首次订阅/消息通道时使用。当用户用自然语言描述“加一个页面/接口/数据库表/外设/屏保/后台任务/面板页面/推送”时，先用本技能选模板，再生成 extensions 代码并给出验证与回滚步骤。
---

# 插槽模板开发技能

## 何时使用

用户提出以下任一需求时：

- 终端页面要显示/提交业务数据
- 新增或修改后端 HTTP 接口
- 新增数据库表、查询、写入
- 接入扫码枪、读卡器、打印机等外设
- 增加屏保内容来源
- 增加定时/后台处理任务
- 管理面板增加统计或操作页
- 向终端推送公告/事件
- 终端接入审批、频道密钥、SSE 连不上

## 第一步：确认需求六要素

在写代码前，先向用户确认（缺少时按合理默认值并在回复中说明）：

1. 使用者是谁（群众/窗口人员/运维）
2. 界面位置（终端页面/管理面板/后台）
3. 数据来源（已有接口/新表/本地文件/外设）
4. 操作流程（看到什么 → 点什么 → 返回什么）
5. 异常兜底（断网/无数据/设备故障）
6. 验收标准（可观察、可复现）

## 第二步：选模板

| 需求 | kind | 基类 | 生成命令 |
| --- | --- | --- | --- |
| 页面数据/命令 | frontend | `FrontendSlot` | `python3 -m kiosk scaffold frontend <名字>` |
| 屏保内容 | screensaver | `ScreenSaverSlot` | `python3 -m kiosk scaffold screensaver <名字>` |
| 本机外设 | peripheral | `PeripheralSlot` | `python3 -m kiosk scaffold peripheral <名字>` |
| 后台任务 | process | `ProcessSlot` | `python3 -m kiosk scaffold process <名字>` |
| HTTP 接口 | api | `ApiSlot` | `python3 -m kiosk scaffold api <名字>` |
| 数据库表 | db | `DatabaseSlot` | `python3 -m kiosk scaffold db <名字>` |
| 管理面板 | panel | `PanelSlot` | `python3 -m kiosk scaffold panel <名字>` |
| 推送 | publish | `PublishSlot` | `python3 -m kiosk scaffold publish <名字>` |

组合需求按依赖顺序生成：先 db，再 api，最后 frontend/panel。

## 第三步：生成并实现

1. 运行脚手架命令（不要手写文件路径，避免放错侧）。
2. 在生成文件中补 TODO：
   - 模板必须有唯一 `template_id`
   - 使用 `self.logger`，不要新建业务 logger
   - 消息类型引用 `kiosk.shared.templates.MSG_*`
   - API 模板同时在 `register_services` 注册路由
   - 面板模板同时在 `register_panel_pages` 注册入口
3. 业务代码禁止出现在 `src/kiosk/`。

### 关键代码模式

```python
from kiosk.shared.templates import FrontendSlot, MSG_FRONTEND_UPDATE

class MySlot(FrontendSlot):
    kind = "frontend"
    template_id = "my_page"
    description = "我的页面"

    def update(self, payload, ctx=None):
        self.logger.info("收到更新: %s", sorted((payload or {}).keys()))
        return payload

def register_slot_templates(registry):
    registry.register("my_page", MySlot())
```

## 第四步：接入首次订阅（仅在涉及 Server 协同时）

- 终端：`[client] channel_enabled = true`（默认）。
- 服务端：`[server] channel_mode = auto|approve|deny|off`。
- `approve` 模式必须到管理面板“接入审批”点“批准”。
- 不要删除 Client 的 404 兼容回退。
- 密钥只允许通过 `/api/v1/channel/key` 获取，禁止写入日志。

## 第五步：验证

```bash
python3 -m compileall -q src/kiosk
node --check src/kiosk/frontend/app.js
PYTHONPATH=src python3 -m unittest discover -s tests -v
PYTHONPATH=src python3 -m kiosk client --self-test \
    --ui-dir src/kiosk/frontend --config packaging/etc/kiosk/config.ini
PYTHONPATH=src python3 -m kiosk server --demo --port 8080
curl -s http://127.0.0.1:8080/api/v1/slots | python3 -m json.tool
```

业务验证按验收标准执行，至少覆盖：正常路径、无数据、断网/设备故障。

## 第六步：交付说明

回复中必须包含：

- 改动的文件列表与各自作用
- 选择的插槽模板及 `template_id`
- 新增/修改的配置键
- 验证命令与预期结果
- 回滚方式（删文件/改配置/重新批准频道）

## 常见错误

| 错误 | 原因 | 修正 |
| --- | --- | --- |
| 扩展不生效 | 放错 `client/` / `server/` | 按 kind 的侧重新生成 |
| 页面无数据 | 只写了模板没接命令/接口 | 检查 `update` 与前端命令 |
| 日志找不到 | 用了自建 logger | 改用 `self.logger` |
| 接口 404 | 未注册 `register_services` | 检查 method/path |
| 终端一直 pending | Server 是 `approve` 模式 | 面板批准 |
| 403 频道凭据无效 | 密钥与频道不匹配/被吊销 | 重新批准并重新交换密钥 |
