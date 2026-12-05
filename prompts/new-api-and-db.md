# 提示词：新增数据库表 + HTTP 接口

```text
你在维护 UOS-Kiosk-Mode 工程。
开始前请阅读：AGENTS.md、docs/DEVELOPMENT.md、prompts/README.md。

请用 db + api 插槽模板实现下面的需求：

- 业务对象：<订单 / 排队号 / 公告 / 其他>
- 需要存储的字段：<字段名、类型、含义、是否必填>
- 查询方式：<按编号 / 按时间范围 / 分页>
- 写入方式：<后台任务 / 管理面板 / 终端提交>
- 数据量级：<每天多少条 / 保留多久>
- 接口调用方：<终端 / 管理面板 / 第三方>
- 异常要求：<重复数据、无结果、参数非法时如何返回>
- 验收标准：<2-3 条可复现结果>

实现要求：
1. 先 `python3 -m kiosk scaffold db <表名>`，schema() 只写幂等 SQL；
2. 再 `python3 -m kiosk scaffold api <接口名>`，call() 用 ctx.db 查询；
3. 在 register_services 注册 method/path，并说明是否需要 api_token；
4. SQL 参数必须使用占位符，禁止字符串拼接；
5. 返回统一结构 {ok, data, error}；
6. 不引入 ORM 或新依赖，除非我明确同意。

请先输出：
- 表结构（字段、索引、唯一约束）
- 接口契约（方法、路径、请求体、响应体、错误码）
- 需要修改的 Client 端点配置
- 验收步骤（含一条失败用例）

我确认方案后再写代码。
```

## 填写示例

```text
- 业务对象：排队取号
- 字段：code(唯一), name, status, window, created_at
- 查询：按 code 查询单条；按 created_at 倒序取最近 20 条
- 写入：终端取号时写入
- 数据量：每天约 500 条，保留 90 天
- 调用方：终端
- 异常：重复 code 返回“号码已存在”；无结果返回 found=false
- 验收：取号后能按 code 查到；重复取号被拒绝
```
