---
description: UOS-Kiosk-Mode 工程的 AI 编码规则（始终生效）
---

# UOS-Kiosk-Mode 编码规则

本工程是 Kiosk 运行时框架 + 业务扩展。用户可能不熟悉 Python，依赖 AI 辅助二次开发。

## 修改边界

- 业务逻辑只放 `extensions/client/` 或 `extensions/server/`。
- 不修改 `src/kiosk/` 的业务无关逻辑；新增通用能力必须先说明理由并同步文档。
- 新增配置键必须有默认值，旧配置缺键不能导致启动失败。

## 插槽模板

- 新功能先选 `kind`：frontend / screensaver / peripheral / process / api / db / panel / publish。
- 每个模板必须有唯一 `template_id`，日志使用 `self.logger`（`kiosk.slot.<template_id>`）。
- 通过 `register_slot_templates(registry)` 注册；API/面板同时实现对应旧钩子。
- 消息类型使用 `src/kiosk/shared/templates.py` 中的 `MSG_*` 常量，不写魔法字符串。

## 首次订阅

- 终端接入流程：register → 审批 → exchange key → SSE。
- 不要删除 Client 对 404 的兼容回退（旧 Server 没有接入接口）。
- 密钥只通过 `/api/v1/channel/key` 返回；日志、面板、status 不得出现密钥。

## 安全红线

- 不改 `shared/security.py` 的 PATH 收敛与可执行文件校验。
- 前端只用 `textContent`，禁止 `innerHTML`。
- 不把令牌、密钥、卡号原文、密码写入日志或页面。
- 新接口默认受 `api_token` 保护，不新增无鉴权入口。

## 质量要求

- 新增代码写中文注释，解释设计取舍与异常边界。
- 网络/外设/后端故障时，终端必须继续营业并给出可理解提示。
- 不引入第三方依赖，除非用户明确同意。
- 交付时列出：修改文件、验证命令、预期输出、回滚方式。
