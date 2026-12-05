# LightDM-Based Kiosk Runtime Framework：安装与运维

> 适用：统信 UOS 专业版（海光 / amd64）、Debian/Ubuntu + LightDM。
> 形态：LightDM 在 greeter 之前拉起 kiosk；kiosk 退出或崩溃后回到登录界面。

---

## 1. 前置检查

```bash
dpkg --print-architecture            # 期望 amd64
cat /etc/X11/default-display-manager # 期望 /usr/sbin/lightdm
python3 -c "import gi; print('gi ok')"
```

需要 LightDM；使用其他显示管理器时本包的 LightDM 钩子不会生效。

---

## 2. 安装依赖

```bash
sudo apt update
sudo apt install -y python3 python3-gi gir1.2-gtk-3.0 \
    gir1.2-webkit2-4.0 x11-xserver-utils lightdm

# 可选：外设、触屏、中文输入
sudo apt install -y onboard fonts-noto-cjk unclutter \
    python3-cups cups-client pcscd python3-pyscard \
    sane-utils python3-sane python3-serial python3-pyudev
```

`gir1.2-webkit2-4.0` 与 `4.1` 安装其一即可。`onboard` 仅在使用
`keyboard_mode=onboard|both` 时需要。

---

## 3. 安装软件包

```bash
sudo dpkg -i kiosk-suite_<version>_amd64.deb
sudo apt -f install -y        # 若依赖未满足
```

安装后**不会自动启用 kiosk 模式**，必须由管理员执行 `kioskctl enable`。
主要安装位置：

| 内容 | 路径 |
| --- | --- |
| Python 包 | `/usr/lib/python3/dist-packages/kiosk/` |
| 前端 | `/usr/share/kiosk-ui/` |
| 配置 | `/etc/kiosk/config.ini`（0600，root） |
| 扩展 | `/usr/lib/kiosk/extensions/{client,server}/` |
| 启动器 / 运维工具 | `/usr/bin/kiosk-run`、`/usr/sbin/kioskctl` |
| 会话钩子 | `/usr/lib/kiosk/kiosk-session.sh` |
| Server 服务 | `/usr/lib/systemd/system/kiosk-server.service` |

---

## 4. 安装后自检

```bash
sudo kiosk-run --self-test      # 或 sudo kioskctl test
sudo python3 -m kiosk client --self-test
```

自检不需要 X 或 GTK，覆盖：配置解析、前端资源、插槽列表、后端 `health`、
启用 Server 协同时的连通性。输出以 `== 结果: 通过 ==` 结尾表示成功。
安装时的自检快照在 `/var/log/kiosk/postinst-selftest.log`。

查看生效配置（令牌/PIN 已脱敏）：

```bash
sudo python3 -m kiosk client --print-config
sudo python3 -m kiosk server --print-config
```

---

## 5. 配置

编辑 `/etc/kiosk/config.ini`（需要 root）。所有键有默认值，旧配置缺键不会导致启动失败。

```ini
[client]
ui_dir = /usr/share/kiosk-ui
exit_pin = 668520
keyboard_mode = page            ; page | onboard | both
server_enabled = true
server_url = http://<server>:8080
server_token =                  ; 与 [server] api_token 一致
channel_enabled = true
heartbeat_interval = 15

[backend]
mode = http                     ; demo | http
base_url = http://<server>:8080
token =
timeout = 4.0
retries = 1

[server]
listen_host = 0.0.0.0
listen_port = 8080
allow_clients =                 ; 如 192.168.1.0/24，分号分隔
api_token =
database_url = sqlite:///var/lib/kiosk/kiosk.db
panel_enabled = true
panel_port = 8081
panel_token =                   ; 建议设置；留空仅本机可访问
channel_mode = approve          ; off | auto | approve | deny
```

`channel_mode` 说明：

| 值 | 行为 |
| --- | --- |
| `auto` | 终端注册即批准（默认，适合可信内网） |
| `approve` | 必须管理员在面板批准，生产建议 |
| `deny` | 拒绝全部终端（维护窗口） |
| `off` | 不校验频道，兼容旧客户端 |

修改后重启对应进程：

```bash
sudo kioskctl stop                    # 仅 Client，当前会话结束后回登录界面
sudo systemctl restart kiosk-server   # Server
```

---

## 6. 启用、停用与回退

```bash
sudo kioskctl enable
sudo systemctl restart lightdm        # 生效（建议在 SSH/文本控制台执行）
```

`enable` 会：

1. 保存系统原有的 `display-setup-script`；
2. 复制 `60-kiosk.conf.example` 为实际 LightDM 配置（不覆盖 `greeter-session`）；
3. 仅当 greeter 是 `lightdm-gtk-greeter` 时启用屏幕键盘模板；其他 greeter 会提示自行配置。

停用与应急：

```bash
sudo kioskctl stop        # 只退出当前实例
sudo kioskctl disable     # 删除 LightDM 生效配置并返回登录界面
sudo touch /etc/kiosk/kiosk.skip && sudo systemctl restart lightdm
# 或启动参数加 kiosk.skip=1
```

回退行为：单会话最多重启 3 次；60 秒未就绪或连续失败则回到登录界面，
并写 `/run/kiosk/fallback`。任何分支都返回 0，不会连带停掉 X Server。

---

## 7. Server 与管理面板

```bash
sudo systemctl enable --now kiosk-server
sudo systemctl status kiosk-server
```

管理面板：`http://<server>:8081/`。

`channel_mode=approve` 时，终端首次启动处于“待审批”：
在面板“接入审批”中点击“批准”，终端随后交换密钥并建立 SSE。
支持拒绝与吊销；密钥不会显示在面板或日志中。

网络要求：Client 能访问 `server_url`；防火墙放行 8080 与（如需）8081。

---

## 8. 日志、升级与卸载

| 路径 | 内容 |
| --- | --- |
| `/var/log/kiosk/session.log` | LightDM 会话脚本与终端输出 |
| `/var/log/kiosk/kiosk.log` | Client 应用日志（含原生崩溃栈） |
| `/var/log/kiosk/server.log` | Server 应用日志 |
| `/var/lib/kiosk/logs/<client>.log` | Server 收到的终端日志 |
| `/run/kiosk/{ready,state,kiosk.pid,fallback}` | 运行状态文件 |

升级：

```bash
sudo dpkg -i kiosk-suite_<新版本>_amd64.deb
sudo kioskctl test
```

`/etc/kiosk/config.ini` 是 conffile，升级保留；prerm 会先停止 kiosk，
LightDM 启用状态保持不变。

卸载：

```bash
sudo dpkg -r kiosk-suite      # 保留配置
sudo dpkg -P kiosk-suite      # 删除配置与日志
```

`dpkg -r` 会删除 `/etc/lightdm/lightdm.conf.d/60-kiosk.conf`。不要手工跳过：
脚本被删而钩子仍指向它，会导致 LightDM 停掉 X Server（表现为黑屏无登录界面）。

---

## 9. 排障

| 现象 | 排查 |
| --- | --- |
| 开机黑屏、无登录界面 | `journalctl -u lightdm -n 50`；查看 `/var/log/kiosk/session.log` |
| kiosk 启动即退出 | `sudo kioskctl test`；检查前端资源属主/权限与配置语法 |
| 回到登录界面但无法输入密码 | 纯触屏设备需在 greeter 启用屏幕键盘（如 `onboard`） |
| 终端一直“待审批” | 面板批准；确认 `channel_mode` 与 `server_url` |
| SSE 403 / 频道凭据无效 | 确认终端已批准；重新批准后再启动 |
| 外设显示“不可用” | 扩展未注册、驱动/权限不足、设备被占用 |
| 页面打不开外部链接 | 设计如此：只允许本机 `ui_dir` 内页面 |

更多架构、插槽与 AI 辅助开发见 [DEVELOPMENT.md](DEVELOPMENT.md)
与根目录 [AGENTS.md](../AGENTS.md)。
