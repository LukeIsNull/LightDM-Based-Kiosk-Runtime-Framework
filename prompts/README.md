# 提示词模板（给 AI 辅助开发用）

这里的文件不是运行时代码，而是给 AI 的“任务说明书”。
复制对应模板，替换 `<尖括号>` 里的内容，再发给 AI。

## 使用顺序

1. 先发 `new-frontend-page.md` / `new-api-and-db.md` / `new-peripheral.md` 之一；
2. AI 给出文件清单与方案后，你确认；
3. 让 AI 写代码；
4. 最后发 `review-and-verify.md` 做自查。

## 通用要求（每个模板开头都带着）

```text
你在维护 UOS-Kiosk-Mode 工程。
开始前请阅读：AGENTS.md、docs/DEVELOPMENT.md、docs/INSTALL.md。

硬性规则：
- 业务代码只放 extensions/，不修改 src/kiosk/ 的框架逻辑；
- 使用插槽模板，声明唯一 template_id，使用模板 logger；
- 中文注释解释“为什么”；
- 不引入新依赖；
- 断网/无数据/设备故障必须有兜底；
- 交付时列出文件、验证命令、验收标准、回滚方式。
```

## 注意

- 不要把生产令牌、卡号、密钥贴给 AI；用 `<已脱敏>` 代替。
- 一次只做一个模板/一个接口，失败时更容易回滚。
- 如果 AI 改了 `src/kiosk/`，让它说明理由；没有充分理由就要求改回并放到 `extensions/`。
