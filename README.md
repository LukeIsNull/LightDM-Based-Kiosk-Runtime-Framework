# LightDM-Based Kiosk Runtime Framework

面向统信 UOS（海光 amd64）/ 麒麟等系统的 **pre-login 公众服务终端框架**。
LightDM 在 greeter 之前拉起全屏界面；进程正常或异常退出后交还登录界面，避免锁机。

> 包名与命令保持 `kiosk-suite` / `kiosk-*`，以兼容既有安装、配置与升级路径。

| 模块 | 职责 |
| --- | --- |
| Kiosk Client | 显示终端：GTK/WebKit2、受控 Bridge、外设/系统信息、屏保、更新、SSE |
| Kiosk Server | 可选后端：业务 API、SQLite、文件/更新下发、心跳/日志、接入审批、管理面板 |
| extensions/ | 业务扩展：页面、接口、数据库、外设、后台任务、面板页 |
| 插槽模板 | frontend / screensaver / peripheral / process / api / db / panel / publish |
| 首次订阅 | register → 审批 → 分配频道 → 交换密钥 → SSE |

文档导航：

| 文档 | 用途 |
| --- | --- |
| [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) | 架构、插槽模板、消息通道、AI 辅助开发 |
| [docs/INSTALL.md](docs/INSTALL.md) | 安装、启用、升级、运维与排障 |
| [AGENTS.md](AGENTS.md) | AI 编码边界、模板速查、验收清单 |
| [prompts/](prompts/README.md) | 可直接填写的 AI 提示词 |

---

## 1. 目录

```
src/kiosk/
├── __main__.py         统一入口：client / server / preflight / scaffold
├── scaffold.py         按插槽模板生成扩展骨架
├── client/             显示终端（窗口、Bridge、命令、SSE、心跳、频道）
├── server/             后端服务（API、DB、通道、更新、文件、日志、面板）
├── shared/             配置、协议、插槽、模板、扩展加载、安全、日志
├── services/           屏保、更新、下载、调度、启动检查
├── peripherals/        外设抽象（无内置实现）
└── frontend/           默认前端页面
extensions/client|server  业务扩展，自动扫描 *.py
examples/             插槽模板可用性演示
packaging/            deb 内容与 LightDM/Xorg/systemd 配置
build-deb.sh          构建 deb 与源码包
```

---

## 2. 快速开始

```bash
# 无图形环境自检
PYTHONPATH=src python3 -m kiosk client --self-test \
    --ui-dir src/kiosk/frontend --config packaging/etc/kiosk/config.ini

# 查看生效配置（令牌/PIN 已脱敏）
PYTHONPATH=src python3 -m kiosk client --print-config
PYTHONPATH=src python3 -m kiosk server --print-config

# 演示 Server：内存数据库 + 示例接口
PYTHONPATH=src python3 -m kiosk server --demo --port 8080

# 语法与测试
python3 -m compileall -q src/kiosk
node --check src/kiosk/frontend/app.js
PYTHONPATH=src python3 -m unittest discover -s tests -v

# 生成业务扩展
python3 -m kiosk scaffold --list
python3 -m kiosk scaffold frontend my_page

# 验证全部插槽模板（Client + Server + 消息通道）
python3 examples/slot_template_demo.py

# 构建安装包
./build-deb.sh --verify
```

安装后的常用运维：

```bash
sudo kioskctl enable | disable | stop | status | test | log
sudo systemctl enable --now kiosk-server      # 可选后端
```

管理面板：`http://<server>:8081/`（未设置 `panel_token` 时仅本机可访问）。

---

## 3. 配置

配置文件 `/etc/kiosk/config.ini`，所有键有默认值，未知键会被忽略。最小示例：

```ini
[client]
ui_dir = /usr/share/kiosk-ui
exit_pin = 668520
keyboard_mode = page            ; page | onboard | both
server_enabled = true
server_url = http://127.0.0.1:8080
server_token =                  ; 与 [server] api_token 一致
channel_enabled = true

[backend]
mode = http                     ; demo | http
base_url = http://127.0.0.1:8080

[server]
listen_host = 0.0.0.0
listen_port = 8080
api_token =
database_url = sqlite:///var/lib/kiosk/kiosk.db
panel_enabled = true
panel_port = 8081
panel_token =
channel_mode = auto             ; off | auto | approve | deny
```

完整键、环境变量、频道审批与日志路径见 [INSTALL.md](docs/INSTALL.md)。

---

## 4. 安全与已知限制

- pre-login 以 root 运行；前端只加载 `ui_dir` 内 `file://`，Bridge 只接受已注册命令。
- Server 支持 API 令牌、来源网段白名单、面板令牌/本机限制；更新包强制 SHA-256 校验。
- 频道审批记录保存在内存：Server 重启后 `auto` 模式自动恢复，`approve` 模式需重新审批。
- 框架不内置外设；扫码枪、读卡器、打印机由 `extensions/client` 注册。
- 页内键盘只覆盖 ASCII/数字/符号；中文输入依赖 `onboard`。
- Bridge 未启用 WebKit world 隔离，详见 [DEVELOPMENT.md](docs/DEVELOPMENT.md)。

---

## 5. 许可

本项目采用 [Apache License 2.0](LICENSE)。

随包分发的 `libzinnia.so.0`（BSD-3-Clause）与 `handwriting-zh_CN.model`（LGPL-2.1+）
不属于本许可证范围，详见 [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md) 与
[licenses/LGPL-2.1.txt](licenses/LGPL-2.1.txt)。
