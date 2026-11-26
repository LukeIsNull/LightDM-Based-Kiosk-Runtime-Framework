#!/bin/sh
# LightDM display-setup-script
# 位置：/usr/lib/kiosk/kiosk-session.sh
#
# 语义（已按 LightDM 官方文档核实）：
#   * 该脚本在 X Server 启动之后、greeter 启动之前运行，身份为 root；
#   * LightDM 会等待脚本返回，返回非 0 会**停止 X Server**。
#
# 因此本脚本的铁律：
#   1. 任何路径都必须 exit 0 —— kiosk 崩溃不能把登录界面一起带走；
#   2. 必须有"就绪超时" —— kiosk 卡死时脚本不能永远等待，否则登录界面永不出现；
#   3. 连续失败达到上限就交还 greeter，并留下维护标记供 kioskctl 排查。
#
# 回退层次：
#   L1  进程异常退出 → 立即重启（单次会话最多 3 次）
#   L2  3 次仍失败或 60s 未就绪 → 退出脚本，显示登录界面
#   L3  维护开关：/etc/kiosk/kiosk.skip、/run/kiosk/kiosk.skip、内核参数 kiosk.skip=1

set -u

LOG_DIR=/var/log/kiosk
LOG_FILE=$LOG_DIR/session.log
READY_FILE=/run/kiosk/ready
STOP_FILE=/run/kiosk/stop
PID_FILE=/run/kiosk/kiosk.pid
FALLBACK_FILE=/run/kiosk/fallback
CONF=/etc/kiosk/config.ini
RUNNER=/usr/bin/kiosk-run
KIOSK_HOOK=/usr/lib/kiosk/kiosk-session.sh
OLD_KIOSK_HOOK=/usr/local/bin/kiosk-session.sh
ORIGINAL_HOOK_FILE=/etc/kiosk/lightdm-original-hook

READY_TIMEOUT=60
MAX_ATTEMPTS=3
RETRY_DELAY=2

mkdir -p "$LOG_DIR" /run/kiosk 2>/dev/null || true
chmod 0755 "$LOG_DIR" /run/kiosk 2>/dev/null || true

log() {
    printf '%s [%s] %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$$" "$*" >>"$LOG_FILE" 2>/dev/null || true
}

log "kiosk-session 启动（DISPLAY=${DISPLAY:-unset}）"

# ---------------- 保留系统原 LightDM 钩子 ----------------
# 必须在维护开关判断之前执行：即使管理员要求跳过 kiosk，也不能跳过
# UOS 自己的升级检查等登录前初始化。直接调用子进程以继承 DISPLAY、
# XAUTHORITY 等 LightDM 环境；原钩子失败只记录，不影响登录界面回退。
run_original_hook() {
    [ -r "$ORIGINAL_HOOK_FILE" ] || return 0
    _original_hook=$(sed -n '1p' "$ORIGINAL_HOOK_FILE" 2>/dev/null)
    [ -n "${_original_hook:-}" ] || return 0

    case "$_original_hook" in
        "$KIOSK_HOOK"|"$OLD_KIOSK_HOOK"|"$KIOSK_HOOK "*|"$OLD_KIOSK_HOOK "*)
            log "原 LightDM 钩子指向 kiosk 自身，跳过以避免递归"
            return 0
            ;;
    esac
    if [ ! -x "$_original_hook" ]; then
        log "原 LightDM 钩子不存在或不可执行：$_original_hook，继续启动"
        return 0
    fi

    log "执行原 LightDM 钩子：$_original_hook"
    "$_original_hook" >>"$LOG_FILE" 2>&1
    _original_rc=$?
    if [ "$_original_rc" -ne 0 ]; then
        log "原 LightDM 钩子执行失败（rc=$_original_rc），继续启动"
    fi
    return 0
}
run_original_hook

# ---------------- L3 维护开关 ----------------
if [ -e /etc/kiosk/kiosk.skip ] || [ -e /run/kiosk/kiosk.skip ]; then
    log "检测到维护开关文件，跳过 kiosk，直接显示登录界面"
    exit 0
fi
if grep -q 'kiosk\.skip=1' /proc/cmdline 2>/dev/null; then
    log "内核参数 kiosk.skip=1，跳过 kiosk"
    exit 0
fi

if [ ! -x "$RUNNER" ]; then
    log "启动器不存在或不可执行：$RUNNER，交还登录界面"
    exit 0
fi

# ---------------- 环境清理 ----------------
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
export PATH
unset LD_PRELOAD LD_LIBRARY_PATH LD_AUDIT PYTHONPATH PYTHONHOME PYTHONSTARTUP 2>/dev/null || true
# GTK_MODULES/GTK3_MODULES 会在 GTK 进程内加载任意模块，不能带进 kiosk
unset WEBKIT_INSPECTOR_SERVER GTK_MODULES GTK3_MODULES 2>/dev/null || true

rm -f "$READY_FILE" "$STOP_FILE" "$FALLBACK_FILE" "$PID_FILE" 2>/dev/null || true

fallback_needed=1
attempt=1
while [ "$attempt" -le "$MAX_ATTEMPTS" ]; do
    # kioskctl 在启动阶段就要求停止时，不要在下一轮又把它拉起来
    if [ -e "$STOP_FILE" ]; then
        log "检测到停止标记，不再拉起 kiosk"
        fallback_needed=0
        break
    fi

    log "第 $attempt/$MAX_ATTEMPTS 次尝试拉起 kiosk"

    if [ -f "$CONF" ]; then
        "$RUNNER" --config "$CONF" >>"$LOG_FILE" 2>&1 &
    else
        "$RUNNER" >>"$LOG_FILE" 2>&1 &
    fi
    KIOSK_PID=$!

    # ---------------- 等待就绪（关键：卡死检测） ----------------
    waited=0
    ready=0
    while [ "$waited" -lt "$READY_TIMEOUT" ]; do
        if [ -s "$READY_FILE" ]; then
            ready=1
            break
        fi
        if ! kill -0 "$KIOSK_PID" 2>/dev/null; then
            break
        fi
        sleep 1
        waited=$((waited + 1))
    done

    if [ "$ready" -eq 1 ]; then
        log "kiosk 已就绪（${waited}s），进入阻塞等待"
        wait "$KIOSK_PID"
        rc=$?
        log "kiosk 退出，rc=$rc"

        if [ -e "$STOP_FILE" ]; then
            log "检测到停止标记（kioskctl disable/stop），交还登录界面且不再重启"
            fallback_needed=0
            break
        fi
        if [ "$rc" -eq 0 ]; then
            log "kiosk 正常退出（管理员操作），交还登录界面"
            fallback_needed=0
            break
        fi
    else
        if kill -0 "$KIOSK_PID" 2>/dev/null; then
            log "kiosk 在 ${READY_TIMEOUT}s 内未就绪（疑似卡死），强制终止"
            kill -TERM "$KIOSK_PID" 2>/dev/null || true
            sleep 2
            kill -KILL "$KIOSK_PID" 2>/dev/null || true
        else
            log "kiosk 启动后立即退出"
        fi
        wait "$KIOSK_PID" 2>/dev/null || true
    fi

    attempt=$((attempt + 1))
    if [ "$attempt" -le "$MAX_ATTEMPTS" ]; then
        log "${RETRY_DELAY}s 后重启"
        sleep "$RETRY_DELAY"
    fi
done

rm -f "$PID_FILE" 2>/dev/null || true
if [ "$fallback_needed" -eq 1 ]; then
    # 只有"非管理员主动停止"的结束才留维护标记，避免 kioskctl stop 后误报
    touch "$FALLBACK_FILE" 2>/dev/null || true
    log "kiosk 多次启动仍失败，已回退登录界面（维护标记：$FALLBACK_FILE）"
else
    log "kiosk 会话结束，交还 LightDM 登录界面"
fi

# 无论发生什么，都必须返回 0，否则 LightDM 会停止 X Server，连登录界面都没有
exit 0
