# kiosk-suite

面向统信 UOS（海光 amd64）的 **pre-login 公众服务终端**：由 LightDM 在 greeter 之前拉起，
把触摸屏交给业务界面；程序正常或异常退出后**交还登录界面**，作为现场排障兜底。

---

## 1. 目录结构

```
kiosk-suite/
├── src/kiosk/
│   ├── __init__.py         版本（2.0.0）与模块说明
│   ├── __main__.py         统一入口：client / server / preflight
│   ├── xsession.py         DISPLAY 与 Xauthority 探测
│   ├── client/             ← 显示终端
│   │   ├── app.py          进程生命周期、线程↔主循环桥接、命令分发
│   │   ├── window.py       窗口/WebView 加固、导航锁定、崩溃兜底
│   │   ├── keyboard.py     onboard 屏幕键盘控制
│   │   ├── bridge.py       前端 ↔ Python 受控消息通道
│   │   ├── commands.py     本地命令注册表
│   │   ├── api_client.py   后端/Server API 客户端与端点注册表
│   │   ├── transport.py    HTTP / Mock 传输层
│   │   ├── system_probe.py 系统信息采集插槽
│   │   ├── sse_client.py   SSE 长连接
│   │   ├── heartbeat.py    心跳发送器
│   │   └── log_uploader.py 启动日志上传
│   ├── server/             ← 后端服务（可选部署）
│   │   ├── app.py          Server 编排与入口
│   │   ├── api.py          HTTP API 路由
│   │   ├── services.py     业务服务注册表
│   │   ├── database.py     数据库连接与操作抽象
│   │   ├── updater.py      更新包管理与下发
│   │   ├── files.py        文件 / 资源下发
│   │   ├── sse.py          SSE 连接管理
│   │   ├── heartbeat.py    心跳接收与终端状态
│   │   ├── logs.py         日志接收与解析
│   │   ├── demo.py         演示业务接口
│   │   └── panel/          管理面板（app / routes / static）
│   ├── shared/             ← Client / Server 共享
│   │   ├── config.py       配置加载与校验
│   │   ├── slots.py        插槽注册与装配
│   │   ├── loader.py       扩展自动发现
│   │   ├── security.py     PATH 收敛、可执行文件校验
│   │   ├── protocol.py     API 协议与数据模型
│   │   └── logging_setup.py 日志/faulthandler/systemd 心跳
│   ├── services/           ← 框架级服务
│   │   ├── scheduler.py    轮询与一次性任务
│   │   ├── screensaver.py  屏保缓存与 Provider 插槽
│   │   ├── updater.py      在线更新与 Provider 插槽
│   │   ├── download.py     安全下载
│   │   └── preflight.py    启动检查
│   ├── peripherals/        ← 外设抽象（无内置实现）
│   │   ├── base.py         Device 模型 + Provider 基类
│   │   └── manager.py      并发探测 + 超时 + udev 热插拔
│   └── frontend/           ← 框架默认前端
│       ├── index.html
│       ├── style.css
│       └── app.js           页内屏幕键盘 + 渲染 + 命令发送
├── extensions/             业务扩展：client/、server/ 下的 *.py 自动加载
├── packaging/              deb 包内容（DEBIAN 脚本、LightDM/Xorg/sysctl/logind 配置）
├── docs/INSTALL.md         安装与运维手册
└── build-deb.sh            一键构建
```

三层职责的边界是**硬边界**：

| 分块 | 只负责 | 不负责 | 扩展方式 |
| --- | --- | --- | --- |
| Client（显示终端） | UI 渲染与交互、本机外设、本地安全（导航锁定/退出 PIN）、SSE/心跳/日志上报 | 业务数据与数据库、更新包托管 | `extensions/client/*.py` 注册命令、端点、Provider、SystemProbe、屏保/更新 Provider |
| Server（后端服务） | 业务接口、数据库、更新/文件下发、心跳/日志、管理面板 | 界面渲染、直接操作终端设备 | `extensions/server/*.py` 注册业务服务与面板页面 |
| 扩展（插槽） | 通过 `register_*()` 钩子接入两侧可定制点 | 修改 `src/kiosk/` 框架代码 | 把扩展放入 `extensions/client/` 或 `extensions/server/`，框架启动时自动装配 |

---

## 2. 可靠性主要问题

### 2.1 pre-login 专项

* **退出即交还 greeter**：`kiosk-session.sh` 任何分支 `exit 0`，LightDM 不会因 kiosk 崩溃而停 X。
* **卡死也会交还**：60 秒未出现 `/run/kiosk/ready` 即判定卡死，`TERM`→`KILL`，脚本返回。
* **两层回退**：L1 单会话最多重启 3 次；L2 仍失败则回落登录界面并写 `/run/kiosk/fallback`。
* **维护开关**：`/etc/kiosk/kiosk.skip`、`/run/kiosk/kiosk.skip`、内核参数 `kiosk.skip=1`。
* **触屏可回退**：`kioskctl enable` 会探测当前 greeter；是 `lightdm-gtk-greeter` 时自动写入
  `keyboard=onboard`，其它 greeter（如 UOS 默认的 `lightdm-deepin-greeter`）会明确提示需要自行启用屏幕键盘，
  否则纯触屏设备"回到登录界面"等于死路。
* **不覆盖 `greeter-session`**：写死成 gtk greeter 而该包未安装，会让 kiosk 退出后登录界面起不来。

---

## 3. 配置

配置文件 `/etc/kiosk/config.ini`，全部键都有默认值；未知键会被忽略（旧配置不会导致启动失败）。

```ini
[client]
; 前端资源目录，可分号分隔多个
ui_dir = /usr/share/kiosk-ui
html_name = index.html
; 系统信息采集周期（秒），仅注册了 SystemProbe 时生效
poll_interval = 2.0
allow_escape_exit = false            ; 生产环境必须 false
; 退出 PIN：4-12 位数字；留空禁用退出入口
exit_pin = 668520
; page | onboard | both
keyboard_mode = page
service_display_name = 公众服务终端
extensions_dir = /usr/lib/kiosk/extensions
integrity_manifest = /etc/kiosk/security.sha256

; 屏保：播放列表由 ScreensaverProvider 提供，本地缓存后离线播放
screensaver_enabled = true
screensaver_idle = 120               ; 空闲秒数，10-3600
screensaver_refresh = 21600          ; 播放列表刷新周期
screensaver_cache_dir = /var/cache/kiosk/screensaver
screensaver_max_items = 30
screensaver_max_mb = 512

; 在线更新：UpdateProvider 返回更高版本时下载 deb、校验 SHA-256 后安装
update_enabled = true
update_check_interval = 21600
update_max_mb = 200
update_allow_http = false            ; 仅本机回环允许 http，生产保持 false
update_cache_dir = /var/cache/kiosk/update

; Kiosk Server 协同（可选）
server_enabled = false
server_url = http://127.0.0.1:8080
server_token =
; 终端唯一标识；留空使用 主机名-machine-id
client_id =

; 业务接口覆盖（可选）：endpoint.<name> = METHOD /path/{param}
; endpoint.query_order = GET /api/v1/orders/{code}

[backend]
; demo = 本地演示；http = 对接真实后端
mode = demo
base_url = http://127.0.0.1:8080
token =
timeout = 4.0
retries = 1

[server]
listen_host = 0.0.0.0
listen_port = 8080
; 允许接入的网段（分号分隔，留空表示不限制），如 192.168.1.0/24
allow_clients =
api_token =
database_url = sqlite:///var/lib/kiosk/kiosk.db
update_repo = /var/lib/kiosk/updates
file_repo = /var/lib/kiosk/files
log_dir = /var/lib/kiosk/logs
panel_enabled = true
panel_port = 8081
panel_token =
; 演示模式：使用内存库与示例接口
demo_mode = false
heartbeat_timeout = 60
sse_keepalive = 20
extensions_dir = /usr/lib/kiosk/extensions
```

环境变量可用于临时覆盖（白名单键）：`KIOSK_UI_DIR`、`KIOSK_EXTENSIONS_DIR`、
`KIOSK_SERVER_HOST`、`KIOSK_SERVER_PORT`、`KIOSK_SERVER_TOKEN`、`KIOSK_DATABASE_URL`。

### 屏保

界面在 `screensaver_idle` 秒内无触摸/按键后进入屏保，任意活动立即退出。
播放列表由 `ScreensaverProvider` 插槽提供，默认实现 `ApiScreensaverProvider`
通过 `ApiClient` 调用 `screensaver_playlist`（`GET /api/v1/screensaver`）：

```json
{"items": [{"type": "image", "url": "https://.../a.png", "sha256": "<64 位十六进制>", "caption": "欢迎"}]}
```

媒体只允许 https 或本机回环 http，且必须带 SHA-256；程序先下载到
`screensaver_cache_dir` 再以 `file://` 播放，页面不直接访问外网。列表为空或
后端不可达时使用内置品牌屏保。业务方可通过 `register_screensaver_provider()`
替换内容来源。

### 在线更新

默认 `ApiUpdateProvider` 通过 `ApiClient` 调用 `update_info`（`GET /api/v1/update`），
返回 `{"version": "2.1.0", "deb": {"url": "https://.../kiosk-suite_2.1.0_amd64.deb", "sha256": "...", "size": 123}}`。
仅当版本高于当前安装版本时才进入升级模式：下载 → SHA-256 校验 →
`dpkg-deb` 校验包名/版本/架构 → `dpkg -i` 安装 → 自动重启 kiosk。
升级失败保持当前版本继续营业；升级期间拒绝退出。业务方可通过
`register_update_provider()` 替换更新来源。

### Client 与 Server 协同

`server_enabled = true` 时，Client 会：

* 建立 SSE 长连接（`GET /api/v1/events`），接收 `connected`、`update_available`、
  `config_changed`、`screensaver_updated`、`remote_command`、`notice` 事件；
  远程命令仅接受 `reload` / `restart` 两个白名单值，其余丢弃并记日志。
* 按 `heartbeat_interval` 发送心跳（版本、状态、外设、错误摘要），Server 据此判断在线状态。
* 启动时上传最近 `log_upload_lines` 行日志，供 Server 解析错误。
* 断网时由 Client 本地提示，不阻塞界面；Server 不可达只影响推送与上报。

### 桌面图标

安装包会在 `/usr/share/applications` 与现有用户桌面放置
`kiosk-preflight.desktop`。双击后由 `pkexec` 以 root 运行图形化启动检查
（配置、前端资源、完整性清单、显示、后端、启动器、运行实例），全部通过后
点击"启动 Kiosk"即进入界面。无图形环境可用
`kiosk-preflight --headless` 复跑同一套检查。

---

## 4. 一个必须说明的取舍：消息通道的 world 隔离

审查报告建议把 `script-message-received` 注册到 WebKit 的 **isolated world**。
在 WebKitGTK 2.38 上，"页面主 world 与独立 world 之间 `postMessage` 是否互通"随版本而异，
若直接隔离，在部分版本上会导致屏幕键盘按钮**完全失效**——这类故障在 pre-login 现场无法调试。

因此本版本选择**可达性优先 + 等效加固**：

1. 通道注册在默认 world，但只接受已注册的命令（默认 `showKeyboard` / `hideKeyboard` /
   `refresh` / `requestExit`，业务命令由扩展注册）；
2. 同一命令 0.25s 内重复触发直接丢弃；
3. 载荷必须是 JSON 对象且 ≤ 4 KB，Python 侧逐字段做类型/长度收敛；
4. 远程页面根本加载不进来（`decide-policy` 只放行本机 UI 目录），通道无法被外部页面触达；
5. 前端全站 `textContent`，不存在 `innerHTML`，注入面归零。

升级到 WebKitGTK ≥ 2.40 并验证跨 world 通信后，把 `client/app.py` 中
`Bridge(..., world=None)` 改为 `world="kiosk"` 即可启用隔离（`bridge.register()` 已保留该分支）。

---

## 5. 自检与测试

```bash
# 无图形环境自检（不需要 X，也不需要 GTK）
python3 -m kiosk client --self-test
# 安装后也可用
kiosk-run --self-test

# 指定前端目录与配置文件（开发机）
PYTHONPATH=src python3 -m kiosk client --self-test --ui-dir src/kiosk/frontend \
    --config packaging/etc/kiosk/config.ini

# 查看生效配置（令牌/PIN 已脱敏）
PYTHONPATH=src python3 -m kiosk client --print-config

# 起演示 Server，联调完整链路
PYTHONPATH=src python3 -m kiosk server --demo --port 8080
```

自检覆盖：配置解析、前端资源存在与权限、插槽列表（命令/端点/Provider/SystemProbe）、
后端 `health` 调用，以及启用 Server 协同时的连通性检查。输出示例：

```
== kiosk-suite Client 自检 v2.0.0 ==
[配置] packaging/etc/kiosk/config.ini
[前端资源] 通过
[插槽]
        命令: 内置 showKeyboard/hideKeyboard/refresh/requestExit；扩展 lookup, print, card
        端点: health, service_status, ...
        外设 Provider: 无（由扩展注册）
        SystemProbe: demo
[后端接口]
        health ok   200
== 结果: 通过 ==
```

```bash
# 前端语法
node --check src/kiosk/frontend/app.js

# Python 语法
python3 -m compileall -q src/kiosk
```

---

## 6. 打包

```bash
./build-deb.sh --verify
```

产出：

* `dist/kiosk-suite_2.0.0_amd64.deb`
* `dist/kiosk-suite-2.0.0.tar.gz`

`--verify` 会额外执行 `dpkg-deb --info`、`dpkg-deb --contents`，并解包后跑一次无头自检。
安装步骤见 [docs/INSTALL.md](docs/INSTALL.md)。

---

## 7. 已知限制

1. **未启用 world 隔离**，原因见 §4；升级 WebKit 后可一行切换。
2. **外设需业务扩展自行注册**：框架只提供 `Provider` / `Device` 基类与并发探测，
   不内置打印机、读卡器、扫描仪实现；未注册时界面不显示对应设备。
3. **中文输入**依赖 `onboard`（`keyboard_mode=onboard|both`）；页内键盘只覆盖 ASCII/数字/符号。
4. 进程以 root 运行（LightDM `display-setup-script` 的身份），这是 pre-login 场景的固有约束；
   如需降权，需先解决 Xauthority 与设备节点权限，见 INSTALL.md 的"降权运行"附录。

## 8. 许可

本项目采用 [Apache License 2.0](LICENSE)。

随包分发（`packaging/usr/lib/kiosk/zinnia/`）的第三方运行时**不属于**本许可证范围：

| 组件 | 来源 | 许可 |
| --- | --- | --- |
| `libzinnia.so.0` | Debian `libzinnia0` 0.06-6 | BSD-3-Clause（© 2008 Taku Kudo） |
| `handwriting-zh_CN.model` | Debian `tegaki-zinnia-simplified-chinese` 0.3-3 | **LGPL-2.1+**（© 2009 Mathieu Blondel） |

二者以独立文件形式存在、可通过文件路径替换，属聚合分发，不构成衍生作品；
完整声明、可替换性与源码获取方式见 [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md)，
LGPL-2.1 全文见 [licenses/LGPL-2.1.txt](licenses/LGPL-2.1.txt)。
