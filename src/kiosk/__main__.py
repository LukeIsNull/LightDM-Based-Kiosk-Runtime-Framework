"""统一入口：

    python3 -m kiosk client [--config ...]     Kiosk Client（显示终端，旧行为默认值）
    python3 -m kiosk server [--config ...]     Kiosk Server（后端服务）
    python3 -m kiosk preflight [--headless]    启动检查
    python3 -m kiosk scaffold <kind> <name>    按插槽模板生成扩展骨架（AI 辅助开发）

兼容历史调用：
    python3 -m kiosk --config /etc/kiosk/config.ini   → client
    python3 -m kiosk --self-test                      → client 自检
"""

from __future__ import annotations

import sys
from typing import Optional

_MODES = ("client", "server", "preflight", "scaffold")


def main(argv: Optional[list] = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    if raw and raw[0] in _MODES:
        mode, rest = raw[0], raw[1:]
    else:
        mode, rest = "client", raw

    if mode == "server":
        from .server.app import main as server_main
        return server_main(rest)
    if mode == "preflight":
        from .services.preflight import main as preflight_main
        return preflight_main(rest)
    if mode == "scaffold":
        from .scaffold import main as scaffold_main
        return scaffold_main(rest)

    from .client.app import main as client_main
    return client_main(rest)


if __name__ == "__main__":
    sys.exit(main())
