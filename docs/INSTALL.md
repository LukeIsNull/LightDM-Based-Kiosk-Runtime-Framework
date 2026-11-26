# kiosk-suite 安装与运维手册

> 适用：统信 UOS 专业版（海光版 / amd64），LightDM 作为显示管理器。
> 目标形态：开机后 LightDM 先在 greeter 之前拉起 kiosk 全屏界面；kiosk 正常或异常退出后，
> 自动回到登录界面供运维人员处理。

---

## 0. 前置检查

```bash
# 1) 架构必须是 amd64（海光 CPU 为 x86_64 兼容）
dpkg --print-architecture          # 期望 amd64
uname -m                           # 期望 x86_64

# 2) 显示管理器必须是 LightDM（否则本包的钩子不生效）
cat /etc/X11/default-display-manager 2>/dev/null
systemctl status lightdm --no-pager | head -n 3

# 3) GTK / WebKit 运行库是否存在
dpkg -l | grep -E 'gir1.2-(gtk-3.0|webkit2)' 
python3 -c "import gi; print('gi ok')"
```

若 `lightdm` 未安装：

```bash
sudo apt update
sudo apt install -y lightdm lightdm-gtk-greeter
```

---

## 1. 安装依赖

`Depends` 会在 `dpkg -i` 时由 apt 自动补齐；`Recommends` 里的常用外设库与屏幕键盘
建议一并安装（框架本身不内置外设，是否使用取决于业务扩展）：

```bash
sudo apt update
sudo apt install -y python3 python3-gi gir1.2-gtk-3.0 \
    gir1.2-webkit2-4.0 x11-xserver-utils lightdm

# 推荐：外设与触屏支持
sudo apt install -y python3-cups cups cups-client \
    pcscd python3-pyscard \
    sane-utils python3-sane \
    python3-serial python3-pyudev \
    onboard fonts-noto-cjk unclutter
```

说明：

* `gir1.2-webkit2-4.0` 与 `gir1.2-webkit2-4.1` 二者装其一即可，`control` 里已用 `|` 声明备选。
* `onboard` 仅在需要中文输入 / 完整键盘布局时必需（`keyboard_mode=onboard|both`）。
* `unclutter` 用于触屏隐藏鼠标指针（可选）。

---

## 2. 安装软件包

```bash
# 从构建机拷到目标机后执行
sudo dpkg -i kiosk-suite_2.0.0_amd64.deb

# 若有依赖未满足
sudo apt -f install -y
```

安装完成后**不会**自动启用 kiosk 模式（避免装完即锁机）。此时系统行为与安装前一致。

安装位置：

| 内容 | 路径 |
| --- | --- |
| Python 包 | `/usr/lib/python3/dist-packages/kiosk/` |
| 前端 | `/usr/share/kiosk-ui/{index.html,style.css,app.js}` |
| 配置 | `/etc/kiosk/config.ini`、`/etc/kiosk/security.sha256` |
| 扩展 | `/usr/lib/kiosk/extensions/{client,server}/*.py` |
| 启动器 | `/usr/bin/kiosk-run` |
| 会话钩子 | `/usr/lib/kiosk/kiosk-session.sh` |
| 运维工具 | `/usr/sbin/kioskctl` |
| LightDM 模板 | `/etc/lightdm/lightdm.conf.d/60-kiosk.conf.example` |
| greeter 键盘模板 | `/etc/lightdm/lightdm-gtk-greeter.conf.d/50-kiosk-osk.conf.example` |
| Xorg 加固模板 | `/etc/X11/xorg.conf.d/99-kiosk.conf.example` |

---

## 3. 安装后自检（不启动图形界面）

```bash
sudo kiosk-run --self-test
# 或者
sudo kioskctl test
# 直接调用 Python 入口（等价于 client 子命令）
sudo python3 -m kiosk client --self-test
```

期望输出包含：

```
== kiosk-suite Client 自检 v2.0.0 ==
[配置] /etc/kiosk/config.ini
        前端目录: /usr/share/kiosk-ui
        后端模式=demo 地址=http://127.0.0.1:8080
        ...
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

要点：

* `[前端资源]` 必须为"通过"；只有"完整性清单自检跳过实际比对"属于正常提示。
* `外设 Provider: 无（由扩展注册）` 不是故障：框架不内置外设，注册了扩展后此行会列出
  扩展的 Provider；外设不可用时界面提示且不卡死。
* 后端为 `demo` 模式时 `health` 必须 `ok`；`http` 模式连不上后端会判为失败。
* 启用 `server_enabled` 时会额外检查 `[Server 连通性]`。

查看生效配置（令牌与退出 PIN 已脱敏）：`sudo python3 -m kiosk client --print-config`。

日志：`/var/log/kiosk/postinst-selftest.log`（安装时自动生成一份）。

---

## 4. 配置业务参数

编辑 `/etc/kiosk/config.ini`：

```ini
[backend]
; demo = 本地演示；http = 对接真实后端
mode = http
; 建议使用 https
base_url = https://api.example.internal
token = <最小权限只读令牌>

[client]
; 可选：与 Kiosk Server 协同（SSE / 心跳 / 日志上传）
server_enabled = false
server_url = http://<server>:8080
server_token =

[server]
listen_host = 0.0.0.0
listen_port = 8080
api_token = <与 Client 的 server_token 一致>
database_url = sqlite:///var/lib/kiosk/kiosk.db
panel_enabled = true
panel_port = 8081
panel_token = <面板访问令牌>
```

外设没有配置节：框架只提供 Provider 基类与插槽，打印机、读卡器、扫描仪等由
Client 扩展在 `register_providers()` 中注册，见第 9 节。修改后自检一次：

```bash
sudo kioskctl test
```

Server 与 Client 共用同一份配置文件，用子命令区分启动方式：

```bash
# 正式运行（建议交给 systemd 托管）
sudo python3 -m kiosk server --config /etc/kiosk/config.ini

# 本地演示：内存数据库 + 示例接口
python3 -m kiosk server --demo --port 8080
```

---

## 5. 启用 kiosk 模式

```bash
sudo kioskctl enable
```

该命令会：

1. 把 `60-kiosk.conf.example` 复制为 `/etc/lightdm/lightdm.conf.d/60-kiosk.conf`
   （**不会**覆盖 `greeter-session`，登录界面沿用系统原有的 greeter）；
2. 仅当当前 greeter 是 `lightdm-gtk-greeter` 时，才把 greeter 键盘模板复制为实际配置；
   其它 greeter（UOS 默认的 `lightdm-deepin-greeter`）会打印提示并跳过；
3. 清除维护开关与停止标记。

> 纯触屏设备：如果第 2 步提示"已跳过"，请在该 greeter 里自行启用屏幕键盘，
> 否则 kiosk 退出后回到登录界面也无法输入密码。可用 `kioskctl status` 查看当前 greeter。

使其生效（**会中断当前图形会话，建议在 SSH 或文本控制台执行**）：

```bash
sudo systemctl restart lightdm
```

或直接重启：

```bash
sudo reboot
```

---

## 6. 验收清单

逐项确认（对应审查报告 7.10）：

| # | 场景 | 操作 | 期望 |
| --- | --- | --- | --- |
| 1 | 正常启动 | 重启 | 直接进入 kiosk 全屏界面，无 greeter 闪现 |
| 2 | 正常退出 | `sudo kioskctl stop` | kiosk 退出，显示登录界面且**不再重启** |
| 3 | 崩溃回退 | `sudo kill -9 $(cat /run/kiosk/kiosk.pid)` | 2 秒后自动重启，界面恢复 |
| 4 | 连续崩溃 | 连续 3 次执行上一条 | 第 4 次不再拉起，回到登录界面，`/run/kiosk/fallback` 存在 |
| 5 | 启动卡死 | 临时把 `ready_file` 指到不可写路径后重启 | 60 秒后脚本强杀并交还登录界面 |
| 6 | 维护开关 | `sudo touch /etc/kiosk/kiosk.skip && sudo systemctl restart lightdm` | 直接进登录界面 |
| 7 | 内核开关 | 启动参数加 `kiosk.skip=1` | 直接进登录界面 |
| 8 | 关闭窗口 | 触屏/鼠标尝试关闭窗口 | 窗口不消失 |
| 9 | 页面崩溃 | 触发渲染进程终止（如内存耗尽测试） | 3 秒后自动重载页面 |
| 10 | 导航锁定 | 在页面里尝试打开外部链接 | 被拒绝，停留在本机页面 |
| 11 | 键盘 | 点击输入框 | 页内键盘弹出，可输入并查询 |
| 12 | 触屏回退 | 在登录界面点密码框 | 出现屏幕键盘（需 `onboard` 已装） |
| 13 | 外设 | 拔掉扩展注册的外设 | 卡片显示"不可用"，页面不报错不卡死 |

---

## 7. 日常运维

```bash
sudo kioskctl status      # 启用状态 / 就绪标记 / 进程 / 最近日志
sudo kioskctl log         # 实时跟踪会话日志
sudo kioskctl stop        # 仅让当前实例退出（回到登录界面，不重启）
sudo kioskctl disable     # 彻底停用（删除 LightDM 生效配置）
sudo kioskctl test        # 无头自检
```

`kioskctl` 只管理 Client（显示终端）。Server 以同一份配置启动，可交给 systemd 托管：

```bash
sudo python3 -m kiosk server --config /etc/kiosk/config.ini
```

包内提供 `kiosk-server.service`（默认不启用），启用后由 systemd 托管并在异常退出时自动重启：

```bash
sudo systemctl enable --now kiosk-server
sudo systemctl status kiosk-server
# 升级或修改 [server] 配置后
sudo systemctl restart kiosk-server
```

日志位置：

| 文件 | 内容 |
| --- | --- |
| `/var/log/kiosk/session.log` | 会话脚本 + kiosk 的 stdout/stderr |
| `/var/log/kiosk/kiosk.log` | Client 结构化应用日志（含 faulthandler 原生崩溃栈） |
| `/var/log/kiosk/server.log` | Server 应用日志（`[server] log_file` 可改） |
| `/var/log/kiosk/postinst-selftest.log` | 安装时自检快照 |
| `/run/kiosk/kiosk.pid` | kiosk 进程 pid（`kioskctl` / `prerm` 据此精确停止实例） |
| `/run/kiosk/ready` | 就绪标记（pid） |
| `/run/kiosk/state` | 运行状态（pid/state/启动时间） |
| `/run/kiosk/fallback` | 已回退到 greeter 的标记（仅"多次启动仍失败"时写入，`kioskctl stop` 不会写） |

### 升级

```bash
sudo dpkg -i kiosk-suite_2.0.0_amd64.deb
sudo kioskctl test
# 升级会保留 /etc/kiosk/config.ini（conffile），并在 prerm 阶段先让 kiosk 退出；
# 升级不会删除 LightDM 生效配置，原来启用的继续启用
```

### 卸载

```bash
sudo dpkg -r kiosk-suite          # 保留 /etc/kiosk 配置；会自动摘掉 LightDM 钩子
sudo dpkg -P kiosk-suite          # 连配置与日志一起删除
```

> `dpkg -r` 时 prerm 会删除 `/etc/lightdm/lightdm.conf.d/60-kiosk.conf`。
> 这一步不能省：脚本随包删除后，`display-setup-script` 指向不存在的文件会返回非 0，
> LightDM 会因此停掉 X Server，表现为"卸载后重启黑屏、无登录界面"。

---

## 8. 排障

| 现象 | 可能原因 | 处理 |
| --- | --- | --- |
| 开机黑屏，无 kiosk 也无登录界面 | 会话脚本返回非 0；或 X 未启动；或 greeter 起不来 | 切到文本控制台（Ctrl+Alt+F2），看 `/var/log/kiosk/session.log` 与 `journalctl -u lightdm -n 50` |
| kiosk 启动即退出 | 前端资源缺失/权限不符；配置语法错误 | `sudo kioskctl test`；查看 `kiosk.log` |
| 界面在，但数据不刷新 | 后端不可达；或未注册 SystemProbe | `kioskctl status`；日志搜 `health` / `采集任务` |
| `kioskctl stop` 后界面不消失 | 进程匹配失败（pid 文件被删/被改） | `kioskctl status` 看 pid；`pgrep -f 'python3 -m kiosk'`；兜底 `systemctl restart lightdm` |
| 触屏点输入框无键盘 | `keyboard_mode=page` 但 JS 未加载；或 CSP 拦截脚本 | 查 `kiosk.log` 的 `页面加载失败`；临时用 `--ui-dir` 指向源目录验证 |
| 回到登录界面后无法输入密码 | 当前 greeter 不是 gtk greeter，键盘模板未生效 | `kioskctl status` 看 greeter；在该 greeter 内启用屏幕键盘；需要 gtk greeter 时 `apt install lightdm-gtk-greeter` 后重新 `kioskctl enable` |
| 扩展注册的外设显示不可用 | Provider 未注册、设备未接或驱动缺失 | 确认扩展目录与 `register_providers()`；日志搜 `外设探测`；检查设备与驱动 |
| Server 面板打不开 | Server 未启动、`panel_enabled=false` 或端口/令牌不对 | 看 `/var/log/kiosk/server.log`；访问 `http://<server>:8081` 并填 `panel_token` |

**紧急逃生**（在机器前，无 SSH）：

1. 接键盘按 `Ctrl+Alt+F2` 切到文本控制台登录；
2. `sudo kioskctl disable`；
3. 若 X 已死：`sudo systemctl restart lightdm`；
4. 若连控制台都进不去（启用了 Xorg `DontVTSwitch`）：从 U 盘启动，
   删除 `/etc/X11/xorg.conf.d/99-kiosk.conf` 后重启。

---

## 9. 外设接入（Client 扩展）

框架**不内置任何外设实现**，只提供 `Provider` 基类、`Device` 状态模型与并发探测：
每个 Provider 在独立线程里探测，单次超时 2.5 秒，异常/超时统一降级为 `unavailable`，
不影响其他设备与主界面。业务方在 Client 扩展中注册：

```python
# /usr/lib/kiosk/extensions/client/my_reader.py
from kiosk.peripherals.base import Device, Provider, OK


class MyReader(Provider):
    kind = "my_reader"
    label = "读卡器"

    def probe(self):
        try:
            # 只做轻量探测/打开设备，不要在这里阻塞等待刷卡
            return [Device(kind=self.kind, name=self.label, status=OK, detail="就绪")]
        except Exception as exc:
            return self.unavailable(str(exc))


def register_providers(registry):
    registry.register("my_reader", MyReader())
```

约定与要点：

* `probe()` 必须返回 `Device` 列表且不抛异常；不可用时返回 `self.unavailable(...)`。
* `Device(kind, name, status, detail)` 的 `status` 取 `ok / busy / warn / error / unavailable`。
* 注册后前端会收到 `peripherals` 推送；业务命令里可通过 `ctx.peripherals` 访问管理器。
* 串口类设备建议用 udev 固定设备名（如 `/dev/kiosk-reader`），避免 `ttyUSB0/1` 漂移。
* 扫码枪通常为 HID 键盘模拟，无需 Python 扩展，把焦点放在输入框即可。
* 打印、扫描等具体作业提交由业务扩展自行实现（如调用 CUPS / SANE），框架不封装。

扩展示例见 `extensions/client/demo.py`：它注册业务命令与 `SystemProbe`，未注册外设。

---

## 10. 触屏与屏幕键盘

* 页内键盘：默认启用（`keyboard_mode = page`），零外部进程，pre-login 一定可用。
* onboard：需要中文/输入法时：

```bash
sudo apt install -y onboard
sudo sed -i 's/^keyboard_mode = page/keyboard_mode = both/' /etc/kiosk/config.ini
```

* greeter 键盘（回退路径必需）：仅当当前 greeter 是 `lightdm-gtk-greeter` 时，
  由 `kioskctl enable` 写入 `keyboard=onboard -l Phone` 与 `a11y-states=+keyboard`；
  UOS 默认的 `lightdm-deepin-greeter` 不读这份配置，需要在 greeter 自己的设置里启用屏幕键盘。
* 隐藏鼠标指针（可选）：`sudo apt install unclutter`，或在
  `/etc/lightdm/lightdm.conf.d/60-kiosk.conf` 里打开 `xserver-command=X -nocursor`。

---

## 附录 A：降权运行（可选，需验证）

默认以 root 运行（LightDM `display-setup-script` 的固有身份）。若安全策略要求降权：

1. 建专用账号：`useradd -r -s /usr/sbin/nologin -G lp,scanner,video kiosk`；
2. 在 `/usr/lib/kiosk/kiosk-session.sh` 里用 `runuser -u kiosk --` 启动，并把 `XAUTHORITY` 传给子进程
   （kiosk 已支持 `xauth_from_proc()` 读取 root 的 Xauthority 并自行设置）；
3. 确认 `lp`/`scanner`/`video` 组权限覆盖业务扩展所需设备与 `/dev/dri`；
4. 重新跑 `kioskctl test` 与验收清单 1–3。

> 提示：降权后 CUPS 的 `printFile` 仍可用（走 socket），但 `/run/kiosk` 目录需改属主为 `kiosk`。

## 附录 B：安全加固建议

* `/etc/X11/xorg.conf.d/99-kiosk.conf.example`：需要禁止 VT 切换时再复制为 `.conf`；
  启用后**排障必须先准备好 SSH 或串口控制台**。
* 启用前端完整性校验：配置模板中的 `[client] integrity_manifest` 指向
  `/etc/kiosk/security.sha256`，升级前端文件后必须重新生成清单，
  否则启动会因校验失败而退出（这是 fail-closed 行为）。
* 扩展目录 `/usr/lib/kiosk/extensions` 只允许管理员放置，属主必须为 root 或运行用户，
  且不可被组/其他用户写入；不满足时框架拒绝加载该目录。
* 生物识别/证件类业务：不要把证件影像存到本地磁盘；确需留存时必须加密并设定保留期。
