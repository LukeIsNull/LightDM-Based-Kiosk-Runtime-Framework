"""终端生命周期日志上传。

Client 在以下时机把最近 N 行日志上传给 Kiosk Server，由 Server 解析运行错误：

    * 正常启动完成后 —— 后台异步，不阻塞界面（type=startup）
    * 正常退出前     —— 同步短超时，给 Server 留痕迹（type=shutdown）
    * 主循环崩溃时   —— 同步短超时，上报 crash 现场（type=crash）
    * 启动流程提前终止 —— 同步短超时，上报 preflight_fail（type=preflight_fail）

上传一律"尽力而为"：超时、断网、Server 不可达都只记本地 debug 日志，
绝不阻塞或影响终端的正常退出路径。
"""

from __future__ import annotations

import logging
import threading
from typing import List, Optional

from ..shared.config import sanitize_for_display
from ..shared.protocol import Result

LOG = logging.getLogger("kiosk.client.log_uploader")

MAX_LINE_CHARS = 800

# 上传日志的类型常量，供调用方选择，server 侧原样落盘到 header
TYPE_STARTUP = "startup"
TYPE_SHUTDOWN = "shutdown"
TYPE_CRASH = "crash"
TYPE_PREFLIGHT_FAIL = "preflight_fail"


class LogUploader:
    def __init__(self, transport, client_id: str, log_file: str,
                 max_lines: int = 500, version: str = "") -> None:
        self._transport = transport
        self._client_id = client_id
        self._log_file = log_file
        self._max_lines = max(int(max_lines), 10)
        self._version = version
        self._uploaded_types: set = set()

    # ---------- 公共接口 ----------

    def upload(self, log_type: str, wait: bool = False,
               timeout: float = 5.0, max_lines: Optional[int] = None,
               dedupe: bool = True) -> bool:
        """上传日志，返回"是否发送成功"（仅供调用方知道，正常不需要看）。

        Args:
            log_type:  上传标记，server 原样写入 header；推荐用本模块 TYPE_* 常量
            wait:      True=当前线程同步等待（退出/crash 场景）；False=后台线程（startup）
            timeout:   单次上传的 HTTP 超时（秒），退出路径要短
            max_lines: 覆盖构造器的行数上限（shutdown/crash 可以少传一点加速）
            dedupe:    True=同一个 log_type 只成功上传一次（startup 不重复）
        """
        if dedupe and log_type in self._uploaded_types:
            LOG.debug("日志类型 %s 已上传过，跳过重复", log_type)
            return False
        if not self._transport or not self._client_id or not self._log_file:
            return False
        # max_lines=None → 用构造器的默认值；否则尊重调用方，但至少 1 行
        lines_limit = (
            max(int(max_lines), 1) if max_lines is not None else self._max_lines
        )

        if wait:
            ok = self._do_upload(log_type, lines_limit, timeout)
        else:
            threading.Thread(
                target=self._do_upload,
                args=(log_type, lines_limit, timeout),
                name="kiosk-log-upload",
                daemon=True,
            ).start()
            ok = True  # 异步发出去就算"已处理"，最终结果不影响流程

        if ok and dedupe:
            self._uploaded_types.add(log_type)
        return ok

    def upload_startup(self) -> None:
        """向后兼容的包装：后台异步上传启动日志。"""
        self.upload(TYPE_STARTUP, wait=False, timeout=8.0)

    # ---------- 内部 ----------

    def _do_upload(self, log_type: str, max_lines: int, timeout: float) -> bool:
        """实际发送一次。成功返回 True，任何异常都吞掉只记本地 debug。"""
        lines = self.tail(self._log_file, max_lines)
        if not lines:
            LOG.debug("日志为空或不可读(%s): %s", log_type, self._log_file)
            return False
        payload = {
            "client_id": self._client_id,
            "version": self._version,
            "log_type": log_type,
            "lines": lines,
        }
        try:
            result: Result = self._transport.request(
                "POST", "/api/v1/logs", payload, timeout=timeout
            )
        except Exception as exc:                           # noqa: BLE001
            LOG.debug("日志上传(%s)异常（忽略）: %s", log_type, exc)
            return False
        if result.ok:
            LOG.info("日志已上传 type=%s（%d 行）", log_type, len(lines))
            return True
        # 断网/Server 不可达属于终端本地可感知问题，不再向 Server 重复上报
        LOG.debug("日志上传(%s)失败（忽略）: %s", log_type, result.error)
        return False

    @staticmethod
    def tail(path: str, max_lines: int) -> List[str]:
        """读取文件尾部若干行，并做长度与可打印字符收敛。"""
        if not path:
            return []
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as handle:
                lines = handle.readlines()
        except OSError:
            return []
        result = [sanitize_for_display(line.rstrip(), MAX_LINE_CHARS)
                  for line in lines[-max_lines:]]
        return [line for line in result if line]
